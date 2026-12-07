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
"""This module contains all of the Entity Email specific processors.

Processors hold the business logic for how an email is interpreted and sent.
"""
from __future__ import annotations

import base64
import re
from http import HTTPStatus
from pathlib import Path

import requests
from flask import current_app

from business_common.utils.relationship_party import PARTY_SHAPE_FILING_TYPES, get_parties
from business_emailer.services import flags
from business_model.models import Business, Filing
from business_model.utils.legislation_datetime import LegislationDatetime


def get_filing_info(filing_id: str) -> tuple[Filing, dict, dict, str, str]:
    """Get filing info for the email."""
    filing = Filing.find_by_id(filing_id)
    business_json = None
    if filing.business_id:
        business = Business.find_by_internal_id(filing.business_id)
        business_json = business.json()
        if business.legal_type in ("SP", "GP"):
            business_json["businessName"] = business.legal_name  # `legalName` in json would be replaced for firms

    # payment date if available otherwise filing date
    leg_tmz_filing_date = LegislationDatetime.format_as_report_string(
        filing.payment_completion_date if filing.payment_completion_date else filing.filing_date)

    leg_tmz_effective_date = LegislationDatetime.format_as_report_string(filing.effective_date)

    return filing, business_json, leg_tmz_filing_date, leg_tmz_effective_date


def get_party_emails(parties: list[dict], roles: list[str]) -> list[str]:
    """Return the emails for the specified party types."""
    recipients = []
    for party in parties:
        for role in party["roles"]:
            if role["roleType"] in roles and (email := party["officer"].get("email")):
                recipients.append(email)
                break

    return recipients


def get_recipients(option: str, filing_json: dict, token: str | None = None, filing_type: str | None = None) -> str:
    """Get the recipients for the email output."""
    recipients = ""
    identifier = filing_json["filing"]["business"]["identifier"]
    is_coop = identifier.startswith("CP")

    if filing_type and (filing_data := filing_json["filing"].get(filing_type)):
        # add filing contact point email
        recipients = filing_data.get("contactPoint", {}).get("email", "") or ""

        # add relevant party emails
        # FUTURE: after amalg and continuation have completing party removed 'temp_logic' can be removed
        # NB: amalgamation also sends to the completing party on COMPLETED (all emails shown in Document Delivery)
        temp_logic = ((filing_type == "continuationIn" and option in ["PAID", "bn"])
                      or (filing_type == "amalgamationApplication" and option in ["PAID", "COMPLETED", "bn"]))
        is_coop_incorp_paid = is_coop and filing_type == "incorporationApplication" and option == "PAID"
        is_valid_filing = filing_type in ["changeOfRegistration", "registration", "correction", "dissolution"]
        # only the party-shape filings convert relationships; corrections keep their parties-only recipients
        parties = get_parties(filing_data) if filing_type in PARTY_SHAPE_FILING_TYPES else filing_data.get("parties")
        if ((temp_logic or is_coop_incorp_paid or is_valid_filing)
            and parties
            and (party_emails := get_party_emails(parties, ["Completing Party", "Custodian", "Partner", "Proprietor"]))
        ):
            recipients = f"{recipients}, {', '.join(party_emails)}"

    else:
        recipients = get_recipient_from_auth(identifier, token)

    return recipients


def get_recipient_from_auth(identifier: str, token: str) -> str:
    """Get the recipients for the email output from auth."""
    headers = {
        "Accept": "application/json",
        "Authorization": f"Bearer {token}"
    }

    contact_info = requests.get(
        f'{current_app.config.get("AUTH_URL")}/entities/{identifier}',
        headers=headers
    )
    contacts = (contact_info.json()).get("contacts")

    if not contacts:
        current_app.logger.error("Queue Error: No email in business (%s) profile to send output to.", identifier, exc_info=True)
        raise Exception

    return contacts[0]["email"]


def get_unaffiliated_invite(identifier: str, token: str) -> dict | None:
    """Create/refresh the SAF (simplified account flow) invitation for a business with no account affiliation.

    - 201: return {"contextUrl", "recipientEmail"} (the entity lookup 403s for unaffiliated businesses)
    - 409: already affiliated, return None
    - any other response or error: log and return None so the caller falls back to the dashboard link
    """
    headers = {
        "Accept": "application/json",
        "Authorization": f"Bearer {token}"
    }
    url = f'{current_app.config.get("AUTH_URL")}/affiliationInvitations/unaffiliated/{identifier}'
    timeout = int(current_app.config.get("ACCOUNT_SVC_TIMEOUT") or 20)
    try:
        # preset None: link lands on the default login page (all identity providers), not the BCSC-only SAF page
        payload = {"sendEmail": False, "preset": None}
        res = requests.post(url, json=payload, headers=headers, timeout=timeout)
        if res.status_code == HTTPStatus.CONFLICT:
            return None
        if res.status_code == HTTPStatus.CREATED:
            invite = res.json()
            if invite.get("contextUrl") and invite.get("recipientEmail"):
                return invite
        current_app.logger.error(
            "Queue Error: Unaffiliated invite for business (%s) failed: %s %s", identifier, res.status_code, res.text)
    except Exception:
        current_app.logger.error("Queue Error: Unaffiliated invite request for business (%s) failed.", identifier, exc_info=True)
    return None


def get_user_email_from_auth(user_name: str, token: str) -> str:
    """Get user email from auth."""
    user_info = get_user_from_auth(user_name, token)
    contacts = (user_info.json()).get("contacts")

    if not contacts:
        return user_info.json().get("email")  # idir user
    return contacts[0]["email"]


def get_user_from_auth(user_name: str, token: str) -> requests.Response:
    """Get user from auth."""
    headers = {
        "Accept": "application/json",
        "Authorization": f"Bearer {token}"
    }

    user_info = requests.get(
        f'{current_app.config.get("AUTH_URL")}/users/{user_name}',
        headers=headers
    )
    return user_info


def get_account_by_affiliated_identifier(identifier: str, token: str):
    """Return the account affiliated to the business."""
    auth_url = current_app.config.get("AUTH_URL")
    url = f"{auth_url}/orgs?affiliation={identifier}"
    headers = {
        "Accept": "application/json",
        "Authorization": f"Bearer {token}"
    }

    res = requests.get(url, headers=headers)
    try:
        return res.json()
    except Exception:
        current_app.logger.error("Failed to get response")
        return None


def get_org_id_for_temp_identifier(identifier, token: str) -> int:
    """Get org id from auth for the specific identifier."""
    account_response = get_account_by_affiliated_identifier(identifier, token)
    orgs = account_response.get("orgs")
    if not orgs or len(orgs) == 0:
        additional_info = ""
        if identifier.startswith("T"):
            additional_info = ("This is likely due to the temp identifier being removed from the account."
                        "It should work on queue retry (with the business identifier).")
        
        current_app.logger.error(f"Queue Error: No account in auth for identifier {identifier}. {additional_info}")
        raise Exception
    return orgs[0].get("id")  # Temp identifer cannot be present in more than one account


NEW_NOTIFY_TEMPLATES_FLAG = "enable-new-notify-email-templates"
NEW_NOTIFY_TEMPLATES_DIR = "v2"


def get_template_path(relative_path: str) -> Path:
    """Return the path of a template, preferring its new-notify variant when the flag is on.

    The new notify service renders markdown per CommonMark, so a single newline no longer
    breaks a line. Templates under ``{TEMPLATE_PATH}/v2`` use markdown hard breaks for it,
    while the originals keep working with the legacy service. A template without a v2
    variant falls back to the original.
    """
    base = Path(current_app.config.get("TEMPLATE_PATH"))
    if flags.is_on(NEW_NOTIFY_TEMPLATES_FLAG):
        variant = base / NEW_NOTIFY_TEMPLATES_DIR / relative_path
        if variant.is_file():
            return variant
    return base / relative_path


def substitute_template_parts(template_code: str, file_type = "html") -> str:
    """Substitute template parts in main template.

    Template parts are marked by [[partname.{file_type}]] in templates.

    This functionality is restricted by:
    - Markup must be exactly [[partname.{file_type}]] and have no extra spaces around the file name.
    - Some nesting is supported: earlier templates can include later templates. Hence, the order of
      template parts, below, is important.
    - Do not comment out template parts as they may be replaced anyway!
    """
    if file_type == "md":
        template_parts = [
            "attachments",
            "business-number",
            "business-registry-footer",
            "business-tombstone",
            "business-tombstone-basic",
            "business-tombstone-out-filing",
            "consent",
            "consent-next-steps",
            "continuation-application-details",
            "out-details",
            "what-happens-next"
        ]
    else:
        template_parts = [
            "business-dashboard-link",
            "business-dashboard-link-alt",
            "business-info",
            "business-information",
            "reg-business-info",
            "cra-notice",
            "nr-footer",
            "footer",
            "header",
            "initiative-notice",
            "logo",
            "pdf-notice",
            "divider",
            "8px",
            "16px",
            "20px",
            "24px",
            "whitespace-16px",
            "whitespace-24px",
            "style"
        ]

    # substitute template parts - marked up by [[filename]]
    for template_part in template_parts:
        template_part_code = get_template_path(f"common/{template_part}.{file_type}").read_text(encoding="utf-8")
        template_code = template_code.replace(f"[[{template_part}.{file_type}]]", template_part_code)

    return template_code


def get_filing_document(business_identifier, filing_id, document_type, token, regenerate=False):
    """Get the filing documents."""
    headers = {
        "Accept": "application/pdf",
        "Authorization": f"Bearer {token}"
    }

    params = {"regenerate": regenerate}
    document = requests.get(
        f'{current_app.config.get("LEGAL_API_URL")}/businesses/{business_identifier}/filings/{filing_id}'
        f'/documents/{document_type}', headers=headers, params=params
    )

    if document.status_code not in [HTTPStatus.OK, HTTPStatus.CREATED]:
        current_app.logger.error("Failed to get %s pdf for filing: %s", document_type, filing_id)
        return None
    try:
        filing_pdf_encoded = base64.b64encode(document.content)
        return filing_pdf_encoded
    except Exception:
        current_app.logger.error("Failed to get document response")
        return None


def get_filled_template(filing_type: str, is_future_effective_paid: bool):
    """Return the filled email template for the filing type."""
    file_name = f"{filing_type}-future.md" if is_future_effective_paid else f"{filing_type}.md"
    template = get_template_path(file_name).read_text()

    return substitute_template_parts(template, "md")


def get_subject(is_future_effective_paid: bool, business_name: str, legal_type: str, filing_name: str, filing_name_short: str) -> str:
    """Return the subject for the email."""
    if is_future_effective_paid:
        if not business_name or business_name == "Not Available":
            # assume its numbered
            numbered_description = Business.BUSINESSES.get(legal_type, {}).get("numberedDescription")
            return f"{numbered_description} - {filing_name} Filed"

        return f"{business_name} - {filing_name} Filed"

    return f"{business_name} - Successful {filing_name_short}"


def _add_filing_document_pdf(  # noqa: PLR0913
    pdfs: list[dict],
    attach_order: int,
    document_type: str,
    token: str,
    business: dict,
    filing: Filing,
    file_attachment_name: str | None = None,
    regenerate=False
):
    """Add the specified filing document pdf to the pdfs list."""
    # File name
    if not (file_name := file_attachment_name):
        file_name = (document_type[0].upper() + " ".join(re.findall("[a-zA-Z][^A-Z]*", document_type[1:]))).replace(" Of ", " of ")

    if document_type == "annualReport" and (ar_date := filing.filing_json["filing"].get("annualReport", {}).get("annualReportDate")):
        file_name = f"{ar_date[:4]} {file_name}"

    if (filing.filing_type in ["dissolution", "amalgamationApplication"]
            and business.get("legalType") == Business.LegalTypes.COOP.value
            and document_type in ["affidavit", "specialResolution"]):
        # coop dissolution/amalgamation affidavit and special resolution attachments are certified copies
        file_name = f"Certified {file_name}"

    # Get pdf and add it to the list
    filing_pdf_encoded = get_filing_document(business["identifier"], filing.id, document_type, token, regenerate=regenerate)
    if filing_pdf_encoded:
        pdfs.append(
            {
                "fileName": f"{file_name}.pdf",
                "fileBytes": filing_pdf_encoded.decode("utf-8"),
                "fileUrl": "",
                "attachOrder": str(attach_order)
            }
        )
        attach_order += 1

    return attach_order


def get_pdfs(  # noqa: PLR0913
    token: str,
    business: dict,
    filing: Filing,
    extra_pdf_type_list: list[str],
    filing_attachment_name: str | None,
    regenerate=False
) -> list:
    """Get the pdfs for the filing output."""
    pdfs = []
    attach_order = 1
    filings_with_unimplemented_outputs = ["agmLocationChange", "amalgamationOut", "consentAmalgamationOut", "continuationOut"]
    receipt_only_sub_filings = [
        ("changeOfReceivers", "appointReceiver"),
        ("changeOfReceivers", "ceaseReceiver"),
        ("changeOfReceivers", "changeAddressReceiver"),
    ]

    filing_key = (filing.filing_type, filing.filing_sub_type)
    if filing.filing_type not in filings_with_unimplemented_outputs and filing_key not in receipt_only_sub_filings:
        # add filing application document
        attach_order = _add_filing_document_pdf(pdfs, attach_order, filing.filing_type, token, business, filing, filing_attachment_name, regenerate=regenerate)
    # add extra documents
    for pdf_type in extra_pdf_type_list:
        attachment_name = filing_attachment_name if filing.filing_type in filings_with_unimplemented_outputs else None
        attach_order = _add_filing_document_pdf(pdfs, attach_order, pdf_type, token, business, filing, attachment_name, regenerate=regenerate)
    # add receipt
    attach_order = _add_filing_document_pdf(pdfs, attach_order, "receipt", token, business, filing, regenerate=regenerate)
    return pdfs
