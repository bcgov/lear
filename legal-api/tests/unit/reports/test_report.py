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

"""Test-Suite to ensure that the Report class is working as expected."""
import copy
from contextlib import suppress
from datetime import UTC, datetime, timedelta
from http import HTTPStatus
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest
from flask import current_app

from business_common.utils.legislation_datetime import LegislationDatetime
from business_model.models import Business, PartyRole, Review, ReviewResult, ReviewStatus, db
from business_model.models.db import VersioningProxy
from legal_api.exceptions import BusinessException
from legal_api.reports.document_service import DocumentService
from legal_api.reports.report import Report
from registry_schemas.example_data import (
    AGM_EXTENSION,
    AGM_LOCATION_CHANGE,
    ALTERATION_FILING_TEMPLATE,
    AMALGAMATION_APPLICATION,
    ANNUAL_REPORT,
    CHANGE_OF_ADDRESS,
    CHANGE_OF_DIRECTORS,
    CHANGE_OF_DIRECTORS_MAILING,
    CHANGE_OF_LIQUIDATORS,
    CHANGE_OF_NAME,
    CONTINUATION_IN,
    CONTINUATION_IN_RELATIONSHIPS,
    CORP_CHANGE_OF_ADDRESS,
    CORRECTION_COMBINED_AR,
    DISSOLUTION,
    FILING_HEADER,
    NOTICE_OF_WITHDRAWAL,
    RESTORATION,
    INCORPORATION_FILING_TEMPLATE,
    SPECIAL_RESOLUTION,
    TRANSITION_FILING_TEMPLATE,
)
from tests.unit.models import factory_address, factory_business, factory_business_office, factory_completed_filing, factory_party_role, factory_pending_filing
from legal_api.reports.utils import ColinService


def create_report(identifier, entity_type, report_type, filing_type, template):
    """Create an instance of the Report class."""
    if template.get('filing'):
        filing_json = copy.deepcopy(template)
    else:
        filing_json = copy.deepcopy(FILING_HEADER)
        filing_json['filing'][f'{filing_type}'] = copy.deepcopy(template)
    filing_json['filing']['business']['identifier'] = identifier
    filing_json['filing']['business']['legalType'] = entity_type
    filing_json['filing']['header']['name'] = filing_type

    business = factory_business(identifier=identifier, entity_type=entity_type)
    if report_type == 'correction':
        original_filing_json = copy.deepcopy(filing_json)
        original_filing_json['filing']['header']['name'] = filing_json['filing']['correction']['correctedFilingType']
        del original_filing_json['filing']['correction']
        original_filing = factory_completed_filing(business, original_filing_json)
        filing_json['filing']['correction']['correctedFilingId'] = original_filing.id
    if report_type == 'specialResolution' and filing_type != 'specialResolution':
        # coop dissolutions carry the resolution in a specialResolution section under the filing
        filing_json['filing']['specialResolution'] = SPECIAL_RESOLUTION
    filing = factory_completed_filing(business, filing_json)

    report = Report(filing)
    report._business = business
    report._report_key = report_type
    if report._report_key == 'correction':
        report._report_key = report._filing.filing_json['filing']['correction']['correctedFilingType']

    return report


def populate_business_info_to_filing(report):
    """Assert _populate_business_info_to_filing works as expected."""
    report._populate_business_info_to_filing(report._filing, report._business)
    filing_json = report._filing.filing_json
    assert filing_json['filing']['business']['formatted_founding_date_time']
    assert filing_json['filing']['business']['formatted_founding_date']


def set_dates(report):
    """Assert _set_dates works as expected."""
    filing_json = report._filing.filing_json
    report._set_dates(filing_json)
    assert filing_json['filing_date_time']
    assert filing_json['effective_date_time']
    assert filing_json['effective_date']
    assert filing_json['recognition_date_time']
    # TODO: figure out why this fails and improve test/code
    # if report._report_key == 'annualReport':
    #     assert filing_json['agm_date']
    # if report_type == 'correction':
    #     assert filing_json['original_filing_date_time']


def substitute_template_parts(report):
    """Assert _substitute_template_parts works as expected."""
    template_path = current_app.config.get('REPORT_TEMPLATE_PATH')
    template_code = Path(f'{template_path}/{report._get_template_filename()}').read_text()
    # substitute template parts
    template_code = report._substitute_template_parts(template_code)
    assert template_code


def set_description(report):
    """Assert _set_description works as expected."""
    filing_json = report._filing.filing_json
    report._set_description(filing_json)
    assert filing_json.get('entityDescription')


def set_registrar_info(report):
    """Assert _set_registrar_info works as expected."""
    filing_json = report._filing.filing_json
    report._set_registrar_info(filing_json)
    assert filing_json.get('registrarInfo')


def set_tax_id(report):
    """Assert _set_tax_id works as expected."""
    filing_json = report._filing.filing_json
    report._set_tax_id(filing_json)
    assert filing_json.get('taxId')


def set_addresses(report, mocker):
    """Assert _set_addresses works as expected."""
    filing_json = report._filing.filing_json
    
    previous_filing_json = copy.deepcopy(FILING_HEADER)
    previous_filing_json['filing']['header']['name'] = 'changeOfAddress'
    previous_filing_json['filing']['business']['identifier'] = 'BC1234567'
    previous_filing_json['filing']['business']['legalType'] = 'BC'
    previous_filing_json['filing']['changeOfAddress'] = {}
    previous_filing = factory_completed_filing(report._business, previous_filing_json, filing_date=datetime(2020, 1, 1))

    mocker.patch('business_model.models.Filing.get_previous_completed_filing', return_value=previous_filing)
    mocker.patch('legal_api.services.VersionedBusinessDetailsService.get_office_revision', return_value={
        'registeredOffice': {
            'mailingAddress': {
                'streetAddress': 'Old Mailing Street',
                'addressCity': 'Victoria',
                'addressRegion': 'BC',
                'addressCountry': 'CA',
                'postalCode': 'V8W1P5'
            },
            'deliveryAddress': {
                'streetAddress': 'Old Delivery Street',
                'addressCity': 'Victoria',
                'addressRegion': 'BC',
                'addressCountry': 'CA',
                'postalCode': 'V8W1P4'
            }
        },
        'recordsOffice': {
            'mailingAddress': {
                'streetAddress': 'Old Mailing Street',
                'addressCity': 'Victoria',
                'addressRegion': 'BC',
                'addressCountry': 'CA',
                'postalCode': 'V8W1P5'
            },
            'deliveryAddress': {
                'streetAddress': 'Old Delivery Street',
                'addressCity': 'Victoria',
                'addressRegion': 'BC',
                'addressCountry': 'CA',
                'postalCode': 'V8W1P4'
            }
        }
    })

    with suppress(KeyError):
        with patch.object(report, '_format_address', return_value=None):
            report._set_addresses(filing_json['filing'])

    assert filing_json['filing'].get('registeredOfficeAddress')
    if report._business.legal_type == 'BEN' and report._report_key == 'changeOfAddress':
        assert filing_json['filing'].get('recordsOfficeAddress')


def set_meta_info(report):
    """Assert _set_meta_info works as expected."""
    filing_json = report._filing.filing_json
    report._set_meta_info(filing_json)
    assert filing_json.get('environment')
    assert filing_json.get('source')
    assert filing_json.get('meta_title')
    assert filing_json.get('meta_subject')


@pytest.mark.parametrize(
    'test_name, identifier, entity_type, report_type, filing_type, template',
    [
        ('CP AR', 'CP1234567', 'CP', 'annualReport', 'annualReport', ANNUAL_REPORT),
        ('CP COA', 'CP1234567', 'CP', 'changeOfAddress', 'changeOfAddress', CHANGE_OF_ADDRESS),
        ('CP COD', 'CP1234567', 'CP', 'changeOfDirectors', 'changeOfDirectors', CHANGE_OF_DIRECTORS),
        ('CP COR combined AR', 'CP1234567', 'CP', 'correction', 'correction', CORRECTION_COMBINED_AR),
        ('CP CON', 'CP1234567', 'CP', 'changeOfName', 'changeOfName', CHANGE_OF_NAME),
        ('CP SR', 'CP1234567', 'CP', 'specialResolution', 'specialResolution', SPECIAL_RESOLUTION),
        ('CP SR', 'CP1234567', 'CP', 'specialResolutionApplication', 'specialResolution', SPECIAL_RESOLUTION),
        ('CP DISSOLUTION', 'CP1234567', 'CP', 'dissolution', 'dissolution', DISSOLUTION),
        ('CP DISSOLUTION', 'CP1234567', 'CP', 'specialResolution', 'dissolution', DISSOLUTION),
        ('BEN DISSOLUTION', 'BC1234567', 'BEN', 'dissolution', 'dissolution', DISSOLUTION),
        ('BC DISSOLUTION', 'BC1234567', 'BC', 'dissolution', 'dissolution', DISSOLUTION),
        ('CC DISSOLUTION', 'BC2345678', 'CC', 'dissolution', 'dissolution', DISSOLUTION),
        ('ULC DISSOLUTION', 'BC1234567', 'ULC', 'dissolution', 'dissolution', DISSOLUTION),
        ('CP DISSOLUTION', 'CP1234567', 'CP', 'certificateOfDissolution', 'dissolution', DISSOLUTION),
        ('BEN AR', 'BC1234567', 'BEN', 'annualReport', 'annualReport', ANNUAL_REPORT),
        ('BEN COA', 'BC1234567', 'BEN', 'changeOfAddress', 'changeOfAddress', CORP_CHANGE_OF_ADDRESS),
        ('BEN COD', 'BC1234567', 'BEN', 'changeOfDirectors', 'changeOfDirectors', CHANGE_OF_DIRECTORS_MAILING),
        ('BEN INC', 'BC1234567', 'BEN', 'incorporationApplication', 'incorporationApplication',
         INCORPORATION_FILING_TEMPLATE),
        ('BEN CER', 'BC1234567', 'BEN', 'certificateOfIncorporation', 'incorporationApplication', INCORPORATION_FILING_TEMPLATE),
        ('BEN TRANP', 'BC1234567', 'BEN', 'transition', 'transition', TRANSITION_FILING_TEMPLATE),
    ]
)
def test_get_pdf(session, mocker, test_name, identifier, entity_type, report_type, filing_type, template):
    """Assert all filings can be returned as a PDF."""
    # TODO: add checks on set_directors, noa
    # setup
    report = create_report(identifier=identifier, entity_type=entity_type, report_type=report_type,
                           filing_type=filing_type, template=template)

    # verify
    populate_business_info_to_filing(report)
    set_dates(report)
    substitute_template_parts(report)
    set_description(report)
    set_registrar_info(report)
    set_meta_info(report)

    if report_type in ['annualReport', 'changeOfAddress']:
        set_addresses(report, mocker)

    if report._business.legal_type != 'CP':
        set_tax_id(report)

    filename = report._get_report_filename()
    assert filename
    template = report._get_template()
    assert template


def test_special_resolution_sourced_from_dissolution_filing(session):
    """Assert the special resolution report for a coop dissolution sources the resolution from the specialResolution section (#32963).

    Before the fix the resolution was read from the (empty) correction section, leaving the resolution/signing
    dates unformatted and the resolution content missing.
    """
    identifier = 'CP1234567'
    business = factory_business(identifier=identifier, entity_type='CP')

    filing_json = copy.deepcopy(FILING_HEADER)
    filing_json['filing']['header']['name'] = 'dissolution'
    filing_json['filing']['business']['identifier'] = identifier
    filing_json['filing']['business']['legalType'] = 'CP'
    filing_json['filing']['dissolution'] = copy.deepcopy(DISSOLUTION)
    filing_json['filing']['dissolution']['dissolutionType'] = 'voluntary'
    filing_json['filing']['specialResolution'] = copy.deepcopy(SPECIAL_RESOLUTION)
    filing = factory_completed_filing(business, filing_json)

    report = Report(filing)
    report._business = business
    report._report_key = 'specialResolution'

    filing_data = copy.deepcopy(filing.filing_json['filing'])
    filing_data['header']['filingId'] = filing.id
    report._format_special_resolution(filing_data)

    # dates come from the specialResolution section and are formatted (not left as raw ISO strings)
    assert filing_data['specialResolution']['resolutionDate'] == 'January 10, 2021'
    assert filing_data['specialResolution']['signingDate'] == 'January 10, 2021'


def test_set_directors_flags_address_changed_without_officer_id(session, mocker):
    """Assert addressChanged flags are set using previous filing lookup by name."""
    business = factory_business(identifier='BC1234567', entity_type='BC')

    previous_filing_json = copy.deepcopy(FILING_HEADER)
    previous_filing_json['filing']['header']['name'] = 'changeOfDirectors'
    previous_filing_json['filing']['business']['identifier'] = 'BC1234567'
    previous_filing_json['filing']['business']['legalType'] = 'BC'
    previous_filing_json['filing']['changeOfDirectors'] = {'directors': []}
    factory_completed_filing(business, previous_filing_json, filing_date=datetime(2020, 1, 1))

    current_filing_json = copy.deepcopy(FILING_HEADER)
    current_filing_json['filing']['header']['name'] = 'changeOfDirectors'
    current_filing_json['filing']['business']['identifier'] = 'BC1234567'
    current_filing_json['filing']['business']['legalType'] = 'BC'
    current_filing_json['filing']['changeOfDirectors'] = {
        'directors': [
            {
                'officer': {
                    'firstName': 'Jane',
                    'middleInitial': 'A',
                    'lastName': 'Smith'
                },
                'actions': ['addressChanged'],
                'mailingAddress': {
                    'streetAddress': 'New Mailing Street',
                    'addressCity': 'Victoria',
                    'addressRegion': 'BC',
                    'addressCountry': 'CA',
                    'postalCode': 'V8W1P6'
                },
                'deliveryAddress': {
                    'streetAddress': 'New Delivery Street',
                    'addressCity': 'Victoria',
                    'addressRegion': 'BC',
                    'addressCountry': 'CA',
                    'postalCode': 'V8W1P7'
                }
            }
        ]
    }
    filing = factory_completed_filing(business, current_filing_json, filing_date=datetime(2020, 1, 2))
    report = Report(filing)
    report._business = business
    report._report_key = 'changeOfDirectors'

    previous_director = {
        'id': '123',
        'officer': {
            'firstName': 'Jane',
            'middleInitial': 'A',
            'lastName': 'Smith'
        },
        'cessationDate': None
    }
    mocker.patch('legal_api.services.VersionedBusinessDetailsService.get_party_role_revision', return_value=[previous_director])
    mocker.patch('legal_api.services.VersionedBusinessDetailsService.get_party_revision', return_value=object())
    mocker.patch('legal_api.services.VersionedBusinessDetailsService.party_revision_json', return_value={
        'mailingAddress': {
            'streetAddress': 'Old Mailing Street',
            'addressCity': 'Victoria',
            'addressRegion': 'BC',
            'addressCountry': 'CA',
            'postalCode': 'V8W1P5'
        },
        'deliveryAddress': {
            'streetAddress': 'Old Delivery Street',
            'addressCity': 'Victoria',
            'addressRegion': 'BC',
            'addressCountry': 'CA',
            'postalCode': 'V8W1P4'
        }
    })

    report._set_directors(filing.filing_json['filing'])

    director = filing.filing_json['filing']['listOfDirectors']['directors'][0]
    assert director['mailingAddress']['changed'] is True
    assert director['deliveryAddress']['changed'] is True


def _factory_cod_report_with_director(business, director, with_previous_filing=True):
    """Create a COD containing the director (and optionally a prior COD), and a Report for it."""
    if with_previous_filing:
        previous_filing_json = copy.deepcopy(FILING_HEADER)
        previous_filing_json['filing']['header']['name'] = 'changeOfDirectors'
        previous_filing_json['filing']['business']['identifier'] = business.identifier
        previous_filing_json['filing']['business']['legalType'] = business.legal_type
        previous_filing_json['filing']['changeOfDirectors'] = {'directors': []}
        factory_completed_filing(business, previous_filing_json, filing_date=datetime(2020, 1, 1))

    current_filing_json = copy.deepcopy(FILING_HEADER)
    current_filing_json['filing']['header']['name'] = 'changeOfDirectors'
    current_filing_json['filing']['business']['identifier'] = business.identifier
    current_filing_json['filing']['business']['legalType'] = business.legal_type
    current_filing_json['filing']['changeOfDirectors'] = {'directors': [director]}
    filing = factory_completed_filing(business, current_filing_json, filing_date=datetime(2020, 1, 2))

    report = Report(filing)
    report._business = business
    report._report_key = 'changeOfDirectors'
    return filing, report


def test_set_directors_flags_address_changed_without_mailing_address(session, mocker):
    """Assert a director with no mailingAddress (optional on older CP filings) does not error."""
    business = factory_business(identifier='CP1234567', entity_type='CP')
    delivery_address = {
        'streetAddress': 'New Delivery Street',
        'addressCity': 'Victoria',
        'addressRegion': 'BC',
        'addressCountry': 'CA',
        'postalCode': 'V8W1P7'
    }
    filing, report = _factory_cod_report_with_director(business, {
        'officer': {'id': '123', 'firstName': 'Jane', 'lastName': 'Smith'},
        'actions': ['addressChanged'],
        'deliveryAddress': delivery_address
    })

    old_delivery_address = {**delivery_address, 'streetAddress': 'Old Delivery Street'}
    mocker.patch('legal_api.services.VersionedBusinessDetailsService.get_party_revision', return_value=object())
    # party_revision_json backfills mailingAddress from deliveryAddress when the party has none
    mocker.patch('legal_api.services.VersionedBusinessDetailsService.party_revision_json', return_value={
        'mailingAddress': old_delivery_address,
        'deliveryAddress': old_delivery_address
    })

    report._set_directors(filing.filing_json['filing'])

    director = filing.filing_json['filing']['listOfDirectors']['directors'][0]
    assert 'mailingAddress' not in director
    assert director['deliveryAddress']['changed'] is True


def test_set_directors_address_changed_without_previous_director_match(session, mocker):
    """Assert no error when the director cannot be matched to a previous director by name."""
    business = factory_business(identifier='BC1234567', entity_type='BC')
    filing, report = _factory_cod_report_with_director(business, {
        'officer': {'firstName': 'Jane', 'lastName': 'Smith-Jones'},
        'actions': ['addressChanged'],
        'deliveryAddress': {
            'streetAddress': 'New Delivery Street',
            'addressCity': 'Victoria',
            'addressRegion': 'BC',
            'addressCountry': 'CA',
            'postalCode': 'V8W1P7'
        }
    })
    mocker.patch('legal_api.services.VersionedBusinessDetailsService.get_party_role_revision', return_value=[])
    get_party_revision = mocker.patch('legal_api.services.VersionedBusinessDetailsService.get_party_revision')

    report._set_directors(filing.filing_json['filing'])

    director = filing.filing_json['filing']['listOfDirectors']['directors'][0]
    get_party_revision.assert_not_called()
    assert 'changed' not in director['deliveryAddress']


def test_set_directors_address_changed_without_previous_filing(session, mocker):
    """Assert no error when the filing has no previous completed filing to compare against."""
    business = factory_business(identifier='BC1234567', entity_type='BC')
    filing, report = _factory_cod_report_with_director(business, {
        'officer': {'id': '123', 'firstName': 'Jane', 'lastName': 'Smith'},
        'actions': ['addressChanged'],
        'deliveryAddress': {
            'streetAddress': 'New Delivery Street',
            'addressCity': 'Victoria',
            'addressRegion': 'BC',
            'addressCountry': 'CA',
            'postalCode': 'V8W1P7'
        }
    }, with_previous_filing=False)
    get_party_revision = mocker.patch('legal_api.services.VersionedBusinessDetailsService.get_party_revision')

    report._set_directors(filing.filing_json['filing'])

    director = filing.filing_json['filing']['listOfDirectors']['directors'][0]
    get_party_revision.assert_not_called()
    assert 'changed' not in director['deliveryAddress']


def test_set_directors_address_changed_without_previous_party_revision(session, mocker):
    """Assert no error when the previous party revision cannot be found."""
    business = factory_business(identifier='BC1234567', entity_type='BC')
    filing, report = _factory_cod_report_with_director(business, {
        'officer': {'id': '123', 'firstName': 'Jane', 'lastName': 'Smith'},
        'actions': ['addressChanged'],
        'deliveryAddress': {
            'streetAddress': 'New Delivery Street',
            'addressCity': 'Victoria',
            'addressRegion': 'BC',
            'addressCountry': 'CA',
            'postalCode': 'V8W1P7'
        }
    })
    mocker.patch('legal_api.services.VersionedBusinessDetailsService.get_party_revision', return_value=None)
    party_revision_json = mocker.patch('legal_api.services.VersionedBusinessDetailsService.party_revision_json')

    report._set_directors(filing.filing_json['filing'])

    director = filing.filing_json['filing']['listOfDirectors']['directors'][0]
    party_revision_json.assert_not_called()
    assert 'changed' not in director['deliveryAddress']


def test_set_directors_coop_annual_report_director_without_id_or_mailing_address(session, mocker):
    """Assert an old CP AR director (no officer.id, no mailingAddress) is matched by name and flagged."""
    business = factory_business(identifier='CP1234567', entity_type='CP')
    delivery_address = {
        'streetAddress': 'New Delivery Street',
        'addressCity': 'Victoria',
        'addressRegion': 'BC',
        'addressCountry': 'CA',
        'postalCode': 'V8W1P7'
    }
    previous_filing_json = copy.deepcopy(ANNUAL_REPORT)
    previous_filing_json['filing']['business']['identifier'] = business.identifier
    factory_completed_filing(business, previous_filing_json, filing_date=datetime(2019, 1, 1))

    current_filing_json = copy.deepcopy(ANNUAL_REPORT)
    current_filing_json['filing']['business']['identifier'] = business.identifier
    current_filing_json['filing']['annualReport']['directors'] = [{
        'officer': {'firstName': 'Jane', 'lastName': 'Smith'},
        'actions': ['addressChanged'],
        'deliveryAddress': delivery_address,
        'appointmentDate': '2018-01-01',
        'cessationDate': None
    }]
    filing = factory_completed_filing(business, current_filing_json, filing_date=datetime(2020, 1, 2))
    report = Report(filing)
    report._business = business
    report._report_key = 'annualReport'

    old_delivery_address = {**delivery_address, 'streetAddress': 'Old Delivery Street'}
    mocker.patch('legal_api.services.VersionedBusinessDetailsService.get_party_role_revision', return_value=[{
        'id': '123',
        'officer': {'firstName': 'Jane', 'lastName': 'Smith'},
        'cessationDate': None
    }])
    mocker.patch('legal_api.services.VersionedBusinessDetailsService.get_party_revision', return_value=object())
    mocker.patch('legal_api.services.VersionedBusinessDetailsService.party_revision_json', return_value={
        'mailingAddress': old_delivery_address,
        'deliveryAddress': old_delivery_address
    })

    report._set_directors(filing.filing_json['filing'])

    director = filing.filing_json['filing']['listOfDirectors']['directors'][0]
    assert 'mailingAddress' not in director
    assert director['deliveryAddress']['changed'] is True


@pytest.mark.parametrize('new_address, existing_address, expected', [
    (None, None, False),
    ({'streetAddress': 'a'}, None, True),
    (None, {'streetAddress': 'a'}, False),
    ({'streetAddress': 'a'}, {'streetAddress': 'a'}, False),
    ({'streetAddress': 'b'}, {'streetAddress': 'a'}, True),
])
def test_compare_address(new_address, existing_address, expected):
    """Assert address comparison handles missing addresses on either side."""
    assert Report._compare_address(new_address, existing_address) is expected


def test_set_directors_from_relationships(session, mocker):
    """Assert a relationships-shaped COD is converted for the legacy report template."""
    business = factory_business(identifier='BC1234567', entity_type='BC')

    previous_filing_json = copy.deepcopy(FILING_HEADER)
    previous_filing_json['filing']['header']['name'] = 'changeOfDirectors'
    previous_filing_json['filing']['business']['identifier'] = 'BC1234567'
    previous_filing_json['filing']['business']['legalType'] = 'BC'
    previous_filing_json['filing']['changeOfDirectors'] = {'directors': []}
    factory_completed_filing(business, previous_filing_json, filing_date=datetime(2020, 1, 1))

    address = {
        'streetAddress': 'New Street',
        'addressCity': 'Victoria',
        'addressRegion': 'BC',
        'addressCountry': 'CA',
        'postalCode': 'V8W1P6'
    }
    current_filing_json = copy.deepcopy(FILING_HEADER)
    current_filing_json['filing']['header']['name'] = 'changeOfDirectors'
    current_filing_json['filing']['business']['identifier'] = 'BC1234567'
    current_filing_json['filing']['business']['legalType'] = 'BC'
    current_filing_json['filing']['changeOfDirectors'] = {
        'relationships': [
            {
                'entity': {'givenName': 'Glenn', 'familyName': 'Quagmire'},
                'roles': [{'roleType': 'Director', 'appointmentDate': '2020-01-02'}],
                'deliveryAddress': copy.deepcopy(address),
                'mailingAddress': copy.deepcopy(address),
                'actions': ['ADDED']
            },
            {
                'entity': {'identifier': '123', 'givenName': 'Peter', 'familyName': 'Griffin'},
                'roles': [{'roleType': 'Director', 'appointmentDate': '2018-01-01',
                           'cessationDate': '2020-01-02'}],
                'deliveryAddress': copy.deepcopy(address),
                'mailingAddress': copy.deepcopy(address),
                'actions': ['REMOVED']
            },
            {
                'entity': {'identifier': '456', 'givenName': 'Jane', 'middleInitial': 'A', 'familyName': 'Smith'},
                'roles': [{'roleType': 'Director', 'appointmentDate': '2018-01-01'}],
                'deliveryAddress': copy.deepcopy(address),
                'mailingAddress': copy.deepcopy(address),
                'actions': ['ADDRESS_CHANGED']
            }
        ]
    }
    filing = factory_completed_filing(business, current_filing_json, filing_date=datetime(2020, 1, 2))
    report = Report(filing)
    report._business = business
    report._report_key = 'changeOfDirectors'

    mocker.patch('legal_api.services.VersionedBusinessDetailsService.get_party_revision', return_value=object())
    mocker.patch('legal_api.services.VersionedBusinessDetailsService.party_revision_json', return_value={
        'mailingAddress': {
            'streetAddress': 'Old Street',
            'addressCity': 'Victoria',
            'addressRegion': 'BC',
            'addressCountry': 'CA',
            'postalCode': 'V8W1P5'
        },
        'deliveryAddress': {
            'streetAddress': 'Old Street',
            'addressCity': 'Victoria',
            'addressRegion': 'BC',
            'addressCountry': 'CA',
            'postalCode': 'V8W1P4'
        }
    })

    filing_data = filing.filing_json['filing']
    report._set_directors(filing_data)

    directors = filing_data['listOfDirectors']['directors']
    assert len(directors) == 3
    assert directors[0]['officer'] == {
        'firstName': 'Glenn', 'middleInitial': '', 'lastName': 'Quagmire', 'partyType': 'person'
    }
    assert directors[0]['appointmentDate'] == '2020-01-02'

    appointed = filing_data['listOfDirectors']['directorsAppointed']
    ceased = filing_data['listOfDirectors']['directorsCeased']
    assert [d['officer']['lastName'] for d in appointed] == ['Quagmire']
    assert [d['officer']['lastName'] for d in ceased] == ['Griffin']
    assert ceased[0]['cessationDate'] == '2020-01-02'

    # the ADDRESS_CHANGED director resolves the changed-address flags via the int-cast party id
    address_changed_director = directors[2]
    assert address_changed_director['officer']['id'] == 456
    assert address_changed_director['mailingAddress']['changed'] is True
    assert address_changed_director['deliveryAddress']['changed'] is True

    # the submitted filing json keeps the relationships shape
    assert 'relationships' in filing.filing_json['filing']['changeOfDirectors']


@pytest.mark.parametrize(
    'test_name, template',
    [
        ('PARTIES', CONTINUATION_IN),
        ('RELATIONSHIPS', CONTINUATION_IN_RELATIONSHIPS),
    ]
)
def test_format_continuation_in_data_party_shapes(session, test_name, template):
    """Assert both continuationIn party shapes feed the legacy parties template data."""
    report = create_report(identifier='C1234567', entity_type='CBEN', report_type='continuationIn',
                           filing_type='continuationIn', template=template)
    filing = copy.deepcopy(report._filing.filing_json['filing'])
    filing['continuationIn'].pop('business', None)  # the example expro block has no foundingDate

    report._normalize_party_shape(filing)
    report._format_continuation_in_data(filing)

    assert filing['parties'] is filing['continuationIn']['parties']
    assert filing['parties'][0]['officer']['firstName'] == 'Joe'
    assert filing['parties'][0]['officer']['lastName'] == 'Swanson'
    assert filing['parties'][0]['officer']['middleName'] == 'P'  # the directors template reads middleName
    assert [r['roleType'] for r in filing['parties'][0]['roles']] == ['Completing Party', 'Director']
    assert filing['parties'][0]['deliveryAddress']['addressCountry'] == 'Canada'  # _format_directors ran
    # the stored filing json keeps the submitted shape
    stored = report._filing.filing_json['filing']['continuationIn']
    assert ('relationships' in stored) == (test_name == 'RELATIONSHIPS')
    assert ('parties' in stored) == (test_name == 'PARTIES')


def test_normalize_party_shape_only_for_party_shape_filings(session):
    """Assert the relationships normalization leaves filings outside the party-shape set alone."""
    report = create_report(identifier='BC1234567', entity_type='BC', report_type='changeOfDirectors',
                           filing_type='changeOfDirectors', template=CHANGE_OF_DIRECTORS)
    filing = copy.deepcopy(report._filing.filing_json['filing'])
    filing['changeOfDirectors'] = {'relationships': copy.deepcopy(CONTINUATION_IN_RELATIONSHIPS['relationships'])}

    report._normalize_party_shape(filing)

    assert 'parties' not in filing['changeOfDirectors']


def test_alteration_name_change(session, monkeypatch):
    """Assert alteration name change filings can be returned as a PDF."""
    # Create a mock flags object with is_on method
    from unittest.mock import Mock
    mock_flags = Mock()
    mock_flags.is_on.return_value = False
    mock_flags.value.return_value = []
    
    # Patch the flags instance in the report module
    import legal_api.reports.report
    monkeypatch.setattr(legal_api.reports.report, 'flags', mock_flags)
    numbered_company_name = '1234567 B.C. Ltd.'
    named_company_name = 'New Name Ltd.'
    identifier = 'BC1234567'
    entity_type = 'BEN'
    report_type = 'certificateOfNameChange'

    # An existing business
    business = factory_business(identifier=identifier, entity_type=entity_type)

    # changes its name to a named company
    named_company_filing = filing_named_company(business, ALTERATION_FILING_TEMPLATE, named_company_name)
    update_business_legal_name(business, named_company_name)
    named_company_report = create_alteration_report(named_company_filing, business, report_type)
    named_company_report_filename = named_company_report._get_report_filename()
    assert named_company_report_filename
    named_company_report_template = named_company_report._get_template()
    assert named_company_report_template
    named_company_report_template_data = named_company_report._get_template_data()
    assert named_company_report_template_data['toLegalName'] == named_company_name

    # changes its name to a numbered company
    numbered_company_filing = filing_numbered_company(business, ALTERATION_FILING_TEMPLATE, numbered_company_name)
    update_business_legal_name(business, numbered_company_name)

    # new legal_name can be retrieved from the business (numbered company case)
    business_new = Business.find_by_internal_id(business.id)
    assert business_new.legal_name == numbered_company_name
    numbered_company_report = create_alteration_report(numbered_company_filing, business, report_type)
    numbered_company_filename = numbered_company_report._get_report_filename()
    assert numbered_company_filename
    numbered_company_template = numbered_company_report._get_template()
    assert numbered_company_template
    numbered_company_template_data = numbered_company_report._get_template_data()
    assert numbered_company_template_data['toLegalName'] == numbered_company_name


def update_business_legal_name(business, legal_name):
    """Update business legal name."""
    VersioningProxy.get_transaction_id(db.session())
    business.legal_name = legal_name
    business.save()


def filing_named_company(business, template, legal_name):
    """Create a filing for a name change with for named company."""
    filing_json = copy.deepcopy(template)
    filing_json['filing']['alteration']['nameRequest']['legalName'] = legal_name
    filing = factory_completed_filing(business, filing_json)
    filing._meta_data = {
        'alteration': {
            'fromLegalName': business.legal_name,
            'toLegalName': legal_name
        }
    }
    filing.save()
    return filing


def filing_numbered_company(business, template, legal_name):
    """Create a filing for a name change with for numbered company."""
    filing_json = copy.deepcopy(template)
    del filing_json['filing']['alteration']['nameRequest']['legalName']
    del filing_json['filing']['alteration']['nameRequest']['nrNumber']
    filing = factory_completed_filing(business, filing_json)
    filing._meta_data = {
        'alteration': {
            'fromLegalName': business.legal_name,
            'toLegalName': legal_name
        }
    }
    filing.save()
    return filing


def create_alteration_report(filing, business, report_type):
    """Create a report for alteration."""
    report = Report(filing)
    report._business = business
    report._report_key = report_type
    populate_business_info_to_filing(report)
    set_dates(report)
    substitute_template_parts(report)
    set_description(report)
    set_registrar_info(report)
    set_meta_info(report)
    return report


@pytest.mark.parametrize(
        'test_name, identifier, entity_type, filing_template, filing_type, formatted_filing_type',
        [
            ('BC agmLocationChange', 'BC1234567', 'BC', AGM_LOCATION_CHANGE, 'agmLocationChange', 'AGM Location Change'),
            ('BC alteration', 'BC1234567', 'BC', ALTERATION_FILING_TEMPLATE, 'alteration', 'Alteration'),
            ('BC changeOfAddress', 'BC1234567', 'BC', CHANGE_OF_ADDRESS, 'changeOfAddress', 'Address Change'),
            ('BC changeOfDirectors', 'BC1234567', 'BC', CHANGE_OF_DIRECTORS, 'changeOfDirectors', 'Director Change'),
            ('BC dissolution', 'BC1234567', 'BC', DISSOLUTION, 'dissolution', 'Voluntary Dissolution'),
            ('BC restoration', 'BC1234567', 'BC', RESTORATION, 'restoration', 'Full Restoration Application'),
            ('BEN agmLocationChange', 'BC1234567', 'BEN', AGM_LOCATION_CHANGE, 'agmLocationChange', 'AGM Location Change'),
            ('BEN alteration', 'BC1234567', 'BEN', ALTERATION_FILING_TEMPLATE, 'alteration', 'Alteration'),
            ('BEN changeOfAddress', 'BC1234567', 'BEN', CHANGE_OF_ADDRESS, 'changeOfAddress', 'Address Change'),
            ('BEN changeOfDirectors', 'BC1234567', 'BEN', CHANGE_OF_DIRECTORS, 'changeOfDirectors', 'Director Change'),
            ('BEN dissolution', 'BC1234567', 'BEN', DISSOLUTION, 'dissolution', 'Voluntary Dissolution'),
            ('BEN restoration', 'BC1234567', 'BEN', RESTORATION, 'restoration', 'Full Restoration Application'),
            ('ULC agmLocationChange', 'BC1234567', 'ULC', AGM_LOCATION_CHANGE, 'agmLocationChange', 'AGM Location Change'),
            ('ULC alteration', 'BC1234567', 'ULC', ALTERATION_FILING_TEMPLATE, 'alteration', 'Alteration'),
            ('ULC changeOfAddress', 'BC1234567', 'ULC', CHANGE_OF_ADDRESS, 'changeOfAddress', 'Address Change'),
            ('ULC changeOfDirectors', 'BC1234567', 'ULC', CHANGE_OF_DIRECTORS, 'changeOfDirectors', 'Director Change'),
            ('ULC dissolution', 'BC1234567', 'ULC', DISSOLUTION, 'dissolution', 'Voluntary Dissolution'),
            ('ULC restoration', 'BC1234567', 'ULC', RESTORATION, 'restoration', 'Full Restoration Application'),
            ('CC agmLocationChange', 'BC1234567', 'CC', AGM_LOCATION_CHANGE, 'agmLocationChange', 'AGM Location Change'),
            ('CC alteration', 'BC1234567', 'CC', ALTERATION_FILING_TEMPLATE, 'alteration', 'Alteration'),
            ('CC changeOfAddress', 'BC1234567', 'CC', CHANGE_OF_ADDRESS, 'changeOfAddress', 'Address Change'),
            ('CC changeOfDirectors', 'BC1234567', 'CC', CHANGE_OF_DIRECTORS, 'changeOfDirectors', 'Director Change'),
            ('CC dissolution', 'BC1234567', 'CC', DISSOLUTION, 'dissolution', 'Voluntary Dissolution'),
            ('CC restoration', 'BC1234567', 'CC', RESTORATION, 'restoration', 'Full Restoration Application'),
            ('C agmLocationChange', 'C1234567', 'C', AGM_LOCATION_CHANGE, 'agmLocationChange', 'AGM Location Change'),
            ('C alteration', 'C1234567', 'C', ALTERATION_FILING_TEMPLATE, 'alteration', 'Alteration'),
            ('C changeOfAddress', 'C1234567', 'C', CHANGE_OF_ADDRESS, 'changeOfAddress', 'Address Change'),
            ('C changeOfDirectors', 'C1234567', 'C', CHANGE_OF_DIRECTORS, 'changeOfDirectors', 'Director Change'),
            ('C dissolution', 'C1234567', 'C', DISSOLUTION, 'dissolution', 'Voluntary Dissolution'),
            ('C restoration', 'C1234567', 'C', RESTORATION, 'restoration', 'Full Restoration Application'),
            ('CUL agmLocationChange', 'C1234567', 'CUL', AGM_LOCATION_CHANGE, 'agmLocationChange', 'AGM Location Change'),
            ('CUL alteration', 'C1234567', 'CUL', ALTERATION_FILING_TEMPLATE, 'alteration', 'Alteration'),
            ('CUL changeOfAddress', 'C1234567', 'CUL', CHANGE_OF_ADDRESS, 'changeOfAddress', 'Address Change'),
            ('CUL changeOfDirectors', 'C1234567', 'CUL', CHANGE_OF_DIRECTORS, 'changeOfDirectors', 'Director Change'),
            ('CUL dissolution', 'C1234567', 'CUL', DISSOLUTION, 'dissolution', 'Voluntary Dissolution'),
            ('CUL restoration', 'C1234567', 'CUL', RESTORATION, 'restoration', 'Full Restoration Application'),
            ('CBEN agmLocationChange', 'C1234567', 'CBEN', AGM_LOCATION_CHANGE, 'agmLocationChange', 'AGM Location Change'),
            ('CBEN alteration', 'C1234567', 'CBEN', ALTERATION_FILING_TEMPLATE, 'alteration', 'Alteration'),
            ('CBEN changeOfAddress', 'C1234567', 'CBEN', CHANGE_OF_ADDRESS, 'changeOfAddress', 'Address Change'),
            ('CBEN changeOfDirectors', 'C1234567', 'CBEN', CHANGE_OF_DIRECTORS, 'changeOfDirectors', 'Director Change'),
            ('CBEN dissolution', 'C1234567', 'CBEN', DISSOLUTION, 'dissolution', 'Voluntary Dissolution'),
            ('CBEN restoration', 'C1234567', 'CBEN', RESTORATION, 'restoration', 'Full Restoration Application'),
            ('CCC agmLocationChange', 'C1234567', 'CCC', AGM_LOCATION_CHANGE, 'agmLocationChange', 'AGM Location Change'),
            ('CCC alteration', 'C1234567', 'CCC', ALTERATION_FILING_TEMPLATE, 'alteration', 'Alteration'),
            ('CCC changeOfAddress', 'C1234567', 'CCC', CHANGE_OF_ADDRESS, 'changeOfAddress', 'Address Change'),
            ('CCC changeOfDirectors', 'C1234567', 'CCC', CHANGE_OF_DIRECTORS, 'changeOfDirectors', 'Director Change'),
            ('CCC dissolution', 'C1234567', 'CCC', DISSOLUTION, 'dissolution', 'Voluntary Dissolution'),
            ('CCC restoration', 'C1234567', 'CCC', RESTORATION, 'restoration', 'Full Restoration Application')
        ]
)
def test_notice_of_withdraw_format_data(session, test_name, identifier, entity_type, filing_template, filing_type, formatted_filing_type):
    """Test the data passed to NoW report template - existing business"""
    # create a business
    test_business = factory_business(identifier=identifier, entity_type=entity_type)
    
    # file a FE filing
    today = datetime.now(UTC).date()
    future_effective_date = today + timedelta(days=5)
    future_effective_date = future_effective_date.isoformat()
    withdrawn_json = copy.deepcopy(FILING_HEADER)
    withdrawn_json['filing']['header']['name'] = filing_type
    withdrawn_json['filing']['business']['legalType'] = entity_type
    withdrawn_json['filing'][filing_type] = copy.deepcopy(filing_template)
    withdrawn_filing = factory_pending_filing(test_business, withdrawn_json)
    withdrawn_filing.effective_date = future_effective_date
    withdrawn_filing.payment_completion_date = today.isoformat()
    withdrawn_filing.save()
    withdrawn_filing_id = withdrawn_filing.id

    # file a NoW filing
    now_json = copy.deepcopy(FILING_HEADER)
    now_json['filing']['header']['name'] = 'noticeOfWithdrawal'
    now_json['filing']['business']['legalType'] = 'BC'
    now_json['filing']['noticeOfWithdrawal'] = copy.deepcopy(NOTICE_OF_WITHDRAWAL)
    now_json['filing']['noticeOfWithdrawal']['filingId'] = withdrawn_filing_id

    # verify formatted NoW data for report template
    formatted_now_json = copy.deepcopy(now_json['filing'])
    report_instance = Report({})
    expected_withdrawn_filing_effective_date = LegislationDatetime.as_legislation_timezone(withdrawn_filing.effective_date)
    expected_withdrawn_filing_effective_date = LegislationDatetime.format_as_report_string(expected_withdrawn_filing_effective_date)
    report_instance._format_notice_of_withdrawal_data(formatted_now_json)
    assert formatted_now_json['withdrawnFilingType'] == formatted_filing_type
    assert formatted_now_json['withdrawnFilingEffectiveDate'] == expected_withdrawn_filing_effective_date
    assert formatted_now_json['noticeOfWithdrawal']['filingId'] == withdrawn_filing_id


def test_document_service_not_create_document(session, mock_doc_service, mock_bearer_token):
    filing = copy.deepcopy(INCORPORATION_FILING_TEMPLATE)
    report = create_report(identifier='BC9999999', entity_type='BC', report_type='annualReport',
                           filing_type='incorporationApplication', template=filing)
    assert report
    document_service = DocumentService()
    try:
        document_service.get_document(report._filing.id,
                                      'annualReport',
                                      '3113')
        # Expectation is that the above call SHOULD fail in this case as document was not created
        assert False
    except BusinessException as err:
        assert err.status_code == HTTPStatus.NOT_FOUND

@pytest.mark.parametrize(
    'test_name, identifier, entity_type, expected_is_corp',
    [
        # Corporation types - should be True
        ('BC corp', 'BC1234567', 'BC', True),
        ('BEN corp', 'BC1234567', 'BEN', True),
        ('CC corp', 'BC1234567', 'CC', True),
        ('ULC corp', 'BC1234567', 'ULC', True),
        ('C continuation', 'C1234567', 'C', True),
        ('CBEN continuation', 'C1234567', 'CBEN', True),
        ('CCC continuation', 'C1234567', 'CCC', True),
        ('CUL continuation', 'C1234567', 'CUL', True),
        # Non-corporation types - should be False
        ('CP cooperative', 'CP1234567', 'CP', False),
        ('SP sole prop', 'FM1234567', 'SP', False),
        ('GP partnership', 'FM1234567', 'GP', False),
    ]
)
def test_set_corp_flag(session, test_name, identifier, entity_type, expected_is_corp):
    """Assert _set_corp_flag correctly identifies corporation vs non-corporation types."""
    report = create_report(
        identifier=identifier,
        entity_type=entity_type,
        report_type='annualReport',
        filing_type='annualReport',
        template=ANNUAL_REPORT
    )
    report._populate_business_info_to_filing(report._filing, report._business)

    filing = report._filing.filing_json['filing']
    report._set_corp_flag(filing)

    assert filing['business']['isCorp'] == expected_is_corp, \
        f'{test_name}: expected isCorp={expected_is_corp} for legalType={entity_type}'


@pytest.mark.parametrize('test_name, submitter_role, login_source, expected_certified_by', [
    ('staff_uses_header', 'staff', 'IDIR', 'Header Name'),
    ('api_user_uses_header', None, 'API_GW', 'Header Name'),
    ('public_user_uses_submitter', None, 'BCSC', 'Submitter Name'),
])
def test_set_completing_party_header_certified_by(session, test_name, submitter_role,
                                                  login_source, expected_certified_by):
    """Staff and API users use the header certifiedBy; API users are identified by the jwt loginSource."""
    from business_model.models import User
    from registry_schemas.example_data import INCORPORATION_FILING_TEMPLATE

    template = copy.deepcopy(INCORPORATION_FILING_TEMPLATE)
    template['filing']['header']['certifiedBy'] = 'Header Name'
    report = create_report(
        identifier='BC1234567',
        entity_type='BEN',
        report_type='incorporationApplication',
        filing_type='incorporationApplication',
        template=template
    )
    submitter = User()
    submitter.firstname = 'Submitter'
    submitter.lastname = 'Name'
    submitter.login_source = login_source
    report._filing.submitter_roles = submitter_role
    report._filing.filing_submitter = submitter

    filing = report._filing.filing_json['filing']
    report._set_completing_party(filing)

    assert filing['header']['certifiedBy'] == expected_certified_by


def _create_previous_liquidation_report(business):
    lr_filing_json = copy.deepcopy(FILING_HEADER)
    lr_filing_json['filing']['header']['name'] = 'changeOfLiquidators'
    lr_filing_json['filing']['business']['identifier'] = business.identifier
    lr_filing_json['filing']['changeOfLiquidators'] = {'type': 'liquidationReport'}
    factory_completed_filing(
        business=business,
        data_dict=lr_filing_json,
        filing_date=datetime(2026, 5, 15, 10, 0, 0),
        filing_type='changeOfLiquidators',
        filing_sub_type='liquidationReport'
    )

def _get_col_filing_json(business, col_data):
    return {
        'filing': {
            'header': {
                'name': 'changeOfLiquidators',
                'date': '2026-06-10T12:00:00+00:00',
                'effectiveDate': '2026-06-10T12:00:00+00:00'
            },
            'business': {
                'identifier': business.identifier,
                'legalType': business.legal_type
            },
            'changeOfLiquidators': col_data
        }
    }

def _create_existing_liquidator(session, business):
    liquidator = factory_party_role(
        delivery_address=factory_address('123 Existing St', 'delivery'),
        mailing_address=factory_address('123 Existing St', 'mailing'),
        appointment_date=datetime(2025, 5, 15, 10, 0, 0),
        cessation_date=None,
        officer={
            'firstName': 'EXISTING LIQUIDATOR',
            'lastName': '',
            'middleInitial': '',
            'partyType': 'person',
            'organizationName': ''
        },
        role_type=PartyRole.RoleTypes.LIQUIDATOR
    )
    liquidator.business_id = business.id
    session.add(liquidator)
    session.commit()

    return liquidator

def test_format_appoint_liquidator_data(session):
    """Assert _format_liquidator_data correctly formats an appointLiquidator filing."""
    business = factory_business(identifier='BC1234567', entity_type='BC')
    business.in_liquidation = True
    business.in_liquidation_date = datetime(2025, 1, 1)
    business.save()
    _create_previous_liquidation_report(business)
    _create_existing_liquidator(session, business)

    col = copy.deepcopy(CHANGE_OF_LIQUIDATORS)
    col['type'] = 'appointLiquidator'
    col['courtOrder'] = {
        'hasPlanOfArrangement': True,
        'fileNumber': '12345678'
    }

    current_filing_json = _get_col_filing_json(business, col)
    current_filing = factory_completed_filing(business, current_filing_json, filing_date=datetime(2026, 1, 2))
    current_filing._meta_data = {
        'changeOfLiquidators': {
            'lastLiquidationReportDate': '2026-05-15',
            'commencementDate': '2025-01-01'
        }
    }
    current_filing.save()

    report = Report(current_filing)
    report._business = business

    filing_data = current_filing_json['filing']
    report._format_liquidator_data(filing_data)

    assert filing_data['reportTitle'] == 'Liquidator Appointment'
    assert filing_data['reportDateAndTimeTitle'] == 'Appointed Date and Time:'
    assert filing_data['lastLiquidationReportDate'] == 'May 15, 2026'
    assert filing_data['commencementDate'] == 'January 1, 2025'
    assert filing_data['hasReceivers'] is False
    assert filing_data['hasPoa'] is True
    assert filing_data['courtOrderNumber'] == '12345678'

    rels = filing_data.get('relationships', {})
    assert 'appointed' in rels
    assert 'effectiveDate' in rels
    assert 'ceased' not in rels

    appointed_items = rels['appointed']['items']
    assert len(appointed_items) == 2

    first_liquidator = appointed_items[0]
    assert first_liquidator['entity']['familyName'] == 'Miller'
    assert first_liquidator['entity']['givenName'] == 'Phillip Tandy'

    assert 'mailingAddress' in first_liquidator
    assert 'deliveryAddress' in first_liquidator
    assert 'meta' in first_liquidator

    second_liquidator = appointed_items[1]
    assert second_liquidator['entity']['businessName'] == 'Test Business'

    effective_items = rels['effectiveDate']['items']
    existing_liquidator_found = any(
        item['entity'].get('givenName') == 'EXISTING LIQUIDATOR'
        for item in effective_items
    )
    assert existing_liquidator_found is True

def test_format_cease_liquidator_data(session):
    """Assert _format_liquidator_data correctly formats a ceaseLiquidator filing."""
    business = factory_business(identifier='BC1234567', entity_type='BC')
    business.in_liquidation = True
    business.in_liquidation_date = datetime(2025, 1, 1)
    business.save()
    _create_previous_liquidation_report(business)
    _create_existing_liquidator(session, business)

    col = copy.deepcopy(CHANGE_OF_LIQUIDATORS)
    col['type'] = 'ceaseLiquidator'

    for rel in col['relationships']:
        for role in rel['roles']:
            role['cessationDate'] = '2026-01-02'

    current_filing_json = _get_col_filing_json(business, col)
    current_filing = factory_completed_filing(business, current_filing_json, filing_date=datetime(2026, 1, 2))
    current_filing._meta_data = {
        'changeOfLiquidators': {
            'lastLiquidationReportDate': '2026-05-15'
        }
    }
    current_filing.save()

    report = Report(current_filing)
    report._business = business

    filing_data = current_filing_json['filing']
    report._format_liquidator_data(filing_data)

    assert filing_data['reportTitle'] == 'Liquidator Cessation'
    assert filing_data['reportDateAndTimeTitle'] == 'Ceased Date and Time:'
    assert filing_data['lastLiquidationReportDate'] == 'May 15, 2026'
    assert filing_data['hasReceivers'] is False
    assert filing_data['hasPoa'] is False
    assert filing_data['courtOrderNumber'] is False

    rels = filing_data.get('relationships', {})
    assert 'appointed' not in rels
    assert 'effectiveDate' in rels
    assert 'ceased' in rels

    ceased_items = rels['ceased']['items']
    assert len(ceased_items) == 2

    first_liquidator = ceased_items[0]
    assert first_liquidator['entity']['familyName'] == 'Miller'
    assert first_liquidator['entity']['givenName'] == 'Phillip Tandy'

    assert 'mailingAddress' in first_liquidator
    assert 'deliveryAddress' in first_liquidator
    assert 'meta' in first_liquidator

    second_liquidator = ceased_items[1]
    assert second_liquidator['entity']['businessName'] == 'Test Business'
    assert 'meta' in second_liquidator

    effective_items = rels['effectiveDate']['items']
    existing_liquidator_found = any(
        item['entity'].get('givenName') == 'EXISTING LIQUIDATOR'
        for item in effective_items
    )
    assert existing_liquidator_found is True

def test_format_intent_liquidator_data(session):
    """Assert _format_liquidator_data correctly formats a intentToLiquidate filing."""
    business = factory_business(identifier='BC1234567', entity_type='BC')

    receiver = factory_party_role(
        delivery_address=factory_address('delivery street', 'delivery'),
        mailing_address=factory_address('mailing street', 'mailing'),
        appointment_date=datetime(2026, 5, 15, 10, 0, 0),
        cessation_date=None,
        officer={
            'firstName': 'first',
            'lastName': 'last',
            'middleInitial': 'mid',
            'partyType': 'person',
            'organizationName': ''
        },
        role_type=PartyRole.RoleTypes.RECEIVER
    )

    receiver.business_id = business.id
    session.add(receiver)
    session.commit()

    col = copy.deepcopy(CHANGE_OF_LIQUIDATORS)
    col['type'] = 'intentToLiquidate'

    current_filing_json = _get_col_filing_json(business, col)
    current_filing = factory_completed_filing(business, current_filing_json, filing_date=datetime(2026, 1, 2))
    current_filing._meta_data = {
        'changeOfLiquidators': {
            'commencementDate': '2026-01-01'
        }
    }
    current_filing.save()

    report = Report(current_filing)
    report._business = business

    filing_data = current_filing_json['filing']

    report._format_liquidator_data(filing_data)

    assert filing_data['reportTitle'] == 'Statement of Intent to Liquidate'
    assert filing_data['reportDateAndTimeTitle'] == 'Summary Date and Time:'
    assert filing_data['commencementDate'] == 'January 1, 2026'
    assert 'lastReportDate' not in filing_data
    assert filing_data['hasReceivers'] is True
    assert filing_data['hasPoa'] is False
    assert filing_data['courtOrderNumber'] is False

    rels = filing_data.get('relationships', {})
    assert 'appointed' in rels
    assert 'effectiveDate' not in rels
    assert 'ceased' not in rels

    appointed_items = rels['appointed']['items']
    assert len(appointed_items) == 2

    assert 'recordsOffice' in filing_data

def test_format_change_address_liquidator_data(session, mocker):
    """Assert _format_liquidator_data correctly formats a changeAddressLiquidator filing."""
    business = factory_business(identifier='BC1234567', entity_type='BC')
    business.in_liquidation = True
    business.in_liquidation_date = datetime(2025, 1, 1)
    business.save()
    _create_previous_liquidation_report(business)

    factory_business_office(business, "liquidationRecordsOffice")
    liquidator = factory_party_role(
        delivery_address=factory_address('delivery street', 'delivery'),
        mailing_address=factory_address('mailing street', 'mailing'),
        appointment_date=datetime(2024, 5, 15, 10, 0, 0),
        cessation_date=None,
        officer={
            'firstName': 'first',
            'lastName': 'last',
            'middleInitial': 'mid',
            'partyType': 'person',
            'organizationName': ''
        },
        role_type=PartyRole.RoleTypes.LIQUIDATOR
    )

    liquidator.business_id = business.id
    session.add(liquidator)
    session.commit()

    col = {
        'type': 'changeAddressLiquidator',
        'changeOfLiquidatorsDate': '2025-05-15',
        'relationships': [
            {
                'entity': {
                    'givenName': 'Phillip Tandy',
                    'familyName': 'Miller',
                    'alternateName': 'Phil Miller',
                    'identifier': f"{liquidator.id}"
                },
                'deliveryAddress': {
                    'streetAddress': 'CHANGED',
                    'addressCity': 'delivery_address city',
                    'addressCountry': 'CA',
                    'postalCode': 'H0H0H0',
                    'addressRegion': 'BC'
                },
                'mailingAddress': {
                    'streetAddress': 'CHANGED',
                    'addressCity': 'mailing_address city',
                    'addressCountry': 'CA',
                    'postalCode': 'H0H0H0',
                    'addressRegion': 'BC'
                },
                'roles': [
                    {
                        'roleType': 'Liquidator'
                    }
                ]
            }
        ],
        'offices': {
            'liquidationRecordsOffice': {
                'deliveryAddress': {
                    'streetAddress': 'CHANGED',
                    'addressCity': 'delivery_address city',
                    'addressCountry': 'CA',
                    'postalCode': 'H0H0H0',
                    'addressRegion': 'BC'
                },
                'mailingAddress': {
                    'streetAddress': 'CHANGED',
                    'addressCity': 'mailing_address city',
                    'addressCountry': 'CA',
                    'postalCode': 'H0H0H0',
                    'addressRegion': 'BC'
                }
            }
        }
    }

    mocker.patch('legal_api.services.VersionedBusinessDetailsService.get_office_revision', return_value={
        'liquidationRecordsOffice': {
            'deliveryAddress': {
                'streetAddress': 'OLD',
                'addressCity': 'delivery_address city',
                'addressCountry': 'CA',
                'postalCode': 'H0H0H0',
                'addressRegion': 'BC'
            },
            'mailingAddress': {
                'streetAddress': 'OLD',
                'addressCity': 'mailing_address city',
                'addressCountry': 'CA',
                'postalCode': 'H0H0H0',
                'addressRegion': 'BC'
            }
        }
    })
    mocker.patch('legal_api.services.VersionedBusinessDetailsService.get_party_revision', return_value=object())
    mocker.patch('legal_api.services.VersionedBusinessDetailsService.party_revision_json', return_value={
        'mailingAddress': {
            'streetAddress': 'Old Mailing Street',
            'addressCity': 'Victoria',
            'addressRegion': 'BC',
            'addressCountry': 'CA',
            'postalCode': 'V8W1P5'
        },
        'deliveryAddress': {
            'streetAddress': 'Old Delivery Street',
            'addressCity': 'Victoria',
            'addressRegion': 'BC',
            'addressCountry': 'CA',
            'postalCode': 'V8W1P4'
        }
    })

    current_filing_json = _get_col_filing_json(business, col)
    current_filing = factory_completed_filing(business, current_filing_json, filing_date=datetime(2026, 1, 2))
    current_filing._meta_data = {
        'changeOfLiquidators': {
            'lastLiquidationReportDate': '2026-05-15'
        }
    }
    current_filing.save()

    report = Report(current_filing)
    report._business = business

    filing_data = current_filing_json['filing']
    report._format_liquidator_data(filing_data)

    assert filing_data['reportTitle'] == 'Liquidator (or Records) Address Change'
    assert filing_data['reportDateAndTimeTitle'] == 'Change Date and Time:'
    assert filing_data['lastLiquidationReportDate'] == 'May 15, 2026'
    assert filing_data['hasReceivers'] is False
    assert filing_data['hasPoa'] is False
    assert filing_data['courtOrderNumber'] is False

    rels = filing_data.get('relationships', {})
    assert 'appointed' not in rels
    assert 'effectiveDate' in rels
    assert 'ceased' not in rels

    effective = rels['effectiveDate']['items']
    assert len(effective) == 1
    changed_rel = effective[0]
    assert changed_rel['mailingAddress']['changed'] is True
    assert changed_rel['deliveryAddress']['changed'] is True

    assert 'recordsOffice' in filing_data
    assert filing_data['recordsOffice']['mailingAddress']['changed'] is True
    assert filing_data['recordsOffice']['deliveryAddress']['changed'] is True


@pytest.mark.parametrize('founding_date, lr_year, lr_date_str, expected_lr_date_display', [
    (datetime(2020, 5, 10, tzinfo=UTC), 2025, '2025-05-10', 'May 10, 2025'),
    (datetime(2020, 2, 29, tzinfo=UTC), 2025, '2025-03-01', 'March 1, 2025'),
])
def test_format_liquidation_report_data(session, founding_date, lr_year, lr_date_str, expected_lr_date_display):
    """Assert _format_liquidator_data correctly formats a liquidationReport filing including Feb 29 founding date."""
    business = factory_business(identifier='BC7654321', entity_type='BC')
    business.founding_date = founding_date
    business.in_liquidation = True
    business.in_liquidation_date = datetime(2024, 3, 1, tzinfo=UTC)
    business.last_lr_year = lr_year
    business.save()

    col = {
        'type': 'liquidationReport'
    }

    current_filing_json = _get_col_filing_json(business, col)
    current_filing = factory_completed_filing(business, current_filing_json, filing_date=datetime(2025, 4, 1))
    current_filing._meta_data = {
        'changeOfLiquidators': {
            'liquidationReportDate': lr_date_str,
            'liquidationReportYear': lr_year
        }
    }
    current_filing.save()

    report = Report(current_filing)
    report._business = business

    filing_data = current_filing_json['filing']
    report._format_liquidator_data(filing_data)

    assert filing_data['reportTitle'] == f'{lr_year} Liquidation Report'
    assert filing_data['reportDateAndTimeTitle'] == 'Filed Date and Time:'
    assert filing_data['liquidationReportDate'] == expected_lr_date_display
    assert 'recordsOffice' not in filing_data
    assert 'relationships' not in filing_data


def test_format_liquidator_data_no_crash_when_prev_in_liquidation_date_none(session):
    """Assert _format_liquidator_data does not crash when in_liquidation_date is None on initial intent/appoint."""
    business = factory_business(identifier='BC1111111', entity_type='BC')
    business.in_liquidation = False
    business.in_liquidation_date = None
    business.save()

    col = copy.deepcopy(CHANGE_OF_LIQUIDATORS)
    col['type'] = 'intentToLiquidate'

    current_filing_json = _get_col_filing_json(business, col)
    current_filing = factory_completed_filing(business, current_filing_json, filing_date=datetime(2026, 1, 2))
    # On first intentToLiquidate, filer adds commencementDate to metadata
    current_filing._meta_data = {
        'changeOfLiquidators': {
            'commencementDate': '2026-01-02'
        }
    }
    current_filing.save()

    report = Report(current_filing)
    report._business = business

    filing_data = current_filing_json['filing']
    # Must not raise an exception even though business.in_liquidation_date is None
    report._format_liquidator_data(filing_data)

    assert filing_data['reportTitle'] == 'Statement of Intent to Liquidate'
    assert filing_data['commencementDate'] == 'January 2, 2026'
    assert 'lastLiquidationReportDate' not in filing_data

@pytest.mark.parametrize(
    "agm_location, expected_location",
    [
        (
            {"country": "CA", "city": "Calgary", "region": "AB"},
            "Calgary, Alberta, Canada",
        ),
        (
            {"country": "US", "city": "Seattle", "region": "WA"},
            "Seattle, Washington, United States",
        ),
        (
            {"country": "JP", "city": "Tokyo", "region": "TK"},
            "Tokyo, TK, Japan",
        ),
        (
            {"country": "JP", "city": "Tokyo"},
            "Tokyo, Japan",
        ),
        (
            {"country": "JP", "city": "Tokyo", "region": None},
            "Tokyo, Japan",
        ),
        (
            "Calgary, Alberta, Canada",
            "Calgary, Alberta, Canada",
        ),
        (
            "Tokyo, Japan",
            "Tokyo, Japan",
        ),
    ],
)
def test_format_agm_location_change_data(session, agm_location, expected_location):
    """Test formatting AGM location change data for both location formats."""
    filing_template = copy.deepcopy(AGM_LOCATION_CHANGE)
    filing_template["agmLocation"] = agm_location

    report = create_report(
        "BC1234567",
        "BC",
        "letterOfAgmLocationChange",
        "agmLocationChange",
        filing_template,
    )

    with patch(
        "legal_api.reports.report.VersionedBusinessDetailsService.get_office_revision",
        return_value={},
    ):
        filing_data = report._filing.filing_json["filing"]
        report._format_agm_location_change_data(filing_data)

    assert filing_data["location"] == expected_location


@pytest.mark.parametrize('test_name, agm_extension, expected_original_agm_date, expected_extended_agm_date', [
    ('FIRST_AGM_FIRST_EXT',
     {'year': '2026', 'isFirstAgm': True, 'extReqForAgmYear': False, 'expireDateApprovedExt': '2027-06-05'},
     'December 5, 2026', 'June 5, 2027'),
    ('FIRST_AGM_MORE_EXT',
     {'year': '2026', 'isFirstAgm': True, 'extReqForAgmYear': True, 'expireDateCurrExt': '2027-06-05',
      'expireDateApprovedExt': '2027-12-05'},
     'June 5, 2027', 'December 5, 2027'),
    ('SUBSEQUENT_AGM_FIRST_EXT',
     {'year': '2026', 'isFirstAgm': False, 'extReqForAgmYear': False, 'prevAgmRefDate': '2025-06-01',
      'expireDateApprovedExt': '2027-03-01'},
     'September 1, 2026', 'March 1, 2027'),
    ('SUBSEQUENT_AGM_FIRST_EXT_END_OF_AGM_YEAR',
     {'year': '2026', 'isFirstAgm': False, 'extReqForAgmYear': False, 'prevAgmRefDate': '2025-11-15',
      'expireDateApprovedExt': '2027-06-30'},
     'December 31, 2026', 'June 30, 2027'),
    # granted when the AGM was due 15 months after the previous one, with no end of AGM year limit
    ('SUBSEQUENT_AGM_FIRST_EXT_BEFORE_END_OF_AGM_YEAR_LIMIT',
     {'year': '2024', 'isFirstAgm': False, 'extReqForAgmYear': False, 'prevAgmRefDate': '2023-11-15',
      'expireDateApprovedExt': '2025-08-15'},
     'February 15, 2025', 'August 15, 2025'),
    ('SUBSEQUENT_AGM_MORE_EXT',
     {'year': '2026', 'isFirstAgm': False, 'extReqForAgmYear': True, 'prevAgmRefDate': '2025-11-15',
      'expireDateCurrExt': '2027-06-30', 'expireDateApprovedExt': '2027-12-31'},
     'June 30, 2027', 'December 31, 2027'),
])
def test_format_agm_extension_data(session, test_name, agm_extension,
                                   expected_original_agm_date, expected_extended_agm_date):
    """Assert the AGM extension letter shows the dates the extension runs from and to."""
    report = create_report('BC1234567', 'BC', 'letterOfAgmExtension', 'agmExtension', AGM_EXTENSION)
    # 8:00 pm Pacific on June 5 is stored as June 6 UTC
    report._business.founding_date = datetime(2025, 6, 6, 3, tzinfo=UTC)
    report._filing._meta_data = {
        'agmExtension': {'totalApprovedExt': 6, 'extensionDuration': 6, 'isFinalExtension': False, **agm_extension}
    }

    with patch('legal_api.reports.report.VersionedBusinessDetailsService.get_office_revision', return_value={}):
        filing_data = report._filing.filing_json['filing']
        report._format_agm_extension_data(filing_data)

    assert filing_data['original_agm_date'] == expected_original_agm_date
    assert filing_data['extended_agm_date'] == expected_extended_agm_date


@pytest.mark.parametrize('test_name, status, agm_extension, meta_data, review_comments, expected_decline_reason, '
                         'expected_extended_agm_date', [
    ('awaiting_review', 'AWAITING_REVIEW', AGM_EXTENSION, None, None, '', ''),
    ('rejected', 'REJECTED', AGM_EXTENSION, None,
     'The business is not in good standing.\n\nThe request period for this AGM has expired.\n',
     'The business is not in good standing.\n\nThe request period for this AGM has expired.', ''),
    # auth-web pre-fills the decline reason from the eligibility result, numbering it when there are several
    ('rejected_prefilled_by_auth_web', 'REJECTED', AGM_EXTENSION, None,
     'The extension cannot be granted for the following reasons:\n1. The business is not in good standing.\n'
     '2. The request period for this AGM has expired.',
     'The extension cannot be granted for the following reasons:\n1. The business is not in good standing.\n'
     '2. The request period for this AGM has expired.', ''),
    ('rejected_no_comment', 'REJECTED', AGM_EXTENSION, None, '', '', ''),
    ('completed_date_in_filing', 'COMPLETED', AGM_EXTENSION, None, None, '', 'October 10, 2023'),
    ('completed_date_in_meta', 'COMPLETED', {**AGM_EXTENSION, 'expireDateApprovedExt': None},
     {'agmExtension': {'expireDateApprovedExt': '2027-09-01'}}, None, '', 'September 1, 2027'),
    ('paid', 'PAID', AGM_EXTENSION, None, None, '', 'October 10, 2023'),
])
def test_format_agm_extension_request_data(session, test_name, status, agm_extension, meta_data, review_comments,
                                           expected_decline_reason, expected_extended_agm_date):
    """Assert the AGM Extension Request shows the request detail and the outcome for its status."""
    report = create_report('BC1234567', 'BC', 'agmExtension', 'agmExtension', agm_extension)
    report._filing.skip_status_listener = True
    report._filing._status = status
    report._filing._meta_data = meta_data
    report._filing.save()
    if review_comments is not None:
        review = Review()
        review.filing_id = report._filing.id
        review.identifier = 'BC1234567'
        review.status = ReviewStatus.REJECTED
        review_result = ReviewResult()
        review_result.status = ReviewStatus.REJECTED
        review_result.comments = review_comments
        review.review_results.append(review_result)
        review.save()

    filing_data = report._filing.filing_json['filing']
    report._format_agm_extension_request_data(filing_data)

    assert filing_data['is_first_agm'] is True
    assert filing_data['agm_year'] == '2023'
    assert filing_data['prev_agm_ref_date'] == 'October 10, 2023'
    assert filing_data['ext_req_for_agm_year'] is True
    assert filing_data['expire_date_curr_ext'] == 'October 10, 2023'
    assert filing_data['decline_reason'] == expected_decline_reason
    assert filing_data['extended_agm_date'] == expected_extended_agm_date


def test_agm_extension_request_template():
    """Assert the AGM Extension Request template renders each outcome from the formatted data."""
    from jinja2 import Environment
    report = Report(None)
    report._report_key = 'agmExtension'
    template = Environment(autoescape=True).from_string(report._get_template())
    base = {
        'header': {'name': 'agmExtension', 'filingId': 1, 'status': 'AWAITING_REVIEW'},
        'report_date_time': 'October 3, 2024 at 6:03 am Pacific time',
        'business': {'identifier': 'BC1234567', 'legalName': 'TEST INC.', 'legalType': 'BC'},
        'entityDescription': 'BC Limited Company', 'entityAct': 'Business Corporations Act',
        'registrarInfo': {'name': 'T.K. SPARKS', 'signature': ''},
        'filing_date_time': 'October 3, 2024 at 6:00 am Pacific time',
        'recognition_date_time': 'October 3, 2024 at 6:00 am Pacific time',
        'is_first_agm': False, 'agm_year': '2026', 'prev_agm_ref_date': 'October 30, 2026',
        'ext_req_for_agm_year': True, 'expire_date_curr_ext': 'October 30, 2026',
        'decline_reason': '', 'extended_agm_date': ''
    }

    pending = template.render(base)
    assert 'BC Registries will review your documents and contact you with the results.' in pending
    assert 'Most recent annual reference date or AGM date:' in pending
    assert 'Date of Extension Expiry:' in pending
    assert 'Recognition Date and Time:' in pending
    assert '<div class="bold pt-2">Retrieved Date and Time:</div>' in pending
    assert 'October 3, 2024 at 6:03 am Pacific time' in pending
    assert '[[' not in pending

    declined = template.render({**base, 'decline_reason': 'The business is not in good standing.\n'
                                                          'The request period for this AGM has expired.'})
    assert 'Reason for decline:' in declined
    # the staff comment is free text: shown as written, line breaks kept, markup escaped
    assert ('<div class="pt-2" style="white-space: pre-line;">The business is not in good standing.\n'
            'The request period for this AGM has expired.</div>') in declined
    assert '<li>' not in declined
    escaped = template.render({**base, 'decline_reason': 'Fees <b>not</b> paid'})
    assert 'Fees &lt;b&gt;not&lt;/b&gt; paid' in escaped

    approved = template.render({**base, 'header': {**base['header'], 'status': 'COMPLETED'},
                                'extended_agm_date': 'September 1, 2027'})
    assert 'The AGM date has been extended to September 1, 2027.' in approved
    assert 'Reason for decline' not in approved
    # the DRS adds the retrieved date to the stored copy of a completed request
    assert '<div class="bold pt-2">Retrieved Date and Time:</div>' not in approved
    assert 'October 3, 2024 at 6:03 am Pacific time' not in approved

    first_agm = template.render({**base, 'is_first_agm': True, 'ext_req_for_agm_year': False})
    assert 'Most recent annual reference date or AGM date:' not in first_agm
    assert 'Date of Extension Expiry:' not in first_agm
# ---------------------------------------------------------------------------
# Tests for Report._set_amalgamating_businesses
# ---------------------------------------------------------------------------

def _make_report_with_amalgamating_businesses(amalgamating_businesses_list, session,
                                               identifier='BC9900001', entity_type='BC'):
    """Return a Report instance whose filing_json contains the given amalgamatingBusinesses list."""
    filing_json = copy.deepcopy(FILING_HEADER)
    filing_json['filing']['header']['name'] = 'amalgamationApplication'
    filing_json['filing']['business']['identifier'] = identifier
    filing_json['filing']['business']['legalType'] = entity_type
    filing_json['filing']['amalgamationApplication'] = {
        'amalgamatingBusinesses': amalgamating_businesses_list,
        'type': 'regular',
        'courtApproval': False,
    }

    business = factory_business(identifier=identifier, entity_type=entity_type)
    filing = factory_completed_filing(business, filing_json)

    report = Report(filing)
    report._business = business
    report._report_key = 'amalgamationApplication'
    return report


@pytest.mark.parametrize(
    'test_name, foreign_jurisdiction, foreign_region, expected_jurisdiction',
    [
        ('a-prefix-identifier', 'US', 'WA', 'United States'),
        ('ca-province', 'CA', 'AB', 'Alberta'),
    ],
    ids=[
        '_set_amalgamating_businesses: foreign with A-prefix identifier',
        '_set_amalgamating_businesses: foreign CA province',
    ]
)
def test_set_amalgamating_businesses_foreign(
        session, monkeypatch, test_name,
        foreign_jurisdiction, foreign_region, expected_jurisdiction):
    """Assert a foreign entry renders from the filing alone - N/A identifier, COLIN never called."""
    foreign_identifier = 'A1234567'
    foreign_name = 'Foreign Corp'

    amalgamating_businesses = [
        {
            'identifier': foreign_identifier,
            'legalName': foreign_name,
            'foreignJurisdiction': {
                'country': foreign_jurisdiction,
                'region': foreign_region,
            },
        }
    ]

    report = _make_report_with_amalgamating_businesses(amalgamating_businesses, session)

    colin_call_count = {'count': 0}

    def mock_colin(id_):
        colin_call_count['count'] += 1
        return None, None

    monkeypatch.setattr(ColinService, 'query_business', mock_colin)

    filing = report._filing.filing_json['filing']
    report._set_amalgamating_businesses(filing)

    ting_businesses = filing.get('amalgamatingBusinesses', [])
    assert len(ting_businesses) == 1
    entry = ting_businesses[0]

    assert entry['legalName'] == foreign_name
    assert entry['identifier'] == 'N/A'
    assert entry['jurisdiction'] == expected_jurisdiction
    assert colin_call_count['count'] == 0


@pytest.mark.parametrize(
    'colin_jurisdiction, expected_jurisdiction',
    [
        ('ON', 'Ontario'),
        ('FD', 'Federal'),
    ],
    ids=[
        '_set_amalgamating_businesses: expro ON',
        '_set_amalgamating_businesses: expro FD federal',
    ]
)
def test_set_amalgamating_businesses_expro(session, monkeypatch, colin_jurisdiction, expected_jurisdiction):
    """Assert an expro entry (identifier only) resolves its name and home jurisdiction from COLIN."""
    expro_identifier = 'A1234567'

    amalgamating_businesses = [
        {
            'role': 'amalgamating',
            'identifier': expro_identifier,
        }
    ]

    report = _make_report_with_amalgamating_businesses(amalgamating_businesses, session)

    def mock_colin(id_):
        assert id_ == expro_identifier
        return {'business': {'legalName': 'Expro Corp', 'legalType': 'A',
                             'jurisdiction': colin_jurisdiction}}, HTTPStatus.OK

    monkeypatch.setattr(ColinService, 'query_business', mock_colin)

    filing = report._filing.filing_json['filing']
    report._set_amalgamating_businesses(filing)

    ting_businesses = filing.get('amalgamatingBusinesses', [])
    assert len(ting_businesses) == 1
    entry = ting_businesses[0]

    assert entry['identifier'] == expro_identifier
    assert entry['legalName'] == 'Expro Corp'
    assert entry['jurisdiction'] == expected_jurisdiction
    assert entry['isBcCompany'] is False
    assert entry['isExtraprovincial'] is True


def test_set_amalgamating_businesses_bc_domestic(session, monkeypatch):
    """Assert that _set_amalgamating_businesses correctly formats a domestic BC ting business."""
    bc_identifier = 'BC8887776'
    bc_legal_name = 'Ting Corp Ltd.'

    amalgamating_businesses = [
        {
            'identifier': bc_identifier,
            # No legalName key: domestic businesses trigger the ting_business path
        }
    ]

    report = _make_report_with_amalgamating_businesses(amalgamating_businesses, session)

    # Provide a mock ting_business from _get_versioned_amalgamating_business
    ting_mock = MagicMock()
    ting_mock._identifier = bc_identifier  # pylint: disable=protected-access
    ting_mock.legal_name = bc_legal_name
    report._get_versioned_amalgamating_business = lambda id_: ting_mock

    # COLIN must not be called for domestic businesses
    monkeypatch.setattr(ColinService, 'query_business',
                        lambda id_: (_ for _ in ()).throw(AssertionError('COLIN must not be called for domestic businesses')))

    filing = report._filing.filing_json['filing']
    report._set_amalgamating_businesses(filing)

    ting_businesses = filing.get('amalgamatingBusinesses', [])
    assert len(ting_businesses) == 1
    entry = ting_businesses[0]

    assert entry['legalName'] == bc_legal_name
    assert entry['identifier'] == bc_identifier
    assert entry['jurisdiction'] == 'British Columbia'


def test_set_amalgamating_businesses_foreign_non_a_prefix(session, monkeypatch):
    """Assert that a foreign business with a non-A identifier is not treated as expro and COLIN is not called."""
    foreign_identifier = 'UK9876543'
    foreign_name = 'UK Corp'

    amalgamating_businesses = [
        {
            'identifier': foreign_identifier,
            'legalName': foreign_name,
            'foreignJurisdiction': {'country': 'GB', 'region': None},
        }
    ]

    report = _make_report_with_amalgamating_businesses(amalgamating_businesses, session)

    colin_call_count = {'count': 0}

    def mock_colin_no_call(id_):
        colin_call_count['count'] += 1
        return None, None

    monkeypatch.setattr(ColinService, 'query_business', mock_colin_no_call)

    filing = report._filing.filing_json['filing']
    report._set_amalgamating_businesses(filing)

    ting_businesses = filing.get('amalgamatingBusinesses', [])
    assert len(ting_businesses) == 1
    entry = ting_businesses[0]

    assert entry['identifier'] == 'N/A'
    assert entry['legalName'] == foreign_name
    assert entry['jurisdiction'] == 'United Kingdom'
    assert colin_call_count['count'] == 0


def test_set_amalgamating_businesses_colin(session, monkeypatch):
    """Assert a COLIN business entry (identifier only, no LEAR row) resolves its name from COLIN."""
    colin_identifier = 'BC5556667'

    amalgamating_businesses = [
        {
            'role': 'amalgamating',
            'identifier': colin_identifier,
        }
    ]

    report = _make_report_with_amalgamating_businesses(amalgamating_businesses, session)

    def mock_colin(id_):
        assert id_ == colin_identifier
        return {'business': {'legalName': 'Colin Corp Ltd.', 'legalType': 'BC'}}, HTTPStatus.OK

    monkeypatch.setattr(ColinService, 'query_business', mock_colin)

    filing = report._filing.filing_json['filing']
    report._set_amalgamating_businesses(filing)

    ting_businesses = filing.get('amalgamatingBusinesses', [])
    assert len(ting_businesses) == 1
    entry = ting_businesses[0]

    assert entry['identifier'] == colin_identifier
    assert entry['legalName'] == 'Colin Corp Ltd.'
    assert entry['jurisdiction'] == 'British Columbia'


@pytest.mark.parametrize('resolution_dates', [
    ['2020-05-13'],
    [{'date': '2020-05-13'}],
])
def test_format_amalgamation_data_uses_filing_json(session, resolution_dates):
    """Assert short-form report data comes from the filing json - not rebuilt from the primary/holding DB rows."""
    identifier = 'BC9900002'
    filing_json = copy.deepcopy(FILING_HEADER)
    filing_json['filing']['header']['name'] = 'amalgamationApplication'
    filing_json['filing']['business']['identifier'] = identifier
    filing_json['filing']['business']['legalType'] = 'BC'
    filing_json['filing']['amalgamationApplication'] = copy.deepcopy(AMALGAMATION_APPLICATION)
    aml = filing_json['filing']['amalgamationApplication']
    aml['type'] = 'vertical'
    aml['amalgamatingBusinesses'] = [
        {'role': 'holding', 'identifier': 'US7654321', 'legalName': 'Foreign Holding Corp',
         'foreignJurisdiction': {'country': 'US', 'region': 'WA'}}
    ]
    aml['shareStructure']['resolutionDates'] = resolution_dates

    business = factory_business(identifier=identifier, entity_type='BC')
    filing = factory_completed_filing(business, filing_json)

    report = Report(filing)
    report._business = business
    report._report_key = 'amalgamationApplication'

    filing_data = report._filing.filing_json['filing']
    report._format_amalgamation_data(filing_data)

    assert filing_data['nameRequest']['legalName'] == aml['nameRequest']['legalName']
    assert len(filing_data['offices']) == len(aml['offices'])
    assert len(filing_data['parties']) == len(aml['parties'])
    assert filing_data['shareClasses'] == aml['shareStructure']['shareClasses']
    assert filing_data['resolutions'] == [{'date': 'May 13, 2020'}]


@pytest.mark.parametrize('resolution_dates,expected', [
    ([], []),
    (['2020-05-13'], [{'date': 'May 13, 2020'}]),
    ([{'date': '2026-09-25'}], [{'date': 'September 25, 2026'}]),
    ([{'id': 7, 'date': '2020-05-13'}, {'date': '2026-09-25'}], [{'date': 'May 13, 2020'}, {'date': 'September 25, 2026'}]),
    (['2020-05-13', {'date': '2026-09-25'}], [{'date': 'May 13, 2020'}, {'date': 'September 25, 2026'}]),
])
def test_format_resolution_dates(resolution_dates, expected):
    """Assert resolution dates are formatted from both the legacy string and the {date} object shape."""
    assert Report(None)._format_resolution_dates(resolution_dates) == expected


@pytest.mark.parametrize('filing_type,expected_report_type', [
    ('dissolution', 'FILING-2'),
    ('specialResolution', 'FILING'),
])
def test_special_resolution_drs_report_type(session, filing_type, expected_report_type):
    """Assert a special resolution accompanying another filing uses a distinct DRS report type (#34299).

    When stored with the same FILING report type as the filing's own report, the DRS-first lookup
    serves whichever of the two documents was stored first.
    """
    identifier = 'CP1234567'
    business = factory_business(identifier=identifier, entity_type='CP')

    filing_json = copy.deepcopy(FILING_HEADER)
    filing_json['filing']['header']['name'] = filing_type
    filing_json['filing']['business']['identifier'] = identifier
    filing_json['filing']['business']['legalType'] = 'CP'
    if filing_type == 'dissolution':
        filing_json['filing']['dissolution'] = copy.deepcopy(DISSOLUTION)
        filing_json['filing']['dissolution']['dissolutionType'] = 'voluntary'
    filing_json['filing']['specialResolution'] = copy.deepcopy(SPECIAL_RESOLUTION)
    filing = factory_completed_filing(business, filing_json)

    report = Report(filing)
    report._report_key = 'specialResolution'
    report._document_service = MagicMock()
    report._document_service.get_filing_report_by_filing_id.return_value = (b'pdf', HTTPStatus.OK)

    response = report._get_report()

    report._document_service.get_filing_report_by_filing_id.assert_called_once_with(
        identifier, filing.id, expected_report_type)
    assert response.status_code == HTTPStatus.OK


@pytest.mark.parametrize('filing_type,report_key,expected_report_type', [
    ('annualReport', 'annualReport', 'FILING'),
    ('annualReport', 'changeOfDirectors', 'FILING-2'),
    ('annualReport', 'changeOfAddress', 'FILING-4'),
    ('changeOfDirectors', 'changeOfDirectors', 'FILING'),
    ('changeOfAddress', 'changeOfAddress', 'FILING'),
])
def test_coop_annual_report_drs_report_types(session, filing_type, report_key, expected_report_type):
    """Assert each legal filing bundled in a coop annual report uses a distinct DRS report type (#34457).

    When stored with the same FILING report type as the annual report's own output, the DRS-first
    lookup serves whichever of the documents was stored first, so every output shows the same content.
    """
    identifier = 'CP1234567'
    business = factory_business(identifier=identifier, entity_type='CP')

    filing_json = copy.deepcopy(FILING_HEADER)
    filing_json['filing']['header']['name'] = filing_type
    filing_json['filing']['business']['identifier'] = identifier
    filing_json['filing']['business']['legalType'] = 'CP'
    if filing_type == 'annualReport':
        filing_json['filing']['annualReport'] = copy.deepcopy(ANNUAL_REPORT['filing']['annualReport'])
    if report_key == 'changeOfDirectors':
        filing_json['filing']['changeOfDirectors'] = copy.deepcopy(CHANGE_OF_DIRECTORS)
    if report_key == 'changeOfAddress':
        filing_json['filing']['changeOfAddress'] = copy.deepcopy(CHANGE_OF_ADDRESS)
    filing = factory_completed_filing(business, filing_json)

    report = Report(filing)
    report._report_key = report_key
    report._document_service = MagicMock()
    report._document_service.get_filing_report_by_filing_id.return_value = (b'pdf', HTTPStatus.OK)

    response = report._get_report()

    report._document_service.get_filing_report_by_filing_id.assert_called_once_with(
        identifier, filing.id, expected_report_type)
    assert response.status_code == HTTPStatus.OK


def _make_static_report_filing(identifier, document_type, file_key):
    """Create a completed coop dissolution filing with an uploaded document row."""
    from business_model.models import Document

    business = factory_business(identifier=identifier, entity_type='CP')
    filing_json = copy.deepcopy(FILING_HEADER)
    filing_json['filing']['header']['name'] = 'dissolution'
    filing_json['filing']['business']['identifier'] = identifier
    filing_json['filing']['business']['legalType'] = 'CP'
    filing_json['filing']['dissolution'] = copy.deepcopy(DISSOLUTION)
    filing = factory_completed_filing(business, filing_json, filing_date=LegislationDatetime.now())

    document = Document(type=document_type, file_key=file_key, filing_id=filing.id, business_id=business.id)
    db.session.add(document)
    db.session.commit()
    return filing


def _make_pdf_bytes(text, pages=1):
    """Build a minimal pdf with the given number of pages."""
    import io as _io

    from reportlab.lib.pagesizes import letter as _letter
    from reportlab.pdfgen import canvas as _canvas

    buffer = _io.BytesIO()
    can = _canvas.Canvas(buffer, pagesize=_letter)
    for page_num in range(pages):
        can.drawString(100, 700, f'{text} page {page_num + 1}')
        can.showPage()
    can.save()
    return buffer.getvalue()


@pytest.mark.parametrize('test_name,file_key', [
    ('drs_key', 'COOP-DS0000101951'),
])
def test_get_static_report_drs_dispatch(session, test_name, file_key):
    """Assert static report documents are served from DRS (#34300)."""
    from legal_api.services import doc_service

    filing = _make_static_report_filing('CP1234567', 'coop_rules', file_key)

    report = Report(filing)
    drs_response = MagicMock(content=b'drs-pdf', status_code=HTTPStatus.OK)
    with patch.object(doc_service, 'get_document', return_value=drs_response) as mock_drs:
        response = report.get_pdf(report_type='certifiedRules')

    mock_drs.assert_called_once_with('DS0000101951', 'COOP', doc_binary=True)
    assert response.data == b'drs-pdf'


def test_affidavit_static_report_certification(session):
    """Assert DRS-served affidavit bytes pass through untouched (no double stamping, #34424)."""
    from legal_api.services import doc_service

    identifier = 'CP1234567'
    filing = _make_static_report_filing(identifier, 'affidavit', 'COOP-DS0000101951')
    # two pages so the stamp can be shown to land on the first page only
    pdf_bytes = _make_pdf_bytes('Affidavit body', pages=2)

    drs_response = MagicMock(content=pdf_bytes, status_code=HTTPStatus.OK)
    with patch.object(doc_service, 'get_document', return_value=drs_response):
        response = Report(filing).get_pdf(report_type='affidavit')

    # DRS-served bytes pass through untouched (the DRS stamp, when configured, is already in them)
    assert response.get_data() == pdf_bytes


@pytest.mark.parametrize('prev_court_order, court_order, file_num_changed, effect_changed, details_changed', [
    ({"id": 1,"filingId": 2,"fileNumber": "99999990","effectOfOrder": None, "orderDetails": None},
     {"filingId": 2, "fileNumber": "99999991", "effectOfOrder": "planOfArrangement"},
     True, True, False),
    ({"id": 1,"filingId": 2,"fileNumber": None,"effectOfOrder": None, "orderDetails": None},
     {"filingId": 2, "fileNumber": "99999991"},
     True, False, False),
    ({"id": 1,"filingId": 2,"fileNumber": "99999990","effectOfOrder": None, "orderDetails": None},
     {"filingId": 2, "fileNumber": "99999990", "effectOfOrder": "planOfArrangement"},
     False, True, False),
    ({"id": 1,"filingId": 2,"fileNumber": "99999990","effectOfOrder": "planOfArrangement", "orderDetails": None},
     {"filingId": 2, "fileNumber": "99999990"},
     False, True, False),
    ({"id": 1,"filingId": 2,"fileNumber": "99999990","effectOfOrder": "xxx", "orderDetails": None},
     {"filingId": 2, "fileNumber": "99999990", "effectOfOrder": "planOfArrangement"},
     False, True, False),
    ({"id": 1,"filingId": 2,"fileNumber": "99999990","effectOfOrder": None, "orderDetails": None},
     {"filingId": 2, "fileNumber": "99999990", "orderDetails": "test"},
     False, False, True),
    ({"id": 1,"filingId": 2,"fileNumber": "99999990","effectOfOrder": None, "orderDetails": "xxx"},
     {"filingId": 2, "fileNumber": "99999990", "orderDetails": "test"},
     False, False, True),
    ({"id": 1,"filingId": 2,"fileNumber": "99999990","effectOfOrder": None, "orderDetails": "test"},
     {"filingId": 2, "fileNumber": "99999990"},
     False, False, True),
])
def test_court_order_updated(prev_court_order, court_order, file_num_changed, effect_changed, details_changed):
    """Assert court order change flags update works as expected."""
    Report._set_court_order_changed(prev_court_order, court_order)
    if file_num_changed:
        assert court_order.get("fileNumberChanged")
    else:
        assert "fileNumberChanged" not in court_order

    if effect_changed:
        assert court_order.get("effectOfOrderChanged")
    else:
        assert "effectOfOrderChanged" not in court_order

    if details_changed:
        assert court_order.get("orderDetailsChanged")
    else:
        assert "orderDetailsChanged" not in court_order


@pytest.mark.parametrize('mailing, delivery, expected', [
    (None, None, True),
    ({'streetAddress': 'a'}, None, False),
    (None, {'streetAddress': 'a'}, False),
    ({"id": 1, "postalCode": "V8W 0E9","addressCity": "Victoria","addressRegion": "BC","streetAddress": "510-840 Fort St","addressCountry": "CA","deliveryInstructions": "","streetAddressAdditional": ""},
     {"id": 2, "postalCode": "V8W 0E9","addressCity": "Victoria","addressRegion": "BC","streetAddress": "510-840 Fort St","addressCountry": "CA","deliveryInstructions": "","streetAddressAdditional": ""},
      True),
    ({"id": 1, "postalCode": "V8W 1E9","addressCity": "Victoria","addressRegion": "BC","streetAddress": "510-840 Fort St","addressCountry": "CA","deliveryInstructions": "","streetAddressAdditional": ""},
     {"id": 2, "postalCode": "V8W 0E9","addressCity": "Victoria","addressRegion": "BC","streetAddress": "510-840 Fort St","addressCountry": "CA","deliveryInstructions": "","streetAddressAdditional": ""},
      False),
    ({"id": 1, "postalCode": "V8W 0E9","addressCity": "Victoria","addressRegion": "BC","streetAddress": "510-840 Fort St","addressCountry": "CA","deliveryInstructions": "","streetAddressAdditional": ""},
     {"id": 2, "postalCode": "V8W 0E9","addressCity": "Vancouver","addressRegion": "BC","streetAddress": "510-840 Fort St","addressCountry": "CA","deliveryInstructions": "","streetAddressAdditional": ""},
      False),
    ({"id": 1, "postalCode": "V8W 0E9","addressCity": "Victoria","addressRegion": "BC","streetAddress": "510-840 Fort St","addressCountry": "CA","deliveryInstructions": "","streetAddressAdditional": ""},
     {"id": 2, "postalCode": "V8W 0E9","addressCity": "Victoria","addressRegion": "AB","streetAddress": "510-840 Fort St","addressCountry": "CA","deliveryInstructions": "","streetAddressAdditional": ""},
      False),
    ({"id": 1, "postalCode": "V8W 0E9","addressCity": "Victoria","addressRegion": "BC","streetAddress": "510-840 Fort St","addressCountry": "CA","deliveryInstructions": "","streetAddressAdditional": ""},
     {"id": 2, "postalCode": "V8W 0E9","addressCity": "Victoria","addressRegion": "BC","streetAddress": "510-1840 Fort St","addressCountry": "CA","deliveryInstructions": "","streetAddressAdditional": ""},
      False),
    ({"id": 1, "postalCode": "V8W 0E9","addressCity": "Victoria","addressRegion": "BC","streetAddress": "510-840 Fort St","addressCountry": "CA","deliveryInstructions": "","streetAddressAdditional": ""},
     {"id": 2, "postalCode": "V8W 0E9","addressCity": "Victoria","addressRegion": "BC","streetAddress": "510-840 Fort St","addressCountry": "US","deliveryInstructions": "","streetAddressAdditional": ""},
      False),
    ({"id": 1, "postalCode": "V8W 0E9","addressCity": "Victoria","addressRegion": "BC","streetAddress": "510-840 Fort St","addressCountry": "CA","deliveryInstructions": "","streetAddressAdditional": ""},
     {"id": 2, "postalCode": "V8W 0E9","addressCity": "Victoria","addressRegion": "BC","streetAddress": "510-840 Fort St","addressCountry": "CA","deliveryInstructions": "xxx","streetAddressAdditional": ""},
      False),
    ({"id": 1, "postalCode": "V8W 0E9","addressCity": "Victoria","addressRegion": "BC","streetAddress": "510-840 Fort St","addressCountry": "CA","deliveryInstructions": "","streetAddressAdditional": ""},
     {"id": 2, "postalCode": "V8W 0E9","addressCity": "Victoria","addressRegion": "BC","streetAddress": "510-840 Fort St","addressCountry": "CA","deliveryInstructions": "","streetAddressAdditional": "xxx"},
      False),
])
def test_delivery_same_as_mailing(mailing, delivery, expected):
    """Assert delivery same as mailing works as expected."""
    assert Report._delivery_same_as_mailing(mailing, delivery) is expected


@pytest.mark.parametrize('prev_party_json, party, expected', [
    (None, None, False),
    ({'officer': {'name': 'test@gmail.com'}}, None, False),
    (None, {'officer': {'name': 'test@gmail.com'}}, False),
    ({'officer': {'name': 'test@gmail.com'}}, {'officer': {'name': 'test@gmail.com'}}, False),
    ({'officer': {'email': 'test@gmail.com'}}, None, False),
    ({'officer': {'name': 'test@gmail.com'}}, {'officer': {'email': 'test@gmail.com'}}, True),
    ({'officer': {'email': 'test@gmail.com'}}, {'officer': {'name': 'test@gmail.com'}}, True),
    ({'officer': {'email': 'test@gmail.com'}}, {'officer': {'email': 'test@gmail.com'}}, False),
    ({'officer': {'email': 'test1@gmail.com'}}, {'officer': {'email': 'test@gmail.com'}}, True),
    ({'officer': {'email': 'test@gmail.com'}}, {'officer': {'email': 'test1@gmail.com'}}, True),
    ({'officer': {'email': ''}}, {'officer': {"name": "xxx"}}, False),
    ({'officer': {"name": "xxx"}}, {'officer': {'email': ''}}, False),
])
def test_party_email_changed(prev_party_json, party, expected):
    """Assert setting party email modified works as expected."""
    Report._set_party_email_changed(prev_party_json, party)
    if party:
        if expected:
            assert party.get("emailChanged")
        else:
            assert "emailChanged" not in party


def _create_party_role(
    session,
    business,
    first_name='',
    last_name='',
    organization_name='',
    party_type='person',
    role_type=PartyRole.RoleTypes.DIRECTOR,
    mailing_street='123 Main St',
    delivery_street='123 Main St',
    cessation_date=None,
):
    role = factory_party_role(
        delivery_address=factory_address(delivery_street, 'delivery'),
        mailing_address=factory_address(mailing_street, 'mailing'),
        appointment_date=datetime(2024, 1, 1, 10, 0, 0),
        cessation_date=cessation_date,
        officer={
            'firstName': first_name,
            'lastName': last_name,
            'middleInitial': '',
            'partyType': party_type,
            'organizationName': organization_name,
        },
        role_type=role_type,
    )
    role.business_id = business.id
    session.add(role)
    session.commit()
    return role


@pytest.mark.parametrize(
    'filing_type, filing_sub_type, expected_roles',
    [
        ('incorporationApplication', None, [PartyRole.RoleTypes.DIRECTOR]),
        ('changeOfDirectors', None, [PartyRole.RoleTypes.DIRECTOR]),
        ('amalgamationApplication', 'regular', [PartyRole.RoleTypes.DIRECTOR]),
        ('amalgamationApplication', 'horizontal', []),
        ('amalgamationApplication', 'vertical', []),
        ('amalgamationApplication', None, []),
        ('continuationIn', None, [PartyRole.RoleTypes.DIRECTOR]),
        ('alteration', None, []),
        ('dissolution', 'voluntary', []),
        (None, None, []),
    ],
)
def test_get_correction_roles(filing_type, filing_sub_type, expected_roles):
    """Assert _get_correction_roles maps corrected filing types and defaults to empty list."""
    assert Report._get_correction_roles(filing_type, filing_sub_type) == expected_roles


def test_format_correction_relationships_data(session, mocker):
    """Assert _format_correction_relationships_data pulls all current/ceased directors and applies status flags."""
    business = factory_business(identifier='BC1234567', entity_type='BC')

    # Current directors: Wong (unchanged), Donavon (address changed, delivery == mailing), Added (new)
    wong = _create_party_role(session, business, 'Charlotte', 'Wong', mailing_street='18732 Smithe St', delivery_street='18732 Smithe St')
    donavon = _create_party_role(session, business, 'Claudia', 'Donavon', mailing_street='Bc-435 North Rd', delivery_street='Bc-435 North Rd')
    _create_party_role(session, business, 'Alice', 'Adams', mailing_street='100 New St', delivery_street='100 New St')

    # Ceased directors: Darkmoore (already ceased, renamed), NewlyCeased (was active, now ceased)
    darkmoore = _create_party_role(
        session,
        business,
        'Ryan',
        'Darkmoore',
        mailing_street='18732 Smithe St',
        delivery_street='18732 Smithe St',
        cessation_date=datetime(2025, 1, 1, 10, 0, 0),
    )
    newly_ceased = _create_party_role(
        session,
        business,
        'Lars',
        'Von',
        mailing_street='Bc-435 North Rd',
        delivery_street='Bc-435 North Rd',
        cessation_date=datetime(2026, 1, 2, 10, 0, 0),
    )

    prev_filing = factory_completed_filing(business, {'filing': {'header': {'name': 'annualReport'}}}, filing_date=datetime(2025, 6, 1))
    correction_json = {
        'filing': {
            'header': {'name': 'correction', 'date': '2026-01-02'},
            'business': {'identifier': business.identifier, 'legalType': 'BC'},
            'correction': {
                'correctedFilingId': prev_filing.id,
                'correctedFilingType': 'changeOfDirectors',
                'comment': 'Correct directors',
                'relationships': [
                    {
                        'entity': {'identifier': str(donavon.party.id), 'givenName': 'Claudia', 'familyName': 'Donavon'},
                        'roles': [{'roleType': 'Director'}],
                    }
                ],
            },
        }
    }
    correction_filing = factory_completed_filing(business, correction_json, filing_date=datetime(2026, 1, 2))

    prev_revisions = {
        wong.party.id: {
            'officer': {'id': str(wong.party.id), 'firstName': 'Charlotte', 'lastName': 'Wong', 'partyType': 'person'},
            'mailingAddress': {'streetAddress': '18732 Smithe St', 'addressCity': 'Test City', 'addressRegion': 'BC', 'postalCode': 'T3S3T3', 'addressCountry': 'CA'},
            'deliveryAddress': {'streetAddress': '18732 Smithe St', 'addressCity': 'Test City', 'addressRegion': 'BC', 'postalCode': 'T3S3T3', 'addressCountry': 'CA'},
        },
        donavon.party.id: {
            'officer': {'id': str(donavon.party.id), 'firstName': 'Claudia', 'lastName': 'Donavon', 'partyType': 'person'},
            'mailingAddress': {'streetAddress': 'Old Rd', 'addressCity': 'Test City', 'addressRegion': 'BC', 'postalCode': 'T3S3T3', 'addressCountry': 'CA'},
            'deliveryAddress': {'streetAddress': 'Old Rd', 'addressCity': 'Test City', 'addressRegion': 'BC', 'postalCode': 'T3S3T3', 'addressCountry': 'CA'},
        },
        darkmoore.party.id: {
            'officer': {'id': str(darkmoore.party.id), 'firstName': 'Ryan', 'lastName': 'Darkmore', 'partyType': 'person'},
            'mailingAddress': {'streetAddress': '18732 Smithe St', 'addressCity': 'Test City', 'addressRegion': 'BC', 'postalCode': 'T3S3T3', 'addressCountry': 'CA'},
            'deliveryAddress': {'streetAddress': '18732 Smithe St', 'addressCity': 'Test City', 'addressRegion': 'BC', 'postalCode': 'T3S3T3', 'addressCountry': 'CA'},
        },
        newly_ceased.party.id: {
            'officer': {'id': str(newly_ceased.party.id), 'firstName': 'Lars', 'lastName': 'Von', 'partyType': 'person'},
            'mailingAddress': {'streetAddress': 'Bc-435 North Rd', 'addressCity': 'Test City', 'addressRegion': 'BC', 'postalCode': 'T3S3T3', 'addressCountry': 'CA'},
            'deliveryAddress': {'streetAddress': 'Bc-435 North Rd', 'addressCity': 'Test City', 'addressRegion': 'BC', 'postalCode': 'T3S3T3', 'addressCountry': 'CA'},
        },
    }

    mocker.patch(
        'legal_api.services.VersionedBusinessDetailsService.get_party_roles_at_transaction',
        return_value=[
            {'id': str(wong.party.id), 'role': 'director'},
            {'id': str(donavon.party.id), 'role': 'director'},
            {'id': str(newly_ceased.party.id), 'role': 'director'},
        ],
    )
    mocker.patch(
        'legal_api.services.VersionedBusinessDetailsService.get_party_revision',
        side_effect=lambda _filing, party_id: party_id if party_id in prev_revisions else None,
    )
    mocker.patch(
        'legal_api.services.VersionedBusinessDetailsService.party_revision_json',
        side_effect=lambda _tx_id, party_id, _flag: prev_revisions[party_id],
    )

    report = Report(correction_filing)
    report._business = business
    filing_data = copy.deepcopy(correction_json['filing'])
    report._format_correction_relationships_data(filing_data, prev_filing, [PartyRole.RoleTypes.DIRECTOR])

    director_rels = filing_data['relationships']['director']
    assert director_rels['current']['title'].startswith('Current Directors as of ')
    assert director_rels['ceased']['title'].startswith('Ceased Directors as of ')

    # Sorted alphabetically by familyName
    assert [r['entity']['familyName'] for r in director_rels['current']['items']] == ['Adams', 'Donavon', 'Wong']
    assert [r['entity']['familyName'] for r in director_rels['ceased']['items']] == ['Darkmoore', 'Von']

    adams_rel, donavon_rel, wong_rel = director_rels['current']['items']
    assert adams_rel.get('added') is True
    assert donavon_rel['mailingAddress']['changed'] is True
    assert donavon_rel['deliveryAddress']['changed'] is False  # suppressed when identical to mailing
    assert wong_rel.get('added') is None
    assert wong_rel['mailingAddress']['changed'] is False

    darkmoore_rel, von_rel = director_rels['ceased']['items']
    assert darkmoore_rel.get('ceased') is None  # already ceased before this correction
    assert darkmoore_rel.get('nameChanged') is True
    assert darkmoore_rel.get('previousName') == 'Darkmore, Ryan'
    assert von_rel.get('ceased') is True  # newly ceased in this correction


def test_format_correction_relationships_legacy_parties_and_empty_ceased(session, mocker):
    """Assert legacy correction.parties maps to relationships and empty ceased section is kept."""
    business = factory_business(identifier='BC7654321', entity_type='BC')
    director = _create_party_role(session, business, 'Jane', 'Doe')

    prev_filing = factory_completed_filing(business, {'filing': {'header': {'name': 'annualReport'}}}, filing_date=datetime(2025, 6, 1))
    correction_json = {
        'filing': {
            'header': {'name': 'correction', 'date': '2026-01-02'},
            'business': {'identifier': business.identifier, 'legalType': 'BC'},
            'correction': {
                'correctedFilingId': prev_filing.id,
                'correctedFilingType': 'changeOfDirectors',
                'comment': 'Legacy party correction',
                'parties': [
                    {
                        'officer': {'id': str(director.party.id), 'firstName': 'Jane', 'lastName': 'Doe', 'partyType': 'person'},
                        'roles': [{'roleType': 'Director'}],
                    }
                ],
            },
        }
    }
    correction_filing = factory_completed_filing(business, correction_json, filing_date=datetime(2026, 1, 2))

    mocker.patch('legal_api.services.VersionedBusinessDetailsService.get_party_roles_at_transaction', return_value=[])
    mocker.patch('legal_api.services.VersionedBusinessDetailsService.get_party_revision', return_value=None)

    report = Report(correction_filing)
    report._business = business
    filing_data = copy.deepcopy(correction_json['filing'])
    report._format_correction_relationships_data(filing_data, prev_filing, [PartyRole.RoleTypes.DIRECTOR])

    assert len(filing_data['relationships']['director']['current']['items']) == 1
    assert filing_data['relationships']['director']['ceased']['items'] == []


def test_format_correction_relationships_multi_role_and_organization(session, mocker):
    """Assert multiple roles format independently and organization name changes are detected."""
    business = factory_business(identifier='BC8888888', entity_type='BC')
    director = _create_party_role(session, business, 'Jane', 'Doe', role_type=PartyRole.RoleTypes.DIRECTOR)
    liquidator = _create_party_role(
        session,
        business,
        organization_name='New Liquidator Corp',
        party_type='organization',
        role_type=PartyRole.RoleTypes.LIQUIDATOR,
    )

    prev_filing = factory_completed_filing(business, {'filing': {'header': {'name': 'annualReport'}}}, filing_date=datetime(2025, 6, 1))
    correction_json = {
        'filing': {
            'header': {'name': 'correction', 'date': '2026-01-02'},
            'business': {'identifier': business.identifier, 'legalType': 'BC'},
            'correction': {
                'correctedFilingId': prev_filing.id,
                'correctedFilingType': 'changeOfLiquidators',
                'comment': 'Multi-role correction',
                'relationships': [
                    {'entity': {'identifier': str(director.party.id)}, 'roles': [{'roleType': 'Director'}]},
                    {'entity': {'identifier': str(liquidator.party.id)}, 'roles': [{'roleType': 'Liquidator'}]},
                ],
            },
        }
    }
    correction_filing = factory_completed_filing(business, correction_json, filing_date=datetime(2026, 1, 2))

    prev_revisions = {
        director.party.id: {
            'officer': {'id': str(director.party.id), 'firstName': 'Jane', 'lastName': 'Doe', 'partyType': 'person'},
            'mailingAddress': {'streetAddress': '123 Main St', 'addressCity': 'Test City', 'addressRegion': 'BC', 'postalCode': 'T3S3T3', 'addressCountry': 'CA'},
            'deliveryAddress': {'streetAddress': '123 Main St', 'addressCity': 'Test City', 'addressRegion': 'BC', 'postalCode': 'T3S3T3', 'addressCountry': 'CA'},
        },
        liquidator.party.id: {
            'officer': {'id': str(liquidator.party.id), 'organizationName': 'Old Liquidator Corp', 'partyType': 'organization'},
            'mailingAddress': {'streetAddress': '123 Main St', 'addressCity': 'Test City', 'addressRegion': 'BC', 'postalCode': 'T3S3T3', 'addressCountry': 'CA'},
            'deliveryAddress': {'streetAddress': '123 Main St', 'addressCity': 'Test City', 'addressRegion': 'BC', 'postalCode': 'T3S3T3', 'addressCountry': 'CA'},
        },
    }

    mocker.patch(
        'legal_api.services.VersionedBusinessDetailsService.get_party_roles_at_transaction',
        return_value=[
            {'id': str(director.party.id), 'role': 'director'},
            {'id': str(liquidator.party.id), 'role': 'liquidator'},
        ],
    )
    mocker.patch(
        'legal_api.services.VersionedBusinessDetailsService.get_party_revision',
        side_effect=lambda _filing, party_id: party_id if party_id in prev_revisions else None,
    )
    mocker.patch(
        'legal_api.services.VersionedBusinessDetailsService.party_revision_json',
        side_effect=lambda _tx_id, party_id, _flag: prev_revisions[party_id],
    )

    report = Report(correction_filing)
    report._business = business
    filing_data = copy.deepcopy(correction_json['filing'])
    report._format_correction_relationships_data(
        filing_data, prev_filing, [PartyRole.RoleTypes.DIRECTOR, PartyRole.RoleTypes.LIQUIDATOR]
    )

    assert 'director' in filing_data['relationships']
    assert 'liquidator' in filing_data['relationships']
    liq_item = filing_data['relationships']['liquidator']['current']['items'][0]
    assert liq_item['entity']['businessName'] == 'New Liquidator Corp'
    assert liq_item.get('nameChanged') is True
    assert liq_item.get('previousName') == 'Old Liquidator Corp'


def test_format_correction_relationships_skips_unmatched_roles(session):
    """Assert corrections without matching roles (or empty roles list) do not set filing['relationships']."""
    business = factory_business(identifier='BC9999999', entity_type='BC')
    prev_filing = factory_completed_filing(
        business,
        {'filing': {'header': {'name': 'dissolution'}, 'dissolution': {'dissolutionType': 'voluntary'}}},
        filing_date=datetime(2025, 6, 1),
    )
    correction_json = {
        'filing': {
            'header': {'name': 'correction', 'date': '2026-01-02'},
            'business': {'identifier': business.identifier, 'legalType': 'BC'},
            'correction': {
                'correctedFilingId': prev_filing.id,
                'correctedFilingType': 'dissolution',
                'comment': 'Custodian correction',
                'relationships': [
                    {
                        'entity': {'givenName': 'Cust', 'familyName': 'Odian'},
                        'roles': [{'roleType': 'Custodian'}],
                    }
                ],
            },
        }
    }
    correction_filing = factory_completed_filing(business, correction_json, filing_date=datetime(2026, 1, 2))

    report = Report(correction_filing)
    report._business = business
    filing_data = copy.deepcopy(correction_json['filing'])
    report._format_correction_relationships_data(filing_data, prev_filing, [PartyRole.RoleTypes.DIRECTOR])

    assert 'relationships' not in filing_data


@pytest.mark.parametrize(
    'party, expected_entity',
    [
        (
            {
                'officer': {
                    'id': '42',
                    'firstName': 'Jane',
                    'middleName': 'Marie',
                    'lastName': 'Doe',
                    'partyType': 'person',
                    'email': 'jane@example.com',
                },
                'mailingAddress': {'streetAddress': '123 Main St'},
                'deliveryAddress': {'streetAddress': '456 Oak Ave'},
                'roles': [{'roleType': 'Director', 'appointmentDate': '2024-01-01'}],
            },
            {
                'identifier': '42',
                'givenName': 'Jane',
                'middleInitial': 'Marie',
                'familyName': 'Doe',
                'businessName': None,
                'email': 'jane@example.com',
            },
        ),
        (
            {
                'officer': {
                    'id': '99',
                    'organizationName': 'ACME CORP',
                    'partyType': 'organization',
                },
                'mailingAddress': {'streetAddress': '100 Corp Way'},
                'deliveryAddress': {'streetAddress': '100 Corp Way'},
                'roles': [{'roleType': 'Liquidator'}],
            },
            {
                'identifier': '99',
                'givenName': None,
                'middleInitial': None,
                'familyName': None,
                'businessName': 'ACME CORP',
                'email': '',
            },
        ),
    ],
)
def test_map_party_to_relationship(party, expected_entity):
    """Assert legacy party schema maps cleanly into the relationship schema shape."""
    result = Report._map_party_to_relationship(party)

    assert result['entity'] == expected_entity
    assert result['mailingAddress'] == party['mailingAddress']
    assert result['deliveryAddress'] == party['deliveryAddress']
    assert result['roles'] == party['roles']
