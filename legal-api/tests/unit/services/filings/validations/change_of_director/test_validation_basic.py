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
"""Test Change of Director basic validations."""
import copy
import random
from datetime import timezone
from http import HTTPStatus

import datedelta
import pytest
from freezegun import freeze_time

from business_common.utils import LegislationDatetime, datetime
from business_model.models import Address, Business, PartyRole
from legal_api.services.filings import validate
from tests.unit.models import factory_business, factory_party_role
from tests.unit.services.filings.validations import lists_are_equal
from registry_schemas.example_data import CHANGE_OF_DIRECTORS, FILING_HEADER


# Sentinel for cases whose blank/whitespace rule moved into business-schemas: the filing is now
# rejected by schema validation (HTTP 422) instead of the legal-api business check (HTTP 400).
SCHEMA_REJECTED = 'SCHEMA_REJECTED'


def assert_schema_rejected(err):
    """Assert the filing was rejected by schema validation."""
    assert err is not None
    assert err.code == HTTPStatus.UNPROCESSABLE_ENTITY


def setup_business_with_director(founding_date: datetime) -> tuple[Business, int]:
    """Create a coop with one active director and return the business and the director's party id."""
    business = factory_business(f'CP{random.randint(1000000, 9999999)}', founding_date)
    business.last_cod_date = founding_date
    business.save()

    address = {'streetAddress': '123 A St', 'addressCity': 'Vancouver', 'addressRegion': 'BC',
               'addressCountry': 'CA', 'postalCode': 'V5K0A1'}
    officer = {'firstName': 'Joe', 'lastName': 'Swanson', 'middleInitial': 'P',
               'partyType': 'person', 'organizationName': ''}
    role = factory_party_role(Address.create_address(address), Address.create_address(address), officer,
                              founding_date.date().isoformat(), None, PartyRole.RoleTypes.DIRECTOR)
    business.party_roles.append(role)
    business.save()
    return business, role.party_id


@pytest.mark.parametrize(
    'test_name, now, delivery_region_1, delivery_country_1, delivery_region_2, delivery_country_2, '
    'mailing_address_1, mailing_address_2, expected_code, expected_msg',
    [
        (
            'SUCCESS',
            datetime(2001, 8, 5, 12, 0, tzinfo=timezone.utc),
            'BC', 'CA', 'BC', 'CA',
            {"streetAddress": "123 A St", "addressCity": "Vancouver", "addressCountry": "CA", "postalCode": "V5K0A1"},
            {"streetAddress": "456 B St", "addressCity": "Victoria", "addressCountry": "CA", "postalCode": "V8W1C2"},
            None, None
        ),
        (
            'SUCCESS-NON_CA_COUNTRY',
            datetime(2001, 8, 5, 12, 0, tzinfo=timezone.utc),
            'AM', 'DE', 'AM', 'DE',
            {"streetAddress": "123 A St", "addressCity": "Vancouver", "addressCountry": "CA", "postalCode": "V5K0A1"},
            {"streetAddress": "456 B St", "addressCity": "Victoria", "addressCountry": "CA", "postalCode": "V8W1C2"},
            None, None
        ),
        (
            'Director[1] Nonsense Country',
            datetime(2001, 8, 5, 12, 0, tzinfo=timezone.utc),
            'BC', 'CA', 'BC', 'nonsense',
            {"streetAddress": "123 A St", "addressCity": "Vancouver", "addressCountry": "CA", "postalCode": "V5K0A1"},
            {"streetAddress": "456 B St", "addressCity": "Victoria", "addressCountry": "CA", "postalCode": "V8W1C2"},
            HTTPStatus.BAD_REQUEST, [
                {'error': 'Address Country must resolve to a valid ISO-2 country.',
                 'path': '/filing/changeOfDirectors/directors/1/deliveryAddress/addressCountry'}
            ]
        ),
        (
            'Mailing Address missing streetAddress',
            datetime(2001, 8, 5, 12, 0, tzinfo=timezone.utc),
            'BC', 'CA', 'BC', 'CA',
            {"streetAddress": "", "addressCity": "Vancouver", "addressCountry": "CA", "postalCode": "V5K0A1"},
            {"streetAddress": "456 B St", "addressCity": "Victoria", "addressCountry": "CA", "postalCode": "V8W1C2"},
            HTTPStatus.UNPROCESSABLE_ENTITY, SCHEMA_REJECTED
        ),
        (
            'Mailing Address missing addressCity',
            datetime(2001, 8, 5, 12, 0, tzinfo=timezone.utc),
            'BC', 'CA', 'BC', 'CA',
            {"streetAddress": "123 A St", "addressCity": "", "addressCountry": "CA", "postalCode": "V5K0A1"},
            {"streetAddress": "456 B St", "addressCity": "Victoria", "addressCountry": "CA", "postalCode": "V8W1C2"},
            HTTPStatus.UNPROCESSABLE_ENTITY, SCHEMA_REJECTED
        ),
        (
            'Mailing Address missing addressCountry',
            datetime(2001, 8, 5, 12, 0, tzinfo=timezone.utc),
            'BC', 'CA', 'BC', 'CA',
            {"streetAddress": "123 A St", "addressCity": "Vancouver", "addressCountry": "", "postalCode": "V5K0A1"},
            {"streetAddress": "456 B St", "addressCity": "Victoria", "addressCountry": "CA", "postalCode": "V8W1C2"},
            HTTPStatus.UNPROCESSABLE_ENTITY, SCHEMA_REJECTED
        ),
        (
            'Mailing Address missing postalCode',
            datetime(2001, 8, 5, 12, 0, tzinfo=timezone.utc),
            'BC', 'CA', 'BC', 'CA',
            {"streetAddress": "123 A St", "addressCity": "Vancouver", "addressCountry": "CA", "postalCode": ""},
            {"streetAddress": "456 B St", "addressCity": "Victoria", "addressCountry": "CA", "postalCode": "V8W1C2"},
            HTTPStatus.BAD_REQUEST, [
                {'error': 'Postal code is required.',
                 'path': '/filing/changeOfDirectors/directors/0/mailingAddress/postalCode'}
            ]
        ),
    ]
)
def test_validate_cod_basic(session, test_name, now,
                            delivery_region_1, delivery_country_1, delivery_region_2, delivery_country_2,
                            mailing_address_1, mailing_address_2,
                            expected_code, expected_msg):
    """Assert that a basic COD can be validated."""
    # setup
    founding_date = now - datedelta.YEAR
    business, party_id = setup_business_with_director(founding_date)
    identifier = business.identifier

    # convert 'now' to an effective date with 0 time in the legislation timezone, same as the UI does
    effective_date = LegislationDatetime.as_legislation_timezone(now)
    effective_date = effective_date.replace(hour=0, minute=0, second=0, microsecond=0)
    effective_date = LegislationDatetime.as_utc_timezone(effective_date)

    f = copy.deepcopy(FILING_HEADER)
    f['filing']['header']['date'] = now.date().isoformat()
    f['filing']['header']['effectiveDate'] = effective_date.isoformat()
    f['filing']['header']['name'] = 'changeOfDirectors'
    f['filing']['business']['identifier'] = identifier

    cod = copy.deepcopy(CHANGE_OF_DIRECTORS)
    cod['directors'][0]['deliveryAddress']['addressCountry'] = delivery_country_1
    cod['directors'][0]['deliveryAddress']['addressRegion'] = delivery_region_1
    cod['directors'][1]['deliveryAddress']['addressCountry'] = delivery_country_2
    cod['directors'][1]['deliveryAddress']['addressRegion'] = delivery_region_2

    cod['directors'][0]['mailingAddress'] = mailing_address_1
    cod['directors'][1]['mailingAddress'] = mailing_address_2
    for director in cod['directors']:
        director['officer']['id'] = party_id

    f['filing']['changeOfDirectors'] = cod

    # perform test
    with freeze_time(now):
        err = validate(business, f)
        if err:
            print(err.msg)

    # validate outcomes
    if expected_msg == SCHEMA_REJECTED:
        assert_schema_rejected(err)
    elif expected_code:
        assert err.code == expected_code
        assert lists_are_equal(err.msg, expected_msg)
    else:
        assert err is None

@pytest.mark.parametrize(
    'test_name, delivery_address, mailing_address, expected_code, expected_msg',
    [
        (
            'SUCCESS',
            {"streetAddress": "123 A St", "addressCity": "Vancouver", "addressCountry": "CA", "postalCode": "V5K0A1"},
            {"streetAddress": "123 A St", "addressCity": "Vancouver", "addressCountry": "CA", "postalCode": "V5K0A1"},
            None, None
        ),
        (
            'FAIL - deliveryAddress streetAddress with leading whitespace',
            {"streetAddress": " 123 A St", "addressCity": "Vancouver", "addressCountry": "CA", "postalCode": "V8W1C2"},
            {"streetAddress": "456 B St", "addressCity": "Victoria", "addressCountry": "CA", "postalCode": "V8W1C2"},
            HTTPStatus.UNPROCESSABLE_ENTITY, SCHEMA_REJECTED
        ),
        (
            'FAIL - deliveryAddress streetAddress with trailing whitespace',
            {"streetAddress": "123 A St ", "addressCity": "Vancouver", "addressCountry": "CA", "postalCode": "V8W1C2"},
            {"streetAddress": "456 B St", "addressCity": "Victoria", "addressCountry": "CA", "postalCode": "V8W1C2"},
            HTTPStatus.UNPROCESSABLE_ENTITY, SCHEMA_REJECTED
        ),
        (
            'FAIL - deliveryAddress streetAddress with only whitespace',
            {"streetAddress": "   ", "addressCity": "Vancouver", "addressCountry": "CA", "postalCode": "V8W1C2"},
            {"streetAddress": "456 B St", "addressCity": "Victoria", "addressCountry": "CA", "postalCode": "V8W1C2"},
            HTTPStatus.UNPROCESSABLE_ENTITY, SCHEMA_REJECTED
        ),
        (
            'FAIL - deliveryAddress addressCity with leading/trailing whitespace',
            {"streetAddress": "123 A St", "addressCity": " Vancouver ", "addressCountry": "CA", "postalCode": "V8W1C2"},
            {"streetAddress": "456 B St", "addressCity": "Victoria", "addressCountry": "CA", "postalCode": "V8W1C2"},
            HTTPStatus.UNPROCESSABLE_ENTITY, SCHEMA_REJECTED
        ),
        (
            'FAIL - deliveryAddress addressCountry with leading/trailing whitespace',
            {"streetAddress": "123 A St", "addressCity": "Vancouver", "addressCountry": " CA ", "postalCode": "V8W1C2"},
            {"streetAddress": "456 B St", "addressCity": "Victoria", "addressCountry": "CA", "postalCode": "V8W1C2"},
            HTTPStatus.UNPROCESSABLE_ENTITY, SCHEMA_REJECTED
        ),
        (
            'FAIL - deliveryAddress postalCode with leading/trailing whitespace',
            {"streetAddress": "123 A St", "addressCity": "Vancouver", "addressCountry": "CA", "postalCode": " V8W1C2 "},
            {"streetAddress": "456 B St", "addressCity": "Victoria", "addressCountry": "CA", "postalCode": "V8W1C2"},
            HTTPStatus.BAD_REQUEST, [
                {'error': 'postalCode cannot start or end with whitespace.',
                 'path': '/filing/changeOfDirectors/directors/0/deliveryAddress/postalCode'},
                {'error': "Postal code must follow Canadian format, e.g. 'A1A 1A1' or 'A1A1A1'.",
                 'path': '/filing/changeOfDirectors/directors/0/deliveryAddress/postalCode'},
            ]
        ),
        (
            'FAIL - mailingAddress streetAddress with leading/trailing whitespace',
            {"streetAddress": "123 A St", "addressCity": "Vancouver", "addressCountry": "CA", "postalCode": "V8W1C2"},
            {"streetAddress": " 456 B St ", "addressCity": "Victoria", "addressCountry": "CA", "postalCode": "V8W1C2"},
            HTTPStatus.UNPROCESSABLE_ENTITY, SCHEMA_REJECTED
        ),
        (
            'FAIL - mailingAddress addressCity with leading/trailing whitespace',
            {"streetAddress": "123 A St", "addressCity": "Vancouver", "addressCountry": "CA", "postalCode": "V8W1C2"},
            {"streetAddress": "456 B St", "addressCity": " Victoria ", "addressCountry": "CA", "postalCode": "V8W1C2"},
            HTTPStatus.UNPROCESSABLE_ENTITY, SCHEMA_REJECTED
        ),
        (
            'FAIL - mailingAddress addressCountry with leading/trailing whitespace',
            {"streetAddress": "123 A St", "addressCity": "Vancouver", "addressCountry": "CA", "postalCode": "V8W1C2"},
            {"streetAddress": "456 B St", "addressCity": "Victoria", "addressCountry": " CA ", "postalCode": "V8W1C2"},
            HTTPStatus.UNPROCESSABLE_ENTITY, SCHEMA_REJECTED
        ),
        (
            'FAIL - mailingAddress postalCode with leading/trailing whitespace',
            {"streetAddress": "123 A St", "addressCity": "Vancouver", "addressCountry": "CA", "postalCode": "V8W1C2"},
            {"streetAddress": "456 B St", "addressCity": "Victoria", "addressCountry": "CA", "postalCode": " V8W1C2 "},
            HTTPStatus.BAD_REQUEST, [
                {'error': 'postalCode cannot start or end with whitespace.',
                 'path': '/filing/changeOfDirectors/directors/0/mailingAddress/postalCode'},
                {'error': "Postal code must follow Canadian format, e.g. 'A1A 1A1' or 'A1A1A1'.",
                 'path': '/filing/changeOfDirectors/directors/0/mailingAddress/postalCode'}
            ]
        ),
        (
            'FAIL - multiple fields with leading/trailing whitespace',
            {"streetAddress": "123 A St", "addressCity": "Vancouver", "addressCountry": "CA", "postalCode": " V8W1C2 "},
            {"streetAddress": "456 B St", "addressCity": "Victoria", "addressCountry": "CA", "postalCode": " V8W1C2 "},
            HTTPStatus.BAD_REQUEST, [
                {'error': 'postalCode cannot start or end with whitespace.',
                 'path': '/filing/changeOfDirectors/directors/0/deliveryAddress/postalCode'},
                {'error': "Postal code must follow Canadian format, e.g. 'A1A 1A1' or 'A1A1A1'.",
                 'path': '/filing/changeOfDirectors/directors/0/deliveryAddress/postalCode'},
                {'error': 'postalCode cannot start or end with whitespace.',
                 'path': '/filing/changeOfDirectors/directors/0/mailingAddress/postalCode'},
                {'error': "Postal code must follow Canadian format, e.g. 'A1A 1A1' or 'A1A1A1'.",
                 'path': '/filing/changeOfDirectors/directors/0/mailingAddress/postalCode'}
            ]
        ),
    ]
)
def test_validate_whitespace_cod_address_fields(session, test_name,
                            delivery_address, mailing_address,
                            expected_code, expected_msg):
    """Validate that directors' address fields cannot contain leading or trailing whitespace."""
    # setup
    now = datetime(2025, 1, 1, tzinfo=timezone.utc)
    founding_date = now - datedelta.YEAR
    business, party_id = setup_business_with_director(founding_date)
    identifier = business.identifier

    f = copy.deepcopy(FILING_HEADER)
    f["filing"]["header"]["date"] = now.date().isoformat()
    f["filing"]["header"]["effectiveDate"] = now.isoformat()
    f["filing"]["header"]["name"] = "changeOfDirectors"
    f["filing"]["business"]["identifier"] = identifier

    cod = copy.deepcopy(CHANGE_OF_DIRECTORS)

    cod['directors'][0]['deliveryAddress'] = delivery_address
    cod['directors'][0]['mailingAddress'] = mailing_address
    for director in cod['directors']:
        director['officer']['id'] = party_id

    f['filing']['changeOfDirectors'] = cod

    # perform test
    with freeze_time(now):
        err = validate(business, f)
        if err:
            print(err.msg)

    # validate outcomes
    if expected_msg == SCHEMA_REJECTED:
        assert_schema_rejected(err)
    elif expected_code:
        assert err.code == expected_code
        assert lists_are_equal(err.msg, expected_msg)
    else:
        assert err is None
