# Copyright © 2021 Province of British Columbia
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

"""Tests to assure the business-summary end-point.

Test-Suite to ensure that the /businesses../summary endpoint works as expected.
"""
import copy
from flask import current_app
from http import HTTPStatus


from legal_api.services.authz import PUBLIC_USER, STAFF_ROLE, SYSTEM_ROLE
from business_model.models.document import Document, DocumentType
from tests import integration_reports
from tests.unit.models import factory_business, factory_completed_filing, factory_incorporation_filing
from tests.unit.services.utils import create_header
from registry_schemas.example_data import ALTERATION, FILING_HEADER, INCORPORATION_FILING_TEMPLATE
from unittest.mock import patch, PropertyMock


@integration_reports
def test_get_document(requests_mock, session, client, jwt):
    """Assert that business summary is returned."""
    # setup
    identifier = 'CP7654321'
    factory_business(identifier)
    requests_mock.post(current_app.config.get('REPORT_SVC_URL'), json={'foo': 'bar'})
    headers = create_header(jwt, [STAFF_ROLE], identifier, **{'accept': 'application/pdf'})
    # test
    rv = client.get(f'/api/v2/businesses/{identifier}/documents/summary', headers=headers)
    # check
    assert rv.status_code == HTTPStatus.OK
    assert requests_mock.called_once
    assert requests_mock.last_request._request.headers.get('Content-Type') == 'application/json'


def test_get_document_invalid_business(session, client, jwt):
    """Assert that business summary is not returned."""
    # setup
    identifier = 'CP7654321'
    factory_business(identifier)

    # test
    rv = client.get(f'/api/v2/businesses/test/documents/summary',
                    headers=create_header(jwt, [STAFF_ROLE], identifier)
                    )
    # check
    assert rv.status_code == HTTPStatus.NOT_FOUND


def test_get_business_documents(session, client, jwt):
    """Assert that business summary is not returned."""
    # setup
    identifier = 'CP7654321'
    factory_business(identifier)
    # test
    rv = client.get(f'/api/v2/businesses/{identifier}/documents',
                    headers=create_header(jwt, [STAFF_ROLE], identifier)
                    )
    # check
    assert rv.status_code == HTTPStatus.OK
    docs_json = rv.json
    assert docs_json['documents']
    assert docs_json['documents']['summary']

def test_get_business_documents_ca(requests_mock, session, client, jwt):
    """Assert that business summary is not returned."""
    # setup
    identifier = 'CP7654321'
    factory_business(identifier)
    requests_mock.get(
        f"{current_app.config.get('AUTH_SVC_URL')}/orgs/123456/products?include_hidden=true",
        json=[{"code": "CA_SEARCH", "subscriptionStatus": "ACTIVE"}],
    )
    # test
    rv = client.get(f'/api/v2/businesses/{identifier}/documents',
                    headers=create_header(jwt, [STAFF_ROLE], identifier, **{'Account-Id': '123456'})
                    )
    # check
    assert rv.status_code == HTTPStatus.OK
    docs_json = rv.json
    assert docs_json['documents']
    assert docs_json['documents']['summary']
    assert not docs_json['documents'].get('receipt', False)


def test_get_document_invalid_authorization(session, client, jwt):
    """Assert that business summary is not returned."""
    # setup
    identifier = 'CP7654321'
    factory_business(identifier)
    # test
    rv = client.get(f'/api/v2/businesses/{identifier}/documents/summary')
    # check
    assert rv.status_code == HTTPStatus.UNAUTHORIZED


def test_get_document_without_access(app, session, client, jwt, requests_mock):
    """Assert a logged in user without access to the business gets 403 for its documents."""
    identifier = 'CP7654321'
    factory_business(identifier)
    requests_mock.get(f"{app.config.get('AUTH_SVC_URL')}/entities/{identifier}/authorizations", json={'roles': []})

    rv = client.get(f'/api/v2/businesses/{identifier}/documents/summary',
                    headers=create_header(jwt, [PUBLIC_USER], identifier))

    assert rv.status_code == HTTPStatus.FORBIDDEN


def test_get_coop_business_documents(session, client, jwt):
    """Assert that business documents have rules and memorandum."""
    identifier = 'CP1234567'
    business = factory_business(identifier)

    INCORPORATION_APPLICATION = copy.deepcopy(INCORPORATION_FILING_TEMPLATE)
    INCORPORATION_APPLICATION['filing']['incorporationApplication']['nameRequest']['nrNumber'] = 'NR 1234567'
    INCORPORATION_APPLICATION['filing']['incorporationApplication']['nameRequest']['legalName'] = 'legal_name-CP1234567'

    effective_date = INCORPORATION_APPLICATION['filing']['header']['effectiveDate']
    filing = factory_incorporation_filing(business, INCORPORATION_APPLICATION, effective_date, effective_date)

    document_rules = Document()
    document_rules.type = DocumentType.COOP_RULES.value
    document_rules.file_key = 'cooperative_rules.pdf'
    document_rules.file_name = 'coops_rules.pdf'
    document_rules.content_type = 'pdf'
    document_rules.business_id = business.id
    document_rules.filing_id = filing.id
    document_rules.save()
    assert document_rules.id

    document_memorandum = Document()
    document_memorandum.type = DocumentType.COOP_MEMORANDUM.value
    document_memorandum.file_key = 'cooperative_memorandum.pdf'
    document_memorandum.file_name = 'coops_memorandum.pdf'
    document_memorandum.content_type = 'pdf'
    document_memorandum.business_id = business.id
    document_memorandum.filing_id = filing.id
    document_memorandum.save()
    assert document_memorandum.id

    rv = client.get(f'/api/v2/businesses/{identifier}/documents',
                    headers=create_header(jwt, [STAFF_ROLE], identifier)
                    )
    assert rv.status_code == HTTPStatus.OK
    docs_json = rv.json
    assert docs_json['documents']
    assert docs_json['documents']['certifiedRules']
    assert docs_json['documents']['certifiedMemorandum']
    assert docs_json['documentsInfo']['certifiedRules']['uploaded']
    assert docs_json['documentsInfo']['certifiedRules']['key']
    assert docs_json['documentsInfo']['certifiedRules']['name']
    assert docs_json['documentsInfo']['certifiedMemorandum']['uploaded']
    assert docs_json['documentsInfo']['certifiedMemorandum']['key']
    assert docs_json['documentsInfo']['certifiedMemorandum']['name']

    # Testing scenario where we have a special resolution with the memorandum included in the resolution.
    filing = copy.deepcopy(FILING_HEADER)
    filing['filing']['header']['name'] = 'specialResolution'
    filing['filing']['alteration'] = copy.deepcopy(ALTERATION)
    filing['filing']['alteration']['memorandumInResolution'] = True
    filing['filing']['alteration']['rulesInResolution'] = True
    factory_completed_filing(business, filing)

    rv = client.get(f'/api/v2/businesses/{identifier}/documents',
                    headers=create_header(jwt, [STAFF_ROLE], identifier)
                    )
    assert rv.status_code == HTTPStatus.OK
    docs_json = rv.json
    assert docs_json['documents']
    assert docs_json['documents']['certifiedMemorandum']
    assert docs_json['documents']['certifiedRules']
    assert docs_json['documentsInfo']['certifiedRules']['uploaded']
    assert docs_json['documentsInfo']['certifiedMemorandum']['uploaded']
    assert docs_json['documentsInfo']['certifiedRules']['includedInResolutionDate']
    assert docs_json['documentsInfo']['certifiedMemorandum']['includedInResolutionDate']
    assert docs_json['documentsInfo']['certifiedRules']['includedInResolution']
    assert docs_json['documentsInfo']['certifiedMemorandum']['includedInResolution']
    assert docs_json['documentsInfo']['certifiedRules']['key']
    assert docs_json['documentsInfo']['certifiedMemorandum']['key']
    assert docs_json['documentsInfo']['certifiedRules']['name']
    assert docs_json['documentsInfo']['certifiedMemorandum']['name']

def test_get_coop_documents_with_correction_and_special_resolution(session, client, jwt):
    """Test coop documents info with both specialResolution and correction filings affecting resolutions."""
    identifier = 'CP1234567'
    business = factory_business(identifier)

    INCORPORATION_APPLICATION = copy.deepcopy(INCORPORATION_FILING_TEMPLATE)
    INCORPORATION_APPLICATION['filing']['incorporationApplication']['nameRequest']['nrNumber'] = 'NR 1234567'
    INCORPORATION_APPLICATION['filing']['incorporationApplication']['nameRequest']['legalName'] = 'legal_name-CP1234567'
    effective_date = INCORPORATION_APPLICATION['filing']['header']['effectiveDate']
    filing = factory_incorporation_filing(business, INCORPORATION_APPLICATION, effective_date, effective_date)

    document_rules = Document()
    document_rules.type = DocumentType.COOP_RULES.value
    document_rules.file_key = 'cooperative_rules.pdf'
    document_rules.file_name = 'coops_rules.pdf'
    document_rules.content_type = 'pdf'
    document_rules.business_id = business.id
    document_rules.filing_id = filing.id
    document_rules.save()

    document_memorandum = Document()
    document_memorandum.type = DocumentType.COOP_MEMORANDUM.value
    document_memorandum.file_key = 'cooperative_memorandum.pdf'
    document_memorandum.file_name = 'coops_memorandum.pdf'
    document_memorandum.content_type = 'pdf'
    document_memorandum.business_id = business.id
    document_memorandum.filing_id = filing.id
    document_memorandum.save()

    sr_date = '2020-01-01'
    cr_date = '2021-01-01'

    # Create a specialResolution filing with an earlier date
    special_resolution_filing = copy.deepcopy(FILING_HEADER)
    special_resolution_filing['filing']['header']['name'] = 'specialResolution'
    special_resolution_filing['filing']['header']['date'] = sr_date
    special_resolution_filing['filing']['alteration'] = copy.deepcopy(ALTERATION)
    special_resolution_filing['filing']['alteration']['memorandumInResolution'] = True
    special_resolution_filing['filing']['alteration']['rulesInResolution'] = True
    factory_completed_filing(business, special_resolution_filing, sr_date)

    # Create a correction filing with a later date
    correction_filing = copy.deepcopy(FILING_HEADER)
    correction_filing['filing']['header']['name'] = 'correction'
    correction_filing['filing']['header']['date'] = cr_date
    correction_filing['filing']['correction'] = {
        'rulesInResolution': True,
        'memorandumInResolution': True
    }
    factory_completed_filing(business, correction_filing, cr_date)

    # check that the includedInResolutionDate is from the correction filing (most recent date)
    rv = client.get(f'/api/v2/businesses/{identifier}/documents',
                    headers=create_header(jwt, [STAFF_ROLE], identifier))
    assert rv.status_code == HTTPStatus.OK
    docs_json = rv.json

    assert 'certifiedRules' in docs_json['documents']
    assert 'certifiedMemorandum' in docs_json['documents']

    info_rules = docs_json['documentsInfo']['certifiedRules']
    info_mem = docs_json['documentsInfo']['certifiedMemorandum']

    assert info_rules.get('includedInResolution') is True
    assert info_mem.get('includedInResolution') is True
    assert info_rules.get('includedInResolutionDate') == '2021-01-01T00:00:00+00:00'
    assert info_mem.get('includedInResolutionDate') == '2021-01-01T00:00:00+00:00'


def test_get_business_summary_involuntary_dissolution(requests_mock, session, client, jwt, monkeypatch):
    """Assert that business summary returns correct information for Involuntary Dissolution."""
    # setup
    identifier = 'CP7654321'
    business = factory_business(identifier, entity_type='BEN', state='HISTORICAL')

    # create a dissolution filing with involuntary dissolution
    INVOLUNTARY_DISSOLUTION = {
        'filing': {
            'header': {
                'name': 'dissolution',
                'date': '2023-01-19T19:08:53.733202+00:00',
                'certifiedBy': 'full name',
                'filingId': 1,
                'effectiveDate': '2023-01-19T19:08:53.733202+00:00'
            },
            'business': {
                'identifier': 'CP7654321',
                'legalName': 'CP7654321 B.C. LTD.',
                'legalType': 'BEN'
            },
            'dissolution': {
                'dissolutionDate': '2023-01-19',
                'dissolutionType': 'involuntary',
            }
        }
    }

    # create and save the filing
    factory_completed_filing(business, INVOLUNTARY_DISSOLUTION, filing_type='dissolution',
                                      filing_sub_type='involuntary')
    monkeypatch.setattr(
        'legal_api.services.flags.value',
        lambda flag: "CP BEN SP GP CBEN BC CC ULC C CCC CUL"  if flag == 'enabled-business-summary-entities' else {}
    )
    # mock the meta_data property
    with patch('business_model.models.Filing.meta_data', new_callable=PropertyMock) as mock_meta_data:
        mock_meta_data.return_value = {
            'dissolution': {
                'dissolutionType': 'involuntary',
                'dissolutionDate': '2023-01-19'
            },
            "legalFilings": [
                "dissolution"
            ],
        }

        # mock the external report service
        requests_mock.post(current_app.config.get('REPORT_SVC_URL'), json={'foo': 'bar'})
        headers = create_header(jwt, [STAFF_ROLE], identifier, **{'accept': 'application/json'})

        # test
        rv = client.get(f'/api/v2/businesses/{identifier}/documents/summary', headers=headers)

        # check
        assert rv.status_code == HTTPStatus.OK
        response_json = rv.json

        # check response content
        assert 'business' in response_json
        assert response_json['business']['identifier'] == identifier
        assert response_json['business']['state'] == 'HISTORICAL'
        assert response_json['reportType'] == 'summary'

        # ensure the dissolution filing is included in stateFilings
        assert 'stateFilings' in response_json
        assert len(response_json['stateFilings']) > 0
        state_filing = response_json['stateFilings'][0]
        assert state_filing['filingType'] == 'dissolution'
        assert state_filing['filingName'] == 'Involuntary Dissolution'


def test_regenerate_documents(mocker, session, client, jwt):
    """Assert that we can regenerate documents for a filing."""
    # setup
    identifier = 'CP7654321'
    business = factory_business(identifier)
    filing_json = copy.deepcopy(FILING_HEADER)
    filing_json['filing']['header']['name'] = 'specialResolution'
    filing_json['filing']['alteration'] = copy.deepcopy(ALTERATION)
    filing_json['filing']['alteration']['memorandumInResolution'] = True
    filing_json['filing']['alteration']['rulesInResolution'] = True
    filing = factory_completed_filing(business, filing_json)

    mocker.patch('legal_api.resources.v2.business.business_filings.business_documents.get_pdf',
                 return_value=(b'pdf-content', HTTPStatus.OK))
    headers = create_header(jwt, [SYSTEM_ROLE], identifier)
    # test
    rv = client.post(f'/api/v2/businesses/{identifier}/filings/{filing.id}/documents/regenerate', headers=headers)
    # check
    assert rv.status_code == HTTPStatus.OK


def test_regenerate_documents_invalid_business_filing(session, client, jwt):
    """Assert that regenerating documents for an invalid business or filing returns 404."""
    identifier = 'CP7654321'
    headers = create_header(jwt, [SYSTEM_ROLE], identifier)
    # test with invalid filing id
    rv = client.post(f'/api/v2/businesses/{identifier}/filings/9999/documents/regenerate', headers=headers)
    assert rv.status_code == HTTPStatus.NOT_FOUND


