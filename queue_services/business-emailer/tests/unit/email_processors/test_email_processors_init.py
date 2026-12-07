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
"""Tests for helpers in business_emailer.email_processors package __init__."""
import pytest
import requests
import requests_mock

from business_model.models import Business

from unittest.mock import patch

from business_emailer.email_processors import (
    NEW_NOTIFY_TEMPLATES_FLAG,
    get_account_by_affiliated_identifier,
    get_filled_template,
    get_org_id_for_temp_identifier,
    get_party_emails,
    get_recipients,
    get_subject,
    get_template_path,
    get_unaffiliated_invite,
    substitute_template_parts,
)
from business_emailer.services import flags

from tests.unit import CONTACT_POINT


@pytest.fixture
def auth_url(app):
    """Set AUTH_URL / AUTH_WEB_URL to dummy values for the duration of a test."""
    original_api = app.config.get('AUTH_URL')
    original_web = app.config.get('AUTH_WEB_URL')
    app.config['AUTH_URL'] = 'https://auth-api-url'
    app.config['AUTH_WEB_URL'] = 'https://auth-web-url/'
    yield app.config['AUTH_URL']
    app.config['AUTH_URL'] = original_api
    app.config['AUTH_WEB_URL'] = original_web


def test_get_account_by_affiliated_identifier_returns_json(app, auth_url):
    """Assert the affiliated-account JSON is returned when the auth response is valid JSON."""
    identifier = 'BC1234567'
    token = 'token'
    expected = {'orgs': [{'id': 42, 'name': 'Acme'}]}
    url = f'{auth_url}/orgs?affiliation={identifier}'

    with app.app_context(), requests_mock.Mocker() as m:
        m.get(url, json=expected, status_code=200)
        result = get_account_by_affiliated_identifier(identifier, token)

        assert result == expected
        assert m.last_request.headers['Authorization'] == f'Bearer {token}'
        assert m.last_request.headers['Accept'] == 'application/json'


def test_get_account_by_affiliated_identifier_returns_none_on_bad_json(app, auth_url):
    """Assert None is returned when the auth response body is not valid JSON."""
    identifier = 'BC1234567'
    url = f'{auth_url}/orgs?affiliation={identifier}'

    with app.app_context(), requests_mock.Mocker() as m:
        m.get(url, text='not json', status_code=200)
        result = get_account_by_affiliated_identifier(identifier, 'token')

        assert result is None


def test_get_org_id_for_temp_identifier_returns_first_org_id(app, auth_url):
    """Assert the first org id is returned when orgs are present."""
    identifier = 'T12345'
    url = f'{auth_url}/orgs?affiliation={identifier}'

    with app.app_context(), requests_mock.Mocker() as m:
        m.get(url, json={'orgs': [{'id': 99}, {'id': 100}]}, status_code=200)
        assert get_org_id_for_temp_identifier(identifier, 'token') == 99


@pytest.mark.parametrize('identifier,response_json', [
    ('T12345', {'orgs': []}),
    ('BC1234567', {'orgs': []}),
    ('T12345', {}),
])
def test_get_org_id_for_temp_identifier_raises_when_no_orgs(app, auth_url, identifier, response_json):
    """Assert Exception is raised when orgs are missing or empty (both T and non-T identifiers)."""
    url = f'{auth_url}/orgs?affiliation={identifier}'

    with app.app_context(), requests_mock.Mocker() as m:
        m.get(url, json=response_json, status_code=200)
        with pytest.raises(Exception):
            get_org_id_for_temp_identifier(identifier, 'token')


def test_substitute_template_parts_md_replaces_footer_marker(app):
    """Assert that substitute_template_parts with file_type='md' replaces [[business-registry-footer.md]]."""
    template = "Hello\n[[business-registry-footer.md]]\nEnd"
    with app.app_context():
        result = substitute_template_parts(template, "md")
    assert '[[business-registry-footer.md]]' not in result
    assert 'BC Registries and Digital Services' in result


def test_substitute_template_parts_md_replaces_all_md_parts(app):
    """Assert that substitute_template_parts with file_type='md' replaces all markdown common parts."""
    template = (
        "[[attachments.md]]\n"
        "[[business-number.md]]\n"
        "[[business-registry-footer.md]]\n"
        "[[business-tombstone.md]]\n"
        "[[business-tombstone-out-filing.md]]\n"
        "[[consent.md]]\n"
        "[[consent-next-steps.md]]\n"
        "[[out-details.md]]\n"
        "[[what-happens-next.md]]"
    )
    with app.app_context():
        result = substitute_template_parts(template, "md")
    for marker in [
        '[[attachments.md]]',
        '[[business-number.md]]',
        '[[business-registry-footer.md]]',
        '[[business-tombstone.md]]',
        '[[business-tombstone-out-filing.md]]',
        '[[consent.md]]',
        '[[consent-next-steps.md]]',
        '[[out-details.md]]',
        '[[what-happens-next.md]]',
    ]:
        assert marker not in result


@pytest.fixture
def new_notify_flag(monkeypatch):
    """Turn the new-notify templates flag on or off for a test."""
    def _set(enabled: bool):
        monkeypatch.setattr(flags, 'is_on', lambda flag: enabled and flag == NEW_NOTIFY_TEMPLATES_FLAG)
    return _set


@pytest.mark.parametrize('enabled, expected_dir', [(False, 'common'), (True, 'v2/common')])
def test_get_template_path_prefers_v2_variant_when_flag_on(app, new_notify_flag, enabled, expected_dir):
    """Assert that get_template_path picks the v2 variant only when the flag is on."""
    new_notify_flag(enabled)
    with app.app_context():
        path = get_template_path('common/business-registry-footer.md')
    assert path.is_file()
    assert path.as_posix().endswith(f'/{expected_dir}/business-registry-footer.md')


def test_get_template_path_falls_back_without_v2_variant(app, new_notify_flag):
    """Assert that a template without a v2 variant falls back to the original even when the flag is on."""
    new_notify_flag(True)
    with app.app_context():
        path = get_template_path('common/what-happens-next.md')
    assert path.is_file()
    assert '/v2/' not in path.as_posix()


@pytest.mark.parametrize('enabled', [False, True])
def test_substitute_template_parts_md_footer_hard_breaks_follow_flag(app, new_notify_flag, enabled):
    """Assert that the footer uses markdown hard breaks only when the flag is on."""
    new_notify_flag(enabled)
    with app.app_context():
        result = substitute_template_parts('[[business-registry-footer.md]]', 'md')
    assert ('Toll Free: [1-877-526-1526](tel:+18775261526)\\\n' in result) is enabled
    assert 'BC Registries and Digital Services' in result


def test_substitute_template_parts_html_does_not_replace_md_markers(app):
    """Assert that substitute_template_parts with file_type='html' does not replace .md markers."""
    template = "[[business-registry-footer.md]]"
    with app.app_context():
        result = substitute_template_parts(template, "html")
    # html mode should not touch .md markers
    assert '[[business-registry-footer.md]]' in result


def test_get_filled_template_non_future(app):
    """Assert that get_filled_template returns the non-future incorporationApplication.md template."""
    with app.app_context():
        result = get_filled_template('incorporationApplication', is_future_effective_paid=False)
    assert result is not None
    # The non-future template has this heading
    assert 'successfully incorporated' in result
    # All markers are substituted
    assert '[[' not in result


@pytest.mark.parametrize('is_future_effective_paid', [(True), (False)])
def test_get_subject_with_real_business_name(app, is_future_effective_paid):
    """Assert that get_subject with a real name returns as expected."""
    with app.app_context():
        subject = get_subject(
            is_future_effective_paid=is_future_effective_paid,
            business_name='Acme Corp',
            legal_type='BC',
            filing_name='Incorporation Application',
            filing_name_short='Incorporation',
        )
    if is_future_effective_paid:
        assert subject == 'Acme Corp - Incorporation Application Filed'
    else:
        assert subject == 'Acme Corp - Successful Incorporation'


@pytest.mark.parametrize('business_name,legal_type', [
    ('', 'BC'),
    ('Not Available', 'BC'),
    ('', 'BEN'),
    ('Not Available', 'BEN'),
    ('', 'ULC'),
    ('Not Available', 'ULC'),
    ('', 'CC'),
    ('Not Available', 'CC'),
])
def test_get_subject_numbered_company(app, business_name, legal_type):
    """Assert that get_subject with no real name uses the numbered description."""
    with app.app_context():
        subject = get_subject(
            is_future_effective_paid=True,
            business_name=business_name,
            legal_type=legal_type,
            filing_name='Incorporation Application',
            filing_name_short='Incorporation',
        )
    expected_description = Business.BUSINESSES[Business.LegalTypes(legal_type)]['numberedDescription']
    assert subject == f'{expected_description} - Incorporation Application Filed'



# ---------------------------------------------------------------------------
# get_party_emails
# ---------------------------------------------------------------------------

def test_get_party_emails_returns_email_for_matching_role(app):
    """Assert that get_party_emails returns the officer email for a party with a matching role."""
    parties = [
        {
            'officer': {'email': 'joe@example.com'},
            'roles': [{'roleType': 'Completing Party'}, {'roleType': 'Proprietor'}]
        }
    ]
    with app.app_context():
        result = get_party_emails(parties, ['Completing Party', 'Partner', 'Proprietor'])
    assert result == ['joe@example.com']


def test_get_party_emails_break_after_first_match_per_party(app):
    """Assert that get_party_emails adds only one email per party even when multiple roles match."""
    parties = [
        {
            'officer': {'email': 'joe@example.com'},
            'roles': [{'roleType': 'Completing Party'}, {'roleType': 'Partner'}]
        }
    ]
    with app.app_context():
        result = get_party_emails(parties, ['Completing Party', 'Partner'])
    assert result == ['joe@example.com']
    assert len(result) == 1


def test_get_party_emails_skips_non_matching_role(app):
    """Assert that get_party_emails returns an empty list when no party role matches."""
    parties = [
        {
            'officer': {'email': 'joe@example.com'},
            'roles': [{'roleType': 'Director'}]
        }
    ]
    with app.app_context():
        result = get_party_emails(parties, ['Completing Party', 'Partner', 'Proprietor'])
    assert result == []


def test_get_party_emails_includes_none_when_party_has_no_email(app):
    """Assert that get_party_emails does not append when a matching party has no email field."""
    parties = [
        {
            'officer': {},
            'roles': [{'roleType': 'Completing Party'}]
        }
    ]
    with app.app_context():
        result = get_party_emails(parties, ['Completing Party'])
    assert result == []


def test_get_party_emails_multiple_parties_each_contribute_one_email(app):
    """Assert that get_party_emails collects one email per matching party."""
    parties = [
        {
            'officer': {'email': 'joe@example.com'},
            'roles': [{'roleType': 'Partner'}]
        },
        {
            'officer': {'email': 'jane@example.com'},
            'roles': [{'roleType': 'Partner'}]
        }
    ]
    with app.app_context():
        result = get_party_emails(parties, ['Partner'])
    assert 'joe@example.com' in result
    assert 'jane@example.com' in result
    assert len(result) == 2


# ---------------------------------------------------------------------------
# get_recipients
# ---------------------------------------------------------------------------

def _make_filing_json(filing_type, contact_email=CONTACT_POINT, parties=None, identifier='BC1234567'):
    """Build a minimal filing_json dict for get_recipients tests."""
    filing_data = {}
    if contact_email is not None:
        filing_data['contactPoint'] = {'email': contact_email}
    if parties is not None:
        filing_data['parties'] = parties
    result = {
        'filing': {
            'header': {'name': filing_type},
            'business': {'identifier': identifier},
            filing_type: filing_data,
        }
    }
    return result


def test_get_recipients_returns_contact_point_email(app):
    """Assert that get_recipients returns the contactPoint email when no parties match."""
    filing_json = _make_filing_json(
        'incorporationApplication',
        parties=[{'officer': {'email': 'other@example.com'}, 'roles': [{'roleType': 'Director'}]}]
    )
    with app.app_context():
        result = get_recipients('PAID', filing_json, None, 'incorporationApplication')
    assert result == CONTACT_POINT


@pytest.mark.parametrize('filing_type', [
    ('incorporationApplication'),
    ('amalgamationApplication'),
    ('continuationIn'),
])
def test_get_recipients_mras_option_excludes_party_emails(app, filing_type):
    """Assert that party emails are not appended when option is 'mras'."""
    filing_json = _make_filing_json(
        filing_type,
        parties=[{'officer': {'email': 'comp@example.com'}, 'roles': [{'roleType': 'Completing Party'}]}]
    )
    with app.app_context():
        result = get_recipients('mras', filing_json, None, filing_type)
    assert result == CONTACT_POINT
    assert 'comp@example.com' not in result


def test_get_recipients_dissolution_includes_party_emails(app):
    """Assert that dissolution recipients include the custodian party email."""
    filing_json = _make_filing_json(
        'dissolution',
        parties=[{'officer': {'email': 'custodian@example.com'}, 'roles': [{'roleType': 'Custodian'}]}]
    )
    with app.app_context():
        result = get_recipients('COMPLETED', filing_json, None, 'dissolution')
    assert CONTACT_POINT in result
    assert 'custodian@example.com' in result


def _relationship(email, role_type):
    return {'entity': {'givenName': 'Joe', 'familyName': 'Swanson', 'email': email},
            'roles': [{'roleType': role_type, 'appointmentDate': '2018-01-01'}]}


@pytest.mark.parametrize('option, expected_included', [
    ('PAID', True),
    ('bn', True),
    ('COMPLETED', False),
    ('mras', False),
])
def test_get_recipients_continuation_in_relationships(app, option, expected_included):
    """Assert a relationships-shaped continuationIn resolves the completing party email like parties."""
    filing_json = _make_filing_json('continuationIn')
    filing_json['filing']['continuationIn']['relationships'] = [
        _relationship('comp@example.com', 'Completing Party'),
        _relationship('director@example.com', 'Director'),
    ]
    with app.app_context():
        result = get_recipients(option, filing_json, None, 'continuationIn')
    assert CONTACT_POINT in result
    assert ('comp@example.com' in result) == expected_included
    assert 'director@example.com' not in result


def test_get_recipients_parties_take_precedence_over_relationships(app):
    """Assert a parties key present alongside relationships is the one read."""
    filing_json = _make_filing_json(
        'continuationIn',
        parties=[{'officer': {'email': 'legacy@example.com'}, 'roles': [{'roleType': 'Completing Party'}]}]
    )
    filing_json['filing']['continuationIn']['relationships'] = [_relationship('rel@example.com', 'Completing Party')]
    with app.app_context():
        result = get_recipients('PAID', filing_json, None, 'continuationIn')
    assert 'legacy@example.com' in result
    assert 'rel@example.com' not in result


def test_get_recipients_correction_relationships_unchanged(app):
    """Assert a relationships-shaped correction (outside the party-shape filings) adds no party emails."""
    filing_json = _make_filing_json('correction')
    filing_json['filing']['correction']['relationships'] = [
        _relationship('custodian@example.com', 'Custodian'),
        _relationship('comp@example.com', 'Completing Party'),
    ]
    with app.app_context():
        result = get_recipients('COMPLETED', filing_json, None, 'correction')
    assert result == CONTACT_POINT


def test_get_recipients_missing_contact_point_coalesced_to_empty_string(app):
    """Assert that a missing contactPoint email is coalesced to an empty string (not None)."""
    filing_json = _make_filing_json(
        'incorporationApplication',
        None,
        [{'officer': {'email': 'comp@example.com'}, 'roles': [{'roleType': 'Completing Party'}]}])
    with app.app_context():
        result = get_recipients('PAID', filing_json, None, 'incorporationApplication')
    # recipients starts as "" when contactPoint is absent; no parties, so stays ""
    assert result == ''


def test_get_recipients_calls_get_recipient_from_auth(app):
    """Assert that get_recipients calls get_recipient_from_auth for the business email."""
    filing_json = {
        'filing': {
            'header': {'name': 'annualReport'},
            'business': {'identifier': 'BC1234567'},
        }
    }
    with app.app_context():
        with patch('business_emailer.email_processors.get_recipient_from_auth',
                   return_value='auth@example.com') as mock_auth:
            result = get_recipients('COMPLETED', filing_json, token='token')
    assert result == 'auth@example.com'
    mock_auth.assert_called_once_with('BC1234567', 'token')


UNAFFILIATED_IDENTIFIER = 'BC1234567'
SAF_INVITE = {
    'contextUrl': 'https://registry-home/?token=abc',
    'expiresOn': '2026-11-20T23:59:59+00:00',
    'recipientEmail': 'saf@test.com',
}


def _unaffiliated_url(auth_url):
    return f'{auth_url}/affiliationInvitations/unaffiliated/{UNAFFILIATED_IDENTIFIER}'


def test_get_unaffiliated_invite_returns_link_and_recipient(app, auth_url):
    """Assert the SAF link and recipient are returned when auth creates the invitation."""
    token = 'token'

    with app.app_context(), requests_mock.Mocker() as m:
        m.post(_unaffiliated_url(auth_url), json=SAF_INVITE, status_code=201)
        result = get_unaffiliated_invite(UNAFFILIATED_IDENTIFIER, token)

        assert result == SAF_INVITE
        assert m.last_request.json() == {'sendEmail': False, 'preset': None}
        assert m.last_request.headers['Authorization'] == f'Bearer {token}'
        assert m.last_request.headers['Accept'] == 'application/json'
        assert m.last_request.timeout == int(app.config.get('ACCOUNT_SVC_TIMEOUT') or 20)


def test_get_unaffiliated_invite_returns_none_when_already_affiliated(app, auth_url):
    """Assert None is returned when auth reports an existing affiliation (409)."""
    with app.app_context(), requests_mock.Mocker() as m:
        m.post(_unaffiliated_url(auth_url),
               json={'code': 'AFFILIATION_ALREADY_EXISTS', 'message': 'An affiliation already exists.'},
               status_code=409)

        assert get_unaffiliated_invite(UNAFFILIATED_IDENTIFIER, 'token') is None


@pytest.mark.parametrize('response_json', [
    {},
    {'contextUrl': SAF_INVITE['contextUrl']},
    {'recipientEmail': SAF_INVITE['recipientEmail']},
], ids=['old-auth-api', 'missing-recipient', 'missing-link'])
def test_get_unaffiliated_invite_returns_none_on_incomplete_201(app, auth_url, response_json):
    """Assert None is returned when a 201 lacks the link or the recipient."""
    with app.app_context(), requests_mock.Mocker() as m:
        m.post(_unaffiliated_url(auth_url), json=response_json, status_code=201)

        assert get_unaffiliated_invite(UNAFFILIATED_IDENTIFIER, 'token') is None


@pytest.mark.parametrize('status_code, response_json', [
    (403, {'message': 'Forbidden'}),
    (404, {'message': 'Business not found.'}),
    (400, {'code': 'INVALID_BUSINESS_EMAIL', 'message': 'Invalid business email.'}),
    (500, {}),
])
def test_get_unaffiliated_invite_returns_none_on_failure(app, auth_url, status_code, response_json):
    """Assert None is returned on any other auth failure so the caller falls back to the dashboard link."""
    with app.app_context(), requests_mock.Mocker() as m:
        m.post(_unaffiliated_url(auth_url), json=response_json, status_code=status_code)

        assert get_unaffiliated_invite(UNAFFILIATED_IDENTIFIER, 'token') is None


@pytest.mark.parametrize('exc', [requests.exceptions.ConnectionError, requests.exceptions.Timeout])
def test_get_unaffiliated_invite_returns_none_on_request_exception(app, auth_url, exc):
    """Assert None is returned when the auth request itself fails or times out."""
    with app.app_context(), requests_mock.Mocker() as m:
        m.post(_unaffiliated_url(auth_url), exc=exc)

        assert get_unaffiliated_invite(UNAFFILIATED_IDENTIFIER, 'token') is None
