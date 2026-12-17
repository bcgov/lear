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
"""Searching on a business entity's documents.

Provides all the search and retrieval from the business entity documents.
"""
import re
from http import HTTPStatus
from typing import Final

import requests
from flask import current_app, jsonify, request
from flask.globals import request_ctx
from flask_cors import cross_origin
from flask_pydantic import validate as pydantic_validate
from pydantic import BaseModel

from business_account import AccountService
from business_common.utils.legislation_datetime import LegislationDatetime
from business_model.models import Business, UserRoles
from business_model.models import Filing as FilingModel
from legal_api.core import Filing
from legal_api.exceptions import ErrorCode, get_error_message
from legal_api.reports import get_pdf
from legal_api.reports.document_service import DocumentService
from legal_api.resources.v2.business.bp import bp
from legal_api.services import authorized
from legal_api.services import doc_service as client_doc_service
from legal_api.services.authz import is_new_feature_enabled, log_unauthorized_request
from legal_api.services.request_context import add_account_linking_key_header
from legal_api.utils.auth import jwt
from legal_api.utils.util import cors_preflight, is_temp_reg_identifier

DOCUMENTS_BASE_ROUTE: Final[str] = "/<string:identifier>/filings/<int:filing_id>/documents"
PARAM_REPORT_TYPE: Final[str] = "reportType"
PARAM_DOC_CLASS: Final[str] = "documentClass"
PARAM_DRS_ID: Final[str] = "drsId"
PARAM_REGENERATE: Final[str] = "regenerate"
APP_PDF: Final[str] =  "application/pdf"
CONTENT_JSON: Final = {"Content-Type": "application/json"}
CONTENT_PDF: Final = {"Content-Type": APP_PDF}


@cors_preflight("GET, POST")
@bp.route(DOCUMENTS_BASE_ROUTE, methods=["GET", "OPTIONS"])
@bp.route(DOCUMENTS_BASE_ROUTE + "/<string:legal_filing_name>", methods=["GET", "OPTIONS"])
@bp.route(DOCUMENTS_BASE_ROUTE + "/static/<string:file_key>", methods=["GET", "OPTIONS"])
@cross_origin()
@jwt.requires_auth
def get_documents(identifier: str,
                  filing_id: int,
                  legal_filing_name: str | None = None,
                  file_key: str | None = None):
    """Return a JSON object with meta information about the Service."""
    # basic checks
    if not authorized(identifier, jwt, ["view", ]):
        return jsonify(
            message=get_error_message(ErrorCode.NOT_AUTHORIZED, identifier=identifier)
        ), HTTPStatus.FORBIDDEN

    business, filing, not_found = _find_business_and_filing(identifier, filing_id)
    if not_found:
        return not_found

    if not legal_filing_name and not file_key:
        return _get_filing_document_list(identifier, business, filing)

    if APP_PDF in request.accept_mimetypes:
        file_name = (legal_filing_name or file_key)
        if not _is_document_available(business, filing, file_name):
            return jsonify(
                message=get_error_message(ErrorCode.DOCUMENT_NOT_FOUND,
                                          file_name=file_name, filing_id=filing_id, identifier=identifier)
            ), HTTPStatus.NOT_FOUND
        return _get_document_pdf(identifier, business, filing, legal_filing_name, file_key)

    return {}, HTTPStatus.NOT_FOUND


def _find_business_and_filing(identifier: str, filing_id: int) -> tuple:
    """Return the business, the filing, and the 404 response when either is missing.

    - temp registration: the business is the one its filing created, if any
    - temp registration whose filing was withdrawn: the notice of withdrawal filing, when that is the one asked for
    """
    is_temp_reg = is_temp_reg_identifier(identifier)
    if is_temp_reg:
        filing_model = FilingModel.get_temp_reg_filing(identifier)
        business = Business.find_by_internal_id(filing_model.business_id)
    else:
        business = Business.find_by_identifier(identifier)

    if not business and not is_temp_reg:
        return None, None, (jsonify(
            message=get_error_message(ErrorCode.MISSING_BUSINESS, identifier=identifier)
        ), HTTPStatus.NOT_FOUND)

    filing = Filing.get(identifier, filing_id)
    if filing and is_temp_reg and filing.id != filing_id:
        filing = Filing.get_by_withdrawn_filing_id(filing_id=filing_id,
                                                   withdrawn_filing_id=filing.id,
                                                   filing_type=Filing.FilingTypes.NOTICEOFWITHDRAWAL) or filing

    if not filing:
        return None, None, (jsonify(
            message=get_error_message(ErrorCode.FILING_NOT_FOUND,
                                      filing_id=filing_id, identifier=identifier)
        ), HTTPStatus.NOT_FOUND)

    return business, filing, None


def _get_filing_document_list(identifier: str, business: Business, filing: Filing):
    """Return the document list, empty for a completed temp registration filing that is not a notice of withdrawal."""
    if is_temp_reg_identifier(identifier) and filing.status == Filing.Status.COMPLETED and \
            filing.filing_type != Filing.FilingTypes.NOTICEOFWITHDRAWAL:
        return {"documents": {}}, HTTPStatus.OK
    return _get_document_list(business, filing)


def _get_document_pdf(identifier: str,  # noqa: PLR0911
                      business: Business,
                      filing: Filing,
                      legal_filing_name: str | None,
                      file_key: str | None):
    """Return one available document of the filing as a PDF."""
    if _should_regenerate(legal_filing_name):
        return _get_regenerated_pdf(filing, legal_filing_name)

    if drs_params := _get_drs_params():
        if _is_drs_id_denied(business, filing, drs_params.get(PARAM_DRS_ID), identifier):
            return jsonify(
                message=get_error_message(ErrorCode.NOT_AUTHORIZED, identifier=identifier)
            ), HTTPStatus.FORBIDDEN
        return _get_drs_documents(drs_params)

    if legal_filing_name:
        if legal_filing_name.lower().startswith("receipt"):
            return _get_receipt(business, filing)

        return get_pdf(filing.storage, legal_filing_name)

    if file_key and (match := re.match(r"^([A-Z]+)-(DS\d+)$", file_key)):
        drs_response = client_doc_service.get_document(match.group(2), match.group(1), doc_binary=True)
        return current_app.response_class(
            response=drs_response.content,
            status=drs_response.status_code,
            mimetype=APP_PDF
        )

    return {}, HTTPStatus.NOT_FOUND


def _get_regenerated_pdf(filing: Filing, legal_filing_name: str):
    """Return the regenerated report, staff / system only."""
    if jwt.contains_role(request_ctx.current_user, [UserRoles.staff, UserRoles.system]):
        return get_pdf(filing.storage, legal_filing_name, True)
    return jsonify(
        message="Unauthorized to regenerate"
    ), HTTPStatus.UNAUTHORIZED


def _get_drs_params() -> dict:
    """Extract DRS parameters from the request."""
    params: dict = {}
    if request.args.get(PARAM_REPORT_TYPE):
        params["reportType"] = request.args.get(PARAM_REPORT_TYPE)
    if request.args.get(PARAM_DRS_ID):
        params["drsId"] = request.args.get(PARAM_DRS_ID)
    if request.args.get(PARAM_DOC_CLASS):
        params["documentClass"] = request.args.get(PARAM_DOC_CLASS)
    return params


def _should_regenerate(legal_filing_name: str) -> bool:
    """Determine if individual report request should regenerate and update the DRS."""
    if legal_filing_name and legal_filing_name.lower().startswith("receipt"):
        return False
    regen_doc = request.args.get(PARAM_REGENERATE)
    if regen_doc is not None and isinstance(regen_doc, bool) and regen_doc:
       return True
    return regen_doc is not None and isinstance(regen_doc, str) and regen_doc.lower() in ["true", "1", "y", "yes"]


def _get_drs_documents(drs_params: dict):
    """Return an indvidual DRS document as binary data, or a DRS JSON error."""
    doc_service: DocumentService = DocumentService()
    drs_id: str = drs_params.get(PARAM_DRS_ID)
    response = None
    if drs_params.get(PARAM_REPORT_TYPE):
        response = doc_service.get_filing_report(drs_id, drs_params.get(PARAM_REPORT_TYPE))
    else:
        response = doc_service.get_filing_document(drs_id, drs_params.get(PARAM_DOC_CLASS))

    content_type: str = CONTENT_PDF if response.status_code == HTTPStatus.OK else CONTENT_JSON
    return response.content, response.status_code, content_type


def _is_document_available(business, filing, file_name):
    """Check if the document is available."""
    document_list = Filing.get_document_list(business, filing, jwt)
    documents = {}
    if legal_filings := document_list.get("documents").pop("legalFilings", None):
        for doc in legal_filings:
            documents = {**documents, **doc}
    if static_documents := document_list.get("documents").pop("staticDocuments", None):
        for file in static_documents:  # file_key is the last part of the url
            documents = {**documents, file["url"].split("/")[-1]: file["url"]}
    if docs := document_list.get("documents"):
        documents = {**documents, **docs}

    return file_name in documents


def _get_drs_filing_documents(business: Business, filing: Filing) -> list:
    """Return the DRS reports/documents stored for the filing."""
    storage: FilingModel = filing.storage
    if not storage or storage.paper_only:
        return []
    drs_filing_id: int = storage.id
    if storage.source and storage.source == storage.Source.COLIN.value and storage.meta_data:
        meta_data = storage.meta_data
        if meta_data and meta_data.get("colinFilingInfo") and meta_data["colinFilingInfo"].get("eventId"):
            drs_filing_id = meta_data["colinFilingInfo"].get("eventId")
    identifier = business.identifier if business else storage.temp_reg
    return DocumentService().get_documents_by_filing_id(identifier, drs_filing_id)


def _is_drs_id_denied(business: Business, filing: Filing, drs_id: str, identifier: str) -> bool:
    """Return True (and log) when the authV2FilingDocuments gate is on and the drsId is not one of the filing's."""
    if not drs_id or not is_new_feature_enabled("authV2FilingDocuments"):
        return False
    if any(str(doc.get("identifier")) == drs_id for doc in _get_drs_filing_documents(business, filing)):
        return False
    log_unauthorized_request("filing documents", identifier)
    return True


def _get_document_list(business: Business, filing: Filing):
    """Get list of document outputs."""
    document_list = Filing.get_document_list(business, filing, jwt)
    if not (document_list):
        return {}, HTTPStatus.NOT_FOUND
    # If DRS reports/documents exist add the DRS download info to the document URLs.
    drs_docs: list = _get_drs_filing_documents(business, filing)
    document_list = DocumentService().update_document_list(drs_docs, document_list, filing)
    return jsonify(document_list), HTTPStatus.OK


def _get_receipt(business: Business, filing: Filing):
    """Get the receipt for the filing."""
    if filing.status not in (
            Filing.Status.COMPLETED,
            Filing.Status.CORRECTED,
            Filing.Status.PAID,
            Filing.Status.WITHDRAWN
    ) and not Filing.has_documents_in_review(filing):
        return {}, HTTPStatus.BAD_REQUEST

    effective_date = None
    filing_date = filing.storage.payment_completion_date or filing.storage.filing_date
    if (
        filing.storage.effective_date.date() != filing_date.date() or
        filing.filing_type == "noticeOfWithdrawal"
    ):
        effective_date = LegislationDatetime.format_as_report_string(filing.storage.effective_date)
    service_token = AccountService.get_bearer_token()
    headers = {"Authorization": "Bearer " + service_token}
    add_account_linking_key_header(headers)

    corp_name = _get_corp_name(business, filing.storage)

    url = f'{current_app.config.get("PAYMENT_SVC_URL")}/{filing.storage.payment_token}/receipts'
    receipt = requests.post(
        url,
        json={
            "corpName": corp_name,
            "filingDateTime": LegislationDatetime.format_as_report_string(filing_date),
            "effectiveDateTime": effective_date if effective_date else "",
            "filingIdentifier": str(filing.id),
            "businessNumber": business.tax_id if business and business.tax_id else ""
        },
        headers=headers
    )

    if receipt.status_code != HTTPStatus.CREATED:
        current_app.logger.error("Failed to get receipt pdf for filing: %s", filing.id)

    return receipt.content, receipt.status_code


def _get_corp_name(business, filing):
    """Get the corp name for the filing."""
    if business:
        return business.legal_name

    filing_json = filing.filing_json.get("filing", {})
    name_request = filing_json.get(filing.filing_type, {}).get("nameRequest", {})

    legal_name = name_request.get("legalName") or filing_json.get("business", {}).get("legalName")
    if legal_name:
        return legal_name

    legal_type = name_request.get("legalType") or filing_json.get("business", {}).get("legal_type")
    if legal_type:
        return Business.BUSINESSES.get(legal_type, {}).get("numberedDescription", "")

    return ""


class RegenerateQueryModel(BaseModel):
    """Document regenerate query model."""

    previous: bool | None = None
    only_required: bool | None = None


@cors_preflight("POST")
@bp.route("/<string:identifier>/documents/regenerate", methods=["POST", "OPTIONS"])
@bp.route(DOCUMENTS_BASE_ROUTE + "/regenerate", methods=["POST", "OPTIONS"])
@cross_origin()
@jwt.has_one_of_roles([UserRoles.system])
@pydantic_validate()
def regenerate_document(query: RegenerateQueryModel, identifier: str, filing_id: int | None = None):
    """
    Regenerate documents for a business.
    """
    if is_temp_reg_identifier(identifier):
        # not supported for temp registrations
        return {}, HTTPStatus.NOT_FOUND

    business = Business.find_by_identifier(identifier)
    if filing_id is not None:
        filing = Filing.find_by_id(filing_id)
    else:
        filing_storage = FilingModel.get_most_recent_filing(business.id)
        filing = Filing()
        filing.storage = filing_storage

    if not business or not filing:
        return {}, HTTPStatus.NOT_FOUND

    _regenerate_documents(business, filing, query)
    if query.previous:  # regenerate documents for previous completed filings
        while filing_storage := FilingModel.get_previous_completed_filing(filing.storage):
            prev_filing = Filing()
            prev_filing.storage = filing_storage
            _regenerate_documents(business, prev_filing, query)
            filing = prev_filing

    return {}, HTTPStatus.OK


def _regenerate_documents(business: Business, filing: Filing, query: RegenerateQueryModel):
    """Regenerate documents for a business."""
    # these documents shows BN15
    regeneration_required = [
        "registration",
        "amendedRegistrationStatement",
        "correctedRegistrationStatement",
        "changeOfRegistration",
        "annualReport",
        "dissolution"
    ]
    document_list = Filing.get_document_list(business, filing, jwt)
    if not document_list or "documents" not in document_list:
        return {}, HTTPStatus.OK

    docs = document_list.get("documents", {})

    doc_keys = []
    if legal_filings := docs.pop("legalFilings", None):
        for doc in legal_filings:
            doc_keys.extend(doc.keys())

    docs.pop("receipt", None)
    docs.pop("staticDocuments", None)
    doc_keys.extend(docs.keys())

    for doc_name in doc_keys:
        if query.only_required and doc_name not in regeneration_required:
            continue

        response = get_pdf(filing.storage, doc_name, True)
        status_code = response[1] if isinstance(response, tuple) else getattr(response, "status_code", HTTPStatus.OK)

        if status_code != HTTPStatus.OK:
            current_app.logger.error(
                f"Failed to regenerate document {doc_name} for filing {filing.id} of {business.identifier}"
            )
            return response
