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

"""Test-Suite to ensure that the Report class is working as expected."""
import copy
from datetime import UTC, datetime
from http import HTTPStatus
from unittest.mock import MagicMock
import datedelta
import json

import pytest
from flask import current_app

from business_model.models import Filing
from legal_api.reports.document_service import DocumentService, DrsLookupError
from legal_api.reports.report import ReportMeta
from tests.unit.models import factory_business, factory_completed_filing
from registry_schemas.example_data import FILING_TEMPLATE


META_COLIN = {
  "colinFilingInfo": {
    "eventId": 7678798,
    "eventType": "FILE",
    "filingType": "NOCDR"
  }
}
META_MODERN = {}
DOCS_MODERN = {
  "documents": {
    "certificateOfIncorporation": "https://test.com/BC0888490/filings/2405954/documents/certificateOfIncorporation",
    "legalFilings": [
      {"incorporationApplication": "https://test.com/BC0888490/filings/2405954/documents/incorporationApplication"}
    ],
    "noticeOfArticles": "https://test.com/BC0888490/filings/2405954/documents/noticeOfArticles",
    "receipt": "https://test.com/BC0888490/filings/2405954/documents/receipt"
  }
}
DOCS_COLIN = {
  "documents": {
    "certificateOfIncorporation": "https://test.com/BC0791952/filings/515091/documents/certificateOfIncorporation",
    "legalFilings": [
      {"incorporationApplication": "https://test.com/BC0791952/filings/515091/documents/incorporationApplication"}
    ],
    "noticeOfArticles": "https://test.com/BC0791952/filings/515091/documents/noticeOfArticles",
    "receipt": "https://test.com/BC0791952/filings/515091/documents/receipt"
  }
}
DOCS_STATIC1 = {
  "documents": {
    "certificateOfIncorporation": "https://test.com/CP1044798/filings/233791/documents/certificateOfIncorporation",
    "certifiedMemorandum": "https://test.com/CP1044798/filings/233791/documents/certifiedMemorandum",
    "certifiedRules": "https://test.com/CP1044798/filings/233791/documents/certifiedRules",
    "legalFilings": [
      {"incorporationApplication": "https://test.com/CP1044798/filings/233791/documents/incorporationApplication"}
    ],
    "receipt": "https://test.com/CP1044798/filings/233791/documents/receipt"
  }
}
DOCS_STATIC2 = {
  "documents": {
    "certificateOfContinuation": "https://test.com/C9900863/filings/155753/documents/certificateOfContinuation",
    "legalFilings": [
      {"continuationIn": "https://test.com/C9900863/filings/155753/documents/continuationIn"}
    ],
    "noticeOfArticles": "https://test.com/C9900863/filings/155753/documents/noticeOfArticles",
    "receipt": "https://test.com/C9900863/filings/155753/documents/receipt",
    "staticDocuments": [
      {
        "name": "Unlimited Liability Corporation Information",
        "url": "https://test.com/C9900863/filings/155753/documents/static/CORP-DS0000100741"
      },
      {
        "name": "20250107-Authorization1.pdf",
        "url": "https://test.com/C9900863/filings/155753/documents/static/CORP-DS0000100740"
      }
    ]
  }
}
DRS_NONE = []
DRS_MODERN = [
  {
    "dateCreated": "2026-03-11T15:45:51+00:00",
    "datePublished": "2026-03-03T20:00:00+00:00",
    "entityIdentifier": "BC0888490",
    "eventIdentifier": 2405954,
    "identifier": "DSR0000100951",
    "name": "certificateOfIncorporation.pdf",
    "productCode": "BUSINESS",
    "reportType": "CERT",
    "url": ""
  },
  {
    "dateCreated": "2026-03-11T15:53:19+00:00",
    "datePublished": "2026-03-03T20:00:00+00:00",
    "entityIdentifier": "BC0888490",
    "eventIdentifier": 2405954,
    "identifier": "DSR0000100952",
    "name": "noticeOfArticles.pdf",
    "productCode": "BUSINESS",
    "reportType": "NOA",
    "url": ""
  },
  {
    "dateCreated": "2026-03-11T16:09:51+00:00",
    "datePublished": "2026-03-03T20:00:00+00:00",
    "entityIdentifier": "BC0888490",
    "eventIdentifier": 2405954,
    "identifier": "DSR0000100954",
    "name": "incorporationApplication.pdf",
    "productCode": "BUSINESS",
    "reportType": "FILING",
    "url": ""
  }
]
DRS_COLIN = [
  {
    "dateCreated": "2026-02-24T23:15:35+00:00",
    "datePublished": "2007-05-23T18:40:59+00:00",
    "entityIdentifier": "BC0791952",
    "eventIdentifier": 7678798,
    "identifier": "DSR0000100896",
    "name": "BC0791952-ICORP-RECEIPT.pdf",
    "productCode": "BUSINESS",
    "reportType": "RECEIPT",
    "url": ""
  },
  {
    "dateCreated": "2026-02-24T23:15:37+00:00",
    "datePublished": "2007-05-23T18:40:59+00:00",
    "entityIdentifier": "BC0791952",
    "eventIdentifier": 7678798,
    "identifier": "DSR0000100897",
    "name": "BC0791952-ICORP-FILING.pdf",
    "productCode": "BUSINESS",
    "reportType": "FILING",
    "url": ""
  },
  {
    "dateCreated": "2026-02-24T23:15:41+00:00",
    "datePublished": "2007-05-23T18:40:59+00:00",
    "entityIdentifier": "BC0791952",
    "eventIdentifier": 7678798,
    "identifier": "DSR0000100898",
    "name": "BC0791952-ICORP-NOA.pdf",
    "productCode": "BUSINESS",
    "reportType": "NOA",
    "url": ""
  },
  {
    "dateCreated": "2026-02-24T23:15:45+00:00",
    "datePublished": "2007-05-23T18:40:59+00:00",
    "entityIdentifier": "BC0791952",
    "eventIdentifier": 7678798,
    "identifier": "DSR0000100899",
    "name": "BC0791952-ICORP-CERT.pdf",
    "productCode": "BUSINESS",
    "reportType": "CERT",
    "url": ""
  }
]
DRS_STATIC1 = [
  {
    "consumerDocumentId": "0100000525",
    "dateCreated": "2026-03-11T19:19:32+00:00",
    "datePublished": "2026-01-22T00:00:00+00:00",
    "documentClass": "COOP",
    "documentType": "COOP_MEMORANDUM",
    "documentTypeDescription": "Cooperative Memorandum",
    "entityIdentifier": "CP1044798",
    "eventIdentifier": 233791,
    "identifier": "DS0000101630",
    "name": "",
    "url": ""
  },
  {
    "consumerDocumentId": "0100000526",
    "dateCreated": "2026-03-11T19:19:37+00:00",
    "datePublished": "2026-01-22T00:00:00+00:00",
    "documentClass": "COOP",
    "documentType": "COOP_RULES",
    "documentTypeDescription": "Cooperative Rules",
    "entityIdentifier": "CP1044798",
    "eventIdentifier": 233791,
    "identifier": "DS0000101631",
    "name": "",
    "url": ""
  }
]
DOCS_STATIC3 = {
  "documents": {
    "affidavit": "https://test.com/CP1044808/filings/233801/documents/affidavit",
    "certificateOfDissolution": "https://test.com/CP1044808/filings/233801/documents/certificateOfDissolution",
    "legalFilings": [
      {"dissolution": "https://test.com/CP1044808/filings/233801/documents/dissolution"}
    ],
    "receipt": "https://test.com/CP1044808/filings/233801/documents/receipt"
  }
}
DRS_STATIC3 = [
  {
    "consumerDocumentId": "0100000527",
    "dateCreated": "2026-06-29T19:19:32+00:00",
    "datePublished": "2026-06-29T00:00:00+00:00",
    "documentClass": "COOP",
    "documentType": "COSD",
    "documentTypeDescription": "Statement of Dissolution",
    "entityIdentifier": "CP1044808",
    "eventIdentifier": 233801,
    "identifier": "DS0000101951",
    "name": "",
    "url": ""
  }
]
DRS_STATIC2 = [
  {
    "consumerDocumentId": "0100000193",
    "dateCreated": "2025-01-07T16:11:59+00:00",
    "datePublished": "2025-01-07T20:00:00+00:00",
    "documentClass": "CORP",
    "documentType": "CNTA",
    "documentTypeDescription": "Continuation in Authorization",
    "entityIdentifier": "C9900863",
    "eventIdentifier": 155753,
    "identifier": "DS0000100740",
    "name": "20250107-Authorization1.pdf",
    "url": ""
  },
  {
    "consumerDocumentId": "0100000193",
    "dateCreated": "2025-01-07T16:12:05+00:00",
    "datePublished": "2025-01-07T20:00:00+00:00",
    "documentClass": "CORP",
    "documentType": "DIRECTOR_AFFIDAVIT",
    "documentTypeDescription": "Director Affidavit",
    "entityIdentifier": "C9900863",
    "eventIdentifier": 155753,
    "identifier": "DS0000100741",
    "name": "20250107-Affidavit.pdf",
    "url": ""
  }
]
DRS_TEST_DOC = {
    "consumerDocumentId": "0100000527",
    "dateCreated": "2026-06-29T19:19:32+00:00",
    "datePublished": "2026-06-29T00:00:00+00:00",
    "documentClass": "COOP",
    "documentType": "COSD",
    "documentTypeDescription": "Statement of Dissolution",
    "entityIdentifier": "CP1044808",
    "eventIdentifier": 233801,
    "identifier": "DS0000101951",
    "name": "",
    "url": ""
}
STATIC_URL1 = "https://test/business/api/v2/businesses/BC0888572/filings/3671021/documents/static/798da472-4f2d-4299-a3ee-84388d89f9ce.pdf"
STATIC_URL2 = "https://test/business/api/v2/businesses/BC0888572/filings/3671021/documents/static/CORP-DS0000101951"
STATIC_URL3 = "https://test/business/api/v2/businesses/BC0888572/filings/3671021/documents/static/CORP-DS0000101952"
STATIC_URL4 = "https://test/business/api/v2/businesses/BC0888572/filings/3671021/documents/static/COOP-DS0000101953"
STATIC_URL5 = "https://test/business/api/v2/businesses/BC0888572/filings/3671021/documents/static/FIRM-DS0000101954"

# testdata pattern is ({description}, {doc_data}, {drs_data}, {receipt}, {filing}, {noa}, {cert}, {static})
TEST_FILING_UPDATE_DATA = [
    ("No docs", DOCS_MODERN, DRS_NONE, None, None, None, None, None),
    ("Modern docs", DOCS_MODERN, DRS_MODERN, None, "reportType=FILING&drsId=DSR0000100954", "reportType=NOA&drsId=DSR0000100952", "reportType=CERT&drsId=DSR0000100951", None),
    ("Colin docs", DOCS_COLIN, DRS_COLIN, "reportType=RECEIPT&drsId=DSR0000100896", "reportType=FILING&drsId=DSR0000100897", "reportType=NOA&drsId=DSR0000100898", "reportType=CERT&drsId=DSR0000100899", None),
    ("Static 1", DOCS_STATIC1, DRS_STATIC1, None, None, None, None, "documentClass=COOP&drsId=DS0000101630"),
    ("Static 2", DOCS_STATIC2, DRS_STATIC2, None, None, None, None, "documentClass=CORP&drsId=DS0000100741"),
    ("Static 3", DOCS_STATIC3, DRS_STATIC3, None, None, None, None, "documentClass=COOP&drsId=DS0000101951"),
]
# testdata pattern is ({description}, {doc_data}, {drs_data}, {receipt}, {filing}, {noa}, {cert}, {static}, {meta}, {filing_id})
TEST_BUSINESS_UPDATE_DATA = [
    ("No docs", DOCS_MODERN, DRS_NONE, None, None, None, None, None, META_MODERN, 2405954),
    ("Modern docs", DOCS_MODERN, DRS_MODERN, None, "reportType=FILING&drsId=DSR0000100954", "reportType=NOA&drsId=DSR0000100952", "reportType=CERT&drsId=DSR0000100951", None, META_MODERN, 2405954),
    ("Colin docs", DOCS_COLIN, DRS_COLIN, "reportType=RECEIPT&drsId=DSR0000100896", "reportType=FILING&drsId=DSR0000100897", "reportType=NOA&drsId=DSR0000100898", "reportType=CERT&drsId=DSR0000100899", None,  META_COLIN, 0),
    ("Static 1", DOCS_STATIC1, DRS_STATIC1, None, None, None, None, "documentClass=COOP&drsId=DS0000101630", META_MODERN, 233791),
    ("Static 2", DOCS_STATIC2, DRS_STATIC2, None, None, None, None, "documentClass=CORP&drsId=DS0000100741", META_MODERN, 155753),
    ("Static 3", DOCS_STATIC3, DRS_STATIC3, None, None, None, None, "documentClass=COOP&drsId=DS0000101951", META_MODERN, 233801),
]
# testdata pattern is ({has_data}, {report_key}, {report_type})
TEST_REPORT_META_DATA = [
    (False, "JUNK", None),
    (True, "amalgamationApplication", "FILING"),
    (True, "certificateOfAmalgamation", "CERT"),
    (True, "certificateOfIncorporation", "CERT"),
    (True, "incorporationApplication", "FILING"),
    (True, "noticeOfArticles", "NOA"),
    (True, "alteration", "FILING"),
    (True, "alterationNotice", "FILING"),
    (True, "transition", "FILING"),
    (True, "changeOfAddress", "FILING"),
    (True, "changeOfDirectors", "FILING"),
    (True, "annualReport", "FILING"),
    (True, "changeOfName", "FILING"),
    (True, "specialResolution", "FILING"),
    (True, "specialResolutionApplication", "FILING-2"),
    (True, "voluntaryDissolution", "FILING"),
    (True, "certificateOfNameChange", "CERT"),
    (True, "certificateOfNameCorrection", "CERT"),
    (True, "certificateOfDissolution", "CERT"),
    (True, "dissolution", "FILING"),
    (True, "registration", "FILING"),
    (True, "amendedRegistrationStatement", "FILING-2"),
    (True, "correctedRegistrationStatement", "FILING-2"),
    (True, "changeOfRegistration", "FILING"),
    (True, "correction", "FILING"),
    (True, "certificateOfRestoration", "CERT"),
    (True, "letterOfConsent", "FILING-3"),
    (True, "letterOfConsentAmalgamationOut", "FILING-2"),
    (True, "consentContinuationOut", "FILING"),
    (True, "letterOfAgmExtension", "FILING-2"),
    (True, "letterOfAgmLocationChange", "FILING-2"),
    (True, "continuationIn", "FILING"),
    (True, "certificateOfContinuation", "CERT"),
    (True, "noticeOfWithdrawal", "FILING"),
    (True, "appointReceiver", "FILING"),
    (True, "ceaseReceiver", "FILING"),
    (True, "default", "FILING"),
]
# testdata pattern is ({match}, {url}, {name}, {drs_doc}, {drs_class}, {drs_type}, {drs_id}, {drs_filename})
TEST_STATIC_DOC_MATCH_DATA = [
   (True, STATIC_URL2, "Test court order", DRS_TEST_DOC, "CORP", "CRTO", "DS0000101951", "Test court order.pdf"),
   (True, STATIC_URL2, "Test court order", DRS_TEST_DOC, "CORP", "CRTO", "DS0000101951", ""),
   (True, STATIC_URL1, "Test court order", DRS_TEST_DOC, "CORP", "CRTO", "DS0000101951", "Test court order.pdf"),
   (True, STATIC_URL1, "Unlimited Liability Corporation Information", DRS_TEST_DOC, "CORP", "DIRECTOR_AFFIDAVIT", "DS0000101951", ""),
   (True, STATIC_URL1, "Test court order", DRS_TEST_DOC, "FIRM", "CRTO", "DS0000101951", "Test court order"),
   (True, STATIC_URL1, "Test court order", DRS_TEST_DOC, "COOP", "CRTO", "DS0000101951", "Test court order.pdf"),
   (True, STATIC_URL1, "Court Order 1234", DRS_TEST_DOC, "CORP", "CRTO", "DS0000101951", "Court Order 1234"),
   (True, STATIC_URL1, "Court Order 1234", DRS_TEST_DOC, "CORP", "CRTO", "DS0000101951", ""),
   (False, STATIC_URL3, "Test court order", DRS_TEST_DOC, "CORP", "CRTO", "DS0000101951", "Test court order.pdf"),
   (False, STATIC_URL2, "Test court order", DRS_TEST_DOC, "CORP", "CRTO", "DS0000101952", ""),
   (False, STATIC_URL2, "Test court order", DRS_TEST_DOC, "CORP", "CRTO", "DS0000101952", None),
   (False, STATIC_URL1, "Court Order 1234", DRS_TEST_DOC, "CORP", "COSD", "DS0000101951", ""),
   (False, STATIC_URL1, "Court Order 1234", DRS_TEST_DOC, "CORP", "COSD", "DS0000101951", "Court Order.pdf"),
   (False, STATIC_URL1, None, DRS_TEST_DOC, "CORP", "COSD", "DS0000101951", "Court Order.pdf"),
   (False, STATIC_URL1, "", DRS_TEST_DOC, "CORP", "COSD", "DS0000101951", "Court Order.pdf"),
   (False, STATIC_URL1, "Unlimited Liability Corporation Information", DRS_TEST_DOC, "CORP", "CRTO", "DS0000101951", ""),
 ]
# testdata pattern is ({url}, {drs_id})
TEST_STATIC_URL_DRS_ID_DATA = [
   (STATIC_URL1, ""),
   (STATIC_URL2, "DS0000101951"),
   (STATIC_URL4, "DS0000101953"),
   (STATIC_URL5, "DS0000101954"),
]

@pytest.mark.parametrize("has_data,report_key,report_type", TEST_REPORT_META_DATA)
def test_report_meta_type(session, has_data, report_key, report_type):
    """Assert that DRS report type configuration is as expected."""
    report_meta = ReportMeta.reports.get(report_key)
    if not has_data:
        assert not report_meta
    else:
        assert report_meta
        assert report_meta.get("reportType") == report_type


@pytest.mark.parametrize("desc,doc_data,drs_data,receipt,filing,noa,cert,static", TEST_FILING_UPDATE_DATA)
def test_update_filing_docs(session, desc, doc_data, drs_data, receipt, filing, noa, cert,static):
    """Assert that updating filing output url's with DRS info works as expected."""
    doc_service: DocumentService = DocumentService()
    filing_docs = copy.deepcopy(doc_data)
    results = doc_service.update_document_list(drs_data, filing_docs, None)
    assert results
    text_results: str = json.dumps(results)
    if not receipt:
        assert text_results.find("reportType=RECEIPT") < 1
    else:
        assert text_results.find(receipt) > 0
    if not filing:
        assert text_results.find("reportType=FILING") < 1
    else:
        assert text_results.find(filing) > 0
    if not noa:
        assert text_results.find("reportType=NOA") < 1
    else:
        assert text_results.find(noa) > 0
    if not cert:
        assert text_results.find("reportType=CERT") < 1
    else:
        assert text_results.find(cert) > 0
    if not static:
        assert text_results.find("documentClass=") < 1
    else:
        assert text_results.find(static) > 0


@pytest.mark.parametrize("desc,doc_data,drs_data,receipt,filing,noa,cert,static,meta,filing_id", TEST_BUSINESS_UPDATE_DATA)
def test_update_ledger_docs(session, desc, doc_data, drs_data, receipt, filing, noa, cert,static, meta, filing_id):
    """Assert that updating business ledger filing output url's with DRS info works as expected."""
    doc_service: DocumentService = DocumentService()
    filing_docs = copy.deepcopy(doc_data)
    filing1: Filing = Filing()
    filing1.id = filing_id
    filing1._meta_data = meta  # pylint: disable=protected-access
    filing1.paper_only = False
    if filing_id == 0:
        filing1.source = filing1.Source.COLIN.value
    else:
        filing1.source = filing1.Source.LEAR.value
    results = doc_service.update_filing_documents(drs_data, filing_docs, filing1)
    assert results
    text_results: str = json.dumps(results)
    if not receipt:
        assert text_results.find("reportType=RECEIPT") < 1
    else:
        assert text_results.find(receipt) > 0
    if not filing:
        assert text_results.find("reportType=FILING") < 1
    else:
        assert text_results.find(filing) > 0
    if not noa:
        assert text_results.find("reportType=NOA") < 1
    else:
        assert text_results.find(noa) > 0
    if not cert:
        assert text_results.find("reportType=CERT") < 1
    else:
        assert text_results.find(cert) > 0
    if not static:
        assert text_results.find("documentClass=") < 1
    else:
        assert text_results.find(static) > 0


@pytest.mark.parametrize("match,url,name,drs_doc,drs_class,drs_type,drs_id,drs_filename", TEST_STATIC_DOC_MATCH_DATA)
def test_match_static_doc(session, match, url, name, drs_doc, drs_class, drs_type, drs_id, drs_filename):
    """Assert that DRS matching on static documents when building download URLs works as expected."""
    doc = copy.deepcopy(drs_doc)
    doc["documentClass"] = drs_class
    doc["documentType"] = drs_type
    doc["name"] = drs_filename
    if drs_id:
        doc["identifier"] = drs_id
    static_doc = {
        "name": name,
        "url": url
    }
    result = DocumentService().is_static_doc_match(doc, static_doc)
    assert result == match


@pytest.mark.parametrize("url,drs_id", TEST_STATIC_URL_DRS_ID_DATA)
def test_url_drs_id_doc(session, url, drs_id):
    """Assert that extracting a DRS ID from a url file key when building download URLs works as expected."""
    result = DocumentService().get_url_drs_id(url)
    assert result == drs_id


def test_create_document(app, session, mock_bearer_token, mock_doc_service):
    founding_date = datetime.now(UTC)
    business = factory_business('CP1234567', founding_date=founding_date)
    filing = copy.deepcopy(FILING_TEMPLATE)
    filing['filing']['header']['name'] = 'Involuntary Dissolution'
    completed_filing = \
        factory_completed_filing(business, filing, filing_date=founding_date + datedelta.datedelta(months=1))
    document_service = DocumentService()
    assert document_service.has_document(completed_filing.id, 'annualReport') == False
    response, status = document_service.create_document(business.identifier, completed_filing.id, 'annualReport', '3113', completed_filing.filing_type)
    assert status == HTTPStatus.CREATED
    assert response['identifier'] == 1
    assert response['url'] == 'https://document-service.com/document/1'
    assert document_service.has_document(completed_filing.id, 'annualReport') != False


def test_get_document(app, session, mock_bearer_token, mock_doc_service):
    founding_date = datetime.now(UTC)
    business = factory_business('CP1234567', founding_date=founding_date)
    filing = copy.deepcopy(FILING_TEMPLATE)
    filing['filing']['header']['name'] = 'Involuntary Dissolution'
    completed_filing = \
        factory_completed_filing(business, filing, filing_date=founding_date + datedelta.datedelta(months=1))
    document_service = DocumentService()
    assert document_service.has_document(completed_filing.id, 'annualReport') == False
    response, status = document_service.create_document(business.identifier, completed_filing.id, 'annualReport', '3113', completed_filing.filing_type)
    assert response
    response, status = document_service.get_document(completed_filing.id, 'annualReport', '3113')
    assert response
    assert status == HTTPStatus.OK
    assert document_service.has_document(completed_filing.id, 'annualReport') != False


def test_update_additional_filing_special_resolution(session):
    """Assert a FILING-2 record decorates the accompanying special resolution, not another output (#34299)."""
    doc_service = DocumentService()
    drs_params = '?reportType=FILING-2&drsId=DSR0000200001'
    doc_list = {
        'legalFilings': [
            {'dissolution': 'http://test/documents/dissolution'},
            {'specialResolution': 'http://test/documents/specialResolution'},
        ],
        'affidavit': 'http://test/documents/affidavit',
        'certificateOfDissolution': 'http://test/documents/certificateOfDissolution',
    }

    result = doc_service._update_additional_filing(doc_list, drs_params)

    assert result['legalFilings'][1]['specialResolution'] == f'http://test/documents/specialResolution{drs_params}'
    assert result['affidavit'] == 'http://test/documents/affidavit'
    assert result['legalFilings'][0]['dissolution'] == 'http://test/documents/dissolution'

def test_update_additional_filing_inline_special_resolution(session):
    """Assert a FILING-2 record decorates the inline special resolution, not the certified rules."""
    doc_service = DocumentService()
    drs_params = '?reportType=FILING-2&drsId=DSR0000200002'
    doc_list = {
        'legalFilings': [
            {'amalgamationApplication': 'http://test/documents/amalgamationApplication'},
        ],
        'certificateOfAmalgamation': 'http://test/documents/certificateOfAmalgamation',
        'certifiedRules': 'http://test/documents/certifiedRules',
        'certifiedMemorandum': 'http://test/documents/certifiedMemorandum',
        'specialResolution': 'http://test/documents/specialResolution',
    }

    result = doc_service._update_additional_filing(doc_list, drs_params, 'FILING-2')

    assert result['specialResolution'] == f'http://test/documents/specialResolution{drs_params}'
    assert result['certifiedRules'] == 'http://test/documents/certifiedRules'
    assert result['certifiedMemorandum'] == 'http://test/documents/certifiedMemorandum'
    assert result['legalFilings'][0]['amalgamationApplication'] == 'http://test/documents/amalgamationApplication'


def _drs_record(identifier: str, report_type: str, filing_id: int = 2405954) -> dict:
    return {
        "dateCreated": "2026-12-10T17:54:47+00:00",
        "datePublished": "2026-12-10T19:00:00+00:00",
        "entityIdentifier": "BC0888490",
        "eventIdentifier": filing_id,
        "identifier": identifier,
        "name": f"{report_type}.pdf",
        "productCode": "BUSINESS",
        "reportType": report_type,
        "url": ""
    }


# Two records per report type, as left behind by concurrent report requests (#35967).
DRS_DUPLICATES = [
    _drs_record("DSR0000111826", "FILING"),
    _drs_record("DSR0000111827", "CERT"),
    _drs_record("DSR0000111828", "NOA"),
    _drs_record("DSR0000111829", "CERT"),
    _drs_record("DSR0000111830", "FILING"),
    _drs_record("DSR0000111831", "NOA"),
    _drs_record("DSR0000111832", "RECEIPT"),
    _drs_record("DSR0000111833", "RECEIPT"),
]


def _assert_single_decoration(documents: dict):
    """Assert every output url carries exactly one query string, pointing at the first DRS record."""
    assert documents["certificateOfIncorporation"].endswith("?reportType=CERT&drsId=DSR0000111827")
    assert documents["noticeOfArticles"].endswith("?reportType=NOA&drsId=DSR0000111828")
    assert documents["receipt"].endswith("?reportType=RECEIPT&drsId=DSR0000111832")
    assert documents["legalFilings"][0]["incorporationApplication"].endswith(
        "?reportType=FILING&drsId=DSR0000111826")
    for url in [documents["certificateOfIncorporation"], documents["noticeOfArticles"], documents["receipt"],
                documents["legalFilings"][0]["incorporationApplication"]]:
        assert url.count("?") == 1


def test_update_filing_docs_duplicate_drs_records(session):
    """Assert the filing document list decorates each output once when the DRS holds duplicate records (#35967)."""
    results = DocumentService().update_document_list(DRS_DUPLICATES, copy.deepcopy(DOCS_MODERN), None)

    _assert_single_decoration(results["documents"])


def test_update_ledger_docs_duplicate_drs_records(session):
    """Assert the ledger document list decorates each output once when the DRS holds duplicate records (#35967)."""
    filing = Filing()
    filing.id = 2405954
    filing._meta_data = META_MODERN  # pylint: disable=protected-access
    filing.paper_only = False
    filing.source = filing.Source.LEAR.value

    results = DocumentService().update_filing_documents(DRS_DUPLICATES, copy.deepcopy(DOCS_MODERN), filing)

    _assert_single_decoration(results)


def test_update_docs_duplicate_static_documents_not_skipped(session):
    """Assert the duplicate guard only applies to report records: static documents carry no report type."""
    results = DocumentService().update_document_list(DRS_STATIC2, copy.deepcopy(DOCS_STATIC2), None)

    static_docs = results["documents"]["staticDocuments"]
    assert static_docs[0]["url"].endswith("?documentClass=CORP&drsId=DS0000100741")
    assert static_docs[1]["url"].endswith("?documentClass=CORP&drsId=DS0000100740")


@pytest.mark.parametrize("url,expected", [
    ("https://test/documents/receipt", "https://test/documents/receipt?reportType=CERT&drsId=DSR1"),
    ("https://test/documents/receipt?reportType=CERT&drsId=DSR0", "https://test/documents/receipt?reportType=CERT&drsId=DSR0"),
    ("", ""),
    (None, None),
])
def test_add_drs_params(url, expected):
    """Assert a document url is decorated with DRS params at most once."""
    assert DocumentService._add_drs_params(url, "?reportType=CERT&drsId=DSR1") == expected  # pylint: disable=protected-access


def _events_url(business_identifier: str, filing_id: int) -> str:
    url = current_app.config.get("DOCUMENT_SVC_URL").replace("/documents", "")
    product = current_app.config.get("DOCUMENT_PRODUCT_CODE")
    return f"{url}/application-reports/events/{product}/{business_identifier}/{filing_id}?includeDocuments=true"


@pytest.mark.parametrize("status,body,expected", [
    (HTTPStatus.OK, [_drs_record("DSR0000111827", "CERT", 1562866)], "DSR0000111827"),
    (HTTPStatus.OK, [_drs_record("DSR0000111828", "NOA", 1562866)], None),
    (HTTPStatus.OK, [_drs_record("DSR0000111827", "CERT", 999)], None),
    (HTTPStatus.OK, [], None),
    (HTTPStatus.NOT_FOUND, {"message": "Not Found"}, None),
])
def test_get_drs_id(app, mock_bearer_token, requests_mock, status, body, expected):  # noqa: PLR0913
    """Assert the DRS id lookup returns the matching id, and None when the DRS holds no such record."""
    with app.app_context():
        requests_mock.get(_events_url("BC3000929", 1562866), status_code=status, json=body)

        assert DocumentService().get_drs_id("BC3000929", 1562866, "CERT") == expected


@pytest.mark.parametrize("status", [
    HTTPStatus.INTERNAL_SERVER_ERROR,
    HTTPStatus.BAD_GATEWAY,
    HTTPStatus.UNAUTHORIZED,
])
def test_get_drs_id_lookup_failed(app, mock_bearer_token, requests_mock, status):
    """Assert a failed DRS lookup raises rather than reading as "not stored" (never the error response either)."""
    with app.app_context():
        requests_mock.get(_events_url("BC3000929", 1562866), status_code=status, json={"message": "boom"})

        with pytest.raises(DrsLookupError) as excinfo:
            DocumentService().get_drs_id("BC3000929", 1562866, "CERT")
        assert excinfo.value.status_code == status

        assert DocumentService().get_filing_report_by_filing_id("BC3000929", 1562866, "CERT") == (None, status)


def _report_filing(filing_id: int = 1562866) -> Filing:
    filing = Filing()
    filing.id = filing_id
    filing._filing_type = "amalgamationApplication"  # pylint: disable=protected-access
    filing.effective_date = datetime(2026, 12, 10, 17, 53, 51, tzinfo=UTC)
    return filing


def _mock_drs_report_calls(requests_mock, filing: Filing, report_type: str, existing: bool) -> tuple:
    """Mock the DRS lookup (empty or holding one record), the certified copy download and the create call."""
    base_url = current_app.config.get("DOCUMENT_SVC_URL").replace("/documents", "")
    product = current_app.config.get("DOCUMENT_PRODUCT_CODE")
    if existing:
        requests_mock.get(_events_url("BC3000929", filing.id),
                          json=[_drs_record("DSR0000111827", report_type, filing.id)])
    else:
        requests_mock.get(_events_url("BC3000929", filing.id), status_code=HTTPStatus.NOT_FOUND, json={})
    certified = requests_mock.get(f"{base_url}/application-reports/{product}/DSR0000111827?certifiedCopy=true",
                                  content=b"certified-pdf")
    post = requests_mock.post(f"{base_url}/application-reports/{product}/BC3000929/{filing.id}/{report_type}",
                              status_code=HTTPStatus.CREATED, json={"identifier": "DSR0000111827"})
    return post, certified


# testdata pattern is ({existing}, {report_type}, {report_key}, {expected_posts}, {expected_content})
TEST_CREATE_REPORT_DATA = [
    (True, "CERT", "certificateOfAmalgamation", 0, b"rendered-pdf"),
    (True, "NOA", "noticeOfArticles", 0, b"certified-pdf"),
    (False, "CERT", "certificateOfAmalgamation", 1, b"rendered-pdf"),
    (False, "NOA", "noticeOfArticles", 1, b"certified-pdf"),
]


@pytest.mark.parametrize("existing,report_type,report_key,expected_posts,expected_content", TEST_CREATE_REPORT_DATA)
def test_create_filing_report(app, mock_bearer_token, requests_mock,  # noqa: PLR0913
                              existing, report_type, report_key, expected_posts, expected_content):
    """Assert a report is stored once, and a record stored by a concurrent request after the first lookup is reused."""
    with app.app_context():
        filing = _report_filing()
        rendered = MagicMock(content=b"rendered-pdf", status_code=HTTPStatus.OK)
        post, certified = _mock_drs_report_calls(requests_mock, filing, report_type, existing)

        response = DocumentService().create_filing_report("BC3000929", filing, ReportMeta.reports[report_key], rendered)

        assert post.call_count == expected_posts
        assert response.content == expected_content
        if report_type == "CERT":
            assert response is rendered
            assert certified.call_count == 0
        if expected_posts:
            assert post.last_request.qs["consumerfilingdate"] == ["2026-12-10"]
            assert post.last_request.body == b"rendered-pdf"


@pytest.mark.parametrize("report_type,report_key", [
    ("CERT", "certificateOfAmalgamation"),
    ("NOA", "noticeOfArticles"),
])
def test_create_filing_report_lookup_failed(app, mock_bearer_token, requests_mock, report_type, report_key):
    """Assert a report is served but not stored when the DRS lookup fails: it may already be stored."""
    with app.app_context():
        filing = _report_filing()
        rendered = MagicMock(content=b"rendered-pdf", status_code=HTTPStatus.OK)
        post, certified = _mock_drs_report_calls(requests_mock, filing, report_type, existing=False)
        requests_mock.get(_events_url("BC3000929", filing.id), status_code=HTTPStatus.INTERNAL_SERVER_ERROR, json={})

        response = DocumentService().create_filing_report("BC3000929", filing, ReportMeta.reports[report_key], rendered)

        assert response is rendered
        assert post.call_count == 0
        assert certified.call_count == 0


@pytest.mark.parametrize("lookup_status,expected_posts,expected_puts,expected_content", [
    (HTTPStatus.OK, 0, 1, b"certified-pdf"),
    (HTTPStatus.NOT_FOUND, 1, 0, b"certified-pdf"),
    (HTTPStatus.INTERNAL_SERVER_ERROR, 0, 0, b"rendered-pdf"),
])
def test_replace_filing_report(app, mock_bearer_token, requests_mock,  # noqa: PLR0913
                               lookup_status, expected_posts, expected_puts, expected_content):
    """Assert a regenerated report replaces the stored one, is created when none is stored, and is only served
    when the DRS lookup fails (creating it then could add a duplicate)."""
    with app.app_context():
        filing = _report_filing()
        rendered = MagicMock(content=b"rendered-pdf", status_code=HTTPStatus.OK)
        post, _ = _mock_drs_report_calls(requests_mock, filing, "NOA", existing=lookup_status == HTTPStatus.OK)
        if lookup_status != HTTPStatus.OK:
            requests_mock.get(_events_url("BC3000929", filing.id), status_code=lookup_status, json={})
        base_url = current_app.config.get("DOCUMENT_SVC_URL").replace("/documents", "")
        product = current_app.config.get("DOCUMENT_PRODUCT_CODE")
        put = requests_mock.put(f"{base_url}/application-reports/{product}/DSR0000111827",
                                json={"identifier": "DSR0000111827"})

        response = DocumentService().replace_filing_report(
            "BC3000929", filing, ReportMeta.reports["noticeOfArticles"], rendered)

        assert post.call_count == expected_posts
        assert put.call_count == expected_puts
        assert response.content == expected_content
        if expected_puts:
            assert put.last_request.body == b"rendered-pdf"
