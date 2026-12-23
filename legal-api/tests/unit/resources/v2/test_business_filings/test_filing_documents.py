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

"""Tests to assure the business-filing end-point - LEDGER SEARCH

Test-Suite to ensure that the /businesses/_id_/filings LEDGER SEARCH endpoint is working as expected.
"""
import base64
import copy
import json
import re
from datetime import UTC, datetime
from http import HTTPStatus
import requests_mock

import pytest
from flask import current_app
from registry_schemas.example_data import (
    AGM_EXTENSION,
    AGM_LOCATION_CHANGE,
    AMALGAMATION_APPLICATION,
    ANNUAL_REPORT,
    CHANGE_OF_ADDRESS,
    CHANGE_OF_DIRECTORS,
    CHANGE_OF_LIQUIDATORS,
    CHANGE_OF_OFFICERS,
    CHANGE_OF_RECEIVERS,
    CHANGE_OF_REGISTRATION,
    CONSENT_CONTINUATION_OUT,
    CONTINUATION_IN,
    CONTINUATION_OUT,
    CORRECTION_AR,
    CORRECTION_CP_SPECIAL_RESOLUTION,
    CORRECTION_INCORPORATION,
    COURT_ORDER,
    DISSOLUTION,
    FILING_HEADER,
    FIRMS_CONVERSION,
    REGISTRATION,
    RESTORATION,
    SPECIAL_RESOLUTION,
)
from registry_schemas.example_data.schema_data import ALTERATION, INCORPORATION, CONTINUATION_IN

from legal_api.core import Filing
from business_model.models import Business, RegistrationBootstrap, Review, ReviewResult, ReviewStatus
from legal_api.services.authz import BASIC_USER, PUBLIC_USER, STAFF_ROLE
from tests.unit.models import (  # noqa:E501,I001
    factory_business,
    factory_completed_filing,
    factory_filing,
)
from tests.unit.services.utils import create_header, mock_new_feature

ADMIN_DISSOLUTION = copy.deepcopy(DISSOLUTION)
ADMIN_DISSOLUTION['dissolutionType'] = 'administrative'
CHANGE_OF_RECEIVERS['type'] = 'appointReceiver'
DELAY_DISSOLUTION = {
    'dissolutionType': 'delay',
    'delayType': 'default'
}
CORRECTION_CP_SPECIAL_RESOLUTION['correctedFilingType'] = 'incorporationApplication'

def mock_auth(headers: dict):
    """Return a stub for flask.request.headers.get."""
    return lambda key, default=None: headers.get(key, default)


def basic_test_helper():
    identifier = 'CP7654321'
    business = factory_business(identifier)

    filing_json = FILING_HEADER
    filing_json['specialResolution'] = SPECIAL_RESOLUTION
    filing_date = datetime.now(UTC)
    filing = factory_completed_filing(business, filing_json, filing_date=filing_date)

    return business, filing


def test_not_authorized(session, client, jwt):
    """Assert the the call fails for unauthorized access."""
    business, filing = basic_test_helper()

    MISSING_ROLES = ['SOME RANDO ROLE', ]

    rv = client.get(f'/api/v2/businesses/{business.identifier}/filings/{filing.id}/documents',
                    headers=create_header(jwt, MISSING_ROLES, business.identifier))

    assert rv.status_code == HTTPStatus.FORBIDDEN
    assert rv.json.get('message')
    assert business.identifier in rv.json.get('message')


def test_missing_business(session, client, jwt):
    """Assert the the call fails for missing business."""
    business, filing = basic_test_helper()

    not_the_business_identifier = 'ABC123'

    rv = client.get(f'/api/v2/businesses/{not_the_business_identifier}/filings/{filing.id}/documents',
                    headers=create_header(jwt, [STAFF_ROLE, ], business.identifier))

    assert rv.status_code == HTTPStatus.NOT_FOUND
    assert rv.json.get('message')
    assert not_the_business_identifier in rv.json.get('message')


def test_missing_filing(session, client, jwt):
    """Assert the the call fails for missing business."""
    business, filing = basic_test_helper()

    wrong_filing_number = 999999999

    rv = client.get(f'/api/v2/businesses/{business.identifier}/filings/{wrong_filing_number}/documents',
                    headers=create_header(jwt, [STAFF_ROLE, ], business.identifier))

    assert rv.status_code == HTTPStatus.NOT_FOUND
    assert rv.json.get('message')
    assert str(wrong_filing_number) in rv.json.get('message')


def test_unpaid_filing(session, client, jwt):
    identifier = 'CP7654321'
    business = factory_business(identifier)

    filing_json = FILING_HEADER
    filing_json['specialResolution'] = SPECIAL_RESOLUTION
    filing_date = datetime.now(UTC)
    filing = factory_filing(business, filing_json, filing_date=filing_date)

    rv = client.get(f'/api/v2/businesses/{business.identifier}/filings/{filing.id}/documents',
                    headers=create_header(jwt, [STAFF_ROLE], business.identifier))

    assert rv.status_code == HTTPStatus.NOT_FOUND
    assert rv.json == {}


base_url = 'https://LEGAL_API_BASE_URL'

ALTERATION_WITHOUT_NR = copy.deepcopy(ALTERATION)
del ALTERATION_WITHOUT_NR['nameRequest']['nrNumber']
del ALTERATION_WITHOUT_NR['nameRequest']['legalName']

ALTERATION_MEMORANDUM_RULES_IN_RESOLUTION = copy.deepcopy(ALTERATION)
ALTERATION_MEMORANDUM_RULES_IN_RESOLUTION['memorandumInResolution'] = True
ALTERATION_MEMORANDUM_RULES_IN_RESOLUTION['rulesInResolution'] = True

MOCK_NOTICE_OF_WITHDRAWAL = {}
MOCK_NOTICE_OF_WITHDRAWAL['courtOrder'] = copy.deepcopy(COURT_ORDER)
MOCK_NOTICE_OF_WITHDRAWAL['filingId'] = '123456'
MOCK_NOTICE_OF_WITHDRAWAL['hasTakenEffect'] = False
MOCK_NOTICE_OF_WITHDRAWAL['partOfPoa'] = False


def make_expected_documents(identifier, expected_docs=None, expected_legal_filings=None):
    """Build expected documents response dict for test assertions."""
    if expected_docs is None and expected_legal_filings is None:
        return {}
    docs = {}
    for doc in (expected_docs or []):
        docs[doc] = f"{base_url}/api/v2/businesses/{identifier}/filings/1/documents/{doc}"
    if expected_legal_filings is not None:
        docs["legalFilings"] = [
            {lf: f"{base_url}/api/v2/businesses/{identifier}/filings/1/documents/{lf}"}
            for lf in expected_legal_filings
        ]
    return {"documents": docs}


@pytest.mark.parametrize('test_name, identifier, entity_type, filing_name, legal_filing, status, expected_docs, expected_legal_filings, additional_filing, expected_http_code, payment_completion_date', [
    ('special_res_paper', 'CP7654321', Business.LegalTypes.COOP.value, 'specialResolution', SPECIAL_RESOLUTION, Filing.Status.PAPER_ONLY, None, None, None, HTTPStatus.NOT_FOUND, None),
    ('special_res_pending', 'CP7654321', Business.LegalTypes.COOP.value, 'specialResolution', SPECIAL_RESOLUTION, Filing.Status.PENDING, None, None, None, HTTPStatus.NOT_FOUND, None),
    ('special_res_paid', 'CP7654321', Business.LegalTypes.COOP.value, 'specialResolution', SPECIAL_RESOLUTION, Filing.Status.PAID, ['receipt'], ['specialResolution'], None, HTTPStatus.OK, '2017-10-01'),
    ('special_res_completed', 'CP7654321', Business.LegalTypes.COOP.value, 'specialResolution', SPECIAL_RESOLUTION, Filing.Status.COMPLETED, ['certifiedRules', 'receipt', 'specialResolutionApplication'], ['specialResolution'], None, HTTPStatus.OK, '2017-10-01'),
    ('special_res_rules_memorandum_included_completed', 'CP7654321', Business.LegalTypes.COOP.value, 'specialResolution', SPECIAL_RESOLUTION, Filing.Status.COMPLETED, ['certifiedRules', 'receipt', 'specialResolutionApplication'], ['specialResolution'], ('alteration', ALTERATION_MEMORANDUM_RULES_IN_RESOLUTION), HTTPStatus.OK, '2017-10-01'),
    ('special_res_correction', 'CP7654321', Business.LegalTypes.COOP.value, 'correction', CORRECTION_CP_SPECIAL_RESOLUTION, Filing.Status.COMPLETED, ['certificateOfNameCorrection', 'certifiedRules', 'receipt', 'specialResolution'], ['correction'], None, HTTPStatus.OK, '2017-10-01'),
    ('cp_ia_completed', 'CP7654321', Business.LegalTypes.COOP.value, 'incorporationApplication', INCORPORATION, Filing.Status.COMPLETED, ['receipt', 'certificateOfIncorporation', 'certifiedMemorandum', 'certifiedRules'], ['incorporationApplication'], None, HTTPStatus.OK, '2017-10-01'),
    ('ben_ia_completed', 'BC7654321', Business.LegalTypes.BCOMP.value, 'incorporationApplication', INCORPORATION, Filing.Status.COMPLETED, ['receipt', 'certificateOfIncorporation', 'noticeOfArticles'], ['incorporationApplication'], None, HTTPStatus.OK, '2017-10-01'),
    ('ben_ia_completed', 'BC7654321', Business.LegalTypes.BCOMP.value, 'incorporationApplication', INCORPORATION, Filing.Status.COMPLETED, ['certificateOfIncorporation', 'noticeOfArticles'], ['incorporationApplication'], None, HTTPStatus.OK, None),
    ('ben_correction_completed', 'BC7654321', Business.LegalTypes.BCOMP.value, 'correction', CORRECTION_INCORPORATION['filing']['correction'], Filing.Status.COMPLETED, ['receipt', 'noticeOfArticles'], ['correction'], None, HTTPStatus.OK, '2017-10-01'),
    ('cbc_correction_completed', 'BC7654321', Business.LegalTypes.COMP.value, 'correction', CORRECTION_INCORPORATION['filing']['correction'], Filing.Status.COMPLETED, ['receipt', 'noticeOfArticles', 'certificateOfContinuation'], ['correction'], None, HTTPStatus.OK, '2017-10-01'),
    ('bc_amal_correction_completed', 'BC7654321', Business.LegalTypes.COMP.value, 'correction', CORRECTION_INCORPORATION['filing']['correction'], Filing.Status.COMPLETED, ['receipt', 'noticeOfArticles', 'certificateOfAmalgamation'], ['correction'], None, HTTPStatus.OK, '2017-10-01'),
    ('bc_correction_completed', 'BC7654321', Business.LegalTypes.COMP.value, 'correction', CORRECTION_INCORPORATION['filing']['correction'], Filing.Status.COMPLETED, ['receipt', 'noticeOfArticles'], ['correction'], None, HTTPStatus.OK, '2017-10-01'),
    ('ccc_correction_completed', 'BC7654321', Business.LegalTypes.BC_CCC.value, 'correction', CORRECTION_INCORPORATION['filing']['correction'], Filing.Status.COMPLETED, ['receipt', 'noticeOfArticles'], ['correction'], None, HTTPStatus.OK, '2017-10-01'),
    ('ulc_correction_completed', 'BC7654321', Business.LegalTypes.BC_ULC_COMPANY.value, 'correction', CORRECTION_INCORPORATION['filing']['correction'], Filing.Status.COMPLETED, ['receipt', 'noticeOfArticles'], ['correction'], None, HTTPStatus.OK, '2017-10-01'),
    ('ben_alteration_completed', 'BC7654321', Business.LegalTypes.BCOMP.value, 'alteration', ALTERATION_WITHOUT_NR, Filing.Status.COMPLETED, ['receipt', 'noticeOfArticles'], ['alteration'], None, HTTPStatus.OK, '2017-10-01'),
    ('bc_alteration_completed', 'BC7654321', Business.LegalTypes.COMP.value, 'alteration', ALTERATION_WITHOUT_NR, Filing.Status.COMPLETED, ['receipt', 'noticeOfArticles'], ['alteration'], None, HTTPStatus.OK, '2017-10-01'),
    ('cc_alteration_completed', 'BC7654321', Business.LegalTypes.BC_CCC.value, 'alteration', ALTERATION_WITHOUT_NR, Filing.Status.COMPLETED, ['receipt', 'noticeOfArticles'], ['alteration'], None, HTTPStatus.OK, '2017-10-01'),
    ('ulc_alteration_completed', 'BC7654321', Business.LegalTypes.BC_ULC_COMPANY.value, 'alteration', ALTERATION_WITHOUT_NR, Filing.Status.COMPLETED, ['receipt', 'noticeOfArticles'], ['alteration'], None, HTTPStatus.OK, '2017-10-01'),
    ('ben_alteration_with_nr_completed', 'BC7654321', Business.LegalTypes.BCOMP.value, 'alteration', ALTERATION, Filing.Status.COMPLETED, ['receipt', 'certificateOfNameChange', 'noticeOfArticles'], ['alteration'], None, HTTPStatus.OK, '2017-10-01'),
    ('ben_changeOfDirector', 'BC7654321', Business.LegalTypes.BCOMP.value, 'changeOfDirectors', CHANGE_OF_DIRECTORS, Filing.Status.COMPLETED, ['receipt', 'noticeOfArticles'], ['changeOfDirectors'], None, HTTPStatus.OK, '2017-10-01'),
    ('bc_changeOfDirector', 'BC7654321', Business.LegalTypes.COMP.value, 'changeOfDirectors', CHANGE_OF_DIRECTORS, Filing.Status.COMPLETED, ['receipt', 'noticeOfArticles'], ['changeOfDirectors'], None, HTTPStatus.OK, '2017-10-01'),
    ('cc_changeOfDirector', 'BC7654321', Business.LegalTypes.BC_CCC.value, 'changeOfDirectors', CHANGE_OF_DIRECTORS, Filing.Status.COMPLETED, ['receipt', 'noticeOfArticles'], ['changeOfDirectors'], None, HTTPStatus.OK, '2017-10-01'),
    ('ulc_changeOfDirector', 'BC7654321', Business.LegalTypes.BC_ULC_COMPANY.value, 'changeOfDirectors', CHANGE_OF_DIRECTORS, Filing.Status.COMPLETED, ['receipt', 'noticeOfArticles'], ['changeOfDirectors'], None, HTTPStatus.OK, '2017-10-01'),
    ('cp_correction_ar', 'CP7654321', Business.LegalTypes.COOP.value, 'correction', CORRECTION_AR, Filing.Status.COMPLETED, ['receipt'], ['correction'], None, HTTPStatus.OK, '2017-10-01'),
    ('cp_changeOfDirector', 'CP7654321', Business.LegalTypes.COOP.value, 'changeOfDirectors', CHANGE_OF_DIRECTORS, Filing.Status.COMPLETED, ['receipt'], ['changeOfDirectors'], None, HTTPStatus.OK, '2017-10-01'),
    ('cp_dissolution_completed', 'CP7654321', Business.LegalTypes.COOP.value, 'dissolution', DISSOLUTION, Filing.Status.COMPLETED, ['affidavit', 'certificateOfDissolution', 'receipt'], ['dissolution', 'specialResolution'], ('specialResolution', SPECIAL_RESOLUTION), HTTPStatus.OK, '2017-10-01'),
    ('cp_dissolution_paid', 'CP7654321', Business.LegalTypes.COOP.value, 'dissolution', DISSOLUTION, Filing.Status.PAID, ['receipt'], ['dissolution'], None, HTTPStatus.OK, '2017-10-01'),
    ('ben_dissolution_completed', 'BC7654321', 'BEN', 'dissolution', DISSOLUTION, Filing.Status.COMPLETED, ['receipt', 'certificateOfDissolution'], ['dissolution'], None, HTTPStatus.OK, '2017-10-01'),
    ('ben_dissolution_paid', 'BC7654321', 'BEN', 'dissolution', DISSOLUTION, Filing.Status.PAID, ['receipt'], ['dissolution'], None, HTTPStatus.OK, '2017-10-01'),
    ('bc_dissolution_completed', 'BC7654321', 'BC', 'dissolution', DISSOLUTION, Filing.Status.COMPLETED, ['receipt', 'certificateOfDissolution'], ['dissolution'], None, HTTPStatus.OK, '2017-10-01'),
    ('cc_dissolution_completed', 'BC7654321', 'CC', 'dissolution', DISSOLUTION, Filing.Status.COMPLETED, ['receipt', 'certificateOfDissolution'], ['dissolution'], None, HTTPStatus.OK, '2017-10-01'),
    ('bc_delay_dissolution_completed', 'BC7654321', 'BC', 'dissolution', DELAY_DISSOLUTION, Filing.Status.COMPLETED, ['receipt'], None, None, HTTPStatus.OK, '2017-10-01'),
    ('bc_delay_dissolution_paid', 'BC7654321', 'BC', 'dissolution', DELAY_DISSOLUTION, Filing.Status.PAID, ['receipt'], None, None, HTTPStatus.OK, '2017-10-01'),
    ('sp_registration_paid', 'FM7654321', 'SP', 'registration', REGISTRATION, Filing.Status.PAID, ['receipt'], None, None, HTTPStatus.OK, '2017-10-01'),
    ('sp_registration_completed', 'FM7654321', 'SP', 'registration', REGISTRATION, Filing.Status.COMPLETED, ['receipt'], ['registration'], None, HTTPStatus.OK, '2017-10-01'),
    ('gp_registration_paid', 'FM7654321', 'GP', 'registration', REGISTRATION, Filing.Status.PAID, ['receipt'], None, None, HTTPStatus.OK, '2017-10-01'),
    ('gp_registration_completed', 'FM7654321', 'GP', 'registration', REGISTRATION, Filing.Status.COMPLETED, ['receipt'], ['registration'], None, HTTPStatus.OK, '2017-10-01'),
    ('sp_change_of_registration_paid', 'FM7654321', 'SP', 'changeOfRegistration', CHANGE_OF_REGISTRATION, Filing.Status.PAID, ['receipt'], ['changeOfRegistration'], None, HTTPStatus.OK, '2017-10-01'),
    ('sp_change_of_registration_completed', 'FM7654321', 'SP', 'changeOfRegistration', CHANGE_OF_REGISTRATION, Filing.Status.COMPLETED, ['receipt', 'amendedRegistrationStatement'], ['changeOfRegistration'], None, HTTPStatus.OK, '2017-10-01'),
    ('gp_change_of_registration_paid', 'FM7654321', 'GP', 'changeOfRegistration', CHANGE_OF_REGISTRATION, Filing.Status.PAID, ['receipt'], ['changeOfRegistration'], None, HTTPStatus.OK, '2017-10-01'),
    ('gp_change_of_registration_completed', 'FM7654321', 'GP', 'changeOfRegistration', CHANGE_OF_REGISTRATION, Filing.Status.COMPLETED, ['receipt', 'amendedRegistrationStatement'], ['changeOfRegistration'], None, HTTPStatus.OK, '2017-10-01'),
    ('sp_ia_completed', 'FM7654321', Business.LegalTypes.SOLE_PROP.value, 'conversion', FIRMS_CONVERSION, Filing.Status.COMPLETED, [], None, None, HTTPStatus.OK, None),
    ('gp_ia_completed', 'FM7654321', Business.LegalTypes.PARTNERSHIP.value, 'conversion', FIRMS_CONVERSION, Filing.Status.COMPLETED, [], None, None, HTTPStatus.OK, None),
    ('bc_change_of_liquidators_intent_completed', 'BC7654321', Business.LegalTypes.BCOMP.value, 'changeOfLiquidators', CHANGE_OF_LIQUIDATORS, Filing.Status.COMPLETED, ['receipt'], ['changeOfLiquidators'], None, HTTPStatus.OK, '2020-10-01'),
    ('bc_change_of_liquidators_intent_paid', 'BC7654321', Business.LegalTypes.BCOMP.value, 'changeOfLiquidators', CHANGE_OF_LIQUIDATORS, Filing.Status.PAID, ['receipt'], None, None, HTTPStatus.OK, '2020-10-01'),
    ('bc_change_of_liquidators_appoint_completed', 'BC7654321', Business.LegalTypes.BCOMP.value, 'changeOfLiquidators', {**CHANGE_OF_LIQUIDATORS, 'type': 'appointLiquidator'}, Filing.Status.COMPLETED, ['receipt'], ['changeOfLiquidators'], None, HTTPStatus.OK, '2020-10-01'),
    ('bc_change_of_liquidators_appoint_paid', 'BC7654321', Business.LegalTypes.BCOMP.value, 'changeOfLiquidators', {**CHANGE_OF_LIQUIDATORS, 'type': 'appointLiquidator'}, Filing.Status.PAID, ['receipt'], None, None, HTTPStatus.OK, '2020-10-01'),
    ('bc_change_of_liquidators_cease_completed', 'BC7654321', Business.LegalTypes.BCOMP.value, 'changeOfLiquidators', {**CHANGE_OF_LIQUIDATORS, 'type': 'ceaseLiquidator'}, Filing.Status.COMPLETED, ['receipt'], ['changeOfLiquidators'], None, HTTPStatus.OK, '2020-10-01'),
    ('bc_change_of_liquidators_cease_paid', 'BC7654321', Business.LegalTypes.BCOMP.value, 'changeOfLiquidators', {**CHANGE_OF_LIQUIDATORS, 'type': 'ceaseLiquidator'}, Filing.Status.PAID, ['receipt'], None, None, HTTPStatus.OK, '2020-10-01'),
    ('bc_change_of_liquidators_change_address_completed', 'BC7654321', Business.LegalTypes.BCOMP.value, 'changeOfLiquidators', {**CHANGE_OF_LIQUIDATORS, 'type': 'changeAddressLiquidator'}, Filing.Status.COMPLETED, ['receipt'], ['changeOfLiquidators'], None, HTTPStatus.OK, '2020-10-01'),
    ('bc_change_of_liquidators_change_address_paid', 'BC7654321', Business.LegalTypes.BCOMP.value, 'changeOfLiquidators', {**CHANGE_OF_LIQUIDATORS, 'type': 'changeAddressLiquidator'}, Filing.Status.PAID, ['receipt'], None, None, HTTPStatus.OK, '2020-10-01'),
    ('bc_change_of_liquidators_liquidation_report_completed', 'BC7654321', Business.LegalTypes.BCOMP.value, 'changeOfLiquidators', {**CHANGE_OF_LIQUIDATORS, 'type': 'liquidationReport'}, Filing.Status.COMPLETED, ['receipt'], ['changeOfLiquidators'], None, HTTPStatus.OK, '2020-10-01'),
    ('bc_change_of_liquidators_liquidation_report_paid', 'BC7654321', Business.LegalTypes.BCOMP.value, 'changeOfLiquidators', {**CHANGE_OF_LIQUIDATORS, 'type': 'liquidationReport'}, Filing.Status.PAID, ['receipt'], None, None, HTTPStatus.OK, '2020-10-01'),
    ('bc_change_of_officers_completed', 'BC7654321', Business.LegalTypes.BCOMP.value, 'changeOfOfficers', CHANGE_OF_OFFICERS, Filing.Status.COMPLETED, ['receipt'], None, None, HTTPStatus.OK, '2017-10-01'),
    ('bc_change_of_officers_paid', 'BC7654321', Business.LegalTypes.BCOMP.value, 'changeOfOfficers', CHANGE_OF_OFFICERS, Filing.Status.PAID, [], None, None, HTTPStatus.OK, None),
    ('bc_change_of_receivers_completed', 'BC7654321', Business.LegalTypes.BCOMP.value, 'changeOfReceivers', CHANGE_OF_RECEIVERS, Filing.Status.COMPLETED, ['receipt'], None, None, HTTPStatus.OK, '2020-10-01'),
    ('bc_change_of_receivers_paid', 'BC7654321', Business.LegalTypes.BCOMP.value, 'changeOfReceivers', CHANGE_OF_RECEIVERS, Filing.Status.PAID, [], None, None, HTTPStatus.OK, None),
    ('sp_dissolution_completed', 'FM7654321', 'SP', 'dissolution', DISSOLUTION, Filing.Status.COMPLETED, ['receipt'], ['dissolution'], None, HTTPStatus.OK, '2017-10-01'),
    ('sp_dissolution_paid', 'FM7654321', 'SP', 'dissolution', DISSOLUTION, Filing.Status.PAID, ['receipt'], None, None, HTTPStatus.OK, '2017-10-01'),
    ('gp_dissolution_completed', 'FM7654321', 'GP', 'dissolution', DISSOLUTION, Filing.Status.COMPLETED, ['receipt'], ['dissolution'], None, HTTPStatus.OK, '2017-10-01'),
    ('gp_dissolution_paid', 'FM7654321', 'GP', 'dissolution', DISSOLUTION, Filing.Status.PAID, ['receipt'], None, None, HTTPStatus.OK, '2017-10-01'),
    ('ulc_ia_paid', 'BC7654321', Business.LegalTypes.BC_ULC_COMPANY.value, 'incorporationApplication', INCORPORATION, Filing.Status.PAID, ['receipt'], ['incorporationApplication'], None, HTTPStatus.OK, '2017-10-01'),
    ('ulc_ia_completed', 'BC7654321', Business.LegalTypes.BC_ULC_COMPANY.value, 'incorporationApplication', INCORPORATION, Filing.Status.COMPLETED, ['receipt', 'certificateOfIncorporation', 'noticeOfArticles'], ['incorporationApplication'], None, HTTPStatus.OK, '2017-10-01'),
    ('cc_ia_paid', 'BC7654321', Business.LegalTypes.BC_CCC.value, 'incorporationApplication', INCORPORATION, Filing.Status.PAID, ['receipt'], ['incorporationApplication'], None, HTTPStatus.OK, '2017-10-01'),
    ('cc_ia_completed', 'BC7654321', Business.LegalTypes.BC_CCC.value, 'incorporationApplication', INCORPORATION, Filing.Status.COMPLETED, ['receipt', 'certificateOfIncorporation', 'noticeOfArticles'], ['incorporationApplication'], None, HTTPStatus.OK, '2017-10-01'),
    ('bc_ia_paid', 'BC7654321', Business.LegalTypes.COMP.value, 'incorporationApplication', INCORPORATION, Filing.Status.PAID, ['receipt'], ['incorporationApplication'], None, HTTPStatus.OK, '2017-10-01'),
    ('bc_ia_completed', 'BC7654321', Business.LegalTypes.COMP.value, 'incorporationApplication', INCORPORATION, Filing.Status.COMPLETED, ['receipt', 'certificateOfIncorporation', 'noticeOfArticles'], ['incorporationApplication'], None, HTTPStatus.OK, '2017-10-01'),
    ('bc_ia_completed', 'BC7654321', Business.LegalTypes.COMP.value, 'incorporationApplication', INCORPORATION, Filing.Status.WITHDRAWN, ['receipt'], ['incorporationApplication'], None, HTTPStatus.OK, '2017-10-01'),
    ('bc_annual_report_completed', 'BC7654321', Business.LegalTypes.COMP.value, 'annualReport', ANNUAL_REPORT, Filing.Status.COMPLETED, ['receipt'], ['annualReport'], None, HTTPStatus.OK, '2017-10-01'),
    ('ccc_annual_report_completed', 'BC7654321', Business.LegalTypes.BC_CCC.value, 'annualReport', ANNUAL_REPORT, Filing.Status.COMPLETED, ['receipt'], ['annualReport'], None, HTTPStatus.OK, '2017-10-01'),
    ('ulc_annual_report_completed', 'BC7654321', Business.LegalTypes.BC_ULC_COMPANY.value, 'annualReport', ANNUAL_REPORT, Filing.Status.COMPLETED, ['receipt'], ['annualReport'], None, HTTPStatus.OK, '2017-10-01'),
    ('cp_annual_report_completed', 'CP7654321', Business.LegalTypes.COOP.value, 'annualReport', ANNUAL_REPORT, Filing.Status.COMPLETED, ['receipt'], ['annualReport'], None, HTTPStatus.OK, '2017-10-01'),
    ('ben_annual_report_completed', 'BC7654321', Business.LegalTypes.BCOMP.value, 'annualReport', ANNUAL_REPORT, Filing.Status.COMPLETED, ['receipt'], ['annualReport'], None, HTTPStatus.OK, '2017-10-01'),
    ('bc_annual_report_paid', 'BC7654321', Business.LegalTypes.COMP.value, 'annualReport', ANNUAL_REPORT, Filing.Status.PAID, ['receipt'], ['annualReport'], None, HTTPStatus.OK, '2017-10-01'),
    ('ccc_annual_report_paid', 'BC7654321', Business.LegalTypes.BC_CCC.value, 'annualReport', ANNUAL_REPORT, Filing.Status.PAID, ['receipt'], ['annualReport'], None, HTTPStatus.OK, '2017-10-01'),
    ('ulc_annual_report_paid', 'BC7654321', Business.LegalTypes.BC_ULC_COMPANY.value, 'annualReport', ANNUAL_REPORT, Filing.Status.PAID, ['receipt'], ['annualReport'], None, HTTPStatus.OK, '2017-10-01'),
    ('cp_annual_report_paid', 'CP7654321', Business.LegalTypes.COOP.value, 'annualReport', ANNUAL_REPORT, Filing.Status.PAID, ['receipt'], ['annualReport'], None, HTTPStatus.OK, '2017-10-01'),
    ('ben_annual_report_paid', 'BC7654321', Business.LegalTypes.BCOMP.value, 'annualReport', ANNUAL_REPORT, Filing.Status.PAID, ['receipt'], ['annualReport'], None, HTTPStatus.OK, '2017-10-01'),
    ('ben_agmExtension_completed', 'BC7654321', Business.LegalTypes.BCOMP.value, 'agmExtension', AGM_EXTENSION, Filing.Status.COMPLETED, ['letterOfAgmExtension', 'receipt'], ['agmExtension'], None, HTTPStatus.OK, '2017-10-01'),
    ('ben_agmExtension_paid', 'BC7654321', Business.LegalTypes.BCOMP.value, 'agmExtension', AGM_EXTENSION, Filing.Status.PAID, ['receipt'], ['agmExtension'], None, HTTPStatus.OK, '2017-10-01'),
    ('ben_agmExtension_awaiting_review', 'BC7654321', Business.LegalTypes.BCOMP.value, 'agmExtension', AGM_EXTENSION, Filing.Status.AWAITING_REVIEW, ['receipt'], ['agmExtension'], None, HTTPStatus.OK, '2017-10-01'),
    ('ben_agmExtension_awaiting_review_no_payment', 'BC7654321', Business.LegalTypes.BCOMP.value, 'agmExtension', AGM_EXTENSION, Filing.Status.AWAITING_REVIEW, [], ['agmExtension'], None, HTTPStatus.OK, None),
    ('ben_agmExtension_rejected', 'BC7654321', Business.LegalTypes.BCOMP.value, 'agmExtension', AGM_EXTENSION, Filing.Status.REJECTED, ['receipt'], ['agmExtension'], None, HTTPStatus.OK, '2017-10-01'),
    ('ben_agmLocationChange_awaiting_review', 'BC7654321', Business.LegalTypes.BCOMP.value, 'agmLocationChange', AGM_LOCATION_CHANGE, Filing.Status.AWAITING_REVIEW, None, None, None, HTTPStatus.NOT_FOUND, '2017-10-01'),
    ('ben_agmLocationChange_rejected', 'BC7654321', Business.LegalTypes.BCOMP.value, 'agmLocationChange', AGM_LOCATION_CHANGE, Filing.Status.REJECTED, None, None, None, HTTPStatus.NOT_FOUND, '2017-10-01'),
    ('ben_agmLocationChange_completed', 'BC7654321', Business.LegalTypes.BCOMP.value, 'agmLocationChange', AGM_LOCATION_CHANGE, Filing.Status.COMPLETED, ['letterOfAgmLocationChange', 'receipt'], None, None, HTTPStatus.OK, '2017-10-01'),
    ('ben_agmLocationChange_paid', 'BC7654321', Business.LegalTypes.BCOMP.value, 'agmLocationChange', AGM_LOCATION_CHANGE, Filing.Status.PAID, ['receipt'], None, None, HTTPStatus.OK, '2017-10-01'),
    ('ben_consentContinuationOut_completed', 'BC7654321', Business.LegalTypes.BCOMP.value, 'consentContinuationOut', CONSENT_CONTINUATION_OUT, Filing.Status.COMPLETED, ['letterOfConsent', 'receipt'], ['consentContinuationOut'], None, HTTPStatus.OK, '2017-10-01'),
    ('ben_consentContinuationOut_paid', 'BC7654321', Business.LegalTypes.BCOMP.value, 'consentContinuationOut', CONSENT_CONTINUATION_OUT, Filing.Status.PAID, ['receipt'], ['consentContinuationOut'], None, HTTPStatus.OK, '2017-10-01'),
    ('ben_amalgamation_completed', 'BC7654321', Business.LegalTypes.BCOMP.value, 'amalgamationApplication', AMALGAMATION_APPLICATION, Filing.Status.COMPLETED, ['certificateOfAmalgamation', 'noticeOfArticles', 'receipt'], ['amalgamationApplication'], None, HTTPStatus.OK, '2017-10-01'),
    ('ben_amalgamation_paid', 'BC7654321', Business.LegalTypes.BCOMP.value, 'amalgamationApplication', AMALGAMATION_APPLICATION, Filing.Status.PAID, ['receipt'], ['amalgamationApplication'], None, HTTPStatus.OK, '2017-10-01'),
    ('ben_changeOfAddress', 'BC7654321', Business.LegalTypes.BCOMP.value, 'changeOfAddress', CHANGE_OF_ADDRESS, Filing.Status.COMPLETED, ['noticeOfArticles'], ['changeOfAddress'], None, HTTPStatus.OK, None),
    ('bc_changeOfAddress', 'BC7654321', Business.LegalTypes.COMP.value, 'changeOfAddress', CHANGE_OF_ADDRESS, Filing.Status.COMPLETED, ['noticeOfArticles'], ['changeOfAddress'], None, HTTPStatus.OK, None),
    ('cc_changeOfAddress', 'BC7654321', Business.LegalTypes.BC_CCC.value, 'changeOfAddress', CHANGE_OF_ADDRESS, Filing.Status.COMPLETED, ['noticeOfArticles'], ['changeOfAddress'], None, HTTPStatus.OK, None),
    ('ulc_changeOfAddress', 'BC7654321', Business.LegalTypes.BC_ULC_COMPANY.value, 'changeOfAddress', CHANGE_OF_ADDRESS, Filing.Status.COMPLETED, ['noticeOfArticles'], ['changeOfAddress'], None, HTTPStatus.OK, None),
    ('bc_restoration_completed', 'BC7654321', Business.LegalTypes.COMP.value, 'restoration', RESTORATION, Filing.Status.COMPLETED, ['receipt', 'certificateOfRestoration', 'noticeOfArticles'], ['restoration'], None, HTTPStatus.OK, '2017-10-01'),
    ('bc_restoration_paid', 'BC7654321', Business.LegalTypes.COMP.value, 'restoration', RESTORATION, Filing.Status.PAID, ['receipt'], ['restoration'], None, HTTPStatus.OK, '2017-10-01'),
    ('ben_restoration_completed', 'BC7654321', Business.LegalTypes.BCOMP.value, 'restoration', RESTORATION, Filing.Status.COMPLETED, ['receipt', 'certificateOfRestoration', 'noticeOfArticles'], ['restoration'], None, HTTPStatus.OK, '2017-10-01'),
    ('ben_restoration_paid', 'BC7654321', Business.LegalTypes.BCOMP.value, 'restoration', RESTORATION, Filing.Status.PAID, ['receipt'], ['restoration'], None, HTTPStatus.OK, '2017-10-01'),
    ('ulc_restoration_completed', 'BC7654321', Business.LegalTypes.BC_ULC_COMPANY.value, 'restoration', RESTORATION, Filing.Status.COMPLETED, ['receipt', 'certificateOfRestoration', 'noticeOfArticles'], ['restoration'], None, HTTPStatus.OK, '2017-10-01'),
    ('ulc_restoration_paid', 'BC7654321', Business.LegalTypes.BC_ULC_COMPANY.value, 'restoration', RESTORATION, Filing.Status.PAID, ['receipt'], ['restoration'], None, HTTPStatus.OK, '2017-10-01'),
    ('cc_restoration_completed', 'BC7654321', Business.LegalTypes.BC_CCC.value, 'restoration', RESTORATION, Filing.Status.COMPLETED, ['receipt', 'certificateOfRestoration', 'noticeOfArticles'], ['restoration'], None, HTTPStatus.OK, '2017-10-01'),
    ('cc_restoration_paid', 'BC7654321', Business.LegalTypes.BC_CCC.value, 'restoration', RESTORATION, Filing.Status.PAID, ['receipt'], ['restoration'], None, HTTPStatus.OK, '2017-10-01'),
    ('bc_continuationOut_complete', 'BC7654321', Business.LegalTypes.COMP.value, 'continuationOut', CONTINUATION_OUT, Filing.Status.COMPLETED, ['receipt'], None, None, HTTPStatus.OK, '2017-10-1'),
    ('ulc_continuationOut_complete', 'BC7654321', Business.LegalTypes.BC_ULC_COMPANY.value, 'continuationOut', CONTINUATION_OUT, Filing.Status.COMPLETED, ['receipt'], None, None, HTTPStatus.OK, '2017-10-1'),
    ('cc_continuationOut_complete', 'BC7654321', Business.LegalTypes.BC_CCC.value, 'continuationOut', CONTINUATION_OUT, Filing.Status.COMPLETED, ['receipt'], None, None, HTTPStatus.OK, '2017-10-1'),
    ('ben_continuationOut_complete', 'BC7654321', Business.LegalTypes.BCOMP.value, 'continuationOut', CONTINUATION_OUT, Filing.Status.COMPLETED, ['receipt'], None, None, HTTPStatus.OK, '2017-10-1'),
    ('bc_continuationOut_paid', 'BC7654321', Business.LegalTypes.COMP.value, 'continuationOut', CONTINUATION_OUT, Filing.Status.PAID, ['receipt'], None, None, HTTPStatus.OK, '2017-10-1'),
    ('ulc_continuationOut_paid', 'BC7654321', Business.LegalTypes.BC_ULC_COMPANY.value, 'continuationOut', CONTINUATION_OUT, Filing.Status.PAID, ['receipt'], None, None, HTTPStatus.OK, '2017-10-1'),
    ('cc_continuationOut_paid', 'BC7654321', Business.LegalTypes.BC_CCC.value, 'continuationOut', CONTINUATION_OUT, Filing.Status.PAID, ['receipt'], None, None, HTTPStatus.OK, '2017-10-1'),
    ('ben_continuationOut_paid', 'BC7654321', Business.LegalTypes.BCOMP.value, 'continuationOut', CONTINUATION_OUT, Filing.Status.PAID, ['receipt'], None, None, HTTPStatus.OK, '2017-10-1'),
    ('cben_cont_in_completed', 'C7654321', Business.LegalTypes.BCOMP_CONTINUE_IN.value, 'continuationIn', CONTINUATION_IN, Filing.Status.COMPLETED, ['receipt', 'certificateOfContinuation', 'noticeOfArticles'], ['continuationIn'], None, HTTPStatus.OK, '2024-06-06'),
    ('cben_cont_in_completed', 'C7654321', Business.LegalTypes.BCOMP_CONTINUE_IN.value, 'continuationIn', CONTINUATION_IN, Filing.Status.COMPLETED, ['certificateOfContinuation', 'noticeOfArticles'], ['continuationIn'], None, HTTPStatus.OK, None),
    ('c_cont_in_completed', 'C7654322', Business.LegalTypes.CONTINUE_IN.value, 'continuationIn', CONTINUATION_IN, Filing.Status.COMPLETED, ['receipt', 'certificateOfContinuation', 'noticeOfArticles'], ['continuationIn'], None, HTTPStatus.OK, '2024-06-06'),
    ('c_cont_in_completed', 'C7654322', Business.LegalTypes.CONTINUE_IN.value, 'continuationIn', CONTINUATION_IN, Filing.Status.COMPLETED, ['certificateOfContinuation', 'noticeOfArticles'], ['continuationIn'], None, HTTPStatus.OK, None),
    ('cul_cont_in_completed', 'C7654323', Business.LegalTypes.ULC_CONTINUE_IN.value, 'continuationIn', CONTINUATION_IN, Filing.Status.COMPLETED, ['receipt', 'certificateOfContinuation', 'noticeOfArticles'], ['continuationIn'], None, HTTPStatus.OK, '2024-06-06'),
    ('cul_cont_in_completed', 'C7654323', Business.LegalTypes.ULC_CONTINUE_IN.value, 'continuationIn', CONTINUATION_IN, Filing.Status.COMPLETED, ['certificateOfContinuation', 'noticeOfArticles'], ['continuationIn'], None, HTTPStatus.OK, None),
    ('ccc_cont_in_completed', 'C7654324', Business.LegalTypes.CCC_CONTINUE_IN.value, 'continuationIn', CONTINUATION_IN, Filing.Status.COMPLETED, ['receipt', 'certificateOfContinuation', 'noticeOfArticles'], ['continuationIn'], None, HTTPStatus.OK, '2024-06-06'),
    ('ccc_cont_in_completed', 'C7654324', Business.LegalTypes.CCC_CONTINUE_IN.value, 'continuationIn', CONTINUATION_IN, Filing.Status.COMPLETED, ['certificateOfContinuation', 'noticeOfArticles'], ['continuationIn'], None, HTTPStatus.OK, None),
    ('bc_notice_of_withdrawal_completed', 'BC7654321', Business.LegalTypes.COMP.value, 'noticeOfWithdrawal', MOCK_NOTICE_OF_WITHDRAWAL, Filing.Status.COMPLETED, ['receipt'], ['noticeOfWithdrawal'], None, HTTPStatus.OK, '2024-09-25'),
    ('ben_notice_of_withdrawal_completed', 'BC7654321', Business.LegalTypes.BCOMP.value, 'noticeOfWithdrawal', MOCK_NOTICE_OF_WITHDRAWAL, Filing.Status.COMPLETED, ['receipt'], ['noticeOfWithdrawal'], None, HTTPStatus.OK, '2024-09-25'),
    ('cc_notice_of_withdrawal_completed', 'BC7654321', Business.LegalTypes.BC_CCC.value, 'noticeOfWithdrawal', MOCK_NOTICE_OF_WITHDRAWAL, Filing.Status.COMPLETED, ['receipt'], ['noticeOfWithdrawal'], None, HTTPStatus.OK, '2024-09-25'),
    ('ulc_notice_of_withdrawal_completed', 'BC7654321', Business.LegalTypes.BC_ULC_COMPANY.value, 'noticeOfWithdrawal', MOCK_NOTICE_OF_WITHDRAWAL, Filing.Status.COMPLETED, ['receipt'], ['noticeOfWithdrawal'], None, HTTPStatus.OK, '2024-09-25'),
    ('c_notice_of_withdrawal_completed', 'C7654321', Business.LegalTypes.CONTINUE_IN.value, 'noticeOfWithdrawal', MOCK_NOTICE_OF_WITHDRAWAL, Filing.Status.COMPLETED, ['receipt'], ['noticeOfWithdrawal'], None, HTTPStatus.OK, '2024-09-25'),
    ('ccc_notice_of_withdrawal_completed', 'C7654321', Business.LegalTypes.CCC_CONTINUE_IN.value, 'noticeOfWithdrawal', MOCK_NOTICE_OF_WITHDRAWAL, Filing.Status.COMPLETED, ['receipt'], ['noticeOfWithdrawal'], None, HTTPStatus.OK, '2024-09-25'),
    ('cben_notice_of_withdrawal_completed', 'C7654321', Business.LegalTypes.BCOMP_CONTINUE_IN.value, 'noticeOfWithdrawal', MOCK_NOTICE_OF_WITHDRAWAL, Filing.Status.COMPLETED, ['receipt'], ['noticeOfWithdrawal'], None, HTTPStatus.OK, '2024-09-25'),
    ('cul_notice_of_withdrawal_completed', 'C7654321', Business.LegalTypes.ULC_CONTINUE_IN.value, 'noticeOfWithdrawal', MOCK_NOTICE_OF_WITHDRAWAL, Filing.Status.COMPLETED, ['receipt'], ['noticeOfWithdrawal'], None, HTTPStatus.OK, '2024-09-25'),
    ('bc_notice_of_withdrawal_paid', 'BC7654321', Business.LegalTypes.COMP.value, 'noticeOfWithdrawal', MOCK_NOTICE_OF_WITHDRAWAL, Filing.Status.PAID, ['receipt'], ['noticeOfWithdrawal'], None, HTTPStatus.OK, '2024-09-26'),
    ('ben_notice_of_withdrawal_paid', 'BC7654321', Business.LegalTypes.BCOMP.value, 'noticeOfWithdrawal', MOCK_NOTICE_OF_WITHDRAWAL, Filing.Status.PAID, ['receipt'], ['noticeOfWithdrawal'], None, HTTPStatus.OK, '2024-09-26'),
    ('cc_notice_of_withdrawal_paid', 'BC7654321', Business.LegalTypes.BC_CCC.value, 'noticeOfWithdrawal', MOCK_NOTICE_OF_WITHDRAWAL, Filing.Status.PAID, ['receipt'], ['noticeOfWithdrawal'], None, HTTPStatus.OK, '2024-09-26'),
    ('ulc_notice_of_withdrawal_paid', 'BC7654321', Business.LegalTypes.BC_ULC_COMPANY.value, 'noticeOfWithdrawal', MOCK_NOTICE_OF_WITHDRAWAL, Filing.Status.PAID, ['receipt'], ['noticeOfWithdrawal'], None, HTTPStatus.OK, '2024-09-26'),
    ('c_notice_of_withdrawal_paid', 'C7654321', Business.LegalTypes.CONTINUE_IN.value, 'noticeOfWithdrawal', MOCK_NOTICE_OF_WITHDRAWAL, Filing.Status.PAID, ['receipt'], ['noticeOfWithdrawal'], None, HTTPStatus.OK, '2024-09-26'),
    ('ccc_notice_of_withdrawal_paid', 'C7654321', Business.LegalTypes.CCC_CONTINUE_IN.value, 'noticeOfWithdrawal', MOCK_NOTICE_OF_WITHDRAWAL, Filing.Status.PAID, ['receipt'], ['noticeOfWithdrawal'], None, HTTPStatus.OK, '2024-09-26'),
    ('cben_notice_of_withdrawal_paid', 'C7654321', Business.LegalTypes.BCOMP_CONTINUE_IN.value, 'noticeOfWithdrawal', MOCK_NOTICE_OF_WITHDRAWAL, Filing.Status.PAID, ['receipt'], ['noticeOfWithdrawal'], None, HTTPStatus.OK, '2024-09-26'),
    ('cul_notice_of_withdrawal_paid', 'C7654321', Business.LegalTypes.ULC_CONTINUE_IN.value, 'noticeOfWithdrawal', MOCK_NOTICE_OF_WITHDRAWAL, Filing.Status.PAID, ['receipt'], ['noticeOfWithdrawal'], None, HTTPStatus.OK, '2024-09-26'),
    ('ben_court_order_completed', 'BC7654321', Business.LegalTypes.BCOMP.value, 'courtOrder', COURT_ORDER, Filing.Status.COMPLETED, ['receipt'], None, None, HTTPStatus.OK, '2017-10-01'),
    ('ben_correction_completed_no_noa', 'BC7654321', Business.LegalTypes.BCOMP.value, 'correction_no_noa', CORRECTION_INCORPORATION['filing']['correction'], Filing.Status.COMPLETED, ['receipt'], ['correction'], None, HTTPStatus.OK, '2017-10-01'),
    ('cbc_correction_completed_no_noa', 'BC7654321', Business.LegalTypes.COMP.value, 'correction_no_noa', CORRECTION_INCORPORATION['filing']['correction'], Filing.Status.COMPLETED, ['receipt', 'certificateOfContinuation'], ['correction'], None, HTTPStatus.OK, '2017-10-01'),
    ('bc_correction_completed_no_noa', 'BC7654321', Business.LegalTypes.COMP.value, 'correction_no_noa', CORRECTION_INCORPORATION['filing']['correction'], Filing.Status.COMPLETED, ['receipt'], ['correction'], None, HTTPStatus.OK, '2017-10-01'),
    ('ccc_correction_completed_no_noa', 'BC7654321', Business.LegalTypes.BC_CCC.value, 'correction_no_noa', CORRECTION_INCORPORATION['filing']['correction'], Filing.Status.COMPLETED, ['receipt'], ['correction'], None, HTTPStatus.OK, '2017-10-01'),
    ('ulc_correction_completed_no_noa', 'BC7654321', Business.LegalTypes.BC_ULC_COMPANY.value, 'correction_no_noa', CORRECTION_INCORPORATION['filing']['correction'], Filing.Status.COMPLETED, ['receipt'], ['correction'], None, HTTPStatus.OK, '2017-10-01'),
])
def test_document_list_for_various_filing_states(app, session, mocker, client, jwt, monkeypatch, mock_drs_service,
                                                 test_name,
                                                 identifier,
                                                 entity_type,
                                                 filing_name, legal_filing,
                                                 status, expected_docs, expected_legal_filings,
                                                 additional_filing,
                                                 expected_http_code,
                                                 payment_completion_date):
    """Test document list based on filing states."""
    business = factory_business(identifier, entity_type=entity_type)

    filing_json = copy.deepcopy(FILING_HEADER)
    filing_json['filing']['header']['name'] = "correction" if filing_name == 'correction_no_noa' else filing_name
    filing_json['filing']['business']['legalType'] = entity_type
    if filing_name == 'incorporationApplication':
        legal_filing['nameRequest']['legalType'] = entity_type
    if filing_name == 'correction_no_noa':
        filing_json['filing']['correction'] = legal_filing
    else:
        filing_json['filing'][filing_name] = legal_filing

    if additional_filing:
        add_name, add_filing = additional_filing
        filing_json['filing'][add_name] = add_filing

    filing_date = datetime.now(UTC)
    filing = factory_filing(business, filing_json, filing_date=filing_date)
    filing.skip_status_listener = True
    filing._status = status
    filing._payment_completion_date = payment_completion_date
    filing.save()

    expected_msg = make_expected_documents(identifier, expected_docs, expected_legal_filings)

    if status == 'COMPLETED':
        lf = [list(x.keys()) for x in filing.legal_filings()]
        legal_filings = [item for sublist in lf for item in sublist]
        meta_data = {'legalFilings': legal_filings}
        filing._meta_data = filer_action(filing_name, filing_json, meta_data, business, expected_docs)
        filing.save()

        if filing_name == 'continuationIn':
            affidavit_file_key = meta_data['continuationIn']['affidavitFileKey']
            expected_msg['documents']['staticDocuments'] = [
                {
                    'name': 'Unlimited Liability Corporation Information',
                    'url': f'{base_url}/api/v2/businesses/{identifier}/filings/1/documents/static/{affidavit_file_key}'
                }
            ]
            for file in meta_data['continuationIn']['authorizationFiles']:
                file_key = file.get('fileKey')
                expected_msg['documents']['staticDocuments'].append({
                    'name': file.get('fileName'),
                    'url': f'{base_url}/api/v2/businesses/{identifier}/filings/1/documents/static/{file_key}'
                })
        elif filing_name == 'courtOrder':
            for file in meta_data['courtOrder']['files']:
                file_key = file.get('fileKey')
                expected_msg['documents']['staticDocuments'] = [{
                    'name': file.get('fileName'),
                    'url': f'{base_url}/api/v2/businesses/{identifier}/filings/1/documents/static/{file_key}',
                    'documentType': 'court_order'
                }]

    account_id: str = '1'
    headers = create_header(jwt, [STAFF_ROLE], identifier, account_id=account_id)
    # test
    with app.test_request_context():
        monkeypatch.setattr('flask.request.headers.get', mock_auth(headers))
        account_products_mock = []
        with requests_mock.Mocker() as m:
            mock_url = f"{app.config['AUTH_SVC_URL']}/orgs/{account_id}/products?include_hidden=true"
            m.get(mock_url, json=account_products_mock, status_code=HTTPStatus.OK)
            rv = client.get(f'/api/v2/businesses/{business.identifier}/filings/{filing.id}/documents',
                            headers=headers)
            m.reset_mock()

    # remove the filing ID
    rv_data = json.loads(re.sub(r"/\d+/", "/", rv.data.decode("utf-8")).replace("\n", ""))
    expected = json.loads(re.sub(r"/\d+/", "/", json.dumps(expected_msg)))

    assert rv.status_code == expected_http_code
    assert rv_data == expected



def filer_action(filing_name, filing_json, meta_data, business, expected_docs):
    """Helper function for test_document_list_for_various_filing_states."""
    if filing_name == 'alteration' and \
            (legal_name := filing_json['filing']['alteration'].get('nameRequest', {}).get('legalName')):
        meta_data['alteration'] = {}
        meta_data['alteration']['fromLegalName'] = business.legal_name
        meta_data['alteration']['toLegalName'] = legal_name

    if filing_name == 'continuationIn':
        continuation_in = filing_json['filing']['continuationIn']
        meta_data['continuationIn'] = {}
        meta_data['continuationIn']['affidavitFileKey'] = continuation_in['foreignJurisdiction']['affidavitFileKey']
        meta_data['continuationIn']['authorizationFiles'] = continuation_in['authorization']['files']

    adjusted_filing_name = 'correction' if filing_name == 'correction_no_noa' else filing_name
    court_order = (
        filing_json['filing'][filing_name] if filing_name == 'courtOrder'
        else filing_json['filing'][adjusted_filing_name].get('courtOrder')
    )
    if court_order:
        file_number = court_order['fileNumber']
        effect_of_order = court_order.get('effectOfOrder')
        order_date = court_order.get('orderDate')

        court_order_meta = {"fileNumber": file_number}
        if effect_of_order:
            court_order_meta["effectOfOrder"] = effect_of_order
        if order_date:
            court_order_meta["orderDate"] = order_date
        
        meta_data["courtOrder"] = court_order_meta

    if filing_name == 'courtOrder':
        meta_data["courtOrder"]["orderDetails"] = court_order.get('orderDetails')
        meta_data["courtOrder"]["files"] = [
            {
                "fileKey": court_order.get('fileKey'),
                "fileName": f"Court Order {court_order['fileNumber']}"
            }
        ]

    if filing_name in ('correction', 'correction_no_noa'):
        meta_data['correction'] = {
            "correctedFilingId": filing_json["filing"]["correction"].get("correctedFilingId"),
            "correctedFilingType": filing_json["filing"]["correction"].get("correctedFilingType")
        }
        if 'certificateOfAmalgamation' in expected_docs:
            meta_data['correction']['correctedFilingType'] = 'amalgamationApplication'
            meta_data['correction']['amalgamation'] = {
                "amalgamatingBusinessesCorrected": True
            }
        elif 'certificateOfContinuation' in expected_docs:
            meta_data['correction']['correctedFilingType'] = 'continuationIn'
            meta_data['correction']['continuationIn'] = {
                'country': 'CA',
                'region': 'AB'
            }

        if business.legal_type in Business.CORPS:
            meta_data['correction']['hasNoa'] = filing_name == 'correction'
        elif business.legal_type == 'CP':
            if (legal_name := filing_json['filing']['correction'].get('nameRequest', {}).get('legalName')):
                meta_data['correction']['fromLegalName'] = business.legal_name
                meta_data['correction']['toLegalName'] = legal_name

            if filing_json['filing']['correction'].get('rulesFileKey'):
                meta_data['correction']['uploadNewRules'] = True

            if filing_json['filing']['correction'].get('memorandumFileKey'):
                meta_data['correction']['uploadNewMemorandum'] = True

            if filing_json['filing']['correction'].get('resolution'):
                meta_data['correction']['hasResolution'] = True

    if filing_name == 'specialResolution' and business.legal_type == 'CP':
        meta_data['alteration'] = {}
        meta_data['alteration']['uploadNewRules'] = True

    return meta_data


def test_continuation_out_uploaded_documents(app, session, client, jwt, monkeypatch, mock_drs_service):
    """Assert that uploaded continuation out documents are returned as static documents to staff."""
    identifier = 'BC7654321'
    entity_type = Business.LegalTypes.COMP.value
    business = factory_business(identifier, entity_type=entity_type)

    uploaded_documents = [
        {'fileKey': 'aaaaaaaa-1111-2222-3333-444444444444', 'fileName': 'supporting-document-1.pdf'},
        {'fileKey': 'bbbbbbbb-5555-6666-7777-888888888888', 'fileName': 'supporting-document-2.pdf'}
    ]

    filing_json = copy.deepcopy(FILING_HEADER)
    filing_json['filing']['header']['name'] = 'continuationOut'
    filing_json['filing']['business']['legalType'] = entity_type
    filing_json['filing']['continuationOut'] = copy.deepcopy(CONTINUATION_OUT)
    filing_json['filing']['continuationOut']['documents'] = uploaded_documents

    filing = factory_filing(business, filing_json)
    filing.skip_status_listener = True
    filing._status = Filing.Status.COMPLETED.value
    filing._payment_completion_date = '2017-10-01'
    filing.save()

    # set the meta data the filer would have written for a completed filing
    filing._meta_data = {
        'legalFilings': ['continuationOut'],
        'continuationOut': {'uploadedDocuments': uploaded_documents}
    }
    filing.save()

    expected_msg = {'documents': {
        'receipt': f'{base_url}/api/v2/businesses/{identifier}/filings/1/documents/receipt',
        'staticDocuments': [
            {
                'name': file.get('fileName'),
                'url': f'{base_url}/api/v2/businesses/{identifier}/filings/1/documents/static/{file.get("fileKey")}'
            }
            for file in uploaded_documents
        ]
    }}

    account_id = '1'
    headers = create_header(jwt, [STAFF_ROLE], identifier, account_id=account_id)

    with app.test_request_context():
        monkeypatch.setattr('flask.request.headers.get', mock_auth(headers))
        with requests_mock.Mocker() as m:
            mock_url = f"{app.config['AUTH_SVC_URL']}/orgs/{account_id}/products?include_hidden=true"
            m.get(mock_url, json=[], status_code=HTTPStatus.OK)
            rv = client.get(f'/api/v2/businesses/{business.identifier}/filings/{filing.id}/documents',
                            headers=headers)

    rv_data = json.loads(re.sub(r"/\d+/", "/", rv.data.decode("utf-8")).replace("\n", ""))
    expected = json.loads(re.sub(r"/\d+/", "/", json.dumps(expected_msg)))

    assert rv.status_code == HTTPStatus.OK
    assert rv_data == expected


@pytest.mark.parametrize('non_staff_role', [BASIC_USER, PUBLIC_USER])
def test_continuation_out_uploaded_documents_returned_for_non_staff(non_staff_role, app, session, client, jwt,
                                                                    monkeypatch, mock_drs_service):
    """Assert that uploaded continuation out documents are returned to non-staff users as well as staff.

    See https://github.com/bcgov/entity/issues/33788 - continuation out uploaded documents are
    visible to clients, unlike other static documents which remain staff-only.
    """
    identifier = 'BC7654321'
    entity_type = Business.LegalTypes.COMP.value
    business = factory_business(identifier, entity_type=entity_type)

    uploaded_documents = [
        {'fileKey': 'aaaaaaaa-1111-2222-3333-444444444444', 'fileName': 'supporting-document-1.pdf'},
        {'fileKey': 'bbbbbbbb-5555-6666-7777-888888888888', 'fileName': 'supporting-document-2.pdf'}
    ]

    filing_json = copy.deepcopy(FILING_HEADER)
    filing_json['filing']['header']['name'] = 'continuationOut'
    filing_json['filing']['business']['legalType'] = entity_type
    filing_json['filing']['continuationOut'] = copy.deepcopy(CONTINUATION_OUT)
    filing_json['filing']['continuationOut']['documents'] = uploaded_documents

    filing = factory_filing(business, filing_json)
    filing.skip_status_listener = True
    filing._status = Filing.Status.COMPLETED.value
    filing._payment_completion_date = '2017-10-01'
    filing.save()

    # set the meta data the filer would have written for a completed filing
    filing._meta_data = {
        'legalFilings': ['continuationOut'],
        'continuationOut': {'uploadedDocuments': uploaded_documents}
    }
    filing.save()

    # a non-staff user authorized to view the business now also sees the continuation out uploaded documents
    expected_msg = {'documents': {
        'receipt': f'{base_url}/api/v2/businesses/{identifier}/filings/1/documents/receipt',
        'staticDocuments': [
            {
                'name': file.get('fileName'),
                'url': f'{base_url}/api/v2/businesses/{identifier}/filings/1/documents/static/{file.get("fileKey")}'
            }
            for file in uploaded_documents
        ]
    }}

    account_id = '1'
    headers = create_header(jwt, [non_staff_role], identifier, account_id=account_id)

    with app.test_request_context():
        monkeypatch.setattr('flask.request.headers.get', mock_auth(headers))
        with requests_mock.Mocker() as m:
            m.get(f"{app.config.get('AUTH_SVC_URL')}/entities/{identifier}/authorizations",
                  json={'roles': ['view']}, status_code=HTTPStatus.OK)
            rv = client.get(f'/api/v2/businesses/{business.identifier}/filings/{filing.id}/documents',
                            headers=headers)

    rv_data = json.loads(re.sub(r"/\d+/", "/", rv.data.decode("utf-8")).replace("\n", ""))
    expected = json.loads(re.sub(r"/\d+/", "/", json.dumps(expected_msg)))

    assert rv.status_code == HTTPStatus.OK
    assert 'staticDocuments' in rv_data['documents']
    assert rv_data == expected


@pytest.mark.parametrize('test_name, temp_identifier, identifier, entity_type, filing_name, legal_filing, status, expected_msg, expected_http_code', [
    ('ben_ia_paid', 'Tb31yQIuBw', None, Business.LegalTypes.BCOMP.value,
     'incorporationApplication', INCORPORATION, Filing.Status.PAID,
     {'documents': {'receipt': f'{base_url}/api/v2/businesses/Tb31yQIuBw/filings/1/documents/receipt',
                    'legalFilings': [
                        {'incorporationApplication': f'{base_url}/api/v2/businesses/Tb31yQIuBw/filings/1/documents/incorporationApplication'},
                    ]}},
     HTTPStatus.OK
     ),
    ('ben_ia_paid', 'Tb31yQIuBw', None, Business.LegalTypes.BCOMP.value,
     'incorporationApplication', INCORPORATION, Filing.Status.WITHDRAWN,
     {'documents': {'receipt': f'{base_url}/api/v2/businesses/Tb31yQIuBw/filings/1/documents/receipt',
                    'legalFilings': [
                        {'incorporationApplication': f'{base_url}/api/v2/businesses/Tb31yQIuBw/filings/1/documents/incorporationApplication'},
                    ]}},
     HTTPStatus.OK
     ),
    ('ben_ia_completed', 'Tb31yQIuBw', 'BC7654321', Business.LegalTypes.BCOMP.value,
     'incorporationApplication', INCORPORATION, Filing.Status.COMPLETED,
     {'documents': {}}, HTTPStatus.OK
     ),
    ('ben_amalgamation_paid', 'Tb31yQIuBw', None,
     Business.LegalTypes.BCOMP.value, 'amalgamationApplication', AMALGAMATION_APPLICATION, Filing.Status.PAID,
     {'documents': {
         'legalFilings': [
             {'amalgamationApplication': f'{base_url}/api/v2/businesses/Tb31yQIuBw/filings/1/documents/amalgamationApplication'}
         ],
         'receipt': f'{base_url}/api/v2/businesses/Tb31yQIuBw/filings/1/documents/receipt'
     }
     }, HTTPStatus.OK
     ),
    ('ben_amalgamation_completed', 'Tb31yQIuBw', 'BC7654321',
     Business.LegalTypes.BCOMP.value, 'amalgamationApplication', AMALGAMATION_APPLICATION, Filing.Status.COMPLETED,
     {'documents': {}}, HTTPStatus.OK
     ),
    ('cben_ci_paid', 'Tb31yQIuBw', None, Business.LegalTypes.BCOMP_CONTINUE_IN.value,
     'continuationIn', CONTINUATION_IN, Filing.Status.PAID,
     {'documents': {'receipt': f'{base_url}/api/v2/businesses/Tb31yQIuBw/filings/1/documents/receipt',
                    'legalFilings': [
                        {'continuationIn': f'{base_url}/api/v2/businesses/Tb31yQIuBw/filings/1/documents/continuationIn'},
                    ]}},
     HTTPStatus.OK
     ),
    ('cben_ci_completed', 'Tb31yQIuBw', 'BC7654321', Business.LegalTypes.BCOMP_CONTINUE_IN.value,
     'continuationIn', CONTINUATION_IN, Filing.Status.COMPLETED,
     {'documents': {}}, HTTPStatus.OK
     ),
    ('sp_registration_paid', 'Tb31yQIuBw', None, Business.LegalTypes.SOLE_PROP.value,
     'registration', REGISTRATION, Filing.Status.PAID,
     {
         'documents': {
             'receipt': f'{base_url}/api/v2/businesses/Tb31yQIuBw/filings/1/documents/receipt'
         }
     },
        HTTPStatus.OK
     ),
    ('sp_registration_completed', 'Tb31yQIuBw', 'FM7654321', Business.LegalTypes.SOLE_PROP.value,
     'registration', REGISTRATION, Filing.Status.COMPLETED,
     {'documents': {}}, HTTPStatus.OK
     ),
])
def test_temp_document_list_for_various_filing_states(app, mocker, session, client, jwt, monkeypatch, mock_drs_service,
                                                      test_name,
                                                      temp_identifier,
                                                      identifier,
                                                      entity_type,
                                                      filing_name, legal_filing,
                                                      status, expected_msg, expected_http_code):
    """Test document list based on filing states with temp identifier."""
    # Setup
    filing_json = copy.deepcopy(FILING_HEADER)
    filing_json['filing']['header']['name'] = filing_name
    filing_json['filing']['business']['legalType'] = entity_type
    if filing_name == 'incorporationApplication':
        legal_filing['nameRequest']['legalType'] = entity_type
    filing_json['filing'][filing_name] = legal_filing

    filing_date = datetime.now(UTC)

    temp_reg = RegistrationBootstrap()
    temp_reg._identifier = temp_identifier
    temp_reg.save()

    business = None
    if status == 'COMPLETED':
        business = factory_business(identifier, entity_type=entity_type)
    filing = factory_filing(business, filing_json, filing_date=filing_date)
    filing.skip_status_listener = True
    filing._status = status
    filing._payment_completion_date = '2017-10-01'
    filing.temp_reg = temp_identifier
    filing.save()
    account_id: str = '1'
    headers=create_header(jwt, [STAFF_ROLE], temp_identifier, account_id=account_id)
    # test
    with app.test_request_context():
        monkeypatch.setattr('flask.request.headers.get', mock_auth(headers))
        account_products_mock = []
        with requests_mock.Mocker() as m:
            mock_url = f"{app.config['AUTH_SVC_URL']}/orgs/{account_id}/products?include_hidden=true"
            m.get(mock_url, json=account_products_mock, status_code=HTTPStatus.OK)
            rv = client.get(f'/api/v2/businesses/{temp_identifier}/filings/{filing.id}/documents',
                            headers=headers)
            m.reset_mock()

    # remove the filing ID
    rv_data = json.loads(re.sub(r"/\d+/", "/", rv.data.decode("utf-8")).replace("\n", ""))
    expected = json.loads(re.sub(r"/\d+/", "/", json.dumps(expected_msg)))

    assert rv.status_code == expected_http_code
    assert rv_data == expected


def test_get_receipt(session, client, jwt, requests_mock, mocker):
    """Assert that a receipt is generated."""
    from legal_api.resources.v2.business.business_filings.business_documents import _get_receipt

    # Setup
    identifier = 'CP7654321'
    business = factory_business(identifier)
    filing_name = 'incorporationApplication'
    payment_id = '12345'

    filing_json = copy.deepcopy(FILING_HEADER)
    filing_json['filing']['header']['name'] = filing_name
    filing_json['filing'][filing_name] = INCORPORATION
    filing_json['filing'].pop('business')

    filing_date = datetime.now(UTC)
    filing = factory_filing(business, filing_json, filing_date=filing_date)
    filing.skip_status_listener = True
    filing._status = 'PAID'
    filing._payment_token = payment_id
    filing.save()
    filing_core = Filing()
    filing_core._storage = filing

    requests_mock.post(f"{current_app.config.get('PAYMENT_SVC_URL')}/{payment_id}/receipts",
                       json={'foo': 'bar'},
                       status_code=HTTPStatus.CREATED)

    service_token = 'service-token-abc'
    mocker.patch('business_account.AccountService.get_bearer_token', return_value=service_token)

    content, status_code = _get_receipt(business, filing_core)

    assert status_code == HTTPStatus.CREATED
    assert requests_mock.called_once
    assert requests_mock.last_request.headers.get('Authorization') == f'Bearer {service_token}'


def test_get_receipt_request_mock(session, client, jwt, requests_mock, mocker):
    """Assert that a receipt is generated."""
    from legal_api.resources.v2.business.business_filings.business_documents import _get_receipt

    # Setup
    identifier = 'CP7654321'
    business = factory_business(identifier)
    filing_name = 'incorporationApplication'
    payment_id = '12345'

    filing_json = copy.deepcopy(FILING_HEADER)
    filing_json['filing']['header']['name'] = filing_name
    filing_json['filing'][filing_name] = INCORPORATION
    filing_json['filing'].pop('business')

    filing_date = datetime.now(UTC)
    filing = factory_filing(business, filing_json, filing_date=filing_date)
    filing.skip_status_listener = True
    filing._status = 'PAID'
    filing._payment_token = payment_id
    filing._payment_completion_date = filing_date
    filing.save()

    requests_mock.post(f"{current_app.config.get('PAYMENT_SVC_URL')}/{payment_id}/receipts",
                       json={'foo': 'bar'},
                       status_code=HTTPStatus.CREATED)

    service_token = 'service-token-abc'
    mocker.patch('business_account.AccountService.get_bearer_token', return_value=service_token)

    rv = client.get(f'/api/v2/businesses/{identifier}/filings/{filing.id}/documents/receipt',
                    headers=create_header(jwt,
                                          [STAFF_ROLE],
                                          identifier,
                                          **{'accept': 'application/pdf'})
                    )

    assert rv.status_code == HTTPStatus.CREATED
    assert requests_mock.called
    assert requests_mock.last_request.headers.get('Authorization') == f'Bearer {service_token}'


def test_get_receipt_forwards_account_linking_key(session, client, jwt, requests_mock, mocker):
    """Assert that the receipt call forwards the Account-Linking-Key header when present on the request."""
    identifier = 'CP7654321'
    business = factory_business(identifier)
    filing_name = 'incorporationApplication'
    payment_id = '12345'

    filing_json = copy.deepcopy(FILING_HEADER)
    filing_json['filing']['header']['name'] = filing_name
    filing_json['filing'][filing_name] = INCORPORATION
    filing_json['filing'].pop('business')

    filing_date = datetime.now(UTC)
    filing = factory_filing(business, filing_json, filing_date=filing_date)
    filing.skip_status_listener = True
    filing._status = 'PAID'
    filing._payment_token = payment_id
    filing._payment_completion_date = filing_date
    filing.save()

    pay_mock = requests_mock.post(f"{current_app.config.get('PAYMENT_SVC_URL')}/{payment_id}/receipts",
                                  json={'foo': 'bar'},
                                  status_code=HTTPStatus.CREATED)

    mocker.patch('business_account.AccountService.get_bearer_token', return_value='service-token')

    rv = client.get(f'/api/v2/businesses/{identifier}/filings/{filing.id}/documents/receipt',
                    headers=create_header(jwt,
                                          [STAFF_ROLE],
                                          identifier,
                                          **{'accept': 'application/pdf',
                                             'Account-Linking-Key': 'test-linking-key'})
                    )

    assert rv.status_code == HTTPStatus.CREATED
    assert pay_mock.last_request.headers.get('Account-Linking-Key') == 'test-linking-key'


def _create_filing_in_review(business, filing_name, legal_filing, status, payment_id):
    """Create a paid filing with a review status."""
    filing_json = copy.deepcopy(FILING_HEADER)
    filing_json['filing']['header']['name'] = filing_name
    filing_json['filing'][filing_name] = legal_filing

    filing_date = datetime.now(UTC)
    filing = factory_filing(business, filing_json, filing_date=filing_date)
    filing.skip_status_listener = True
    filing._status = status
    filing._payment_token = payment_id
    filing._payment_completion_date = filing_date
    filing.save()
    return filing


@pytest.mark.parametrize('status', ['AWAITING_REVIEW', 'REJECTED'])
def test_get_receipt_agm_extension_in_review(session, client, jwt, requests_mock, mocker, status):
    """Assert that the receipt of an AGM Extension can be downloaded while it is in review or declined."""
    identifier = 'BC7654321'
    business = factory_business(identifier, entity_type=Business.LegalTypes.BCOMP.value)
    payment_id = '12345'
    filing = _create_filing_in_review(business, 'agmExtension', AGM_EXTENSION, status, payment_id)

    pay_mock = requests_mock.post(f"{current_app.config.get('PAYMENT_SVC_URL')}/{payment_id}/receipts",
                                  json={'foo': 'bar'},
                                  status_code=HTTPStatus.CREATED)
    mocker.patch('business_account.AccountService.get_bearer_token', return_value='service-token')

    rv = client.get(f'/api/v2/businesses/{identifier}/filings/{filing.id}/documents/receipt',
                    headers=create_header(jwt,
                                          [STAFF_ROLE],
                                          identifier,
                                          **{'accept': 'application/pdf'})
                    )

    assert rv.status_code == HTTPStatus.CREATED
    assert pay_mock.called


@pytest.mark.parametrize('status', ['AWAITING_REVIEW', 'REJECTED'])
def test_get_agm_extension_request_in_review(session, client, jwt, mocker, status):
    """Assert that the AGM Extension request PDF can be downloaded while it is in review or declined."""
    identifier = 'BC7654321'
    business = factory_business(identifier, entity_type=Business.LegalTypes.BCOMP.value)
    filing = _create_filing_in_review(business, 'agmExtension', AGM_EXTENSION, status, '12345')
    get_pdf_mock = mocker.patch('legal_api.resources.v2.business.business_filings.business_documents.get_pdf',
                                return_value=(b'pdf-content', HTTPStatus.OK))

    rv = client.get(f'/api/v2/businesses/{identifier}/filings/{filing.id}/documents/agmExtension',
                    headers=create_header(jwt, [STAFF_ROLE], identifier, **{'accept': 'application/pdf'}))

    assert rv.status_code == HTTPStatus.OK
    assert get_pdf_mock.call_args[0][1] == 'agmExtension'


@pytest.mark.parametrize('test_name, status, review_comments, expected_decline_reasons', [
    ('awaiting_review', 'AWAITING_REVIEW', None, []),
    ('rejected', 'REJECTED', 'The business is not in good standing.\nThe request period for this AGM has expired.',
     ['The business is not in good standing.', 'The request period for this AGM has expired.']),
])
def test_get_agm_extension_request_renders_outcome(session, client, jwt, mocker, monkeypatch, mock_drs_service,
                                                   test_name, status, review_comments, expected_decline_reasons):
    """Assert the AGM Extension request is rendered with its outcome and is not stored until it is completed."""
    identifier = 'BC7654321'
    business = factory_business(identifier, entity_type=Business.LegalTypes.BCOMP.value)
    filing = _create_filing_in_review(business, 'agmExtension', AGM_EXTENSION, status, '12345')
    if review_comments:
        review = Review()
        review.filing_id = filing.id
        review.identifier = identifier
        review.status = ReviewStatus.REJECTED
        review_result = ReviewResult()
        review_result.status = ReviewStatus.REJECTED
        review_result.comments = review_comments
        review.review_results.append(review_result)
        review.save()
    mocker.patch('business_account.AccountService.get_bearer_token', return_value='service-token')
    report_svc_url = 'https://report-svc/api/v1/reports'  # the report service url is not configured in CI
    monkeypatch.setitem(current_app.config, 'REPORT_SVC_URL', report_svc_url)
    report_mock = mock_drs_service.post(report_svc_url, content=b'pdf-content')

    rv = client.get(f'/api/v2/businesses/{identifier}/filings/{filing.id}/documents/agmExtension',
                    headers=create_header(jwt, [STAFF_ROLE], identifier, **{'accept': 'application/pdf'}))

    assert rv.status_code == HTTPStatus.OK
    assert rv.data == b'pdf-content'
    report_request = report_mock.last_request.json()
    template = base64.b64decode(report_request['template'].strip("'")).decode()
    assert 'ANNUAL GENERAL MEETING (AGM) EXTENSION REQUEST' in template
    template_vars = report_request['templateVars']
    assert template_vars['header']['reportType'] == 'agmExtension'
    assert template_vars['header']['status'] == status
    assert template_vars['is_first_agm'] is True
    assert template_vars['agm_year'] == '2023'
    assert template_vars['decline_reasons'] == expected_decline_reasons
    assert template_vars['extended_agm_date'] == ''
    # the request is rendered on demand: nothing is stored in the DRS until the request is completed
    assert not [r for r in mock_drs_service.request_history if r.method == 'POST' and 'application-reports' in r.url]


@pytest.mark.parametrize('test_name, filing_name, legal_filing, status', [
    ('agmLocationChange_awaiting_review', 'agmLocationChange', AGM_LOCATION_CHANGE, 'AWAITING_REVIEW'),
    ('agmLocationChange_rejected', 'agmLocationChange', AGM_LOCATION_CHANGE, 'REJECTED'),
])
def test_get_receipt_no_receipt_in_review(session, client, jwt, requests_mock, test_name, filing_name, legal_filing,
                                          status):
    """Assert that no other filing in a review status gets a receipt."""
    from legal_api.resources.v2.business.business_filings.business_documents import _get_receipt

    identifier = 'BC7654321'
    business = factory_business(identifier, entity_type=Business.LegalTypes.BCOMP.value)
    filing = _create_filing_in_review(business, filing_name, legal_filing, status, '12345')
    filing_core = Filing()
    filing_core._storage = filing

    content, status_code = _get_receipt(business, filing_core)

    assert status_code == HTTPStatus.BAD_REQUEST
    assert not requests_mock.called


def test_get_receipt_no_receipt_ca(session, client, jwt, requests_mock):
    """Assert that a receipt is generated."""
    from legal_api.resources.v2.business.business_filings.business_documents import _get_receipt

    # Setup
    identifier = 'CP7654321'
    business = factory_business(identifier)
    filing_name = 'incorporationApplication'
    payment_id = '12345'

    filing_json = copy.deepcopy(FILING_HEADER)
    filing_json['filing']['header']['name'] = filing_name
    filing_json['filing'][filing_name] = INCORPORATION
    filing_json['filing'].pop('business')

    filing_date = datetime.now(UTC)
    filing = factory_filing(business, filing_json, filing_date=filing_date)
    filing.skip_status_listener = True
    filing._status = 'PAID'
    filing._payment_token = payment_id
    filing._payment_completion_date = filing_date
    filing.save()

    requests_mock.post(f"{current_app.config.get('PAYMENT_SVC_URL')}/{payment_id}/receipts",
                       json={'foo': 'bar'},
                       status_code=HTTPStatus.CREATED)

    requests_mock.get(
        f"{current_app.config.get('AUTH_SVC_URL')}/orgs/123456/products?include_hidden=true",
        json=[{"code": "CA_SEARCH", "subscriptionStatus": "ACTIVE"}],
    )

    rv = client.get(f'/api/v2/businesses/{identifier}/filings/{filing.id}/documents',
                    headers=create_header(jwt,
                                          [],
                                          identifier,
                                          **{'accept': 'application/pdf', 'Account-Id': '123456'})
                    )

    assert rv.status_code == HTTPStatus.OK
    assert not rv.json.get('documents').get('receipt', False)


@pytest.mark.parametrize('test_name, temp_identifier, entity_type, expected_msg, expected_http_code', [
    ('now_ia_paid', 'Tb31yQIuBw', Business.LegalTypes.BCOMP.value,
     {'documents': {'receipt': f'{base_url}/api/v2/businesses/Tb31yQIuBw/filings/1/documents/receipt',
                    'legalFilings': [
                        {'noticeOfWithdrawal': f'{base_url}/api/v2/businesses/Tb31yQIuBw/filings/1/documents/noticeOfWithdrawal'},
                    ]}},
     HTTPStatus.OK
     )
])
def test_temp_document_list_for_now(app, mocker, session, client, jwt, monkeypatch, mock_drs_service,
                                    test_name,
                                    temp_identifier,
                                    entity_type,
                                    expected_msg, expected_http_code):
    """Test document list for noticeOfWithdrawal states with temp identifier."""
    # Setup

    withdrawn_filing_json = copy.deepcopy(FILING_HEADER)
    withdrawn_filing_json['filing']['header']['name'] = 'incorporationApplication'
    withdrawn_filing_json['filing']['business']['legalType'] = entity_type
    withdrawn_filing_json['filing']['incorporationApplication'] = INCORPORATION

    filing_json = copy.deepcopy(FILING_HEADER)
    filing_json['filing']['header']['name'] = 'noticeOfWithdrawal'
    filing_json['filing']['business']['legalType'] = entity_type
    filing_json['filing']['noticeOfWithdrawal'] = MOCK_NOTICE_OF_WITHDRAWAL

    filing_date = datetime.now(UTC)

    temp_reg = RegistrationBootstrap()
    temp_reg._identifier = temp_identifier
    temp_reg.save()

    business = None
    withdrawn_filing = factory_filing(business, withdrawn_filing_json, filing_date=filing_date)
    withdrawn_filing.temp_reg = temp_identifier
    withdrawn_filing.save()
    filing = factory_filing(business, filing_json, filing_date=filing_date)
    filing.skip_status_listener = True
    filing._status = Filing.Status.PAID
    filing._payment_completion_date = '2017-10-01'
    filing.temp_reg = None
    filing.withdrawn_filing_id = withdrawn_filing.id
    filing.save()
    account_id: str = '1'
    headers=create_header(jwt, [STAFF_ROLE], temp_identifier, account_id=account_id)
    # test
    with app.test_request_context():
        monkeypatch.setattr('flask.request.headers.get', mock_auth(headers))
        account_products_mock = []
        with requests_mock.Mocker() as m:
            mock_url = f"{app.config['AUTH_SVC_URL']}/orgs/{account_id}/products?include_hidden=true"
            m.get(mock_url, json=account_products_mock, status_code=HTTPStatus.OK)
            rv = client.get(f'/api/v2/businesses/{temp_identifier}/filings/{filing.id}/documents', headers=headers)
            m.reset_mock()

    # remove the filing ID
    rv_data = json.loads(re.sub(r"/\d+/", "/", rv.data.decode("utf-8")).replace("\n", ""))
    expected = json.loads(re.sub(r"/\d+/", "/", json.dumps(expected_msg)))

    assert rv.status_code == expected_http_code
    assert rv_data == expected

    filing._status = Filing.Status.COMPLETED
    filing.save()

    mocker.patch('legal_api.core.filing.has_any_roles', return_value=True)
    rv = client.get(f'/api/v2/businesses/{temp_identifier}/filings/{filing.id}/documents',
                    headers=create_header(jwt, [STAFF_ROLE], temp_identifier))

    # remove the filing ID
    rv_data = json.loads(re.sub(r"/\d+/", "/", rv.data.decode("utf-8")).replace("\n", ""))
    expected = json.loads(re.sub(r"/\d+/", "/", json.dumps(expected_msg)))

    assert rv.status_code == expected_http_code
    assert rv_data == expected


def test_get_static_document_by_file_key_shape(session, client, jwt, mocker):
    """Assert static documents are served from DRS."""
    from unittest.mock import MagicMock, patch

    from business_model.models import Document
    from legal_api.resources.v2.business.business_filings import business_documents

    file_key = 'CORP-DS0000101951'
    identifier = 'CP7654321'
    business = factory_business(identifier)
    filing_json = copy.deepcopy(FILING_HEADER)
    filing_json['filing']['header']['name'] = 'continuationIn'
    filing = factory_filing(business, filing_json)

    document = Document(type='authorization_file', file_key=file_key, filing_id=filing.id, business_id=business.id)
    document.save()

    mocker.patch.object(business_documents, '_is_document_available', return_value=True)
    drs_response = MagicMock(content=b'drs-pdf', status_code=HTTPStatus.OK)

    with patch.object(business_documents.client_doc_service, 'get_document', return_value=drs_response) as mock_drs:
        rv = client.get(f'/api/v2/businesses/{identifier}/filings/{filing.id}/documents/static/{file_key}',
                        headers=create_header(jwt, [STAFF_ROLE], identifier, **{'accept': 'application/pdf'}))

    assert rv.status_code == HTTPStatus.OK
    mock_drs.assert_called_once_with('DS0000101951', 'CORP', doc_binary=True)
    assert rv.data == b'drs-pdf'


def test_admin_dissolution_firm_documents_no_certificate(app, session, client, jwt, monkeypatch, mock_drs_service):
    """Firm (SP/GP) administrative dissolution must build its document list without error.

    Regression for bcgov/entity#33806: alter_outputs_dissolution did
    outputs.remove('certificateOfDissolution') for administrative dissolutions, but
    firms carry no certificate output, so the set.remove raised KeyError and the
    documents/ledger endpoint returned HTTP 400 (surfacing as "deleted" ledger history).
    """
    identifier = 'FM7654321'
    business = factory_business(identifier, entity_type='SP')

    filing_json = copy.deepcopy(FILING_HEADER)
    filing_json['filing']['header']['name'] = 'dissolution'
    filing_json['filing']['business']['legalType'] = 'SP'
    filing_json['filing']['dissolution'] = ADMIN_DISSOLUTION

    filing = factory_filing(business, filing_json, filing_date=datetime.now(UTC))
    filing.skip_status_listener = True
    filing._status = Filing.Status.COMPLETED
    filing._payment_completion_date = '2017-10-01'
    lf = [list(x.keys()) for x in filing.legal_filings()]
    legal_filings = [item for sublist in lf for item in sublist]
    filing._meta_data = {'legalFilings': legal_filings}
    filing.save()

    account_id = '1'
    headers = create_header(jwt, [STAFF_ROLE], identifier, account_id=account_id)
    with app.test_request_context():
        monkeypatch.setattr('flask.request.headers.get', mock_auth(headers))
        with requests_mock.Mocker() as m:
            m.get(f"{app.config['AUTH_SVC_URL']}/orgs/{account_id}/products?include_hidden=true",
                  json=[], status_code=HTTPStatus.OK)
            rv = client.get(f'/api/v2/businesses/{identifier}/filings/{filing.id}/documents',
                            headers=headers)

    assert rv.status_code == HTTPStatus.OK
    documents = rv.json['documents']
    assert 'certificateOfDissolution' not in documents
    assert {'dissolution': f'{base_url}/api/v2/businesses/{identifier}/filings/{filing.id}/documents/dissolution'} \
        in documents['legalFilings']


@pytest.mark.parametrize('test_name, gate_on, drs_id, expected', [
    ('own_drs_id', True, 'DS0000100001', HTTPStatus.OK),
    ('other_filing_drs_id', True, 'DS0000999999', HTTPStatus.FORBIDDEN),
    ('other_filing_drs_id_gate_off', False, 'DS0000999999', HTTPStatus.OK),
])
def test_get_drs_document_of_another_filing(session, client, jwt, mocker, monkeypatch,
                                            test_name, gate_on, drs_id, expected):
    """Assert a drsId that is not one of the filing's DRS documents is refused when the gate is on."""
    from legal_api.resources.v2.business.business_filings import business_documents

    identifier = 'CP7654321'
    business = factory_business(identifier)
    filing = factory_filing(business, copy.deepcopy(FILING_HEADER))
    mock_new_feature(monkeypatch, 'authV2FilingDocuments', gate_on)
    mocker.patch.object(business_documents, '_is_document_available', return_value=True)
    mocker.patch.object(business_documents.DocumentService, 'get_documents_by_filing_id',
                        return_value=[{'identifier': 'DS0000100001', 'reportType': 'RECEIPT'}])
    mocker.patch.object(business_documents, '_get_drs_documents',
                        return_value=(b'drs-pdf', HTTPStatus.OK, business_documents.CONTENT_PDF))

    rv = client.get(f'/api/v2/businesses/{identifier}/filings/{filing.id}/documents/receipt'
                    f'?reportType=RECEIPT&drsId={drs_id}',
                    headers=create_header(jwt, [STAFF_ROLE], identifier, **{'accept': 'application/pdf'}))

    assert rv.status_code == expected
