# Copyright © 2026 Province of British Columbia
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
"""Test Change of Director officer id validations for the legacy directors shape."""
import copy
import random
from http import HTTPStatus

import datedelta
import pytest

from business_common.utils import LegislationDatetime, datetime
from business_model.models import Address, Business, PartyRole
from legal_api.services.filings import validate
from registry_schemas.example_data import CHANGE_OF_DIRECTORS, FILING_HEADER
from tests.unit.models import factory_business, factory_party_role
from tests.unit.services.filings.validations import lists_are_equal

VALID_ADDRESS = {
    'streetAddress': '123 A St',
    'addressCity': 'Vancouver',
    'addressRegion': 'BC',
    'addressCountry': 'CA',
    'postalCode': 'V5K0A1'
}

ID_REQUIRED = 'Director id is required for an existing director.'
ID_NOT_INTEGER = 'Director id must be an integer.'
ID_NOT_ACTIVE = 'Director id does not match an active director of this business.'


def _setup_business() -> Business:
    """Create a coop founded well in the past."""
    founding_date = datetime.utcnow() - datedelta.datedelta(years=10)
    business = factory_business(f'CP{random.randint(1000000, 9999999)}', founding_date)
    business.last_cod_date = founding_date
    business.save()
    return business


def _add_director(business: Business, cessation_date: str | None = None) -> int:
    """Add a director to the business and return the party id."""
    officer = {
        'firstName': 'Joe',
        'lastName': 'Swanson',
        'middleInitial': 'P',
        'partyType': 'person',
        'organizationName': ''
    }
    role = factory_party_role(
        Address.create_address(VALID_ADDRESS),
        Address.create_address(VALID_ADDRESS),
        officer,
        (datetime.utcnow() - datedelta.datedelta(years=5)).date().isoformat(),
        cessation_date,
        PartyRole.RoleTypes.DIRECTOR)
    business.party_roles.append(role)
    business.save()
    return role.party_id


def _director(actions: list, party_id=None, cessation_date: str | None = None) -> dict:
    """Return an example director with the given actions and officer id."""
    director = copy.deepcopy(CHANGE_OF_DIRECTORS['directors'][1])
    director['deliveryAddress'] = copy.deepcopy(VALID_ADDRESS)
    director['mailingAddress'] = copy.deepcopy(VALID_ADDRESS)
    director['actions'] = actions
    director['cessationDate'] = cessation_date
    if party_id is not None:
        director['officer']['id'] = party_id
    return director


def _build_filing(business: Business, directors: list, source: str | None = None) -> dict:
    """Build a changeOfDirectors filing envelope with a valid effective date."""
    now = datetime.utcnow()
    effective_date = LegislationDatetime.as_legislation_timezone(now)
    effective_date = effective_date.replace(hour=0, minute=0, second=0, microsecond=0)
    effective_date = LegislationDatetime.as_utc_timezone(effective_date)

    filing = copy.deepcopy(FILING_HEADER)
    filing['filing']['header']['date'] = now.date().isoformat()
    filing['filing']['header']['effectiveDate'] = effective_date.isoformat()
    filing['filing']['header']['name'] = 'changeOfDirectors'
    if source:
        filing['filing']['header']['source'] = source
    filing['filing']['business']['identifier'] = business.identifier
    filing['filing']['changeOfDirectors'] = {'directors': directors}
    return filing


@pytest.mark.parametrize(
    'test_name, actions, id_case, expected_error',
    [
        ('appointed director needs no id', ['appointed'], 'missing', None),
        ('edited director without id', ['addressChanged'], 'missing', ID_REQUIRED),
        ('ceased director without id', ['ceased'], 'missing', ID_REQUIRED),
        ('unchanged director without id', [], 'missing', ID_REQUIRED),
        ('id as a string', ['addressChanged'], 'string', ID_NOT_INTEGER),
        ('id as a boolean', ['addressChanged'], 'bool', ID_NOT_INTEGER),
        ('unknown id', ['addressChanged'], 'unknown', ID_NOT_ACTIVE),
        ('id of a ceased director', ['addressChanged'], 'ceased', ID_NOT_ACTIVE),
        ('id of another business director', ['addressChanged'], 'other business', ID_NOT_ACTIVE),
        ('edited director with its id', ['addressChanged'], 'active', None),
        ('ceased director with its id', ['ceased'], 'active', None),
        ('unchanged director with its id', [], 'active', None),
    ]
)
def test_validate_cod_director_ids(session, test_name, actions, id_case, expected_error):
    """Assert existing directors must carry the integer id of an active director."""
    business = _setup_business()
    active_id = _add_director(business)
    ceased_id = _add_director(business, cessation_date=(datetime.utcnow() - datedelta.YEAR).date().isoformat())
    other_business_id = _add_director(_setup_business())
    party_id = {
        'missing': None,
        'string': str(active_id),
        'bool': True,
        'unknown': active_id + other_business_id + 999999,
        'ceased': ceased_id,
        'other business': other_business_id,
        'active': active_id
    }[id_case]
    cessation_date = LegislationDatetime.datenow().isoformat() if 'ceased' in actions else None

    filing = _build_filing(business, [_director(actions, party_id, cessation_date)])

    err = validate(business, filing)
    if err:
        print(err.msg)

    if expected_error:
        assert err.code == HTTPStatus.BAD_REQUEST
        assert lists_are_equal(err.msg, [{
            'error': expected_error,
            'path': '/filing/changeOfDirectors/directors/0/officer/id'
        }])
    else:
        assert err is None


def test_validate_cod_director_ids_reports_each_director(session):
    """Assert the error path points at the director that is missing the id."""
    business = _setup_business()
    active_id = _add_director(business)

    filing = _build_filing(business, [
        _director(['addressChanged'], active_id),
        _director(['appointed']),
        _director(['addressChanged'])
    ])

    err = validate(business, filing)

    assert err.code == HTTPStatus.BAD_REQUEST
    assert lists_are_equal(err.msg, [{
        'error': ID_REQUIRED,
        'path': '/filing/changeOfDirectors/directors/2/officer/id'
    }])


def test_validate_cod_director_ids_skipped_for_colin_source(session):
    """Assert COLIN-sourced filings, which the filer matches by name, need no ids."""
    business = _setup_business()
    _add_director(business)

    filing = _build_filing(business, [_director(['addressChanged'])], source='COLIN')

    err = validate(business, filing)
    if err:
        print(err.msg)

    assert err is None
