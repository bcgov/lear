# Copyright © 2019 Province of British Columbia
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
"""Searching on a business entity.

Provides all the search and retrieval from the business entity datastore.
"""
import copy
import re
from contextlib import suppress
from datetime import UTC
from datetime import datetime as _datetime
from http import HTTPStatus
from typing import Generic, TypeVar

import requests
from flask import current_app, g, jsonify, request
from flask.globals import request_ctx
from flask_babel import _
from flask_cors import cross_origin
from flask_pydantic import validate as pydantic_validate
from html_sanitizer import Sanitizer
from pydantic import BaseModel, Field
from requests import exceptions
from werkzeug.local import LocalProxy

import legal_api.reports
from business_account import AccountService
from business_common.utils import datetime
from business_common.utils.legislation_datetime import LegislationDatetime
from business_common.utils.relationship_director import cod_directors, is_change_free
from business_model.models import (
    Address,
    Business,
    Document,
    Filing,
    OfficeType,
    RegistrationBootstrap,
    Review,
    ReviewResult,
    ReviewStatus,
    User,
    UserRoles,
    db,
)
from business_model.models.colin_event_id import ColinEventId
from flask_jwt_oidc import JwtManager
from legal_api.constants import BOB_DATE
from legal_api.core import Filing as CoreFiling
from legal_api.exceptions import BusinessException
from legal_api.resources.v2.business.bp import bp
from legal_api.services import (
    STAFF_ROLE,
    SYSTEM_ROLE,
    RegistrationBootstrapService,
    authorized,
    doc_service,
    flags,
    namex,
)
from legal_api.services.authz import (
    ROLES_AUTHORIZED_BY_ROLE,
    auth_v2_denied,
    business_blocker_check,
    get_scoped_account_id,
    has_any_roles,
    is_allowed,
    is_draft_rebase_checks_enabled,
    is_draft_rebase_scoped_filing,
)
from legal_api.services.draft_rebase import DraftRebaseService
from legal_api.services.event_publisher import publish_to_queue
from legal_api.services.filings import validate
from legal_api.services.filings.validations.agm_extension import (
    get_agm_extension_eligibility,
    get_eligibility_failures,
    is_agm_extension_staff_review_enabled,
    set_granted_extension,
)
from legal_api.services.permissions import PermissionService
from legal_api.services.request_context import add_account_linking_key_header
from legal_api.services.utils import get_str
from legal_api.utils.auth import jwt
from legal_api.utils.util import is_temp_reg_identifier


class QueryModel(BaseModel):
    """Query string model."""

    draft: bool | None = None
    only_validate: bool | None = None
    base_transaction_id: int | None = Field(None, alias="baseTransactionId")


FilingT = TypeVar("FilingT")


class FilingModel(BaseModel, Generic[FilingT]):
    """Generic model to alow pydantic validation."""

    data: FilingT | None = None


@bp.route("/<string:identifier>/filings", methods=["GET"])
@bp.route("/<string:identifier>/filings/<int:filing_id>", methods=["GET"])
@cross_origin()
@jwt.requires_auth
@pydantic_validate(query=QueryModel)
def get_filings(identifier: str, filing_id: int | None = None):
    """Return a JSON object with meta information about the Filing Submission."""
    if filing_id or is_temp_reg_identifier(identifier):
        if str(request.args.get("public", None)).lower() == "true":
            return ListFilingResource.get_single_filing_public_json(identifier, filing_id)

        if auth_v2_denied("authV2Filing", "filing", identifier, jwt, ["view"]):
            return jsonify({"message":
                            f"You are not authorized to view filing {identifier}."}), \
                HTTPStatus.FORBIDDEN

        return ListFilingResource.get_single_filing(identifier, filing_id)

    return ListFilingResource.get_ledger_listing(identifier, jwt)


@bp.route("/<string:identifier>/filings/<int:filing_id>/changes", methods=["GET"])
@cross_origin()
@jwt.requires_auth
def get_filing_changes(identifier: str, filing_id: int):
    """Return the changes/conflict report for a draft filing (rebase support)."""
    business, filing = ListFilingResource.get_business_and_filing(identifier, filing_id)
    if not business or not filing:
        return jsonify({"message": f"Filing {filing_id} for {identifier} not found"}), HTTPStatus.NOT_FOUND

    if not authorized(identifier, jwt, action=["view"]):
        return jsonify({
            "message": f"You are not authorized to view filing {identifier}."
            }), HTTPStatus.FORBIDDEN

    if filing.status != Filing.Status.DRAFT.value:
        return jsonify({"message": "A changes report is only available for draft filings."}), HTTPStatus.BAD_REQUEST

    # per-filing enablement: the allowlist is the readiness switch for a type's rebase UX,
    # and a 404 tells the UI to resume the draft as saved (today's behaviour)
    if not (is_draft_rebase_checks_enabled() and
            is_draft_rebase_scoped_filing(filing.filing_type, filing.filing_sub_type)):
        return jsonify({"message": "Draft rebase is not enabled for this filing."}), HTTPStatus.NOT_FOUND

    return jsonify(DraftRebaseService.get_changes_report(business, filing)), HTTPStatus.OK


@bp.route("/<string:identifier>/filings", methods=["POST"])
@bp.route("/<string:identifier>/filings/<int:filing_id>", methods=["POST", "PUT"])
@cross_origin()
@jwt.requires_auth
@pydantic_validate(get_json_params={"silent": True})
def saving_filings(body: FilingModel,  # noqa: PLR0911, PLR0912
                   query: QueryModel,
                   identifier,
                   filing_id: int | None = None):
    """Modify an incomplete filing for the business."""
    business, filing = ListFilingResource.get_business_and_filing(identifier, filing_id)

    # basic checks
    err_msg, err_code = ListFilingResource.put_basic_checks(identifier, filing, request, business, query)
    if err_msg:
        return jsonify({"errors": [err_msg, ]}), err_code

    json_input = copy.deepcopy(request.get_json(silent=True))  # used for validation
    ListFilingResource.modify_filing_json(json_input, filing)

    # check authorization
    response, response_code = ListFilingResource.check_authorization(identifier, json_input, business, filing)
    if response:
        return response, response_code

    # draft rebase guard: an explicit baseTransactionId must still match the business's watermark
    rebase_transaction_id = None
    if query.base_transaction_id is not None and business:
        current_transaction_id = Filing.get_max_completed_transaction_id(business.id)
        if query.base_transaction_id != current_transaction_id:
            return jsonify({
                "errors": [{"message": "A filing was completed after this draft's base transaction. "
                                       "Reload the draft and resolve the changes before saving."}],
                "baseTransactionId": query.base_transaction_id,
                "currentTransactionId": current_transaction_id
            }), HTTPStatus.CONFLICT
        rebase_transaction_id = query.base_transaction_id

    # get header params
    payment_account_id = request.headers.get("account-id",
                                             request.headers.get("accountId", None))

    if not query.draft \
            and not ListFilingResource.is_historical_colin_filing(json_input) \
            and not ListFilingResource.is_before_epoch_filing(json_input, business):
        if identifier.startswith("T"):
            business_validate = RegistrationBootstrap.find_by_identifier(identifier)
        else:
            business_validate = business
        err = validate(business_validate, json_input, payment_account_id, filing_id=filing_id)
        if not err and business and is_draft_rebase_checks_enabled() and \
                (stale_errors := DraftRebaseService.validate_no_stale_ids(business, json_input)):
            # stale-id guard: the filer dereferences these ids in place after payment
            json_input["errors"] = stale_errors
            return jsonify(json_input), HTTPStatus.BAD_REQUEST
        if err or query.only_validate:
            if err:
                json_input["errors"] = err.msg
                return jsonify(json_input), err.code
            return jsonify(json_input), HTTPStatus.OK

    # save filing, if it's draft only then bail
    user = User.get_or_create_user_by_jwt(g.jwt_oidc_token_info)
    try:
        business, filing, err_msg, err_code = ListFilingResource.save_filing(
            request, identifier, user, filing, rebase_transaction_id)
        if err_msg or query.draft:
            reply = filing.json if filing else json_input
            reply["errors"] = [err_msg, ]
            return jsonify(reply), err_code or \
                (HTTPStatus.CREATED if (request.method == "POST") else HTTPStatus.ACCEPTED)
    except Exception as err:
        current_app.logger.error(f"Error saving filing for {identifier}: {err!r}")

    ListFilingResource.set_agm_extension_result(business, filing)

    if (Filing.FILINGS[filing.filing_type].get("staffApprovalRequired", False)
            and filing.status in [Filing.Status.DRAFT.value, Filing.Status.CHANGE_REQUESTED.value]):
        ListFilingResource.submit_filing_for_review(business, filing)
        response = {"isPaymentActionRequired": False}
    elif ListFilingResource.is_agm_extension_for_review(filing):
        # opens the review and creates the invoice, so the reply is built there
        return ListFilingResource.submit_agm_extension_for_review(business, filing, payment_account_id)
    else:
        # complete filing
        response, response_code = ListFilingResource.complete_filing(business, filing, query.draft, payment_account_id)
        if response and (response_code != HTTPStatus.CREATED or filing.source == Filing.Source.COLIN.value):
            return response, response_code

    # all done
    filing_json = filing.json
    if response:
        filing_json["filing"]["header"].update(response)
    return jsonify(filing_json), \
        (HTTPStatus.CREATED if (request.method == "POST") else HTTPStatus.ACCEPTED)


@bp.route("/<string:identifier>/filings", methods=["DELETE"])
@bp.route("/<string:identifier>/filings/<int:filing_id>", methods=["DELETE"])
@cross_origin()
@jwt.requires_auth
def delete_filings(identifier, filing_id=None):
    """Delete a filing from the business."""
    if not filing_id:
        return ({"message":
                 _("No filing id provided for:") + identifier},
                HTTPStatus.BAD_REQUEST)

    # check authorization
    if not authorized(identifier, jwt, action=["edit"]):
        return jsonify({"message":
                        _("You are not authorized to delete a filing for:") + identifier}), \
            HTTPStatus.FORBIDDEN

    business, filing = ListFilingResource.get_business_and_filing(identifier, filing_id)
    if not filing:
        return jsonify({"message": _("Filing Not Found.")}), HTTPStatus.NOT_FOUND

    err_message, err_code = ListFilingResource.is_filing_locked_from_deletion(business, filing)
    if err_code:
        return jsonify({"message": _(err_message)}), err_code

    if ListFilingResource.draft_ownership_mismatch(business, filing, staff_exempt=True):
        return jsonify({
            "message": _("Not Allowed - This draft can only be deleted by its submitter for:") + identifier,
            "errorCode": "DRAFT_FILING_VIEW_ONLY"
        }), HTTPStatus.FORBIDDEN

    if filing.filing_type == Filing.FILINGS["noticeOfWithdrawal"]["name"]:
        ListFilingResource.unlink_now_and_withdrawn_filing(filing)

    filing_type = filing.filing_type
    filing_json = filing.filing_json
    filing.delete()

    with suppress(Exception):
        ListFilingResource.delete_uploaded_documents(filing_type, filing_json)

    if identifier.startswith("T") and filing.filing_type != Filing.FILINGS["noticeOfWithdrawal"]["name"]:
        bootstrap = RegistrationBootstrap.find_by_identifier(identifier)
        if bootstrap:
            deregister_status = RegistrationBootstrapService.deregister_bootstrap(bootstrap)
            delete_status = RegistrationBootstrapService.delete_bootstrap(bootstrap)
            if deregister_status != HTTPStatus.OK or delete_status != HTTPStatus.OK:
                current_app.logger.error(f"Unable to deregister and delete temp reg: {identifier}")

    return jsonify({"message": _("Filing deleted.")}), HTTPStatus.OK


@bp.route("/<string:identifier>/filings/<int:filing_id>", methods=["PATCH"])
@cross_origin()
@jwt.requires_auth
def patch_filings(identifier, filing_id=None):
    """Cancel the payment and resets the filing status to DRAFT."""
    if not filing_id:
        return ({"message":
                 _("No filing id provided for:") + identifier},
                HTTPStatus.BAD_REQUEST)

    # check authorization
    if not authorized(identifier, jwt, action=["edit"]):
        return jsonify({"message":
                        _("You are not authorized to delete a filing for:") + identifier}), \
            HTTPStatus.FORBIDDEN

    if identifier.startswith("T"):
        q = db.session.query(Filing). \
            filter(Filing.temp_reg == identifier).\
            filter(Filing.id == filing_id)

        filing = q.one_or_none()
    else:
        filing = Business.get_filing_by_id(identifier, filing_id)

    if not filing:
        return jsonify({"message": ("Filing Not Found.")}), \
            HTTPStatus.NOT_FOUND

    try:
        payment_svc_url = "{}/{}".format(current_app.config.get("PAYMENT_SVC_URL"), filing.payment_token)
        token = jwt.get_token_auth_header()
        headers = {"Authorization": "Bearer " + token}
        add_account_linking_key_header(headers)
        rv = requests.delete(url=payment_svc_url, headers=headers, timeout=20.0)
        if rv.status_code in (HTTPStatus.OK, HTTPStatus.ACCEPTED):
            if (review := Review.get_review(filing.id)) and review.status == ReviewStatus.AWAITING_REVIEW:
                # the request was waiting on this payment to reach staff (AGM Extension), so its review goes
                # with the payment; a new submit opens a new one
                db.session.delete(review)
            filing.reset_filing_to_draft()

    except (exceptions.ConnectionError, exceptions.Timeout) as err:
        current_app.logger.error(f"Payment connection failure for {identifier}: filing:{filing.id} err: {err!r}")
        return {"errors":
                [{"message": "Unable to cancel payment for the filing."}]
                }, HTTPStatus.INTERNAL_SERVER_ERROR

    except BusinessException as err:
        return {"errors": [{"message": err.error}]}, err.status_code

    return jsonify(filing.json), HTTPStatus.ACCEPTED


@bp.route("/filings/search/<int:filing_id>", methods=["GET"])
@cross_origin()
@jwt.has_one_of_roles([UserRoles.staff])
def get_single_filing_by_filing_id(filing_id):
    """Return a single filing by filing ID."""
    try:
        filing_query = Filing.find_by_id(filing_id)

        if not filing_query:
            return {"message": f"Filing with ID {filing_id} not found."}, HTTPStatus.NOT_FOUND

        return jsonify(filing_query.json), HTTPStatus.OK

    except Exception as err:
        current_app.logger.error("Error retrieving filing data for ID %s: %s", filing_id, err)
        return {"error": "Unable to retrieve filing data."}, HTTPStatus.INTERNAL_SERVER_ERROR


def _pay_account_header() -> dict:
    """Return the Account-Id header for pay-api, so the invoice is billed to the account authorized() verified.

    - caller authorized() passes by role (staff types, system, colin): none, pay-api resolves the account
    - request not scoped to an account (get_scoped_account_id): none
    """
    if has_any_roles(jwt, ROLES_AUTHORIZED_BY_ROLE):
        return {}
    account_id = get_scoped_account_id()
    return {"Account-Id": account_id} if account_id else {}


class ListFilingResource:  # pylint: disable=too-many-public-methods
    """Business Filings service."""

    @staticmethod
    def is_filing_of_identifier(identifier: str, filing: Filing) -> bool:
        """Return True when the filing is reachable under the identifier.

        - temp identifier: the filing's own temp registration
        - business: one of its filings, or its state filing (an amalgamating business's is the new business's)
        """
        if is_temp_reg_identifier(identifier):
            return filing.temp_reg == identifier
        if not (business := Business.find_by_identifier(identifier)):
            return False
        return filing.id == business.state_filing_id or filing.business_id == business.id

    @staticmethod
    def get_single_filing_public_json(identifier: str, filing_id: int):
        """Return public details of a filing."""
        filing: Filing = Filing.find_by_id(filing_id)
        if (not filing or not (filing_name := filing.filing_type)
                or not ListFilingResource.is_filing_of_identifier(identifier, filing)):
            return jsonify({"message": f"Filing {filing_id} not found"}), HTTPStatus.NOT_FOUND

        filing_json = {"header": {"name": filing_name}, filing_name: {}}

        if effective_date := filing.effective_date:
            filing_json["header"]["effectiveDate"] = effective_date.isoformat()

        if sub_type := filing.filing_sub_type:
            filing_json[filing_name]["type"] = sub_type

        if filing.meta_data and (reason := filing.meta_data.get(filing_name, {}).get("reason")):
            filing_json[filing_name]["reason"] = reason

        if filing.meta_data and (expiry_date := filing.meta_data.get(filing_name, {}).get("expiryDate")):
            filing_json[filing_name]["expiryDate"] = expiry_date

        if filing.meta_data and (dissolution_date := filing.meta_data.get(filing_name, {}).get("dissolutionDate")):
            filing_json[filing_name]["dissolutionDate"] = dissolution_date

        return jsonify({"filing": filing_json})


    @staticmethod
    def get_single_filing(identifier: str, filing_id: int):
        """Return a single filing and all of its components."""
        original_filing = str(request.args.get("original", None)).lower() == "true"
        rv = CoreFiling.get(identifier, filing_id)
        if not rv:
            return jsonify({"message": f"{identifier} no filings found"}), HTTPStatus.NOT_FOUND

        if original_filing:
            return jsonify(rv.redacted(rv.raw, jwt))

        if str(request.accept_mimetypes) == "application/pdf":
            report_type = request.args.get("type", None)
            return legal_api.reports.get_pdf(rv.storage, report_type)

        filing_json = rv.json
        filing_json["filing"]["header"]["submitter"] = CoreFiling._get_submitter_displayname(rv.storage, jwt)
        if rv.status == Filing.Status.PENDING.value:
            ListFilingResource.get_payment_update(filing_json)
        if (rv.status == Filing.Status.WITHDRAWN.value or rv.storage.withdrawal_pending) and identifier.startswith("T"):
            now_filing = ListFilingResource.get_notice_of_withdrawal(filing_json["filing"]["header"]["filingId"])
            filing_json["filing"]["noticeOfWithdrawal"] = now_filing.json

            filing_json["filing"]["noticeOfWithdrawal"]["filing"]["header"]["submitter"] = \
                CoreFiling._get_submitter_displayname(now_filing, jwt)

        elif (rv.status in [Filing.Status.CHANGE_REQUESTED.value,
                            Filing.Status.APPROVED.value,
                            Filing.Status.REJECTED.value] and
              (review_result := ReviewResult.get_last_review_result(rv.id))):
            filing_json["filing"]["header"]["latestReviewComment"] = review_result.comments

        filing_json = {**filing_json, **CoreFiling.common_ledger_items(identifier, rv.storage)}

        return jsonify(rv.redacted(filing_json, jwt))

    @staticmethod
    def get_payment_update(filing_dict: dict):
        """Get update on the payment status from the pay service."""
        try:
            headers = {
                "Authorization": f"Bearer {jwt.get_token_auth_header()}",
                "Content-Type": "application/json"
            }
            add_account_linking_key_header(headers)
            payment_svc_url = current_app.config.get("PAYMENT_SVC_URL")

            if payment_token := filing_dict.get("filing", {}).get("header", {}).get("paymentToken"):
                pay_response = requests.get(
                    url=f"{payment_svc_url}/{payment_token}",
                    headers=headers
                )
                pay_details = {
                    "isPaymentActionRequired": pay_response.json().get("isPaymentActionRequired", False),
                    "paymentMethod": pay_response.json().get("paymentMethod", "")
                }
                filing_dict["filing"]["header"].update(pay_details)

        except (exceptions.ConnectionError, exceptions.Timeout) as err:
            current_app.logger.error(
                f"Payment connection failure for getting payment_token:{payment_token} filing payment details. {err!r}")

    @staticmethod
    def get_ledger_listing(identifier: str, user_jwt: JwtManager):
        """Return the requested ledger for the business identifier provided."""
        # Does it make sense to get a PDF of all filings?
        if str(request.accept_mimetypes) == "application/pdf":
            return jsonify({"message": _("Cannot return a single PDF of multiple filing submissions.")}), \
                HTTPStatus.NOT_ACCEPTABLE

        ledger_start = request.args.get("start", default=None, type=int)
        ledger_size = request.args.get("size", default=None, type=int)
        datetime_str = request.args.get("effective_date", default=None)

        effective_date = None
        if datetime_str:
            if not ListFilingResource._is_valid_date(datetime_str):
                return ({"message": "Invalid Date format."}, HTTPStatus.BAD_REQUEST)
            else:
                effective_date = _datetime.fromisoformat(datetime_str)

        business = Business.find_by_identifier(identifier)

        if not business:
            return jsonify(filings=[]), HTTPStatus.NOT_FOUND

        filings = CoreFiling.ledger(business.id,
                                    jwt=user_jwt,
                                    statuses=[Filing.Status.COMPLETED.value, Filing.Status.PAID.value,
                                              Filing.Status.WITHDRAWN.value],
                                    start=ledger_start,
                                    size=ledger_size,
                                    effective_date=effective_date,
                                    review_filing_types=[CoreFiling.FilingTypes.AGMEXTENSION.value])

        return jsonify(filings=filings)

    @staticmethod
    def _is_valid_date(datetime_str):
        try:
            _datetime.fromisoformat(datetime_str)
        except ValueError:
            return False
        return True

    @staticmethod
    def is_filing_locked_from_deletion(business, filing: Filing):
        """Check if a filing has locked from deletion."""
        err_message = None
        err_code = None
        if filing.status != Filing.Status.DRAFT.value:
            err_message = "This filing cannot be deleted."
            err_code = HTTPStatus.FORBIDDEN
        elif filing.deletion_locked:
            if (filing.filing_type == "alteration" and
                business.legal_type in [lt.value for lt in (Business.LIMITED_COMPANIES +
                                                            Business.UNLIMITED_COMPANIES)]):
                err_message = "You must complete this alteration filing to become a BC Benefit Company."
                err_code = HTTPStatus.UNAUTHORIZED
            else:
                err_message = "This filing cannot be deleted at this moment."
                err_code = HTTPStatus.UNAUTHORIZED

        return err_message, err_code

    @staticmethod
    def check_and_update_nr(filing):
        """Check and update NR to extend expiration date as needed."""
        # if this is an incorporation filing for a name request
        if filing.filing_type in CoreFiling.NEW_BUSINESS_FILING_TYPES:
            nr_number = filing.json["filing"][filing.filing_type]["nameRequest"].get("nrNumber", None)
            effective_date = filing.json["filing"]["header"].get("effectiveDate", None)
            if effective_date:
                effective_date = datetime.fromisoformat(effective_date)
            if nr_number:
                nr_response = namex.query_nr_number(nr_number)
                # If there is an effective date, check if we need to extend the NR expiration
                if effective_date and namex.is_date_past_expiration(nr_response.json(), effective_date):
                    namex.update_nr_as_future_effective(nr_response.json(), effective_date)

    @staticmethod
    def complete_filing(business, filing, draft, payment_account_id) -> tuple[dict, int]:
        """Complete the filing, either to COLIN or by getting an invoice.

        Used for encapsulation of common functionality used in Filing and Business endpoints.
        """
        # if filing is from COLIN, place on queue and return
        if filing.source == Filing.Source.COLIN.value:
            err_msg, err_code = ListFilingResource.process_colin_filing(business.identifier, filing, business)
            return jsonify(err_msg), err_code

        # create invoice
        if not draft:
            # Check if this is an nr and update as needed
            ListFilingResource.check_and_update_nr(filing)
            ListFilingResource.set_effective_date(business, filing)

            filing_types = ListFilingResource.get_filing_types(business, filing.filing_json)
            pay_msg, pay_code = ListFilingResource.create_invoice(business,
                                                                  filing,
                                                                  filing_types,
                                                                  jwt,
                                                                  payment_account_id)
            if pay_msg and pay_code != HTTPStatus.CREATED:
                reply = filing.json
                reply["errors"] = [pay_msg, ]
                return jsonify(reply), pay_code
            return pay_msg, pay_code

        return None, None

    @staticmethod
    def get_business_and_filing(identifier, filing_id=None) -> tuple[Business | None, Filing | None]:
        """Retrieve business and filing."""
        business = None
        filing = None
        if filing_id:
            if identifier.startswith("T"):
                filing = Filing.get_temp_reg_filing(identifier, filing_id)
            else:
                business = Business.find_by_identifier(identifier)
                filing = Business.get_filing_by_id(identifier, filing_id)
        else:
            business = Business.find_by_identifier(identifier)
        return business, filing

    @staticmethod
    def get_notice_of_withdrawal(filing_id: str | None = None):
        """Return a NoW by the withdrawn filing id."""
        filing = db.session.query(Filing). \
            filter(Filing.withdrawn_filing_id == filing_id).one_or_none()

        return filing

    @staticmethod
    def put_basic_checks(identifier, filing, client_request, business, query) -> tuple[dict, int]:  # noqa: PLR0911
        """Perform basic checks to ensure put can do something."""
        json_input = client_request.get_json(silent=True)
        if not json_input:
            return ({"message":
                     f"No filing json data in body of post for {identifier}."},
                    HTTPStatus.BAD_REQUEST)

        if filing and client_request.method != "PUT":  # checked since we're overlaying routes
            return ({"message":
                     f"Illegal to attempt to create a duplicate filing for {identifier}."},
                    HTTPStatus.FORBIDDEN)

        filing_type = json_input.get("filing", {}).get("header", {}).get("name")
        if not filing_type:
            return ({"message": "filing/header/name is a required property"}, HTTPStatus.BAD_REQUEST)

        filing_business_identifier = json_input.get("filing", {}).get("business", {}).get("identifier")
        if not query.draft and filing_business_identifier != identifier:
            return ({"message": "filing/business/identifier does not equal the identifier in the request path."}, HTTPStatus.BAD_REQUEST)

        if filing_type not in [*CoreFiling.NEW_BUSINESS_FILING_TYPES, CoreFiling.FilingTypes.NOTICEOFWITHDRAWAL] \
           and business is None:
            return ({"message": "A valid business is required."}, HTTPStatus.BAD_REQUEST)

        if client_request.method == "PUT" and not filing:
            return {"message": f"{identifier} no filings found"}, HTTPStatus.NOT_FOUND

        return None, None

    @staticmethod
    def check_authorization(identifier, filing_json: dict,
                            business: Business,
                            filing: Filing = None) -> tuple[dict, int]:
        """Assert that the user can access the business."""
        filing_type = filing_json["filing"]["header"].get("name")
        filing_sub_type = Filing.get_filings_sub_type(filing_type, filing_json)

        # While filing IA business object will be None. Setting default values in that case.
        state = business.state if business else Business.State.ACTIVE
        if business:
            legal_type = business.legal_type
        # for temporary business notice of withdraw, get legalType from filing json
        elif filing_type == CoreFiling.FilingTypes.NOTICEOFWITHDRAWAL.value:
            legal_type = filing_json["filing"].get("business", None).get("legalType")
        # for incorporationApplication and registration, get legalType from nameRequest
        else:
            legal_type = filing_json["filing"][filing_type]["nameRequest"].get("legalType")

        if err := PermissionService.check_filing_enabled(filing_type, filing_sub_type):
            return jsonify(err.msg), err.code

        if not PermissionService.has_permissions_for_action(filing_type, legal_type, filing_sub_type):
            return (
                jsonify({
                    "message": (
                        f"Permission Denied - You do not have permissions to submit this type of filing for: "
                        f"{identifier}."
                    )
                }),
                HTTPStatus.FORBIDDEN
            )
        if not authorized(identifier, jwt, action=["edit"]):
            return jsonify({
                "message": f"Not Authorized - You are not authorized to submit filings for {identifier}."
                }), \
                HTTPStatus.FORBIDDEN
        if not is_allowed(business, state, filing_type, legal_type, jwt, filing_sub_type, filing):
            blockers = [blocker_type.value
                        for blocker_type, is_blocked in business_blocker_check(business, filing is not None).items()
                        if is_blocked]
            return jsonify({
                "message": f"Not Allowed - You are not allowed to submit this type of filing for {identifier}.",
                "blockers": blockers
                }), \
                HTTPStatus.FORBIDDEN

        if ListFilingResource.draft_ownership_mismatch(business, filing):
            return jsonify({
                "message": f"Not Allowed - This draft can only be modified by its submitter for {identifier}.",
                "errorCode": "DRAFT_FILING_VIEW_ONLY"
                }), \
                HTTPStatus.FORBIDDEN

        return None, None

    @staticmethod
    def draft_ownership_mismatch(business: Business | None, filing: Filing | None,
                                 staff_exempt: bool = False) -> bool:
        """Return True when a staff caller targets a user-filed draft or vice versa (bootstraps excluded).

        Only filing types in the bypass allowlist are enforced.
        """
        if not business or not filing or filing.status != Filing.Status.DRAFT.value \
                or not is_draft_rebase_checks_enabled() \
                or not is_draft_rebase_scoped_filing(filing.filing_type, filing.filing_sub_type):
            return False
        if filing.submitter_roles is None:
            # pre-feature drafts never recorded a submitter side; either side may modify them
            return False
        is_staff_caller = ListFilingResource._current_user_special_role() in [UserRoles.staff, UserRoles.system]
        if staff_exempt and is_staff_caller:
            return False
        is_staff_draft = filing.submitter_roles in [UserRoles.staff.value, UserRoles.system.value]
        return is_staff_caller != is_staff_draft

    @staticmethod
    def is_before_epoch_filing(filing_json: dict, business: Business):
        """Is the filings before the launch of COOPS."""
        if not business or not filing_json:
            return False
        epoch_filing = Filing.get_filings_by_status(business_id=business.id, status=[Filing.Status.EPOCH.value])
        if len(epoch_filing) != 1:
            current_app.logger.error("Business:%s either none or too many epoch filings", business.identifier)
            return False
        filing_date = datetime.fromisoformat(
            filing_json["filing"]["header"]["date"]).replace(tzinfo=UTC)
        return filing_date < epoch_filing[0].filing_date

    @staticmethod
    def is_historical_colin_filing(filing_json: str):
        """Is the filing a filing marked historical in COLIN."""
        return bool((filing_header := filing_json.get("filing", {}).get("header")) and
                    filing_header.get("source") == "COLIN" and
                    filing_header.get("date") < BOB_DATE)

    @staticmethod
    def process_colin_filing(identifier: str, filing: Filing, business: Business) -> tuple[dict, int]:
        """Manage COLIN sourced filings."""
        try:
            if not filing.colin_event_ids:
                raise KeyError

            if (epoch_filing :=
                    Filing.get_filings_by_status(business_id=business.id, status=[Filing.Status.EPOCH.value])
                ) and \
                    ListFilingResource.is_before_epoch_filing(filing.filing_json, business):
                filing.transaction_id = epoch_filing[0].transaction_id
                filing.set_processed()
                filing.save()
            else:
                payload = {
                    "filingMessage": {"filingIdentifier": filing.id}
                }
                publish_to_queue(
                    data=payload,
                    subject=current_app.config.get("BUSINESS_FILER_TOPIC"),
                    identifier=business.identifier if business else None,
                    event_type=None,
                    message_id=None,
                    is_wrapped=False
                )

            return {"filing": {"id": filing.id}}, HTTPStatus.CREATED
        except KeyError:
            current_app.logger.error("Business:%s missing filing/header/colinIds, unable to post to queue",
                                     identifier)
            return {"errors": {"message": "missing filing/header/colinIds"}}, HTTPStatus.BAD_REQUEST
        except Exception as err:  # pylint: disable=broad-except; final catch
            current_app.logger.error("Business:%s unable to post to queue, err=%s", identifier, err)
            return {"errors": {"message": "unable to publish for post processing"}}, HTTPStatus.BAD_REQUEST

    @staticmethod
    def save_filing(client_request: LocalProxy,  # noqa: PLR0912
                    business_identifier: str,
                    user: User,
                    filing: Filing = None,
                    rebase_transaction_id: int | None = None
                    ) -> tuple[Business | RegistrationBootstrap, Filing, dict, int]:
        """Save the filing to the ledger.

        If not successful, a dict of errors is returned.

        Returns: {
            Business: business model object found for the identifier provided
            Filing: filing model object for the submitted filing
            dict: a dict of errors
            int: the HTTPStatus error code

        @TODO refactor to a set of single putpose routines
        }
        """
        json_input = client_request.get_json()
        ListFilingResource.modify_filing_json(json_input, filing)

        if business_identifier.startswith("T"):
            # bootstrap filing
            bootstrap = RegistrationBootstrap.find_by_identifier(business_identifier)
            business = None
            if not bootstrap:
                return None, None, {"message":
                                    f"{business_identifier} not found"}, HTTPStatus.NOT_FOUND
            if not filing:
                filing = Filing()
                filing.temp_reg = bootstrap.identifier
                if not json_input["filing"].get("business"):
                    json_input["filing"]["business"] = {}
                json_input["filing"]["business"]["identifier"] = bootstrap.identifier

        else:
            # regular filing for a business
            business = Business.find_by_identifier(business_identifier)
            if not business:
                return None, None, {"message": f"{business_identifier} not found"}, HTTPStatus.NOT_FOUND

            if not filing:
                filing = Filing()
                filing.business_id = business.id
                filing.base_transaction_id = Filing.get_max_completed_transaction_id(business.id)
                filing.submitter_roles = ListFilingResource._current_user_special_role()
            elif filing.base_transaction_id is None and filing.status == Filing.Status.DRAFT.value:
                # pre-anchor draft: freeze the best approximation now, before this save
                # resets filing_date (which the fallback anchors on) and it drifts forward
                filing.base_transaction_id = \
                    DraftRebaseService.fallback_base_transaction_id(business, filing)

        try:
            if rebase_transaction_id is not None:
                filing.base_transaction_id = rebase_transaction_id
            filing.submitter_id = user.id
            filing.filing_json = ListFilingResource.sanitize_html_fields(json_input)
            filing.source = filing.filing_json["filing"]["header"].get("source", Filing.Source.LEAR.value)
            if filing.source == Filing.Source.COLIN.value:
                err_msg, err_code = ListFilingResource._save_colin_event_ids(filing, business)
                if err_code:
                    return None, None, err_msg, err_code
            else:
                filing.filing_date = datetime.utcnow()

            # for any legal type, set effective date as set in json; otherwise leave as default
            filing.effective_date = \
                datetime.fromisoformat(filing.filing_json["filing"]["header"]["effectiveDate"]) \
                if filing.filing_json["filing"]["header"].get("effectiveDate", None) else datetime.utcnow()

            filing.hide_in_ledger = ListFilingResource._hide_in_ledger(filing)

            if filing.filing_type == Filing.FILINGS["noticeOfWithdrawal"]["name"]:
                ListFilingResource.link_now_and_withdrawn_filing(filing)
                if business_identifier.startswith("T"):
                    filing.temp_reg = None
            filing.save()
        except BusinessException as err:
            return None, None, {"error": err.error}, err.status_code

        return business or bootstrap, filing, None, None

    @staticmethod
    def _current_user_special_role() -> str:
        """Return the submitter side of the current user: staff, system, or public_user.

        NULL submitter_roles is reserved for pre-feature drafts, which either side may modify.
        """
        if jwt.validate_roles(request_ctx.current_user, [STAFF_ROLE]):
            return UserRoles.staff
        if jwt.validate_roles(request_ctx.current_user, [SYSTEM_ROLE]):
            return UserRoles.system
        return UserRoles.public_user

    @staticmethod
    def _hide_in_ledger(filing: Filing) -> bool:
        """Hide the filing in the ledger."""
        hide_in_ledger = str(request.headers.get("hide-in-ledger", None)).lower()
        return bool(filing.filing_type == "adminFreeze" or
                    (filing.filing_type == "dissolution" and
                     filing.filing_sub_type == "involuntary") or
                    (jwt.validate_roles(request_ctx.current_user, [SYSTEM_ROLE]) and hide_in_ledger == "true") or
                    (jwt.validate_roles(request_ctx.current_user, [STAFF_ROLE]) and
                     hide_in_ledger == "true" and
                     filing.filing_type == "dissolution" and
                     filing.filing_sub_type == "delay"))

    @staticmethod
    def _save_colin_event_ids(filing: Filing, business: Business | RegistrationBootstrap):
        try:
            filing.filing_date = datetime.fromisoformat(filing.filing_json["filing"]["header"]["colinDate"] or
                                                        filing.filing_json["filing"]["header"]["date"])
            for colin_id in filing.filing_json["filing"]["header"]["colinIds"]:
                colin_event_id = ColinEventId()
                colin_event_id.colin_event_id = colin_id
                filing.colin_event_ids.append(colin_event_id)
        except KeyError:
            current_app.logger.error("Business:%s missing filing/header values, unable to save",
                                     business.identifier)
            return {"message": "missing filing/header values"}, HTTPStatus.BAD_REQUEST

        return None, None

    @staticmethod
    def sanitize_html_fields(filing_json):
        """Sanitize HTML fields to prevent XSS."""
        # Need to sanitize as this can be HTML, which provides an easy way to inject JS scripts etc.
        # We have are using v-sanitize on the frontend, for fields that the user controls.
        # https://www.stackhawk.com/blog/vue-xss-guide-examples-and-prevention/
        if resolution_content := filing_json["filing"].get("specialResolution", {}).get("resolution", None):
            filing_json["filing"]["specialResolution"]["resolution"] = Sanitizer().sanitize(resolution_content)
        if resolution_content := filing_json["filing"].get("correction", {}).get("resolution", None):
            filing_json["filing"]["correction"]["resolution"] = Sanitizer().sanitize(resolution_content)
        return filing_json

    @staticmethod
    def get_filing_types(business: Business, filing_json: dict):  # noqa: PLR0912
        """Get the filing type fee codes for the filing.

        Returns: {
            list: a list, filing type fee codes in the filing
        }
        """
        filing_types = []
        priority_flag = filing_json["filing"]["header"].get("priority", False)
        filing_type = filing_json["filing"]["header"].get("name", None)
        waive_fees_flag = filing_json["filing"]["header"].get("waiveFees", False)

        if filing_type in CoreFiling.NEW_BUSINESS_FILING_TYPES:
            legal_type = filing_json["filing"][filing_type]["nameRequest"]["legalType"]
        elif business.identifier.startswith("T") and \
                filing_type == CoreFiling.FilingTypes.NOTICEOFWITHDRAWAL:
            legal_type = filing_json["filing"].get("business", None).get("legalType")
        else:
            legal_type = business.legal_type

        if any("correction" in x for x in filing_json["filing"]):
            filing_type_code = Filing.FILINGS.get("correction", {}).get("codes", {}).get(legal_type)
            filing_types.append({
                "filingTypeCode": filing_type_code,
                "priority": priority_flag,
                "waiveFees": waive_fees_flag
            })
        elif filing_type == "dissolution":
            filing_types.extend(ListFilingResource.get_filing_types_for_dissolution(filing_json,
                                                                                    legal_type,
                                                                                    priority_flag,
                                                                                    waive_fees_flag))
        elif filing_type in ("adminFreeze", "putBackOff", "putBackOn",
                             "registrarsNotation", "registrarsOrder", "reviewImportedData"):
            filing_type_code = Filing.FILINGS.get(filing_type, {}).get("code")
            filing_types.append({
                "filingTypeCode": filing_type_code,
                "filingDescription": filing_type
            })
        else:
            for k in filing_json["filing"]:
                filing_sub_type = Filing.get_filings_sub_type(k, filing_json)
                priority = priority_flag
                if filing_sub_type:
                    filing_type_code = \
                        Filing.FILINGS.get(k, {}).get(filing_sub_type, {}).get("codes", {}).get(legal_type)
                else:
                    filing_type_code = Filing.FILINGS.get(k, {}).get("codes", {}).get(legal_type)

                # check if changeOfDirectors is a free filing
                if k == "changeOfDirectors":
                    filing_type_code = ListFilingResource.get_filing_types_for_cod(filing_json,
                                                                                   legal_type,
                                                                                   filing_type_code)
                elif k == "alteration":
                    filing_type_code = ListFilingResource.get_filing_code_for_alteration(business,
                                                                                         filing_json,
                                                                                         filing_type_code)

                # check if priority handled in parent filing
                if k in ["changeOfDirectors", "changeOfAddress"]:
                    priority = False if filing_type == "annualReport" else priority_flag

                if filing_type_code:
                    if k in ["incorporationApplication", "amalgamationApplication", "continuationIn", "alteration"]:
                        filing_types.append({
                            "filingTypeCode": filing_type_code,
                            "futureEffective": ListFilingResource.is_future_effective_filing(filing_json),
                            "priority": priority,
                            "waiveFees": waive_fees_flag
                        })
                    else:
                        filing_types.append({
                            "filingTypeCode": filing_type_code,
                            "priority": priority,
                            "waiveFees": waive_fees_flag
                        })
        return filing_types

    @staticmethod
    def get_filing_types_for_cod(filing_json: dict, legal_type: str, filing_type_code: str) -> str:
        """Get the change of director filing type fee code."""
        directors = cod_directors(filing_json["filing"]["changeOfDirectors"])
        # if changes other than name/address change then this is not a free filing
        if all(is_change_free(director) for director in directors):
            filing_type_code = Filing.FILINGS["changeOfDirectors"]["free"]["codes"].get(legal_type)

        return filing_type_code

    @staticmethod
    def get_filing_code_for_alteration(business: Business, filing_json: dict, filing_type_code: str) -> str:
        """Override fee code if type change (BC -> ULC) has specific fee code."""
        if new_legal_type := filing_json["filing"]["alteration"].get("business", {}).get("legalType"):
            alteration_type = f"{business.legal_type}_TO_{new_legal_type}"
            filing_type_code = Filing.FILINGS["alteration"]["codes"].get(alteration_type, filing_type_code)

        return filing_type_code

    @staticmethod
    def get_filing_types_for_dissolution(filing_json: dict, legal_type: str, priority_flag, waive_fees_flag) -> list:
        """Get the dissolution filing type fee code."""
        filing_types = []
        dissolution_type = filing_json["filing"]["dissolution"]["dissolutionType"]
        if dissolution_type == "voluntary":
            filing_type_code = Filing.FILINGS["dissolution"][dissolution_type]["codes"].get(legal_type)
            filing_types.append({
                "filingTypeCode": filing_type_code,
                "futureEffective": ListFilingResource.is_future_effective_filing(filing_json),
                "priority": priority_flag,
                "waiveFees": waive_fees_flag
            })
            if legal_type == Business.LegalTypes.COOP.value:  # additional fee code for CP
                filing_type_code = Filing.FILINGS["specialResolution"]["codes"].get(legal_type)
                filing_types.append({
                    "filingTypeCode": filing_type_code,
                    "priority": priority_flag,
                    "waiveFees": waive_fees_flag
                })
                filing_type_code = Filing.FILINGS["affidavit"]["codes"].get(legal_type)
                filing_types.append({
                    "filingTypeCode": filing_type_code,
                    "waiveFees": waive_fees_flag
                })
        elif dissolution_type == "administrative":
            filing_types.append({
                "filingTypeCode": "NOFEE",
                "waiveFees": waive_fees_flag
            })
        elif dissolution_type == "delay":
            filing_type_code = Filing.FILINGS["dissolution"][dissolution_type]["codes"].get(legal_type)
            filing_types.append({
                "filingTypeCode": filing_type_code,
                "futureEffective": ListFilingResource.is_future_effective_filing(filing_json),
                "priority": priority_flag,
                "waiveFees": waive_fees_flag
            })
        return filing_types

    @staticmethod
    def get_withdrawn_filing(filing: Filing) -> Filing:
        """Get withdrawn filing from NoW filing ID."""
        withdrawn_filing_id = filing.filing_json["filing"]["noticeOfWithdrawal"]["filingId"]
        withdrawn_filing = Filing.find_by_id(withdrawn_filing_id)
        return withdrawn_filing

    @staticmethod
    def link_now_and_withdrawn_filing(filing: Filing):
        """Add withdrawn filing ID to the NoW and set the withdrawal pending flag to True on the withdrawn filing."""
        withdrawn_filing = ListFilingResource.get_withdrawn_filing(filing)
        withdrawn_filing.withdrawal_pending = True
        withdrawn_filing.save()
        filing.withdrawn_filing_id = withdrawn_filing.id

    @staticmethod
    def unlink_now_and_withdrawn_filing(filing: Filing):
        """Set the withdrawal pending flag to False when a NoW is deleted."""
        withdrawn_filing = ListFilingResource.get_withdrawn_filing(filing)
        withdrawn_filing.withdrawal_pending = False
        withdrawn_filing.save()

    @staticmethod
    def create_invoice(business: Business,  # noqa: PLR0912, PLR0915
                       filing: Filing,
                       filing_types: list,
                       user_jwt: JwtManager,
                       payment_account_id: str | None = None) \
            -> tuple[int, dict, int]:
        """Create the invoice for the filing submission.

        Returns: {
            int: the paymentToken (id), or None
            dict: a dict of errors, or None
            int: the HTTPStatus error code, or None
        }
        """
        payment_svc_url = current_app.config.get("PAYMENT_SVC_URL")

        if filing.filing_type in CoreFiling.NEW_BUSINESS_FILING_TYPES:
            office_type = OfficeType.REGISTERED
            if filing.filing_type == Filing.FILINGS["registration"]["name"]:
                office_type = OfficeType.BUSINESS

            mailing_address = Address.create_address(
                filing.json["filing"][filing.filing_type]["offices"][office_type]["mailingAddress"])
            corp_type = filing.json["filing"][filing.filing_type]["nameRequest"].get(
                "legalType", Business.LegalTypes.BCOMP.value)

            try:
                business.legal_name = filing.json["filing"][filing.filing_type]["nameRequest"]["legalName"]
            except KeyError:
                business.legal_name = business.identifier
        elif filing.filing_type == Filing.FILINGS["conversion"]["name"]:
            if (mailing_address_json :=
                filing.json["filing"]["conversion"]
                    .get("offices", {})
                    .get("businessOffice", {}).get("mailingAddress", None)):
                mailing_address = Address.create_address(mailing_address_json)
            else:
                mailing_address = business.mailing_address.one_or_none()
            corp_type = business.legal_type if business.legal_type else \
                filing.json["filing"]["business"].get("legalType")
        # deal with withdrawing a new business filing
        elif business.identifier.startswith("T") and \
                filing.filing_type == Filing.FILINGS["noticeOfWithdrawal"]["name"]:
            mailing_address, corp_type, legal_name = \
                ListFilingResource._get_address_from_withdrawn_new_business_filing(business, filing)
            business.legal_name = legal_name
        else:
            mailing_address = business.mailing_address.one_or_none()
            corp_type = business.legal_type if business.legal_type else \
                filing.json["filing"]["business"].get("legalType")

            if filing.filing_type == Filing.FILINGS["transparencyRegister"]["name"]:
                corp_type = "BTR"

        payload = {
            "businessInfo": {
                "businessIdentifier": f"{business.identifier}",
                "corpType": f"{corp_type}",
                "businessName": f"{business.legal_name}"
            },
            "filingInfo": {
                "filingIdentifier": f"{filing.id}",
                "filingTypes": filing_types
            },
            "details": ListFilingResource.details_for_invoice(business.identifier, corp_type)
        }

        # mailing_address may not be available for the migrated businesses from COLIN
        if mailing_address:
            payload["businessInfo"]["contactInfo"] = {
                "city": mailing_address.city,
                "postalCode": mailing_address.postal_code,
                "province": mailing_address.region,
                "addressLine1": mailing_address.street,
                "country": mailing_address.country
            }
        folio_number = filing.json["filing"]["header"].get("folioNumber", None)
        if folio_number:
            payload["filingInfo"]["folioNumber"] = folio_number

        if user_jwt.validate_roles(request_ctx.current_user, [STAFF_ROLE]):
            special_role = UserRoles.staff
        elif user_jwt.validate_roles(request_ctx.current_user, [SYSTEM_ROLE]):
            special_role = UserRoles.system
        else:
            special_role = None

        if special_role:
            account_info = {}
            routing_slip_number = get_str(filing.filing_json, "filing/header/routingSlipNumber")
            if routing_slip_number:
                account_info["routingSlip"] = routing_slip_number
            bcol_account_number = get_str(filing.filing_json, "filing/header/bcolAccountNumber")
            if bcol_account_number:
                account_info["bcolAccountNumber"] = bcol_account_number
            dat_number = get_str(filing.filing_json, "filing/header/datNumber")
            if dat_number:
                account_info["datNumber"] = dat_number

            if account_info:
                payload["accountInfo"] = account_info
        try:
            token = user_jwt.get_token_auth_header()
            headers = {"Authorization": "Bearer " + token,
                       "Content-Type": "application/json"}
            add_account_linking_key_header(headers)
            headers.update(_pay_account_header())
            current_app.logger.debug(f"Pay api call - url: {payment_svc_url}, payload: {payload}")
            rv = requests.post(url=payment_svc_url,
                               json=payload,
                               headers=headers,
                               timeout=20.0)
            current_app.logger.debug(f"Pay api call - result: {rv}")
        except (exceptions.ConnectionError, exceptions.Timeout) as err:
            current_app.logger.error(
                f"Payment connection failure for {business.identifier}: filing:{filing.id} err: {err!r}")
            return {"message": "unable to create invoice for payment."}, HTTPStatus.PAYMENT_REQUIRED

        if rv.status_code in (HTTPStatus.OK, HTTPStatus.CREATED):
            pid = rv.json().get("id")
            filing.payment_token = pid
            filing.payment_status_code = rv.json().get("statusCode", "")
            # use the specified payment account from pay-api which would be vendor account for linked accounts
            paying_account_id = (rv.json().get("paymentAccount") or {}).get("accountId") or payment_account_id
            filing.payment_account = paying_account_id
            # the payer is the submitter
            filing.submitter_roles = special_role or UserRoles.public_user

            filing.save()
            return {"isPaymentActionRequired": rv.json().get("isPaymentActionRequired", False)}, HTTPStatus.CREATED

        if rv.status_code in (HTTPStatus.BAD_REQUEST, HTTPStatus.PAYMENT_REQUIRED):
            # Set payment error type used to retrieve error messages from pay-api
            error_type = rv.json().get("type")
            filing.payment_status_code = error_type
            filing.save()

            return {"payment_error_type": error_type,
                    "message": rv.json().get("detail")}, HTTPStatus.PAYMENT_REQUIRED

        return {"message": "unable to create invoice for payment."}, HTTPStatus.PAYMENT_REQUIRED

    @staticmethod
    def set_effective_date(business: Business, filing: Filing):
        """Set the effective date of the Filing."""
        filing_type = filing.filing_json["filing"]["header"]["name"]
        if filing_type == "changeOfAddress" and business.legal_type != Business.LegalTypes.COOP.value:
            effective_date = LegislationDatetime.tomorrow_one_minute_after_midnight()
            effective_date_utc = LegislationDatetime.as_utc_timezone(effective_date)
            filing_json_update = copy.deepcopy(filing.filing_json)
            filing_json_update["filing"]["header"]["futureEffectiveDate"] = effective_date_utc.isoformat()
            filing._filing_json = filing_json_update  # pylint: disable=protected-access;
            filing.effective_date = effective_date
            filing.save()

    @staticmethod
    def set_agm_extension_result(business: Business, filing: Filing):
        """Write the extension the rules grant into a submitted agmExtension filing.

        The api owns extensionDuration, totalApprovedExt and expireDateApprovedExt, so a form that still runs
        older rules cannot store a different extension than the one the validator allowed.
        """
        if filing.filing_type != Filing.FILINGS["agmExtension"]["name"]:
            return
        filing_json_update = copy.deepcopy(filing.filing_json)
        if set_granted_extension(business, filing_json_update["filing"]["agmExtension"]):
            filing._filing_json = filing_json_update  # pylint: disable=protected-access;
            filing.save()

    @staticmethod
    def is_future_effective_filing(filing_json: dict) -> bool:
        """Return True if the filing is a FED."""
        is_future_effective = False
        effective_date = datetime.fromisoformat(filing_json["filing"]["header"]["effectiveDate"]) \
            if filing_json["filing"]["header"].get("effectiveDate", None) else None
        if effective_date:
            is_future_effective = effective_date > datetime.utcnow().replace(tzinfo=UTC)
        return is_future_effective

    @staticmethod
    def delete_uploaded_file(file_key: str):
        """Delete an uploaded file from the DRS based on the file key shape.

        DRS-backed keys are "{documentClass}-{documentServiceId}", e.g. "COOP-DS0000101951";
        """
        if re.match(r"^([A-Z]+)-(DS\d+)$", file_key):
            doc_service.delete_document(Document(file_key=file_key))


    @staticmethod
    def delete_uploaded_documents(filing_type: str, filing_json: dict):
        """Delete the filing's uploaded files from the DRS."""
        if (filing_type == Filing.FILINGS["incorporationApplication"].get("name")
                and (cooperative := filing_json
                     .get("filing", {})
                     .get("incorporationApplication", {})
                     .get("cooperative", None))) or \
            (filing_type == Filing.FILINGS["alteration"].get("name")
                and (cooperative := filing_json
                     .get("filing", {})
                     .get("alteration", {}))):
            if rules_file_key := cooperative.get("rulesFileKey", None):
                ListFilingResource.delete_uploaded_file(rules_file_key)
            if memorandum_file_key := cooperative.get("memorandumFileKey", None):
                ListFilingResource.delete_uploaded_file(memorandum_file_key)
        elif filing_type == Filing.FILINGS["dissolution"].get("name") \
                and (affidavit_file_key := filing_json
                     .get("filing", {})
                     .get("dissolution", {})
                     .get("affidavitFileKey", None)):
            ListFilingResource.delete_uploaded_file(affidavit_file_key)
        elif filing_type == Filing.FILINGS["courtOrder"].get("name"):
            ListFilingResource.delete_court_order_files(filing_json)
        elif filing_type == Filing.FILINGS["continuationIn"].get("name"):
            ListFilingResource.delete_continuation_in_files(filing_json)

    @staticmethod
    def delete_court_order_files(filing_json: dict):
        """Delete court order files from DRS."""
        if file_key := filing_json.get("filing", {}).get("courtOrder", {}).get("fileKey", None):
            ListFilingResource.delete_uploaded_file(file_key)
        elif files := filing_json.get("filing", {}).get("courtOrder", {}).get("files", []):
            for file in files:
                if (file_key := file.get("fileKey")):
                    ListFilingResource.delete_uploaded_file(file_key)

    @staticmethod
    def delete_continuation_in_files(filing_json: dict):
        """Delete continuation in files from DRS."""
        continuation_in = filing_json.get("filing", {}).get("continuationIn", {})

        # Delete affidavit file
        if affidavit_file_key := continuation_in.get("foreignJurisdiction", {}).get("affidavitFileKey", None):
            ListFilingResource.delete_uploaded_file(affidavit_file_key)

        # Delete authorization file(s)
        authorization_files = continuation_in.get("authorization", {}).get("files", [])
        for file in authorization_files:
            if auth_file_key := file.get("fileKey", None):
                ListFilingResource.delete_uploaded_file(auth_file_key)

    @staticmethod
    def details_for_invoice(business_identifier: str, corp_type: str):
        """Generate details for invoice."""
        # Avoid temporary identifiers.
        if not business_identifier or business_identifier.startswith("T"):
            return []
        return [
            {
                "label": "Registration Number:" if corp_type in ("SP", "GP") else "Incorporation Number:",
                "value": f"{business_identifier}"
            }
        ]

    @staticmethod
    def modify_filing_json(filing_json, filing: Filing = None):
        """Modify filing json values if needed."""
        # Trim leading/trailing whitespace from all string fields
        ListFilingResource._trim_strings(filing_json)

        filing_type = filing_json["filing"]["header"]["name"]
        if (filing_type == Filing.FILINGS["continuationIn"].get("name") and
            filing and filing.status == Filing.Status.APPROVED.value
        ):
            filing_json["filing"][filing_type]["isApproved"] = True

            # Once approved, user cannot change continuation in authorization details
            if expro_business := filing.filing_json["filing"][filing_type].get("business"):
                filing_json["filing"][filing_type]["business"] = expro_business
            filing_json["filing"][filing_type]["authorization"] = \
                filing.filing_json["filing"][filing_type]["authorization"]
            filing_json["filing"][filing_type]["nameRequest"] = \
                filing.filing_json["filing"][filing_type]["nameRequest"]
            filing_json["filing"][filing_type]["foreignJurisdiction"] = \
                filing.filing_json["filing"][filing_type]["foreignJurisdiction"]

    @staticmethod
    def _trim_strings(node):
        """Recursively trim leading/trailing whitespace from all string values in place."""
        if isinstance(node, dict):
            for key, value in node.items():
                if isinstance(value, str):
                    node[key] = value.strip()
                elif isinstance(value, dict | list):
                    ListFilingResource._trim_strings(value)
        elif isinstance(node, list):
            for i, value in enumerate(node):
                if isinstance(value, str):
                    node[i] = value.strip()
                elif isinstance(value, dict | list):
                    ListFilingResource._trim_strings(value)
        return node

    @staticmethod
    def submit_filing_for_review(business: Business | RegistrationBootstrap, filing: Filing):
        """Submit filing for review."""
        filing_data = filing.filing_json["filing"][filing.filing_type]
        submission_date = datetime.utcnow()
        if filing.status == Filing.Status.DRAFT.value:
            review = Review()
            review.filing_id = filing.id
            review.status = ReviewStatus.AWAITING_REVIEW
            review.creation_date = submission_date
        else:
            review = Review.get_review(filing.id)
            review.status = ReviewStatus.RESUBMITTED

            review_result = ReviewResult.get_last_review_result(filing.id)
            review_result.submission_date = submission_date  # track when did user responded to this change request
            review.review_results.append(review_result)

        review.nr_number = filing_data.get("nameRequest", {}).get("nrNumber")
        review.identifier = filing_data.get("foreignJurisdiction", {}).get("identifier")
        review.contact_email = filing_data.get("contactPoint", {}).get("email")
        review.submission_date = submission_date
        review.save()

        filing.submit_filing_to_awaiting_review(submission_date)

        if flags.is_on("enable-sandbox"):
            # sandbox continuation in application auto approval
            if filing.filing_type == "continuationIn" and filing.status == Filing.Status.AWAITING_REVIEW.value:
                ListFilingResource._sandbox_auto_approval_continuation_in(filing)
            current_app.logger.info(f"Skipping email notification in sandbox for filing {filing.id}")
            return

        ListFilingResource._publish_review_email(business, filing, review)

    @staticmethod
    def _publish_review_email(business: Business | RegistrationBootstrap | None, filing: Filing, review: Review):
        """Tell the emailer the filing reached the review status."""
        publish_to_queue(
            data={"email": {"filingId": filing.id, "type": filing.filing_type, "option": review.status.name}},
            subject=current_app.config.get("BUSINESS_EMAILER_TOPIC"),
            identifier=business.identifier if business else None,
            event_type=None,
            message_id=None,
            is_wrapped=False
        )

    @staticmethod
    def is_agm_extension_for_review(filing: Filing) -> bool:
        """Return True when the AGM Extension request is decided by staff."""
        return (filing.filing_type == CoreFiling.FilingTypes.AGMEXTENSION.value
                and filing.status == Filing.Status.DRAFT.value
                and filing.source != Filing.Source.COLIN.value
                and is_agm_extension_staff_review_enabled())

    @staticmethod
    def submit_agm_extension_for_review(business: Business, filing: Filing, payment_account_id: str | None):
        """Open the review of the AGM Extension request, then create its invoice.

        The request goes PENDING with its invoice like any filing. The pay queue finds the open review when the
        payment lands and holds the request at AWAITING_REVIEW instead of completing it, so staff only see paid
        requests. The review is written before the invoice so it is there when that payment message arrives.
        """
        submission_date = datetime.utcnow()
        eligibility = get_agm_extension_eligibility(
            business, filing.filing_json["filing"]["agmExtension"], LegislationDatetime.datenow())
        warnings = get_eligibility_failures(filing.filing_json, eligibility)

        review = Review()
        review.filing_id = filing.id
        review.identifier = business.identifier
        review.status = ReviewStatus.AWAITING_REVIEW
        review.creation_date = submission_date
        review.submission_date = submission_date
        review.contact_email = ListFilingResource._get_business_contact_email(business.identifier)
        review.meta = {
            "eligibility": {**eligibility, "reasons": [reason.value for reason in eligibility["reasons"]]},
            "warnings": warnings,
            "goodStanding": business.good_standing
        }
        review.save()

        filing_types = ListFilingResource.get_filing_types(business, filing.filing_json)
        pay_msg, pay_code = ListFilingResource.create_invoice(business, filing, filing_types, jwt, payment_account_id)
        if pay_code != HTTPStatus.CREATED:
            # no invoice, so the request stays a draft that can be submitted again, without a review
            db.session.delete(review)
            db.session.commit()
            reply = filing.json
            reply["errors"] = [pay_msg, ]
            return jsonify(reply), pay_code

        ListFilingResource._publish_review_email(business, filing, review)

        reply = filing.json
        reply["filing"]["header"].update({**pay_msg, "reviewId": review.id})
        if warnings:
            reply["warnings"] = warnings
        return jsonify(reply), (HTTPStatus.CREATED if (request.method == "POST") else HTTPStatus.ACCEPTED)

    @staticmethod
    def _get_business_contact_email(identifier: str) -> str | None:
        """Return the email of the business contact in auth, where the emails for the business are sent."""
        try:
            contact_info = requests.get(
                f'{current_app.config.get("AUTH_SVC_URL")}/entities/{identifier}',
                headers={"Authorization": f"Bearer {AccountService.get_bearer_token()}"},
                timeout=20.0
            )
            contacts = contact_info.json().get("contacts")
        except exceptions.RequestException:
            current_app.logger.exception(f"Unable to get the contact of {identifier} from auth")
            return None

        return contacts[0].get("email") if contacts else None

    @staticmethod
    def _get_address_from_withdrawn_new_business_filing(business: Business, filing: Filing):
        if filing.filing_type != CoreFiling.FilingTypes.NOTICEOFWITHDRAWAL.value:
            return None, None, None
        withdrawn_filing = ListFilingResource.get_withdrawn_filing(filing)
        if withdrawn_filing.filing_type in CoreFiling.NEW_BUSINESS_FILING_TYPES:
            office_type = OfficeType.REGISTERED
            if withdrawn_filing.filing_type == Filing.FILINGS["registration"]["name"]:
                office_type = OfficeType.BUSINESS

            mailing_address = Address.create_address(
                withdrawn_filing.json["filing"][withdrawn_filing.filing_type]["offices"][office_type]["mailingAddress"])
            corp_type = withdrawn_filing.json["filing"][withdrawn_filing.filing_type]["nameRequest"].get(
                "legalType", Business.LegalTypes.BCOMP.value)

            try:
                legal_name = withdrawn_filing.json["filing"][withdrawn_filing.filing_type]["nameRequest"]["legalName"]
            except KeyError:
                legal_name = business.identifier

            return mailing_address, corp_type, legal_name
        return None, None, None

    @staticmethod
    def _sandbox_auto_approval_continuation_in(filing: Filing) -> None:
        """Auto-approve continuation in filings in sandbox mode."""
        current_app.logger.info(f"Auto-approving {filing.filing_type} filing, id: {filing.id} in sandbox environment")
        review = Review.get_review(filing.id)
        review.status = ReviewStatus.APPROVED
        review_result = ReviewResult()
        review_result.status = ReviewStatus.APPROVED
        review_result.comments = "Auto-approved in sandbox environment"
        review_result.review_id = review.id
        review.review_results.append(review_result)
        review.save()
        filing.set_review_decision(Filing.Status.APPROVED.value)
