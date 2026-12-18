# Copyright © 2024 Province of British Columbia
#
# Licensed under the Apache License, Version 2.0 (the 'License');
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an 'AS IS' BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.
"""API endpoints for retrieving review data."""
import copy
from datetime import date
from http import HTTPStatus

from flask import current_app, g, jsonify, request
from flask_cors import cross_origin

from business_common.utils.legislation_datetime import LegislationDatetime
from business_model.models import Business, Filing, Review, ReviewResult, ReviewStatus, User, UserRoles
from legal_api.core import Filing as CoreFiling
from legal_api.services import namex
from legal_api.services.event_publisher import publish_to_queue
from legal_api.services.filings.validations.agm_extension import (
    get_agm_extension_eligibility,
    get_current_agm_deadline,
    get_eligibility_failures,
    get_extension_to_date,
)
from legal_api.utils.auth import jwt

from .bp import bp_admin


@bp_admin.route("/reviews", methods=["GET"])
@cross_origin()
@jwt.has_one_of_roles([UserRoles.staff])
def get_reviews():
    """Return a list of reviews."""
    # the list was continuation in only before other filing types had reviews, so that stays the default
    filing_type = request.args.get("filingType") or Filing.FILINGS["continuationIn"].get("name")
    review_filter = Review.ReviewFilter(
        start_date=request.args.get("startDate", None),
        end_date=request.args.get("endDate", None),
        nr_number=request.args.get("nrNumber", None),
        identifier=request.args.get("identifier", None),
        contact_email=request.args.get("contactEmail", None),
        legal_name=request.args.get("legalName", None),
        status=request.args.getlist("status", None),
        filing_types=[filing_type],
        submitted_sort_by=request.args.get("sortBy", None),
        submitted_sort_order=request.args.get("sortDesc", None),
        page=int(request.args.get("page", 1)),
        limit=int(request.args.get("limit", 10))
    )

    result = Review.get_paginated_reviews(review_filter, get_mapped_column(review_filter.submitted_sort_by))
    reviews = result["reviews"]

    nr_numbers = get_applicable_nr_numbers(reviews)
    if nr_numbers:
        nr_expiry_dates = get_expiry_date_for_each_nr(nr_numbers)
        update_reviews(reviews, nr_expiry_dates)

    return jsonify(result), HTTPStatus.OK


def get_applicable_nr_numbers(reviews):
    """Return list of NR numbers of review with status CHANGE_REQUESTED/AWAITING_REVIEW/RESUBMITTED."""
    nr_numbers = []
    for review in reviews:
        current_nr = review["nrNumber"]
        current_status = review["status"]
        if (current_nr is not None and
            current_status in [ReviewStatus.CHANGE_REQUESTED.name,
                               ReviewStatus.AWAITING_REVIEW.name,
                               ReviewStatus.RESUBMITTED.name]):
            nr_numbers.append(current_nr)
    return nr_numbers


def get_expiry_date_for_each_nr(nr_numbers):
    """Return list of NR numbers and respective Expiry date."""
    nr_response = namex.query_nr_numbers(nr_numbers)
    response_json = nr_response.json()
    nr_expiry_dates = [{"nr": one["nrNum"], "expiry_date": one["expirationDate"]} for one in response_json["requests"]]
    return nr_expiry_dates


def update_reviews(reviews, nr_expiry_date):
    """Update review by appending NR Expiry date."""
    for review in reviews:
        nr = review["nrNumber"]
        if nr is not None:
            match = next((n for n in nr_expiry_date if n["nr"] == nr), None)
            if match:
                review["nrExpiryDate"] = match["expiry_date"]


def get_mapped_column(submitted_sort_by):
    """Get mapped column for each param."""
    mapped_column = ""
    if submitted_sort_by:
        if submitted_sort_by == "nrNumber":
            mapped_column = "nr_number"
        elif submitted_sort_by == "contactEmail":
            mapped_column = "contact_email"
        elif submitted_sort_by == "submissionDate":
            mapped_column = "submission_date"
        elif submitted_sort_by == "status":
            mapped_column = "status"
        elif submitted_sort_by == "identifier":
            mapped_column = "identifier"
    return mapped_column


@bp_admin.route("/reviews/<int:review_id>", methods=["POST"])
@cross_origin()
@jwt.has_one_of_roles([UserRoles.staff])
def save_review(review_id: int):
    """Save review.

    Current review status -> Allowable review status
    AWAITING_REVIEW/RESUBMITTED -> CHANGE_REQUESTED/APPROVED/REJECTED
    CHANGE_REQUESTED/APPROVED/REJECTED -> No changes allowed

    AGM Extension (once its payment is in)
    AWAITING_REVIEW -> APPROVED/REJECTED
    REJECTED -> APPROVED
    APPROVED -> No changes allowed
    """
    user = User.get_or_create_user_by_jwt(g.jwt_oidc_token_info)
    if not (review := Review.find_by_id(review_id)):
        return jsonify({"message": "Review not found."}), HTTPStatus.NOT_FOUND

    filing = Filing.find_by_id(review.filing_id)
    business = Business.find_by_internal_id(filing.business_id)
    is_agm_extension = filing.filing_type == Filing.FILINGS["agmExtension"]["name"]

    if is_agm_extension and filing.status == Filing.Status.PENDING.value:
        # the pay queue holds the request at AWAITING_REVIEW once it is paid; until then staff do not decide on it
        return jsonify({"message": "The request is not paid yet."}), HTTPStatus.BAD_REQUEST

    json_input = request.get_json()
    if message := get_decision_error(review, json_input, is_agm_extension):
        return jsonify({"message": message}), HTTPStatus.BAD_REQUEST
    status = ReviewStatus[json_input["status"]]

    approved_extension = None
    if is_agm_extension and status == ReviewStatus.APPROVED:
        approved_extension, message = get_approved_agm_extension(
            review, filing, business, json_input.get("agmExtensionDate"))
        if message:
            return jsonify({"message": message}), HTTPStatus.BAD_REQUEST

    review_result = ReviewResult()
    review_result.reviewer_id = user.id
    review_result.status = status
    review_result.comments = json_input.get("comment")
    review.review_results.append(review_result)
    review.status = status
    review.save()

    if approved_extension:
        # the request has an invoice, so it is locked and the approved extension is written past the lock
        filing_json = copy.deepcopy(filing.filing_json)
        filing_json["filing"]["agmExtension"].update(approved_extension)
        filing._filing_json = filing_json  # pylint: disable=protected-access;

    status_mapping = {
        ReviewStatus.CHANGE_REQUESTED: Filing.Status.CHANGE_REQUESTED.value,
        ReviewStatus.APPROVED: Filing.Status.APPROVED.value,
        ReviewStatus.REJECTED: Filing.Status.REJECTED.value,
    }
    filing.set_review_decision(status_mapping[status])

    if is_agm_extension and filing.status == Filing.Status.PAID.value:
        # the request was paid before staff saw it, so the approved request goes to the filer from here
        publish_to_queue(
            data={"filingMessage": {"filingIdentifier": filing.id}},
            subject=current_app.config.get("BUSINESS_FILER_TOPIC"),
            identifier=business.identifier,
            event_type=None,
            message_id=None,
            is_wrapped=False
        )

    # emailer notification
    publish_to_queue(
        data={"email": {"filingId": filing.id, "type": filing.filing_type, "option": status.name}},
        subject=current_app.config.get("BUSINESS_EMAILER_TOPIC"),
        identifier=business.identifier if business else None,
        event_type=None,
        message_id=None,
        is_wrapped=False
    )

    return jsonify({"message": "Review saved."}), HTTPStatus.CREATED


def get_decision_error(review: Review, json_input: dict, is_agm_extension: bool) -> str | None:
    """Return why the decision cannot be saved, or None when it can."""
    open_statuses = [ReviewStatus.AWAITING_REVIEW, ReviewStatus.RESUBMITTED]
    decisions = [ReviewStatus.CHANGE_REQUESTED, ReviewStatus.APPROVED, ReviewStatus.REJECTED]
    if is_agm_extension:
        # staff approve or decline the request, and a declined request can still be approved
        open_statuses.append(ReviewStatus.REJECTED)
        decisions.remove(ReviewStatus.CHANGE_REQUESTED)

    if review.status not in open_statuses:
        return "No changes allowed."

    if not (status := json_input.get("status")):
        return "Status is required."
    if (status := ReviewStatus[status]) not in decisions:
        return "Invalid Status."
    if review.status == ReviewStatus.REJECTED and status != ReviewStatus.APPROVED:
        return "No changes allowed."

    if status in [ReviewStatus.CHANGE_REQUESTED, ReviewStatus.REJECTED] and not json_input.get("comment"):
        return "Comment is required."

    return None


def get_approved_agm_extension(review: Review, filing: Filing, business: Business,
                               extension_date: str | None) -> tuple[dict | None, str | None]:
    """Return the extension an approval grants or, when the request cannot be approved as sent, the reason.

    With an extension date the AGM is extended to that date. Without one the request gets the extension the rules
    grant, so staff have to pick the date when the rules grant nothing, when the company is no longer in good
    standing or when a declined request is approved.
    """
    agm_extension = filing.filing_json["filing"]["agmExtension"]
    if extension_date:
        try:
            expire_date = date.fromisoformat(extension_date)
        except (TypeError, ValueError):
            return None, "AGM extension date must be a valid date (YYYY-MM-DD)."
        if expire_date <= get_current_agm_deadline(business, agm_extension):
            return None, "AGM extension date must be after the current AGM deadline."
        return get_extension_to_date(business, agm_extension, expire_date), None

    reasons = []
    if review.status != ReviewStatus.REJECTED:
        # the rules run on the day of the request, so one made on time is not late because it waited for staff
        request_date = LegislationDatetime.as_legislation_timezone(review.submission_date).date()
        eligibility = get_agm_extension_eligibility(business, agm_extension, request_date)
        reasons = [failure["error"] for failure in get_eligibility_failures(filing.filing_json, eligibility)]
        if not business.good_standing:
            reasons.append("Company is not in good standing.")
        if not reasons:
            return {key: eligibility[key]
                    for key in ("extensionDuration", "totalApprovedExt", "expireDateApprovedExt")}, None

    return None, " ".join(["AGM extension date is required.", *reasons])


@bp_admin.route("/reviews/<int:review_id>", methods=["GET"])
@cross_origin()
@jwt.has_one_of_roles([UserRoles.staff])
def get_review(review_id: int):
    """Return specific review."""
    review = Review.find_by_id(review_id)

    if not review:
        return jsonify({"message": "Review not found."}), HTTPStatus.NOT_FOUND
    result = review.json

    base_url = current_app.config.get("LEGAL_API_BASE_URL")
    filing = Filing.find_by_id(review.filing_id)
    # a filing on an existing business has no temp registration, so its link goes through the business
    identifier = filing.temp_reg or result["businessIdentifier"]
    filing_link = f"{base_url}/{identifier}/filings/{filing.id}"
    result["filingLink"] = filing_link
    result["submitter"] = CoreFiling._get_submitter_displayname(filing, jwt)

    return jsonify(result), HTTPStatus.OK
