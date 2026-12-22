# Copyright © 2025 Province of British Columbia
#
# Licensed under the Apache License, Version 2.0 (the "License"); you may not use this file except in compliance with
# the License. You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on
# an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for the
# specific language governing permissions and limitations under the License.
"""Works with the document service api."""

import json
from http import HTTPStatus

import requests
from flask import current_app, jsonify

from business_account import AccountService
from business_common.utils.base import BaseEnum
from business_model.models import Business, Document, Filing
from legal_api.core.meta.filing import FILINGS
from legal_api.exceptions import BusinessException

BUSINESS_DOCS_PATH: str = "{url}/application-reports/history/{product}/{business_id}?includeDocuments=true"
GET_REPORT_PATH: str = "{url}/application-reports/{product}/{drsId}"
PUT_REPORT_PATH: str = "{url}/application-reports/{product}/{drsId}"
GET_REPORT_CERTIFIED_PATH: str = "{url}/application-reports/{product}/{drsId}?certifiedCopy=true"
POST_REPORT_PATH: str = "{url}/application-reports/{product}/{bus_id}/{filing_id}/{report_type}"
POST_REPORT_PARAMS: str = "?consumerFilingDate={filing_date}&consumerFilename={filename}"
GET_DOCUMENT_PATH: str = "{url}/searches/{document_class}?documentServiceId={drs_id}"
FILING_DOCS_PATH: str = "{url}/application-reports/events/{product}/{business_id}/{filing_id}?includeDocuments=true"
DRS_REPORT_PARAMS: str = "?reportType={report_type}&drsId={drs_id}"
DRS_DOCUMENT_PARAMS: str = "?documentClass={document_class}&drsId={drs_id}"
# Used for audit trail and db queries.
BUSINESS_API_ACCOUNT_ID: str = "business-api"
# Each output key may map to more than one DRS documentClass-documentType combination.
FILING_DOCUMENTS = {
    "certifiedRules": [{
        "documentType": "COOP_RULES",
        "documentClass": "COOP"
    }],
    "certifiedMemorandum": [{
        "documentType": "COOP_MEMORANDUM",
        "documentClass": "COOP"
    }],
    "affidavit": [{
        "documentType": "COSD",
        "documentClass": "COOP"
    }, {
        "documentType": "CORP_AFFIDAVIT",
        "documentClass": "CORP"
    }],
    "continuationIn": [{
        "documentType": "CNTA",
        "documentClass": "CORP"
    }],
    "continuationOut": [{
        "documentType": "CNTO",
        "documentClass": "CORP"
    }]
}
# Map to DRS document based on the default static document name set when the client does not submit a filename.
# Included for migrated minio docs where submissions with no filename were allowed.
STATIC_DOCUMENTS = {
    "Unlimited Liability Corporation Information": {
        "documentType": "DIRECTOR_AFFIDAVIT"
    },
    "Court Order": {
        "documentType": "CRTO"
    },
    "Supporting Document": {
        "documentType": "SUPP"
    }
}
APP_JSON = "application/json"
APP_PDF = "application/pdf"
DOC_PATH = "/documents"
BEARER = "Bearer "
DS_ID_PREFIX = "DS"
DS_KEY_TOKENS = 2


class DrsLookupError(Exception):
    """A DRS record lookup failed for a reason other than a missing record.

    Whether the document is already stored is unknown, so callers must not create one (#35967).
    """

    def __init__(self, status_code: int):
        super().__init__(f"DRS lookup failed status={status_code}")
        self.status_code = status_code


class ReportTypes(BaseEnum):
    """Render an Enum of the document service report types."""

    CERT = "CERT"
    FILING = "FILING"
    FILING_2 = "FILING-2"
    FILING_3 = "FILING-3"
    FILING_4 = "FILING-4"
    NOA = "NOA"
    RECEIPT = "RECEIPT"


class DocumentService:
    """Service to create document records in document service api."""

    def __init__(self):
        """Initialize the document service."""
        self.url = current_app.config.get("DOCUMENT_SVC_URL")
        self.product_code = current_app.config.get("DOCUMENT_PRODUCT_CODE")
        self.api_key = current_app.config.get("DOCUMENT_API_KEY")

    def get_content(self, response):
        """Get the content of the response useful for test methods."""
        c = response.content
        try:
            c = c.decode()
            c = json.loads(c)
        except Exception:
            pass
        return c

    # pylint: disable=too-many-arguments
    def create_document_record(
      self,
      business_id: int,
      filing_id: int,
      report_type: str,
      file_key: str,
      file_name: str):
        """Create a document record in the document table."""
        new_document = Document(
            business_id=business_id,
            filing_id=filing_id,
            type=report_type,
            file_key=file_key,
            file_name=file_name,
        )
        new_document.save()

    def has_document(
      self,
      filing_identifier: int,
      report_type: str) -> Document | bool:
        """
        Check if a document exists in the document service.

        business_identifier: The business identifier.
        filing_identifier: The filing identifier.
        report_type: The report type.
        account_id: The account id.
        return: True if the document exists, False otherwise.
        """
        document = Document.find_all_by(
          filing_identifier,
          report_type)
        # Return first element - should never be more than 1
        return document[0] if document else False

    # pylint: disable=too-many-arguments
    def create_document(
      self,
      business_identifier: str,
      filing_identifier: int,
      report_type: str,
      account_id: str,
      binary_or_url):
        """
        Create a document in the document service.

        business_identifier: The business identifier.
        filing_identifier: The filing identifier.
        report_type: The report type.
        account_id: The account id.
        binary_or_url: The binary (pdf) or url of the document.
        """
        if self.has_document(filing_identifier, report_type):
            raise BusinessException("Document already exists", HTTPStatus.CONFLICT)
        headers = self._get_request_headers(account_id)
        filename: str = f"{business_identifier}_{filing_identifier}_{report_type}.pdf"
        url: str = self.url.replace(DOC_PATH, "")
        post_url = (f"{url}/application-reports/"
                    f"{self.product_code}/{business_identifier}/"
                    f"{filing_identifier}/{report_type}?consumerFiliename={filename}")
        # Include filing date if available.
        response = requests.post(url=post_url, headers=headers, data=binary_or_url)
        content = self.get_content(response)
        if response.status_code != HTTPStatus.CREATED:
            return jsonify(message=str(content)), response.status_code
        self.create_document_record(
          Business.find_by_identifier(business_identifier).id,
          filing_identifier, report_type, content["identifier"],
          filename
        )
        return content, response.status_code

    # pylint: disable=too-many-arguments
    def get_document(
      self,
      filing_identifier: int,
      report_type: str,
      account_id: str,
      file_key: str | None = None):
        """
        Get a document from the document service.

        business_identifier: The business identifier.
        filing_identifier: The filing identifier.
        report_type: The report type.
        account_id: The account id.
        return: The document url (or binary).
        """
        headers = self._get_request_headers(account_id)
        url: str = self.url.replace(DOC_PATH, "")
        get_url = ""
        if file_key is not None:
            get_url = f"{url}/application-reports/{self.product_code}/{file_key}"
        else:
            document = self.has_document(filing_identifier, report_type)
            if document is False:
                raise BusinessException("Document not found", HTTPStatus.NOT_FOUND)
            get_url = f"{url}/application-reports/{self.product_code}/{document.file_key}"

        if get_url != "":
            response = requests.get(url=get_url, headers=headers)
            content = self.get_content(response)
            if response.status_code != HTTPStatus.OK:
                return jsonify(message=str(content)), response.status_code
            return content, response.status_code
        return jsonify(message="Document not found"), HTTPStatus.NOT_FOUND

    def get_documents_by_business_id(self, business_identifier: str) -> list:
        """
        Get all available document information from the DRS by business identifier.

        business_identifier: The business identifier.
        return: The list of available filing reports and documents for the business, or [] if there is a problem.
        """
        try:
            if not business_identifier:
                return []
            headers = self._get_request_headers(BUSINESS_API_ACCOUNT_ID)
            url: str = self.url.replace(DOC_PATH, "")
            get_url = BUSINESS_DOCS_PATH.format(url=url, product=self.product_code, business_id=business_identifier)
            response = requests.get(url=get_url, headers=headers)
            content = self.get_content(response)
            if response.status_code not in (HTTPStatus.OK, HTTPStatus.NOT_FOUND):
                current_app.logger.error(f"DRS call {get_url} failed status={response.status_code}: {content}")
            return content if response.status_code == HTTPStatus.OK else []
        except Exception:
            return []

    def get_documents_by_filing_id(self, business_identifier: str, filing_identifier: str) -> list:
        """
        Get all available document information from the DRS by filing identifier.

        business_identifier: The business identifier.
        filing_identifier: The filing identifier.
        return: The list of available filing reports and documents for the filing, or [] if there is a problem or none.
        """
        try:
            if not business_identifier or not filing_identifier:
                return []
            headers = self._get_request_headers(BUSINESS_API_ACCOUNT_ID)
            url: str = self.url.replace(DOC_PATH, "")
            get_url = FILING_DOCS_PATH.format(
                url=url,
                product=self.product_code,
                business_id=business_identifier,
                filing_id=filing_identifier
            )
            response = requests.get(url=get_url, headers=headers)
            content = self.get_content(response)
            if response.status_code not in (HTTPStatus.OK, HTTPStatus.NOT_FOUND):
                current_app.logger.error(f"DRS call {get_url} failed status={response.status_code}: {content}")
            return content if response.status_code == HTTPStatus.OK else []
        except Exception:
            return []

    def update_document_list(self, drs_docs: list, document_list: list, filing: Filing) -> list:
        """
        Update document_list urls with DRS information if a filing document maps to a DRS output or document.

        drs_docs: The DRS reports/documents for the filing identifier.
        document_list: The business list of reports/documents for the filing.
        return: The updated list of filing reports and documents for the filing.
        """
        if not drs_docs or not document_list or not document_list.get("documents"):
            return document_list
        doc_list = document_list.get("documents")
        receipt_exists: bool = False  # Some colin filings have no receipt - remove if not found.
        applied_report_types: set = set()
        for doc in drs_docs:
            doc_list, is_receipt = self._apply_drs_record(doc, doc_list, applied_report_types)
            receipt_exists = receipt_exists or is_receipt
        colin_filing: bool = filing and filing.storage and filing.storage.source == filing.storage.Source.COLIN.value
        if colin_filing and not receipt_exists and doc_list.get("receipt"):
            del doc_list["receipt"]
        return document_list

    def update_filing_documents(self, drs_docs: list, filing_docs: list, filing: Filing) -> list:
        """
        Get outputs and documents for a ledger filing, adding DRS information if available by mapping on the filing ID.

        drs_docs: The DRS reports/documents for the business identifier.
        filing_docs: The filing list of reports/documents.
        return: The updated list of filing reports and documents for the filing.
        """
        doc_list =  filing_docs.get("documents") if filing_docs else None
        if not filing_docs or not doc_list:
            return []
        if not drs_docs or not filing or filing.paper_only:
            return doc_list
        # If DRS reports/documents exist add the DRS download info to the document URLs.
        drs_filing_id: int = self._drs_filing_id(filing)
        receipt_exists: bool = False  # Some colin filings have no receipt - remove if not found.
        applied_report_types: set = set()
        for doc in drs_docs:
            if doc.get("eventIdentifier", 0) != drs_filing_id:
                continue
            doc_list, is_receipt = self._apply_drs_record(doc, doc_list, applied_report_types)
            receipt_exists = receipt_exists or is_receipt
        colin_filing: bool = filing.source == Filing.Source.COLIN.value
        if colin_filing and not receipt_exists and doc_list.get("receipt"):
            del doc_list["receipt"]
        return doc_list

    @staticmethod
    def _drs_filing_id(filing: Filing) -> int:
        """Return the event identifier the DRS holds for a filing: the colin event id of a colin filing."""
        if filing.source == Filing.Source.COLIN.value:
            meta_data = filing.meta_data
            if meta_data and meta_data.get("colinFilingInfo") and meta_data["colinFilingInfo"].get("eventId"):
                return meta_data["colinFilingInfo"]["eventId"]
        return filing.id

    def get_filing_report(self, drs_id: str, report_type: str):
        """
        Get a filing report document from the document service by unique DRS identifier.

        drs_id: The unique DRS identifier for the requested document.
        report_type: The report type: request a certified copy for NOA and FILING report types.
        return: The document binary data.
        """
        headers = self._get_request_headers(BUSINESS_API_ACCOUNT_ID, APP_PDF)
        url: str = self.url.replace(DOC_PATH, "")
        get_url = GET_REPORT_PATH
        if report_type in [ReportTypes.FILING.value, ReportTypes.FILING_2.value, ReportTypes.FILING_4.value,
                           ReportTypes.NOA.value]:
            get_url = GET_REPORT_CERTIFIED_PATH
        get_url = get_url.format(url=url, product=self.product_code, drsId=drs_id)
        response = requests.get(url=get_url, headers=headers)
        if response.status_code not in (HTTPStatus.OK, HTTPStatus.NOT_FOUND):
            current_app.logger.error(f"DRS call {get_url} failed status={response.status_code}: {response.content}")
        return response

    def get_drs_id(self, business_identifier: str, filing_identifier: int, report_type: str) -> str | None:
        """
        Try to get a DRS ID by business identifier, filing identifier and report type.

        business_identifier: The business identifier.
        filing_identifier: The filing identifier.
        report_type: The report type.
        return: The DRS identifier if matching record data found, None if the DRS holds no such record.
        raises DrsLookupError: the lookup failed, so it is unknown whether the record exists.
        """
        drs_id = None
        headers = self._get_request_headers(BUSINESS_API_ACCOUNT_ID)
        url: str = self.url.replace(DOC_PATH, "")
        get_url = FILING_DOCS_PATH.format(
            url=url,
            product=self.product_code,
            business_id=business_identifier,
            filing_id=filing_identifier
        )
        response = requests.get(url=get_url, headers=headers)
        if response.status_code == HTTPStatus.NOT_FOUND:
            return None  # The normal "not stored yet" case.
        if response.status_code != HTTPStatus.OK:
            # A truthy (content, status) tuple used to be returned here and requested as a DRS id by the callers.
            current_app.logger.error(f"DRS call {get_url} failed status={response.status_code}: {response.content}")
            raise DrsLookupError(response.status_code)
        response_json = json.loads(response.content)
        for doc in response_json:
            if doc.get("reportType") == report_type and doc.get("eventIdentifier") == filing_identifier:
                drs_id = doc.get("identifier")
                break
        return drs_id

    def get_filing_report_by_filing_id(self, business_identifier: str, filing_identifier: int, report_type: str):
        """
        Try to get a filing report document from the DRS by filing identifier and report type.

        business_identifier: The business identifier.
        filing_identifier: The filing identifier.
        report_type: The report type.
        return: The report binary data status is OK.
        """
        if not business_identifier or not filing_identifier or not report_type:
            return None, HTTPStatus.NOT_FOUND
        try:
            drs_id = self.get_drs_id(business_identifier, filing_identifier, report_type)
        except DrsLookupError as err:
            return None, err.status_code
        if drs_id:
            response = self.get_filing_report(drs_id, report_type)
            return response.content, response.status_code
        return None, HTTPStatus.NOT_FOUND

    def get_filing_document(self, drs_id: str, doc_class: str):
        """
        Get a filing document from the document service by unique DRS identifier.

        drs_id: The unique DRS identifier for the requested document.
        document_class: The DRS document class for the business to filter on.
        return: The document binary data.
        """
        headers = self._get_request_headers(BUSINESS_API_ACCOUNT_ID, APP_PDF)
        url: str = self.url.replace(DOC_PATH, "")
        get_url = GET_DOCUMENT_PATH.format(url=url, document_class=doc_class, drs_id=drs_id)
        response = requests.get(url=get_url, headers=headers)
        if response.status_code not in (HTTPStatus.OK, HTTPStatus.NOT_FOUND):
            current_app.logger.error(f"DRS call {get_url} failed status={response.status_code}: {response.content}")
        return response

    def create_filing_report(
        self,
        business_identifier: str,
        filing: Filing,
        report_meta: dict,
        report_response
    ):
        """
        Create a DRS application report record with a report service report.

        business_identifier: Required - associates the report with the business.
        filing: Required - contains the filing ID and filing date.
        report_type: Required - the DRS report type.
        report_response: Required - contains the report binary data
        return: The DRS API response.
        """
        if not business_identifier or not filing or not report_meta or not report_meta.get("reportType"):
            return report_response
        headers = self._get_request_headers(BUSINESS_API_ACCOUNT_ID)
        url: str = self.url.replace(DOC_PATH, "")
        report_type: str = report_meta.get("reportType")
        filename: str = filing.filing_type
        if report_meta.get("fileName"):
            filename = report_meta.get("fileName")
        elif report_meta.get("default") and report_meta["default"].get("fileName"):
            filename: str = report_meta["default"].get("fileName")
        filename += ".pdf"
        filing_date: str = filing.effective_date.isoformat()[:10]
        post_url = POST_REPORT_PATH.format(
            url=url,
            product=self.product_code,
            bus_id=business_identifier,
            filing_id=filing.id,
            report_type=report_type
        )
        post_url += POST_REPORT_PARAMS.format(filing_date=filing_date, filename=filename)
        # The report took seconds to render after the DRS lookup in Report._get_report: a concurrent request
        # for the same report (e.g. the emailer attachments and a dashboard download) may have stored it in
        # the meantime. A report type is a single slot per filing, so serve that record instead of adding
        # a second one (#35967).
        try:
            existing_drs_id = self.get_drs_id(business_identifier, filing.id, report_type)
        except DrsLookupError:
            return self._skip_store(filing.id, report_type, report_response)
        if existing_drs_id:
            current_app.logger.info(
                f"DRS {report_type} report for filing {filing.id} already stored as {existing_drs_id}, skipping create"
            )
            return self._get_certified_copy(existing_drs_id, report_type, report_response)
        response = requests.post(url=post_url, headers=headers, data=report_response.content)
        if response.status_code not in (HTTPStatus.OK, HTTPStatus.CREATED):
            current_app.logger.error(f"DRS call {post_url} failed status={response.status_code}: {response.content}")
            return report_response
        return self._get_certified_copy(self._drs_identifier(response), report_type, report_response)

    @staticmethod
    def _skip_store(filing_id: int, report_type: str, report_response):
        """Serve the rendered report without storing it: the DRS lookup failed, so storing it could add a duplicate."""
        current_app.logger.warning(
            f"DRS lookup for {report_type} report of filing {filing_id} failed, serving the report without storing it"
        )
        return report_response

    @staticmethod
    def _drs_identifier(response) -> str | None:
        """Return the identifier of the DRS record in a create or replace response."""
        response_json = json.loads(response.content)
        return response_json.get("identifier") if response_json else None

    def _get_certified_copy(self, drs_id: str | None, report_type: str, report_response):
        """Return the DRS certified copy of a stored NOA or FILING report, or the rendered report otherwise."""
        if report_type == ReportTypes.CERT.value or not drs_id:
            return report_response
        # Get the certified copy of the NOA and FILING report types.
        response = self.get_filing_report(drs_id, report_type)
        if response.status_code == HTTPStatus.OK:
            return response
        return report_response

    def replace_filing_report(
        self,
        business_identifier: str,
        filing: Filing,
        report_meta: dict,
        report_response
    ):
        """
        Replace an existing DRS application report record document with a report service report.

        business_identifier: Required - associates the report with the business.
        filing: Required - contains the filing ID and filing date.
        report_type: Required - the DRS report type.
        report_response: Required - contains the report binary data
        return: The DRS API response.
        """
        if not business_identifier or not filing or not report_meta or not report_meta.get("reportType"):
            return report_response

        report_type: str = report_meta.get("reportType")
        try:
            drs_id = self.get_drs_id(business_identifier, filing.id, report_type)
        except DrsLookupError:
            return self._skip_store(filing.id, report_type, report_response)
        if not drs_id:
            return self.create_filing_report(business_identifier, filing, report_meta, report_response)

        headers = self._get_request_headers(BUSINESS_API_ACCOUNT_ID)
        url: str = self.url.replace(DOC_PATH, "")
        put_url = PUT_REPORT_PATH.format(url=url, product=self.product_code, drsId=drs_id)
        response = requests.put(url=put_url, headers=headers, data=report_response.content)
        if response.status_code not in (HTTPStatus.OK, HTTPStatus.CREATED):
            current_app.logger.error(f"DRS call {put_url} failed status={response.status_code}: {response.content}")
            return report_response
        return self._get_certified_copy(self._drs_identifier(response), report_type, report_response)

    def _update_static_document(self, doc: dict, doc_list: list) -> list:
        """
        Update static document urls in the document_list if a DRS match is found.
        For static documents try obtaining download URL params from the file key first (DRS key).

        docs: The DRS document information to match on.
        doc_list: The business list of reports/documents for the filing.
        return: The updated list of static documents for the filing.
        """
        query_params: str = DRS_DOCUMENT_PARAMS.format(
            document_class=doc.get("documentClass"),
            drs_id=doc.get("identifier")
        )
        for key in doc_list:
            if key == "staticDocuments":
                for static_doc in doc_list.get("staticDocuments"):
                    if self.is_static_doc_match(doc, static_doc):
                        static_doc["url"] = static_doc["url"] + query_params
                        break
            elif any(
                doc.get("documentClass") == combo.get("documentClass") and
                doc.get("documentType") == combo.get("documentType")
                for combo in FILING_DOCUMENTS.get(key, [])
            ):
                doc_list[key] = doc_list[key] + query_params
                break
        return doc_list

    def get_url_drs_id(self, url: str) -> str:
        """
        Try to extract a DRS ID from the static document url (either minio or DRS).

        url: URL to use.
        return: DRS ID if url ends with DRS file key.
        """
        file_key: str = str(url).split("/")[-1]
        if file_key:
            tokens = file_key.split("-")
            if (
                len(tokens) == DS_KEY_TOKENS and
                tokens[0] in ("COOP", "FIRM", "CORP") and
                str(tokens[1]).startswith(DS_ID_PREFIX)
            ):
                return tokens[1]
        return ""


    def is_static_doc_match(self, doc: dict, static_doc: dict) -> bool:
        """
        Match the current DRS document with a ledger filing static document entry.
        Try obtaining download URL params from the file key first (DRS key).

        doc: Current DRS document to match with static document.
        doc_list: The business list of reports/documents for the filing.
        return: True if the DRS doc matches the static document information.
        """
        # Name is the ledger link name and should always exist, otherwise there is a defect somewhere else.
        name: str = static_doc.get("name", "")
        if not name or str(static_doc.get("url")).find("documentClass=") > 0:
            return False
        drs_id = self.get_url_drs_id(static_doc.get("url", ""))
        if drs_id:
            return drs_id == doc.get("identifier")
        doc_name: str = doc.get("name", "")
        if (doc_name):
            if name.removesuffix(".pdf") == doc_name.removesuffix(".pdf"):
                return True
            if (
                STATIC_DOCUMENTS.get(name) and
                doc.get("documentType") == STATIC_DOCUMENTS[name].get("documentType")
            ):
                return True
        # Try partial matching static doc name with default name.
        for key, value in STATIC_DOCUMENTS.items():
            if (
                name.startswith(str(key)) and
                (doc_name.startswith(str(key)) or doc_name == "") and
                value.get("documentType") == doc.get("documentType")
            ):
                return True
        return False


    def _get_request_headers(self, account_id: str, accept_mime_type = None) -> dict:
        """
        Get request headers for the DRS api call.

        account_id: The account use if not the default.
        return: The request headers.
        """
        token = AccountService.get_bearer_token()
        headers = {
            "x-apikey": self.api_key,
            "Account-Id": account_id if account_id else BUSINESS_API_ACCOUNT_ID,
            "Content-Type": APP_PDF,
            "Authorization": BEARER + token
        }
        if accept_mime_type:
            headers["Accept"] = accept_mime_type
        return headers

    def _apply_drs_record(self, doc: dict, doc_list: dict, applied_report_types: set) -> tuple[dict, bool]:
        """
        Add one DRS record's download params to the document url it maps to.

        Returns the document list and whether the record was a receipt (some colin filings have none).
        """
        report_type: str = doc.get("reportType", "")
        if self._is_duplicate_report(doc, applied_report_types):
            return doc_list, False
        query_params: str = DRS_REPORT_PARAMS.format(report_type=report_type, drs_id=doc.get("identifier"))
        if report_type == "RECEIPT" and doc_list.get("receipt"):
            doc_list["receipt"] = self._add_drs_params(doc_list["receipt"], query_params)
            return doc_list, True
        if report_type == "NOA" and doc_list.get("noticeOfArticles"):
            doc_list["noticeOfArticles"] = self._add_drs_params(doc_list["noticeOfArticles"], query_params)
        elif report_type == "FILING":
            doc_list = self._update_legal_filing(doc_list, query_params)
        elif report_type.startswith("FILING"):
            # Additional filings
            doc_list = self._update_additional_filing(doc_list, query_params, report_type)
        elif report_type == "CERT":
            doc_list = self._update_certificate(doc_list, query_params)
        elif doc.get("documentClass"):
            doc_list = self._update_static_document(doc, doc_list)
        return doc_list, False

    @staticmethod
    def _is_duplicate_report(doc: dict, applied_report_types: set) -> bool:
        """
        Return True for a second DRS record of a report type already applied to the document list.

        A report type is a single slot per filing. Concurrent report requests could store the same report
        twice (#35967); decorating a url once per record built a malformed "?...?..." link, so only the
        first record of each report type is used. Static documents carry no reportType and are never skipped.
        """
        report_type: str = doc.get("reportType") or ""
        if not report_type:
            return False
        if report_type in applied_report_types:
            current_app.logger.info(
                f"Skipping duplicate DRS {report_type} record {doc.get('identifier')} "
                f"for filing {doc.get('eventIdentifier')}"
            )
            return True
        applied_report_types.add(report_type)
        return False

    @staticmethod
    def _add_drs_params(url: str, drs_params: str) -> str:
        """Append the DRS query params to a document url, unless it already carries a query string."""
        if not url or "?" in str(url):
            return url
        return url + drs_params

    def _update_legal_filing(self, doc_list: dict, drs_params: str) -> dict:
        """Add the DRS params to the legal filing document url."""
        if doc_list and doc_list.get("legalFilings"):
            legal_filing = doc_list["legalFilings"][0]
            filing_key = next(iter(legal_filing.keys()))
            legal_filing[filing_key] = self._add_drs_params(legal_filing[filing_key], drs_params)
        return doc_list

    def _update_additional_filing(self, doc_list: dict, drs_params: str, report_type: str | None = None) -> dict:
        """Conditionally add the DRS params to the additional filing document url."""
        # Local import: report.py imports this module.
        from legal_api.reports.report import ReportMeta

        if doc_list.get("specialResolutionApplication"):  # Not in configuration
            doc_list["specialResolutionApplication"] = self._add_drs_params(
                doc_list["specialResolutionApplication"], drs_params)
            return doc_list
        for legal_filing in (doc_list.get("legalFilings") or [])[1:]:
            # A special resolution accompanying another filing is stored as FILING-2 (#34299); decorate
            # its legal filing entry so the fallback below cannot attach the params to another output.
            if "specialResolution" in legal_filing:
                legal_filing["specialResolution"] = self._add_drs_params(legal_filing["specialResolution"], drs_params)
                return doc_list
        if report_type == ReportTypes.FILING_2.value and doc_list.get("specialResolution"):
            # A special resolution carried inline on the filing (coop amalgamation) is an additional
            # output rather than its own legal filing entry, and is also stored as FILING-2.
            doc_list["specialResolution"] = self._add_drs_params(doc_list["specialResolution"], drs_params)
            return doc_list
        if doc_list.get("legalFilings"):
            legal_filing = doc_list["legalFilings"][0]
            filing_key = next(iter(legal_filing.keys()))
            if FILINGS.get(filing_key) and FILINGS[filing_key].get("additional"):
                for add in FILINGS[filing_key].get("additional"):
                    if add.get("outputs"):
                        for output in add.get("outputs"):
                            if (
                                output != "noticeOfArticles" and
                                not str(output).startswith("certificate") and
                                # Static DRS documents (e.g. certifiedRules) are matched by
                                # documentClass/documentType, never by report type.
                                output not in FILING_DOCUMENTS and
                                doc_list.get(output)
                            ):
                                # A DRS record only maps to an output configured with the same
                                # report type (e.g. skip legacy FILING-2 letters of consent).
                                output_report_type = ReportMeta.reports.get(output, {}).get("reportType")
                                if report_type and output_report_type and output_report_type != report_type:
                                    continue
                                doc_list[output] = self._add_drs_params(doc_list[output], drs_params)
                                break
        return doc_list

    def _update_certificate(self, doc_list: dict, drs_params: str) -> dict:
        """Add the DRS params to the certificate document url."""
        if doc_list:
            for key in list(doc_list.keys()):
                if str(key).find("certificate") > -1:
                    doc_list[key] = self._add_drs_params(doc_list[key], drs_params)
                    break
        return doc_list
