# Copyright © 2025 Province of British Columbia
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.
"""Hold a paid AGM Extension request for a staff decision.

The request is filed with its invoice like any filing. When the payment lands, business-pay asks legal-api
whether staff decide on it; if so the review is opened here and the filing is held at AWAITING_REVIEW instead
of going to the filer.
"""
import requests
from flask import current_app
from requests import exceptions

from business_account import AccountService
from business_common.utils.legislation_datetime import LegislationDatetime
from business_model.models import Business, Filing, Review, ReviewStatus, User
from legal_api.services.event_publisher import publish_to_queue
from legal_api.services.filings.validations.agm_extension import (
    get_agm_extension_eligibility,
    get_eligibility_failures,
    is_agm_extension_staff_review_enabled,
)

GRANTED_EXTENSION_KEYS = ("extensionDuration", "totalApprovedExt", "expireDateApprovedExt")


def hold_for_staff_review(filing: Filing) -> Review | None:
    """Return the review of the paid AGM Extension request, opening it and holding the filing when staff decide.

    Idempotent: a request already held returns its review. None when the request is not for staff, so it
    completes as any filing.
    """
    if review := Review.get_review(filing.id):
        return review
    if not needs_staff_review(filing):
        return None

    business = Business.find_by_internal_id(filing.business_id)
    agm_extension = filing.filing_json["filing"]["agmExtension"]
    # the rules are applied as of the day the request was submitted, not the day it was paid
    submission_date = filing.filing_date
    eligibility = get_agm_extension_eligibility(
        business, agm_extension, LegislationDatetime.as_legislation_timezone(submission_date).date())
    warnings = get_eligibility_failures(filing.filing_json, eligibility)

    review = Review()
    review.filing_id = filing.id
    review.identifier = business.identifier
    review.status = ReviewStatus.AWAITING_REVIEW
    review.creation_date = submission_date
    review.submission_date = submission_date
    review.contact_email = get_business_contact_email(business.identifier)
    review.meta = {
        "eligibility": {**eligibility, "reasons": [reason.value for reason in eligibility["reasons"]]},
        "warnings": warnings,
        "goodStanding": business.good_standing
    }
    review.save()
    filing.hold_for_review()

    publish_to_queue(
        data={"email": {"filingId": filing.id, "type": filing.filing_type, "option": review.status.name}},
        subject=current_app.config.get("BUSINESS_EMAILER_TOPIC"),
        identifier=business.identifier,
        event_type=None,
        message_id=None,
        is_wrapped=False
    )
    return review


def needs_staff_review(filing: Filing) -> bool:
    """Return True when staff decide on the AGM Extension request.

    The item is read for the submitter and the account that filed, as at submit. A request that carries no
    granted extension (the rules refused it at submit, so it was filed for staff) is held whatever the item
    says now, since the filer has nothing to apply.
    """
    agm_extension = filing.filing_json["filing"]["agmExtension"]
    if not all(key in agm_extension for key in GRANTED_EXTENSION_KEYS):
        return True
    return is_agm_extension_staff_review_enabled(User.find_by_id(filing.submitter_id), filing.payment_account)


def get_business_contact_email(identifier: str) -> str | None:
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
