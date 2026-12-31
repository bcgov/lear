# Copyright © 2023 Province of British Columbia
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
"""Email processing rules and actions for AGM Extension notifications."""
from __future__ import annotations

import base64
from datetime import date
from http import HTTPStatus
from pathlib import Path

import requests
from flask import current_app
from jinja2 import Template

from business_emailer.email_processors import (
    get_filing_document,
    get_filing_info,
    get_recipient_from_auth,
    substitute_template_parts,
)
from business_model.models import Business, Filing, ReviewResult

# APPROVED is not here: the filer sends COMPLETED right after it, once the letter is available
AGM_EXTENSION_EMAILS = {
    Filing.Status.AWAITING_REVIEW.value: {"template": "awaitingReview", "result": "Received"},
    Filing.Status.REJECTED.value: {"template": "rejected", "result": "Declined"},
    Filing.Status.COMPLETED.value: {"template": "approved", "result": "Approved"},
}


def _format_date(date_str: str | None) -> str:
    """Return the ISO date as it is shown in the email, or an empty string."""
    return date.fromisoformat(date_str).strftime("%B %-d, %Y") if date_str else ""


def _get_pdfs(
    token: str,
    business: dict,
    filing: Filing,
    filing_date_time: str,
    effective_date: str
) -> list:
    # pylint: disable=too-many-locals, too-many-branches, too-many-statements, too-many-arguments
    """Get the pdfs for the AGM Extension output."""
    pdfs = []
    attach_order = 1
    headers = {
        "Accept": "application/pdf",
        "Authorization": f"Bearer {token}"
    }

    # add filing pdfs
    for filing_pdf_type, file_name in (
        ("agmExtension", "AGM Extension Request.pdf"),
        ("letterOfAgmExtension", "Letter of AGM Extension Approval.pdf"),
    ):
        filing_pdf_encoded = get_filing_document(business["identifier"], filing.id, filing_pdf_type, token)
        if filing_pdf_encoded:
            pdfs.append(
                {
                    "fileName": file_name,
                    "fileBytes": filing_pdf_encoded.decode("utf-8"),
                    "fileUrl": "",
                    "attachOrder": str(attach_order)
                }
            )
            attach_order += 1

    # add receipt pdf
    corp_name = business.get("legalName")
    business_data = Business.find_by_internal_id(filing.business_id)
    receipt = requests.post(
        f'{current_app.config.get("PAY_API_URL")}/{filing.payment_token}/receipts',
        json={
            "corpName": corp_name,
            "filingDateTime": filing_date_time,
            "effectiveDateTime": effective_date if effective_date != filing_date_time else "",
            "filingIdentifier": str(filing.id),
            "businessNumber": business_data.tax_id if business_data and business_data.tax_id else ""
        },
        headers=headers
    )
    if receipt.status_code != HTTPStatus.CREATED:
        current_app.logger.error("Failed to get receipt pdf for filing: %s", filing.id)
    else:
        receipt_encoded = base64.b64encode(receipt.content)
        pdfs.append(
            {
                "fileName": "Receipt.pdf",
                "fileBytes": receipt_encoded.decode("utf-8"),
                "fileUrl": "",
                "attachOrder": str(attach_order)
            }
        )
        attach_order += 1

    return pdfs


def process(email_info: dict, token: str) -> dict:
    """Build the email for AGM Extension notification."""
    current_app.logger.debug("agm_extension_notification: %s", email_info)
    filing_type, status = email_info["type"], email_info["option"]
    # get template vars from filing
    filing, business, leg_tmz_filing_date, leg_tmz_effective_date = get_filing_info(email_info["filingId"])
    filing_data = filing.json["filing"][filing_type]
    identifier = business["identifier"]
    legal_name = business.get("legalName") or identifier
    business_name = "Numbered Company" if legal_name.startswith(identifier) else legal_name

    # get attachments, only an approved request has any
    pdfs = []
    if status == Filing.Status.COMPLETED.value:
        pdfs = _get_pdfs(token, business, filing, leg_tmz_filing_date, leg_tmz_effective_date)

    latest_review_comment = ""
    if status == Filing.Status.REJECTED.value and (review_result := ReviewResult.get_last_review_result(filing.id)):
        latest_review_comment = (review_result.comments or "").strip()

    # get template and fill in parts
    template = Path(
        f'{current_app.config.get("TEMPLATE_PATH")}/{filing_type}-{AGM_EXTENSION_EMAILS[status]["template"]}.md'
    ).read_text(encoding="utf-8")
    filled_template = substitute_template_parts(template, "md")
    # render template with vars
    body = Template(filled_template, autoescape=True).render(
        filing=filing_data,
        business_name=business_name,
        prev_agm_ref_date=_format_date(filing_data.get("prevAgmRefDate")),
        expire_date_curr_ext=_format_date(filing_data.get("expireDateCurrExt")),
        extended_agm_date=_format_date(filing_data.get("expireDateApprovedExt")),
        latest_review_comment=latest_review_comment,
        attachments_list=[pdf["fileName"].removesuffix(".pdf") for pdf in pdfs],
        entity_dashboard_url=current_app.config.get("DASHBOARD_URL") + identifier
    )

    return {
        "recipients": get_recipient_from_auth(identifier, token),
        "requestBy": "BCRegistries@gov.bc.ca",
        "content": {
            "subject": f"{business_name} - Annual General Meeting (AGM) Extension Request "
                       f"{AGM_EXTENSION_EMAILS[status]['result']}",
            "body": body,
            "attachments": pdfs
        }
    }
