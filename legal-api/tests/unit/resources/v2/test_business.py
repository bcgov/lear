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

"""Tests to assure the business end-point.

Test-Suite to ensure that the /businesses endpoint is working as expected.
"""
import copy
from datetime import UTC
from http import HTTPStatus
from unittest.mock import patch

import pytest

import registry_schemas
from business_common.utils.datetime import datetime
from requests import exceptions

from business_model.models import Amalgamation, Batch, Business, Filing, RegistrationBootstrap
from legal_api.services.authz import (
    ACCOUNT_IDENTITY,
    COLIN_SVC_ROLE,
    CONTACT_CENTRE_STAFF_ROLE,
    MAXIMUS_STAFF_ROLE,
    PUBLIC_USER,
    SBC_FINANCE_STAFF_ROLE,
    SBC_STAFF_ROLE,
    STAFF_ROLE,
    SYSTEM_ROLE,
)
from legal_api.services import flags
from legal_api.services.cache import cache
from legal_api.services.bootstrap import RegistrationBootstrapService
from registry_schemas.example_data import (
    AMALGAMATION_APPLICATION,
    ANNUAL_REPORT,
    CORRECTION_AR,
    COURT_ORDER_FILING_TEMPLATE,
    FILING_HEADER,
    FILING_TEMPLATE,
    INCORPORATION
)
from tests import integration_affiliation
from tests.unit.models import factory_batch, factory_batch_processing, factory_business, factory_filing, factory_pending_filing
from tests.unit.services.warnings import create_business
from tests.unit.services.utils import create_header, mock_new_feature
from tests.unit.models import factory_completed_filing


def factory_business_model(legal_name,
                           identifier,
                           founding_date,
                           last_ledger_timestamp,
                           last_modified,
                           fiscal_year_end_date=None,
                           tax_id=None,
                           dissolution_date=None,
                           legal_type=None,
                           no_dissolution=False):
    """Return a valid Business object stamped with the supplied designation."""
    from business_model.models import Business as BusinessModel
    b = BusinessModel(legal_name=legal_name,
                      identifier=identifier,
                      founding_date=founding_date,
                      last_ledger_timestamp=last_ledger_timestamp,
                      last_modified=last_modified,
                      fiscal_year_end_date=fiscal_year_end_date,
                      dissolution_date=dissolution_date,
                      tax_id=tax_id,
                      no_dissolution=no_dissolution
                      )
    if legal_type:
        b.legal_type = legal_type
    b.save()
    return b


def test_create_bootstrap_failure_filing(client, jwt):
    """Assert the an empty filing cannot be used to bootstrap a filing."""
    filing = None
    rv = client.post('/api/v2/businesses?draft=true',
                     json=filing,
                     headers=create_header(jwt, [STAFF_ROLE], None))

    assert rv.status_code == HTTPStatus.BAD_REQUEST


@pytest.mark.parametrize('filing_name,legal_type', [
    ('incorporationApplication', 'CP'),
    ('incorporationApplication', 'BC'),
    ('registration', 'SP'),
    ('registration', 'GP'),
    ('amalgamationApplication', 'BC'),
    ('continuationIn', 'C'),
])
def test_create_bootstrap_minimal_draft_filing_mocked_affiliation(session, client, jwt, filing_name, legal_type):
    """Assert that a minimal filing can be used to create a draft filing."""
    filing = {
        'filing': {
            'header': {
                'name': filing_name,
                'accountId': 28
            },
            filing_name: {
                'nameRequest': {
                    'legalType': legal_type,
                }
            }
        }
    }
    if filing_name == 'amalgamationApplication':
        filing['filing'][filing_name]['type'] = 'regular'

    with patch.object(RegistrationBootstrapService, 'register_bootstrap', return_value=HTTPStatus.OK):
        rv = client.post('/api/v2/businesses?draft=true', json=filing, headers=create_header(jwt, [STAFF_ROLE], None))

    assert rv.status_code == HTTPStatus.CREATED
    assert rv.json['filing']['business']['identifier']
    assert rv.json['filing']['header']['accountId'] == 28
    assert rv.json['filing']['header']['name'] == filing_name


def _one_shot_incorporation(business_block):
    """Return a complete numbered-company IA for POST /businesses, with the given business block (or none)."""
    filing = copy.deepcopy(FILING_TEMPLATE)
    filing['filing'].pop('business')
    if business_block is not None:
        filing['filing']['business'] = business_block
    filing['filing']['incorporationApplication'] = copy.deepcopy(INCORPORATION)
    filing['filing']['header']['name'] = 'incorporationApplication'
    filing['filing']['header']['accountId'] = 28
    filing['filing']['header'].pop('effectiveDate')
    return filing


@pytest.mark.parametrize('test_name, business_block', [
    ('no business block', None),
    ('placeholder the caller cannot resolve yet', {'identifier': '{{temp_identifier}}'}),
    ('wrong identifier', {'identifier': 'BC1234567', 'legalType': 'BC'}),
    ('business block that is not an object', 'BC1234567'),
])
def test_create_one_shot_only_validate(session, client, jwt, test_name, business_block):
    """Assert POST /businesses validates a one-shot filing, using the temp identifier the API just created."""
    filing = _one_shot_incorporation(business_block)

    with patch.object(RegistrationBootstrapService, 'register_bootstrap', return_value=HTTPStatus.OK), \
            patch.object(RegistrationBootstrapService, 'deregister_bootstrap',
                         return_value=HTTPStatus.OK) as mock_deregister:
        rv = client.post('/api/v2/businesses?only_validate=true',
                         json=filing,
                         headers=create_header(jwt, [STAFF_ROLE], None))

    assert rv.status_code == HTTPStatus.OK, rv.json
    assert not rv.json.get('errors')
    temp_identifier = rv.json['filing']['business']['identifier']
    assert temp_identifier.startswith('T')
    assert rv.json['filing']['header']['name'] == 'incorporationApplication'
    # nothing was saved, so the temp identifier and its affiliation are rolled back
    mock_deregister.assert_called_once()
    assert not RegistrationBootstrap.find_by_identifier(temp_identifier)


def test_create_one_shot_rejected_rolls_back_bootstrap(session, client, jwt):
    """Assert a rejected one-shot POST /businesses leaves no temp identifier or affiliation behind."""
    filing = _one_shot_incorporation({'identifier': '{{temp_identifier}}'})
    filing['filing']['incorporationApplication'].pop('offices')

    with patch.object(RegistrationBootstrapService, 'register_bootstrap', return_value=HTTPStatus.OK), \
            patch.object(RegistrationBootstrapService, 'deregister_bootstrap',
                         return_value=HTTPStatus.OK) as mock_deregister:
        rv = client.post('/api/v2/businesses',
                         json=filing,
                         headers=create_header(jwt, [STAFF_ROLE], None))

    assert rv.status_code in (HTTPStatus.BAD_REQUEST, HTTPStatus.UNPROCESSABLE_ENTITY), rv.json
    assert rv.json.get('errors')
    temp_identifier = rv.json['filing']['business']['identifier']
    mock_deregister.assert_called_once()
    assert not RegistrationBootstrap.find_by_identifier(temp_identifier)


@pytest.mark.parametrize('test_name, gate_on, role, is_member, expected_denied', [
    ('not_a_member', True, PUBLIC_USER, False, True),
    ('member', True, PUBLIC_USER, True, False),
    ('staff_not_a_member', True, STAFF_ROLE, False, False),
    ('system_not_a_member', True, SYSTEM_ROLE, False, False),
    ('not_a_member_gate_off', False, PUBLIC_USER, False, False),
])
def test_create_business_for_another_account(app, session, client, jwt, requests_mock, monkeypatch,
                                             test_name, gate_on, role, is_member, expected_denied):
    """Assert POST /businesses refuses an accountId the caller does not belong to, before any temp identifier."""
    filing = _one_shot_incorporation({'identifier': '{{temp_identifier}}'})
    account_id = filing['filing']['header']['accountId']
    mock_new_feature(monkeypatch, 'authV2BusinessCreate', gate_on)
    products_url = f"{app.config.get('AUTH_SVC_URL')}/orgs/{account_id}/products?include_hidden=true"
    if is_member:
        requests_mock.get(products_url, json=[])
    else:
        requests_mock.get(products_url, status_code=HTTPStatus.FORBIDDEN)

    with patch.object(RegistrationBootstrapService, 'create_bootstrap',
                      return_value={'error': 'stop here'}) as mock_create:
        rv = client.post('/api/v2/businesses?draft=true',
                         json=filing,
                         headers=create_header(jwt, [role], test_name))

    assert (rv.status_code == HTTPStatus.FORBIDDEN) is expected_denied
    assert mock_create.called is not expected_denied


LINKING_KEY_VENDOR_ACCOUNT_ID = 28
LINKING_KEY_FIRM_ACCOUNT_ID = 999


@pytest.mark.parametrize('test_name, member_check_on', [
    ('member_check_off', False),
    ('member_check_on_vendor_member', True),
])
def test_create_business_linking_key_uses_firm_account(app, session, client, jwt, requests_mock, monkeypatch,
                                                       test_name, member_check_on):
    """Assert an Account-Linking-Key swaps the body accountId for the firm account."""
    cache.clear()
    filing = _one_shot_incorporation({'identifier': '{{temp_identifier}}'})
    mock_new_feature(monkeypatch, 'authV2BusinessCreate', member_check_on)
    products_mock = requests_mock.get(
        f"{app.config.get('AUTH_SVC_URL')}/orgs/{LINKING_KEY_VENDOR_ACCOUNT_ID}/products?include_hidden=true",
        json=[])
    validate_mock = requests_mock.get(f"{app.config.get('AUTH_SVC_URL')}/linking-keys/validate",
                                      json={'accountId': LINKING_KEY_FIRM_ACCOUNT_ID,
                                            'vendorAccountId': LINKING_KEY_VENDOR_ACCOUNT_ID})

    with patch.object(RegistrationBootstrapService, 'create_bootstrap',
                      return_value={'error': 'stop here'}) as mock_create:
        client.post('/api/v2/businesses?draft=true',
                    json=filing,
                    headers=create_header(jwt, [PUBLIC_USER], test_name, **{'Account-Linking-Key': 'key'}))

    assert validate_mock.called
    assert validate_mock.last_request.headers['Account-Linking-Key'] == 'key'
    mock_create.assert_called_once_with(LINKING_KEY_FIRM_ACCOUNT_ID)
    assert products_mock.called is member_check_on


@pytest.mark.parametrize('test_name, member_check_on', [
    ('member_check_off', False),
    ('member_check_on', True),
])
def test_create_business_linking_key_saves_firm_account(app, session, client, jwt, requests_mock, monkeypatch,
                                                        test_name, member_check_on):
    """Assert the draft saved with an Account-Linking-Key records the firm account in its header and bootstrap."""
    filing = _one_shot_incorporation({'identifier': '{{temp_identifier}}'})
    mock_new_feature(monkeypatch, 'authV2BusinessCreate', member_check_on)
    requests_mock.get(f"{app.config.get('AUTH_SVC_URL')}/linking-keys/validate",
                      json={'accountId': LINKING_KEY_FIRM_ACCOUNT_ID,
                            'vendorAccountId': LINKING_KEY_VENDOR_ACCOUNT_ID})

    with patch.object(RegistrationBootstrapService, 'register_bootstrap', return_value=HTTPStatus.OK):
        rv = client.post('/api/v2/businesses?draft=true',
                         json=filing,
                         headers=create_header(jwt, [STAFF_ROLE], test_name, **{'Account-Linking-Key': 'key'}))

    assert rv.status_code == HTTPStatus.CREATED, rv.json
    assert rv.json['filing']['header']['accountId'] == LINKING_KEY_FIRM_ACCOUNT_ID
    temp_identifier = rv.json['filing']['business']['identifier']
    assert RegistrationBootstrap.find_by_identifier(temp_identifier).account == LINKING_KEY_FIRM_ACCOUNT_ID


def test_create_business_linking_key_refused(app, session, client, jwt, requests_mock, monkeypatch):
    """Assert a linking key auth refuses creates no temp identifier or affiliation."""
    filing = _one_shot_incorporation({'identifier': '{{temp_identifier}}'})
    mock_new_feature(monkeypatch, 'authV2BusinessCreate', False)
    requests_mock.get(f"{app.config.get('AUTH_SVC_URL')}/linking-keys/validate",
                      json={'message': 'Invalid or unauthorized linking key.'}, status_code=HTTPStatus.FORBIDDEN)

    with patch.object(RegistrationBootstrapService, 'create_bootstrap') as mock_create, \
            patch.object(RegistrationBootstrapService, 'register_bootstrap') as mock_register:
        rv = client.post('/api/v2/businesses?draft=true',
                         json=filing,
                         headers=create_header(jwt, [PUBLIC_USER], None, **{'Account-Linking-Key': 'key'}))

    assert rv.status_code == HTTPStatus.FORBIDDEN
    mock_create.assert_not_called()
    mock_register.assert_not_called()


@pytest.mark.parametrize('test_name, member_check_on', [
    ('staff_member_check_off', False),
    ('staff_member_check_on', True),
])
def test_create_business_without_linking_key_saves_body_account(app, session, client, jwt, requests_mock, monkeypatch,
                                                                test_name, member_check_on):
    """Assert the default flow (no Account-Linking-Key) never calls validate and saves the body accountId."""
    filing = _one_shot_incorporation({'identifier': '{{temp_identifier}}'})
    account_id = filing['filing']['header']['accountId']
    mock_new_feature(monkeypatch, 'authV2BusinessCreate', member_check_on)
    products_mock = requests_mock.get(
        f"{app.config.get('AUTH_SVC_URL')}/orgs/{account_id}/products?include_hidden=true", json=[])
    validate_mock = requests_mock.get(f"{app.config.get('AUTH_SVC_URL')}/linking-keys/validate", json={})

    with patch.object(RegistrationBootstrapService, 'register_bootstrap', return_value=HTTPStatus.OK):
        rv = client.post('/api/v2/businesses?draft=true',
                         json=filing,
                         headers=create_header(jwt, [STAFF_ROLE], test_name))

    assert rv.status_code == HTTPStatus.CREATED, rv.json
    assert validate_mock.called is False
    assert products_mock.called is False
    assert rv.json['filing']['header']['accountId'] == account_id
    temp_identifier = rv.json['filing']['business']['identifier']
    assert RegistrationBootstrap.find_by_identifier(temp_identifier).account == account_id


@pytest.mark.parametrize('test_name, member_check_on', [
    ('public_user_member_check_off', False),
    ('public_user_member_check_on', True),
])
def test_create_business_without_linking_key_uses_body_account(app, session, client, jwt, requests_mock, monkeypatch,
                                                               test_name, member_check_on):
    """Assert a public user without an Account-Linking-Key creates the temp identifier for the body accountId."""
    cache.clear()
    filing = _one_shot_incorporation({'identifier': '{{temp_identifier}}'})
    account_id = filing['filing']['header']['accountId']
    mock_new_feature(monkeypatch, 'authV2BusinessCreate', member_check_on)
    products_mock = requests_mock.get(
        f"{app.config.get('AUTH_SVC_URL')}/orgs/{account_id}/products?include_hidden=true", json=[])
    validate_mock = requests_mock.get(f"{app.config.get('AUTH_SVC_URL')}/linking-keys/validate", json={})

    with patch.object(RegistrationBootstrapService, 'create_bootstrap',
                      return_value={'error': 'stop here'}) as mock_create:
        client.post('/api/v2/businesses?draft=true',
                    json=filing,
                    headers=create_header(jwt, [PUBLIC_USER], test_name))

    assert validate_mock.called is False
    mock_create.assert_called_once_with(account_id)
    assert products_mock.called is member_check_on


def test_create_one_shot_payment_failure_keeps_bootstrap(app, session, client, jwt, requests_mock):
    """Assert a one-shot filing saved before a payment failure keeps its temp identifier and affiliation."""
    filing = _one_shot_incorporation({'identifier': '{{temp_identifier}}'})
    requests_mock.post(app.config.get('PAYMENT_SVC_URL'),
                       json={'type': 'INVALID_PAYMENT_METHOD', 'title': 'payment refused'},
                       status_code=HTTPStatus.BAD_REQUEST)

    with patch.object(RegistrationBootstrapService, 'register_bootstrap', return_value=HTTPStatus.OK), \
            patch.object(RegistrationBootstrapService, 'deregister_bootstrap',
                         return_value=HTTPStatus.OK) as mock_deregister:
        rv = client.post('/api/v2/businesses',
                         json=filing,
                         headers=create_header(jwt, [STAFF_ROLE], None))

    assert rv.status_code != HTTPStatus.CREATED, rv.json
    temp_identifier = rv.json['filing']['business']['identifier']
    assert Filing.get_temp_reg_filing(temp_identifier)
    mock_deregister.assert_not_called()
    assert RegistrationBootstrap.find_by_identifier(temp_identifier)


def test_create_one_shot_incorporation(app, session, client, jwt, requests_mock):
    """Assert POST /businesses without draft=true files a new business in one call."""
    filing = _one_shot_incorporation({'identifier': '{{temp_identifier}}'})
    requests_mock.post(app.config.get('PAYMENT_SVC_URL'),
                       json={'id': 21322, 'statusCode': 'CREATED', 'isPaymentActionRequired': False},
                       status_code=HTTPStatus.CREATED)
    validate_mock = requests_mock.get(f"{app.config.get('AUTH_SVC_URL')}/linking-keys/validate", json={})

    with patch.object(RegistrationBootstrapService, 'register_bootstrap', return_value=HTTPStatus.OK), \
            patch.object(RegistrationBootstrapService, 'deregister_bootstrap',
                         return_value=HTTPStatus.OK) as mock_deregister:
        rv = client.post('/api/v2/businesses',
                         json=filing,
                         headers=create_header(jwt, [STAFF_ROLE], None))

    assert rv.status_code == HTTPStatus.CREATED, rv.json
    assert validate_mock.called is False
    mock_deregister.assert_not_called()
    assert not rv.json.get('errors')
    temp_identifier = rv.json['filing']['business']['identifier']
    assert temp_identifier.startswith('T')
    assert rv.json['filing']['header']['filingId']
    assert rv.json['filing']['header']['paymentToken'] == '21322'

    saved = Filing.get_filing_by_payment_token(rv.json['filing']['header']['paymentToken'])
    assert saved
    assert saved.status == Filing.Status.PENDING.value
    assert saved.temp_reg == temp_identifier
    assert saved.filing_json['filing']['business']['identifier'] == temp_identifier


@integration_affiliation
@pytest.mark.parametrize('filing_name', [
    'incorporationApplication',
    'registration',
    'amalgamationApplication',
    'continuationIn',
])
def test_create_bootstrap_minimal_draft_filing(client, jwt, filing_name):
    """Assert that a minimal filing can be used to create a draft filing."""
    filing = {'filing':
              {
                  'header':
                  {
                      'name': filing_name,
                      'accountId': 28
                  }
              }
              }
    rv = client.post('/api/v2/businesses?draft=true',
                     json=filing,
                     headers=create_header(jwt, [STAFF_ROLE], None))

    assert rv.status_code == HTTPStatus.CREATED
    assert rv.json['filing']['business']['identifier']
    assert rv.json['filing']['header']['accountId'] == 28
    assert rv.json['filing']['header']['name'] == filing_name


@integration_affiliation
def test_create_bootstrap_validate_success_filing(client, jwt):
    """Assert that a valid IA can be validated."""
    filing = copy.deepcopy(FILING_TEMPLATE)
    filing['filing'].pop('business')
    filing['filing']['incorporationApplication'] = copy.deepcopy(INCORPORATION)
    filing['filing']['header']['name'] = 'incorporationApplication'
    filing['filing']['header']['accountId'] = 28

    # remove fed
    filing['filing']['header'].pop('effectiveDate')

    rv = client.post('/api/v2/businesses?only_validate=true',
                     json=filing,
                     headers=create_header(jwt, [STAFF_ROLE], None))

    assert rv.status_code == HTTPStatus.OK
    assert rv.json['filing']['header']['accountId'] == 28
    assert rv.json['filing']['header']['name'] == 'incorporationApplication'


@integration_affiliation
def test_create_incorporation_success_filing(client, jwt, session):
    """Assert that a valid IA can be posted."""
    filing = copy.deepcopy(FILING_TEMPLATE)
    filing['filing'].pop('business')
    filing['filing']['incorporationApplication'] = copy.deepcopy(INCORPORATION)
    filing['filing']['header']['name'] = 'incorporationApplication'
    filing['filing']['header']['accountId'] = 28
    filing['filing']['header']['routingSlipNumber'] = '111111111'

    # remove fed
    filing['filing']['header'].pop('effectiveDate')

    rv = client.post('/api/v2/businesses',
                     json=filing,
                     headers=create_header(jwt, [STAFF_ROLE], None))

    assert rv.status_code == HTTPStatus.CREATED
    assert rv.json['filing']['header']['accountId'] == 28
    assert rv.json['filing']['header']['name'] == 'incorporationApplication'

    filing = Filing.get_filing_by_payment_token(rv.json['filing']['header']['paymentToken'])
    assert filing
    assert filing.status == Filing.Status.PENDING.value


def test_get_temp_business_info(session, client, jwt):
    """Assert that temp registration returns 200."""
    identifier = 'T7654321'

    rv = client.get('/api/v2/businesses/' + identifier,
                    headers=create_header(jwt, [STAFF_ROLE], identifier))

    assert rv.status_code == HTTPStatus.OK
    assert rv.json['message'] == 'No information on temp registrations.'


@pytest.mark.parametrize('identifier, is_temp_message', [
    ('TMYHLpcaq7', True),   # random temp that happens to start with TMY
    ('TMY0000008', False),  # real tramway number
])
def test_get_business_info_tramway_vs_temp_tmy_prefix(session, client, jwt, identifier, is_temp_message):
    """Assert TMY+7digits is a real business; other TMY… temps stay temp."""
    if not is_temp_message:
        # TMY identifiers don't pass the standard CP/BC/FM validate_identifier check.
        # Set _identifier directly, same pattern as bootstrap temp_reg tests.
        b = factory_business_model(legal_name=f'{identifier} legal name',
                                   identifier='CP0000001',  # valid placeholder to pass constructor
                                   founding_date=datetime.fromtimestamp(0, UTC),
                                   last_ledger_timestamp=datetime.fromtimestamp(0, UTC),
                                   last_modified=datetime.fromtimestamp(0, UTC),
                                   fiscal_year_end_date=None,
                                   tax_id=None,
                                   dissolution_date=None,
                                   legal_type='TMY')
        b._identifier = identifier
        b.save()

    rv = client.get('/api/v2/businesses/' + identifier,
                    headers=create_header(jwt, [STAFF_ROLE], identifier))

    assert rv.status_code == HTTPStatus.OK
    if is_temp_message:
        assert rv.json['message'] == 'No information on temp registrations.'
    else:
        assert rv.json['business']['identifier'] == identifier


@pytest.mark.parametrize('test_name,role,calls_auth', [
    ('public-user', PUBLIC_USER, True),
    ('account-identity', ACCOUNT_IDENTITY, False),
    ('staff', STAFF_ROLE, False),
    ('system', SYSTEM_ROLE, False)
])
def test_get_business_info(app, session, client, jwt, requests_mock, test_name, role, calls_auth):
    """Assert that the business info can be received in a valid JSONSchema format."""
    identifier = 'CP7654321'
    legal_name = identifier + ' legal name'
    factory_business_model(legal_name=legal_name,
                           identifier=identifier,
                           founding_date=datetime.fromtimestamp(0, UTC),
                           last_ledger_timestamp=datetime.fromtimestamp(0, UTC),
                           last_modified=datetime.fromtimestamp(0, UTC),
                           fiscal_year_end_date=None,
                           tax_id=None,
                           dissolution_date=None)

    if calls_auth:
        # should not call auth for staff/system/account_identity
        requests_mock.get(f"{app.config.get('AUTH_SVC_URL')}/entities/{identifier}/authorizations", json={'roles': ['view']})

    rv = client.get('/api/v2/businesses/' + identifier,
                    headers=create_header(jwt, [role], identifier))

    print('business json', rv.json)

    assert rv.status_code == HTTPStatus.OK
    assert rv.json['business']['identifier'] == identifier
    assert rv.json['business']['hasCorrections'] == False

    print('valid schema?', registry_schemas.validate(rv.json, 'business'))

    assert registry_schemas.validate(rv.json, 'business')


@pytest.mark.parametrize('role,expected_staff', [
    (STAFF_ROLE, True),
    (SYSTEM_ROLE, True),
    (COLIN_SVC_ROLE, True),
    (SBC_STAFF_ROLE, True),
    (SBC_FINANCE_STAFF_ROLE, True),
    (CONTACT_CENTRE_STAFF_ROLE, True),
    (MAXIMUS_STAFF_ROLE, True),
    (PUBLIC_USER, False),
])
def test_get_business_info_passes_staff_status_to_warnings(
    app, session, client, jwt, role, expected_staff, monkeypatch, requests_mock):
    """Assert that business warnings receive the correct staff status for each role."""
    identifier = 'BC7654321'
    factory_business_model(legal_name=f'{identifier} legal name',
                           identifier=identifier,
                           founding_date=datetime.fromtimestamp(0, UTC),
                           last_ledger_timestamp=datetime.fromtimestamp(0, UTC),
                           last_modified=datetime.fromtimestamp(0, UTC))
    warning_staff_values = []
    monkeypatch.setattr(
        'legal_api.resources.v2.business.business.check_warnings',
        lambda business, is_staff: warning_staff_values.append(is_staff) or []
    )
    if role == PUBLIC_USER:
        requests_mock.get(f"{app.config['AUTH_SVC_URL']}/entities/{identifier}/authorizations",
                          json={'roles': ['view']})

    rv = client.get(f'/api/v2/businesses/{identifier}',
                    headers=create_header(jwt, [role], identifier))

    assert rv.status_code == HTTPStatus.OK
    assert warning_staff_values == [expected_staff]


@pytest.mark.parametrize('test_name,role,amalgamated', [
    ('regular', PUBLIC_USER, False),
    ('amalgamated', PUBLIC_USER, True),
])
def test_get_business_slim_info(app, session, client, jwt, requests_mock, test_name, role, amalgamated):
    """Assert that the business slim info can be received with the expected data."""
    identifier = 'BC7654321'
    legal_type = 'BC'
    legal_name = identifier + ' legal name'
    tax_id = '123'
    business = factory_business_model(legal_name=legal_name,
                                      legal_type=legal_type,
                                      identifier=identifier,
                                      founding_date=datetime.fromtimestamp(0),
                                      last_ledger_timestamp=datetime.fromtimestamp(0),
                                      last_modified=datetime.fromtimestamp(0),
                                      fiscal_year_end_date=None,
                                      tax_id=tax_id,
                                      dissolution_date=None)

    if amalgamated:
        filing = copy.deepcopy(FILING_TEMPLATE)
        filing['filing'].pop('business')
        filing['filing']['amalgamationApplication'] = copy.deepcopy(AMALGAMATION_APPLICATION)
        filing['filing']['header']['name'] = 'amalgamationApplication'
        filing = factory_completed_filing(business, filing)
        business.state_filing_id = filing.id
        business.state = 'HISTORICAL'
        amalgamation = Amalgamation(
            amalgamation_type=Amalgamation.AmalgamationTypes.regular,
            business_id=business.id,
            filing_id=filing.id,
            amalgamation_date=datetime.utcnow(),
            court_approval=True
        )
        amalgamation.save()
        business.save()

    # with patch('legal_api.services.warnings.business.business_checks.business.involuntary_dissolution_check', return_value=filing.id):
    rv = client.get(f'/api/v2/businesses/{identifier}?slim=true' ,
                    headers=create_header(jwt, [role], identifier))

    print('business json', rv.json)

    assert rv.status_code == HTTPStatus.OK
    assert rv.json['business']['identifier'] == identifier
    assert rv.json['business']['legalType'] == legal_type
    assert rv.json['business']['taxId'] == tax_id
    assert rv.json['business'].get('state') is not None
    assert rv.json['business'].get('goodStanding') is not None
    if amalgamated:
        assert rv.json['business'].get('amalgamatedInto') is not None


@pytest.mark.parametrize('test_name,role,amalgamated,slim', [
    ('regular', PUBLIC_USER, False, True),
    ('amalgamated', PUBLIC_USER, True, True),
    ('regular', PUBLIC_USER, True, False),
])
def test_get_business_public(monkeypatch, app, session, client, jwt, requests_mock, test_name, role, amalgamated, slim):
    """Assert that the business public info can be received with the expected data."""
    identifier = 'BC7654321'
    legal_type = 'BC'
    legal_name = identifier + ' legal name'
    tax_id = '123'
    business = factory_business_model(legal_name=legal_name,
                                      legal_type=legal_type,
                                      identifier=identifier,
                                      founding_date=datetime.fromtimestamp(0),
                                      last_ledger_timestamp=datetime.fromtimestamp(0),
                                      last_modified=datetime.fromtimestamp(0),
                                      fiscal_year_end_date=None,
                                      tax_id=tax_id,
                                      dissolution_date=None)

    if amalgamated:
        filing = copy.deepcopy(FILING_TEMPLATE)
        filing['filing'].pop('business')
        filing['filing']['amalgamationApplication'] = copy.deepcopy(AMALGAMATION_APPLICATION)
        filing['filing']['header']['name'] = 'amalgamationApplication'
        filing = factory_completed_filing(business, filing)
        business.state_filing_id = filing.id
        business.state = 'HISTORICAL'
        amalgamation = Amalgamation(
            amalgamation_type=Amalgamation.AmalgamationTypes.regular,
            business_id=business.id,
            filing_id=filing.id,
            amalgamation_date=datetime.utcnow(),
            court_approval=True
        )
        amalgamation.save()
        business.save()

    def mocked_check_warnings(_business):
        return [{ 'warning': 'mocked' }]

    monkeypatch.setattr('legal_api.resources.v2.business.business.check_warnings', mocked_check_warnings)

    rv = client.get(f'/api/v2/businesses/{identifier}/public?slim={slim}' ,
                    headers=create_header(jwt, [role], identifier))

    assert rv.status_code == HTTPStatus.OK
    assert rv.json['business']['identifier'] == identifier
    assert rv.json['business']['legalType'] == legal_type
    assert rv.json['business']['taxId'] == tax_id
    assert rv.json['business'].get('state') is not None
    assert rv.json['business'].get('goodStanding') is not None
    if amalgamated:
        assert rv.json['business'].get('amalgamatedInto') is not None
    if not slim:
        assert rv.json['business'].get('warnings') is not None
        assert len(rv.json['business']['warnings']) == 1
    else:
        assert rv.json['business'].get('warnings') is None
    # check expected data is not returned
    assert not rv.json['business'].get('submitter')
    assert not rv.json['business'].get('nextAnnualReport')
    assert not rv.json['business'].get('lastDirectorChangeDate')
    assert not rv.json['business'].get('lastAnnualReportDate')
    assert not rv.json['business'].get('lastAnnualGeneralMeetingDate')
    assert not rv.json['business'].get('lastAddressChangeDate')
    assert not rv.json['business'].get('fiscalYearEndDate')
    assert not rv.json['business'].get('arMaxDate')
    assert not rv.json['business'].get('arMinDate')
    assert not rv.json['business'].get('hasRestrictions')
    assert not rv.json['business'].get('hasCourtOrders')
    assert not rv.json['business'].get('hasCorrections')
    assert not rv.json['business'].get('naicsCode')
    assert not rv.json['business'].get('naicsKey')
    assert not rv.json['business'].get('allowedActions')


@pytest.mark.parametrize('test_name, slim_version, auth_check_on', [
    ('slim business request', True, True),
    ('regular business request', False, True),
    ('regular business request with the auth-check flag turned off', False, False)
])
def test_get_business_with_unauthoized_role(app, session, client, jwt, monkeypatch, requests_mock, test_name, slim_version, auth_check_on):
    """
    Assert that the public users with no 'view' role cannot access the full business info.
    But they can access the slim data.
    """
    # whether authV2Business is in the enable-new-feature flag is controlled by 'auth_check_on'
    mock_new_feature(monkeypatch, 'authV2Business', auth_check_on)

    identifier = 'CP7654321'
    legal_name = identifier + ' legal name'
    factory_business_model(legal_name=legal_name,
                           identifier=identifier,
                           founding_date=datetime.fromtimestamp(0, UTC),
                           last_ledger_timestamp=datetime.fromtimestamp(0, UTC),
                           last_modified=datetime.fromtimestamp(0, UTC),
                           fiscal_year_end_date=None,
                           tax_id=None,
                           dissolution_date=None)

    headers = create_header(jwt, [PUBLIC_USER], identifier)
    requests_mock.get(f"{app.config.get('AUTH_SVC_URL')}/entities/{identifier}/authorizations", json={'roles': []})

    if slim_version:
        rv = client.get('/api/v2/businesses/' + identifier + '?slim=true', headers=headers)
        assert rv.status_code == HTTPStatus.OK
    else:
        rv = client.get('/api/v2/businesses/' + identifier, headers=headers)
        assert rv.status_code == (HTTPStatus.FORBIDDEN if auth_check_on else HTTPStatus.OK)


def test_get_business_with_correction_filings(session, client, jwt):
    """Assert that the business info sets hasCorrections property."""
    identifier = 'CP7654321'
    legal_name = identifier + ' legal name'
    business = factory_business_model(legal_name=legal_name,
                                      identifier=identifier,
                                      founding_date=datetime.fromtimestamp(0, UTC),
                                      last_ledger_timestamp=datetime.fromtimestamp(0, UTC),
                                      last_modified=datetime.fromtimestamp(0, UTC),
                                      fiscal_year_end_date=None,
                                      tax_id=None,
                                      dissolution_date=None)

    corrected_filing = factory_completed_filing(business, ANNUAL_REPORT)

    f = copy.deepcopy(CORRECTION_AR)
    f['filing']['header']['identifier'] = business.identifier
    f['filing']['correction']['correctedFilingId'] = corrected_filing.id
    factory_completed_filing(business, f)

    rv = client.get('/api/v2/businesses/' + business.identifier,
                    headers=create_header(jwt, [STAFF_ROLE], identifier))

    assert rv.json['business']['identifier'] == identifier
    assert rv.json['business']['hasCorrections'] == True


def test_get_business_info_dissolution(session, client, jwt):
    """Assert that the business info cannot be received in a valid JSONSchema format."""
    identifier = 'CP1234567'
    legal_name = identifier + ' legal name'
    factory_business_model(legal_name=legal_name,
                           identifier=identifier,
                           founding_date=datetime.fromtimestamp(0, UTC),
                           last_ledger_timestamp=datetime.fromtimestamp(0, UTC),
                           last_modified=datetime.fromtimestamp(0, UTC),
                           fiscal_year_end_date=None,
                           tax_id=None,
                           dissolution_date=datetime.fromtimestamp(0, UTC))
    rv = client.get(f'/api/v2/businesses/{identifier}',
                    headers=create_header(jwt, [STAFF_ROLE], identifier))

    # dissolved company cannot be found.
    assert rv.status_code == 200
    assert rv.json.get('business').get('dissolutionDate')
    assert rv.json.get('business').get('identifier') == identifier


def test_get_business_info_missing_business(session, client, jwt):
    """Assert that the business info can be received in a valid JSONSchema format."""
    factory_business_model(legal_name='legal_name',
                           identifier='CP7654321',
                           founding_date=datetime.fromtimestamp(0, UTC),
                           last_ledger_timestamp=datetime.fromtimestamp(0, UTC),
                           last_modified=datetime.fromtimestamp(0, UTC),
                           fiscal_year_end_date=None,
                           tax_id=None,
                           dissolution_date=None)
    identifier = 'CP0000001'
    rv = client.get(f'/api/v2/businesses/{identifier}',
                    headers=create_header(jwt, [STAFF_ROLE], identifier))

    assert rv.status_code == HTTPStatus.NOT_FOUND
    assert rv.json == {'message': f'{identifier} not found'}


def test_get_business_with_allowed_filings(session, client, jwt):
    """Assert that the allowed filings are returned with business."""
    identifier = 'CP0000001'
    factory_business(identifier, state=Business.State.HISTORICAL)

    rv = client.get(f'/api/v2/businesses/{identifier}?allowed_filings=true',
                    headers=create_header(jwt, [STAFF_ROLE], identifier))

    assert rv.status_code == HTTPStatus.OK
    assert rv.json['business']['allowedFilings']


@pytest.mark.parametrize('test_name, legal_type, identifier, has_missing_business_info, missing_business_info_warning_expected', [
    ('WARNINGS_EXIST_MISSING_DATA', 'SP', 'FM0000001', True, True),
    ('WARNINGS_EXIST_MISSING_DATA', 'GP', 'FM0000002', True, True),
    ('NO_WARNINGS_EXIST_NO_MISSING_DATA', 'SP', 'FM0000003', False, False),
    ('NO_WARNINGS_EXIST_NO_MISSING_DATA', 'GP', 'FM0000004', False, False),
    ('NO_WARNINGS_NON_FIRM', 'CP', 'CP7654321', True, False),
    ('WARNINGS_EXIST_MISSING_DATA_CORPS', 'BEN', 'BC7654321', True, True),
    ('WARNINGS_EXIST_MISSING_DATA_CORPS', 'BC', 'BC7654321', True, True),
])
def test_get_business_with_incomplete_info(session, client, jwt, test_name, legal_type, identifier, has_missing_business_info,
                                           missing_business_info_warning_expected):
    """Assert that SP/GPs and corps with missing business info are populating warnings list."""

    if has_missing_business_info:
        business = factory_business(entity_type=legal_type, identifier=identifier)
    else:
        business = create_business(legal_type=legal_type,
                                   identifier=identifier,
                                   create_office=True,
                                   create_office_mailing_address=True,
                                   create_office_delivery_address=True,
                                   firm_num_persons_roles=2,
                                   create_firm_party_address=True,
                                   filing_types=['registration'],
                                   filing_has_completing_party=[True],
                                   create_completing_party_address=[True]
                                   )
    business.start_date = datetime.utcnow().date()
    business.no_dissolution = True
    business.save()
    session.commit()
    rv = client.get(f'/api/v2/businesses/{identifier}',
                    headers=create_header(jwt, [STAFF_ROLE], identifier))

    assert rv.status_code == HTTPStatus.OK
    rv_json = rv.json

    if missing_business_info_warning_expected:
        # TODO remove complianceWarnings check when UI has been integrated to use warnings instead of complianceWarnings
        assert len(rv_json['business']['complianceWarnings']) > 0
        assert len(rv_json['business']['warnings']) > 0
        for warning in rv_json['business']['warnings']:
            assert warning['warningType'] == 'MISSING_REQUIRED_BUSINESS_INFO'
    else:
        # TODO remove complianceWarnings check when UI has been integrated to use warnings instead of complianceWarnings
        assert len(rv_json['business']['complianceWarnings']) == 0
        assert len(rv_json['business']['warnings']) == 0


def test_get_business_corps_missing_info_feature_flag_off(session, client, jwt, monkeypatch):
    """Assert corps missing info warnings are not returned when reviewImportedData is not in enable-new-feature."""
    identifier = 'BC7654322'
    business = factory_business(entity_type='BC', identifier=identifier)
    business.no_dissolution = True
    business.save()
    flag_value = flags.value
    monkeypatch.setattr('legal_api.services.flags.value',
                        lambda flag, *args, **kwargs: [] if flag == 'enable-new-feature' else flag_value(flag, *args, **kwargs))

    rv = client.get(f'/api/v2/businesses/{identifier}', headers=create_header(jwt, [STAFF_ROLE], identifier))

    assert rv.status_code == HTTPStatus.OK
    assert rv.json['business']['warnings'] == []
    assert rv.json['business']['complianceWarnings'] == []


def test_get_business_with_court_orders(session, client, jwt):
    """Assert that the business info sets hasCourtOrders property."""
    identifier = 'CP7654321'
    legal_name = identifier + ' legal name'
    business = factory_business_model(legal_name=legal_name,
                                      identifier=identifier,
                                      founding_date=datetime.fromtimestamp(0, UTC),
                                      last_ledger_timestamp=datetime.fromtimestamp(0, UTC),
                                      last_modified=datetime.fromtimestamp(0, UTC),
                                      fiscal_year_end_date=None,
                                      tax_id=None,
                                      dissolution_date=None)

    factory_completed_filing(business, COURT_ORDER_FILING_TEMPLATE)

    rv = client.get('/api/v2/businesses/' + business.identifier,
                    headers=create_header(jwt, [STAFF_ROLE], identifier))

    assert rv.json['business']['identifier'] == identifier
    assert rv.json['business']['hasCourtOrders'] == True


@pytest.mark.parametrize('identifier, legal_type, nr_number, legal_name, result', [
    ('Tb31yQIuBw', Business.LegalTypes.COMP.value, None, None, 'Numbered Limited Company'),
    ('Tb31yQIuBw', Business.LegalTypes.COMP.value, 'NR 1245670', 'Test NR name', 'Test NR name'),
    ('Tb31yQIuBw', Business.LegalTypes.COMP.value, None, '0870754 B.C. LTD.', '0870754 B.C. LTD.')
    # Add more scenarios here as needed
])
def test_draft_amalgamation_name_selection(session, client, jwt, identifier, legal_type, nr_number, legal_name, result):
    """Test draft regular amalgamation with various name selection scenarios."""

    # Setup a temporary registration and draft filing
    temp_reg = RegistrationBootstrap()
    temp_reg._identifier = identifier
    temp_reg.save()

    json_data = {
        'filing': {
            'header': {
                'name': 'amalgamationApplication',
                'date': '2019-04-08',
                'certifiedBy': 'full name'
            }
        }
    }
    json_data['filing']['amalgamationApplication'] = {
        'type': 'regular',
        'nameRequest': {
            'nrNumber': nr_number,
            'legalName': legal_name,
            'legalType': legal_type
        }
    }

    # Save the draft filing
    filing = factory_pending_filing(None, json_data)
    filing.temp_reg = identifier
    filing.save()

    # Make a request to retrieve the draft businesses
    rv = client.post('/api/v2/businesses/search', json={'identifiers': [identifier]}, headers=create_header(jwt, [SYSTEM_ROLE]))

    assert rv.status_code == HTTPStatus.OK, "Failed to retrieve draft businesses"

    # Extract and assert on the draft entity
    draft_entities = rv.json.get('draftEntities', [])
    assert len(draft_entities) == 1, "Did not find expected draft entity"

    draft_entity = draft_entities[0]
    assert draft_entity.get('legalName') == result, f"Expected legal name to be Amalgamated Business but got '{draft_entity.get('legalName')}'"


def test_post_affiliated_businesses(session, client, jwt):
    """Assert that the affiliated businesses endpoint returns as expected."""
    # setup
    identifiers = ['CP1234567', 'BC1234567', 'Tb31yQIuBv', 'Tb31yQIuBw', 'Tb31yQIuBx', 'Tb31yQIuBy', 'Tb31yQIuBz']
    businesses = [
        (identifiers[0], Business.LegalTypes.COOP.value, None),
        (identifiers[1], Business.LegalTypes.BCOMP.value, '123456789BC0001')]
    draft_businesses = [
        (identifiers[2], 'incorporationApplication', Business.LegalTypes.COOP.value, None),
        (identifiers[3], 'incorporationApplication', Business.LegalTypes.BCOMP.value, None),
        (identifiers[4], 'continuationIn', Business.LegalTypes.BCOMP_CONTINUE_IN.value, None),
        (identifiers[5], 'amalgamationApplication', Business.LegalTypes.COMP.value, 'NR 1234567'),
        (identifiers[6], 'registration', Business.LegalTypes.SOLE_PROP.value, 'NR 1234567'),
    ]

    # NB: these are real businesses now so temp should not get returned
    old_draft_businesses = [identifiers[2]]

    for business in businesses:
        factory_business_model(legal_name=business[0] + 'name',
                               identifier=business[0] if business[0][0] != 'T' else 'BC7654321',
                               founding_date=datetime.fromtimestamp(0, UTC),
                               last_ledger_timestamp=datetime.fromtimestamp(0, UTC),
                               last_modified=datetime.fromtimestamp(0, UTC),
                               fiscal_year_end_date=None,
                               tax_id=business[2],
                               dissolution_date=None,
                               legal_type=business[1])

    for draft_business in draft_businesses:
        filing_name = draft_business[1]
        temp_reg = RegistrationBootstrap()
        temp_reg._identifier = draft_business[0]
        temp_reg.save()
        json_data = copy.deepcopy(FILING_HEADER)
        json_data['filing']['header']['name'] = filing_name
        json_data['filing']['header']['identifier'] = draft_business[0]
        del json_data['filing']['business']
        json_data['filing'][filing_name] = {
            'nameRequest': {
                'legalType': draft_business[2]
            }
        }
        if draft_business[3]:
            json_data['filing'][filing_name]['nameRequest'] = {
                **json_data['filing'][filing_name]['nameRequest'],
                'nrNumber': draft_business[3],
                'legalName': 'name example',
            }
        if filing_name == 'amalgamationApplication':
            json_data['filing'][filing_name] = {
                **json_data['filing'][filing_name],
                'type': 'regular'
            }
        filing = factory_pending_filing(None, json_data)
        filing.temp_reg = draft_business[0]
        if draft_business[0] in old_draft_businesses:
            # adding a business id informs the search that it is associated with a completed business
            business = Business.find_by_identifier(identifiers[0])
            filing.business_id = business.id
        filing.save()

    rv = client.post('/api/v2/businesses/search',
                     json={'identifiers': identifiers},
                     headers=create_header(jwt, [SYSTEM_ROLE]))

    assert rv.status_code == HTTPStatus.OK
    assert len(rv.json['businessEntities']) == len(businesses)
    assert len(rv.json['draftEntities']) == len(draft_businesses) - len(old_draft_businesses)

    # verify 'legalName' for each draft entity
    for draft_entity in rv.json['draftEntities']:
        identifier = draft_entity['identifier']
        expected_draft_business = next((draftb for draftb in draft_businesses if draftb[0] == identifier), None)
        assert draft_entity['legalType'] == expected_draft_business[2]
        assert draft_entity['draftType'] == Filing.FILINGS.get(expected_draft_business[1], {}).get('temporaryCorpTypeCode')
        assert draft_entity['draftStatus'] == Filing.Status.PENDING.value
        assert 'effectiveDate' not in draft_entity
        if expected_draft_business and expected_draft_business[3]:
            # if NR number is present, assert 'legalName' is also expected to be present
            assert 'legalName' in draft_entity
        else:
            # assert 'legalName' is numberedDescription if no NR number is provided
            assert (draft_entity.get('legalName') ==
                    Business.BUSINESSES[expected_draft_business[2]]['numberedDescription'])


@pytest.mark.parametrize('is_future_effective', [
    False,
    True
])
def test_filing_is_future_effective(session, client, jwt, is_future_effective):
    """Test draft regular amalgamation with various name selection scenarios."""
    # Setup a temporary registration and draft filing
    filing_name = 'incorporationApplication'
    identifier = 'Tb31yQIuBw'
    temp_reg = RegistrationBootstrap()
    temp_reg._identifier = identifier
    temp_reg.save()

    json_data = copy.deepcopy(FILING_HEADER)
    json_data['filing']['header']['name'] = filing_name
    json_data['filing']['header']['identifier'] = identifier
    del json_data['filing']['business']
    json_data['filing'][filing_name] = {
        'nameRequest': {
            'legalType': 'BEN'
        }
    }

    # Save the draft filing
    filing = factory_pending_filing(None, json_data)
    filing.temp_reg = identifier
    filing.payment_completion_date = datetime.utcnow()
    filing.effective_date = datetime.utcnow()
    if is_future_effective:
        filing.effective_date = datetime.add_business_days(filing.effective_date, 1)
    filing.save()

    # Make a request to retrieve the draft businesses
    rv = client.post('/api/v2/businesses/search',
                     json={'identifiers': [identifier]},
                     headers=create_header(jwt, [SYSTEM_ROLE]))

    assert rv.status_code == HTTPStatus.OK

    # Extract and assert on the draft entity
    draft_entities = rv.json.get('draftEntities', [])
    assert len(draft_entities) == 1

    draft_entity = draft_entities[0]
    if is_future_effective:
        assert draft_entity.get('effectiveDate') == filing.effective_date.isoformat()
    else:
        assert 'effectiveDate' not in draft_entity


def test_post_affiliated_businesses_unathorized(session, client, jwt):
    """Assert that the affiliated businesses endpoint unauthorized if not a system token."""
    rv = client.post('/api/v2/businesses/search',
                     json={'identifiers': ['CP1234567']},
                     headers=create_header(jwt, [STAFF_ROLE]))
    assert rv.status_code == HTTPStatus.UNAUTHORIZED


def test_post_affiliated_businesses_invalid(session, client, jwt):
    """Assert that the affiliated businesses endpoint bad request when identifiers not given."""
    rv = client.post('/api/v2/businesses/search',
                     json={},
                     headers=create_header(jwt, [SYSTEM_ROLE]))
    assert rv.status_code == HTTPStatus.BAD_REQUEST


def _create_affiliation_mapping_draft(identifier,
                                      filing_name='registration',
                                      legal_type=Business.LegalTypes.SOLE_PROP.value,
                                      nr_number=None,
                                      legal_name='Test NR Name'):
    """Create a draft filing with a temp registration for affiliation mapping tests."""
    temp_reg = RegistrationBootstrap()
    temp_reg._identifier = identifier
    temp_reg.save()

    json_data = copy.deepcopy(FILING_HEADER)
    json_data['filing']['header']['name'] = filing_name
    json_data['filing']['header']['identifier'] = identifier
    del json_data['filing']['business']
    json_data['filing'][filing_name] = {
        'nameRequest': {
            'legalType': legal_type
        }
    }

    if nr_number:
        json_data['filing'][filing_name]['nameRequest'] = {
            **json_data['filing'][filing_name]['nameRequest'],
            'nrNumber': nr_number,
            'legalName': legal_name
        }

    filing = factory_pending_filing(None, json_data)
    filing.temp_reg = identifier
    filing.save()


def test_post_affiliation_mappings_migrated_business_without_bootstrap(session, client, jwt):
    """Assert that direct business identifiers return a mapping even without bootstrap-linked filings."""
    identifier = 'BC1328381'
    business = factory_business_model(legal_name=identifier + 'name',
                           identifier=identifier,
                           founding_date=datetime.fromtimestamp(0, UTC),
                           last_ledger_timestamp=datetime.fromtimestamp(0, UTC),
                           last_modified=datetime.fromtimestamp(0, UTC),
                           fiscal_year_end_date=None,
                           tax_id=None,
                           dissolution_date=None,
                           legal_type=Business.LegalTypes.BCOMP.value)
    factory_filing(business,{'filing': {
        'header': {
            'name': 'lear_tombstone'
        }
    }}, filing_type='lear_tombstone')

    rv = client.post('/api/v2/businesses/search/affiliation_mappings',
                     json={'identifiers': [identifier]},
                     headers=create_header(jwt, [SYSTEM_ROLE]))

    assert rv.status_code == HTTPStatus.OK
    assert rv.json['count'] == 1
    assert rv.json['entityDetails'] == [{
        'identifier': identifier,
        'nrNumber': None,
        'bootstrapIdentifier': None
    }]


def test_post_affiliation_mappings_temp_identifier(session, client, jwt):
    """Assert that temp identifiers still resolve through the filing/bootstrap path."""
    identifier = 'Tb31yQIuC1'
    _create_affiliation_mapping_draft(identifier=identifier,
                                      filing_name='incorporationApplication',
                                      legal_type=Business.LegalTypes.BCOMP.value)

    rv = client.post('/api/v2/businesses/search/affiliation_mappings',
                     json={'identifiers': [identifier]},
                     headers=create_header(jwt, [SYSTEM_ROLE]))

    assert rv.status_code == HTTPStatus.OK
    assert rv.json['count'] == 1
    detail = rv.json['entityDetails'][0]
    assert detail['bootstrapIdentifier'] == identifier
    assert detail['nrNumber'] is None


def test_post_affiliation_mappings_nr_identifier(session, client, jwt):
    """Assert that NR identifiers still resolve through the filing/bootstrap path."""
    bootstrap_identifier = 'Tb31yQIuC2'
    nr_number = 'NR 1234567'
    _create_affiliation_mapping_draft(identifier=bootstrap_identifier,
                                      filing_name='registration',
                                      legal_type=Business.LegalTypes.SOLE_PROP.value,
                                      nr_number=nr_number,
                                      legal_name='Test NR Name')

    rv = client.post('/api/v2/businesses/search/affiliation_mappings',
                     json={'identifiers': [nr_number]},
                     headers=create_header(jwt, [SYSTEM_ROLE]))

    assert rv.status_code == HTTPStatus.OK
    assert rv.json['count'] == 1
    detail = rv.json['entityDetails'][0]
    assert detail['nrNumber'] == nr_number
    assert detail['bootstrapIdentifier'] == bootstrap_identifier


def test_post_affiliation_mappings_mixed_direct_and_nr_identifiers(session, client, jwt):
    """Assert that direct business and draft-backed NR lookups coexist in a single request."""
    business_identifier = 'BC7654321'
    nr_number = 'NR 1234568'
    bootstrap_identifier = 'Tb31yQIuC3'

    business = factory_business_model(legal_name=business_identifier + 'name',
                           identifier=business_identifier,
                           founding_date=datetime.fromtimestamp(0, UTC),
                           last_ledger_timestamp=datetime.fromtimestamp(0, UTC),
                           last_modified=datetime.fromtimestamp(0, UTC),
                           fiscal_year_end_date=None,
                           tax_id=None,
                           dissolution_date=None,
                           legal_type=Business.LegalTypes.BCOMP.value)
    
    factory_filing(business,{'filing': {
        'header': {
            'name': 'lear_tombstone'
        }
    }}, filing_type='lear_tombstone')

    _create_affiliation_mapping_draft(identifier=bootstrap_identifier,
                                      filing_name='registration',
                                      legal_type=Business.LegalTypes.SOLE_PROP.value,
                                      nr_number=nr_number,
                                      legal_name='Mixed NR Name')

    rv = client.post('/api/v2/businesses/search/affiliation_mappings',
                     json={'identifiers': [business_identifier, nr_number]},
                     headers=create_header(jwt, [SYSTEM_ROLE]))

    assert rv.status_code == HTTPStatus.OK
    assert rv.json['count'] == 2

    business_detail = next(
        detail for detail in rv.json['entityDetails']
        if detail['identifier'] == business_identifier
    )
    nr_detail = next(
        detail for detail in rv.json['entityDetails']
        if detail['nrNumber'] == nr_number
    )

    assert business_detail['bootstrapIdentifier'] is None
    assert business_detail['nrNumber'] is None
    assert nr_detail['bootstrapIdentifier'] == bootstrap_identifier


def test_post_affiliation_mappings_unauthorized(session, client, jwt):
    """Assert that the affiliation mappings endpoint is unauthorized for non-system tokens."""
    rv = client.post('/api/v2/businesses/search/affiliation_mappings',
                     json={'identifiers': ['BC1234567']},
                     headers=create_header(jwt, [STAFF_ROLE]))
    assert rv.status_code == HTTPStatus.UNAUTHORIZED


def test_post_affiliation_mappings_invalid(session, client, jwt):
    """Assert that the affiliation mappings endpoint is bad request when identifiers are not given."""
    rv = client.post('/api/v2/businesses/search/affiliation_mappings',
                     json={},
                     headers=create_header(jwt, [SYSTEM_ROLE]))
    assert rv.status_code == HTTPStatus.BAD_REQUEST


def test_get_could_file(session, client, jwt, monkeypatch):
    """Assert that the cold file is returned."""
    monkeypatch.setattr(
        'legal_api.services.flags.value',
        lambda flag, _user, _account_id: "changeOfLiquidators.appointLiquidator,changeOfLiquidators.ceaseLiquidator,changeOfLiquidators.changeAddressLiquidator,changeOfLiquidators.intentToLiquidate,changeOfLiquidators.liquidationReport,changeOfReceivers.amendReceiver,changeOfReceivers.appointReceiver,changeOfReceivers.ceaseReceiver,changeOfReceivers.changeAddressReceiver,dissolution.delay,transition"
        if flag == 'enabled-specific-filings' else ['reviewImportedData'] if flag == 'enable-new-feature' else {}
    )
    monkeypatch.setattr(
        'business_model.models.User.get_or_create_user_by_jwt',
        lambda _: None
    )
    identifier = 'BC0000001'
    rv = client.get('/api/v2/businesses/allowable/BC/ACTIVE',
                    headers=create_header(jwt, [STAFF_ROLE], identifier))

    expected = [
        {
            "displayName": "Admin Freeze",
            "name": "adminFreeze"
        },
        {
            "displayName": "Annual General Meeting (AGM) Extension Request",
            "name": "agmExtension"
        },
        {
            "displayName": "AGM Location Change",
            "name": "agmLocationChange"
        },
        {
            "displayName": "Alteration",
            "name": "alteration"
        },
        {
            "displayName": "Amalgamation Application (Regular)",
            "name": "amalgamationApplication",
            "type": "regular"
        },
        {
            "displayName": "Amalgamation Application Short-form (Vertical)",
            "name": "amalgamationApplication",
            "type": "vertical"
        },
        {
            "displayName": "Amalgamation Application Short-form (Horizontal)",
            "name": "amalgamationApplication",
            "type": "horizontal"
        },
        {
            "displayName": "Amalgamation Out",
            "name": "amalgamationOut"
        },
        {
            "displayName": "Annual Report",
            "name": "annualReport"
        },
        {
            "displayName": "Address Change",
            "name": "changeOfAddress"
        },
        {
            "displayName": "Director Change",
            "name": "changeOfDirectors"
        },
        {
            "displayName": "Notice of Appointment of Liquidator",
            "name": "changeOfLiquidators",
            "type": "appointLiquidator"
        },
        {
            "displayName": "Notice of Ceasing to Act as Liquidator",
            "name": "changeOfLiquidators",
            "type": "ceaseLiquidator"
        },
        {
            "displayName": "Notice of Change of Address of Liquidator and/or Liquidation Records Office",
            "name": "changeOfLiquidators",
            "type": "changeAddressLiquidator"
        },
        {
            "displayName": "Statement of Intent to Liquidate",
            "name": "changeOfLiquidators",
            "type": "intentToLiquidate"
        },
        {
            "displayName": "Liquidation Report",
            "name": "changeOfLiquidators",
            "type": "liquidationReport"
        },
        {
            "displayName": "Officer Change",
            "name": "changeOfOfficers"
        },
        {
            "displayName": "Amend Receiver Information",
            "name": "changeOfReceivers",
            "type": "amendReceiver"
        },
        {
            "displayName": "Notice of Appointment of Receiver or Receiver Manager",
            "name": "changeOfReceivers",
            "type": "appointReceiver"
        },
        {
            "displayName": "Notice of Ceasing to Act as Receiver or Receiver Manager",
            "name": "changeOfReceivers",
            "type": "ceaseReceiver"
        },
        {
            "displayName": "Notice of Receiver Change of Address Filing",
            "name": "changeOfReceivers",
            "type": "changeAddressReceiver"
        },
        {
            "displayName": "6-Month Consent to Amalgamate Out",
            "name": "consentAmalgamationOut"
        },
        {
            "displayName": "6-Month Consent to Continue Out",
            "name": "consentContinuationOut"
        },
        {
            "displayName": "Continuation Out",
            "name": "continuationOut"
        },
        {
            "displayName": "Register Correction Application",
            "name": "correction"
        },
        {
            "displayName": "Court Order",
            "name": "courtOrder"
        },
        {
            "displayName": "Voluntary Dissolution",
            "name": "dissolution",
            "type": "voluntary"
        },
        {
            "displayName": "Administrative Dissolution",
            "name": "dissolution",
            "type": "administrative"
        },
        {
            "displayName": "Delay of Dissolution",
            "name": "dissolution",
            "type": "delay"
        },
        {
            "displayName": "BC Limited Company Incorporation Application",
            "name": "incorporationApplication"
        },
        {
            "displayName": "Correction - Put Back Off",
            "name": "putBackOff",
        },
        {
            "displayName": "Registrar's Notation",
            "name": "registrarsNotation"
        },
        {
            "displayName": "Registrar's Order",
            "name": "registrarsOrder"
        },
        {
            "displayName": "Review Migrated Information",
            "name": "reviewImportedData"
        },
        {
            "displayName": "Post Restoration Transition Application",
            "name": "transition"
        },
        {
            "displayName": "Limited Restoration Extension Application",
            "name": "restoration",
            "type": "limitedRestorationExtension"
        },
        {
            "displayName": "Conversion to Full Restoration Application",
            "name": "restoration",
            "type": "limitedRestorationToFull"
        },
        {
            "displayName": "Notice of Withdrawal",
            "name": "noticeOfWithdrawal"
        }
    ]

    assert rv.status_code == HTTPStatus.OK
    assert rv.json['couldFile']
    assert rv.json['couldFile']['filing']
    assert rv.json['couldFile']['filing']['filingTypes']
    assert len(rv.json['couldFile']['filing']['filingTypes']) > 0
    assert rv.json['couldFile']['filing']['filingTypes'] == expected


@pytest.mark.parametrize('identifier, ar_reminder, status, message', [
    ('BC7654321', False, HTTPStatus.OK, None),
    ('BC7654321', True, HTTPStatus.OK, None),
    ('T7654321', False, HTTPStatus.OK, 'No information on temp registrations.'),
    ('BC1234567', False, HTTPStatus.NOT_FOUND, 'BC1234567 not found'),
])
def test_get_ar_reminder(session, client, jwt, identifier, ar_reminder, status, message):
    """Assert that get ar reminder returns expected value."""
    if identifier not in ('T7654321', 'BC1234567'):
        business = factory_business_model(legal_name='legal_name',
                            identifier=identifier,
                            founding_date=datetime.fromtimestamp(0, UTC),
                            last_ledger_timestamp=datetime.fromtimestamp(0, UTC),
                            last_modified=datetime.fromtimestamp(0, UTC),
                            fiscal_year_end_date=None,
                            tax_id=None,
                            dissolution_date=None)
        business.send_ar_ind = ar_reminder
        business.save()
    rv = client.get(f'/api/v2/businesses/{identifier}/ar-reminder',
                    headers=create_header(jwt, [STAFF_ROLE], identifier))

    assert rv.status_code == status
    if message is None:
        assert rv.json['arReminder'] == ar_reminder
    else:
        assert rv.json['message'] == message


@pytest.mark.parametrize('identifier, ar_reminder, status, message', [
    ('BC7654321', False, HTTPStatus.OK, 'arReminder flag updated'),
    ('BC7654321', True, HTTPStatus.OK, 'arReminder flag updated'),
    ('BC7654321', 'True', HTTPStatus.BAD_REQUEST, 'arReminder must be a boolean value'),
    ('BC7654321', 123, HTTPStatus.BAD_REQUEST, 'arReminder must be a boolean value'),
    ('T7654321', False, HTTPStatus.BAD_REQUEST, 'Cannot update ar reminder for temp registrations.'),
    ('BC1234567', False, HTTPStatus.NOT_FOUND, 'BC1234567 not found'),
])
def test_set_ar_reminder(session, mocker, client, jwt, identifier, ar_reminder, status, message):
    """Assert that temp registration returns 200."""
    mocker.patch('legal_api.services.permissions.PermissionService.check_user_permission', return_value=None)
    if identifier not in ('T7654321', 'BC1234567'):
        business = factory_business_model(legal_name='legal_name',
                            identifier=identifier,
                            founding_date=datetime.fromtimestamp(0, UTC),
                            last_ledger_timestamp=datetime.fromtimestamp(0, UTC),
                            last_modified=datetime.fromtimestamp(0, UTC),
                            fiscal_year_end_date=None,
                            tax_id=None,
                            dissolution_date=None)
        business.send_ar_ind = not ar_reminder
        business.save()
    rv = client.put(f'/api/v2/businesses/{identifier}/ar-reminder',
                    json={'arReminder': ar_reminder},
                    headers=create_header(jwt, [STAFF_ROLE], identifier))

    assert rv.status_code == status
    assert rv.json['message'] == message
    if message == 'arReminder flag updated':
        business = Business.find_by_identifier(identifier)
        assert business.send_ar_ind == ar_reminder


COLIN_SNAPSHOT = {
    'business': {'identifier': 'BC0870226', 'legalType': 'BC', 'legalName': '0870226 B.C. LTD.'},
    'parties': [],
    'offices': {},
    'shareClasses': [],
    'resolutions': []
}


def _mock_colin_snapshot(app, requests_mock, mocker, **response_kwargs):
    """Mock the colin-api snapshot call and the service token it needs."""
    cache.clear()  # cached snapshot responses would leak between tests
    mocker.patch('legal_api.services.colin.AccountService.get_bearer_token', return_value='service-token')
    return requests_mock.get(f"{app.config['COLIN_URL']}/businesses/BC0870226/snapshot", **response_kwargs)


@pytest.mark.parametrize('test_name, role, auth_roles', [
    ('staff', STAFF_ROLE, None),
    ('authorized public user', PUBLIC_USER, ['view']),
])
def test_get_businesses_colin_snapshot(app, session, client, jwt, mocker, requests_mock, test_name, role, auth_roles):
    """Assert the colin snapshot is passed through for an authorized user."""
    identifier = 'BC0870226'
    colin_mock = _mock_colin_snapshot(app, requests_mock, mocker, json=COLIN_SNAPSHOT)
    if auth_roles is not None:
        requests_mock.get(f"{app.config.get('AUTH_SVC_URL')}/entities/{identifier}/authorizations",
                          json={'roles': auth_roles})

    rv = client.get(f'/api/v2/businesses/{identifier}/colin-snapshot',
                    headers=create_header(jwt, [role], identifier))

    assert rv.status_code == HTTPStatus.OK
    assert rv.json == COLIN_SNAPSHOT
    assert colin_mock.call_count == 1
    assert colin_mock.last_request.headers['Authorization'] == 'Bearer service-token'


def test_get_businesses_colin_snapshot_unauthorized(app, session, client, jwt, mocker, requests_mock):
    """Assert a user without the view role cannot access the colin snapshot."""
    identifier = 'BC0870226'
    colin_mock = _mock_colin_snapshot(app, requests_mock, mocker, json=COLIN_SNAPSHOT)
    requests_mock.get(f"{app.config.get('AUTH_SVC_URL')}/entities/{identifier}/authorizations", json={'roles': []})

    rv = client.get(f'/api/v2/businesses/{identifier}/colin-snapshot',
                    headers=create_header(jwt, [PUBLIC_USER], identifier))

    assert rv.status_code == HTTPStatus.UNAUTHORIZED
    assert rv.json['message'] == f'You are not authorized to view business {identifier}.'
    assert not colin_mock.called


def test_get_businesses_colin_snapshot_lear_business(app, session, client, jwt, mocker, requests_mock):
    """Assert a business managed in LEAR is not served stale COLIN data."""
    identifier = 'BC0870226'
    factory_business(identifier)
    colin_mock = _mock_colin_snapshot(app, requests_mock, mocker, json=COLIN_SNAPSHOT)

    rv = client.get(f'/api/v2/businesses/{identifier}/colin-snapshot',
                    headers=create_header(jwt, [STAFF_ROLE], identifier))

    assert rv.status_code == HTTPStatus.NOT_FOUND
    assert rv.json['message'] == f'{identifier} is managed in the Business Registry.'
    assert not colin_mock.called


@pytest.mark.parametrize('test_name, colin_response_kwargs, expected_status, expected_message', [
    ('colin 404', {'status_code': HTTPStatus.NOT_FOUND, 'json': {'message': 'not found'}},
     HTTPStatus.NOT_FOUND, 'BC0870226 not found'),
    ('colin 500', {'status_code': HTTPStatus.INTERNAL_SERVER_ERROR, 'json': {}},
     HTTPStatus.INTERNAL_SERVER_ERROR, 'Unable to retrieve BC0870226 data from COLIN.'),
    ('colin down', {'exc': exceptions.ConnectTimeout},
     HTTPStatus.INTERNAL_SERVER_ERROR, 'Unable to retrieve BC0870226 data from COLIN.'),
    ('colin non-json body', {'text': '<html>bad gateway</html>'},
     HTTPStatus.INTERNAL_SERVER_ERROR, 'Unable to retrieve BC0870226 data from COLIN.'),
])
def test_get_businesses_colin_snapshot_colin_failures(app, session, client, jwt, mocker, requests_mock,
                                                      test_name, colin_response_kwargs,
                                                      expected_status, expected_message):
    """Assert colin not-found and failure responses map to the proxy's error responses."""
    identifier = 'BC0870226'
    _mock_colin_snapshot(app, requests_mock, mocker, **colin_response_kwargs)

    rv = client.get(f'/api/v2/businesses/{identifier}/colin-snapshot',
                    headers=create_header(jwt, [STAFF_ROLE], identifier))

    assert rv.status_code == expected_status
    assert rv.json['message'] == expected_message


@pytest.mark.parametrize('test_name, method, role, auth_roles, flag_on, expected', [
    ('get_unaffiliated', 'get', PUBLIC_USER, [], True, HTTPStatus.FORBIDDEN),
    ('get_affiliated', 'get', PUBLIC_USER, ['view'], True, HTTPStatus.OK),
    ('get_staff', 'get', STAFF_ROLE, [], True, HTTPStatus.OK),
    ('get_flag_off', 'get', PUBLIC_USER, [], False, HTTPStatus.OK),
    ('put_unaffiliated', 'put', PUBLIC_USER, [], True, HTTPStatus.FORBIDDEN),
    ('put_view_only', 'put', PUBLIC_USER, ['view'], True, HTTPStatus.FORBIDDEN),
    ('put_affiliated', 'put', PUBLIC_USER, ['view', 'edit'], True, HTTPStatus.OK),
    ('put_staff', 'put', STAFF_ROLE, [], True, HTTPStatus.OK),
    ('put_flag_off', 'put', PUBLIC_USER, [], False, HTTPStatus.OK),
])
def test_ar_reminder_authorization(app, session, client, jwt, monkeypatch, requests_mock,
                                   test_name, method, role, auth_roles, flag_on, expected):
    """Assert that the ar reminder is only read / updated by an authorized caller when authV2ArReminder is on."""
    mock_new_feature(monkeypatch, 'authV2ArReminder', flag_on)
    identifier = 'BC7654321'
    business = factory_business_model(legal_name='legal_name',
                                      identifier=identifier,
                                      founding_date=datetime.fromtimestamp(0, UTC),
                                      last_ledger_timestamp=datetime.fromtimestamp(0, UTC),
                                      last_modified=datetime.fromtimestamp(0, UTC),
                                      fiscal_year_end_date=None,
                                      tax_id=None,
                                      dissolution_date=None)
    business.send_ar_ind = True
    business.save()
    requests_mock.get(f"{app.config.get('AUTH_SVC_URL')}/entities/{identifier}/authorizations",
                      json={'roles': auth_roles})

    headers = create_header(jwt, [role], identifier)
    if method == 'get':
        rv = client.get(f'/api/v2/businesses/{identifier}/ar-reminder', headers=headers)
    else:
        rv = client.put(f'/api/v2/businesses/{identifier}/ar-reminder', json={'arReminder': False}, headers=headers)

    assert rv.status_code == expected
    assert Business.find_by_identifier(identifier).send_ar_ind is not (method == 'put' and expected == HTTPStatus.OK)


@pytest.mark.parametrize('test_name, role, expected_account_id', [
    ('system', SYSTEM_ROLE, '2468'),
    ('account_identity', ACCOUNT_IDENTITY, '2468'),
    ('staff', STAFF_ROLE, None),
    ('public_user', PUBLIC_USER, None),
])
def test_get_business_account_lookup_roles(app, session, client, jwt, requests_mock,
                                           test_name, role, expected_account_id):
    """Assert that ?account= only returns accountId to a system or account identity caller."""
    identifier = 'CP7654321'
    factory_business_model(legal_name='legal_name',
                           identifier=identifier,
                           founding_date=datetime.fromtimestamp(0, UTC),
                           last_ledger_timestamp=datetime.fromtimestamp(0, UTC),
                           last_modified=datetime.fromtimestamp(0, UTC))
    requests_mock.get(f"{app.config.get('AUTH_SVC_URL')}/entities/{identifier}/authorizations",
                      json={'roles': ['view']})

    with patch('legal_api.resources.v2.business.business.AccountService.get_account_by_affiliated_identifier',
               return_value={'orgs': [{'id': 2468}]}) as account_lookup:
        rv = client.get(f'/api/v2/businesses/{identifier}?account=2468',
                        headers=create_header(jwt, [role], identifier))

    assert rv.status_code == HTTPStatus.OK
    assert rv.json['business'].get('accountId') == expected_account_id
    assert account_lookup.called is bool(expected_account_id)


def test_get_business_auth_unavailable_unversioned_path(app, session, client, jwt, requests_mock):
    """Assert that an auth outage is a 503, not an unauthorized response, through the unversioned /api path."""
    identifier = 'CP7654321'
    factory_business_model(legal_name='legal_name',
                           identifier=identifier,
                           founding_date=datetime.fromtimestamp(0, UTC),
                           last_ledger_timestamp=datetime.fromtimestamp(0, UTC),
                           last_modified=datetime.fromtimestamp(0, UTC))
    requests_mock.get(f"{app.config.get('AUTH_SVC_URL')}/entities/{identifier}/authorizations",
                      exc=exceptions.ConnectionError)

    rv = client.get(f'/api/businesses/{identifier}',
                    headers=create_header(jwt, [PUBLIC_USER], identifier),
                    follow_redirects=True)

    assert rv.status_code == HTTPStatus.SERVICE_UNAVAILABLE
    assert rv.json == {'message': 'Authorization service is unavailable, please try again later.'}
