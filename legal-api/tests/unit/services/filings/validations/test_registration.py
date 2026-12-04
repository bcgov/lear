# Copyright © 2022 Province of British Columbia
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
"""Test suite to ensure Registration is validated correctly."""
import copy
from datetime import datetime, timedelta
from unittest.mock import patch
from http import HTTPStatus

import pytest
from dateutil.relativedelta import relativedelta

from business_common.utils.legislation_datetime import LegislationDatetime
from business_model.models import Business, User
from legal_api.services import NaicsService, NameXService, flags 
from legal_api.services.filings.validations.validation import validate
from legal_api.services.authz import BASIC_USER, SBC_STAFF_ROLE, STAFF_ROLE
from registry_schemas.example_data import FILING_HEADER, REGISTRATION

from tests.unit.services.filings.validations import create_party, create_party_address
from tests.unit.services.utils import jwt_request_context

pytestmark = pytest.mark.usefixtures("authorized_filing_validation_user")

now = datetime.now().strftime('%Y-%m-%d')

GP_REGISTRATION = copy.deepcopy(FILING_HEADER)
GP_REGISTRATION['filing']['header']['name'] = 'registration'
GP_REGISTRATION['filing']['business']['legalType'] = 'GP'
GP_REGISTRATION['filing']['registration'] = copy.deepcopy(REGISTRATION)
GP_REGISTRATION['filing']['registration']['startDate'] = now

SP_REGISTRATION = copy.deepcopy(FILING_HEADER)
SP_REGISTRATION['filing']['header']['name'] = 'registration'
SP_REGISTRATION['filing']['business']['legalType'] = 'SP'
SP_REGISTRATION['filing']['registration'] = copy.deepcopy(REGISTRATION)
SP_REGISTRATION['filing']['registration']['startDate'] = now
SP_REGISTRATION['filing']['registration']['nameRequest']['legalType'] = 'SP'
SP_REGISTRATION['filing']['registration']['businessType'] = 'SP'
SP_REGISTRATION['filing']['registration']['parties'][0]['roles'] = [
    {
        'roleType': 'Completing Party',
        'appointmentDate': '2022-01-01'

    },
    {
        'roleType': 'Proprietor',
        'appointmentDate': '2022-01-01'

    }
]
del SP_REGISTRATION['filing']['registration']['parties'][1]


DBA_REGISTRATION = copy.deepcopy(FILING_HEADER)
DBA_REGISTRATION['filing']['header']['name'] = 'registration'
DBA_REGISTRATION['filing']['business']['legalType'] = 'SP'
DBA_REGISTRATION['filing']['registration'] = copy.deepcopy(REGISTRATION)
DBA_REGISTRATION['filing']['registration']['startDate'] = now
DBA_REGISTRATION['filing']['registration']['nameRequest']['legalType'] = 'SP'
DBA_REGISTRATION['filing']['registration']['businessType'] = 'DBA'
DBA_REGISTRATION['filing']['registration']['parties'][0]['roles'] = [
    {
        'roleType': 'Completing Party',
        'appointmentDate': '2022-01-01'
    }
]
DBA_REGISTRATION['filing']['registration']['parties'][1] = {
    'officer': {
        'id': 2,
        'organizationName': 'Xyz Inc.',
        'identifier': 'BC1234567',
        'taxId': '123456789',
        'email': 'peter@email.com',
        'partyType': 'organization'
    },
    'mailingAddress': {
        'streetAddress': 'mailing_address - address line one',
        'streetAddressAdditional': '',
        'addressCity': 'mailing_address city',
        'addressCountry': 'CA',
        'postalCode': 'H0H0H0',
        'addressRegion': 'BC'
    },
    'roles': [
        {
            'roleType': 'Proprietor',
            'appointmentDate': '2022-01-01'
        }
    ]
}

naics_response = {
    'code': REGISTRATION['business']['naics']['naicsCode'],
    'classTitle': REGISTRATION['business']['naics']['naicsDescription']
}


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
            'name': REGISTRATION['nameRequest']['legalName'],
            'state': 'APPROVED',
            'consumptionDate': ''
        }]
    })


def test_gp_registration(app, session, jwt):
    """Assert that the general partnership registration is valid."""
    with patch.object(NameXService, 'query_nr_number', return_value=_mock_nr_response('GP')):
        with patch.object(NaicsService, 'find_by_code', return_value=naics_response):
            with jwt_request_context(app, jwt, [BASIC_USER]):
                err = validate(None, GP_REGISTRATION)

    assert not err


def test_sp_registration(app, session, jwt):
    """Assert that the general partnership registration is valid."""
    with patch.object(NameXService, 'query_nr_number', return_value=_mock_nr_response('SP')):
        with patch.object(NaicsService, 'find_by_code', return_value=naics_response):
            with jwt_request_context(app, jwt, [BASIC_USER]):
                err = validate(None, SP_REGISTRATION)

    assert not err


def test_dba_registration(mocker, app, session, jwt):
    """Assert that the general partnership registration is valid."""
    mocker.patch('legal_api.services.namex.AccountService.get_contacts', return_value={'contacts': [{'email': 'test@example.com'}]})
    with patch.object(NameXService, 'query_nr_number', return_value=_mock_nr_response('SP')):
        with patch.object(NaicsService, 'find_by_code', return_value=naics_response):
            with patch.object(flags, 'is_on', return_value=True):
                with patch('legal_api.services.filings.validations.common_validations.Business.find_by_identifier', return_value=None):
                    with patch('legal_api.services.filings.validations.common_validations.colin.query_business') as mock_colin:
                        mock_colin.return_value = (None, HTTPStatus.NOT_FOUND)
                        with patch('legal_api.services.filings.validations.common_validations.PermissionService.check_user_permission', return_value=None):
                            with jwt_request_context(app, jwt, [BASIC_USER]):
                                err = validate(None, DBA_REGISTRATION)

    assert not err


def test_invalid_nr_registration(app, session, jwt):
    """Assert that nr is invalid."""
    filing = copy.deepcopy(SP_REGISTRATION)
    invalid_nr_response = {
        'state': 'INPROGRESS',
        'expirationDate': '',
        'names': [{
            'name': 'legal_name',
            'state': 'INPROGRESS',
            'consumptionDate': ''
        }]
    }
    with patch.object(NameXService, 'query_nr_number', return_value=MockResponse(invalid_nr_response)):
        with patch.object(NaicsService, 'find_by_code', return_value=naics_response):
            with jwt_request_context(app, jwt, [BASIC_USER]):
                err = validate(None, filing)

    assert err
    assert err.msg[0]['error'] == 'Name Request is not approved.'


def test_business_type_required(app, session, jwt):
    """Assert that business type is required."""
    filing = copy.deepcopy(SP_REGISTRATION)
    del filing['filing']['registration']['businessType']

    legal_type = filing['filing']['registration']['nameRequest']['legalType']
    with patch.object(NameXService, 'query_nr_number', return_value=_mock_nr_response(legal_type)):
        with patch.object(NaicsService, 'find_by_code', return_value=naics_response):
            with jwt_request_context(app, jwt, [BASIC_USER]):
                err = validate(None, filing)

    assert err
    assert err.msg[0]['error'] == 'Business Type is required.'


@pytest.mark.parametrize(
    'test_name, tax_id, expected',
    [
        ('invalid_taxId', '123456789BC0001', 'Can only provide BN9 for SP/GP registration.'),
        ('valid_taxId', '123456789', None)
    ]
)
def test_validate_tax_id(app, session, jwt, test_name, tax_id, expected):
    """Assert that taxId is validated."""
    filing = copy.deepcopy(SP_REGISTRATION)
    filing['filing']['registration']['business']['taxId'] = tax_id

    legal_type = filing['filing']['registration']['nameRequest']['legalType']
    with patch.object(NameXService, 'query_nr_number', return_value=_mock_nr_response(legal_type)):
        with patch.object(NaicsService, 'find_by_code', return_value=naics_response):
            with jwt_request_context(app, jwt, [BASIC_USER]):
                err = validate(None, filing)

    if expected:
        assert err
        assert err.msg[0]['error'] == expected
    else:
        assert err is None


def test_naics_invalid(app, session, jwt):
    """Assert that naics is invalid."""
    filing = copy.deepcopy(SP_REGISTRATION)
    legal_type = filing['filing']['registration']['nameRequest']['legalType']
    with patch.object(NameXService, 'query_nr_number', return_value=_mock_nr_response(legal_type)):
        with patch.object(NaicsService, 'find_by_code', return_value={}):
            with jwt_request_context(app, jwt, [BASIC_USER]):
                err = validate(None, filing)

    assert err
    assert err.msg[0]['error'] == 'Invalid naics code or description.'


@pytest.mark.parametrize(
    'test_name, filing, expected_msg',
    [
        ('sp_invalid_party', copy.deepcopy(SP_REGISTRATION), '1 Proprietor and a Completing Party are required.'),
        ('dba_invalid_party', copy.deepcopy(DBA_REGISTRATION), '1 Proprietor and a Completing Party are required.'),
        ('gp_invalid_party', copy.deepcopy(GP_REGISTRATION), '2 Partners and a Completing Party are required.'),
    ]
)
def test_registration_parties_missing_role(app, session, jwt, test_name, filing, expected_msg):
    """Assert that registration party roles can be validated for missing roles."""
    filing['filing']['registration']['parties'] = []

    legal_type = filing['filing']['registration']['nameRequest']['legalType']
    with patch.object(NameXService, 'query_nr_number', return_value=_mock_nr_response(legal_type)):
        with patch.object(NaicsService, 'find_by_code', return_value=naics_response):
            with jwt_request_context(app, jwt, [BASIC_USER]):
                err = validate(None, filing)

    assert err
    assert err.msg[0]['error'] == expected_msg

@pytest.mark.parametrize(
    'filing, legal_type, parties, expected_msg',
    [
        (
            copy.deepcopy(SP_REGISTRATION),
            Business.LegalTypes.SOLE_PROP.value,
            [{'partyName': 'proprietor1', 'roles': ['Custodian']}],
            'Invalid party role(s) provided: custodian.'
        ),
        (
            copy.deepcopy(GP_REGISTRATION),
            Business.LegalTypes.PARTNERSHIP.value,
            [
                {'partyName': 'partner1', 'roles': ['Partner']},
                {'partyName': 'partner2', 'roles': ['Liquidator']}
            ],
            'Invalid party role(s) provided: liquidator.'
        ),
        (
            copy.deepcopy(SP_REGISTRATION),
            Business.LegalTypes.SOLE_PROP.value,
            [{'partyName': 'sp_party', 'roles': ['Completing Party', 'Partner', 'Proprietor']}],
            'Partner is not valid for a Sole Proprietorship.'
        ),
        (
            copy.deepcopy(GP_REGISTRATION),
            Business.LegalTypes.PARTNERSHIP.value,
            [
                {'partyName': 'gp1_party', 'roles': ['Completing Party', 'Partner', 'Proprietor']},
                {'partyName': 'gp2_party', 'roles': ['Partner']} 
                ],
            'Proprietor is not valid for a General Partnership.'
        ),
    ]
)
def test_registration_parties_invalid_role(app, session, jwt, filing, legal_type, parties, expected_msg):
    """Assert that registration party roles can be validated for invalid roles."""
    base_mailing_address = filing['filing']['registration']['parties'][0]['mailingAddress']
    base_delivery_address = filing['filing']['registration']['parties'][0]['deliveryAddress']

    filing['filing']['registration']['parties'] = []

    for index, party in enumerate(parties):
        mailing_addr = create_party_address(base_address=base_mailing_address)
        delivery_addr = create_party_address(base_address=base_delivery_address)
        p = create_party(party['roles'], index + 1, mailing_addr, delivery_addr)
        filing['filing']['registration']['parties'].append(p)

    with patch.object(NameXService, 'query_nr_number', return_value=_mock_nr_response(legal_type)):
        with patch.object(NaicsService, 'find_by_code', return_value=naics_response):
            with jwt_request_context(app, jwt, [BASIC_USER]):
                err = validate(None, filing)

    assert err is not None
    assert err.msg[0]['error'] == expected_msg

@pytest.mark.parametrize(
    'test_name, filing',
    [
        ('sp_invalid_business_address', copy.deepcopy(SP_REGISTRATION)),
        ('dba_invalid_business_address', copy.deepcopy(DBA_REGISTRATION)),
        ('gp_invalid_business_address', copy.deepcopy(GP_REGISTRATION)),
    ]
)
def test_invalid_business_address(app, session, jwt, test_name, filing):
    """Assert that delivery business address is invalid."""
    filing['filing']['registration']['offices']['businessOffice']['deliveryAddress']['addressRegion'] = 'AB'
    filing['filing']['registration']['offices']['businessOffice']['deliveryAddress']['addressCountry'] = 'US'

    legal_type = filing['filing']['registration']['nameRequest']['legalType']
    with patch.object(NameXService, 'query_nr_number', return_value=_mock_nr_response(legal_type)):
        with patch.object(NaicsService, 'find_by_code', return_value=naics_response):
            with patch('legal_api.services.filings.validations.common_validations.Business.find_by_identifier', return_value=None):
                with patch('legal_api.services.filings.validations.common_validations.colin.query_business') as mock_colin:
                    mock_colin.return_value = (None, HTTPStatus.NOT_FOUND)
                    with patch('legal_api.services.filings.validations.common_validations.PermissionService.check_user_permission', return_value=None):
                        with jwt_request_context(app, jwt, [BASIC_USER]):
                            err = validate(None, filing)

    assert err
    assert err.msg[0]['error'] == "Address Region must be 'BC'."
    assert err.msg[1]['error'] == "Address Country must be 'CA'."


@pytest.mark.parametrize(
    'test_name, username, roles, delta_date, is_valid',
    [
        ('staff_today', 'staff', [STAFF_ROLE], None, True),
        ('staff_greater', 'staff', [STAFF_ROLE], timedelta(days=90), True),
        ('staff_invalid_greater', 'staff', [STAFF_ROLE], timedelta(days=91), False),
        ('staff_lesser', 'staff', [STAFF_ROLE], relativedelta(years=-20), True),
        ('general_user_today', 'general', [BASIC_USER], None, True),
        ('general_user_greater', 'general', [BASIC_USER], timedelta(days=90), True),
        ('general_user_invalid_greater', 'general', [BASIC_USER], timedelta(days=91), False),
        ('general_user_lesser', 'general', [BASIC_USER], relativedelta(years=-10), True),
        ('general_user_lesser_over_limit_with_permission', 'general', [BASIC_USER],
         relativedelta(years=-10, days=-1), True)
    ]
)
def test_validate_start_date(app, session, jwt, test_name, username, roles, delta_date, is_valid):
    """Assert that start date is validated."""
    start_date = LegislationDatetime.now()
    if delta_date:
        start_date = start_date + delta_date

    filing = copy.deepcopy(SP_REGISTRATION)
    filing['filing']['registration']['startDate'] = start_date.strftime('%Y-%m-%d')

    legal_type = filing['filing']['registration']['nameRequest']['legalType']
    with patch.object(NameXService, 'query_nr_number', return_value=_mock_nr_response(legal_type)):
        with patch.object(NaicsService, 'find_by_code', return_value=naics_response):
            with jwt_request_context(app, jwt, roles):
                err = validate(None, filing)

    if is_valid:
        assert not err
    else:
        assert err


@pytest.mark.parametrize(
    'test_status, file_number, effect_of_order, expected_code, expected_msg',
    [
        ('FAIL', '12345678901234567890', 'invalid', HTTPStatus.BAD_REQUEST, 'Invalid effectOfOrder.'),
        ('SUCCESS', '12345678901234567890', 'planOfArrangement', None, None)
    ]
)
def test_registration_court_orders(app, session, jwt, test_status, file_number, effect_of_order, expected_code, expected_msg):
    """Assert valid court orders."""
    filing = copy.deepcopy(GP_REGISTRATION)

    court_order = {'effectOfOrder': effect_of_order}
    if file_number:
        court_order['fileNumber'] = file_number
    filing['filing']['registration']['courtOrder'] = court_order

    legal_type = filing['filing']['registration']['nameRequest']['legalType']
    with patch.object(NameXService, 'query_nr_number', return_value=_mock_nr_response(legal_type)):
        with patch.object(NaicsService, 'find_by_code', return_value=naics_response):
            with jwt_request_context(app, jwt, [BASIC_USER]):
                err = validate(None, filing)

    # validate outcomes
    if test_status == 'FAIL':
        assert expected_code == err.code
        assert expected_msg == err.msg[0]['error']
    else:
        assert not err


def test_registration_completing_party_email_permission_option(mocker, app, session):
    """Test registration does not require permission to change the completing party email."""
    account_id = '123456'
    filing = copy.deepcopy(SP_REGISTRATION)

    mocker.patch('legal_api.services.filings.validations.validation.validate_staff_payment', return_value=False)
    mocker.patch('legal_api.services.filings.validations.registration.validate_name_request', return_value=[])
    mocker.patch('legal_api.services.filings.validations.registration.validate_tax_id', return_value=[])
    mocker.patch('legal_api.services.filings.validations.registration.validate_naics', return_value=[])
    mocker.patch('legal_api.services.filings.validations.registration.validate_business_type', return_value=[])
    mocker.patch('legal_api.services.filings.validations.registration.validate_party', return_value=[])
    mocker.patch('legal_api.services.filings.validations.registration.validate_parties_addresses', return_value=[])
    mocker.patch('legal_api.services.filings.validations.registration.validate_start_date', return_value=[])
    mocker.patch('legal_api.services.filings.validations.registration.validate_offices', return_value=[])
    mocker.patch('legal_api.services.filings.validations.registration.validate_offices_addresses', return_value=[])
    mocker.patch('legal_api.services.filings.validations.registration.validate_registration_court_order', return_value=[])

    mocker.patch.object(flags, 'is_on', return_value=True)
    mock_validate_permission = mocker.patch(
        'legal_api.services.filings.validations.registration.validate_permission_and_completing_party',
        return_value=None
    )

    with app.test_request_context(headers={'account-id': account_id}):
        err = validate(None, filing, account_id)

    mock_validate_permission.assert_called_once()
    call_args = mock_validate_permission.call_args

    assert call_args[0][0] is None
    assert call_args[0][1] == filing
    assert call_args[0][2] == 'registration'

    check_options = call_args[0][4]
    assert check_options.get('check_name') is False
    assert check_options.get('check_email') is False
    assert check_options.get('check_address') is False
    assert check_options.get('check_document_email') is False

    assert err is None


def test_registration_completing_party_validation(app, session, jwt):
    """Assert that a changed completing party email does not require edit permission."""
    filing = copy.deepcopy(SP_REGISTRATION)

    completing_party_result = {
        "error": [],
        "email_changed": True,
        "name_changed": False,
        "address_changed": False
    }

    with patch.object(flags, 'is_on', return_value=True):
        with patch.object(NameXService, 'query_nr_number', return_value=_mock_nr_response('SP')):
            with patch.object(NaicsService, 'find_by_code', return_value=naics_response):
                with patch(
                    'legal_api.services.filings.validations.common_validations.validate_completing_party',
                    return_value=completing_party_result
                ) as mock_validate_completing_party:
                    with patch(
                        'legal_api.services.filings.validations.common_validations.check_completing_party_permission',
                        return_value=object()
                    ):
                        with jwt_request_context(app, jwt, [BASIC_USER]):
                            err = validate(None, filing)

    permission_errors = [
        msg for msg in (err.msg if err else [])
        if 'Permission Denied' in msg.get('error', '')
    ]

    assert not permission_errors
                

MISMATCH_ERROR = 'Completing party name must match the name of the logged in user.'


@pytest.mark.parametrize(
    'test_name, roles, login_source, user_name, token_name, expected_error', [
        ('client_name_matches', [BASIC_USER], 'BCSC', ('Joe', 'P', 'Swanson'), None, None),
        ('client_long_name_matches', [BASIC_USER], 'BCSC',
         ('Josephakis Vasilliadopolous Constantinople', None, 'Swanson'),
         ('Josephakis Vasilliadopolous Constantinople', 'Swanson'), None),
        ('client_name_mismatch', [BASIC_USER], 'BCSC', ('Different', None, 'Person'), ('Different', 'Person'),
         MISMATCH_ERROR),
        ('client_first_filing_user_created_from_token', [BASIC_USER], 'BCSC', None, ('Joe P', 'Swanson'), None),
        ('client_first_filing_token_name_mismatch', [BASIC_USER], 'BCSC', None, ('Different', 'Person'),
         MISMATCH_ERROR),
        ('client_user_record_no_name_skipped', [BASIC_USER], 'BCSC', (None, None, None), None, None),
        ('bceid_display_name_skipped', [BASIC_USER], 'BCEID', ('Nevneet Grewal', None, None), None, None),
        ('staff_skipped', [STAFF_ROLE], 'IDIR', ('Different', None, 'Person'), None, None),
        ('sbc_staff_skipped', [SBC_STAFF_ROLE], 'IDIR', ('Different', None, 'Person'), None, None),
        ('api_gw_skipped', [BASIC_USER], 'API_GW', ('Different', None, 'Person'), None, None),
    ]
)
def test_validate_completing_party_name(app, session, jwt, test_name, roles, login_source, user_name, token_name,
                                        expected_error):
    """Assert the completing party name is validated against the user record for client filings."""
    filing = copy.deepcopy(GP_REGISTRATION)
    if test_name == 'client_long_name_matches':
        filing['filing']['registration']['parties'][0]['officer']['firstName'] = \
            'Josephakis Vasilliadopolous Constantinople'
        filing['filing']['registration']['parties'][0]['officer']['middleName'] = ''

    if user_name:
        firstname, middlename, lastname = user_name
        user = User(username='cp-test-user', firstname=firstname, middlename=middlename, lastname=lastname,
                    sub='sub', iss='iss', idp_userid='123', login_source=login_source)
        user.save()

    extra_claims = {'firstname': token_name[0], 'lastname': token_name[1]} if token_name else None

    naics_response = {
        'code': REGISTRATION['business']['naics']['naicsCode'],
        'classTitle': REGISTRATION['business']['naics']['naicsDescription']
    }
    with patch.object(NameXService, 'query_nr_number', return_value=_mock_nr_response('GP')):
        with patch.object(NaicsService, 'find_by_code', return_value=naics_response):
            with jwt_request_context(app, jwt, roles, login_source=login_source, extra_claims=extra_claims):
                err = validate(None, filing)

    if token_name:
        # a first time filer has no user record yet; one is created from the JWT during validation
        assert User.query.filter_by(idp_userid='123').one_or_none() is not None

    if expected_error:
        assert err is not None
        assert any(msg['error'] == expected_error for msg in err.msg)
    else:
        assert err is None or all(msg['error'] != MISMATCH_ERROR for msg in err.msg)


def test_validate_completing_party_name_syncs_stale_user_record(app, session, jwt):
    """Assert a stale User row is refreshed from the JWT before the completing party name is compared.

    Regression test: the User row used to be populated once from the first login's JWT and never
    refreshed, so a name change at the IDP (eg. BCSC) left the stored name stale. The filing's
    completing party is pre-populated from the *current* login, so comparing it against the stale
    row incorrectly rejected the filing.
    """
    filing = copy.deepcopy(GP_REGISTRATION)
    filing['filing']['registration']['parties'][0]['officer']['firstName'] = 'JOE'
    filing['filing']['registration']['parties'][0]['officer']['middleName'] = ''
    filing['filing']['registration']['parties'][0]['officer']['lastName'] = 'SWANSON'

    # stale row from an earlier login, before the user's name changed at the IDP
    user = User(username='cp-test-user', firstname='JOE P', lastname='SWANSON',
                sub='sub', iss='iss', idp_userid='123', login_source='BCSC')
    user.save()

    # current login: the IDP now reports the user's updated name
    extra_claims = {'firstname': 'JOE', 'lastname': 'SWANSON'}

    naics_response = {
        'code': REGISTRATION['business']['naics']['naicsCode'],
        'classTitle': REGISTRATION['business']['naics']['naicsDescription']
    }
    with patch.object(NameXService, 'query_nr_number', return_value=_mock_nr_response('GP')):
        with patch.object(NaicsService, 'find_by_code', return_value=naics_response):
            with jwt_request_context(app, jwt, [BASIC_USER], login_source='BCSC', extra_claims=extra_claims):
                err = validate(None, filing)

    assert err is None or all(msg['error'] != MISMATCH_ERROR for msg in err.msg)

    synced_user = User.query.filter_by(idp_userid='123').one_or_none()
    assert synced_user.firstname == 'JOE'
