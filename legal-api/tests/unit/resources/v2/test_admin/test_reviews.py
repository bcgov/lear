# Copyright © 2024 Province of British Columbia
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

"""Tests to assure the reviews end-point.

Test-Suite to ensure that admin/reviews endpoints are working as expected.
"""
import copy
from datetime import UTC, date, datetime, timedelta
import datedelta
import pytest
from http import HTTPStatus

from flask import current_app
from registry_schemas.example_data import AGM_EXTENSION, CONTINUATION_IN, FILING_HEADER

from business_model.models import Business, Filing, RegistrationBootstrap, Review, ReviewStatus
from legal_api.services.authz import BASIC_USER, STAFF_ROLE

from tests.unit.models import factory_business, factory_filing
from tests.unit.services.utils import (
    create_header,
    helper_create_jwt,
    hold_agm_extension_after_payment,
    mock_new_feature,
)


def create_reviews(no_of_reviews=1):
    reviews = []
    for index in range(no_of_reviews):
        review = create_review(f'T1z3a56{index}', f'NR 879895{index}')
        reviews.append(review)
    return reviews


def create_review(identifier, nr, status=ReviewStatus.AWAITING_REVIEW):
    filing_dict = {
        'filing': {
            'header': {
                'name': 'continuationIn',
                'date': '2019-04-08',
                'certifiedBy': 'full name',
                'email': 'no_one@never.get',
            }
        }
    }
    filing_dict['filing']['continuationIn'] = copy.deepcopy(CONTINUATION_IN)
    filing_dict['filing']['continuationIn']['nameRequest']['nrNumber'] = nr

    filing = factory_filing(None, filing_dict)
    temp_reg = RegistrationBootstrap()
    temp_reg._identifier = identifier
    temp_reg.save()
    filing.temp_reg = identifier
    filing.save()

    review = Review()
    review.filing_id = filing.id
    review.nr_number = filing_dict['filing']['continuationIn']['nameRequest']['nrNumber']
    review.identifier = filing_dict['filing']['continuationIn']['foreignJurisdiction']['identifier']
    review.contact_email = 'no_one@never.get'
    review.status = status
    review.save()

    return review


def create_agm_extension_review(identifier):
    business = factory_business(identifier, entity_type=Business.LegalTypes.COMP.value)
    filing_dict = copy.deepcopy(FILING_HEADER)
    filing_dict['filing']['header']['name'] = 'agmExtension'
    filing_dict['filing']['business']['identifier'] = identifier
    filing_dict['filing']['agmExtension'] = copy.deepcopy(AGM_EXTENSION)
    filing = factory_filing(business, filing_dict)

    review = Review()
    review.filing_id = filing.id
    review.contact_email = 'no_one@never.get'
    review.status = ReviewStatus.AWAITING_REVIEW
    review.save()

    return review


def submit_agm_extension_request(client, jwt, mocker, requests_mock, monkeypatch, identifier,
                                 founded_years_ago=1, is_paid=True):
    """Return the business, filing and review of an AGM Extension request for the first AGM.

    The request is paid and held for staff, or with is_paid False still waiting on its payment.

    A business founded a year ago can still ask for an extension; one founded two years ago is too late.
    """
    now = datetime.now(UTC)
    business = factory_business(identifier,
                                founding_date=datetime(now.year - founded_years_ago, now.month, 1, 19, tzinfo=UTC),
                                last_ar_date=now - datedelta.datedelta(months=1),
                                entity_type=Business.LegalTypes.COMP.value)
    filing_json = copy.deepcopy(FILING_HEADER)
    filing_json['filing']['header']['name'] = 'agmExtension'
    filing_json['filing']['business']['identifier'] = identifier
    filing_json['filing']['business']['legalType'] = Business.LegalTypes.COMP.value
    filing_json['filing']['agmExtension'] = {'year': str(now.year), 'isFirstAgm': True, 'extReqForAgmYear': False}

    mock_new_feature(monkeypatch, 'agmExtensionStaffReview', True)
    mocker.patch('legal_api.resources.v2.business.business_filings.business_filings.publish_to_queue',
                 return_value=None)
    requests_mock.post(current_app.config.get('PAYMENT_SVC_URL'),
                       json={'id': 21322, 'statusCode': 'COMPLETED', 'isPaymentActionRequired': False},
                       status_code=HTTPStatus.CREATED)
    requests_mock.get(f"{current_app.config.get('AUTH_SVC_URL')}/entities/{identifier}",
                      json={'contacts': [{'email': 'contact@example.com'}]})

    rv = client.post(f'/api/v2/businesses/{identifier}/filings',
                     json=filing_json,
                     headers=create_header(jwt, [STAFF_ROLE], identifier))
    assert rv.status_code == HTTPStatus.CREATED
    filing = Filing.find_by_id(rv.json['filing']['header']['filingId'])
    assert filing.status == Filing.Status.PENDING.value

    if is_paid:
        # the pay queue holds the paid request for staff
        hold_agm_extension_after_payment(filing)
        assert filing.status == Filing.Status.AWAITING_REVIEW.value

    return business, filing, Review.get_review(filing.id)


def first_agm_deadline(founded_years_ago=1):
    """Return the date the first AGM is due for the business of submit_agm_extension_request."""
    now = datetime.now(UTC)
    return date(now.year - founded_years_ago, now.month, 1) + datedelta.datedelta(months=18)


def reviewer_header(jwt):
    """Return the header of a staff user who is not the one who submitted the request."""
    token = helper_create_jwt(jwt, roles=[STAFF_ROLE], username='reviewer',
                              extra_claims={'sub': 'a-different-staff-user', 'idp_userid': '456'})
    return {'content-type': 'application/json', 'Authorization': 'Bearer ' + token}


def filer_message(filing, identifier):
    return {'data': {'filingMessage': {'filingIdentifier': filing.id}},
            'subject': current_app.config.get('BUSINESS_FILER_TOPIC'),
            'identifier': identifier, 'event_type': None, 'message_id': None, 'is_wrapped': False}


def email_message(filing, identifier, status):
    return {'data': {'email': {'filingId': filing.id, 'type': 'agmExtension', 'option': status.name}},
            'subject': current_app.config.get('BUSINESS_EMAILER_TOPIC'),
            'identifier': identifier, 'event_type': None, 'message_id': None, 'is_wrapped': False}


def create_nr_data(no_of_reviews):
    nrs = create_nrs(no_of_reviews)
    add_dates(nrs)
    return {'requests': nrs}


def create_nrs(no_of_reviews):
    nr_numbers = []
    for index in range(no_of_reviews):
        nr_numbers.append(f'NR 879895{index}')

    nrs_details = [{
        'actions': [],
        'applicants': {
            'emailAddress': '1@1.com',
            'phoneNumber': '1234567890',
        },
        'names': [{
            'name': f'TEST INC. {nr}',
            'state': 'APPROVED'
        }],
        'stateCd': 'APPROVED',
        'requestTypeCd': 'BC',
        'request_action_cd': nr[1],
        'nrNum': nr
    } for nr in nr_numbers]

    return nrs_details


def add_dates(nrs_details):
    current_date = datetime.now()

    for index in range(len(nrs_details)):
        future_date = current_date + timedelta(days=index)
        nrs_details[index]['expirationDate'] = future_date.isoformat()


def test_get_reviews_with_invalid_user(app, session, client, jwt):
    """Assert unauthorized for BASIC_USER role."""
    rv = client.get(f'/api/v2/admin/reviews',
                    headers=create_header(jwt, [BASIC_USER], 'user'))
    assert rv.status_code == HTTPStatus.UNAUTHORIZED


def test_get_reviews_with_valid_user(app, session, client, jwt, mocker):
    """Assert review object returned for STAFF role."""
    no_of_reviews = 11
    create_reviews(no_of_reviews)
    nrs_response = create_nr_data(no_of_reviews)

    mock_response_obj = mocker.Mock()
    mock_response_obj.json.return_value = nrs_response

    mocker.patch('legal_api.services.NameXService.query_nr_numbers', return_value=mock_response_obj)

    rv = client.get(f'/api/v2/admin/reviews',
                    headers=create_header(jwt, [STAFF_ROLE], 'user'))

    assert rv.status_code == HTTPStatus.OK
    assert len(rv.json.get('reviews')) == 10
    assert 1 == rv.json.get('page')
    assert 10 == rv.json.get('limit')
    assert no_of_reviews == rv.json.get('total')


def test_filterd_get_reviews(app, session, client, jwt, mocker):
    """Assert reviews are filtered and sorted by given params."""
    no_of_reviews = 6
    create_reviews(no_of_reviews)
    nrs_response = create_nr_data(no_of_reviews)

    mock_response_obj = mocker.Mock()
    mock_response_obj.json.return_value = nrs_response

    mocker.patch('legal_api.services.NameXService.query_nr_numbers', return_value=mock_response_obj)

    rv = client.get(f'/api/v2/admin/reviews?sortBy=nrNumber&sortDesc=true&page=1&limit=5',
                    headers=create_header(jwt, [STAFF_ROLE], 'user'))

    assert rv.status_code == HTTPStatus.OK
    assert len(rv.json.get('reviews')) == 5
    assert no_of_reviews == rv.json.get('total')
    assert rv.json.get('reviews')[0]['nrNumber'] == 'NR 8798955'
    assert rv.json.get('reviews')[4]['nrNumber'] == 'NR 8798951'


def test_get_reviews_hides_unpaid_agm_extension(app, session, client, jwt):
    """Assert that an AGM Extension request still waiting on its payment is not listed for staff."""
    review = create_agm_extension_review('BC1234567')
    filing = Filing.find_by_id(review.filing_id)
    filing._payment_token = '21322'  # pylint: disable=protected-access
    filing.save()
    assert filing.status == Filing.Status.PENDING.value
    headers = create_header(jwt, [STAFF_ROLE], 'user')

    rv = client.get('/api/v2/admin/reviews?filingType=agmExtension', headers=headers)

    assert rv.status_code == HTTPStatus.OK
    assert rv.json['total'] == 0

    # the pay queue holds the paid request for staff
    hold_agm_extension_after_payment(filing)
    rv = client.get('/api/v2/admin/reviews?filingType=agmExtension', headers=headers)

    assert rv.json['total'] == 1
    assert rv.json['reviews'][0]['id'] == review.id


@pytest.mark.parametrize('query, expected_filing_type, expected_total', [
    ('', 'continuationIn', 2),
    ('?filingType=', 'continuationIn', 2),
    ('?filingType=continuationIn', 'continuationIn', 2),
    ('?filingType=agmExtension', 'agmExtension', 1),
])
def test_get_reviews_by_filing_type(app, session, client, jwt, mocker, query, expected_filing_type, expected_total):
    """Assert reviews are limited to one filing type, continuation in when none is given."""
    no_of_reviews = 2
    create_reviews(no_of_reviews)
    create_agm_extension_review('BC1234567')

    mock_response_obj = mocker.Mock()
    mock_response_obj.json.return_value = create_nr_data(no_of_reviews)

    mocker.patch('legal_api.services.NameXService.query_nr_numbers', return_value=mock_response_obj)

    rv = client.get(f'/api/v2/admin/reviews{query}',
                    headers=create_header(jwt, [STAFF_ROLE], 'user'))

    assert rv.status_code == HTTPStatus.OK
    assert rv.json.get('total') == expected_total
    assert [review['filingType'] for review in rv.json.get('reviews')] == [expected_filing_type] * expected_total


@pytest.mark.parametrize('query, expected_identifiers', [
    ('?filingType=agmExtension&legalName=', ['BC1234567', 'BC7654321']),
    ('?filingType=agmExtension&legalName=legal_name', ['BC1234567', 'BC7654321']),
    ('?filingType=agmExtension&legalName=legal_name-BC1234567', ['BC1234567']),
    ('?filingType=agmExtension&legalName=NAME-bc765', ['BC7654321']),
    ('?filingType=agmExtension&legalName=nomatch', []),
    # a continuation in review has no business yet, so a legal name leaves it out
    ('?legalName=legal_name', []),
    ('?legalName=', ['T1z3a560']),
])
def test_get_reviews_by_legal_name(app, session, client, jwt, mocker, query, expected_identifiers):
    """Assert reviews are limited to the businesses whose legal name contains the given text."""
    no_of_reviews = 1
    create_reviews(no_of_reviews)
    create_agm_extension_review('BC1234567')
    create_agm_extension_review('BC7654321')

    mock_response_obj = mocker.Mock()
    mock_response_obj.json.return_value = create_nr_data(no_of_reviews)

    mocker.patch('legal_api.services.NameXService.query_nr_numbers', return_value=mock_response_obj)

    rv = client.get(f'/api/v2/admin/reviews{query}',
                    headers=create_header(jwt, [STAFF_ROLE], 'user'))

    assert rv.status_code == HTTPStatus.OK
    assert rv.json.get('total') == len(expected_identifiers)
    assert sorted(review['businessIdentifier'] for review in rv.json.get('reviews')) == expected_identifiers


def test_get_specific_review_with_valid_user(app, session, client, jwt, mocker):
    """Assert specific review object returned for STAFF role."""
    review = create_review('T1z3a567', 'NR 8798951')
    filing = Filing.find_by_id(review.filing_id)

    base_url = current_app.config.get('LEGAL_API_BASE_URL')
    mocker.patch('legal_api.resources.v2.admin.reviews.current_app.config.get', return_value=base_url)

    rv = client.get(f'/api/v2/admin/reviews/{review.id}',
                    headers=create_header(jwt, [STAFF_ROLE], 'user'))

    assert rv.status_code == HTTPStatus.OK
    assert rv.json['id'] == review.id
    assert 'filingLink' in rv.json
    assert rv.json['filingLink'] == f'{base_url}/{filing.temp_reg}/filings/{filing.id}'


def test_get_specific_review_for_business_filing(app, session, client, jwt):
    """Assert the filing link uses the business identifier when the filing has no temp registration."""
    review = create_agm_extension_review('BC1234567')
    base_url = current_app.config.get('LEGAL_API_BASE_URL')

    rv = client.get(f'/api/v2/admin/reviews/{review.id}',
                    headers=create_header(jwt, [STAFF_ROLE], 'user'))

    assert rv.status_code == HTTPStatus.OK
    assert rv.json['filingLink'] == f'{base_url}/BC1234567/filings/{review.filing_id}'


def test_get_specific_review_previous_correspondence(session, client, jwt, mocker, requests_mock, monkeypatch,
                                                     mock_bearer_token):
    """Assert that a review carries who submitted the request and who decided it, with the dates."""
    identifier = 'BC1234567'
    _, _, review = submit_agm_extension_request(client, jwt, mocker, requests_mock, monkeypatch, identifier)
    mocker.patch('legal_api.resources.v2.admin.reviews.publish_to_queue', return_value=None)
    token = helper_create_jwt(jwt, roles=[STAFF_ROLE], username='reviewer',
                              extra_claims={'sub': 'a-different-staff-user', 'idp_userid': '456',
                                            'firstname': 'Rita', 'lastname': 'Reviewer'})
    headers = {'content-type': 'application/json', 'Authorization': 'Bearer ' + token}
    rv = client.post(f'/api/v2/admin/reviews/{review.id}',
                     json={'status': ReviewStatus.REJECTED.name, 'comment': 'The AGM was already held.'},
                     headers=headers)
    assert rv.status_code == HTTPStatus.CREATED

    rv = client.get(f'/api/v2/admin/reviews/{review.id}', headers=headers)

    assert rv.status_code == HTTPStatus.OK
    review = Review.find_by_id(review.id)
    result = review.review_results.one()
    assert rv.json['submitter'] == 'Joe P Swanson'
    assert rv.json['submissionDate'] == review.submission_date.isoformat()
    assert rv.json['results'] == [{
        'status': ReviewStatus.REJECTED.name,
        'comments': 'The AGM was already held.',
        'reviewer': 'Rita Reviewer',
        'submissionDate': None,
        'creationDate': result.creation_date.isoformat(),
    }]


def test_get_specific_review_with_invalid_user(app, session, client, jwt):
    """Assert unauthorized for BASIC_USER role when getting a specific review."""
    review = create_review('T1z3a567', 'NR 8798951')

    rv = client.get(f'/api/v2/admin/reviews/{review.id}',
                    headers=create_header(jwt, [BASIC_USER], 'user'))

    assert rv.status_code == HTTPStatus.UNAUTHORIZED


def test_get_nonexistent_review(app, session, client, jwt):
    """Assert not found for non-existent review ID."""
    rv = client.get('/api/v2/admin/reviews/99999',
                    headers=create_header(jwt, [STAFF_ROLE], 'user'))

    assert rv.status_code == HTTPStatus.NOT_FOUND
    assert 'message' in rv.json
    assert rv.json['message'] == 'Review not found.'


@pytest.mark.parametrize('status, comment', [
    (ReviewStatus.CHANGE_REQUESTED, 'Upload all documents'),
    (ReviewStatus.APPROVED, None),
    (ReviewStatus.REJECTED, 'Upload all documents'),
])
def test_save_review(app, session, client, jwt, mocker, status, comment):
    """Assert that a review can be saved."""
    review = create_review('T1z3a567', 'NR 8798951')

    data = {
        'status': status.name,
        'comment': comment
    }

    def publish_json(payload, subject):
        pass

    mock_publish = mocker.patch('legal_api.resources.v2.admin.reviews.publish_to_queue')
    mock_publish.return_value = None

    rv = client.post(f'/api/v2/admin/reviews/{review.id}',
                     json=data,
                     headers=create_header(jwt, [STAFF_ROLE], 'user'))
    assert rv.status_code == HTTPStatus.CREATED
    review = Review.find_by_id(review.id)
    assert review.status == status
    result = review.review_results.all()[0]
    assert result
    assert result.status == status
    assert result.comments == comment

    status_mapping = {
        ReviewStatus.CHANGE_REQUESTED: Filing.Status.CHANGE_REQUESTED.value,
        ReviewStatus.APPROVED: Filing.Status.APPROVED.value,
        ReviewStatus.REJECTED: Filing.Status.REJECTED.value,
    }
    filing = Filing.find_by_id(review.filing_id)
    assert filing.status == status_mapping[status]

    mock_publish.assert_called_once_with(
        data={'email': {'filingId': filing.id, 'type': 'continuationIn', 'option': status_mapping[status]}},
        subject=current_app.config.get('BUSINESS_EMAILER_TOPIC'),  # for the subject parameter,
        identifier=None,
        event_type=None,
        message_id=None,
        is_wrapped=False
    )



@pytest.mark.parametrize('data, message, response_code', [
    ({'comment': 'all docs'}, 'Status is required.', HTTPStatus.BAD_REQUEST),
    ({'status': ReviewStatus.CHANGE_REQUESTED.name}, 'Comment is required.', HTTPStatus.BAD_REQUEST),
    ({'status': ReviewStatus.REJECTED.name}, 'Comment is required.', HTTPStatus.BAD_REQUEST),
    ({'status': ReviewStatus.RESUBMITTED.name, 'comment': 'all docs'}, 'Invalid Status.', HTTPStatus.BAD_REQUEST),
])
def test_save_review_validation(app, session, client, jwt, mocker, data, message, response_code):
    """Assert that a save review can be validated."""
    review = create_review('T1z3a567', 'NR 8798951')

    mocker.patch('legal_api.resources.v2.admin.reviews.publish_to_queue', return_value=None)
    rv = client.post(f'/api/v2/admin/reviews/{review.id}',
                     json=data,
                     headers=create_header(jwt, [STAFF_ROLE], 'user'))
    assert rv.status_code == response_code
    assert rv.json['message'] == message


@pytest.mark.parametrize('status', [
    ReviewStatus.APPROVED,
    ReviewStatus.REJECTED,
    ReviewStatus.CHANGE_REQUESTED,
])
def test_save_review_not_allowed(app, session, client, jwt, mocker, status):
    """Assert that a save review can be validated."""
    review = create_review('T1z3a567', 'NR 8798951', status)

    data = {
        'status': status.name,
        'comment': 'Upload all documents'
    }

    mocker.patch('legal_api.resources.v2.admin.reviews.publish_to_queue', return_value=None)
    rv = client.post(f'/api/v2/admin/reviews/{review.id}',
                     json=data,
                     headers=create_header(jwt, [STAFF_ROLE], 'user'))
    assert rv.status_code == HTTPStatus.BAD_REQUEST
    assert rv.json['message'] == 'No changes allowed.'


def test_save_no_review_validation(app, session, client, jwt):
    """Assert that a save review can be validated."""
    rv = client.post(f'/api/v2/admin/reviews/{857}',
                     json={},
                     headers=create_header(jwt, [STAFF_ROLE], 'user'))
    assert rv.status_code == HTTPStatus.NOT_FOUND
    assert rv.json['message'] == 'Review not found.'


def test_approve_agm_extension(session, client, jwt, mocker, requests_mock, monkeypatch, mock_bearer_token):
    """Assert that an approved AGM Extension request, paid before staff saw it, goes to the filer."""
    identifier = 'BC1234567'
    _, filing, review = submit_agm_extension_request(client, jwt, mocker, requests_mock, monkeypatch, identifier)
    submitter_id = filing.submitter_id
    submitter_roles = filing.submitter_roles
    payment_completion_date = filing.payment_completion_date
    mock_publish = mocker.patch('legal_api.resources.v2.admin.reviews.publish_to_queue', return_value=None)

    rv = client.post(f'/api/v2/admin/reviews/{review.id}',
                     json={'status': ReviewStatus.APPROVED.name},
                     headers=reviewer_header(jwt))

    assert rv.status_code == HTTPStatus.CREATED
    review = Review.find_by_id(review.id)
    assert review.status == ReviewStatus.APPROVED
    results = review.review_results.all()
    assert [result.status for result in results] == [ReviewStatus.APPROVED]

    filing = Filing.find_by_id(filing.id)
    assert filing.status == Filing.Status.PAID.value
    # the request stays the submitter's and its payment date is the one the pay queue recorded
    assert results[0].reviewer_id != submitter_id
    assert filing.submitter_id == submitter_id
    assert filing.submitter_roles == submitter_roles
    assert filing.payment_completion_date == payment_completion_date
    assert filing.filing_json['filing']['agmExtension'] == {
        'year': str(datetime.now(UTC).year), 'isFirstAgm': True, 'extReqForAgmYear': False,
        'extensionDuration': 6, 'totalApprovedExt': 6,
        'expireDateApprovedExt': (first_agm_deadline() + datedelta.datedelta(months=6)).isoformat()
    }

    assert [call.kwargs for call in mock_publish.call_args_list] == [
        filer_message(filing, identifier), email_message(filing, identifier, ReviewStatus.APPROVED)
    ]


def test_agm_extension_decision_waits_for_payment(session, client, jwt, mocker, requests_mock, monkeypatch,
                                                  mock_bearer_token):
    """Assert that staff cannot decide on an AGM Extension request whose payment is not in yet."""
    identifier = 'BC1234567'
    _, filing, review = submit_agm_extension_request(client, jwt, mocker, requests_mock, monkeypatch, identifier,
                                                     is_paid=False)
    mock_publish = mocker.patch('legal_api.resources.v2.admin.reviews.publish_to_queue', return_value=None)

    rv = client.post(f'/api/v2/admin/reviews/{review.id}',
                     json={'status': ReviewStatus.APPROVED.name},
                     headers=reviewer_header(jwt))

    assert rv.status_code == HTTPStatus.BAD_REQUEST
    assert rv.json['message'] == 'The request is not paid yet.'
    assert Review.find_by_id(review.id).status == ReviewStatus.AWAITING_REVIEW
    assert Filing.find_by_id(filing.id).status == Filing.Status.PENDING.value
    mock_publish.assert_not_called()


@pytest.mark.parametrize('test_name, submitted_utc_hour, expected_code', [
    # 03:00 UTC on the day after the deadline is still the evening of the deadline in Pacific time
    ('ON_THE_DEADLINE_IN_PACIFIC_TIME', 3, HTTPStatus.CREATED),
    ('THE_DAY_AFTER_THE_DEADLINE', 18, HTTPStatus.BAD_REQUEST),
])
def test_approve_agm_extension_by_request_day(session, client, jwt, mocker, requests_mock, monkeypatch,
                                              mock_bearer_token, test_name, submitted_utc_hour, expected_code):
    """Assert that the rules run on the day the request was made in Pacific time, not on the day staff decide."""
    identifier = 'BC1234567'
    # the first AGM of a business founded two years ago was due six months ago
    _, filing, review = submit_agm_extension_request(client, jwt, mocker, requests_mock, monkeypatch, identifier,
                                                     founded_years_ago=2)
    deadline = first_agm_deadline(founded_years_ago=2)
    review.submission_date = (datetime(deadline.year, deadline.month, deadline.day, tzinfo=UTC)
                              + timedelta(days=1, hours=submitted_utc_hour))
    review.save()
    held_request = copy.deepcopy(filing.filing_json)
    mocker.patch('legal_api.resources.v2.admin.reviews.publish_to_queue', return_value=None)

    rv = client.post(f'/api/v2/admin/reviews/{review.id}',
                     json={'status': ReviewStatus.APPROVED.name},
                     headers=create_header(jwt, [STAFF_ROLE], 'user'))

    assert rv.status_code == expected_code
    filing = Filing.find_by_id(filing.id)
    if expected_code == HTTPStatus.CREATED:
        assert filing.filing_json['filing']['agmExtension'] == {
            **held_request['filing']['agmExtension'],
            'extensionDuration': 6, 'totalApprovedExt': 6,
            'expireDateApprovedExt': (deadline + datedelta.datedelta(months=6)).isoformat()
        }
    else:
        assert rv.json['message'] == ('AGM extension date is required. '
                                      'Allotted period to request extension has expired.')
        assert filing.filing_json == held_request


@pytest.mark.parametrize('test_name, founded_years_ago, in_good_standing, past_deadline, expected_months', [
    ('SHORTER_THAN_THE_RULES_GRANT', 1, True, {'months': 3}, 3),
    ('LONGER_THAN_THE_RULES_GRANT', 1, True, {'months': 9}, 9),
    ('LESS_THAN_A_MONTH', 1, True, {'days': 14}, 1),
    ('PART_OF_A_MONTH', 1, True, {'months': 2, 'days': 14}, 3),
    ('TOO_LATE', 2, True, {'months': 8}, 8),
    ('NOT_IN_GOOD_STANDING', 1, False, {'months': 6}, 6),
])
def test_approve_agm_extension_to_a_date(session, client, jwt, mocker, requests_mock, monkeypatch, mock_bearer_token,
                                         test_name, founded_years_ago, in_good_standing, past_deadline,
                                         expected_months):
    """Assert that staff can approve an AGM Extension request to the date they pick, whatever the rules grant."""
    identifier = 'BC1234567'
    business, filing, review = submit_agm_extension_request(client, jwt, mocker, requests_mock, monkeypatch,
                                                            identifier, founded_years_ago)
    if not in_good_standing:
        business.last_ar_date = datetime.now(UTC) - datedelta.datedelta(years=2)
        business.save()
    extension_date = first_agm_deadline(founded_years_ago) + datedelta.datedelta(**past_deadline)
    mock_publish = mocker.patch('legal_api.resources.v2.admin.reviews.publish_to_queue', return_value=None)

    rv = client.post(f'/api/v2/admin/reviews/{review.id}',
                     json={'status': ReviewStatus.APPROVED.name, 'agmExtensionDate': extension_date.isoformat()},
                     headers=create_header(jwt, [STAFF_ROLE], 'user'))

    assert rv.status_code == HTTPStatus.CREATED
    assert Review.find_by_id(review.id).status == ReviewStatus.APPROVED
    filing = Filing.find_by_id(filing.id)
    assert filing.status == Filing.Status.PAID.value
    agm_extension = filing.filing_json['filing']['agmExtension']
    assert agm_extension['expireDateApprovedExt'] == extension_date.isoformat()
    # a part of a month counts as a whole month
    assert agm_extension['extensionDuration'] == expected_months
    assert agm_extension['totalApprovedExt'] == expected_months
    assert [call.kwargs for call in mock_publish.call_args_list] == [
        filer_message(filing, identifier), email_message(filing, identifier, ReviewStatus.APPROVED)
    ]


@pytest.mark.parametrize('test_name, founded_years_ago, in_good_standing, data, message', [
    ('TOO_LATE', 2, True, {'status': 'APPROVED'},
     'AGM extension date is required. Allotted period to request extension has expired.'),
    ('NOT_IN_GOOD_STANDING', 1, False, {'status': 'APPROVED'},
     'AGM extension date is required. Company is not in good standing.'),
    ('TOO_LATE_AND_NOT_IN_GOOD_STANDING', 2, False, {'status': 'APPROVED'},
     'AGM extension date is required. Allotted period to request extension has expired. '
     'Company is not in good standing.'),
    ('DATE_IN_ANOTHER_FORMAT', 1, True, {'status': 'APPROVED', 'agmExtensionDate': '31/12/2030'},
     'AGM extension date must be a valid date (YYYY-MM-DD).'),
    ('DATE_NOT_A_STRING', 1, True, {'status': 'APPROVED', 'agmExtensionDate': 20301231},
     'AGM extension date must be a valid date (YYYY-MM-DD).'),
    ('DATE_ON_THE_DEADLINE', 1, True, {'status': 'APPROVED', 'agmExtensionDate': 'DEADLINE'},
     'AGM extension date must be after the current AGM deadline.'),
    ('CHANGE_REQUESTED', 1, True, {'status': 'CHANGE_REQUESTED', 'comment': 'Upload all documents'},
     'Invalid Status.'),
    ('DECLINED_WITHOUT_A_COMMENT', 1, True, {'status': 'REJECTED'}, 'Comment is required.'),
    ('NO_STATUS', 1, True, {'comment': 'all docs'}, 'Status is required.'),
])
def test_save_agm_extension_review_validation(session, client, jwt, mocker, requests_mock, monkeypatch,
                                              mock_bearer_token, test_name, founded_years_ago, in_good_standing,
                                              data, message):
    """Assert that a decision that cannot be saved leaves the AGM Extension request held."""
    identifier = 'BC1234567'
    business, filing, review = submit_agm_extension_request(client, jwt, mocker, requests_mock, monkeypatch,
                                                            identifier, founded_years_ago)
    if not in_good_standing:
        business.last_ar_date = datetime.now(UTC) - datedelta.datedelta(years=2)
        business.save()
    if data.get('agmExtensionDate') == 'DEADLINE':
        data = {**data, 'agmExtensionDate': first_agm_deadline(founded_years_ago).isoformat()}
    held_request = copy.deepcopy(filing.filing_json)
    mock_publish = mocker.patch('legal_api.resources.v2.admin.reviews.publish_to_queue', return_value=None)

    rv = client.post(f'/api/v2/admin/reviews/{review.id}',
                     json=data,
                     headers=create_header(jwt, [STAFF_ROLE], 'user'))

    assert rv.status_code == HTTPStatus.BAD_REQUEST
    assert rv.json['message'] == message
    review = Review.find_by_id(review.id)
    assert review.status == ReviewStatus.AWAITING_REVIEW
    assert review.review_results.all() == []
    filing = Filing.find_by_id(filing.id)
    assert filing.status == Filing.Status.AWAITING_REVIEW.value
    assert filing.filing_json == held_request
    mock_publish.assert_not_called()


def test_decline_agm_extension(session, client, jwt, mocker, requests_mock, monkeypatch, mock_bearer_token):
    """Assert that a declined AGM Extension request is rejected and is not sent to the filer."""
    identifier = 'BC1234567'
    _, filing, review = submit_agm_extension_request(client, jwt, mocker, requests_mock, monkeypatch, identifier)
    held_request = copy.deepcopy(filing.filing_json)
    mock_publish = mocker.patch('legal_api.resources.v2.admin.reviews.publish_to_queue', return_value=None)

    rv = client.post(f'/api/v2/admin/reviews/{review.id}',
                     json={'status': ReviewStatus.REJECTED.name, 'comment': 'The AGM was already held.'},
                     headers=create_header(jwt, [STAFF_ROLE], 'user'))

    assert rv.status_code == HTTPStatus.CREATED
    review = Review.find_by_id(review.id)
    assert review.status == ReviewStatus.REJECTED
    results = review.review_results.all()
    assert [(result.status, result.comments) for result in results] == [
        (ReviewStatus.REJECTED, 'The AGM was already held.')
    ]
    filing = Filing.find_by_id(filing.id)
    assert filing.status == Filing.Status.REJECTED.value
    assert filing.filing_json == held_request
    assert [call.kwargs for call in mock_publish.call_args_list] == [
        email_message(filing, identifier, ReviewStatus.REJECTED)
    ]


def test_approve_declined_agm_extension(session, client, jwt, mocker, requests_mock, monkeypatch, mock_bearer_token):
    """Assert that a declined AGM Extension request can be approved to a date staff pick, and only that."""
    identifier = 'BC1234567'
    _, filing, review = submit_agm_extension_request(client, jwt, mocker, requests_mock, monkeypatch, identifier)
    mock_publish = mocker.patch('legal_api.resources.v2.admin.reviews.publish_to_queue', return_value=None)
    headers = create_header(jwt, [STAFF_ROLE], 'user')
    rv = client.post(f'/api/v2/admin/reviews/{review.id}',
                     json={'status': ReviewStatus.REJECTED.name, 'comment': 'The AGM was already held.'},
                     headers=headers)
    assert rv.status_code == HTTPStatus.CREATED
    mock_publish.reset_mock()

    # the request passes the rules, but a decline is only changed to the date staff pick
    for data, message in [
        ({'status': ReviewStatus.APPROVED.name}, 'AGM extension date is required.'),
        ({'status': ReviewStatus.REJECTED.name, 'comment': 'Declined again.'}, 'No changes allowed.'),
    ]:
        rv = client.post(f'/api/v2/admin/reviews/{review.id}', json=data, headers=headers)
        assert rv.status_code == HTTPStatus.BAD_REQUEST
        assert rv.json['message'] == message
    assert Review.find_by_id(review.id).status == ReviewStatus.REJECTED
    assert Filing.find_by_id(filing.id).status == Filing.Status.REJECTED.value
    mock_publish.assert_not_called()

    extension_date = first_agm_deadline() + datedelta.datedelta(months=4)
    rv = client.post(f'/api/v2/admin/reviews/{review.id}',
                     json={'status': ReviewStatus.APPROVED.name, 'agmExtensionDate': extension_date.isoformat()},
                     headers=headers)

    assert rv.status_code == HTTPStatus.CREATED
    review = Review.find_by_id(review.id)
    assert review.status == ReviewStatus.APPROVED
    # the decline stays on the record
    results = sorted(review.review_results.all(), key=lambda result: result.id)
    assert [(result.status, result.comments) for result in results] == [
        (ReviewStatus.REJECTED, 'The AGM was already held.'), (ReviewStatus.APPROVED, None)
    ]
    filing = Filing.find_by_id(filing.id)
    assert filing.status == Filing.Status.PAID.value
    agm_extension = filing.filing_json['filing']['agmExtension']
    assert agm_extension['expireDateApprovedExt'] == extension_date.isoformat()
    assert agm_extension['extensionDuration'] == 4
    assert agm_extension['totalApprovedExt'] == 4
    assert [call.kwargs for call in mock_publish.call_args_list] == [
        filer_message(filing, identifier), email_message(filing, identifier, ReviewStatus.APPROVED)
    ]


@pytest.mark.parametrize('data', [
    {'status': ReviewStatus.APPROVED.name},
    {'status': ReviewStatus.APPROVED.name, 'agmExtensionDate': '2030-12-31'},
    {'status': ReviewStatus.REJECTED.name, 'comment': 'The AGM was already held.'},
])
def test_approved_agm_extension_not_changed(session, client, jwt, mocker, requests_mock, monkeypatch,
                                            mock_bearer_token, data):
    """Assert that an approved AGM Extension request takes no other decision."""
    identifier = 'BC1234567'
    _, filing, review = submit_agm_extension_request(client, jwt, mocker, requests_mock, monkeypatch, identifier)
    mock_publish = mocker.patch('legal_api.resources.v2.admin.reviews.publish_to_queue', return_value=None)
    headers = create_header(jwt, [STAFF_ROLE], 'user')
    rv = client.post(f'/api/v2/admin/reviews/{review.id}', json={'status': ReviewStatus.APPROVED.name},
                     headers=headers)
    assert rv.status_code == HTTPStatus.CREATED
    approved_request = copy.deepcopy(Filing.find_by_id(filing.id).filing_json)
    mock_publish.reset_mock()

    rv = client.post(f'/api/v2/admin/reviews/{review.id}', json=data, headers=headers)

    assert rv.status_code == HTTPStatus.BAD_REQUEST
    assert rv.json['message'] == 'No changes allowed.'
    assert Review.find_by_id(review.id).status == ReviewStatus.APPROVED
    filing = Filing.find_by_id(filing.id)
    assert filing.status == Filing.Status.PAID.value
    assert filing.filing_json == approved_request
    mock_publish.assert_not_called()
