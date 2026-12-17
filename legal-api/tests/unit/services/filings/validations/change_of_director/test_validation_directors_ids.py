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
from business_model.models import Business
from legal_api.services.filings import validate
from registry_schemas.example_data import CHANGE_OF_DIRECTORS
from tests.unit.services.filings.validations import lists_are_equal
from tests.unit.services.filings.validations.change_of_director import (
    VALID_ADDRESS,
    add_director,
    build_cod_filing,
    setup_business,
)

pytestmark = pytest.mark.usefixtures("authorized_filing_validation_user")

FOUNDING_DATE = datetime.utcnow() - datedelta.datedelta(years=10)
APPOINTMENT_DATE = (datetime.utcnow() - datedelta.datedelta(years=5)).date().isoformat()

ID_REQUIRED = 'Director id is required for an existing director.'
ID_NOT_INTEGER = 'Director id must be an integer.'
ID_NOT_ACTIVE = 'Director id does not match a director active on the effective date.'
ALREADY_CEASED = 'Director is already ceased and the cessation date cannot be changed.'


def _setup_business() -> Business:
    return setup_business(f'CP{random.randint(1000000, 9999999)}', FOUNDING_DATE)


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


@pytest.mark.parametrize(
    'test_name, actions, id_case, expected_error',
    [
        ('appointed director needs no id', ['appointed'], 'missing', None),
        ('edited director without id', ['addressChanged'], 'missing', ID_REQUIRED),
        ('ceased director without id', ['ceased'], 'missing', ID_REQUIRED),
        ('unchanged director without id is not checked', [], 'missing', None),
        ('id as a numeric string', ['addressChanged'], 'string', None),
        ('id as text', ['addressChanged'], 'text', ID_NOT_INTEGER),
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
    """Assert changed or ceased directors must carry the id of an active director."""
    business = _setup_business()
    active_id = add_director(business, APPOINTMENT_DATE)
    ceased_id = add_director(business, APPOINTMENT_DATE, (datetime.utcnow() - datedelta.YEAR).date().isoformat())
    other_business_id = add_director(_setup_business(), APPOINTMENT_DATE)
    party_id = {
        'missing': None,
        'string': str(active_id),
        'text': 'abc',
        'bool': True,
        'unknown': active_id + other_business_id + 999999,
        'ceased': ceased_id,
        'other business': other_business_id,
        'active': active_id
    }[id_case]
    cessation_date = LegislationDatetime.datenow().isoformat() if 'ceased' in actions else None

    filing = build_cod_filing(business.identifier, {'directors': [_director(actions, party_id, cessation_date)]})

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
    active_id = add_director(business, APPOINTMENT_DATE)

    filing = build_cod_filing(business.identifier, {'directors': [
        _director(['addressChanged'], active_id),
        _director(['appointed']),
        _director(['addressChanged'])
    ]})

    err = validate(business, filing)

    assert err.code == HTTPStatus.BAD_REQUEST
    assert lists_are_equal(err.msg, [{
        'error': ID_REQUIRED,
        'path': '/filing/changeOfDirectors/directors/2/officer/id'
    }])


def test_validate_cod_director_ids_skipped_for_colin_source(session):
    """Assert COLIN-sourced filings, which the filer matches by name, need no ids."""
    business = _setup_business()
    add_director(business, APPOINTMENT_DATE)

    filing = build_cod_filing(business.identifier, {'directors': [_director(['addressChanged'])]})
    filing['filing']['header']['source'] = 'COLIN'

    err = validate(business, filing)
    if err:
        print(err.msg)

    assert err is None


@pytest.mark.parametrize(
    'test_name, actions, id_case, expected_error, error_field',
    [
        ('edit a director ceased after the effective date', ['addressChanged'], 'future ceased', None, None),
        ('cease a director ceased after the effective date', ['ceased'], 'future ceased', ALREADY_CEASED,
         'cessationDate'),
        ('edit a director ceased before the effective date', ['addressChanged'], 'past ceased', ID_NOT_ACTIVE,
         'officer/id'),
        ('edit a director appointed after the effective date', ['addressChanged'], 'later appointed', ID_NOT_ACTIVE,
         'officer/id'),
    ]
)
def test_validate_cod_director_ids_back_dated(session, test_name, actions, id_case, expected_error, error_field):
    """Assert a back-dated filing may edit, but not cease again, a director ceased after its effective date."""
    business = _setup_business()
    effective = datetime.utcnow() - datedelta.YEAR
    one_month_ago = (datetime.utcnow() - datedelta.MONTH).date().isoformat()
    two_years_ago = (datetime.utcnow() - datedelta.datedelta(years=2)).date().isoformat()
    party_id = {
        'future ceased': add_director(business, APPOINTMENT_DATE, one_month_ago),
        'past ceased': add_director(business, APPOINTMENT_DATE, two_years_ago),
        'later appointed': add_director(business, one_month_ago)
    }[id_case]
    cessation_date = None
    if 'ceased' in actions:
        cessation_date = LegislationDatetime.as_legislation_timezone(effective).date().isoformat()

    filing = build_cod_filing(business.identifier,
                              {'directors': [_director(actions, party_id, cessation_date)]},
                              now=effective)

    err = validate(business, filing)
    if err:
        print(err.msg)

    if expected_error:
        assert err.code == HTTPStatus.BAD_REQUEST
        assert lists_are_equal(err.msg, [{
            'error': expected_error,
            'path': f'/filing/changeOfDirectors/directors/0/{error_field}'
        }])
    else:
        assert err is None
