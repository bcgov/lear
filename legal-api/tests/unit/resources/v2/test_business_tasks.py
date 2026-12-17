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

"""Tests to assure the business-tasks end-point.

Test-Suite to ensure that the /tasks endpoint is working as expected.
"""
import copy
from datetime import UTC, datetime
from http import HTTPStatus
from unittest.mock import patch

import datedelta
import pytest
from freezegun import freeze_time

from business_model.models import Business
from legal_api.resources.v2.business import business_tasks
from legal_api.services import flags
from legal_api.services.authz import PUBLIC_USER, STAFF_ROLE
from legal_api.services.permissions import PermissionService
from registry_schemas.example_data import (
    AGM_EXTENSION,
    ANNUAL_REPORT,
    FILING_HEADER,
    RESTORATION,
    TRANSITION_FILING_TEMPLATE,
)
from tests import integration_payment
from tests.unit.models import factory_business, factory_business_mailing_address, factory_business_office, factory_completed_filing, factory_filing, factory_pending_filing
from tests.unit.services.utils import create_header, jwt_request_context, mock_new_feature
from tests.unit.services.warnings import create_business


AR_FILING_CURRENT_YEAR = {
    'filing': {
        'header': {
            'name': 'annualReport',
            'date': '2019-08-13',
            'certifiedBy': 'full name'
        },
        'business': {
            'cacheId': 1,
            'foundingDate': '2007-04-08',
            'identifier': 'CP1234567',
            'legalName': 'legal name - CP1234567'
        },
        'annualReport': {
            'annualGeneralMeetingDate': str(datetime.today()).split()[0],
            'annualReportDate': str(datetime.today()).split()[0],
            'certifiedBy': 'full name',
            'email': 'no_one@never.get'
        }
    }
}

AR_FILING_PREVIOUS_YEAR = {
    'filing': {
        'header': {
            'name': 'annualReport',
            'date': '2001-08-05',
            'certifiedBy': 'full name',
            'email': 'no_one@never.get'
        },
        'business': {
            'cacheId': 1,
            'foundingDate': '2007-04-08T00:00:00+00:00',
            'identifier': 'CP1234567',
            'legalName': 'legal name - CP1234567',
            'lastPreBobFilingTimestamp': '2019-01-01T20:05:49.068272+00:00'
        },
        'annualReport': {
            'annualGeneralMeetingDate': str(datetime.today() - datedelta.datedelta(years=1)).split()[0],
            'annualReportDate': str(datetime.today() - datedelta.datedelta(years=1)).split()[0],
            'certifiedBy': 'full name',
            'email': 'no_one@never.get'
        }
    }
}

RESTORATION_FILING = copy.deepcopy(FILING_HEADER)
RESTORATION_FILING['filing']['restoration'] = RESTORATION

def test_get_tasks_no_filings(session, client, jwt):
    """Assert that to-do for the year after incorporation is returned when there are no filings."""
    identifier = 'CP7654321'
    factory_business(identifier, founding_date=datetime(2017, 2, 1))  # incorporation in 2017

    # To-do are all years from the year after incorporation until this year
    this_year = datetime.now().year
    num_filings_owed = this_year - 2017

    rv = client.get(f'/api/v2/businesses/{identifier}/tasks', headers=create_header(jwt, [STAFF_ROLE], identifier))
    assert rv.status_code == HTTPStatus.OK
    assert len(rv.json.get('tasks')) == num_filings_owed


def test_get_tasks_sentinel_founding_date_skips_ar(session, client, jwt):
    """Assert COLIN year-1 sentinel founding date does not generate thousands of AR todos."""
    identifier = 'BC1234567'
    business = factory_business(
        identifier,
        founding_date=datetime(1, 1, 1, 8, 0, 0, tzinfo=UTC),
        entity_type=Business.LegalTypes.COMP.value,
        state=Business.State.ACTIVE,
    )
    factory_business_office(business, 'registeredOffice')
    factory_business_office(business, 'recordsOffice')

    rv = client.get(f'/api/v2/businesses/{identifier}/tasks', headers=create_header(jwt, [STAFF_ROLE], identifier))
    assert rv.status_code == HTTPStatus.OK
    ar_tasks = [
        t for t in rv.json.get('tasks')
        if t.get('task', {}).get('todo', {}).get('header', {}).get('name') == 'annualReport'
    ]
    assert len(ar_tasks) == 0


@pytest.mark.parametrize('test_name, legal_type', [
    ('railways', Business.LegalTypes.RAILWAYS.value),
    ('library', Business.LegalTypes.LIBRARY.value),
    ('cemetery', Business.LegalTypes.CEMETARY.value),
    ('tramways', Business.LegalTypes.TRAMWAYS.value),
    ('pension_funded_society', Business.LegalTypes.PENS_FUND_SOC.value),
    ('society_branch', Business.LegalTypes.SOCIETY_BRANCH.value),
])
def test_get_tasks_legacy_migrated_types_no_ar(session, client, jwt, test_name, legal_type):
    """Assert legacy/mainframe-migrated legal types never get AR todos, even with a real old founding date.

    These legal types don't support annualReport filing (see ANNUAL_REPORT_LEGAL_TYPES in authz.py), so
    filing is greyed out in the UI regardless. Businesses founded decades ago (e.g. 1940) should not
    generate a huge backlog of AR todos that can never actually be filed.
    """
    identifier = 'BC1234567'
    factory_business(
        identifier,
        founding_date=datetime(1940, 1, 1, tzinfo=UTC),
        entity_type=legal_type,
        state=Business.State.ACTIVE,
    )

    rv = client.get(f'/api/v2/businesses/{identifier}/tasks', headers=create_header(jwt, [STAFF_ROLE], identifier))
    assert rv.status_code == HTTPStatus.OK
    ar_tasks = [
        t for t in rv.json.get('tasks')
        if t.get('task', {}).get('todo', {}).get('header', {}).get('name') == 'annualReport'
    ]
    assert len(ar_tasks) == 0


def test_get_tasks_next_year(session, client, jwt):
    """Assert that one todo item is returned in the calendar year following incorporation."""
    identifier = 'CP7654321'
    founding_date = datetime.today() - datedelta.datedelta(years=1)
    factory_business(identifier, founding_date=founding_date)  # incorporation 1 year

    # To-do are all years from the year after incorporation until this year

    rv = client.get(f'/api/v2/businesses/{identifier}/tasks', headers=create_header(jwt, [STAFF_ROLE], identifier))
    assert rv.status_code == HTTPStatus.OK
    assert len(rv.json.get('tasks')) == 1


def test_bcorps_get_tasks_no_filings(session, client, jwt):
    """Assert that to-do for the current year is returned when there are no filings."""
    identifier = 'CP7654321'
    business = factory_business(identifier, datetime.now(), None, Business.LegalTypes.BCOMP.value)
    factory_business_office(business, 'registeredOffice')
    factory_business_office(business, 'recordsOffice')

    rv = client.get(f'/api/v2/businesses/{identifier}/tasks', headers=create_header(jwt, [STAFF_ROLE], identifier))

    assert rv.status_code == HTTPStatus.OK
    assert len(rv.json.get('tasks')) == 0  # To-do for the current year


@integration_payment
def test_bcorps_get_tasks_pending_filings(session, client, jwt):
    """Assert the correct number of todo items are returned when there is an AR filing pending."""
    identifier = 'CP7654321'
    business = factory_business(
        identifier, datetime.today() - datedelta.datedelta(years=3), None, Business.LegalTypes.BCOMP.value)
    factory_business_mailing_address(business)
    rv = client.get(
        f'/api/v2/businesses/{identifier}/tasks',
        headers=create_header(jwt, [STAFF_ROLE], identifier)
    )

    assert rv.status_code == HTTPStatus.OK
    assert len(rv.json.get('tasks')) == 3  # To-do for the current year
    assert rv.json['tasks'][0]['task']['todo']['header']['status'] == 'NEW'

    filing = copy.deepcopy(ANNUAL_REPORT)
    rv = client.post(f'/api/v2/businesses/{identifier}/filings',
                     json=filing,
                     headers=create_header(jwt, [STAFF_ROLE], identifier)
                     )
    assert rv.status_code >= 400
    assert rv.status_code < 500

    filing['filing']['annualReport']['annualReportDate'] = str((datetime.today() - datedelta.datedelta(years=2)).date())
    filing['filing']['business']['legalType'] = Business.LegalTypes.BCOMP.value
    rv = client.post(f'/api/v2/businesses/{identifier}/filings',
                     json=filing,
                     headers=create_header(jwt, [STAFF_ROLE], identifier)
                     )

    assert rv.status_code == HTTPStatus.CREATED

    rv = client.get(f'/api/v2/businesses/{identifier}/tasks', headers=create_header(jwt, [STAFF_ROLE], identifier))
    assert len(rv.json.get('tasks')) == 3
    assert rv.json['tasks'][0]['task']['filing']['header']['status'] == 'PENDING'


def test_get_tasks_current_year_filing_exists(session, client, jwt):
    """Assert that only the filing for the current year is returned when only current year filing exists."""
    identifier = 'CP7654321'
    b = factory_business(identifier=identifier, last_ar_date=datetime(2018, 8, 13))
    filings = factory_filing(b, AR_FILING_CURRENT_YEAR, datetime(2019, 8, 5, 7, 7, 58, 272362), 'annualReport')

    print('test_get_all_business_filings - filing:', filings)

    rv = client.get(f'/api/v2/businesses/{identifier}/tasks', headers=create_header(jwt, [STAFF_ROLE], identifier))

    assert rv.status_code == HTTPStatus.OK
    # assert len(rv.json.get('tasks')) == 1  # Current year incomplete filing only


def test_get_tasks_prev_year_incomplete_filing_exists(session, client, jwt):
    """Assert that the one incomplete filing for previous year and a to-do for current year are returned."""
    identifier = 'CP7654321'
    b = factory_business(identifier, last_ar_date=datetime(2018, 3, 3))
    filings = factory_filing(b, AR_FILING_PREVIOUS_YEAR, datetime(2018, 8, 5, 7, 7, 58, 272362))

    print('test_get_all_business_filings - filing:', filings)

    rv = client.get(f'/api/v2/businesses/{identifier}/tasks', headers=create_header(jwt, [STAFF_ROLE], identifier))

    assert rv.status_code == HTTPStatus.OK
    # assert len(rv.json.get('tasks')) == 2  # Previous year filing and a disabled to-do for current year.


def test_bcorp_get_tasks_prev_year_incomplete_filing_exists(session, client, jwt):
    """Assert that the one incomplete filing for previous year and a to-do for current year are returned."""
    identifier = 'CP7654321'
    b = factory_business(identifier, datetime.now() - datedelta.datedelta(years=2), last_ar_date=datetime(2018, 3, 3))
    filings = factory_filing(b, AR_FILING_PREVIOUS_YEAR, datetime(2018, 8, 5, 7, 7, 58, 272362))
    print('test_get_all_business_filings - filing:', filings)

    rv = client.get(f'/api/v2/businesses/{identifier}/tasks', headers=create_header(jwt, [STAFF_ROLE], identifier))

    assert rv.status_code == HTTPStatus.OK
    # assert len(rv.json.get('tasks')) == 2  # Previous year filing and a disabled to-do for current year.


def test_get_empty_tasks_with_invalid_business(session, client, jwt):
    """Assert that an empty filings array is returned when business does not exist."""
    identifier = 'CP7654321'

    rv = client.get(f'/api/v2/businesses/{identifier}/tasks', headers=create_header(jwt, [STAFF_ROLE], identifier))

    assert rv.status_code == HTTPStatus.OK
    print('rv json', rv.json)
    assert rv.json == {'tasks': []}


def test_get_tasks_error_filings(session, client, jwt):
    """Assert that to-do list returns the error filings."""
    from business_model.models import Filing
    from tests.unit.models import AR_FILING, factory_business_mailing_address
    # setup
    identifier = 'CP7654321'
    b = factory_business(identifier, last_ar_date=datetime(2019, 8, 13))
    factory_business_mailing_address(b)
    filing = factory_pending_filing(b, AR_FILING, datetime(2019, 8, 5, 7, 7, 58, 272362))
    filing.save()
    assert filing.status == Filing.Status.PENDING.value

    # test endpoint returned filing in tasks call
    rv = client.get(f'/api/v2/businesses/{identifier}/tasks', headers=create_header(jwt, [STAFF_ROLE], identifier))
    assert rv.status_code == HTTPStatus.OK
    # assert len(rv.json['tasks']) == 3
    assert rv.json['tasks'][0]['task']['filing']['header']['filingId'] == filing.id


def test_get_tasks_forwards_account_linking_key(app, session, client, jwt, requests_mock):
    """Assert that the pay-api call forwards the Account-Linking-Key header when present on the request."""
    from business_model.models import Filing
    from tests.unit.models import AR_FILING

    identifier = 'CP7654321'
    b = factory_business(identifier, last_ar_date=datetime(2019, 8, 13))
    factory_business_mailing_address(b)

    filing = Filing()
    filing.business_id = b.id
    filing.filing_date = datetime(2019, 8, 5, 7, 7, 58, 272362)
    filing.filing_json = AR_FILING
    filing.payment_token = 2
    filing.payment_status_code = 'CREATED'
    filing.save()

    pay_mock = requests_mock.get(f"{app.config.get('PAYMENT_SVC_URL')}/{filing.payment_token}",
                                 json={'isPaymentActionRequired': False, 'paymentMethod': 'DIRECT_PAY'},
                                 status_code=HTTPStatus.OK)

    rv = client.get(f'/api/v2/businesses/{identifier}/tasks',
                    headers=create_header(jwt, [STAFF_ROLE], identifier,
                                          **{'Account-Linking-Key': 'test-linking-key'}))

    assert rv.status_code == HTTPStatus.OK
    assert pay_mock.last_request.headers.get('Account-Linking-Key') == 'test-linking-key'


def test_get_tasks_pending_correction_filings(session, client, jwt):
    """Assert that to-do list returns the error filings."""
    from freezegun import freeze_time
    from business_model.models import Filing
    from tests import FROZEN_2018_DATETIME
    from registry_schemas.example_data import CORRECTION_AR
    # setup
    identifier = 'CP7654321'
    b = factory_business(identifier, last_ar_date=datetime(2016, 8, 13))
    filing = factory_pending_filing(b, CORRECTION_AR)
    filing.save()
    filing._status = Filing.Status.PENDING_CORRECTION.value
    setattr(filing, 'skip_status_listener', True)
    filing.save()
    assert filing.status == Filing.Status.PENDING_CORRECTION.value

    # freeze time so we get the same number of tasks in the to-do list regardless of when this test is run
    with freeze_time(FROZEN_2018_DATETIME):
        # test endpoint returned filing in tasks call
        rv = client.get(f'/api/v2/businesses/{identifier}/tasks', headers=create_header(jwt, [STAFF_ROLE], identifier))
        assert rv.status_code == HTTPStatus.OK
        assert len(rv.json['tasks']) == 3
        assert rv.json['tasks'][0]['task']['filing']['header']['filingId'] == filing.id


@freeze_time('Jul 2nd, 2022')
@pytest.mark.parametrize('test_name, identifier, founding_date, previous_ar_date, legal_type, tasks_length', [
    ('BEN first AR to be issued', 'BC1234567', '2021-07-02', None, Business.LegalTypes.BCOMP.value, 1),
    ('BEN no AR due yet', 'BC1234567', '2021-07-03', None, Business.LegalTypes.BCOMP.value, 0),
    ('BEN 3 ARs overdue', 'BC1234567', '2019-05-15', None, Business.LegalTypes.BCOMP.value, 3),
    ('BEN current AR year issued', 'BC1234567', '1900-07-01', '2022-03-03', Business.LegalTypes.BCOMP.value, 0),

    ('BC first AR to be issued', 'BC1234567', '2021-07-02', None, Business.LegalTypes.COMP.value, 1),
    ('BC no AR due yet', 'BC1234567', '2021-07-03', None, Business.LegalTypes.COMP.value, 0),
    ('BC 3 ARs overdue', 'BC1234567', '2019-05-15', None, Business.LegalTypes.COMP.value, 3),
    ('BC in liquidation no ARs due', 'BC1234567', '2019-05-15', None, Business.LegalTypes.COMP.value, 0),
    ('BC current AR year issued', 'BC1234567', '1900-07-01', '2022-03-03', Business.LegalTypes.COMP.value, 0),

    ('ULC first AR to be issued', 'BC1234567', '2021-07-02', None, Business.LegalTypes.BC_ULC_COMPANY.value, 1),
    ('ULC no AR due yet', 'BC1234567', '2021-07-03', None, Business.LegalTypes.BC_ULC_COMPANY.value, 0),
    ('ULC 3 ARs overdue', 'BC1234567', '2019-05-15', None, Business.LegalTypes.BC_ULC_COMPANY.value, 3),
    ('ULC current AR year issued', 'BC1234567', '1900-07-01', '2022-03-03',
     Business.LegalTypes.BC_ULC_COMPANY.value, 0),

    ('CC first AR to be issued', 'BC1234567', '2021-07-02', None, Business.LegalTypes.BC_CCC.value, 1),
    ('CC no AR due yet', 'BC1234567', '2021-07-03', None, Business.LegalTypes.BC_CCC.value, 0),
    ('CC 3 ARs overdue', 'BC1234567', '2019-05-15', None, Business.LegalTypes.BC_CCC.value, 3),
    ('CC current AR year issued', 'BC1234567', '1900-07-01', '2022-03-03', Business.LegalTypes.BC_CCC.value, 0),

    ('CP founded in the end of the year', 'CP1234567', '2021-12-31', None, Business.LegalTypes.COOP.value, 1),
    ('CP current year AR pending', 'CP1234567', '1900-07-01', '2021-03-03', Business.LegalTypes.COOP.value, 1),
    ('CP 3 ARs overdue', 'CP1234567', '2019-05-15', None, Business.LegalTypes.COOP.value, 3),

    ('SP no AR', 'FM1234567', '2019-05-15', None, Business.LegalTypes.SOLE_PROP.value, 0),
    ('GP no AR', 'FM1234567', '2019-05-15', None, Business.LegalTypes.PARTNERSHIP.value, 0)
])
def test_construct_task_list_ar(session, client, jwt, test_name, identifier, founding_date, previous_ar_date, legal_type,
                                tasks_length):
    """Assert that construct_task_list returns the correct number of AR to be filed."""
    from legal_api.resources.v2.business.business_tasks import construct_task_list
    with patch('legal_api.resources.v2.business.business_tasks.check_warnings', return_value=[]):
        previous_ar_datetime = datetime.fromisoformat(previous_ar_date) if previous_ar_date else None
        founding_date = datetime.fromisoformat(founding_date + 'T12:00:00+00:00')
        in_liquidation_date = datetime.now() if test_name.startswith('BC in liquidation') else None
        business = factory_business(
            identifier, founding_date, previous_ar_datetime, legal_type, in_liquidation_date=in_liquidation_date)
        tasks = construct_task_list(business)
        assert len(tasks) == tasks_length

        # nextAnnualReport should be in UTC and have the time should have the offset: 7 or 8 hours late
        if tasks_length:
            assert tasks[0]['task']['todo']['business']['nextAnnualReport'][-14:] != '00:00:00+00:00'


@freeze_time('2026-12-02')
def test_get_tasks_includes_uncapped_ar_due_date(session, client, jwt):
    """Assert the AR todo includes the actual due date separately from the capped maximum date."""
    identifier = 'BC1234567'
    business = factory_business(
        identifier,
        founding_date=datetime(2025, 11, 22, 12, 0, tzinfo=UTC),
        entity_type=Business.LegalTypes.COMP.value,
        state=Business.State.ACTIVE,
    )
    factory_business_office(business, 'registeredOffice')
    factory_business_office(business, 'recordsOffice')

    with patch(
        'business_model.models.business.LegislationDatetime.datenow',
        return_value=datetime(2026, 12, 2).date(),
    ):
        rv = client.get(
            f'/api/v2/businesses/{identifier}/tasks',
            headers=create_header(jwt, [STAFF_ROLE], identifier),
        )

    assert rv.status_code == HTTPStatus.OK

    ar_tasks = [
        task for task in rv.json['tasks']
        if task.get('task', {}).get('todo', {}).get('header', {}).get('name') == 'annualReport'
    ]

    assert len(ar_tasks) == 1

    header = ar_tasks[0]['task']['todo']['header']

    assert header['ARFilingYear'] == 2026
    assert header['arMinDate'] == '2026-11-22'
    assert header['arMaxDate'] == '2026-12-02'
    assert header['arDueDate'] == '2027-01-21'


@pytest.mark.parametrize('test_name, identifier, legal_type, founding_date, last_ar_date, restored_date, incomplete_filing_type, expected', [
    ('TA_ONLY', 'BC1234567', Business.LegalTypes.COMP.value, datetime(1999, 7, 2, 8), datetime(2025, 7, 2, 8), datetime(2025, 9, 1), None, [{'order': 1, 'name': 'transition', 'enabled': True}]),
    ('TA_1_AR_2', 'BC1234567', Business.LegalTypes.BCOMP.value, datetime(1999, 7, 2, 8), datetime(2024, 7, 2, 8), datetime(2024, 6, 1), None, [{'order': 1, 'name': 'transition', 'enabled': True}, {'order': 2, 'name': 'annualReport', 'ARFilingYear': 2025, 'enabled': True}]),
    ('TA_2_AR_1', 'BC1234567', Business.LegalTypes.BCOMP.value, datetime(1999, 7, 2, 8), datetime(2024, 7, 2, 8), datetime(2025, 9, 1), None, [{'order': 2, 'name': 'transition', 'enabled': False}, {'order': 1, 'name': 'annualReport', 'ARFilingYear': 2025, 'enabled': True}]),
    ('TA_2_AR_1_AR_3', 'BC1234567', Business.LegalTypes.BCOMP.value, datetime(1999, 7, 2, 8), datetime(2023, 7, 2, 8), datetime(2024, 9, 1), None, [{'order': 2, 'name': 'transition', 'enabled': False}, {'order': 1, 'name': 'annualReport', 'ARFilingYear': 2024, 'enabled': True}, {'order': 3, 'name': 'annualReport', 'ARFilingYear': 2025, 'enabled': False}]),
    ('TA_1_AR_2_AR_3', 'BC1234567', Business.LegalTypes.BCOMP.value, datetime(1999, 7, 2, 8), datetime(2023, 7, 2, 8), datetime(2024, 6, 1), None, [{'order': 1, 'name': 'transition', 'enabled': True}, {'order': 2, 'name': 'annualReport', 'ARFilingYear': 2024, 'enabled': True}, {'order': 3, 'name': 'annualReport', 'ARFilingYear': 2025, 'enabled': False}]),
    ('TA_3_AR_1_AR_2', 'BC1234567', Business.LegalTypes.BCOMP.value, datetime(1999, 7, 2, 8), datetime(2023, 7, 2, 8), datetime(2025, 9, 1), None, [{'order': 3, 'name': 'transition', 'enabled': False}, {'order': 1, 'name': 'annualReport', 'ARFilingYear': 2024, 'enabled': True}, {'order': 2, 'name': 'annualReport', 'ARFilingYear': 2025, 'enabled': False}]),
    ('TA_DISABLED_DRAFT_REASON', 'BC1234567', Business.LegalTypes.BCOMP.value, datetime(1999, 7, 2, 8), datetime(2025, 7, 2, 8), datetime(2025, 9, 1), 'changeOfDirectors', [{'order': 1, 'status': 'DRAFT', 'enabled': True}, {'order': 2, 'name': 'transition', 'enabled': False}]),
    ('TA_DISABLED_PENDING_REASON', 'BC1234567', Business.LegalTypes.BCOMP.value, datetime(1999, 7, 2, 8), datetime(2025, 7, 2, 8), datetime(2025, 9, 1), 'changeOfAddress', [{'order': 1, 'status': 'PENDING', 'enabled': True}, {'order': 2, 'name': 'transition', 'enabled': False}]),
    ('TA_DRAFT_REASON', 'BC1234567', Business.LegalTypes.BCOMP.value, datetime(1999, 7, 2, 8), datetime(2025, 7, 2, 8), datetime(2025, 9, 1), 'transition', [{'order': 1, 'status': 'DRAFT', 'enabled': True}]),
    ('TA_PENDING_REASON', 'BC1234567', Business.LegalTypes.BCOMP.value, datetime(1999, 7, 2, 8), datetime(2025, 7, 2, 8), datetime(2025, 9, 1), 'transition', [{'order': 1, 'status': 'PENDING', 'enabled': True}]),
    ('NO_TA_FOUNDING_DATE_REASON', 'BC1234567', Business.LegalTypes.BCOMP.value, datetime(2022, 7, 2, 8), datetime(2025, 7, 2, 8), datetime(2025, 9, 1), None, []),
    ('NO_TA_NO_RESTORATION', 'BC1234567', Business.LegalTypes.BCOMP.value, datetime(1999, 7, 2, 8), datetime(2025, 7, 2, 8), None, None, []),
])
def test_construct_task_list_ta(app, session, client, jwt, test_name, identifier, legal_type, founding_date, last_ar_date, restored_date, incomplete_filing_type, expected):
    """Assert that construct_task_list returns the correct items concerning Transition Application and AR filings."""
    from legal_api.resources.v2.business.business_tasks import construct_task_list

    # tests expect current date to be in 2025. Adjust accordingly for the current year (freezetime only works for some things)
    year_offset = 0
    now = datetime.now()
    if now > (founding_date + datedelta.datedelta(years=(now.year - founding_date.year))):
        year_offset = (now).year - 2025
    for i in range(year_offset):
        expected.append({'order': len(expected) + 1, 'name': 'annualReport', 'ARFilingYear': 2025+1+i, 'enabled': not any([x for x in expected if x.get('name') == 'annualReport' or x.get('status') in ['DRAFT', 'PENDING']])})

    with patch('legal_api.services.warnings.business.business_checks.business.involuntary_dissolution_check', return_value=[]):
        business = factory_business(identifier, founding_date, last_ar_date, legal_type)
        factory_business_office(business, 'registeredOffice')
        factory_business_office(business, 'recordsOffice')

        if restored_date:
            filing = {'filing': {'header': {'name': 'restoration', 'date': restored_date.isoformat(), 'certifiedBy': 'test'}, 'restoration': {'type': 'fullRestoration'}}}
            filing_obj = factory_completed_filing(business, filing, restored_date, None, None, 'restoration', 'fullRestoration')
            filing_obj.effective_date = restored_date
            filing_obj.save()
        
        if incomplete_filing_type:
            filing = {
                'filing': {
                    'header': {'name': incomplete_filing_type, 'certifiedBy': 'test', 'date': restored_date.isoformat()},
                    incomplete_filing_type: {}
            }}
            if 'DRAFT' in test_name:
                factory_filing(business, filing, restored_date, filing['filing']['header']['name'])
            elif 'PENDING' in test_name:
                factory_pending_filing(business, filing, restored_date)

        business.save()
        with jwt_request_context(app, jwt, [STAFF_ROLE]):
            tasks = construct_task_list(business)

        # check number of tasks
        assert len(tasks) == len(expected)
        if tasks:
            # check order and values
            def get_order_val(e: dict):
                """Return the order value of the task."""
                return e['order']

            tasks.sort(key=get_order_val)
            expected.sort(key=get_order_val)

            for task, expected_task in zip(tasks, expected):
                assert task['order'] == expected_task['order']
                assert task['enabled'] == expected_task.get('enabled')
                if task['task'].get('todo'):
                    assert task['task']['todo']['header']['name'] == expected_task['name']
                    assert task['task']['todo']['header'].get('ARFilingYear') == expected_task.get('ARFilingYear')
                else:
                    assert task['task']['filing']['header']['status'] == expected_task.get('status')


@pytest.mark.parametrize('test_name, identifier, founding_date, last_ar_date, legal_type, last_tr_date, tr_start_date, initial_date, restored_date, expected', [
    # FUTURE: fix commented out tests below when TR is implemented (project was paused and these are failing due to setup issues to do with the dynamic year_offset)
    # ('BEN_ITR', 'BC1234567', datetime(2025, 7, 2, 8), None, Business.LegalTypes.BCOMP.value, None, datetime(2025, 7, 1), None, None, [{'order': 1, 'name': 'tranparencyRegister', 'subType': 'initial', 'enabled': True}]),
    # ('BEN_ITR_DRAFT', 'BC1234567', datetime(2025, 7, 2, 8), None, Business.LegalTypes.BCOMP.value, None, datetime(2025, 7, 1), datetime(2025, 7, 2), None, [{'order': 1, 'name': 'tranparencyRegister', 'subType': 'initial', 'status': 'DRAFT', 'enabled': True}]),
    # ('BEN_ITR_PENDING', 'BC1234567', datetime(2025, 7, 2, 8), None, Business.LegalTypes.BCOMP.value, None, datetime(2025, 7, 1), datetime(2025, 7, 2), None, [{'order': 1, 'name': 'tranparencyRegister', 'subType': 'initial', 'status': 'PENDING', 'enabled': True}]),
    # ('BEN_ITR_FILED', 'BC1234567', datetime(2025, 7, 2, 8), None, Business.LegalTypes.BCOMP.value, None, datetime(2025, 7, 1), datetime(2025, 7, 2), None, []),
    ('BEN_ITR_NONE', 'BC1234567', datetime(2025, 7, 1, 8), None, Business.LegalTypes.BCOMP.value, None, datetime(2025, 7, 2), None, None, []),
    ('BEN_ATR', 'BC1234567', datetime(2023, 1, 1, 8), datetime(2025, 1, 1), Business.LegalTypes.BCOMP.value, None, datetime(2024, 1, 1), None, None, [{'order': 1, 'name': 'tranparencyRegister', 'subType': 'annual', 'TRFilingYear': 2025, 'enabled': True}]),
    ('BEN_ATR_MULTI', 'BC1234567', datetime(2021, 1, 1, 8), datetime(2025, 1, 1), Business.LegalTypes.BCOMP.value, None, datetime(2022, 1, 1), None, None, [{'order': 1, 'name': 'tranparencyRegister', 'subType': 'annual', 'TRFilingYear': 2023, 'enabled': True}, {'order': 2, 'name': 'tranparencyRegister', 'subType': 'annual', 'TRFilingYear': 2024, 'enabled': False}, {'order': 3, 'name': 'tranparencyRegister', 'subType': 'annual', 'TRFilingYear': 2025, 'enabled': False}]),
    ('BEN_ATR_PREV_FILED', 'BC1234567', datetime(2022, 1, 1, 8), datetime(2025, 1, 1), Business.LegalTypes.BCOMP.value, datetime(2024, 1, 1), datetime(2023, 1, 1), None, None, [{'order': 1, 'name': 'tranparencyRegister', 'subType': 'annual', 'TRFilingYear': 2025, 'enabled': True}]),
    ('BEN_ATR_PREV_FILED_MULTI', 'BC1234567', datetime(2021, 1, 1, 8), datetime(2025, 1, 1), Business.LegalTypes.BCOMP.value, datetime(2023, 2, 1), datetime(2022, 1, 1), None, None, [{'order': 1, 'name': 'tranparencyRegister', 'subType': 'annual', 'TRFilingYear': 2024, 'enabled': True}, {'order': 2, 'name': 'tranparencyRegister', 'subType': 'annual', 'TRFilingYear': 2025, 'enabled': False}]),
    ('BEN_ITR_ATR', 'BC1234567', datetime(2024, 1, 1, 8), datetime(2025, 1, 1), Business.LegalTypes.BCOMP.value, None, datetime(2022, 1, 1), None, None, [{'order': 1, 'name': 'tranparencyRegister', 'subType': 'initial', 'enabled': True}, {'order': 2, 'name': 'tranparencyRegister', 'subType': 'annual', 'TRFilingYear': 2025, 'enabled': False}]),
    ('BEN_ITR_ATR_MULTI', 'BC1234567', datetime(2023, 1, 1, 8), datetime(2025, 1, 1), Business.LegalTypes.BCOMP.value, None, datetime(2022, 1, 1), None, None, [{'order': 1, 'name': 'tranparencyRegister', 'subType': 'initial', 'enabled': True}, {'order': 2, 'name': 'tranparencyRegister', 'subType': 'annual', 'TRFilingYear': 2024, 'enabled': False}, {'order': 3, 'name': 'tranparencyRegister', 'subType': 'annual', 'TRFilingYear': 2025, 'enabled': False}]),
    ('BEN_ITR_ATR_RESTORATION', 'BC1234567', datetime(2010, 1, 1, 8), datetime(2025, 1, 1), Business.LegalTypes.BCOMP.value, None, datetime(2022, 1, 1), None, datetime(2023, 1, 1, 8), [{'order': 1, 'name': 'tranparencyRegister', 'subType': 'initial', 'enabled': True}, {'order': 2, 'name': 'tranparencyRegister', 'subType': 'annual', 'TRFilingYear': 2024, 'enabled': False}, {'order': 3, 'name': 'tranparencyRegister', 'subType': 'annual', 'TRFilingYear': 2025, 'enabled': False}]),
    ('BEN_ATR_RESTORATION_PREV_FILED', 'BC1234567', datetime(2010, 1, 1, 8), datetime(2025, 1, 1), Business.LegalTypes.BCOMP.value, datetime(2024, 2, 1), datetime(2022, 1, 1), datetime(2023, 2, 1), datetime(2023, 1, 1, 8), [{'order': 1, 'name': 'tranparencyRegister', 'subType': 'annual', 'TRFilingYear': 2025, 'enabled': True}]),
    ('BEN_ATR_RESTORATION_PREV_FILED_COMPLEX', 'BC1234567', datetime(2020, 1, 2, 8), datetime(2025, 1, 1), Business.LegalTypes.BCOMP.value, datetime(2021, 2, 1), datetime(2020, 1, 1), datetime(2020, 2, 1), datetime(2023, 1, 3, 8), [{'order': 1, 'name': 'tranparencyRegister', 'subType': 'initial', 'enabled': True}, {'order': 2, 'name': 'tranparencyRegister', 'subType': 'annual', 'TRFilingYear': 2024, 'enabled': False}, {'order': 3, 'name': 'tranparencyRegister', 'subType': 'annual', 'TRFilingYear': 2025, 'enabled': False}]),
    ('BEN_ITR_ATR_AR', 'BC1234567', datetime(2023, 2, 1, 8), datetime(2024, 2, 1), Business.LegalTypes.BCOMP.value, None, datetime(2023, 1, 1), None, None, [{'order': 1, 'name': 'tranparencyRegister', 'subType': 'initial', 'enabled': True}, {'order': 2, 'name': 'tranparencyRegister', 'subType': 'annual', 'TRFilingYear': 2024, 'enabled': False}, {'order': 3, 'name': 'annualReport', 'ARFilingYear': 2025, 'enabled': True}, {'order': 4, 'name': 'tranparencyRegister', 'subType': 'annual', 'TRFilingYear': 2025, 'enabled': False}]),
    ('BEN_ATR_AR', 'BC1234567', datetime(2020, 2, 1, 8), datetime(2023, 2, 1), Business.LegalTypes.BCOMP.value, datetime(2023, 2, 1), datetime(2021, 1, 1), None, None, [{'order': 1, 'name': 'annualReport', 'ARFilingYear': 2024, 'enabled': True}, {'order': 2, 'name': 'tranparencyRegister', 'subType': 'annual', 'TRFilingYear': 2024, 'enabled': True}, {'order': 3, 'name': 'annualReport', 'ARFilingYear': 2025, 'enabled': False}, {'order': 4, 'name': 'tranparencyRegister', 'subType': 'annual', 'TRFilingYear': 2025, 'enabled': False}]),
])
def test_construct_task_list_tr(app, session, client, jwt, test_name, identifier, founding_date, last_ar_date,
                                legal_type, last_tr_date, tr_start_date, initial_date, restored_date, expected):
    """Assert that construct_task_list returns the correct items concerning TR and AR filings."""
    from legal_api.resources.v2.business.business_tasks import construct_task_list

    # tests expect current date to be in 2025. Adjust accordingly for the current year (freezetime only works for some things)
    year_offset = 0
    now = datetime.now()
    if now > (founding_date + datedelta.datedelta(years=(now.year - founding_date.year))):
        year_offset = (now).year - 2025
    for i in range(year_offset):
        expected.append({'order': len(expected) + 1, 'name': 'annualReport', 'ARFilingYear': 2025+1+i, 'enabled': not any([x for x in expected if x.get('name') == 'annualReport'])})
        expected.append({'order': len(expected) + 1, 'name': 'tranparencyRegister', 'subType': 'annual', 'TRFilingYear': 2025+1+i, 'enabled': not any([x for x in expected if x.get('name') == 'tranparencyRegister'])})

    app.config['TR_START_DATE'] = tr_start_date.isoformat()
    with patch('legal_api.resources.v2.business.business_tasks.check_warnings', return_value=[]):
        business = factory_business(identifier, founding_date, last_ar_date, legal_type)
        business.last_tr_year = last_tr_date.year if last_tr_date else None
        if initial_date:
            filing = {
                'filing': {
                    'header': {'name': 'transparencyRegister', 'certifiedBy': 'test', 'date': initial_date.isoformat()},
                    'transparencyRegister': {'type': 'initial', 'ledgerReferenceNumber': '1234'}
                }}
            if 'DRAFT' in test_name:
                factory_filing(business, filing, initial_date, 'transparencyRegister', 'initial')
            elif 'PENDING' in test_name:
                factory_pending_filing(business, filing, initial_date)
            else:
                factory_completed_filing(business, filing, initial_date, None, None, 'transparencyRegister', 'initial')

        if restored_date:
            filing = {'filing': {'header': {'name': 'restoration', 'date': restored_date.isoformat(), 'certifiedBy': 'test'}, 'restoration': {'type': 'fullRestoration'}}}
            filing_obj = factory_completed_filing(business, filing, initial_date, None, None, 'restoration', 'fullRestoration')
            filing_obj.effective_date = restored_date
            filing_obj.save()

        business.save()
        tasks = construct_task_list(business)

        # check number of tasks
        # assert tasks == expected
        assert len(tasks) == len(expected)
        if tasks:
            # check order and values
            def get_order_val(e: dict):
                """Return the order value of the task."""
                return e['order']

            tasks.sort(key=get_order_val)
            expected.sort(key=get_order_val)

            for task, expected_task in zip(tasks, expected):
                assert task['order'] == expected_task['order']
                assert task['enabled'] == expected_task.get('enabled')
                if task['task'].get('todo'):
                    assert task['task']['todo']['header']['name'] == expected_task['name']
                    assert task['task']['todo']['header'].get('ARFilingYear') == expected_task.get('ARFilingYear')
                    assert task['task']['todo']['header'].get('TRFilingYear') == expected_task.get('TRFilingYear')
                    assert task['task']['todo']['header'].get('subType') == expected_task.get('subType')
                else:
                    assert task['task']['filing']['header']['status'] == expected_task.get('status')

    # Reset this to empty string so it doesn't interfere with other tests
    app.config['TR_START_DATE'] = ''


@pytest.mark.parametrize('test_name, legal_type, identifier, has_missing_business_info, conversion_task_expected', [
    ('CONVERSION_TODO_EXISTS_MISSING_DATA', 'SP', 'FM0000001', True, True),
    ('CONVERSION_TODO_EXISTS_MISSING_DATA', 'GP', 'FM0000002', True, True),
    ('NO_CONVERSION_TODO_NO_MISSING_DATA', 'SP', 'FM0000003', False, False),
    ('NO_CONVERSION_TODO_NO_MISSING_DATA', 'GP', 'FM0000004', False, False),
    ('NO_CONVERSION_TODO_NON_FIRM', 'CP', 'CP7654321', True, False),
    ('NO_CONVERSION_TODO_NON_FIRM', 'BEN', 'CP7654321', True, False),
    ('NO_CONVERSION_TODO_NON_FIRM', 'BC', 'BC7654321', True, False),
    ('NO_CONVERSION_TODO_NON_FIRM', 'ULC', 'BC7654321', True, False),
    ('NO_CONVERSION_TODO_NON_FIRM', 'CC', 'BC7654321', True, False),
])
def test_conversion_filing_task(session, client, jwt, test_name, legal_type, identifier, has_missing_business_info,
                                conversion_task_expected):
    """Assert conversion todo shows up for only SP/GPs with missing business info."""
    if has_missing_business_info:
        factory_business(entity_type=legal_type, identifier=identifier)
    else:
        create_business(legal_type=legal_type,
                        identifier=identifier,
                        create_office=True,
                        create_office_mailing_address=True,
                        create_office_delivery_address=True,
                        firm_num_persons_roles=2,
                        create_firm_party_address=True,
                        filing_types=['registration'],
                        filing_has_completing_party=[True],
                        create_completing_party_address=[True],
                        start_date=datetime.now(UTC))

    rv = client.get(f'/api/v2/businesses/{identifier}/tasks', headers=create_header(jwt, [STAFF_ROLE], identifier))

    assert rv.status_code == HTTPStatus.OK
    rv_json = rv.json

    if conversion_task_expected:
        conversion_to_do = any(x['task']['todo']['header']['name'] == 'conversion'
                               and x['task']['todo']['header']['status'] == 'NEW'
                               for x in rv_json['tasks'])
        assert conversion_to_do
    else:
        conversion_to_do = any(x['task']['todo']['header']['name'] == 'conversion'
                               and x['task']['todo']['header']['status'] == 'NEW'
                               for x in rv_json['tasks'])
        assert not conversion_to_do

@pytest.mark.parametrize(
    'test_name, legal_type, identifier, has_missing_business_info, has_draft, has_other_draft, admin_freeze, '
    'todo_expected, enabled_expected', [
        ('TODO_MISSING_DATA', 'BC', 'BC7654321', True, False, False, False, True, True),
        ('TODO_MISSING_DATA', 'BEN', 'BC7654322', True, False, False, False, True, True),
        ('TODO_MISSING_DATA', 'ULC', 'BC7654323', True, False, False, False, True, True),
        ('TODO_MISSING_DATA', 'CC', 'BC7654324', True, False, False, False, True, True),
        ('TODO_MISSING_DATA', 'C', 'C7654325', True, False, False, False, True, True),
        ('TODO_DISABLED_OTHER_DRAFT', 'BC', 'BC7654328', True, False, True, False, True, False),
        ('TODO_DISABLED_ADMIN_FREEZE', 'BC', 'BC7654329', True, False, False, True, True, False),
        ('NO_TODO_DRAFT_EXISTS', 'BC', 'BC7654326', True, True, False, False, False, None),
        ('NO_TODO_NO_MISSING_DATA', 'BC', 'BC7654327', False, False, False, False, False, None),
        ('NO_TODO_NON_CORP', 'CP', 'CP7654321', True, False, False, False, False, None),
        ('NO_TODO_NON_CORP', 'SP', 'FM0000001', True, False, False, False, False, None),
    ])
def test_review_imported_data_task(session, client, jwt, test_name, legal_type, identifier, has_missing_business_info,
                                   has_draft, has_other_draft, admin_freeze, todo_expected, enabled_expected):
    """Assert the reviewImportedData todo shows up only for corps with missing business info and no draft.

    The todo is disabled when the business has a default blocker (pending filing, admin freeze) since the API
    would reject the filing.
    """
    business = factory_business(entity_type=legal_type, identifier=identifier, admin_freeze=admin_freeze)
    if not has_missing_business_info:
        factory_business_office(business, 'registeredOffice')
        factory_business_office(business, 'recordsOffice')
    if has_draft:
        factory_filing(business, {'filing': {'header': {'name': 'reviewImportedData'}}},
                       filing_type='reviewImportedData')
    if has_other_draft:
        factory_filing(business, {'filing': {'header': {'name': 'changeOfAddress'}}}, filing_type='changeOfAddress')

    rv = client.get(f'/api/v2/businesses/{identifier}/tasks', headers=create_header(jwt, [STAFF_ROLE], identifier))

    assert rv.status_code == HTTPStatus.OK
    todos = [x for x in rv.json['tasks']
             if x['task'].get('todo', {}).get('header', {}).get('name') == 'reviewImportedData']

    if todo_expected:
        assert len(todos) == 1
        assert todos[0]['task']['todo']['header']['status'] == 'NEW'
        assert todos[0]['enabled'] is enabled_expected
        assert todos[0]['order'] == 1
        assert any(x['warningType'] == 'MISSING_REQUIRED_BUSINESS_INFO'
                   for x in todos[0]['task']['todo']['business']['warnings'])
    else:
        assert not todos
    assert not any(x['task'].get('todo', {}).get('header', {}).get('name') == 'conversion'
                   for x in rv.json['tasks'] if legal_type != 'SP')


def test_review_imported_data_task_feature_flag_off(session, client, jwt, monkeypatch):
    """Assert no reviewImportedData todo (and no missing info warnings) when the filing is not in enable-new-feature."""
    identifier = 'BC7654330'
    factory_business(entity_type='BC', identifier=identifier)
    flag_value = flags.value
    monkeypatch.setattr('legal_api.services.flags.value',
                        lambda flag, *args, **kwargs: [] if flag == 'enable-new-feature' else flag_value(flag, *args, **kwargs))

    rv = client.get(f'/api/v2/businesses/{identifier}/tasks', headers=create_header(jwt, [STAFF_ROLE], identifier))

    assert rv.status_code == HTTPStatus.OK
    assert not any(x['task'].get('todo', {}).get('header', {}).get('name') == 'reviewImportedData'
                   for x in rv.json['tasks'])


@pytest.mark.parametrize('test_name, business_restored, transition_completed, transition_task_expected', [
    ('Transition application needed but not completed', True, False, True),
    ('Transition application needed and completed', True, True, False),
    ('Transition application not needed', False, False, False)
])
def test_transition_application_task(session, client, jwt, test_name, business_restored, transition_completed, transition_task_expected):
    identifier = 'BC1234567'
    business = factory_business(identifier=identifier, entity_type=Business.LegalTypes.COMP.value, last_ar_date=datetime.now(UTC))
    if business_restored:
        factory_completed_filing(business, RESTORATION_FILING, filing_type='restoration', filing_sub_type='fullRestoration')
    if transition_completed:
        factory_completed_filing(business, TRANSITION_FILING_TEMPLATE, filing_type='transition')
    
    rv = client.get(f'/api/v2/businesses/{identifier}/tasks', headers=create_header(jwt, [STAFF_ROLE], identifier))

    assert rv.status_code == HTTPStatus.OK
    rv_json = rv.json

    has_transition_task = any(x['task']['todo']['header']['name'] == 'transition'
                               and x['task']['todo']['header']['status'] == 'NEW'
                               for x in rv_json['tasks'])

    assert has_transition_task == transition_task_expected


DRAFT_REBASE_FEATURE = 'draftRebaseChecks'
BYPASS_PERMISSION = 'FILE_OVER_EXISTING_DRAFT'


def _mock_draft_rebase_flag(monkeypatch, enabled, bypass_types=('annualReport',)):
    """Mock the draftRebaseChecks value and the bypass allowlist, delegating every other flag."""
    flag_value = flags.value

    def _value(flag, *args, **kwargs):
        if flag == 'enable-new-feature':
            features = [f for f in (flag_value(flag, *args, **kwargs) or []) if f != DRAFT_REBASE_FEATURE]
            return features + [DRAFT_REBASE_FEATURE] if enabled else features
        if flag == 'enable-staff-draft-filing-bypass':
            return list(bypass_types)
        return flag_value(flag, *args, **kwargs)

    monkeypatch.setattr('legal_api.services.flags.value', _value)


def _create_task_filing(business, status, submitter_roles=None, base_transaction_id=None):
    """Create a filing with the given status, submitter roles and base transaction."""
    from tests.unit.models import AR_FILING

    filing = factory_filing(business, copy.deepcopy(AR_FILING))
    filing.skip_status_listener = True
    filing._status = status
    filing.submitter_roles = submitter_roles
    filing.base_transaction_id = base_transaction_id
    filing.save()
    return filing


def _filing_tasks(rv):
    """Return only the tasks that wrap a filing (not todo items)."""
    return [x for x in rv.json['tasks'] if 'filing' in x['task']]


def _get_task_business(identifier='CP7654321'):
    """Create a business to hang tasks off."""
    business = factory_business(identifier, founding_date=datetime(2017, 2, 1))
    factory_business_mailing_address(business)
    return business


@pytest.mark.parametrize('test_name, submitter_roles, expected', [
    ('staff', 'staff', True),
    ('system', 'system', True),
    ('public_user', 'public_user', False),
    ('null', None, None),
])
@pytest.mark.parametrize('status', ['DRAFT', 'PENDING', 'ERROR'])
def test_get_tasks_filed_by_staff(session, client, jwt, monkeypatch, test_name, submitter_roles, expected, status):
    """Assert that every filing task reports whether the filing was submitted by staff."""
    _mock_draft_rebase_flag(monkeypatch, False)
    identifier = 'CP7654321'
    business = _get_task_business(identifier)
    filing = _create_task_filing(business, status, submitter_roles)

    rv = client.get(f'/api/v2/businesses/{identifier}/tasks', headers=create_header(jwt, [STAFF_ROLE], identifier))

    assert rv.status_code == HTTPStatus.OK
    tasks = [x for x in _filing_tasks(rv) if x['task']['filing']['header']['filingId'] == filing.id]
    assert len(tasks) == 1
    assert tasks[0]['filedByStaff'] is expected


@pytest.mark.parametrize('test_name, base_offset, expected', [
    ('base_equals_watermark', 0, False),
    ('base_behind_watermark', -1, True),
])
def test_get_tasks_draft_has_intervening_changes(session, client, jwt, monkeypatch, test_name, base_offset,
                                                 expected):
    """Assert that a draft task reports whether a filing completed after the draft's base transaction."""
    from business_model.models import Filing

    _mock_draft_rebase_flag(monkeypatch, False)
    identifier = 'CP7654321'
    business = _get_task_business(identifier)
    completed_1 = factory_completed_filing(business, copy.deepcopy(ANNUAL_REPORT),
                                           filing_date=datetime(2019, 8, 5, 7, 7, 58, 272362))
    completed_2 = factory_completed_filing(business, copy.deepcopy(ANNUAL_REPORT),
                                           filing_date=datetime(2019, 9, 5, 7, 7, 58, 272362))
    watermark = Filing.get_max_completed_transaction_id(business.id)
    assert completed_2.transaction_id > completed_1.transaction_id
    assert watermark == completed_2.transaction_id
    base = completed_2.transaction_id if base_offset == 0 else completed_1.transaction_id
    draft = _create_task_filing(business, 'DRAFT', 'public_user', base)

    rv = client.get(f'/api/v2/businesses/{identifier}/tasks', headers=create_header(jwt, [STAFF_ROLE], identifier))

    assert rv.status_code == HTTPStatus.OK
    tasks = [x for x in _filing_tasks(rv) if x['task']['filing']['header']['filingId'] == draft.id]
    assert len(tasks) == 1
    assert tasks[0]['draftHasInterveningChanges'] is expected


def test_get_tasks_draft_has_intervening_changes_null_without_base(session, client, jwt, monkeypatch):
    """Assert that the draft staleness is null when the draft has no base transaction."""
    _mock_draft_rebase_flag(monkeypatch, False)
    identifier = 'CP7654321'
    business = _get_task_business(identifier)
    factory_completed_filing(business, copy.deepcopy(ANNUAL_REPORT),
                             filing_date=datetime(2019, 8, 5, 7, 7, 58, 272362))
    draft = _create_task_filing(business, 'DRAFT', 'public_user', None)

    rv = client.get(f'/api/v2/businesses/{identifier}/tasks', headers=create_header(jwt, [STAFF_ROLE], identifier))

    tasks = [x for x in _filing_tasks(rv) if x['task']['filing']['header']['filingId'] == draft.id]
    assert len(tasks) == 1
    assert 'draftHasInterveningChanges' in tasks[0]
    assert tasks[0]['draftHasInterveningChanges'] is None


def test_get_tasks_draft_has_intervening_changes_null_without_watermark(session, client, jwt, monkeypatch):
    """Assert that the draft staleness is null when the business has no completed filing."""
    _mock_draft_rebase_flag(monkeypatch, False)
    identifier = 'CP7654321'
    business = _get_task_business(identifier)
    draft = _create_task_filing(business, 'DRAFT', 'public_user', None)

    rv = client.get(f'/api/v2/businesses/{identifier}/tasks', headers=create_header(jwt, [STAFF_ROLE], identifier))

    tasks = [x for x in _filing_tasks(rv) if x['task']['filing']['header']['filingId'] == draft.id]
    assert len(tasks) == 1
    assert tasks[0]['draftHasInterveningChanges'] is None


@pytest.mark.parametrize('status', ['PENDING', 'ERROR'])
def test_get_tasks_non_draft_has_no_intervening_changes_key(session, client, jwt, monkeypatch, status):
    """Assert that non-draft filing tasks never carry draftHasInterveningChanges."""
    _mock_draft_rebase_flag(monkeypatch, False)
    identifier = 'CP7654321'
    business = _get_task_business(identifier)
    _create_task_filing(business, status, 'staff')

    rv = client.get(f'/api/v2/businesses/{identifier}/tasks', headers=create_header(jwt, [STAFF_ROLE], identifier))

    tasks = _filing_tasks(rv)
    assert len(tasks) == 1
    assert 'draftHasInterveningChanges' not in tasks[0]


@pytest.mark.parametrize('test_name, flag_on, permissions, draft_roles, expect_draft_enabled', [
    ('locked_out', True, [], 'staff', False),
    ('locked_out_system_draft', True, [], 'system', False),
    ('permission_holder_enabled', True, [BYPASS_PERMISSION], 'staff', True),
    ('flag_off_no_lockout', False, [], 'staff', True),
    ('no_staff_draft_no_lockout', True, [], 'public_user', True),
    ('null_submitter_no_lockout', True, [], None, True),
])
def test_get_tasks_staff_draft_lockout(session, client, jwt, monkeypatch, test_name, flag_on, permissions,
                                       draft_roles, expect_draft_enabled):
    """Assert that a staff-filed draft locks drafts for callers without the bypass permission."""
    _mock_draft_rebase_flag(monkeypatch, flag_on)
    identifier = 'CP7654321'
    business = _get_task_business(identifier)
    staff_draft = _create_task_filing(business, 'DRAFT', draft_roles)
    own_draft = _create_task_filing(business, 'DRAFT', 'public_user')

    with patch.object(PermissionService, 'get_authorized_permissions_for_user', return_value=permissions):
        rv = client.get(f'/api/v2/businesses/{identifier}/tasks',
                        headers=create_header(jwt, [STAFF_ROLE], identifier))

    assert rv.status_code == HTTPStatus.OK
    by_id = {x['task']['filing']['header']['filingId']: x for x in _filing_tasks(rv)}
    assert by_id[staff_draft.id]['enabled'] is expect_draft_enabled
    assert by_id[own_draft.id]['enabled'] is expect_draft_enabled


def test_get_tasks_staff_draft_lockout_skips_non_allowlisted_types(session, client, jwt, monkeypatch):
    """Assert that a staff draft of a type outside the bypass allowlist does not lock users out."""
    _mock_draft_rebase_flag(monkeypatch, True, bypass_types=())
    identifier = 'CP7654321'
    business = _get_task_business(identifier)
    staff_draft = _create_task_filing(business, 'DRAFT', 'staff')
    own_draft = _create_task_filing(business, 'DRAFT', 'public_user')

    with patch.object(PermissionService, 'get_authorized_permissions_for_user', return_value=[]):
        rv = client.get(f'/api/v2/businesses/{identifier}/tasks',
                        headers=create_header(jwt, [STAFF_ROLE], identifier))

    assert rv.status_code == HTTPStatus.OK
    by_id = {x['task']['filing']['header']['filingId']: x for x in _filing_tasks(rv)}
    assert by_id[staff_draft.id]['enabled'] is True
    assert by_id[own_draft.id]['enabled'] is True


@pytest.mark.parametrize('status', ['PENDING', 'ERROR'])
def test_get_tasks_staff_draft_lockout_keeps_payment_tasks_enabled(session, client, jwt, monkeypatch, status):
    """Assert that the lockout disables drafts but leaves PENDING and ERROR filing tasks enabled."""
    _mock_draft_rebase_flag(monkeypatch, True)
    identifier = 'CP7654321'
    business = _get_task_business(identifier)
    draft = _create_task_filing(business, 'DRAFT', 'staff')
    other = _create_task_filing(business, status, 'public_user')

    with patch.object(PermissionService, 'get_authorized_permissions_for_user', return_value=[]):
        rv = client.get(f'/api/v2/businesses/{identifier}/tasks',
                        headers=create_header(jwt, [STAFF_ROLE], identifier))

    assert rv.status_code == HTTPStatus.OK
    by_id = {x['task']['filing']['header']['filingId']: x for x in _filing_tasks(rv)}
    assert by_id[draft.id]['enabled'] is False
    assert by_id[other.id]['enabled'] is True


def _draft_actions(rv, filing_id):
    """Return the actions list of the filing task with the given id."""
    return next(x for x in _filing_tasks(rv) if x['task']['filing']['header']['filingId'] == filing_id)['actions']


@pytest.mark.parametrize('test_name, flag_on, caller, permissions, draft_roles, other_draft_roles, expected', [
    ('flag_off_staff_own_draft', False, STAFF_ROLE, [], 'staff', None, ['resume', 'delete']),
    ('flag_off_staff_on_user_draft', False, STAFF_ROLE, [], 'public_user', None, ['resume', 'delete']),
    ('user_own_draft', True, PUBLIC_USER, [], 'public_user', None, ['resume', 'delete']),
    ('user_legacy_null_draft', True, PUBLIC_USER, [], None, None, ['resume', 'delete']),
    ('staff_own_draft', True, STAFF_ROLE, [BYPASS_PERMISSION], 'staff', None, ['resume', 'delete']),
    ('staff_on_user_draft_view_only', True, STAFF_ROLE, [BYPASS_PERMISSION], 'public_user', None, ['view', 'delete']),
    ('user_on_staff_draft_nothing', True, PUBLIC_USER, [], 'staff', None, []),
    ('locked_out_user_own_draft_delete_only', True, PUBLIC_USER, [], 'public_user', 'staff', ['delete']),
    ('staff_without_permission_locked_out_own_draft', True, STAFF_ROLE, [], 'staff', None, ['delete']),
])
def test_get_tasks_draft_actions(app, session, client, jwt, monkeypatch, requests_mock, test_name, flag_on, caller,
                                 permissions, draft_roles, other_draft_roles, expected):
    """Assert that a draft task lists the actions the caller may take on it (resume / view / delete)."""
    _mock_draft_rebase_flag(monkeypatch, flag_on)
    identifier = 'CP7654321'
    requests_mock.get(f"{app.config.get('AUTH_SVC_URL')}/entities/{identifier}/authorizations",
                      json={'roles': ['view']})
    business = _get_task_business(identifier)
    draft = _create_task_filing(business, 'DRAFT', draft_roles)
    if other_draft_roles:
        _create_task_filing(business, 'DRAFT', other_draft_roles)

    with patch.object(PermissionService, 'get_authorized_permissions_for_user', return_value=permissions), \
            patch.object(business_tasks, 'is_allowed', return_value=True):
        rv = client.get(f'/api/v2/businesses/{identifier}/tasks', headers=create_header(jwt, [caller], identifier))

    assert rv.status_code == HTTPStatus.OK
    assert _draft_actions(rv, draft.id) == expected


def test_get_tasks_draft_actions_no_resume_when_filing_not_allowed(session, client, jwt, monkeypatch):
    """Assert that a draft the API would refuse to PUT (is_allowed False) offers delete only."""
    _mock_draft_rebase_flag(monkeypatch, False)
    identifier = 'CP7654321'
    business = _get_task_business(identifier)
    draft = _create_task_filing(business, 'DRAFT', 'staff')

    with patch.object(business_tasks, 'is_allowed', return_value=False):
        rv = client.get(f'/api/v2/businesses/{identifier}/tasks', headers=create_header(jwt, [STAFF_ROLE], identifier))

    assert _draft_actions(rv, draft.id) == ['delete']


def test_get_tasks_draft_actions_no_delete_when_deletion_locked(session, client, jwt, monkeypatch):
    """Assert that a deletion-locked draft offers resume only."""
    _mock_draft_rebase_flag(monkeypatch, False)
    identifier = 'CP7654321'
    business = _get_task_business(identifier)
    draft = _create_task_filing(business, 'DRAFT', 'staff')
    draft.deletion_locked = True
    draft.save()

    with patch.object(business_tasks, 'is_allowed', return_value=True):
        rv = client.get(f'/api/v2/businesses/{identifier}/tasks', headers=create_header(jwt, [STAFF_ROLE], identifier))

    assert _draft_actions(rv, draft.id) == ['resume']


def test_get_tasks_draft_actions_uses_real_is_allowed(session, client, jwt, monkeypatch):
    """Assert that an allowed draft resolves to resume + delete without mocking the authz gate."""
    _mock_draft_rebase_flag(monkeypatch, False)
    identifier = 'CP7654321'
    business = _get_task_business(identifier)
    draft = _create_task_filing(business, 'DRAFT', 'staff')

    rv = client.get(f'/api/v2/businesses/{identifier}/tasks', headers=create_header(jwt, [STAFF_ROLE], identifier))

    assert rv.status_code == HTTPStatus.OK
    assert _draft_actions(rv, draft.id) == ['resume', 'delete']


@pytest.mark.parametrize('status', ['PENDING', 'ERROR'])
def test_get_tasks_non_draft_has_no_actions_key(session, client, jwt, monkeypatch, status):
    """Assert that only draft tasks carry the actions list."""
    _mock_draft_rebase_flag(monkeypatch, False)
    identifier = 'CP7654321'
    business = _get_task_business(identifier)
    _create_task_filing(business, status, 'staff')

    rv = client.get(f'/api/v2/businesses/{identifier}/tasks', headers=create_header(jwt, [STAFF_ROLE], identifier))

    tasks = _filing_tasks(rv)
    assert len(tasks) == 1
    assert 'actions' not in tasks[0]


@pytest.mark.parametrize('test_name, agm_extension_status, expected_enabled', [
    ('no_request', None, True),
    ('in_review', 'AWAITING_REVIEW', False),
    ('declined', 'REJECTED', True),
])
def test_get_tasks_agm_extension_in_review(session, client, jwt, test_name, agm_extension_status, expected_enabled):
    """Assert that the Annual Report todo is disabled while an AGM Extension is waiting on a staff decision."""
    identifier = 'BC7654321'
    founding_date = datetime.now(UTC) - datedelta.datedelta(years=1, months=1)
    business = factory_business(identifier, founding_date=founding_date, entity_type=Business.LegalTypes.COMP.value)
    if agm_extension_status:
        filing_dict = copy.deepcopy(FILING_HEADER)
        filing_dict['filing']['header']['name'] = 'agmExtension'
        filing_dict['filing']['agmExtension'] = copy.deepcopy(AGM_EXTENSION)
        filing = factory_filing(business, filing_dict)
        filing.skip_status_listener = True
        filing._status = agm_extension_status
        filing.save()

    rv = client.get(f'/api/v2/businesses/{identifier}/tasks', headers=create_header(jwt, [STAFF_ROLE], identifier))

    assert rv.status_code == HTTPStatus.OK
    # the request is listed in the ledger, not as a todo
    assert _filing_tasks(rv) == []
    ar_todos = [x for x in rv.json['tasks']
                if x['task'].get('todo', {}).get('header', {}).get('name') == 'annualReport']
    assert len(ar_todos) == 1
    assert ar_todos[0]['enabled'] is expected_enabled


@pytest.mark.parametrize('test_name, role, auth_roles, flag_on, expected', [
    ('unaffiliated', PUBLIC_USER, [], True, HTTPStatus.FORBIDDEN),
    ('affiliated', PUBLIC_USER, ['view'], True, HTTPStatus.OK),
    ('staff', STAFF_ROLE, [], True, HTTPStatus.OK),
    ('flag_off', PUBLIC_USER, [], False, HTTPStatus.OK),
])
def test_get_tasks_authorization(app, session, client, jwt, monkeypatch, requests_mock,
                                 test_name, role, auth_roles, flag_on, expected):
    """Assert that tasks are only returned to an authorized caller when authV2Tasks is on."""
    mock_new_feature(monkeypatch, 'authV2Tasks', flag_on)
    identifier = 'CP7654321'
    factory_business(identifier)
    requests_mock.get(f"{app.config.get('AUTH_SVC_URL')}/entities/{identifier}/authorizations",
                      json={'roles': auth_roles})

    rv = client.get(f'/api/v2/businesses/{identifier}/tasks', headers=create_header(jwt, [role], identifier))

    assert rv.status_code == expected
    if expected == HTTPStatus.FORBIDDEN:
        assert rv.json == {'message': f'You are not authorized to view tasks for {identifier}.'}
    else:
        assert 'tasks' in rv.json


def test_get_tasks_unauthorized_unversioned_path(app, session, client, jwt, requests_mock):
    """Assert that the unversioned /api path is held to the same check."""
    identifier = 'CP7654321'
    factory_business(identifier)
    requests_mock.get(f"{app.config.get('AUTH_SVC_URL')}/entities/{identifier}/authorizations", json={'roles': []})

    rv = client.get(f'/api/businesses/{identifier}/tasks',
                    headers=create_header(jwt, [PUBLIC_USER], identifier),
                    follow_redirects=True)

    assert rv.status_code == HTTPStatus.FORBIDDEN
