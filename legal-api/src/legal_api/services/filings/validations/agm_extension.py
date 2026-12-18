# Copyright © 2023 Province of British Columbia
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
"""Validation for the Agm Extension filing."""
from datetime import date
from enum import Enum
from http import HTTPStatus
from typing import Final

from dateutil.relativedelta import relativedelta
from flask_babel import _ as babel

from business_common.utils.legislation_datetime import LegislationDatetime
from business_model.models import Business
from legal_api.errors import Error
from legal_api.services import flags
from legal_api.services.authz import AGM_EXTENSION_STAFF_REVIEW_FEATURE, is_new_feature_enabled
from legal_api.services.utils import get_bool, get_int, get_str

AGM_EXTENSION_PATH = "/filing/agmExtension"
EXPIRED_ERROR = "Allotted period to request extension has expired."


class IneligibleReason(str, Enum):
    """Reasons an AGM extension request cannot be granted."""

    REQUEST_PERIOD_EXPIRED = "REQUEST_PERIOD_EXPIRED"
    MAXIMUM_EXTENSION_REACHED = "MAXIMUM_EXTENSION_REACHED"


def validate(business: Business, filing: dict) -> Error | None:
    """Validate the AGM Extension filing."""
    if not business or not filing:
        return Error(HTTPStatus.BAD_REQUEST, [{"error": babel("A valid business and filing are required.")}])

    enabled_filings = flags.value("support-agm-extension-entities").split()
    if business.legal_type not in enabled_filings:
        return Error(HTTPStatus.FORBIDDEN,
                     [{"error": babel(f"{business.legal_type} does not support agm extension filing.")}])
    msg = []

    # A four-digit year is enforced by the schema; only the business-rule year range is checked here.
    agm_year_path: Final = "/filing/agmExtension/year"
    agm_year = get_int(filing, agm_year_path)

    if agm_year is not None:
        founding_year = (
            LegislationDatetime.as_legislation_timezone(business.founding_date).year
            if business.founding_date else None
        )

        if founding_year and agm_year < founding_year:
            msg.append({
                "error": "AGM year cannot be earlier than the incorporation year.",
                "path": agm_year_path
            })

    # The December 31 limit is built from the AGM year, so the extension rules need a valid one.
    if not msg:
        msg.extend(_validate_extension(business, filing))

    if msg:
        return Error(HTTPStatus.BAD_REQUEST, msg)

    return None


def get_original_agm_deadline(business: Business, agm_extension: dict) -> date:
    """Return the date the AGM is due before any extension."""
    if agm_extension.get("isFirstAgm"):
        founding_date = LegislationDatetime.as_legislation_timezone(business.founding_date).date()
        return founding_date + relativedelta(months=18)

    prev_agm_ref_date = date.fromisoformat(agm_extension["prevAgmRefDate"])
    year_end = date(int(agm_extension["year"]), 12, 31)
    return min(prev_agm_ref_date + relativedelta(months=15), year_end)


def get_current_agm_deadline(business: Business, agm_extension: dict) -> date:
    """Return the date the AGM is due now: the end of the extension already granted, or the original deadline."""
    if agm_extension.get("extReqForAgmYear"):
        return date.fromisoformat(agm_extension["expireDateCurrExt"])
    return get_original_agm_deadline(business, agm_extension)


def get_agm_extension_eligibility(business: Business, agm_extension: dict, request_date: date) -> dict:
    """Return whether the extension can be granted and, when it can, the extension to grant.

    One request grants up to 6 months, and the extensions for an AGM end at most 12 months after its original deadline.
    """
    max_grant_months: Final = 6
    max_total_months: Final = 12

    original_deadline = get_original_agm_deadline(business, agm_extension)
    latest_deadline = original_deadline + relativedelta(months=max_total_months)
    current_deadline = get_current_agm_deadline(business, agm_extension)

    reasons = []
    if request_date > current_deadline:
        reasons.append(IneligibleReason.REQUEST_PERIOD_EXPIRED)
    if current_deadline >= latest_deadline:
        reasons.append(IneligibleReason.MAXIMUM_EXTENSION_REACHED)
    if reasons:
        return {"eligible": False, "reasons": reasons}

    months_used = _get_whole_months(original_deadline, current_deadline)
    extension_duration = min(max_grant_months, max_total_months - months_used)
    total_approved_ext = months_used + extension_duration
    if current_deadline == original_deadline + relativedelta(months=months_used):
        # Whole months used: count from the original deadline, so a month end does not lose a day with each
        # extension (December 31, June 30, December 31 and not December 30).
        expire_date_approved_ext = original_deadline + relativedelta(months=total_approved_ext)
    else:
        expire_date_approved_ext = min(current_deadline + relativedelta(months=extension_duration), latest_deadline)

    return {
        "eligible": True,
        "reasons": reasons,
        "extensionDuration": extension_duration,
        "totalApprovedExt": total_approved_ext,
        "expireDateApprovedExt": expire_date_approved_ext.isoformat()
    }


def get_extension_to_date(business: Business, agm_extension: dict, expire_date: date) -> dict:
    """Return the extension that moves the AGM deadline to the given date.

    The months are counted the way the extension rules count them, and a part of a month counts as a whole month.
    """
    original_deadline = get_original_agm_deadline(business, agm_extension)
    current_deadline = get_current_agm_deadline(business, agm_extension)
    months_used = _get_whole_months(original_deadline, current_deadline)
    if current_deadline == original_deadline + relativedelta(months=months_used):
        # Whole months used: count from the original deadline, as the rules do, so a month end is not a day over.
        total_approved_ext = _get_months_rounded_up(original_deadline, expire_date)
    else:
        total_approved_ext = months_used + _get_months_rounded_up(current_deadline, expire_date)

    return {
        "extensionDuration": total_approved_ext - months_used,
        "totalApprovedExt": total_approved_ext,
        "expireDateApprovedExt": expire_date.isoformat()
    }


def _get_whole_months(start: date, end: date) -> int:
    """Return the whole months from start to end, or 0 when end is before start."""
    months = relativedelta(end, start)
    return max(months.years * 12 + months.months, 0)


def _get_months_rounded_up(start: date, end: date) -> int:
    """Return the months from start to end, counting a part of a month as a whole month."""
    months = _get_whole_months(start, end)
    return months + 1 if start + relativedelta(months=months) < end else months


def set_granted_extension(business: Business, agm_extension: dict) -> bool:
    """Write the extension the rules grant into the request, replacing the numbers the form sent.

    Returns False and leaves the request untouched when the rules grant nothing.
    """
    eligibility = get_agm_extension_eligibility(business, agm_extension, LegislationDatetime.datenow())
    if not eligibility["eligible"]:
        return False

    agm_extension["extensionDuration"] = eligibility["extensionDuration"]
    agm_extension["totalApprovedExt"] = eligibility["totalApprovedExt"]
    agm_extension["expireDateApprovedExt"] = eligibility["expireDateApprovedExt"]
    return True


def is_agm_extension_staff_review_enabled(user=None, account_id: str | None = None) -> bool:
    """Return True when AGM Extension requests are held for a staff decision.

    For the request's user and account, or for the user and account given. Sandbox has no staff to decide, so
    a request there is checked against the extension rules at submit.
    """
    return (is_new_feature_enabled(AGM_EXTENSION_STAFF_REVIEW_FEATURE, user, account_id)
            and not flags.is_on("enable-sandbox"))


def _validate_extension(business: Business, filing: dict) -> list:
    """Validate the request against the extension rules."""
    is_first_agm = get_bool(filing, f"{AGM_EXTENSION_PATH}/isFirstAgm")
    has_ext_req_for_agm_year = get_bool(filing, f"{AGM_EXTENSION_PATH}/extReqForAgmYear")

    if not is_first_agm and not get_str(filing, f"{AGM_EXTENSION_PATH}/prevAgmRefDate"):
        return [{"error": "Previous AGM date or a reference date is required.",
                 "path": f"{AGM_EXTENSION_PATH}/prevAgmRefDate"}]

    if has_ext_req_for_agm_year and not get_str(filing, f"{AGM_EXTENSION_PATH}/expireDateCurrExt"):
        return [{"error": "Expiry date for current extension is required.",
                 "path": f"{AGM_EXTENSION_PATH}/expireDateCurrExt"}]

    if is_agm_extension_staff_review_enabled():
        # staff decide on a request that fails the extension rules, so it is not refused here
        return []

    eligibility = get_agm_extension_eligibility(
        business, filing["filing"]["agmExtension"], LegislationDatetime.datenow())
    return get_eligibility_failures(filing, eligibility)


def get_eligibility_failures(filing: dict, eligibility: dict) -> list:
    """Return the extension rules the request fails, each with its message for the submitter."""
    is_first_agm = get_bool(filing, f"{AGM_EXTENSION_PATH}/isFirstAgm")
    has_ext_req_for_agm_year = get_bool(filing, f"{AGM_EXTENSION_PATH}/extReqForAgmYear")

    if not eligibility["eligible"]:
        if has_ext_req_for_agm_year:
            expired_path = f"{AGM_EXTENSION_PATH}/expireDateCurrExt"
        elif is_first_agm:
            expired_path = f"{AGM_EXTENSION_PATH}/isFirstAgm"
        else:
            expired_path = f"{AGM_EXTENSION_PATH}/prevAgmRefDate"
        errors = {
            IneligibleReason.REQUEST_PERIOD_EXPIRED: {"error": EXPIRED_ERROR, "path": expired_path},
            IneligibleReason.MAXIMUM_EXTENSION_REACHED: {
                "error": "Company has received the maximum 12 months of allowable extensions.",
                "path": f"{AGM_EXTENSION_PATH}/expireDateCurrExt"
            }
        }
        return [errors[reason] for reason in eligibility["reasons"]]

    # The extension granted is written by the api at submit (set_granted_extension), so the numbers the form
    # sent are not checked here.
    return []
