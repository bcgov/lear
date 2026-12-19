# Copyright © 2022 Province of British Columbia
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

"""Tests to assure the internal end-point is working as expected."""
import copy
import datedelta
from freezegun import freeze_time
import pytest
from datetime import UTC, date, datetime, timedelta, timezone
from http import HTTPStatus
from unittest.mock import patch
from flask import current_app
from registry_schemas.example_data import (
    ANNUAL_REPORT,
    CHANGE_OF_ADDRESS,
    FILING_HEADER,
)

from business_model.models import Business, Filing, Review, ReviewStatus, UserRoles
from legal_api.resources.v2 import internal_services
from legal_api.resources.v2.internal_services import ListFilingResource
from legal_api.services.authz import STAFF_ROLE
from tests.unit.models import factory_business, factory_business_mailing_address, factory_filing, factory_user
from tests.unit.services.utils import create_header, mock_new_feature, mock_sandbox


def test_get_future_effective_filing_ids(session, client, jwt):
    """Assert that future effective filings are saved and have the correct status changes."""
    import pytz
    from tests.unit.models import factory_pending_filing
    # setup
    identifier = 'CP7654321'
    b = factory_business(identifier,
                         (datetime.now(timezone.utc) - datedelta.YEAR),
                         None,
                         Business.LegalTypes.BCOMP.value)
    factory_business_mailing_address(b)
    coa = copy.deepcopy(FILING_HEADER)
    coa['filing']['header']['name'] = 'changeOfAddress'
    coa['filing']['changeOfAddress'] = CHANGE_OF_ADDRESS
    coa['filing']['changeOfAddress']['offices']['registeredOffice']['deliveryAddress']['addressCountry'] = 'CA'
    coa['filing']['changeOfAddress']['offices']['registeredOffice']['mailingAddress']['addressCountry'] = 'CA'
    coa['filing']['business']['identifier'] = identifier

    filing = factory_pending_filing(b, coa)
    filing.effective_date = datetime.now(timezone.utc)
    filing.save()
    assert filing.status == Filing.Status.PENDING.value

    filing.payment_completion_date = filing.effective_date - timedelta(hours=1)
    filing.save()

    assert filing.status == Filing.Status.PAID.value

    # check values that future effective filings job depends on are there
    rv = client.get('/api/v2/internal/filings/future_effective', headers=create_header(jwt, [UserRoles.system]))
    assert rv.status_code == HTTPStatus.OK
    assert rv.json
    assert rv.json[0] == filing.id

    # back date and check
    with freeze_time(filing.effective_date - datedelta.DAY):
        rv = client.get('/api/v2/internal/filings/future_effective', headers=create_header(jwt, [UserRoles.system]))
        assert rv.status_code == HTTPStatus.OK
        assert len(rv.json) == 0


@pytest.mark.parametrize(
    'test_name, expired', [
        ('LIMITED_RESTORATION', True),
        ('LIMITED_RESTORATION_EXPIRED', False)
    ]
)
def test_get_businesses_expired_restoration(session, client, jwt, test_name, expired):
    """Assert that expired restoration can be fetched."""
    identifier = 'BC1234567'
    business = factory_business(identifier=identifier, entity_type=Business.LegalTypes.COMP.value)
    business.restoration_expiry_date = (datetime.now(timezone.utc) +
                                        datedelta.datedelta(days=-1 if expired else 1))
    business.save()
    rv = client.get('/api/v2/internal/expired_restoration', headers=create_header(jwt, [UserRoles.system]))
    if expired:
        assert rv.status_code == HTTPStatus.OK
        assert len(rv.json) == 1
        assert rv.json['businesses'][0]['identifier'] == identifier
        assert rv.json['businesses'][0]['legalType'] == business.legal_type
    else:
        assert rv.status_code == HTTPStatus.OK
        assert len(rv.json['businesses']) == 0


def test_update_bn_move(session, client, jwt):
    """Assert that the endpoint updates tax_id."""
    identifier = 'FM0000001'
    business = factory_business(identifier, entity_type=Business.LegalTypes.SOLE_PROP.value)
    business.tax_id = '993775204BC0001'
    business.save()

    new_bn = '993777399BC0001'
    with patch.object(internal_services, 'publish_to_queue'):
        with patch.object(ListFilingResource, 'create_invoice', return_value=(
                {'isPaymentActionRequired': False}, HTTPStatus.CREATED)):
            rv = client.post('/api/v2/internal/bnmove',
                             headers=create_header(jwt, [UserRoles.system], identifier),
                             json={
                                 'oldBn': business.tax_id,
                                 'newBn': new_bn
                             })
            assert rv.status_code == HTTPStatus.OK
            assert Business.find_by_tax_id(new_bn)


@pytest.mark.parametrize('data', [
    ({}),
    ({'oldBn': '993775204BC0001'}),
    ({'newBn': '993777399BC0001'}),
])
def test_update_bn_move_missing_data(session, client, jwt, data):
    """Assert that the endpoint validates missing data."""
    rv = client.post('/api/v2/internal/bnmove',
                     headers=create_header(jwt, [UserRoles.system]),
                     json=data)
    assert rv.status_code == HTTPStatus.BAD_REQUEST


def _paid_agm_extension_request(identifier, founded_years_ago=1, with_granted_extension=True):
    """Return a submitted AGM Extension request whose payment is landing: PENDING, invoice token set."""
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
    if with_granted_extension:
        filing_json['filing']['agmExtension'].update({
            'extensionDuration': 6, 'totalApprovedExt': 6,
            'expireDateApprovedExt': date(now.year + 1, now.month, 1).isoformat()})
    # submitted now: legal-api stamps the filing date at submit
    filing = factory_filing(business, filing_json, filing_type='agmExtension', filing_date=now)
    submitter = factory_user('submitter')
    submitter.sub = 'submitter-sub'
    submitter.save()
    filing.submitter_id = submitter.id
    filing.payment_account = '1234'
    filing._payment_token = '21322'  # pylint: disable=protected-access
    filing.save()
    assert filing.status == Filing.Status.PENDING.value
    return business, filing


def _mock_hold(mocker, requests_mock, monkeypatch, identifier, enabled=True, auth_response=None):
    """Mock the item, the auth contact and the emailer publish of the hold."""
    mock_new_feature(monkeypatch, 'agmExtensionStaffReview', enabled)
    requests_mock.get(f"{current_app.config.get('AUTH_SVC_URL')}/entities/{identifier}",
                      **(auth_response or {'json': {'contacts': [{'email': 'contact@example.com'}]}}))
    return mocker.patch('legal_api.services.event_publisher.publish_to_queue', return_value=None)


def test_hold_agm_extension_for_review(session, client, jwt, mocker, requests_mock, monkeypatch, mock_bearer_token):
    """Assert a paid AGM Extension request staff decide on is held, with its review, once; the email goes out."""
    identifier = 'BC1234567'
    business, filing = _paid_agm_extension_request(identifier)
    publish_mock = _mock_hold(mocker, requests_mock, monkeypatch, identifier)
    headers = create_header(jwt, [UserRoles.system])

    rv = client.post(f'/api/v2/internal/filings/{filing.id}/agm-extension-review', headers=headers)

    assert rv.status_code == HTTPStatus.OK
    review = Review.get_review(filing.id)
    assert rv.json == {'held': True, 'reviewId': review.id}
    filing = Filing.find_by_id(filing.id)
    assert filing.status == Filing.Status.AWAITING_REVIEW.value
    assert review.status == ReviewStatus.AWAITING_REVIEW
    assert review.identifier == identifier
    assert review.contact_email == 'contact@example.com'
    # the rules are applied as of the day the request was submitted
    assert review.submission_date == filing.filing_date
    now = datetime.now(UTC)
    assert review.meta == {
        'eligibility': {'eligible': True, 'reasons': [], 'extensionDuration': 6, 'totalApprovedExt': 6,
                        'expireDateApprovedExt': date(now.year + 1, now.month, 1).isoformat()},
        'warnings': [],
        'goodStanding': True
    }
    publish_mock.assert_called_once()
    assert publish_mock.call_args.kwargs['data'] == {
        'email': {'filingId': filing.id, 'type': 'agmExtension', 'option': ReviewStatus.AWAITING_REVIEW.name}
    }

    # asked again (the payment message was retried): the same review, nothing new
    rv = client.post(f'/api/v2/internal/filings/{filing.id}/agm-extension-review', headers=headers)

    assert rv.status_code == HTTPStatus.OK
    assert rv.json == {'held': True, 'reviewId': review.id}
    assert Review.get_review(filing.id).id == review.id
    publish_mock.assert_called_once()


def test_hold_agm_extension_refused_by_the_rules(session, client, jwt, mocker, requests_mock, monkeypatch,
                                                 mock_bearer_token):
    """Assert a request the rules refused at submit is held whatever the item says now: there is nothing to apply."""
    identifier = 'BC1234567'
    _, filing = _paid_agm_extension_request(identifier, founded_years_ago=3, with_granted_extension=False)
    _mock_hold(mocker, requests_mock, monkeypatch, identifier, enabled=False)

    rv = client.post(f'/api/v2/internal/filings/{filing.id}/agm-extension-review',
                     headers=create_header(jwt, [UserRoles.system]))

    assert rv.status_code == HTTPStatus.OK
    assert rv.json['held'] is True
    review = Review.get_review(filing.id)
    assert review.meta['eligibility']['eligible'] is False
    assert review.meta['warnings'] == [{'error': 'Allotted period to request extension has expired.',
                                        'path': '/filing/agmExtension/isFirstAgm'}]


@pytest.mark.parametrize('test_name, enabled, is_sandbox', [
    ('ITEM_OFF', False, False),
    ('SANDBOX', True, True),
])
def test_hold_agm_extension_not_for_staff(session, client, jwt, mocker, requests_mock, monkeypatch, test_name,
                                          enabled, is_sandbox):
    """Assert a granted request is not held when staff do not decide on it, so it completes as any filing."""
    identifier = 'BC1234567'
    _, filing = _paid_agm_extension_request(identifier)
    publish_mock = _mock_hold(mocker, requests_mock, monkeypatch, identifier, enabled=enabled)
    if is_sandbox:
        mock_sandbox(monkeypatch)

    rv = client.post(f'/api/v2/internal/filings/{filing.id}/agm-extension-review',
                     headers=create_header(jwt, [UserRoles.system]))

    assert rv.status_code == HTTPStatus.OK
    assert rv.json == {'held': False, 'reviewId': None}
    assert Filing.find_by_id(filing.id).status == Filing.Status.PENDING.value
    assert not Review.get_review(filing.id)
    publish_mock.assert_not_called()


@pytest.mark.parametrize('test_name, auth_response', [
    ('NO_CONTACT', {'json': {'contacts': []}}),
    ('AUTH_NOT_AVAILABLE', {'status_code': HTTPStatus.SERVICE_UNAVAILABLE}),
])
def test_hold_agm_extension_without_contact_email(session, client, jwt, mocker, requests_mock, monkeypatch,
                                                  mock_bearer_token, test_name, auth_response):
    """Assert the request is held without a contact email from auth."""
    identifier = 'BC1234567'
    _, filing = _paid_agm_extension_request(identifier)
    _mock_hold(mocker, requests_mock, monkeypatch, identifier, auth_response=auth_response)

    rv = client.post(f'/api/v2/internal/filings/{filing.id}/agm-extension-review',
                     headers=create_header(jwt, [UserRoles.system]))

    assert rv.status_code == HTTPStatus.OK
    assert Review.get_review(filing.id).contact_email is None


def test_hold_agm_extension_not_awaiting_payment(session, client, jwt, mocker, requests_mock, monkeypatch,
                                                 mock_bearer_token):
    """Assert a request whose payment is already in cannot be held, and nothing is written."""
    identifier = 'BC1234567'
    _, filing = _paid_agm_extension_request(identifier)
    filing.payment_completion_date = datetime.now(UTC)
    filing.save()
    assert filing.status == Filing.Status.PAID.value
    publish_mock = _mock_hold(mocker, requests_mock, monkeypatch, identifier)

    rv = client.post(f'/api/v2/internal/filings/{filing.id}/agm-extension-review',
                     headers=create_header(jwt, [UserRoles.system]))

    assert rv.status_code == HTTPStatus.FORBIDDEN
    assert Filing.find_by_id(filing.id).status == Filing.Status.PAID.value
    assert not Review.get_review(filing.id)
    publish_mock.assert_not_called()


def test_hold_agm_extension_not_found(session, client, jwt):
    """Assert only an AGM Extension filing can be held."""
    business = factory_business('BC1234567')
    other_filing = factory_filing(business, copy.deepcopy(ANNUAL_REPORT), filing_type='annualReport')
    headers = create_header(jwt, [UserRoles.system])

    assert client.post(f'/api/v2/internal/filings/{other_filing.id}/agm-extension-review',
                       headers=headers).status_code == HTTPStatus.NOT_FOUND
    assert client.post('/api/v2/internal/filings/987654321/agm-extension-review',
                       headers=headers).status_code == HTTPStatus.NOT_FOUND


def test_hold_agm_extension_system_only(session, client, jwt):
    """Assert staff cannot call the hold, it is business-pay's."""
    _, filing = _paid_agm_extension_request('BC1234567')

    rv = client.post(f'/api/v2/internal/filings/{filing.id}/agm-extension-review',
                     headers=create_header(jwt, [STAFF_ROLE]))

    assert rv.status_code == HTTPStatus.UNAUTHORIZED
