# Copyright © 2021 Province of British Columbia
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

"""Tests to assure the business-filing end-point - LEDGER SEARCH

Test-Suite to ensure that the /businesses/_id_/filings LEDGER SEARCH endpoint is working as expected.
"""
import copy
from datetime import UTC, date, datetime
from http import HTTPStatus
from typing import Tuple

import datedelta
import pytest

from business_model.models import (
    Business,
    Comment,
    CourtOrder,
    Filing as FilingStorage,
    Review,
    ReviewResult,
    ReviewStatus,
    UserRoles,
)
from legal_api.core import Filing, FILINGS
from legal_api.services.authz import STAFF_ROLE
from registry_schemas.example_data import (
    ANNUAL_REPORT,
    CHANGE_OF_ADDRESS,
    CORRECTION_AR,
    CORRECTION_CP_SPECIAL_RESOLUTION,
    FILING_HEADER,
    FILING_TEMPLATE,
    INCORPORATION,
    RESTORATION,
)
from tests.unit.core.test_filing_ledger import load_ledger
from tests.unit.models import (
    factory_business,
    factory_completed_filing,
    factory_filing,
    factory_user,
)
from tests.unit.services.utils import create_header

REGISTER_CORRECTION_APPLICATION = 'Register Correction Application'


def mock_auth(headers: dict):
    """Return a stub for flask.request.headers.get."""
    return lambda key, default=None: headers.get(key, default)


def test_get_all_business_filings_only_one_in_ledger(app, session, client, jwt, monkeypatch, mock_drs_service, mocker):
    """Assert that the business info can be received in a valid JSONSchema format."""
    import copy
    identifier = 'CP7654321'
    b = factory_business(identifier)
    filings = factory_filing(b, ANNUAL_REPORT)

    ar = copy.deepcopy(ANNUAL_REPORT)
    ar['filing']['header']['filingId'] = filings.id
    ar['filing']['header']['colinIds'] = []

    print('test_get_all_business_filings - filing:', filings)
    headers=create_header(jwt, [STAFF_ROLE], identifier)
    # test
    with app.test_request_context():
        monkeypatch.setattr('flask.request.headers.get', mock_auth(headers))
        rv = client.get(f'/api/v2/businesses/{identifier}/filings',
                        headers=headers)

    assert rv.status_code == HTTPStatus.OK
    assert len(rv.json.get('filings')) == 0  # The endpoint will return only completed filings


def test_get_all_business_filings_multi_in_ledger(app, session, client, jwt, monkeypatch, mock_drs_service, mocker):
    """Assert that the business info can be received in a valid JSONSchema format."""
    import copy
    from tests import add_years

    ar = copy.deepcopy(ANNUAL_REPORT)
    identifier = 'CP7654321'

    # create business
    b = factory_business(identifier)

    # add 3 filings, add a year onto the AGM date
    for i in range(0, 3):
        ar['filing']['annualReport']['annualGeneralMeetingDate'] = \
            datetime.date(add_years(datetime(2001, 8, 5, 7, 7, 58, 272362), i)).isoformat()
        factory_filing(b, ar)
    headers=create_header(jwt, [STAFF_ROLE], identifier)
    # test
    with app.test_request_context():
        monkeypatch.setattr('flask.request.headers.get', mock_auth(headers))
        rv = client.get(f'/api/v2/businesses/{identifier}/filings',
                        headers=headers)

    assert rv.status_code == HTTPStatus.OK
    assert len(rv.json.get('filings')) == 0


def test_ledger_search(app, session, client, jwt, monkeypatch, mock_drs_service, mocker):
    """Assert that the ledger returns values for all the expected keys."""
    # setup
    identifier = 'BC1234567'
    founding_date = datetime.now(UTC) - datedelta.datedelta(months=len(FILINGS.keys()))
    business = factory_business(identifier=identifier, founding_date=founding_date, last_ar_date=None, entity_type=Business.LegalTypes.BCOMP.value)
    num_of_files = load_ledger(business, founding_date)
    headers=create_header(jwt, [UserRoles.system], identifier)
    # test
    with app.test_request_context():
        monkeypatch.setattr('flask.request.headers.get', mock_auth(headers))
        rv = client.get(f'/api/v2/businesses/{identifier}/filings',
                        headers=headers)

    ledger = rv.json

    # Did we get the full set
    assert len(ledger['filings']) == num_of_files

    # Fully examine 1 filing - alteration
    alteration = next((f for f in ledger['filings'] if f.get('name') == 'alteration'), None)

    assert alteration
    assert 18 <= len(alteration.keys())
    assert 'availableOnPaperOnly' in alteration
    assert 'effectiveDate' in alteration
    assert 'filingId' in alteration
    assert 'name' in alteration
    assert 'paymentStatusCode' in alteration
    assert 'paymentDate' in alteration
    assert 'status' in alteration
    assert 'submittedDate' in alteration
    assert 'submitter' in alteration
    assert 'displayLedger' in alteration
    assert 'withdrawalPending' in alteration
    assert 'filedByStaff' in alteration
    # assert alteration['commentsLink']
    # assert alteration['correctionLink']
    # assert alteration['filingLink']


###
#  Check elements of the ledger search
###

def ledger_element_setup_help(identifier: str, filing_name: str = 'brokenFiling') -> Tuple[Business, FilingStorage]:
    """Render common setup for the element tests."""
    founding_date = datetime.now(UTC)
    business = factory_business(identifier=identifier, founding_date=founding_date, last_ar_date=None, entity_type=Business.LegalTypes.BCOMP.value)
    return business, ledger_element_setup_filing(business, filing_name, filing_date=founding_date + datedelta.datedelta(months=1))


def ledger_element_setup_filing(business, filing_name, filing_date, filing_dict=None):
    filing = filing_dict or copy.deepcopy(FILING_TEMPLATE)
    filing['filing']['header']['name'] = filing_name
    f = factory_completed_filing(business, filing, filing_date=filing_date)
    return f


def test_ledger_comment_count(app, session, client, jwt, monkeypatch, mock_drs_service, mocker):
    """Assert that the ledger returns the correct number of comments."""
    # setup
    identifier = 'BC1234567'
    number_of_comments = 10
    business, filing_storage = ledger_element_setup_help(identifier)
    for c in range(number_of_comments):
        comment = Comment()
        comment.comment_type = Comment.CommentType.STAFF
        comment.comment = f'this comment {c}'
        filing_storage.comments.append(comment)
    filing_storage.save()
    headers=create_header(jwt, [UserRoles.system], identifier)
    # test
    with app.test_request_context():
        monkeypatch.setattr('flask.request.headers.get', mock_auth(headers))
        rv = client.get(f'/api/v2/businesses/{identifier}/filings',
                        headers=headers)

    # validate
    assert rv.json['filings'][0]['commentsCount'] == number_of_comments

@pytest.mark.parametrize('test_name, filing_status, expected', [
    ('filing-status-Completed', Filing.Status.COMPLETED.value, 1),
    ('filing-status-Corrected',Filing.Status.CORRECTED.value, 0),
    ('filing-status-Draft', Filing.Status.DRAFT.value, 0),
    ('filing-status-Epoch', Filing.Status.EPOCH.value, 0),
    ('filing-status-Error', Filing.Status.ERROR.value, 0),
    ('filing-status-Paid', Filing.Status.PAID.value, 1),
    ('filing-status-Pending', Filing.Status.PENDING.value, 0),
    ('filing-status-PaperOnly', Filing.Status.PAPER_ONLY.value, 0),
    ('filing-status-PendingCorrection', Filing.Status.PENDING_CORRECTION.value, 0),
    ('filing-status-Withdrawn', Filing.Status.WITHDRAWN.value, 1),
])    

def test_get_all_business_filings_permitted_statuses(app, session, client, jwt, test_name, filing_status, expected,
                                                     monkeypatch, mock_drs_service, mocker):
    """Assert that the ledger only shows filings with permitted statuses."""
    # setup
    identifier = 'BC1234567'
    today = date.today().isoformat()
    alteration_meta = {'alteration': {
        'fromLegalType': 'BC',
        'toLegalType': 'BEN'
    }}
    meta_data = {**{'applicationDate': today}, **alteration_meta}

    business, filing_storage = ledger_element_setup_help(identifier, 'alteration')
    filing_storage._meta_data = meta_data

    # set filing status
    filing_storage._status = filing_status
    filing_storage.skip_status_listener = True
    filing_storage.save()
    headers=create_header(jwt, [UserRoles.system], identifier)
    # test
    with app.test_request_context():
        monkeypatch.setattr('flask.request.headers.get', mock_auth(headers))
        rv = client.get(f'/api/v2/businesses/{identifier}/filings',
                        headers=headers)

    # validate
    assert len(rv.json.get('filings')) == expected    


@pytest.mark.parametrize('test_name, filing_name, filing_status, expected', [
    ('agmExtension-AwaitingReview', 'agmExtension', Filing.Status.AWAITING_REVIEW.value, 1),
    ('agmExtension-Approved', 'agmExtension', Filing.Status.APPROVED.value, 1),
    ('agmExtension-Rejected', 'agmExtension', Filing.Status.REJECTED.value, 1),
    ('agmExtension-Draft', 'agmExtension', Filing.Status.DRAFT.value, 0),
    ('agmExtension-Pending', 'agmExtension', Filing.Status.PENDING.value, 0),
    ('alteration-AwaitingReview', 'alteration', Filing.Status.AWAITING_REVIEW.value, 0),
    ('alteration-Approved', 'alteration', Filing.Status.APPROVED.value, 0),
    ('alteration-Rejected', 'alteration', Filing.Status.REJECTED.value, 0),
])
def test_get_all_business_filings_review_statuses(app, session, client, jwt, test_name, filing_name, filing_status,
                                                  expected, monkeypatch, mock_drs_service, mocker):
    """Assert that the ledger shows an AGM Extension while it is in review and after the staff decision."""
    # setup
    identifier = 'BC1234567'
    business, filing_storage = ledger_element_setup_help(identifier, filing_name)

    # set filing status
    filing_storage._status = filing_status
    filing_storage.skip_status_listener = True
    filing_storage.save()
    headers = create_header(jwt, [UserRoles.system], identifier)
    # test
    with app.test_request_context():
        monkeypatch.setattr('flask.request.headers.get', mock_auth(headers))
        rv = client.get(f'/api/v2/businesses/{identifier}/filings',
                        headers=headers)

    # validate
    assert [(x['name'], x['status']) for x in rv.json['filings']] == [(filing_name, filing_status)] * expected
    assert all('latestReviewComment' not in x for x in rv.json['filings'])


@pytest.mark.parametrize('test_name, filing_status, expected_comment', [
    ('declined', Filing.Status.REJECTED.value, 'The AGM was already held.'),
    ('approved', Filing.Status.APPROVED.value, None),
])
def test_ledger_latest_review_comment(app, session, client, jwt, monkeypatch, mock_drs_service, mocker,
                                      test_name, filing_status, expected_comment):
    """Assert that only a declined AGM Extension carries the latest staff comment."""
    # setup
    identifier = 'BC1234567'
    business, filing_storage = ledger_element_setup_help(identifier, 'agmExtension')
    filing_storage._status = filing_status
    filing_storage.skip_status_listener = True
    filing_storage.save()

    review = Review()
    review.filing_id = filing_storage.id
    review.identifier = identifier
    review.status = ReviewStatus.REJECTED
    for comments, creation_date in (('The request is incomplete.', datetime(2026, 1, 5, tzinfo=UTC)),
                                    ('The AGM was already held.', datetime(2026, 1, 9, tzinfo=UTC))):
        review_result = ReviewResult()
        review_result.status = ReviewStatus.REJECTED
        review_result.comments = comments
        review_result.creation_date = creation_date
        review.review_results.append(review_result)
    review.save()
    headers = create_header(jwt, [UserRoles.system], identifier)
    # test
    with app.test_request_context():
        monkeypatch.setattr('flask.request.headers.get', mock_auth(headers))
        rv = client.get(f'/api/v2/businesses/{identifier}/filings',
                        headers=headers)

    # validate
    assert len(rv.json['filings']) == 1
    assert rv.json['filings'][0]['status'] == filing_status
    assert rv.json['filings'][0].get('latestReviewComment') == expected_comment
    assert ('latestReviewComment' in rv.json['filings'][0]) is bool(expected_comment)


@pytest.mark.parametrize('test_name, file_number, order_date, effect_of_order, order_details, expected', [
    ('all_elements', 'ABC123', datetime.now(UTC), 'effect', 'details',
        ['effectOfOrder', 'fileNumber', 'orderDate', 'orderDetails']),
    ('no_elements', None, None, None, None,
        []),
    ('no-file-number-or-details', None, datetime.now(UTC), None, None,
        []),
    ('date', 'ABC123', datetime.now(UTC), None, None,
        ['fileNumber', 'orderDate']),
    ('effect', 'ABC123', None, 'effect', None,
        ['effectOfOrder', 'fileNumber']),
    ('details', 'ABC123', None, None, 'details',
        ['fileNumber', 'orderDetails']),

])
def test_ledger_court_order(app, session, client, jwt, test_name, file_number, order_date, effect_of_order, order_details, expected,
                            monkeypatch, mock_drs_service, mocker):
    """Assert that the ledger returns court_order values."""
    # setup
    identifier = 'BC1234567'
    business, filing = ledger_element_setup_help(identifier, filing_name='courtOrder')

    if expected:
        filing.court_orders.append(CourtOrder(
            business_id=business.id,
            file_number=file_number,
            effect_of_order=effect_of_order,
            order_details=order_details,
            order_date=order_date
        ))
        court_order = {"fileNumber": file_number}
        if effect_of_order:
            court_order["effectOfOrder"] = effect_of_order
        if order_date:
            court_order["orderDate"] = order_date.isoformat()
        if order_details:
            court_order["orderDetails"] = order_details
        
        filing._meta_data = {
            "courtOrder": court_order
        }
    filing.save()

    headers=create_header(jwt, [UserRoles.system], identifier)
    # test
    with app.test_request_context():
        monkeypatch.setattr('flask.request.headers.get', mock_auth(headers))
        rv = client.get(f'/api/v2/businesses/{identifier}/filings',
                        headers=headers)

    # validate
    assert rv.json['filings'][0]
    filing_json = rv.json['filings'][0]
    if expected:
        assert filing_json['data']['order']['fileNumber']
        assert set(filing_json['data']['order'].keys()) == set(expected)
    else:
        assert not filing_json.get('data')


def test_ledger_display_name_annual_report(app, session, client, jwt, monkeypatch, mock_drs_service, mocker):
    """Assert that the ledger returns the correct number of comments."""
    # setup
    identifier = 'BC1234567'
    today = date.today().isoformat()
    annual_report_meta = {'annualReport': {
        'annualReportDate': today,
        'annualGeneralMeetingDate': today,
        'annualReportFilingYear': date.fromisoformat(today).year
    }}
    meta_data = {**{'applicationDate': today}, **annual_report_meta}

    business, filing_storage = ledger_element_setup_help(identifier, 'annualReport')
    filing_storage._meta_data = meta_data
    filing_storage.save()
    headers=create_header(jwt, [UserRoles.system], identifier)
    # test
    with app.test_request_context():
        monkeypatch.setattr('flask.request.headers.get', mock_auth(headers))
        rv = client.get(f'/api/v2/businesses/{identifier}/filings',
                        headers=headers)

    # validate
    assert rv.json['filings'][0]
    filing_json = rv.json['filings'][0]
    assert filing_json['data'] == meta_data
    assert filing_json['displayName'] == f'Annual Report ({date.fromisoformat(today).year})'


def test_ledger_display_unknown_name(app, session, client, jwt, monkeypatch, mock_drs_service, mocker):
    """Assert that the ledger returns the correct number of comments."""
    # setup
    identifier = 'BC1234567'
    meta_data = {'applicationDate': None}

    business, filing_storage = ledger_element_setup_help(identifier, 'someAncientNamedReport')
    filing_storage._meta_data = meta_data
    filing_storage.save()
    headers=create_header(jwt, [UserRoles.system], identifier)
    # test
    with app.test_request_context():
        monkeypatch.setattr('flask.request.headers.get', mock_auth(headers))
        rv = client.get(f'/api/v2/businesses/{identifier}/filings',
                        headers=headers)

    # validate
    assert rv.json['filings'][0]
    filing_json = rv.json['filings'][0]
    assert filing_json['data'] == meta_data
    assert filing_json['displayName'] == 'Some Ancient Named Report'


def test_ledger_display_alteration_report(app, session, client, jwt, monkeypatch, mock_drs_service, mocker):
    """Assert that the ledger returns the correct number of comments."""
    # setup
    identifier = 'BC1234567'
    today = date.today().isoformat()
    alteration_meta = {'alteration': {
        'fromLegalType': 'BC',
        'toLegalType': 'BEN'
    }}
    meta_data = {**{'applicationDate': today}, **alteration_meta}

    business, filing_storage = ledger_element_setup_help(identifier, 'alteration')
    filing_storage._meta_data = meta_data
    filing_storage.save()
    headers=create_header(jwt, [UserRoles.system], identifier)
    # test
    with app.test_request_context():
        monkeypatch.setattr('flask.request.headers.get', mock_auth(headers))
        rv = client.get(f'/api/v2/businesses/{identifier}/filings',
                        headers=headers)

    # validate
    assert rv.json['filings'][0]
    filing_json = rv.json['filings'][0]
    assert filing_json['data'] == meta_data
    assert filing_json['displayName'] == 'Alteration'


@pytest.mark.parametrize('restoration_type,expected_display_name', [
    ('fullRestoration', 'Full Restoration Application'),
    ('limitedRestoration', 'Limited Restoration Application'),
    ('limitedRestorationExtension', 'Limited Restoration Extension Application'),
    ('limitedRestorationToFull', 'Conversion to Full Restoration Application'),
])
def test_ledger_display_restoration(app, session, client, jwt, restoration_type, expected_display_name,
                                    monkeypatch, mock_drs_service, mocker):
    """Assert that the ledger returns the correct names of the four restoration types."""
    # setup
    identifier = 'BC1234567'
    founding_date = datetime.now(UTC)
    filing_date = founding_date
    filing_name = 'restoration'
    business_name = 'Skinners Fine Saves'

    business = factory_business(identifier=identifier, founding_date=founding_date, last_ar_date=None, entity_type='BC')
    business.legal_name = business_name
    business.save()

    filing = copy.deepcopy(FILING_HEADER)
    filing['filing'].pop('business')
    filing['filing']['header']['name'] = filing_name
    filing['filing'][filing_name] = copy.deepcopy(RESTORATION)
    filing['filing']['restoration']['type'] = restoration_type

    factory_completed_filing(business, filing, filing_date=filing_date)
    headers=create_header(jwt, [UserRoles.system], identifier)
    # test
    with app.test_request_context():
        monkeypatch.setattr('flask.request.headers.get', mock_auth(headers))
        rv = client.get(f'/api/v2/businesses/{identifier}/filings',
                        headers=headers)

    # validate
    assert rv.json['filings']
    assert rv.json['filings'][0]['filingSubType'] == restoration_type
    assert rv.json['filings'][0]['displayName'] == expected_display_name


@pytest.mark.parametrize('test_name,entity_type,expected_display_name', [
    ('CP', Business.LegalTypes.COOP.value, 'Incorporation Application'),
    ('BEN', Business.LegalTypes.BCOMP.value, 'BC Benefit Company Incorporation Application'),
    ('ULC', Business.LegalTypes.BC_ULC_COMPANY.value, 'BC Unlimited Liability Company Incorporation Application'),
    ('CC', Business.LegalTypes.BC_CCC.value, 'BC Community Contribution Company Incorporation Application'),
    ('BC', Business.LegalTypes.COMP.value, 'BC Limited Company Incorporation Application'),
])
def test_ledger_display_incorporation(app, session, client, jwt, test_name, entity_type, expected_display_name,
                                      monkeypatch, mock_drs_service, mocker):
    """Assert that the ledger returns the correct number of comments."""
    # setup
    identifier = 'BC1234567'
    nr_number = 'NR000001'
    founding_date = datetime.now(UTC)
    filing_date = founding_date
    filing_name = 'incorporationApplication'
    business_name = 'The Truffle House'

    business = factory_business(identifier=identifier, founding_date=founding_date, last_ar_date=None, entity_type=entity_type)
    business.legal_name = business_name
    business.save()

    filing = copy.deepcopy(FILING_HEADER)
    filing['filing'].pop('business')
    filing['filing']['header']['name'] = filing_name
    filing['filing'][filing_name] = copy.deepcopy(INCORPORATION)
    filing['filing'][filing_name]['nameRequest']['nrNumber'] = nr_number
    filing['filing'][filing_name]['nameRequest']['legalType'] = entity_type
    filing['filing'][filing_name]['legalName'] = business_name

    f = factory_completed_filing(business, filing, filing_date=filing_date)
    today = filing_date.isoformat()
    ia_meta = {'legalFilings': [filing_name, ],
               filing_name: {'nrNumber': nr_number,
                             'legalName': business_name}
               }
    f._meta_data = {**{'applicationDate': today}, **ia_meta}
    headers=create_header(jwt, [UserRoles.system], identifier)
    # test
    with app.test_request_context():
        monkeypatch.setattr('flask.request.headers.get', mock_auth(headers))
        rv = client.get(f'/api/v2/businesses/{identifier}/filings',
                        headers=headers)

    # validate
    assert rv.json['filings']
    assert rv.json['filings'][0]['displayName'] == expected_display_name


def test_ledger_display_corrected_incorporation(app, session, client, jwt, monkeypatch, mock_drs_service, mocker):
    """Assert that the ledger returns the correct number of comments."""
    # setup
    identifier = 'BC1234567'
    business, original = ledger_element_setup_help(identifier, 'incorporationApplication')
    correction = ledger_element_setup_filing(business, 'correction', filing_date=business.founding_date + datedelta.datedelta(months=3))
    original.parent_filing_id = correction.id
    original.save()
    headers=create_header(jwt, [UserRoles.system], identifier)
    # test
    with app.test_request_context():
        monkeypatch.setattr('flask.request.headers.get', mock_auth(headers))
        rv = client.get(f'/api/v2/businesses/{identifier}/filings',
                        headers=headers)

    # validate
    assert rv.json['filings']
    for filing_json in rv.json['filings']:
        if filing_json['name'] == 'correction':
            assert filing_json['displayName'] == REGISTER_CORRECTION_APPLICATION
        elif filing_json['name'] == 'incorporationApplication':
            assert filing_json['displayName'] == 'BC Benefit Company Incorporation Application'
        else:
            assert False


def test_ledger_display_corrected_annual_report(app, session, client, jwt, monkeypatch, mock_drs_service, mocker):
    """Assert that the ledger returns the correct number of comments."""
    # setup
    identifier = 'BC1234567'
    business, original = ledger_element_setup_help(identifier, 'annualReport')
    ar_correction = copy.deepcopy(CORRECTION_AR)
    ar_correction['filing']['correction']['correctedFilingId'] = original.id
    correction = ledger_element_setup_filing(
        business,
        'correction',
        filing_date=business.founding_date + datedelta.datedelta(months=3),
        filing_dict=ar_correction)
    original.parent_filing_id = correction.id
    original.save()

    today = date.today().isoformat()
    correction_meta = {'legalFilings': ['annualReport', 'correction']}
    correction._meta_data = {**{'applicationDate': today}, **correction_meta}
    correction.save()
    headers=create_header(jwt, [UserRoles.system], identifier)
    # test
    with app.test_request_context():
        monkeypatch.setattr('flask.request.headers.get', mock_auth(headers))
        rv = client.get(f'/api/v2/businesses/{identifier}/filings',
                        headers=headers)

    # validate
    assert rv.json['filings']
    for filing_json in rv.json['filings']:
        if filing_json['name'] == 'correction':
            assert filing_json['displayName'] == 'Correction - Annual Report'
        elif filing_json['name'] == 'annualReport':
            assert filing_json['displayName'] == 'Annual Report'
        else:
            assert False


@pytest.mark.parametrize(
    'test_name, submitter_role, jwt_role, username, firstname, lastname, login_source, expected',
    [
        (
            'staff-staff', UserRoles.staff, UserRoles.staff, 'idir/staff-user', 'firstname', 'lastname',
            'IDIR', 'firstname lastname'
        ),
        (
            'system-staff', UserRoles.system, UserRoles.staff, 'system', 'firstname', 'lastname',
            None, 'firstname lastname'
        ),
        (
            'unknown-staff', None, UserRoles.staff, 'some-user', 'firstname', 'lastname',
            None, 'firstname lastname'
        ),
        (
            'system-public', UserRoles.system, UserRoles.public_user, 'system', 'firstname', 'lastname',
            None, 'Registry Staff'
        ),
        (
            'staff-public', UserRoles.staff, UserRoles.public_user, 'idir/staff-user', 'firstname', 'lastname',
            'BCSC', 'Registry Staff'
        ),
        (
            'public-staff', UserRoles.public_user, UserRoles.staff, 'bcsc/public_user', 'Susan', 'Smith',
            'IDIR', 'S. Smith'
        ),
        (
            'public-public', UserRoles.public_user, UserRoles.public_user, 'bcsc/public_user', 'Susan', 'Smith',
            None, 'S. Smith'
        ),
        (
            'public-public-multiple-first-names', UserRoles.public_user, UserRoles.public_user, 'bcsc/public_user',
            'Susan Jane', 'Smith', None, 'S. Smith'
        ),
        (
            'public-public-missing-first-name', UserRoles.public_user, UserRoles.public_user, 'bcsc/public_user',
            '', 'Smith', None, 'Smith'
        ),
        (
            'public-public-missing-last-name', UserRoles.public_user, UserRoles.public_user, 'bcsc/public_user',
            'Susan', '', None, 'Susan'
        ),
        (
            'unknown-public', None, UserRoles.public_user, 'some-user', 'some-user', 'Smith',
            None, 'some-user Smith'
        ),
        (
            'unknown-public-missing-names', None, UserRoles.public_user, 'some-user', '', '',
            None, 'some-user'
        ),
        (
            'missing-role-bcsc', None, UserRoles.public_user, 'bcsc/public_user', 'Susan', 'Smith',
            'BCSC', 'S. Smith'
        ),
        (
            'blank-role-bcsc', '', UserRoles.public_user, 'bcsc/public_user', 'Susan', 'Smith',
            'BCSC', 'S. Smith'
        ),
        (
            'missing-role-bceid', None, UserRoles.public_user, 'bceid/public_user', 'Susan', 'Smith',
            'BCEID', 'S. Smith'
        ),
        (
            'missing-role-idir-public-viewer', None, UserRoles.public_user, 'idir/staff-user', 'Susan', 'Smith',
            'IDIR', 'Registry Staff'
        ),
        (
            'missing-role-idir-staff-viewer', None, UserRoles.staff, 'idir/staff-user', 'Susan', 'Smith',
            'IDIR', 'Susan Smith'
        ),
        (
            'missing-role-system-source-unclassified', None, UserRoles.public_user, 'system', 'Susan', 'Smith',
            'SYSTEM', 'Susan Smith'
        )
    ]
)
def test_ledger_redaction(app, session, client, jwt, test_name, submitter_role, jwt_role, username, firstname, lastname,
                          login_source, expected,
                          monkeypatch, mock_drs_service, mocker):
    """Assert that the core filing is saved to the backing store."""
    from legal_api.core.filing import Filing as CoreFiling
    try:
        identifier = 'BC1234567'
        founding_date = datetime.now(UTC)
        business_name = 'The Truffle House'
        entity_type = Business.LegalTypes.BCOMP.value

        business = factory_business(identifier=identifier, founding_date=founding_date, last_ar_date=None, entity_type=entity_type)
        business.legal_name = business_name
        business.save()

        filing_name = 'specialResolution'
        filing_date = founding_date
        filing_submission = {
            'filing': {
                'header': {
                    'name': filing_name,
                    'date': '2019-04-08'
                },
                filing_name: {
                    'resolution': 'Year challenge is hitting oppo for the win.'
                }}}
        user = factory_user(username, firstname, lastname)
        user.login_source = login_source
        user.save()
        new_filing = factory_completed_filing(business, filing_submission, filing_date=filing_date)
        new_filing.submitter_id = user.id
        new_filing.submitter_roles = submitter_role
        setattr(new_filing, 'skip_status_listener', True)  # skip status listener
        new_filing.save()
        headers=create_header(jwt, [jwt_role], identifier)
        # test
        with app.test_request_context():
            monkeypatch.setattr('flask.request.headers.get', mock_auth(headers))
            rv = client.get(f'/api/v2/businesses/{identifier}/filings',
                            headers=headers)
    except Exception as err:
        print(err)

    assert rv.status_code == HTTPStatus.OK
    assert rv.json['filings'][0]['submitter'] == expected


def test_ledger_display_special_resolution_correction(app, session, client, jwt, monkeypatch, mock_drs_service, mocker):
    """Assert that the ledger returns the correct number of comments."""
    # setup
    identifier = 'CP1234567'
    business, original = ledger_element_setup_help(identifier, 'specialResolution')
    sr_correction = copy.deepcopy(FILING_HEADER)
    sr_correction['filing']['correction'] = copy.deepcopy(CORRECTION_CP_SPECIAL_RESOLUTION)
    sr_correction['filing']['correction']['correctedFilingId'] = original.id
    correction = ledger_element_setup_filing(
        business,
        'correction',
        filing_date=business.founding_date + datedelta.datedelta(months=3),
        filing_dict=sr_correction)
    original.parent_filing_id = correction.id
    original.save()

    today = date.today().isoformat()
    correction_meta = {'legalFilings': ['specialResolution', 'correction']}
    correction._meta_data = {**{'applicationDate': today}, **correction_meta}
    correction.save()

    # sr_correction_2 is a correction on sr correction
    sr_correction_2 = copy.deepcopy(FILING_HEADER)
    sr_correction_2['filing']['correction'] = copy.deepcopy(CORRECTION_CP_SPECIAL_RESOLUTION)
    sr_correction_2['filing']['correction']['correctedFilingId'] = correction.id
    sr_correction_2['filing']['correction']['correctedFilingType'] = 'correction'
    correction_2 = ledger_element_setup_filing(
        business,
        'correction',
        filing_date=business.founding_date + datedelta.datedelta(months=3),
        filing_dict=sr_correction_2)
    correction.parent_filing_id = correction_2.id
    correction.save()

    correction_2_meta = {'legalFilings': ['correction']}
    correction_2._meta_data = {**{'applicationDate': today}, **correction_2_meta}
    correction_2.save()
    headers=create_header(jwt, [UserRoles.system], identifier)
    # test
    with app.test_request_context():
        monkeypatch.setattr('flask.request.headers.get', mock_auth(headers))
        rv = client.get(f'/api/v2/businesses/{identifier}/filings',
                        headers=headers)

    # validate
    assert rv.json['filings']
    for filing_json in rv.json['filings']:
        if filing_json['name'] == 'correction':
            assert filing_json['displayName'] == REGISTER_CORRECTION_APPLICATION
        elif filing_json['name'] == 'specialResolution':
            assert filing_json['displayName'] == 'Special Resolution'
        else:
            assert False


def test_ledger_display_non_special_resolution_correction_name(app, session, client, jwt, monkeypatch, mock_drs_service, mocker):
    """Assert that the ledger returns the correct number of comments."""
    # setup
    identifier = 'CP1234567'
    business, original = ledger_element_setup_help(identifier, 'changeOfAddress')
    correction = copy.deepcopy(FILING_HEADER)
    correction['filing']['correction'] = copy.deepcopy(CHANGE_OF_ADDRESS)
    correction['filing']['correction']['correctedFilingId'] = original.id
    correction['filing']['correction']['correctedFilingType'] = 'changeOfAddress'
    correction = ledger_element_setup_filing(
        business,
        'correction',
        filing_date=business.founding_date + datedelta.datedelta(months=3),
        filing_dict=correction)
    original.parent_filing_id = correction.id
    original.save()

    today = date.today().isoformat()
    correction_meta = {'legalFilings': ['correction']}
    correction._meta_data = {**{'applicationDate': today}, **correction_meta}
    correction.save()
    headers=create_header(jwt, [UserRoles.system], identifier)
    # test
    with app.test_request_context():
        monkeypatch.setattr('flask.request.headers.get', mock_auth(headers))
        rv = client.get(f'/api/v2/businesses/{identifier}/filings',
                        headers=headers)

    # validate
    assert rv.json['filings']
    for filing_json in rv.json['filings']:
        if filing_json['name'] == 'correction':
            assert filing_json['displayName'] == REGISTER_CORRECTION_APPLICATION
        elif filing_json['name'] == 'changeOfAddress':
            assert filing_json['displayName'] == 'Address Change'
        else:
            assert False
