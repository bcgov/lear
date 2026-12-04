# Copyright © 2024 Province of British Columbia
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
"""Test suite to ensure Continuation In is validated correctly."""
import copy
from unittest.mock import patch
from http import HTTPStatus
from datetime import date

import pytest
from freezegun import freeze_time
import registry_schemas

from business_common.utils.datetime import datetime as dt, timedelta
from business_model.models import Business
from legal_api.services import NameXService
from legal_api.services.filings.validations.validation import validate
from legal_api.services.filings.validations.continuation_in import validate_continuation_in_foreign_jurisdiction, validate_continuation_in_expro_business_in_colin
from registry_schemas.example_data import CONTINUATION_IN, CONTINUATION_IN_RELATIONSHIPS

from tests.unit.services.filings.validations import create_party, create_party_address, lists_are_equal

pytestmark = pytest.mark.usefixtures("authorized_filing_validation_user")


class MockResponse:
    """Mock http response."""

    def __init__(self, json_data, status_code=200):
        """Initialize mock http response."""
        self.json_data = json_data
        self.status_code = status_code

    def json(self):
        """Return mock json data."""
        return self.json_data


def _mock_nr_response(legal_type):
    return MockResponse({
        'state': 'APPROVED',
        'legalType': legal_type,
        'expirationDate': '',
        'names': [{
            'name': CONTINUATION_IN['nameRequest']['legalName'],
            'state': 'APPROVED',
            'consumptionDate': ''
        }]
    })


def _get_continuation_in_template():
    """Return the Amalgamation Application filing template."""
    filing = {'filing': {}}
    filing['filing']['header'] = {'name': 'continuationIn', 'date': '2019-04-08',
                                  'certifiedBy': 'full name', 'authorizationReceived': True,
                                  'email': 'no_one@never.get', 'filingId': 1}
    filing['filing']['business'] = {'identifier': 'T1234567'}
    filing['filing']['continuationIn'] = copy.deepcopy(CONTINUATION_IN)
    return filing


def test_invalid_nr_continuation_in(mocker, app, session, monkeypatch):
    """Assert that nr is invalid."""
    monkeypatch.setattr(
            'legal_api.services.flags.value',
            lambda flag, default=None: "C CBEN CCC CUL"  if flag == 'supported-continuation-in-entities' else default
        )
    filing = _get_continuation_in_template()
    filing['filing']['continuationIn']['nameRequest']['nrNumber'] = 'NR 1234567'

    invalid_nr_response = {
        'state': 'INPROGRESS',
        'expirationDate': '',
        'names': [{
            'name': 'legal_name',
            'state': 'INPROGRESS',
            'consumptionDate': ''
        }]
    }
    mocker.patch('legal_api.services.filings.validations.continuation_in.validate_pdf', return_value=[])
    mocker.patch('legal_api.services.filings.validations.continuation_in.validate_continuation_in_expro_business_in_colin',
                 return_value=[])
    with patch.object(NameXService, 'query_nr_number', return_value=MockResponse(invalid_nr_response)):
        err = validate(None, filing)

    assert err
    assert err.msg[0]['error'] == 'Name Request is not approved.'


@pytest.mark.parametrize(
    'legal_type',
    [
        (Business.LegalTypes.CONTINUE_IN.value),
        (Business.LegalTypes.BCOMP_CONTINUE_IN.value),
        (Business.LegalTypes.ULC_CONTINUE_IN.value),
        (Business.LegalTypes.CCC_CONTINUE_IN.value),
    ]
)
def test_continuation_in_parties_missing_role(mocker, app, session, legal_type, monkeypatch):
    """Assert that continuation in party roles can be validated for missing roles."""
    monkeypatch.setattr(
        'legal_api.services.flags.value',
        lambda flag, default=None: "C CBEN CCC CUL"  if flag == 'supported-continuation-in-entities' else default
    ) 

    min_director_count_info = {
        Business.LegalTypes.BCOMP_CONTINUE_IN.value: 1,
        Business.LegalTypes.CONTINUE_IN.value: 1,
        Business.LegalTypes.ULC_CONTINUE_IN.value: 1,
        Business.LegalTypes.CCC_CONTINUE_IN.value: 3
    }
    filing = _get_continuation_in_template()
    filing['filing']['continuationIn']['isApproved'] = True

    filing['filing']['continuationIn']['nameRequest']['legalType'] = legal_type
    filing['filing']['continuationIn']['nameRequest']['nrNumber'] = 'NR 1234567'

    filing['filing']['continuationIn']['parties'] = []
    mocker.patch('legal_api.services.filings.validations.continuation_in.validate_pdf', return_value=[])
    mocker.patch('legal_api.services.filings.validations.continuation_in.validate_name_request',
                 return_value=[])
    mocker.patch('legal_api.services.filings.validations.continuation_in.validate_continuation_in_expro_business_in_colin',
                 return_value=[])

    err = validate(None, filing)

    assert err

    assert err.msg[0]['error'] == 'Must have a minimum of one completing party.'
    assert err.msg[1]['error'] == f'Must have a minimum of {min_director_count_info[legal_type]} Director.'

@pytest.mark.parametrize(
    'parties, expected_msg',
    [
        (
            [{'partyName': 'officer1', 'roles': ['Custodian']}],
            'Invalid party role(s) provided: custodian.'
        ),
        (
            [{'partyName': 'officer1', 'roles': ['Director']},
             {'partyName': 'officer2', 'roles': ['Completing Party', 'Liquidator']}],
            'Invalid party role(s) provided: liquidator.'
        ),
    ]
)
def test_continuation_in_parties_invalid_role(mocker, app, session, parties, expected_msg):
    """Assert that continuation in party roles can be validated for invalid roles."""
    filing = _get_continuation_in_template()
    filing['filing']['continuationIn']['isApproved'] = True
    filing['filing']['continuationIn']['nameRequest']['legalType'] = Business.LegalTypes.CONTINUE_IN.value
    filing['filing']['continuationIn']['nameRequest']['nrNumber'] = 'NR 1234567'

    base_mailing_address = filing['filing']['continuationIn']['parties'][0]['mailingAddress']
    base_delivery_address = filing['filing']['continuationIn']['parties'][0]['deliveryAddress']
    filing['filing']['continuationIn']['parties'] = []

    for index, party in enumerate(parties):
        mailing_addr = create_party_address(base_address=base_mailing_address)
        delivery_addr = create_party_address(base_address=base_delivery_address)
        p = create_party(party['roles'], index + 1, mailing_addr, delivery_addr)
        filing['filing']['continuationIn']['parties'].append(p)

    mocker.patch('legal_api.services.filings.validations.continuation_in.validate_pdf', return_value=[])
    mocker.patch('legal_api.services.filings.validations.continuation_in.validate_name_request', return_value=[])
    mocker.patch('legal_api.services.filings.validations.continuation_in.validate_continuation_in_expro_business_in_colin', return_value=[])

    err = validate(None, filing)

    assert err is not None
    assert err.msg[0]['error'] == expected_msg
    assert '/filing/continuationIn/parties/roles' in err.msg[0]['path']

@pytest.mark.parametrize(
    'test_name, legal_type, delivery_region, delivery_country, mailing_region, mailing_country, expected_code, expected_msg',
    [
        ('SUCCESS', Business.LegalTypes.BCOMP_CONTINUE_IN.value, 'BC', 'CA', 'BC', 'CA', None, None),
        ('SUCCESS', Business.LegalTypes.ULC_CONTINUE_IN.value, 'BC', 'CA', 'BC', 'CA', None, None),
        ('SUCCESS', Business.LegalTypes.CCC_CONTINUE_IN.value, 'BC', 'CA', 'BC', 'CA', None, None),
        ('SUCCESS', Business.LegalTypes.CONTINUE_IN.value, 'BC', 'CA', 'BC', 'CA', None, None),
        ('FAIL_NOT_BC_DELIVERY_REGION', Business.LegalTypes.BCOMP_CONTINUE_IN.value, 'AB', 'CA', 'BC', 'CA',
            HTTPStatus.BAD_REQUEST, [
                {'error': "Address Region must be 'BC'.",
                 'path':
                 '/filing/continuationIn/offices/registeredOffice/deliveryAddress/addressRegion'},
                {'error': "Address Region must be 'BC'.",
                    'path':
                    '/filing/continuationIn/offices/recordsOffice/deliveryAddress/addressRegion'}
            ]),
        ('FAIL_NOT_BC_DELIVERY_REGION', Business.LegalTypes.ULC_CONTINUE_IN.value, 'AB', 'CA', 'BC', 'CA',
            HTTPStatus.BAD_REQUEST, [
                {'error': "Address Region must be 'BC'.",
                 'path':
                 '/filing/continuationIn/offices/registeredOffice/deliveryAddress/addressRegion'},
                {'error': "Address Region must be 'BC'.",
                    'path':
                    '/filing/continuationIn/offices/recordsOffice/deliveryAddress/addressRegion'}
            ]),
        ('FAIL_NOT_BC_DELIVERY_REGION', Business.LegalTypes.CONTINUE_IN.value, 'AB', 'CA', 'BC', 'CA',
            HTTPStatus.BAD_REQUEST, [
                {'error': "Address Region must be 'BC'.",
                 'path':
                 '/filing/continuationIn/offices/registeredOffice/deliveryAddress/addressRegion'},
                {'error': "Address Region must be 'BC'.",
                    'path':
                    '/filing/continuationIn/offices/recordsOffice/deliveryAddress/addressRegion'}
            ]),
        ('FAIL_NOT_BC_DELIVERY_REGION', Business.LegalTypes.CCC_CONTINUE_IN.value, 'AB', 'CA', 'BC', 'CA',
            HTTPStatus.BAD_REQUEST, [
                {'error': "Address Region must be 'BC'.",
                 'path':
                 '/filing/continuationIn/offices/registeredOffice/deliveryAddress/addressRegion'},
                {'error': "Address Region must be 'BC'.",
                    'path':
                    '/filing/continuationIn/offices/recordsOffice/deliveryAddress/addressRegion'}
            ]),
        ('FAIL_NOT_BC_MAILING_REGION', Business.LegalTypes.BCOMP_CONTINUE_IN.value, 'BC', 'CA', 'AB', 'CA',
            HTTPStatus.BAD_REQUEST, [
                {'error': "Address Region must be 'BC'.",
                 'path':
                 '/filing/continuationIn/offices/registeredOffice/mailingAddress/addressRegion'},
                {'error': "Address Region must be 'BC'.",
                 'path':
                 '/filing/continuationIn/offices/recordsOffice/mailingAddress/addressRegion'}
            ]),
        ('FAIL_NOT_BC_MAILING_REGION', Business.LegalTypes.BCOMP_CONTINUE_IN.value, 'BC', 'CA', 'AB', 'CA',
         HTTPStatus.BAD_REQUEST, [
             {'error': "Address Region must be 'BC'.",
              'path':
                  '/filing/continuationIn/offices/registeredOffice/mailingAddress/addressRegion'},
             {'error': "Address Region must be 'BC'.",
              'path':
                  '/filing/continuationIn/offices/recordsOffice/mailingAddress/addressRegion'}
         ]),
        ('FAIL_NOT_BC_MAILING_REGION', Business.LegalTypes.CONTINUE_IN.value, 'BC', 'CA', 'AB', 'CA',
         HTTPStatus.BAD_REQUEST, [
             {'error': "Address Region must be 'BC'.",
              'path':
                  '/filing/continuationIn/offices/registeredOffice/mailingAddress/addressRegion'},
             {'error': "Address Region must be 'BC'.",
              'path':
                  '/filing/continuationIn/offices/recordsOffice/mailingAddress/addressRegion'}
         ]),
        ('FAIL_NOT_BC_MAILING_REGION', Business.LegalTypes.ULC_CONTINUE_IN.value, 'BC', 'CA', 'AB', 'CA',
         HTTPStatus.BAD_REQUEST, [
             {'error': "Address Region must be 'BC'.",
              'path':
                  '/filing/continuationIn/offices/registeredOffice/mailingAddress/addressRegion'},
             {'error': "Address Region must be 'BC'.",
              'path':
                  '/filing/continuationIn/offices/recordsOffice/mailingAddress/addressRegion'}
         ]),
        ('FAIL_ALL_ADDRESS_REGIONS', Business.LegalTypes.CCC_CONTINUE_IN.value, 'WA', 'CA', 'WA', 'CA',
            HTTPStatus.BAD_REQUEST, [
                {'error': "Address Region must be 'BC'.",
                 'path': '/filing/continuationIn/offices/registeredOffice/deliveryAddress/addressRegion'},
                {'error': "Address Region must be 'BC'.",
                 'path': '/filing/continuationIn/offices/registeredOffice/mailingAddress/addressRegion'},
                {'error': "Address Region must be 'BC'.",
                 'path': '/filing/continuationIn/offices/recordsOffice/deliveryAddress/addressRegion'},
                {'error': "Address Region must be 'BC'.",
                 'path': '/filing/continuationIn/offices/recordsOffice/mailingAddress/addressRegion'}
            ]),
        ('FAIL_NOT_DELIVERY_COUNTRY', Business.LegalTypes.BCOMP_CONTINUE_IN.value, 'BC', 'NZ', 'BC', 'CA',
            HTTPStatus.BAD_REQUEST, [
                {'error': "Address Country must be 'CA'.",
                 'path': '/filing/continuationIn/offices/registeredOffice/deliveryAddress/addressCountry'},
                {'error': "Address Country must be 'CA'.",
                 'path': '/filing/continuationIn/offices/recordsOffice/deliveryAddress/addressCountry'}
            ]),
        ('FAIL_NOT_DELIVERY_COUNTRY', Business.LegalTypes.CONTINUE_IN.value, 'BC', 'NZ', 'BC', 'CA',
         HTTPStatus.BAD_REQUEST, [
             {'error': "Address Country must be 'CA'.",
              'path': '/filing/continuationIn/offices/registeredOffice/deliveryAddress/addressCountry'},
             {'error': "Address Country must be 'CA'.",
              'path': '/filing/continuationIn/offices/recordsOffice/deliveryAddress/addressCountry'}
         ]),
        ('FAIL_NOT_DELIVERY_COUNTRY', Business.LegalTypes.ULC_CONTINUE_IN.value, 'BC', 'NZ', 'BC', 'CA',
         HTTPStatus.BAD_REQUEST, [
             {'error': "Address Country must be 'CA'.",
              'path': '/filing/continuationIn/offices/registeredOffice/deliveryAddress/addressCountry'},
             {'error': "Address Country must be 'CA'.",
              'path': '/filing/continuationIn/offices/recordsOffice/deliveryAddress/addressCountry'}
         ]),
        ('FAIL_NOT_DELIVERY_COUNTRY', Business.LegalTypes.CCC_CONTINUE_IN.value, 'BC', 'NZ', 'BC', 'CA',
         HTTPStatus.BAD_REQUEST, [
             {'error': "Address Country must be 'CA'.",
              'path': '/filing/continuationIn/offices/registeredOffice/deliveryAddress/addressCountry'},
             {'error': "Address Country must be 'CA'.",
              'path': '/filing/continuationIn/offices/recordsOffice/deliveryAddress/addressCountry'}
         ]),
        ('FAIL_NOT_MAILING_COUNTRY', Business.LegalTypes.BCOMP_CONTINUE_IN.value, 'BC', 'CA', 'BC', 'NZ',
            HTTPStatus.BAD_REQUEST, [
                {'error': "Address Country must be 'CA'.",
                 'path': '/filing/continuationIn/offices/registeredOffice/mailingAddress/addressCountry'},
                {'error': "Address Country must be 'CA'.",
                 'path': '/filing/continuationIn/offices/recordsOffice/mailingAddress/addressCountry'}
            ]),
        ('FAIL_NOT_MAILING_COUNTRY', Business.LegalTypes.CONTINUE_IN.value, 'BC', 'CA', 'BC', 'NZ',
            HTTPStatus.BAD_REQUEST, [
                {'error': "Address Country must be 'CA'.",
                 'path': '/filing/continuationIn/offices/registeredOffice/mailingAddress/addressCountry'},
                {'error': "Address Country must be 'CA'.",
                 'path': '/filing/continuationIn/offices/recordsOffice/mailingAddress/addressCountry'}
            ]),
        ('FAIL_NOT_MAILING_COUNTRY', Business.LegalTypes.ULC_CONTINUE_IN.value, 'BC', 'CA', 'BC', 'NZ',
            HTTPStatus.BAD_REQUEST, [
                {'error': "Address Country must be 'CA'.",
                 'path': '/filing/continuationIn/offices/registeredOffice/mailingAddress/addressCountry'},
                {'error': "Address Country must be 'CA'.",
                 'path': '/filing/continuationIn/offices/recordsOffice/mailingAddress/addressCountry'}
            ]),
        ('FAIL_NOT_MAILING_COUNTRY', Business.LegalTypes.CCC_CONTINUE_IN.value, 'BC', 'CA', 'BC', 'NZ',
            HTTPStatus.BAD_REQUEST, [
                {'error': "Address Country must be 'CA'.",
                 'path': '/filing/continuationIn/offices/registeredOffice/mailingAddress/addressCountry'},
                {'error': "Address Country must be 'CA'.",
                 'path': '/filing/continuationIn/offices/recordsOffice/mailingAddress/addressCountry'}
            ]),
        ('FAIL_ALL_ADDRESS', Business.LegalTypes.BCOMP_CONTINUE_IN.value, 'AB', 'NZ', 'AB', 'NZ',
            HTTPStatus.BAD_REQUEST, [
                {'error': "Address Region must be 'BC'.",
                 'path': '/filing/continuationIn/offices/registeredOffice/deliveryAddress/addressRegion'},
                {'error': "Address Country must be 'CA'.",
                 'path': '/filing/continuationIn/offices/registeredOffice/deliveryAddress/addressCountry'},
                {'error': "Address Region must be 'BC'.",
                 'path': '/filing/continuationIn/offices/registeredOffice/mailingAddress/addressRegion'},
                {'error': "Address Country must be 'CA'.",
                 'path': '/filing/continuationIn/offices/registeredOffice/mailingAddress/addressCountry'},
                {'error': "Address Region must be 'BC'.",
                 'path': '/filing/continuationIn/offices/recordsOffice/deliveryAddress/addressRegion'},
                {'error': "Address Country must be 'CA'.",
                 'path': '/filing/continuationIn/offices/recordsOffice/deliveryAddress/addressCountry'},
                {'error': "Address Region must be 'BC'.",
                 'path': '/filing/continuationIn/offices/recordsOffice/mailingAddress/addressRegion'},
                {'error': "Address Country must be 'CA'.",
                 'path': '/filing/continuationIn/offices/recordsOffice/mailingAddress/addressCountry'}
            ])
    ])
def test_validate_continuation_in_office(session, mocker, test_name, legal_type, delivery_region,
                                         delivery_country, mailing_region, mailing_country, expected_code,
                                         expected_msg, monkeypatch):
    """Assert that offices can be validated."""
    monkeypatch.setattr(
        'legal_api.services.flags.value',
        lambda flag, default=None: "C CBEN CCC CUL"  if flag == 'supported-continuation-in-entities' else default
    ) 

    filing = _get_continuation_in_template()
    filing['filing']['continuationIn']['isApproved'] = True

    filing['filing']['continuationIn']['nameRequest'] = {}
    filing['filing']['continuationIn']['nameRequest']['nrNumber'] = 'NR 1234567'
    filing['filing']['continuationIn']['nameRequest']['legalType'] = legal_type
    filing['filing']['continuationIn']['contactPoint']['email'] = 'no_one@never.get'
    filing['filing']['continuationIn']['contactPoint']['phone'] = '(123) 456-7890'

    regoffice = filing['filing']['continuationIn']['offices']['registeredOffice']
    regoffice['deliveryAddress']['addressRegion'] = delivery_region
    regoffice['deliveryAddress']['addressCountry'] = delivery_country
    regoffice['mailingAddress']['addressRegion'] = mailing_region
    regoffice['mailingAddress']['addressCountry'] = mailing_country

    recoffice = filing['filing']['continuationIn']['offices']['recordsOffice']
    recoffice['deliveryAddress']['addressRegion'] = delivery_region
    recoffice['deliveryAddress']['addressCountry'] = delivery_country
    recoffice['mailingAddress']['addressRegion'] = mailing_region
    recoffice['mailingAddress']['addressCountry'] = mailing_country

    mocker.patch('legal_api.services.filings.validations.continuation_in.validate_roles', return_value=[])
    mocker.patch('legal_api.services.filings.validations.continuation_in.validate_pdf', return_value=[])
    mocker.patch('legal_api.services.filings.validations.continuation_in.validate_name_request',
                 return_value=[])
    mocker.patch('legal_api.services.filings.validations.continuation_in.validate_continuation_in_expro_business_in_colin',
                 return_value=[])

    err = validate(None, filing)

    # validate outcomes
    if expected_code:
        assert err.code == expected_code
        assert lists_are_equal(err.msg, expected_msg)
    else:
        assert err is None


@pytest.mark.parametrize(
    'test_name, legal_type,'
    'class_name_1,class_has_max_shares,class_max_shares,has_par_value,par_value,currency,'
    'series_name_1,series_has_max_shares,series_max_shares,'
    'class_name_2,series_name_2,'
    'expected_code, expected_msg',
    [
        ('SUCCESS', 'CBEN', 'Class 1 Shares', True, 5000, True, 0.875, 'CAD', 'Series 1 Shares', True, 1000,
         None, None, None, None),
        ('SUCCESS', 'CBEN', 'Class 1 Shares', False, None, True, 0.875, 'CAD', 'Series 1 Shares', True, 1000,
         None, None, None, None),
        ('SUCCESS', 'CBEN', 'Class 1 Shares', False, None, False, None, None, 'Series 1 Shares', False, None,
         None, None, None, None),
        ('SUCCESS-CLASS2', 'CBEN', 'Class 1 Shares', False, None, False, None, None, 'Series 1 Shares', False, None,
         'Class 2 Shares', None, None, None),
        ('FAIL-CLASS2', 'CBEN',
         'Class 1 Shares', False, None, False, None, None, 'Series 1 Shares', False, None,
         'Class 1 Shares', None,
         HTTPStatus.BAD_REQUEST, [{
             'error': 'Share class Class 1 Shares name already used in another share class.',
             'path': '/filing/continuationIn/shareClasses/1/name/'
         }]),
        ('FAIL-SERIES2', 'CBEN',
         'Class 1 Shares', False, None, False, None, None, 'Series 1 Shares', False, None,
         'Class 2 Shares', 'Series 1 Shares',
         HTTPStatus.BAD_REQUEST, [{
             'error': 'Share series Series 1 Shares name already used in this share class.',
             'path': '/filing/continuationIn/shareClasses/0/series/1'
         }]),
        ('FAIL_INVALID_CLASS_MAX_SHARES', 'CBEN',
         'Class 1 Shares', True, None, True, 0.875, 'CAD', 'Series 1 Shares', True, 1000,
         None, None,
         HTTPStatus.BAD_REQUEST, [{
             'error': 'Share class Class 1 Shares must provide value for maximum number of shares',
             'path': '/filing/continuationIn/shareClasses/0/maxNumberOfShares/'
         }]),
        ('FAIL_INVALID_CURRENCY', 'CBEN',
         'Class 1 Shares', True, 5000, True, 0.875, None, 'Series 1 Shares', True, 1000,
         None, None,
         HTTPStatus.BAD_REQUEST, [{
             'error': 'Share class Class 1 Shares must specify currency',
             'path': '/filing/continuationIn/shareClasses/0/currency/'
         }]),
        ('FAIL_INVALID_PAR_VALUE', 'CBEN',
         'Class 1 Shares', True, 5000, True, None, 'CAD', 'Series 1 Shares', True, 1000,
         None, None,
         HTTPStatus.BAD_REQUEST, [{
             'error': 'Share class Class 1 Shares must specify par value',
             'path': '/filing/continuationIn/shareClasses/0/parValue/'
         }]),
        ('FAIL_INVALID_SERIES_MAX_SHARES', 'CBEN',
         'Class 1 Shares', True, 5000, True, 0.875, 'CAD', 'Series 1 Shares', True, None,
         None, None,
         HTTPStatus.BAD_REQUEST, [{
             'error': 'Share series Series 1 Shares must provide value for maximum number of shares',
             'path': '/filing/continuationIn/shareClasses/0/series/0/maxNumberOfShares'
         }]),
        ('FAIL_SERIES_SHARES_EXCEEDS_CLASS_SHARES', 'CBEN',
         'Class 1 Shares', True, 5000, True, 0.875, 'CAD', 'Series 1 Shares', True, 10000,
         None, None,
            HTTPStatus.BAD_REQUEST, [{
                'error':
                'Series Series 1 Shares share quantity must be less than or equal to that of its class Class 1 Shares',
                'path': '/filing/continuationIn/shareClasses/0/series/0/maxNumberOfShares'
            }]),
        ('SUCCESS', 'C', 'Class 1 Shares', True, 5000, True, 0.875, 'CAD', 'Series 1 Shares', True, 1000,
         None, None, None, None),
        ('SUCCESS', 'C', 'Class 1 Shares', False, None, True, 0.875, 'CAD', 'Series 1 Shares', True, 1000,
         None, None, None, None),
        ('SUCCESS', 'C', 'Class 1 Shares', False, None, False, None, None, 'Series 1 Shares', False, None,
         None, None, None, None),
        ('SUCCESS-CLASS2', 'C', 'Class 1 Shares', False, None, False, None, None, 'Series 1 Shares', False, None,
         'Class 2 Shares', None, None, None),
        ('FAIL-CLASS2', 'C',
         'Class 1 Shares', False, None, False, None, None, 'Series 1 Shares', False, None,
         'Class 1 Shares', None,
         HTTPStatus.BAD_REQUEST, [{
             'error': 'Share class Class 1 Shares name already used in another share class.',
             'path': '/filing/continuationIn/shareClasses/1/name/'
         }]),
        ('FAIL-SERIES2', 'C',
         'Class 1 Shares', False, None, False, None, None, 'Series 1 Shares', False, None,
         'Class 2 Shares', 'Series 1 Shares',
         HTTPStatus.BAD_REQUEST, [{
             'error': 'Share series Series 1 Shares name already used in this share class.',
             'path': '/filing/continuationIn/shareClasses/0/series/1'
         }]),
        ('FAIL_INVALID_CLASS_MAX_SHARES', 'C',
         'Class 1 Shares', True, None, True, 0.875, 'CAD', 'Series 1 Shares', True, 1000,
         None, None,
         HTTPStatus.BAD_REQUEST, [{
             'error': 'Share class Class 1 Shares must provide value for maximum number of shares',
             'path': '/filing/continuationIn/shareClasses/0/maxNumberOfShares/'
         }]),
        ('FAIL_INVALID_CURRENCY', 'C',
         'Class 1 Shares', True, 5000, True, 0.875, None, 'Series 1 Shares', True, 1000,
         None, None,
         HTTPStatus.BAD_REQUEST, [{
             'error': 'Share class Class 1 Shares must specify currency',
             'path': '/filing/continuationIn/shareClasses/0/currency/'
         }]),
        ('FAIL_INVALID_PAR_VALUE', 'C',
         'Class 1 Shares', True, 5000, True, None, 'CAD', 'Series 1 Shares', True, 1000,
         None, None,
         HTTPStatus.BAD_REQUEST, [{
             'error': 'Share class Class 1 Shares must specify par value',
             'path': '/filing/continuationIn/shareClasses/0/parValue/'
         }]),
        ('FAIL_INVALID_SERIES_MAX_SHARES', 'C',
         'Class 1 Shares', True, 5000, True, 0.875, 'CAD', 'Series 1 Shares', True, None,
         None, None,
         HTTPStatus.BAD_REQUEST, [{
             'error': 'Share series Series 1 Shares must provide value for maximum number of shares',
             'path': '/filing/continuationIn/shareClasses/0/series/0/maxNumberOfShares'
         }]),
        ('FAIL_SERIES_SHARES_EXCEEDS_CLASS_SHARES', 'C',
         'Class 1 Shares', True, 5000, True, 0.875, 'CAD', 'Series 1 Shares', True, 10000,
         None, None,
         HTTPStatus.BAD_REQUEST, [{
             'error':
             'Series Series 1 Shares share quantity must be less than or equal to that of its class Class 1 Shares',
             'path': '/filing/continuationIn/shareClasses/0/series/0/maxNumberOfShares'
         }]),
        ('SUCCESS', 'CUL', 'Class 1 Shares', True, 5000, True, 0.875, 'CAD', 'Series 1 Shares', True, 1000,
         None, None, None, None),
        ('SUCCESS', 'CUL', 'Class 1 Shares', False, None, True, 0.875, 'CAD', 'Series 1 Shares', True, 1000,
         None, None, None, None),
        ('SUCCESS', 'CUL', 'Class 1 Shares', False, None, False, None, None, 'Series 1 Shares', False, None,
         None, None, None, None),
        ('SUCCESS-CLASS2', 'CUL', 'Class 1 Shares', False, None, False, None, None, 'Series 1 Shares', False, None,
         'Class 2 Shares', None, None, None),
        ('FAIL-CLASS2', 'CUL',
         'Class 1 Shares', False, None, False, None, None, 'Series 1 Shares', False, None,
         'Class 1 Shares', None,
         HTTPStatus.BAD_REQUEST, [{
             'error': 'Share class Class 1 Shares name already used in another share class.',
             'path': '/filing/continuationIn/shareClasses/1/name/'
         }]),
        ('FAIL-SERIES2', 'CUL',
         'Class 1 Shares', False, None, False, None, None, 'Series 1 Shares', False, None,
         'Class 2 Shares', 'Series 1 Shares',
         HTTPStatus.BAD_REQUEST, [{
             'error': 'Share series Series 1 Shares name already used in this share class.',
             'path': '/filing/continuationIn/shareClasses/0/series/1'
         }]),
        ('FAIL_INVALID_CLASS_MAX_SHARES', 'CUL',
         'Class 1 Shares', True, None, True, 0.875, 'CAD', 'Series 1 Shares', True, 1000,
         None, None,
         HTTPStatus.BAD_REQUEST, [{
             'error': 'Share class Class 1 Shares must provide value for maximum number of shares',
             'path': '/filing/continuationIn/shareClasses/0/maxNumberOfShares/'
         }]),
        ('FAIL_INVALID_CURRENCY', 'CUL',
         'Class 1 Shares', True, 5000, True, 0.875, None, 'Series 1 Shares', True, 1000,
         None, None,
         HTTPStatus.BAD_REQUEST, [{
             'error': 'Share class Class 1 Shares must specify currency',
             'path': '/filing/continuationIn/shareClasses/0/currency/'
         }]),
        ('FAIL_INVALID_PAR_VALUE', 'CUL',
         'Class 1 Shares', True, 5000, True, None, 'CAD', 'Series 1 Shares', True, 1000,
         None, None,
         HTTPStatus.BAD_REQUEST, [{
             'error': 'Share class Class 1 Shares must specify par value',
             'path': '/filing/continuationIn/shareClasses/0/parValue/'
         }]),
        ('FAIL_INVALID_SERIES_MAX_SHARES', 'CUL',
         'Class 1 Shares', True, 5000, True, 0.875, 'CAD', 'Series 1 Shares', True, None,
         None, None,
         HTTPStatus.BAD_REQUEST, [{
             'error': 'Share series Series 1 Shares must provide value for maximum number of shares',
             'path': '/filing/continuationIn/shareClasses/0/series/0/maxNumberOfShares'
         }]),
        ('FAIL_SERIES_SHARES_EXCEEDS_CLASS_SHARES', 'CUL',
         'Class 1 Shares', True, 5000, True, 0.875, 'CAD', 'Series 1 Shares', True, 10000,
         None, None,
         HTTPStatus.BAD_REQUEST, [{
             'error':
             'Series Series 1 Shares share quantity must be less than or equal to that of its class Class 1 Shares',
             'path': '/filing/continuationIn/shareClasses/0/series/0/maxNumberOfShares'
         }]),
        ('SUCCESS', 'CCC', 'Class 1 Shares', True, 5000, True, 0.875, 'CAD', 'Series 1 Shares', True, 1000,
         None, None, None, None),
        ('SUCCESS', 'CCC', 'Class 1 Shares', False, None, True, 0.875, 'CAD', 'Series 1 Shares', True, 1000,
         None, None, None, None),
        ('SUCCESS', 'CCC', 'Class 1 Shares', False, None, False, None, None, 'Series 1 Shares', False, None,
         None, None, None, None),
        ('SUCCESS-CLASS2', 'CCC', 'Class 1 Shares', False, None, False, None, None, 'Series 1 Shares', False, None,
         'Class 2 Shares', None, None, None),
        ('FAIL-CLASS2', 'CCC',
         'Class 1 Shares', False, None, False, None, None, 'Series 1 Shares', False, None,
         'Class 1 Shares', None,
         HTTPStatus.BAD_REQUEST, [{
             'error': 'Share class Class 1 Shares name already used in another share class.',
             'path': '/filing/continuationIn/shareClasses/1/name/'
         }]),
        ('FAIL-SERIES2', 'CCC',
         'Class 1 Shares', False, None, False, None, None, 'Series 1 Shares', False, None,
         'Class 2 Shares', 'Series 1 Shares',
         HTTPStatus.BAD_REQUEST, [{
             'error': 'Share series Series 1 Shares name already used in this share class.',
             'path': '/filing/continuationIn/shareClasses/0/series/1'
         }]),
        ('FAIL_INVALID_CLASS_MAX_SHARES', 'CCC',
         'Class 1 Shares', True, None, True, 0.875, 'CAD', 'Series 1 Shares', True, 1000,
         None, None,
         HTTPStatus.BAD_REQUEST, [{
             'error': 'Share class Class 1 Shares must provide value for maximum number of shares',
             'path': '/filing/continuationIn/shareClasses/0/maxNumberOfShares/'
         }]),
        ('FAIL_INVALID_CURRENCY', 'CCC',
         'Class 1 Shares', True, 5000, True, 0.875, None, 'Series 1 Shares', True, 1000,
         None, None,
         HTTPStatus.BAD_REQUEST, [{
             'error': 'Share class Class 1 Shares must specify currency',
             'path': '/filing/continuationIn/shareClasses/0/currency/'
         }]),
        ('FAIL_INVALID_PAR_VALUE', 'CCC',
         'Class 1 Shares', True, 5000, True, None, 'CAD', 'Series 1 Shares', True, 1000,
         None, None,
         HTTPStatus.BAD_REQUEST, [{
             'error': 'Share class Class 1 Shares must specify par value',
             'path': '/filing/continuationIn/shareClasses/0/parValue/'
         }]),
        ('FAIL_INVALID_SERIES_MAX_SHARES', 'CCC',
         'Class 1 Shares', True, 5000, True, 0.875, 'CAD', 'Series 1 Shares', True, None,
         None, None,
         HTTPStatus.BAD_REQUEST, [{
             'error': 'Share series Series 1 Shares must provide value for maximum number of shares',
             'path': '/filing/continuationIn/shareClasses/0/series/0/maxNumberOfShares'
         }]),
        ('FAIL_SERIES_SHARES_EXCEEDS_CLASS_SHARES', 'CCC',
         'Class 1 Shares', True, 5000, True, 0.875, 'CAD', 'Series 1 Shares', True, 10000,
         None, None,
         HTTPStatus.BAD_REQUEST, [{
             'error':
             'Series Series 1 Shares share quantity must be less than or equal to that of its class Class 1 Shares',
             'path': '/filing/continuationIn/shareClasses/0/series/0/maxNumberOfShares'
         }])
    ])
def test_validate_continuation_in_share_classes(session, mocker, test_name, legal_type,
                                                class_name_1, class_has_max_shares, class_max_shares,
                                                has_par_value, par_value, currency, series_name_1, series_has_max_shares,
                                                series_max_shares,
                                                class_name_2, series_name_2,
                                                expected_code, expected_msg, monkeypatch):
    """Assert that validator validates share class correctly."""
    monkeypatch.setattr(
        'legal_api.services.flags.value',
        lambda flag, default=None: "C CBEN CCC CUL"  if flag == 'supported-continuation-in-entities' else default
    ) 
    filing = _get_continuation_in_template()
    filing['filing']['continuationIn']['isApproved'] = True

    filing['filing']['continuationIn']['nameRequest'] = {}
    filing['filing']['continuationIn']['nameRequest']['nrNumber'] = 'NR 1234567'
    filing['filing']['continuationIn']['nameRequest']['legalType'] = legal_type

    share_structure = filing['filing']['continuationIn']['shareStructure']
    share_structure['shareClasses'].append({
        'id': 2,
        'name': 'Class 2 Shares',
        'priority': 1,
        'hasMaximumShares': False,
        'maxNumberOfShares': None,
        'hasParValue': False,
        'parValue': None,
        'currency': None,
        'hasRightsOrRestrictions': True,
        'series': []
    })
    share_structure['shareClasses'][0]['name'] = class_name_1
    share_structure['shareClasses'][0]['hasMaximumShares'] = class_has_max_shares
    share_structure['shareClasses'][0]['maxNumberOfShares'] = class_max_shares
    share_structure['shareClasses'][0]['hasParValue'] = has_par_value
    share_structure['shareClasses'][0]['parValue'] = par_value
    share_structure['shareClasses'][0]['currency'] = currency
    share_structure['shareClasses'][0]['series'][0]['name'] = series_name_1
    share_structure['shareClasses'][0]['series'][0]['hasMaximumShares'] = series_has_max_shares
    share_structure['shareClasses'][0]['series'][0]['maxNumberOfShares'] = series_max_shares

    if class_name_2:
        # set second shareClass name
        share_structure['shareClasses'][1]['name'] = class_name_2

    if series_name_2:
        # set 1st shareClass, 2nd series name
        share_structure['shareClasses'][0]['series'][1]['name'] = series_name_2

    mocker.patch('legal_api.services.filings.validations.continuation_in.validate_roles', return_value=[])
    mocker.patch('legal_api.services.filings.validations.continuation_in.validate_pdf', return_value=[])
    mocker.patch('legal_api.services.filings.validations.continuation_in.validate_name_request',
                 return_value=[])
    mocker.patch('legal_api.services.filings.validations.continuation_in.validate_continuation_in_expro_business_in_colin',
                 return_value=[])

    # perform test
    err = validate(None, filing)

    # validate outcomes
    if expected_code:
        assert err.code == expected_code
        assert lists_are_equal(err.msg, expected_msg)
    else:
        assert err is None


@pytest.mark.parametrize(
    'test_status, file_number, effect_of_order, expected_code, expected_msg',
    [
        ('FAIL', '12345678901234567890', 'invalid', HTTPStatus.BAD_REQUEST, 'Invalid effectOfOrder.'),
        ('SUCCESS', '12345678901234567890', 'planOfArrangement', None, None)
    ]
)
def test_continuation_in_court_orders(mocker, app, session,
                                      test_status, file_number, effect_of_order, expected_code, expected_msg, monkeypatch):
    """Assert valid court orders."""
    monkeypatch.setattr(
        'legal_api.services.flags.value',
        lambda flag, default=None: "C CBEN CCC CUL"  if flag == 'supported-continuation-in-entities' else default
    ) 
    filing = _get_continuation_in_template()
    filing['filing']['continuationIn']['isApproved'] = True

    filing['filing']['continuationIn']['nameRequest']['nrNumber'] = 'NR 1234567'

    court_order = {'effectOfOrder': effect_of_order}
    if file_number:
        court_order['fileNumber'] = file_number
    filing['filing']['continuationIn']['courtOrder'] = court_order

    mocker.patch('legal_api.services.filings.validations.continuation_in.validate_roles', return_value=[])
    mocker.patch('legal_api.services.filings.validations.continuation_in.validate_pdf', return_value=[])
    mocker.patch('legal_api.services.filings.validations.continuation_in.validate_name_request',
                 return_value=[])
    mocker.patch('legal_api.services.filings.validations.continuation_in.validate_continuation_in_expro_business_in_colin',
                 return_value=[])

    err = validate(None, filing)

    # validate outcomes
    if test_status == 'FAIL':
        assert expected_code == err.code
        assert expected_msg == err.msg[0]['error']
    else:
        assert not err


@pytest.mark.parametrize(
    'legal_type, expected_msg',
    [
        (Business.LegalTypes.CONTINUE_IN.value, None),
        (Business.LegalTypes.BCOMP_CONTINUE_IN.value, None),
        (Business.LegalTypes.CCC_CONTINUE_IN.value, None),
        (Business.LegalTypes.ULC_CONTINUE_IN.value, 'Affidavit from the directors is required.'),
    ]
)
def test_continuation_in_foreign_jurisdiction(mocker, app, session, legal_type, expected_msg, monkeypatch):
    """Assert valid continuation in foreign business."""
    monkeypatch.setattr(
        'legal_api.services.flags.value',
        lambda flag, default=None: "C CBEN CCC CUL"  if flag == 'supported-continuation-in-entities' else default
    ) 
    filing = _get_continuation_in_template()
    filing['filing']['continuationIn']['nameRequest']['nrNumber'] = 'NR 1234567'
    filing['filing']['continuationIn']['nameRequest']['legalType'] = legal_type

    del filing['filing']['continuationIn']['foreignJurisdiction']['affidavitFileKey']

    mocker.patch('legal_api.services.filings.validations.continuation_in.validate_roles', return_value=[])
    mocker.patch('legal_api.services.filings.validations.continuation_in.validate_pdf', return_value=[])
    mocker.patch('legal_api.services.filings.validations.continuation_in.validate_name_request',
                 return_value=[])
    mocker.patch('legal_api.services.filings.validations.continuation_in.validate_continuation_in_expro_business_in_colin',
                 return_value=[])

    err = validate(None, filing)

    # validate outcomes
    if expected_msg:
        assert expected_msg == err.msg[0]['error']
    else:
        assert not err


def test_validate_continuation_in_expro_business_in_colin(mocker, app, session, monkeypatch):
    """Assert valid continuation EXPRO business"""
    monkeypatch.setattr(
        'legal_api.services.flags.value',
        lambda flag, default=None: "C CBEN CCC CUL"  if flag == 'supported-continuation-in-entities' else default
    ) 

    filing = _get_continuation_in_template()
    filing['filing']['continuationIn']['nameRequest']['legalType'] = 'C'
    filing['filing']['continuationIn']['nameRequest']['nrNumber'] = 'NR 1234567'

    mocker.patch('legal_api.services.filings.validations.continuation_in.validate_pdf', return_value=[])
    mocker.patch('legal_api.services.filings.validations.continuation_in.validate_name_request',
                 return_value=[])
    mocker.patch('legal_api.services.filings.validations.continuation_in.validate_continuation_in_expro_business_in_colin',
                 return_value=(404, {}))

    err = validate(None, filing)
    assert err.code == HTTPStatus.BAD_REQUEST


def test_validate_continuation_in_expro_business_in_colin_founding_date_mismatch(mocker, app, session):
    """Assert continuation EXPRO business with founding date mismatch."""
    filing = _get_continuation_in_template()
    
    # Add the EXPRO business data to simulate a mismatch in founding date
    filing['filing']['continuationIn']['business'] = {
        'identifier': 'A0077779',
        'legalName': 'Test Company Inc.',
        'foundingDate': '2009-07-23T07:00:00.000+00:00'
    }

    mocker.patch('legal_api.services.filings.validations.continuation_in.colin.query_business', return_value=(
        {
            'business': {
                'identifier': 'A0077779',
                'legalName': 'Test Company Inc.',
                # Different founding date to trigger validation error
                'foundingDate': '2010-01-01T18:21:13-00:00'
            }
        },
        HTTPStatus.OK
    ))

    err = validate_continuation_in_expro_business_in_colin(
        filing["filing"]["continuationIn"].get("business"),
        f"/filing/continuationIn/business")
    assert err[0]['error'] == 'Founding date does not match with founding date from Colin.'
    assert err[0]['path'] == '/filing/continuationIn/business/foundingDate'


def test_validate_continuation_in_expro_business_in_colin_founding_date_match(mocker, app, session):
    """Assert continuation EXPRO business with matching founding date."""
    filing = _get_continuation_in_template()
    
    # Add the EXPRO business data with a matching founding date
    filing['filing']['continuationIn']['business'] = {
        'identifier': 'A0077779',
        'legalName': 'Test Company Inc.',
        'foundingDate': '2009-07-23T18:31:24-00:00'
    }

    mocker.patch('legal_api.services.filings.validations.continuation_in.colin.query_business', return_value=(
        {
            'business': {
                'identifier': 'A0077779',
                'legalName': 'Test Company Inc.',
                'foundingDate': '2009-07-23T18:31:24-00:00'
            }
        },
        HTTPStatus.OK
    ))

    err = validate_continuation_in_expro_business_in_colin(
        filing["filing"]["continuationIn"].get("business"),
        f"/filing/continuationIn/business")
    assert len(err) == 0


def test_validate_foreign_jurisdiction_incorporation_date(mocker, app, session):
    """Assert that an error is raised if the incorporation date is set to a future date."""
    # Prepare a filing JSON with a future incorporation date
    future_date = (dt.now() + timedelta(days=1)).isoformat()  # Set date to tomorrow
    filing = {
        'filing': {
            'continuationIn': {
                'foreignJurisdiction': {
                    'country': 'USA',
                    'region': 'WA',
                    'incorporationDate': future_date,
                    'identifier': '123456789',
                    'legalName': 'Test Company'
                }
            },
            'header': {
                'name': 'continuationIn',
                'date': '2019-04-08',
                'certifiedBy': 'full name',
                'authorizationReceived': True,
                'email': 'no_one@never.get',
                'filingId': 1
            }
        }
    }

    mocker.patch('legal_api.services.filings.validations.continuation_in.validate_foreign_jurisdiction', return_value=[])
    mocker.patch('legal_api.services.filings.validations.continuation_in.validate_pdf', return_value=[])

    # Run the validation function
    foreign_jurisdiction = filing['filing']['continuationIn']['foreignJurisdiction']
    err = validate_continuation_in_foreign_jurisdiction('CCC', foreign_jurisdiction, '/filing/continuationIn/foreignJurisdiction')

    # Assert that the error list contains the appropriate error for future incorporation date
    assert len(err) == 1
    assert err[0]['error'] == 'Incorporation date cannot be in the future.'
    assert err[0]['path'] == '/filing/continuationIn/foreignJurisdiction/incorporationDate'


@pytest.mark.parametrize(
    'test_status, is_approved',
    [
        ('FAIL', True),
        ('SUCCESS', False)
    ]
)
def test_validate_before_and_after_approval(mocker, app, session, test_status, is_approved, monkeypatch):
    """Assert not valid if these are ommited when approved."""
    monkeypatch.setattr(
        'legal_api.services.flags.value',
        lambda flag, default=None: "C CBEN CCC CUL"  if flag == 'supported-continuation-in-entities' else default
    )
    filing = _get_continuation_in_template()
    filing['filing']['continuationIn']['isApproved'] = is_approved
    del filing['filing']['continuationIn']['offices']
    del filing['filing']['continuationIn']['parties']
    del filing['filing']['continuationIn']['shareStructure']

    mocker.patch('legal_api.services.filings.validations.continuation_in.validate_pdf', return_value=[])
    mocker.patch('legal_api.services.filings.validations.continuation_in.validate_name_request',
                 return_value=[])
    mocker.patch('legal_api.services.filings.validations.continuation_in.validate_continuation_in_expro_business_in_colin',
                 return_value=[])

    err = validate(None, filing)
    if is_approved:
        assert err.code == HTTPStatus.UNPROCESSABLE_ENTITY
    else:
        assert not err


@pytest.mark.parametrize(
    'legal_type, has_rights_or_restrictions, has_series, should_pass',
    [
        (Business.LegalTypes.CONTINUE_IN.value, False, True, False),
        (Business.LegalTypes.CONTINUE_IN.value, False, False, True),
        (Business.LegalTypes.CONTINUE_IN.value, True, True, True),
        (Business.LegalTypes.CONTINUE_IN.value, True, False, True),

        (Business.LegalTypes.BCOMP_CONTINUE_IN.value, False, True, False),
        (Business.LegalTypes.BCOMP_CONTINUE_IN.value, False, False, True),
        (Business.LegalTypes.BCOMP_CONTINUE_IN.value, True, True, True),
        (Business.LegalTypes.BCOMP_CONTINUE_IN.value, True, False, True),

        (Business.LegalTypes.CCC_CONTINUE_IN.value, False, True, False),
        (Business.LegalTypes.CCC_CONTINUE_IN.value, False, False, True),
        (Business.LegalTypes.CCC_CONTINUE_IN.value, True, True, True),
        (Business.LegalTypes.CCC_CONTINUE_IN.value, True, False, True),

        (Business.LegalTypes.ULC_CONTINUE_IN.value, False, True, False),
        (Business.LegalTypes.ULC_CONTINUE_IN.value, False, False, True),
        (Business.LegalTypes.ULC_CONTINUE_IN.value, True, True, True),
        (Business.LegalTypes.ULC_CONTINUE_IN.value, True, False, True),
    ]
)
def test_continuation_in_share_class_series_validation(mocker, app, session, legal_type,
                                                       has_rights_or_restrictions, has_series, should_pass, monkeypatch):
    
    """Test share class/series validation in continuation in application."""
    monkeypatch.setattr(
        'legal_api.services.flags.value',
        lambda flag, default=None: "C CBEN CCC CUL"  if flag == 'supported-continuation-in-entities' else default
    ) 
    filing = _get_continuation_in_template()
    filing['filing']['continuationIn']['isApproved'] = True

    filing['filing']['continuationIn']['nameRequest'] = {}
    filing['filing']['continuationIn']['nameRequest']['nrNumber'] = 'NR 1234567'
    filing['filing']['continuationIn']['nameRequest']['legalType'] = legal_type

    if 'shareStructure' in filing['filing']['continuationIn']:
        for share_class in filing['filing']['continuationIn']['shareStructure']['shareClasses']:
            share_class['hasRightsOrRestrictions'] = has_rights_or_restrictions
            if not has_rights_or_restrictions:
                if not has_series:
                    share_class.pop('series', None)

    mocker.patch('legal_api.services.filings.validations.continuation_in.validate_roles', return_value=[])
    mocker.patch('legal_api.services.filings.validations.continuation_in.validate_pdf', return_value=[])
    mocker.patch('legal_api.services.filings.validations.continuation_in.validate_name_request',
                 return_value=[])
    mocker.patch('legal_api.services.filings.validations.continuation_in.validate_continuation_in_expro_business_in_colin',
                 return_value=[])

    err = validate(None, filing)

    if should_pass:
        assert err is None
    else:
        assert err
        assert any('cannot have series when hasRightsOrRestrictions is false' in msg['error'] for msg in err.msg)


@pytest.mark.parametrize(
    'test_name, has_delivery_address, expected_code, expected_msg',
    [
        ('MISSING_DELIVERY_ADDRESS', False, HTTPStatus.BAD_REQUEST, 'deliveryAddress is required.'),
        ('SUCCESS', True, None, None),
    ]
)
def test_continuation_in_parties_delivery_address_validation(mocker, app, session, test_name, has_delivery_address,
                                                             expected_code, expected_msg, monkeypatch):
    """Test parties delivery address validation in continuation in application."""

    monkeypatch.setattr(
            'legal_api.services.flags.value',
            lambda flag, default=None: "C CBEN CCC CUL"  if flag == 'supported-continuation-in-entities' else default
        ) 
    filing = _get_continuation_in_template()
    filing['filing']['continuationIn']['isApproved'] = True

    filing['filing']['continuationIn']['nameRequest'] = {}
    filing['filing']['continuationIn']['nameRequest']['nrNumber'] = 'NR 1234567'
    filing['filing']['continuationIn']['nameRequest']['legalType'] = 'CBEN'


    if not has_delivery_address:
        if 'deliveryAddress' in filing['filing']['continuationIn']['parties'][0]:
            del filing['filing']['continuationIn']['parties'][0]['deliveryAddress']

    mocker.patch('legal_api.services.filings.validations.continuation_in.validate_roles', return_value=[])
    mocker.patch('legal_api.services.filings.validations.continuation_in.validate_pdf', return_value=[])
    mocker.patch('legal_api.services.filings.validations.continuation_in.validate_name_request', return_value=[])
    mocker.patch('legal_api.services.filings.validations.continuation_in.validate_continuation_in_expro_business_in_colin', return_value=[])

    err = validate(None, filing)

    if expected_code:
        assert err.code == expected_code
        assert any(expected_msg in msg['error'] for msg in err.msg)
    else:
        assert err is None
        
#setup
now = date(2020, 9, 17)

@pytest.mark.parametrize(
    'test_name, effective_date , expected_code, expected_msg',
    [
        ('SUCCESS', '2020-09-18T00:00:00+00:00', None, None),
        ('SUCCESS', None, None, None),
        ('FAIL_INVALID_DATE_TIME_FORMAT', '2020-09-44T00:00:00z',
            HTTPStatus.UNPROCESSABLE_CONTENT, [
                {
                    'path': 'filing/header/effectiveDate',
                    'error': "'2020-09-44T00:00:00z' is not a 'date-time'",
                    'context': []
                },
                {
                    'path': 'filing/header/effectiveDate',
                    'error': "'2020-09-44T00:00:00z' is not a 'date-time'",
                    'context': []
                }
            ]),
        ('FAIL_INVALID_DATE_TIME_MINIMUM', '2020-09-17T00:01:00+00:00',
            HTTPStatus.BAD_REQUEST, [{
                'error': 'Invalid Datetime, effective date must be a minimum of 2 minutes ahead.',
                'path': '/filing/header/effectiveDate'
            }]),
        ('FAIL_INVALID_DATE_TIME_MAXIMUM', '2020-09-27T00:01:00+00:00',
            HTTPStatus.BAD_REQUEST, [{
                'error': 'Invalid Datetime, effective date must be a maximum of 10 days ahead.',
                'path': '/filing/header/effectiveDate'
            }])
    ])
def test_validate_continuation_in_effective_date(mocker, app, session, jwt, test_name,
                                               effective_date, expected_code, expected_msg, monkeypatch):
    """Test effective date validation in continuation in application."""
    monkeypatch.setattr(
            'legal_api.services.flags.value',
            lambda flag, default=None: "C CBEN CCC CUL"  if flag == 'supported-continuation-in-entities' else default
        )
    filing = _get_continuation_in_template()

    if effective_date is not None:
        filing['filing']['header']['effectiveDate'] = effective_date

    filing['filing']['continuationIn']['isApproved'] = True

    filing['filing']['continuationIn']['nameRequest'] = {}
    filing['filing']['continuationIn']['nameRequest']['nrNumber'] = 'NR 1234567'
    filing['filing']['continuationIn']['nameRequest']['legalType'] = 'CBEN'

    mocker.patch('legal_api.services.filings.validations.continuation_in.validate_roles', return_value=[])
    mocker.patch('legal_api.services.filings.validations.continuation_in.validate_pdf', return_value=[])
    mocker.patch('legal_api.services.filings.validations.continuation_in.validate_name_request', return_value=[])
    mocker.patch('legal_api.services.filings.validations.continuation_in.validate_continuation_in_expro_business_in_colin', return_value=[])

    # perform test
    with freeze_time(now):
        err = validate(None, filing)

    if expected_code:
        assert err
        assert err.code == expected_code
        assert err.msg == expected_msg
    else:
        assert err is None

@pytest.mark.parametrize(
    'test_name, identifier, legal_name, expected_errors',
    [
        (
            'SUCCESS',
            'C1234567',
            'Test',
            []
        ),
        (
            'SUCCESS_IDENTIFIER_AT_MAX_LENGTH',
            'A' * 50,
            'Test',
            []
        ),
        (
            'SUCCESS_LEGAL_NAME_AT_MAX_LENGTH',
            'C1234567',
            'A' * 1000,
            []
        ),
        (
            'FAIL_IDENTIFIER_EXCEEDS_MAX_LENGTH',
            'A' * 51,
            'Test',
            [
                {
                    'error': 'Identifier must not exceed 50 characters.',
                    'path': '/filing/continuationIn/foreignJurisdiction/identifier'
                }
            ]
        ),
        (
            'FAIL_LEGAL_NAME_EXCEEDS_MAX_LENGTH',
            'C1234567',
            'A' * 1001,
            [
                {
                    'error': 'Legal name must not exceed 1000 characters.',
                    'path': '/filing/continuationIn/foreignJurisdiction/legalName'
                }
            ]
        ),
        (
            'FAIL_BOTH_EXCEED_MAX_LENGTH',
            'A' * 51,
            'A' * 1001,
            [
                {
                    'error': 'Identifier must not exceed 50 characters.',
                    'path': '/filing/continuationIn/foreignJurisdiction/identifier'
                },
                {
                    'error': 'Legal name must not exceed 1000 characters.',
                    'path': '/filing/continuationIn/foreignJurisdiction/legalName'
                }
            ]
        ),
    ]
)
def test_validate_foreign_jurisdiction_field_lengths(mocker, app, session,
                                                     test_name, identifier, legal_name, expected_errors):
    """Assert that identifier and legalName enforce max length for continuation in filings.

    The required (non-empty / non-whitespace) rule for these fields now lives in the schema;
    see test_continuation_in_foreign_jurisdiction_name_rejected_by_schema.
    """
    filing = {
        'filing': {
            'continuationIn': {
                'foreignJurisdiction': {
                    'country': 'US',
                    'region': 'WA',
                    'incorporationDate': dt.now().date().isoformat()
                }
            },
            'header': {
                'name': 'continuationIn',
                'date': '2019-04-08',
                'certifiedBy': 'full name',
                'authorizationReceived': True,
                'email': 'no_one@never.get',
                'filingId': 1
            }
        }
    }

    foreign_jurisdiction = filing['filing']['continuationIn']['foreignJurisdiction']
    if identifier is not None:
        foreign_jurisdiction['identifier'] = identifier

    if legal_name is not None:
        foreign_jurisdiction['legalName'] = legal_name

    mocker.patch('legal_api.services.filings.validations.continuation_in.validate_foreign_jurisdiction',
                 return_value=[])
    mocker.patch('legal_api.services.filings.validations.continuation_in.validate_pdf', return_value=[])

    err = validate_continuation_in_foreign_jurisdiction('C', foreign_jurisdiction, '/filing/continuationIn/foreignJurisdiction')

    assert err == expected_errors


@pytest.mark.parametrize('field', ['identifier', 'legalName'])
@pytest.mark.parametrize('bad_value', ['', '   ', '\t', '\n'])
def test_continuation_in_foreign_jurisdiction_name_rejected_by_schema(session, field, bad_value):
    """Empty/whitespace-only foreignJurisdiction identifier/legalName is rejected by the schema.

    This required rule moved from legal-api into the business-schemas continuation_in pattern.
    """
    ci = copy.deepcopy(CONTINUATION_IN)
    ci['foreignJurisdiction'][field] = bad_value

    valid, _ = registry_schemas.validate({'continuationIn': ci}, 'continuation_in')

    assert not valid


RELATIONSHIPS_PATH = '/filing/continuationIn/relationships'
PARTY_ROLE_MOCKS = [
    'legal_api.services.filings.validations.continuation_in.validate_pdf',
    'legal_api.services.filings.validations.continuation_in.validate_name_request',
    'legal_api.services.filings.validations.continuation_in.validate_continuation_in_expro_business_in_colin',
]


def _get_continuation_in_relationships_template(legal_type=Business.LegalTypes.BCOMP_CONTINUE_IN.value):
    """Return an approved continuationIn filing in the relationships shape."""
    filing = _get_continuation_in_template()
    filing['filing']['continuationIn'] = copy.deepcopy(CONTINUATION_IN_RELATIONSHIPS)
    filing['filing']['continuationIn']['nameRequest']['legalType'] = legal_type
    filing['filing']['continuationIn']['nameRequest']['nrNumber'] = 'NR 1234567'
    return filing


def _mock_external_checks(mocker, monkeypatch):
    """Stub the flag, NR, PDF and COLIN lookups so only the party rules are exercised."""
    monkeypatch.setattr(
        'legal_api.services.flags.value',
        lambda flag, default=None: 'C CBEN CCC CUL' if flag == 'supported-continuation-in-entities' else default
    )
    for target in PARTY_ROLE_MOCKS:
        mocker.patch(target, return_value=[])


def _relationship(roles: list, given_name='Peter', family_name='Griffin') -> dict:
    """Return a person relationship with the given role types."""
    base = CONTINUATION_IN_RELATIONSHIPS['relationships'][1]

    role_list = []
    for role in roles:
        role_entry = {'roleType': role, 'appointmentDate': '2018-01-01'}
        if role.lower() == 'liquidator':
            role_entry['meta'] = { 'appointmentMethod': 'company' }
        role_list.append(role_entry)

    return {
        'entity': {'givenName': given_name, 'familyName': family_name},
        'deliveryAddress': copy.deepcopy(base['deliveryAddress']),
        'mailingAddress': copy.deepcopy(base['mailingAddress']),
        'roles': role_list
    }


@pytest.mark.parametrize(
    'legal_type, expected_errors',
    [
        (Business.LegalTypes.CONTINUE_IN.value, []),
        (Business.LegalTypes.BCOMP_CONTINUE_IN.value, []),
        (Business.LegalTypes.ULC_CONTINUE_IN.value, []),
        (Business.LegalTypes.CCC_CONTINUE_IN.value, ['Must have a minimum of 3 Director.']),
    ]
)
def test_continuation_in_relationships(mocker, app, session, monkeypatch, legal_type, expected_errors):
    """Assert the relationships shape passes the party rules and reports role errors at its own path."""
    _mock_external_checks(mocker, monkeypatch)
    filing = _get_continuation_in_relationships_template(legal_type)

    err = validate(None, filing)

    if not expected_errors:
        assert err is None
    else:
        assert err.code == HTTPStatus.BAD_REQUEST
        assert [m['error'] for m in err.msg] == expected_errors
        assert err.msg[0]['path'] == f'{RELATIONSHIPS_PATH}/roles'


@pytest.mark.parametrize(
    'test_name, relationships, expected_errors',
    [
        ('NO_COMPLETING_PARTY', [_relationship(['Director'])], ['Must have a minimum of one completing party.']),
        ('NO_DIRECTOR', [_relationship(['Completing Party'])], ['Must have a minimum of 1 Director.']),
        ('TWO_COMPLETING_PARTIES',
         [_relationship(['Completing Party', 'Director']), _relationship(['Completing Party'], 'Glenn', 'Quagmire')],
         ['Must have a maximum of one completing party.']),
        ('INVALID_ROLE',
         [_relationship(['Completing Party', 'Director']), _relationship(['Liquidator'], 'Glenn', 'Quagmire')],
         ['Invalid party role(s) provided: liquidator.']),
    ]
)
def test_continuation_in_relationships_roles(mocker, app, session, monkeypatch, test_name, relationships,
                                             expected_errors):
    """Assert the legacy role rules apply to relationships with the path rewritten."""
    _mock_external_checks(mocker, monkeypatch)
    filing = _get_continuation_in_relationships_template()
    filing['filing']['continuationIn']['relationships'] = relationships

    err = validate(None, filing)

    assert err.code == HTTPStatus.BAD_REQUEST
    assert [m['error'] for m in err.msg] == expected_errors
    assert all(m['path'] == f'{RELATIONSHIPS_PATH}/roles' for m in err.msg)


def test_continuation_in_both_party_shapes_rejected(mocker, app, session, monkeypatch):
    """Assert submitting parties and relationships together is rejected."""
    _mock_external_checks(mocker, monkeypatch)
    filing = _get_continuation_in_relationships_template()
    filing['filing']['continuationIn']['parties'] = copy.deepcopy(CONTINUATION_IN['parties'])

    err = validate(None, filing)

    assert err.code == HTTPStatus.BAD_REQUEST
    assert err.msg == [{'error': 'Provide either parties or relationships, not both.', 'path': RELATIONSHIPS_PATH}]


def test_continuation_in_relationships_not_approved(mocker, app, session, monkeypatch):
    """Assert relationships are accepted before approval, when the party rules do not run."""
    _mock_external_checks(mocker, monkeypatch)
    filing = _get_continuation_in_relationships_template(Business.LegalTypes.CCC_CONTINUE_IN.value)
    filing['filing']['continuationIn']['isApproved'] = False

    err = validate(None, filing)

    assert err is None


def test_continuation_in_relationships_appointment_date_required(mocker, app, session, monkeypatch):
    """Assert every relationship role needs an appointmentDate."""
    _mock_external_checks(mocker, monkeypatch)
    filing = _get_continuation_in_relationships_template()
    del filing['filing']['continuationIn']['relationships'][1]['roles'][0]['appointmentDate']

    err = validate(None, filing)

    assert err.code == HTTPStatus.BAD_REQUEST
    assert err.msg == [{'error': 'appointmentDate is required.', 'path': f'{RELATIONSHIPS_PATH}/1/roles/0/appointmentDate'}]


def test_continuation_in_relationships_name_rules(mocker, app, session, monkeypatch):
    """Assert the COLIN name length rule applies to relationships with the path rewritten."""
    _mock_external_checks(mocker, monkeypatch)
    filing = _get_continuation_in_relationships_template()
    filing['filing']['continuationIn']['relationships'][1]['entity']['givenName'] = 'G' * 21

    err = validate(None, filing)

    assert err.code == HTTPStatus.BAD_REQUEST
    assert err.msg == [{'error': 'Director first name cannot be longer than 20 characters', 'path': RELATIONSHIPS_PATH}]


def test_continuation_in_relationships_person_with_business_name(mocker, app, session, monkeypatch):
    """Assert a person relationship carrying a businessName is reported at the entity path."""
    _mock_external_checks(mocker, monkeypatch)
    filing = _get_continuation_in_relationships_template()
    filing['filing']['continuationIn']['relationships'][1]['entity']['businessName'] = 'ACME Ltd.'

    err = validate(None, filing)

    assert err.code == HTTPStatus.BAD_REQUEST
    assert {'error': 'Director businessName should not be set for a person relationship entity',
            'path': f'{RELATIONSHIPS_PATH}/1/entity/businessName'} in err.msg
    assert all(m['path'].startswith(RELATIONSHIPS_PATH) for m in err.msg)


def test_continuation_in_relationships_postal_code(mocker, app, session, monkeypatch):
    """Assert the party address rules apply to relationships with the path rewritten."""
    _mock_external_checks(mocker, monkeypatch)
    filing = _get_continuation_in_relationships_template()
    del filing['filing']['continuationIn']['relationships'][0]['deliveryAddress']['postalCode']

    err = validate(None, filing)

    assert err.code == HTTPStatus.BAD_REQUEST
    assert err.msg[0]['error'] == 'Postal code is required.'
    assert err.msg[0]['path'].startswith(f'{RELATIONSHIPS_PATH}/0/deliveryAddress')


def test_continuation_in_relationships_delivery_address_required_by_schema(mocker, app, session, monkeypatch):
    """Assert a relationship without a deliveryAddress is rejected by the schema."""
    _mock_external_checks(mocker, monkeypatch)
    filing = _get_continuation_in_relationships_template()
    del filing['filing']['continuationIn']['relationships'][1]['deliveryAddress']

    err = validate(None, filing)

    assert err.code == HTTPStatus.UNPROCESSABLE_ENTITY
