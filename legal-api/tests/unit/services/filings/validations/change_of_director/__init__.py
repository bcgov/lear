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
"""Test Suite for the Change of Director filing validations."""
import copy

from business_common.utils import LegislationDatetime, datetime
from business_model.models import Address, Business, PartyRole
from registry_schemas.example_data import FILING_HEADER
from tests.unit.models import factory_business, factory_party_role

VALID_ADDRESS = {
    'streetAddress': '123 A St',
    'addressCity': 'Vancouver',
    'addressRegion': 'BC',
    'addressCountry': 'CA',
    'postalCode': 'V5K0A1'
}

DIRECTOR_OFFICER = {
    'firstName': 'Joe',
    'lastName': 'Swanson',
    'middleInitial': 'P',
    'partyType': 'person',
    'organizationName': ''
}


def setup_business(identifier: str,
                   founding_date: datetime,
                   legal_type: str = Business.LegalTypes.COOP.value,
                   last_cod_date: datetime = None) -> Business:
    """Create a business whose last COD date defaults to its founding date."""
    business = factory_business(identifier, founding_date, None, legal_type)
    business.last_cod_date = last_cod_date or founding_date
    business.save()
    return business


def add_director(business: Business, appointment_date: str, cessation_date: str = None) -> int:
    """Add a director role to the business and return the party id."""
    role = factory_party_role(
        Address.create_address(VALID_ADDRESS),
        Address.create_address(VALID_ADDRESS),
        DIRECTOR_OFFICER,
        appointment_date,
        cessation_date,
        PartyRole.RoleTypes.DIRECTOR)
    business.party_roles.append(role)
    business.save()
    return role.party_id


def build_cod_filing(identifier: str, cod: dict, now: datetime = None) -> dict:
    """Build a changeOfDirectors filing envelope effective at the start of the given day, as the UI does."""
    now = now or datetime.utcnow()
    effective_date = LegislationDatetime.as_legislation_timezone(now)
    effective_date = effective_date.replace(hour=0, minute=0, second=0, microsecond=0)
    effective_date = LegislationDatetime.as_utc_timezone(effective_date)

    filing = copy.deepcopy(FILING_HEADER)
    filing['filing']['header']['date'] = now.date().isoformat()
    filing['filing']['header']['effectiveDate'] = effective_date.isoformat()
    filing['filing']['header']['name'] = 'changeOfDirectors'
    filing['filing']['business']['identifier'] = identifier
    filing['filing']['changeOfDirectors'] = cod
    return filing
