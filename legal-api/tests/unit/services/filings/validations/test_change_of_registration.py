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
"""Test suite to ensure Change of Registration is validated correctly."""
import copy
from datetime import datetime
from unittest.mock import patch
from http import HTTPStatus

from legal_api.errors import Error
from legal_api.services.permissions import PermissionService
import pytest
from registry_schemas.example_data import CHANGE_OF_REGISTRATION_TEMPLATE, REGISTRATION

from business_model.models import Address, Business, Party, PartyRole, User
from legal_api.services import NaicsService, NameXService, flags
from legal_api.services.authz import BASIC_USER, STAFF_ROLE
from legal_api.services.filings.validations.change_of_registration import validate

from tests.unit.services.filings.validations import create_party, create_party_address
from tests.unit.services.utils import jwt_request_context
from tests.unit.models import factory_business

pytestmark = pytest.mark.usefixtures("authorized_filing_validation_user")


now = datetime.now().strftime('%Y-%m-%d')

GP_CHANGE_OF_REGISTRATION = copy.deepcopy(CHANGE_OF_REGISTRATION_TEMPLATE)
GP_CHANGE_OF_REGISTRATION['filing']['changeOfRegistration']['parties'].append(REGISTRATION['parties'][1])

SP_CHANGE_OF_REGISTRATION = copy.deepcopy(CHANGE_OF_REGISTRATION_TEMPLATE)
SP_CHANGE_OF_REGISTRATION['filing']['business']['legalType'] = 'SP'
SP_CHANGE_OF_REGISTRATION['filing']['changeOfRegistration']['nameRequest']['legalType'] = 'SP'
SP_CHANGE_OF_REGISTRATION['filing']['changeOfRegistration']['parties'][0]['roles'] = [
    {
        'roleType': 'Completing Party',
        'appointmentDate': '2022-01-01'

    },
    {
        'roleType': 'Proprietor',
        'appointmentDate': '2022-01-01'

    }
]


DBA_CHANGE_OF_REGISTRATION = copy.deepcopy(CHANGE_OF_REGISTRATION_TEMPLATE)
DBA_CHANGE_OF_REGISTRATION['filing']['business']['legalType'] = 'SP'
DBA_CHANGE_OF_REGISTRATION['filing']['changeOfRegistration']['nameRequest']['legalType'] = 'SP'
DBA_CHANGE_OF_REGISTRATION['filing']['changeOfRegistration']['businessType'] = 'DBA'
DBA_CHANGE_OF_REGISTRATION['filing']['changeOfRegistration']['parties'][0]['roles'] = [
    {
        'roleType': 'Completing Party',
        'appointmentDate': '2022-01-01'
    },
    {
        'roleType': 'Proprietor',
        'appointmentDate': '2022-01-01'
    }
]

nr_response = {
    'state': 'APPROVED',
    'expirationDate': '',
    'legalType': 'GP',
    'names': [{
        'name': REGISTRATION['nameRequest']['legalName'],
        'state': 'APPROVED',
        'consumptionDate': ''
    }]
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


def test_gp_change_of_registration(session):
    """Assert that the general partnership change of registration is valid."""
    filing = copy.deepcopy(GP_CHANGE_OF_REGISTRATION)
    business = Business(identifier=filing['filing']['business']['identifier'],
                        legal_type=filing['filing']['business']['legalType'])

    with patch.object(NameXService, 'query_nr_number', return_value=MockResponse(nr_response)):
        with patch.object(NaicsService, 'find_by_code', return_value=naics_response):
            err = validate(business, filing)
    assert not err


def test_sp_change_of_registration(session):
    """Assert that the sole proprietor change of registration is valid."""
    nr_res = copy.deepcopy(nr_response)
    nr_res['legalType'] = 'SP'

    filing = copy.deepcopy(SP_CHANGE_OF_REGISTRATION)
    business = Business(identifier=filing['filing']['business']['identifier'],
                        legal_type=filing['filing']['business']['legalType'])

    with patch.object(NameXService, 'query_nr_number', return_value=MockResponse(nr_res)):
        with patch.object(NaicsService, 'find_by_code', return_value=naics_response):
            err = validate(business, filing)

    assert not err


def test_dba_change_of_registration(session):
    """Assert that the dba change of registration is valid."""
    nr_res = copy.deepcopy(nr_response)
    nr_res['legalType'] = 'SP'

    filing = copy.deepcopy(DBA_CHANGE_OF_REGISTRATION)
    business = Business(identifier=filing['filing']['business']['identifier'],
                        legal_type=filing['filing']['business']['legalType'])

    with patch.object(NameXService, 'query_nr_number', return_value=MockResponse(nr_res)):
        with patch.object(NaicsService, 'find_by_code', return_value=naics_response):
            err = validate(business, filing)

    assert not err


def test_invalid_nr_change_of_registration(session):
    """Assert that nr is invalid."""
    filing = copy.deepcopy(SP_CHANGE_OF_REGISTRATION)
    invalid_nr_response = {
        'state': 'INPROGRESS',
        'expirationDate': '',
        'names': [{
            'name': 'legal_name',
            'state': 'INPROGRESS',
            'consumptionDate': ''
        }]
    }

    business = Business(identifier=filing['filing']['business']['identifier'],
                        legal_type=filing['filing']['business']['legalType'])

    with patch.object(NameXService, 'query_nr_number', return_value=MockResponse(invalid_nr_response)):
        with patch.object(NaicsService, 'find_by_code', return_value=naics_response):
            err = validate(business, filing)

    assert err


@pytest.mark.parametrize(
    'test_name, filing, expected_msg',
    [
        ('sp_invalid_party', copy.deepcopy(SP_CHANGE_OF_REGISTRATION),
         '1 Proprietor and a Completing Party are required.'),
        ('dba_invalid_party', copy.deepcopy(DBA_CHANGE_OF_REGISTRATION),
         '1 Proprietor and a Completing Party are required.'),
        ('gp_invalid_party', copy.deepcopy(GP_CHANGE_OF_REGISTRATION),
         '2 Partners and a Completing Party are required.'),
    ]
)
def test_change_of_registration_parties_missing_role(session, test_name, filing, expected_msg):
    """Assert that change of registration party roles can be validated for missing roles."""
    filing['filing']['changeOfRegistration']['parties'][0]['roles'] = []

    business = Business(identifier=filing['filing']['business']['identifier'],
                        legal_type=filing['filing']['business']['legalType'])

    nr_res = copy.deepcopy(nr_response)
    nr_res['legalType'] = filing['filing']['changeOfRegistration']['nameRequest']['legalType']
    with patch.object(NameXService, 'query_nr_number', return_value=MockResponse(nr_res)):
        with patch.object(NaicsService, 'find_by_code', return_value=naics_response):
            err = validate(business, filing)

    assert err
    assert err.msg[0]['error'] == expected_msg

@pytest.mark.parametrize(
    'filing, legal_type, parties, expected_msg',
    [
        (
            copy.deepcopy(SP_CHANGE_OF_REGISTRATION),
            Business.LegalTypes.SOLE_PROP.value,
            [{'partyName': 'proprietor1', 'roles': ['Custodian']}],
            'Invalid party role(s) provided: custodian.'
        ),
        (
            copy.deepcopy(GP_CHANGE_OF_REGISTRATION),
            Business.LegalTypes.PARTNERSHIP.value,
            [
                {'partyName': 'partner1', 'roles': ['Partner']},
                {'partyName': 'partner2', 'roles': ['Liquidator']}
            ],
            'Invalid party role(s) provided: liquidator.'
        ),
    ]
)
def test_change_of_registration_parties_invalid_role(mocker, app, session, jwt, filing, legal_type, parties, expected_msg):
    """Assert that change of registration party roles can be validated for invalid roles."""
    mocker.patch('legal_api.utils.auth.jwt.validate_roles', return_value=False)  # Client

    business = Business(identifier=filing['filing']['business']['identifier'],
                        legal_type=filing['filing']['business']['legalType'])

    base_mailing_address = filing['filing']['changeOfRegistration']['parties'][0]['mailingAddress']
    base_delivery_address = filing['filing']['changeOfRegistration']['parties'][0]['deliveryAddress']

    filing['filing']['changeOfRegistration']['parties'] = []

    for index, party in enumerate(parties):
        mailing_addr = create_party_address(base_address=base_mailing_address)
        delivery_addr = create_party_address(base_address=base_delivery_address)
        p = create_party(party['roles'], index + 1, mailing_addr, delivery_addr)
        filing['filing']['changeOfRegistration']['parties'].append(p)

    nr_res = copy.deepcopy(nr_response)
    nr_res['legalType'] = filing['filing']['changeOfRegistration']['nameRequest']['legalType']
    with patch.object(NameXService, 'query_nr_number', return_value=MockResponse(nr_res)):
        with patch.object(NaicsService, 'find_by_code', return_value=naics_response):
            err = validate(business, filing)

    assert err is not None
    assert err.msg[0]['error'] == expected_msg
    assert '/filing/changeOfRegistration/parties/roles' in err.msg[0]['path']    


@pytest.mark.parametrize(
    'test_name, filing',
    [
        ('sp_invalid_business_address', copy.deepcopy(SP_CHANGE_OF_REGISTRATION)),
        ('dba_invalid_business_address', copy.deepcopy(DBA_CHANGE_OF_REGISTRATION)),
        ('gp_invalid_business_address', copy.deepcopy(GP_CHANGE_OF_REGISTRATION)),
    ]
)
def test_invalid_business_address(session, test_name, filing):
    """Assert that delivery business address is invalid."""
    filing['filing']['changeOfRegistration']['offices']['businessOffice']['deliveryAddress']['addressRegion'] = \
        'invalid'
    filing['filing']['changeOfRegistration']['offices']['businessOffice']['deliveryAddress']['addressCountry'] = \
        'invalid'

    business = Business(identifier=filing['filing']['business']['identifier'],
                        legal_type=filing['filing']['business']['legalType'])

    nr_res = copy.deepcopy(nr_response)
    nr_res['legalType'] = filing['filing']['changeOfRegistration']['nameRequest']['legalType']
    with patch.object(NameXService, 'query_nr_number', return_value=MockResponse(nr_res)):
        with patch.object(NaicsService, 'find_by_code', return_value=naics_response):
            err = validate(business, filing)

    assert err
    assert err.msg[0]['error'] == "Address Region must be 'BC'."
    assert err.msg[1]['error'] == "Address Country must be 'CA'."


@pytest.mark.parametrize(
    'test_status, file_number, effect_of_order, expected_code, expected_msg',
    [
        ('FAIL', None, 'planOfArrangement', HTTPStatus.UNPROCESSABLE_ENTITY, "'fileNumber' is a required property"),
        ('FAIL', '12345678901234567890', 'invalid', HTTPStatus.BAD_REQUEST, 'Invalid effectOfOrder.'),
        ('SUCCESS', '12345678901234567890', 'planOfArrangement', None, None)
    ]
)
def test_change_of_registration_court_orders(session, test_status, file_number, effect_of_order,
                                             expected_code, expected_msg):
    """Assert valid court order."""
    filing = copy.deepcopy(GP_CHANGE_OF_REGISTRATION)

    court_order = {'effectOfOrder': effect_of_order}
    if file_number:
        court_order['fileNumber'] = file_number
    filing['filing']['changeOfRegistration']['courtOrder'] = court_order

    business = Business(identifier=filing['filing']['business']['identifier'],
                        legal_type=filing['filing']['business']['legalType'])

    from legal_api.services.filings import validate as _validate

    with patch.object(NameXService, 'query_nr_number', return_value=MockResponse(nr_response)):
        with patch.object(NaicsService, 'find_by_code', return_value=naics_response):
            err = _validate(business, filing)

    # validate outcomes
    if test_status == 'FAIL':
        assert expected_code == err.code
        assert expected_msg == err.msg[0]['error']
    else:
        assert not err

@patch.object(flags, 'is_on', return_value=True)
@patch('legal_api.services.filings.validations.change_of_registration.find_updated_keys_for_firms')
@patch('legal_api.services.filings.validations.common_validations.is_officer_proprietor_replace_valid')
def test_change_of_registration_permission_checks(mock_is_officer_replace, mock_find_keys, mock_flags, session):
    """Assert that permission checks are called during change of registration validation."""
    filing = copy.deepcopy(SP_CHANGE_OF_REGISTRATION)
    business = Business(identifier=filing['filing']['business']['identifier'],
                        legal_type=filing['filing']['business']['legalType'])
    nr_res = copy.deepcopy(nr_response)
    nr_res['legalType'] = 'SP'
    mock_is_officer_replace.return_value = False
    mock_find_keys.return_value = [{
        'is_dba': True,
        'name_changed': False,
        'address_changed': False,
        'delivery_address_changed': False,
        'email_changed': True
    }]
    error = Error(HTTPStatus.FORBIDDEN, [{'message': 'Permission Denied - You do not have permissions edit DBA in this filing.'}])
    with patch.object(NameXService, 'query_nr_number', return_value=MockResponse(nr_res)):
        with patch.object(NaicsService, 'find_by_code', return_value=naics_response):
            with patch.object(PermissionService, 'check_user_permission', return_value=error):
                err = validate(business, filing)
    assert err
    assert err.code == HTTPStatus.FORBIDDEN
    assert 'DBA' in err.msg[0]['message']


def _seed_sole_prop(identifier: str, dba: bool) -> Business:
    """Create a sole proprietorship whose current proprietor is an organization (DBA) or a person."""
    business = factory_business(identifier=identifier, entity_type=Business.LegalTypes.SOLE_PROP.value)
    if dba:
        party = Party(party_type=Party.PartyTypes.ORGANIZATION.value, organization_name='1200334 B.C. LTD.',
                      identifier='BC1200334', email='joe@email.com')
    else:
        party = Party(party_type=Party.PartyTypes.PERSON.value, first_name='Joe', middle_initial='P',
                      last_name='Swanson', email='joe@email.com')
    # same addresses as the CHANGE_OF_REGISTRATION_TEMPLATE party so an untouched payload reads as unchanged
    party.mailing_address = Address(street='mailing_address - address line one', city='mailing_address city',
                                    region='BC', postal_code='H0H0H0', country='CA', street_additional='',
                                    address_type=Address.MAILING)
    party.delivery_address = Address(street='delivery_address - address line one', city='delivery_address city',
                                     region='BC', postal_code='H0H0H0', country='CA', street_additional='',
                                     address_type=Address.DELIVERY)
    party.save()
    business.party_roles.append(PartyRole(role=PartyRole.RoleTypes.PROPRIETOR.value,
                                          appointment_date=datetime(2022, 1, 1),
                                          party_id=party.id))
    business.save()
    return business


@pytest.mark.parametrize(
    'test_name, dba, roles, officer_changes, expect_forbidden', [
        # an API client can omit officer.id (schema only requires partyType): the DBA proprietor must still be
        # compared against the business, otherwise a BCSC user edits/replaces it where the UI never allows it
        ('dba_idless_name_change', True, [BASIC_USER], {'organizationName': '120036 B.C. LTD.'}, True),
        ('dba_idless_replace_by_identifier', True, [BASIC_USER], {'identifier': 'BC1200335'}, True),
        ('dba_idless_email_change', True, [BASIC_USER], {'email': 'new@email.com'}, True),
        ('dba_unknown_id_name_change', True, [BASIC_USER], {'id': 999999, 'organizationName': 'OTHER LTD.'}, True),
        ('dba_idless_unchanged', True, [BASIC_USER], {}, False),
        ('dba_staff_name_change', True, [STAFF_ROLE], {'organizationName': '120036 B.C. LTD.'}, False),
        ('person_idless_name_change', False, [BASIC_USER], {'lastName': 'Griffin'}, False),
    ]
)
@patch.object(flags, 'is_on', return_value=True)
def test_change_of_registration_dba_proprietor_permission(mock_flags, app, session, jwt, test_name, dba, roles,
                                                          officer_changes, expect_forbidden):
    """Assert a DBA proprietor change needs FIRM_EDITABLE_DBA even when the payload party has no usable id."""
    identifier = 'FM1234567'
    business = _seed_sole_prop(identifier, dba)

    filing = copy.deepcopy(DBA_CHANGE_OF_REGISTRATION if dba else SP_CHANGE_OF_REGISTRATION)
    filing['filing']['business']['identifier'] = identifier
    # the template carries a court order, which a client user is not permitted to add
    filing['filing']['changeOfRegistration'].pop('courtOrder', None)
    parties = filing['filing']['changeOfRegistration']['parties']
    # completing party stays a person (matches the logged in client user); the proprietor is its own party
    parties[0]['roles'] = [{'roleType': 'Completing Party', 'appointmentDate': '2022-01-01'}]
    proprietor = copy.deepcopy(parties[0])
    proprietor['roles'] = [{'roleType': 'Proprietor', 'appointmentDate': '2022-01-01'}]
    if dba:
        proprietor['officer'] = {'partyType': 'organization', 'organizationName': '1200334 B.C. LTD.',
                                 'identifier': 'BC1200334', 'email': 'joe@email.com'}
    else:
        proprietor['officer'].pop('id')
    proprietor['officer'].update(officer_changes)
    parties.append(proprietor)

    nr_res = copy.deepcopy(nr_response)
    nr_res['legalType'] = 'SP'
    login_source = 'IDIR' if STAFF_ROLE in roles else 'BCSC'
    user = User(username='dba-test-user', firstname='Joe', middlename='P', lastname='Swanson',
                sub='sub', iss='iss', idp_userid='123', login_source=login_source)
    user.save()
    extra_claims = {'firstname': 'Joe P', 'lastname': 'Swanson'}

    permission_error = Error(
        HTTPStatus.FORBIDDEN,
        [{'message': 'Permission Denied - You do not have permissions edit DBA in this filing.'}]
    ) if expect_forbidden else None
    with patch.object(NameXService, 'query_nr_number', return_value=MockResponse(nr_res)):
        with patch.object(NaicsService, 'find_by_code', return_value=naics_response):
            with patch.object(PermissionService, 'check_user_permission', return_value=permission_error):
                with jwt_request_context(app, jwt, roles, login_source=login_source, extra_claims=extra_claims):
                    err = validate(business, filing)

    if expect_forbidden:
        assert err
        assert err.code == HTTPStatus.FORBIDDEN
        assert 'DBA' in err.msg[0]['message']
    else:
        assert err is None, err.msg


@pytest.mark.parametrize(
    'test_name, roles, user_name, expected_error', [
        ('client_name_matches', [BASIC_USER], ('Joe', 'P', 'Swanson'), None),
        ('client_name_mismatch', [BASIC_USER], ('Different', None, 'Person'),
         'Completing party name must match the name of the logged in user.'),
        ('staff_skipped', [STAFF_ROLE], ('Different', None, 'Person'), None),
    ]
)
def test_change_of_registration_completing_party_name(app, session, jwt, test_name, roles, user_name, expected_error):
    """Assert the completing party name is validated against the user record for client filings."""
    filing = copy.deepcopy(GP_CHANGE_OF_REGISTRATION)
    business = Business(identifier=filing['filing']['business']['identifier'],
                        legal_type=filing['filing']['business']['legalType'])

    firstname, middlename, lastname = user_name
    login_source = 'IDIR' if STAFF_ROLE in roles else 'BCSC'
    user = User(username='cp-test-user', firstname=firstname, middlename=middlename, lastname=lastname,
                sub='sub', iss='iss', idp_userid='123', login_source=login_source)
    user.save()

    # the token carries the same name as the user record (BCSC bundles the middle name into firstname)
    extra_claims = {'firstname': ' '.join(filter(None, [firstname, middlename])), 'lastname': lastname}

    with patch.object(NameXService, 'query_nr_number', return_value=MockResponse(nr_response)):
        with patch.object(NaicsService, 'find_by_code', return_value=naics_response):
            with jwt_request_context(app, jwt, roles, login_source=login_source, extra_claims=extra_claims):
                err = validate(business, filing)

    if expected_error:
        assert err is not None
        assert any(msg['error'] == expected_error for msg in err.msg)
    else:
        assert err is None or all(
            msg['error'] != 'Completing party name must match the name of the logged in user.'
            for msg in err.msg
        )


def test_change_of_registration_completing_party_name_syncs_stale_user_record(app, session, jwt):
    """Assert a stale User row is refreshed from the JWT before the completing party name is compared.

    Regression test: the User row used to be populated once from the first login's JWT and never
    refreshed, so a name change at the IDP (eg. BCSC) left the stored name stale. The filing's
    completing party is pre-populated from the *current* login, so comparing it against the stale
    row incorrectly rejected the filing.
    """
    filing = copy.deepcopy(GP_CHANGE_OF_REGISTRATION)
    filing['filing']['changeOfRegistration']['parties'][0]['officer']['firstName'] = 'JOE'
    filing['filing']['changeOfRegistration']['parties'][0]['officer']['middleName'] = ''
    filing['filing']['changeOfRegistration']['parties'][0]['officer']['lastName'] = 'SWANSON'
    business = Business(identifier=filing['filing']['business']['identifier'],
                        legal_type=filing['filing']['business']['legalType'])

    # stale row from an earlier login, before the user's name changed at the IDP
    user = User(username='cp-test-user', firstname='JOE P', lastname='SWANSON',
                sub='sub', iss='iss', idp_userid='123', login_source='BCSC')
    user.save()

    # current login: the IDP now reports the user's updated name
    extra_claims = {'firstname': 'JOE', 'lastname': 'SWANSON'}

    with patch.object(NameXService, 'query_nr_number', return_value=MockResponse(nr_response)):
        with patch.object(NaicsService, 'find_by_code', return_value=naics_response):
            with jwt_request_context(app, jwt, [BASIC_USER], login_source='BCSC', extra_claims=extra_claims):
                err = validate(business, filing)

    assert err is None or all(
        msg['error'] != 'Completing party name must match the name of the logged in user.'
        for msg in err.msg
    )

    synced_user = User.query.filter_by(idp_userid='123').one_or_none()
    assert synced_user.firstname == 'JOE'
