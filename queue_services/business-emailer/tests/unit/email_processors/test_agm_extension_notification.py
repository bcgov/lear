# Copyright © 2023 Province of British Columbia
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
"""The Unit Tests for AGM extension email processor."""
import base64
from unittest.mock import patch

import pytest
import requests_mock
from business_model.models import Business, Filing, Review, ReviewResult, ReviewStatus

from business_emailer.email_processors import agm_extension_notification
from tests.unit import create_user, prep_agm_extension_filing

IDENTIFIER = 'BC1234567'
LEGAL_NAME = 'test business'
TOKEN = 'token'


@pytest.fixture(autouse=True)
def mock_recipient():
    """Return the business contact without a call to auth."""
    with patch.object(agm_extension_notification, 'get_recipient_from_auth', return_value='recipient@email.com'):
        yield


def _prep_filing(legal_name=LEGAL_NAME, **agm_extension):
    """Return an AGM extension filing with the given request values."""
    filing = prep_agm_extension_filing(IDENTIFIER, '1', Business.LegalTypes.COMP.value, legal_name)
    filing_json = {**filing.filing_json}
    filing_json['filing'] = {
        **filing_json['filing'],
        'agmExtension': {**filing_json['filing']['agmExtension'], **agm_extension}
    }
    filing._filing_json = filing_json
    filing.save()
    return filing


def _process(filing, status):
    return agm_extension_notification.process(
        {'filingId': filing.id, 'type': 'agmExtension', 'option': status}, TOKEN)


@pytest.mark.parametrize('legal_name,subject_name', [
    (LEGAL_NAME, LEGAL_NAME),
    (IDENTIFIER, 'Numbered Company'),
])
@pytest.mark.parametrize('status,result,heading', [
    ('AWAITING_REVIEW', 'Received', 'We have received your Annual General Meeting (AGM) extension request'),
    ('REJECTED', 'Declined', 'Results of your Annual General Meeting (AGM) extension request'),
    ('COMPLETED', 'Approved', 'Results of your Annual General Meeting (AGM) extension request'),
])
def test_agm_extension_notification(app, session, status, result, heading, legal_name, subject_name):
    """Assert that each status gets its own email."""
    filing = _prep_filing(legal_name)
    with patch.object(agm_extension_notification, '_get_pdfs', return_value=[]) as mock_get_pdfs:
        email = _process(filing, status)

    assert email['recipients'] == 'recipient@email.com'
    assert email['content']['subject'] == \
        f'{subject_name} - Annual General Meeting (AGM) Extension Request {result}'
    assert email['content']['body'].startswith(f'# {heading}')
    assert '[[' not in email['content']['body']
    assert email['content']['attachments'] == []
    # only an approved request has attachments
    assert mock_get_pdfs.called == (status == 'COMPLETED')


@pytest.mark.parametrize('is_first_agm', [True, False])
@pytest.mark.parametrize('has_extension', [True, False])
def test_agm_extension_received_details(app, session, is_first_agm, has_extension):
    """Assert the received email shows the request, without the dates that were not asked for."""
    filing = _prep_filing(year='2026', isFirstAgm=is_first_agm, prevAgmRefDate='2026-10-30',
                          extReqForAgmYear=has_extension, expireDateCurrExt='2026-11-05')
    body = _process(filing, 'AWAITING_REVIEW')['content']['body']

    assert f"**Is this the first AGM?**\n{'Yes' if is_first_agm else 'No'}\n" in body
    assert '**AGM Year:**\n2026\n' in body
    assert ('**Most recent annual reference date or AGM date:**\nOctober 30, 2026\n' in body) != is_first_agm
    assert ('**Has an extension already been granted for this AGM year?**\n'
            f"{'Yes' if has_extension else 'No'}\n") in body
    assert ('**Date of Extension Expiry:**\nNovember 5, 2026\n' in body) == has_extension
    # a divider right under text would turn that text into a heading
    assert '\n\n---\n\n**Business Registry**' in body


def test_agm_extension_declined_reason(app, session):
    """Assert the declined email shows the staff comment as written."""
    comment = '1. The maximum extension was reached.\n2. The request was late.'
    filing = _prep_filing()
    review = Review(filing_id=filing.id, status=ReviewStatus.REJECTED)
    review.review_results.append(
        ReviewResult(reviewer_id=create_user('reviewer').id, status=ReviewStatus.REJECTED, comments=comment))
    review.save()

    body = _process(filing, Filing.Status.REJECTED.value)['content']['body']

    assert 'Your AGM extension request was **declined**.' in body
    assert f'## Reason for Decline\n\n{comment}\n\n---' in body


def test_agm_extension_approved_attachments(session, config):
    """Assert the approved email has the new AGM date and attaches the request, the letter and the receipt."""
    filing = _prep_filing(expireDateApprovedExt='2027-04-30')
    documents_url = f'{config.get("LEGAL_API_URL")}/businesses/{IDENTIFIER}/filings/{filing.id}/documents'
    with requests_mock.Mocker() as m:
        m.get(f'{documents_url}/agmExtension', content=b'pdf_content_1', status_code=200)
        m.get(f'{documents_url}/letterOfAgmExtension', content=b'pdf_content_2', status_code=200)
        m.post(f'{config.get("PAY_API_URL")}/{filing.payment_token}/receipts',
               content=b'pdf_content_3', status_code=201)
        content = _process(filing, Filing.Status.COMPLETED.value)['content']

    assert f'The AGM date for **{LEGAL_NAME}** has been extended to April 30, 2027.' in content['body']
    names = ['AGM Extension Request', 'Letter of AGM Extension Approval', 'Receipt']
    assert [a['fileName'] for a in content['attachments']] == [f'{name}.pdf' for name in names]
    assert [a['attachOrder'] for a in content['attachments']] == ['1', '2', '3']
    assert [base64.b64decode(a['fileBytes']) for a in content['attachments']] == \
        [b'pdf_content_1', b'pdf_content_2', b'pdf_content_3']
    for name in names:
        assert f'- {name}\n' in content['body']
