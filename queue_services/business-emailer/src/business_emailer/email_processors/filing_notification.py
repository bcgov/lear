# Copyright © 2019 Province of British Columbia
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
"""Email processing rules and actions corp filing notifications."""
from __future__ import annotations

import copy
from contextlib import suppress
from datetime import datetime

import pycountry
from flask import current_app
from jinja2 import Template

from business_common.utils import LegislationDatetime
from business_emailer.email_processors import (
    get_filing_info,
    get_filled_template,
    get_pdfs,
    get_recipient_from_auth,
    get_recipients,
    get_subject,
    get_user_email_from_auth,
)
from business_emailer.email_processors.util import (
    FILING_ATTACHMENTS,
    FILING_TITLE,
    FILING_TITLE_SHORT,
    NOT_AVAILABLE,
    OFFICE_NAME,
    get_legal_type_key,
)
from business_model.models import Business, CorpType, Filing, UserRoles


def _get_additional_info(filing: Filing) -> dict:
    """Populate any additional info required for a filing type."""
    additional_info = {}
    if filing.filing_type == "alteration":
        meta_data_alteration = filing.meta_data.get("alteration", {}) if filing.meta_data else {}
        additional_info["nameChange"] = "toLegalName" in meta_data_alteration
    elif filing.filing_type == "specialResolution":
        additional_info["nameChange"] = filing.filing_json["filing"].get("changeOfName")
        additional_info["rulesChange"] = bool(filing.filing_json["filing"].get("alteration", {}).get("rulesFileKey"))
    elif filing.filing_type == "correction":
        additional_info["nameChange"] = "requestTypeCd" in filing.filing_json["filing"]["correction"].get("nameRequest", {})
        additional_info["rulesChange"] = bool(filing.filing_json["filing"]["correction"].get("rulesFileKey"))
        additional_info["memorandumChange"] = bool(filing.filing_json["filing"]["correction"].get("memorandumFileKey"))
        additional_info["noaChange"] = (
            filing.meta_data and filing.meta_data.get("correction") and filing.meta_data["correction"].get("hasNoa", False)
        )

    return additional_info


def _get_additional_recipients(filing: Filing, token: str) -> str | None:
    """Get additional recipients for a filing type."""
    submitter_recipient_filings = [
        "alteration",
        "amalgamationOut",
        "changeOfRegistration",
        "changeOfLiquidators",
        "changeOfReceivers",
        "consentAmalgamationOut",
        "consentContinuationOut",
        "continuationOut",
        "dissolution",
        "specialResolution"
    ]
    is_staff_submitter = bool(filing.submitter_roles and UserRoles.staff in filing.submitter_roles)
    if filing.filing_type in submitter_recipient_filings:
        if is_staff_submitter:
            # when staff do filing documentOptionalEmail may contain completing party email
            return filing.filing_json["filing"]["header"].get("documentOptionalEmail")
        return get_user_email_from_auth(filing.filing_submitter.username, token)
    if filing.filing_type == "amalgamationApplication":
        # the Additional Email entered in Document Delivery gets every output
        return filing.filing_json["filing"]["header"].get("documentOptionalEmail")
    if filing.filing_type == "correction":
        return filing.filing_json["filing"]["header"].get("documentOptionalEmail")
    return None


def _get_attachments_and_extra_pdf_types(status: str, filing_type: str, filing: Filing, legal_type_key: str) -> tuple[list[str], list[str]]:
    """Get attachments for a filing type."""
    attachments = copy.deepcopy(FILING_ATTACHMENTS.get(legal_type_key, {}).get(filing_type, {}).get("attachments", []))
    extra_pdf_types = copy.deepcopy(FILING_ATTACHMENTS.get(legal_type_key, {}).get(filing_type, {}).get("extraPdfTypes", []))

    # filing sub type overrides attachments and extraPdfTypes if present
    if filing.filing_sub_type and (attachments_sub := copy.deepcopy(FILING_ATTACHMENTS.get(legal_type_key, {}).get(f"{filing_type}-{filing.filing_sub_type}", {}))):
        attachments = attachments_sub.get("attachments", [])
        extra_pdf_types = attachments_sub.get("extraPdfTypes", [])
    
    def _remove_from_list(list: list, value: str):
        """Remove the value from the list.
        Suppresses ValueError
        """
        with suppress(ValueError):
            list.remove(value)

    if filing_type not in Filing.TempCorpFilingType:
        # adjust attachments for some filings that have dynamic attachments based on the filing data
        additional_info = _get_additional_info(filing)
        if not additional_info.get("nameChange"):
            # remove con if in the attachments list
            _remove_from_list(attachments, "Certificate of Name Change")
            _remove_from_list(attachments, "Certificate of Name Change Correction")
            _remove_from_list(extra_pdf_types, "certificateOfNameChange")
            _remove_from_list(extra_pdf_types, "certificateOfNameCorrection")

        if not additional_info.get("rulesChange"):
            # remove cr if in the attachments list
            _remove_from_list(attachments, "Certified Rules")
            _remove_from_list(extra_pdf_types, "certifiedRules")
            
        if not additional_info.get("memorandumChange"):
            # remove cm if in the attachments list
            _remove_from_list(attachments, "Certified Memorandum")
            _remove_from_list(extra_pdf_types, "certifiedMemorandum")

        if filing.filing_type == "correction" and not additional_info.get("noaChange"):
            # NOA output conditional on what was corrected: set in the filer.
            _remove_from_list(attachments, "Notice of Articles")
            _remove_from_list(extra_pdf_types, "noticeOfArticles")

    if status != Filing.Status.COMPLETED.value:
        extra_pdf_types = []

    return attachments, extra_pdf_types


def _get_business_number_display(business: dict, filing_type: str, legal_type: str):
    """Return the formatted business number to display in the email."""
    business_number = None
    if len(business.get("taxId", "")) > 9:  # noqa: PLR2004
        # Only show if bn15 is saved, format for ux
        business_number = business["taxId"].replace("BC", " BC")

    # Coops do not get a BN so it will be omitted from the email
    # Dissolution emails the BN label will be omitted when there is none available (unlikely to happen in prod)
    if not business_number and legal_type != Business.LegalTypes.COOP.value and filing_type != "dissolution":
        business_number = NOT_AVAILABLE

    return business_number


def _get_datetime_str_display(date_str: str | None):
    """Return the formatted date string to display in the email."""
    if date_str:
        try:
            if "T" in date_str:
                date_time = LegislationDatetime.as_legislation_timezone(datetime.fromisoformat(date_str))
            else:
                # date-only strings are already in legislation timezone
                date_time = LegislationDatetime.as_legislation_timezone_from_date_str(date_str)
            return date_time.strftime("%B %-d, %Y")
        except Exception as err:
            current_app.logger.warning(err.with_traceback(None))


def _get_jurisdiction_display(country_code: str, region_code: str | None):
    """Return the formatted jurisdiction to display in the email."""
    country = pycountry.countries.get(alpha_2=country_code)
    jurisdiction = country.name if country else country_code
    if region_code and (region := pycountry.subdivisions.get(code=f"{country_code}-{region_code}")):
        jurisdiction = f"{region.name}, {jurisdiction}"
    return jurisdiction


def _get_out_filing_details(filing: Filing) -> dict | None:
    """Return details for continuation/amalgation out filings or their consent filings when applicable."""
    out_filing_info = {
        "amalgamationOut": {
            "action": "completed its amalgamation"
        },
        "consentAmalgamationOut": {
            "action": "amalgamate",
            "desc": "amalgamation"
        },
        "consentContinuationOut": {
            "action": "continue",
            "desc": "continuation"
        },
        "continuationOut": {
            "action": "continued"
        },
    }
    if filing.filing_type in out_filing_info:
        meta_details = filing.meta_data.get(filing.filing_type) or {}
        jurisdiction = _get_jurisdiction_display(meta_details.get("country") or "Unknown", meta_details.get("region"))
        return {
            "consent_expiry_date": _get_datetime_str_display(meta_details.get("expiry")),
            "consent_filing_desc": out_filing_info[filing.filing_type].get("desc"),
            "new_jurisdiction": jurisdiction,
            "out_action": out_filing_info[filing.filing_type].get("action"),
            "out_date": _get_datetime_str_display(meta_details.get("amalgamationOutDate") or meta_details.get("continuationOutDate")),
            "out_name": meta_details.get("legalName") or "Unknown"
        }


def _get_temp_business(filing: Filing, filing_data: dict, withdrawn_filing: Filing | None) -> dict | None:
    """Return the business details for a filing that has no business record yet (new business filings)."""
    if filing.filing_type in Filing.TempCorpFilingType:
        # For new business filings, the nameRequest contains relevant business details.
        # We overwrite the business info from the nameRequest and then set the identifier back to the temp reg id.
        business = filing_data.get("nameRequest")
        business["identifier"] = filing.temp_reg
        return business

    if withdrawn_filing:
        # For a withdrawn new business filing (IA, Amalgamation, Continuation In), the nameRequest on the
        # withdrawn filing contains the business details (NR name, or the primary/holding business name).
        business = withdrawn_filing.filing_json["filing"][withdrawn_filing.filing_type]["nameRequest"]
        business["identifier"] = withdrawn_filing.temp_reg
        if not business.get("legalName"):
            business["legalName"] = Business.BUSINESSES.get(business.get("legalType"), {}).get("numberedDescription")
        return business

    return None


def _get_filing_recipients(
    status: str, filing: Filing, withdrawn_filing: Filing | None, business_identifier: str, token: str
) -> str:
    """Return the recipients for the filing notification."""
    filing_type = filing.filing_type
    recipient_filing_type = None
    recipient_filing_json = filing.filing_json
    if filing_type in Filing.TempCorpFilingType or filing_type in ["changeOfRegistration", "correction", "dissolution"]:
        recipient_filing_type = filing_type
    elif withdrawn_filing and not filing.business_id:
        # withdrawn new business filing: notify the contacts on the withdrawn filing
        recipient_filing_type = withdrawn_filing.filing_type
        recipient_filing_json = withdrawn_filing.filing_json

    recipients = get_recipients(status, recipient_filing_json, token, recipient_filing_type)

    if filing_type == "dissolution" and (business_email := get_recipient_from_auth(business_identifier, token)):
        # dissolution also notifies the business contact email
        recipients = f"{recipients}, {business_email}" if recipients else business_email

    if additional_recipients := _get_additional_recipients(filing, token):
        recipients = f"{recipients}, {additional_recipients}"

    return recipients


def _get_withdrawal_details(filing: Filing, withdrawn_filing: Filing | None, withdrawal_date_time: str) -> dict:
    """Return the template details for a notice of withdrawal filing."""
    if not withdrawn_filing:
        return {}
    withdrawn_filing_name, _ = _get_filing_display_names(withdrawn_filing.filing_type, withdrawn_filing.filing_sub_type)
    return {
        # the withdrawn filing id is shown (instead of the incorporation number) for new business filings
        "filing_id": withdrawn_filing.id if not filing.business_id else None,
        "withdrawn_filing_name": withdrawn_filing_name,
        # the withdrawal takes effect when the notice of withdrawal filing is processed (its effective date)
        "withdrawal_date_time": withdrawal_date_time
    }


def _get_filing_display_names(filing_type: str, filing_subtype: str | None):
    """Return the filing display names for the given type and subtype."""
    filing_name, filing_name_short = FILING_TITLE.get(filing_type), FILING_TITLE_SHORT.get(filing_type)

    # check if this filing has different display names based on the filing subtype
    if filing_subtype:
        if isinstance(filing_name, dict):
            filing_name = filing_name.get(filing_subtype)
        if isinstance(filing_name_short, dict):
            filing_name_short = filing_name_short.get(filing_subtype)

    return filing_name, filing_name_short or filing_name


def _skip_email_check(status: str, filing: Filing, legal_type: str, filing_name: str, business_identifier: str) -> bool:
    """Determine if the email should be skipped."""
    invalid_status = (status not in [Filing.Status.COMPLETED.value, Filing.Status.PAID.value]
                      or (status == Filing.Status.PAID.value and not filing.is_future_effective))
    invalid_data = not legal_type or not filing_name or not business_identifier
    skipped_coop_filing_types = ["annualReport", "changeOfDirectors", "changeOfAddress"]
    invalid_coop_filing = legal_type == Business.LegalTypes.COOP.value and filing.filing_type in skipped_coop_filing_types
    # no email for delay, involuntary handled separately
    invalid_dissolution_filing = filing.filing_type == "dissolution" and filing.filing_sub_type in ["delay", "involuntary"]

    return invalid_status or invalid_data or invalid_coop_filing or invalid_dissolution_filing


def process(email_info: dict, token: str) -> dict | None:
    """Build the email the filing notification."""
    current_app.logger.debug("filing_notification: %s", email_info)
    filing_type, status = email_info["type"], email_info["option"]

    # get template vars from filing
    filing, business, leg_tmz_filing_date, leg_tmz_effective_date = get_filing_info(email_info["filingId"])

    filing_data = filing.json.get("filing", {}).get(filing_type, {})
    withdrawn_filing = Filing.find_by_id(filing.withdrawn_filing_id) if filing_type == "noticeOfWithdrawal" else None
    if not business:
        business = _get_temp_business(filing, filing_data, withdrawn_filing)

    legal_type = business.get("legalType")
    filing_name, filing_name_short = _get_filing_display_names(filing_type, filing.filing_sub_type)
    what_happens_next_name = filing_name_short if filing_type in ["dissolution", "amalgamationApplication"] else filing_name
    business_identifier = business.get("identifier")

    if _skip_email_check(status, filing, legal_type, filing_name, business_identifier):
        return

    dashboard_url = current_app.config.get("DASHBOARD_URL") + business_identifier

    is_future_effective_paid = filing.is_future_effective and status == Filing.Status.PAID.value
    if filing_type in Filing.TempCorpFilingType and is_future_effective_paid:
        business_identifier = NOT_AVAILABLE

    show_effective_date = filing.is_future_effective

    # businessName is added for FIRMs when legalName is set to the proprietor name or list of partners
    business_name = business.get("businessName") or business.get("legalName") or NOT_AVAILABLE
    legal_type_key = get_legal_type_key(legal_type)
    business_description = "Business"
    if corp_type := CorpType.find_by_id(legal_type):
        business_description: str = corp_type.full_desc.replace("BC ", "")

    business_number = _get_business_number_display(business, filing_type, legal_type)
    out_filing_details = _get_out_filing_details(filing) or {}
    withdrawal_details = _get_withdrawal_details(filing, withdrawn_filing, leg_tmz_effective_date)

    # get template and fill in parts
    filled_template = get_filled_template(filing.filing_type, is_future_effective_paid)

    # attachments and future attachments
    full_attachments_list, extra_pdf_types = _get_attachments_and_extra_pdf_types(status, filing_type, filing, legal_type_key)
    filing_attachment_name = full_attachments_list[0] if full_attachments_list else None
    pdfs = get_pdfs(token, business, filing, extra_pdf_types, filing_attachment_name)
    attachments_list = [pdf["fileName"].replace(".pdf", "") for pdf in pdfs]

    # render template with vars
    jnja_template: Template = Template(filled_template, autoescape=True)
    rendered_template = jnja_template.render(
        ar_date=filing_data.get("annualReportDate","")[:4],
        filing_date_time=leg_tmz_filing_date,
        effective_date_time=leg_tmz_effective_date,
        entity_dashboard_url=dashboard_url,
        filing_sub_type=filing.filing_sub_type,
        filing_type=filing_type,
        attachments_list=attachments_list,
        business_description=business_description,
        business_name=business_name,
        business_identifier=business_identifier,
        business_number=business_number,
        filing_name=filing_name,
        filing_name_short=filing_name_short,
        future_attachments_list=full_attachments_list,
        office_name=OFFICE_NAME.get(legal_type_key),
        number_description="Registration" if legal_type_key == "FIRM" else "Incorporation",
        show_effective_date=show_effective_date,
        what_happens_next_name=what_happens_next_name,
        # consent/continuation/amalgamation out values
        **out_filing_details,
        # notice of withdrawal values
        **withdrawal_details
    )

    # get recipients
    recipients = _get_filing_recipients(status, filing, withdrawn_filing, business_identifier, token)
    if not recipients:
        current_app.logger.error("No recipients found for filing notification email: %s", email_info)
        return

    # assign subject
    subject = get_subject(is_future_effective_paid, business_name, legal_type, filing_name, filing_name_short)
    if filing_type == "agmLocationChange":
        subject = f"{business_name} - {filing_name} approved"
    elif filing_type in ["consentAmalgamationOut", "consentContinuationOut"]:
        subject = f"{business_name} - {filing_name_short}"
    elif filing_type == "changeOfReceivers":
        subject = f"{business_name} - Confirmation of Receiver Change"
    elif filing_type == "noticeOfWithdrawal":
        subject = f"{business_name} - {withdrawal_details.get('withdrawn_filing_name')} Withdrawn"

    return {
        "recipients": recipients,
        "requestBy": "BCRegistries@gov.bc.ca",
        "content": {
            "subject": subject,
            "body": rendered_template,
            "attachments": pdfs
        }
    }
