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
"""Tests for Filing.add_correction_filings coop handling."""
from unittest.mock import MagicMock

import pytest

from colin_api.exceptions import GenericException
from colin_api.models import Business
from colin_api.models.filing import Filing


def _correction(mocker, legal_type: str, body: dict):
    """Run add_correction_filings for a business of legal_type; return (result, filing codes, ledger texts)."""
    filing_codes = []
    ledger_texts = []
    mocker.patch.object(Filing, '_get_event_id', side_effect=[111, 222, 333])
    mocker.patch.object(Filing, '_insert_filing_user')
    mocker.patch.object(Filing, '_insert_filing',
                        side_effect=lambda **kwargs: filing_codes.append(kwargs['filing_type_code']))
    mocker.patch.object(Filing, '_process_office')
    mocker.patch.object(Filing, '_create_party_roles')
    mocker.patch('colin_api.models.filing.Party.end_current')
    mocker.patch.object(Filing, '_insert_ledger_text',
                        side_effect=lambda _cursor, _filing, text: ledger_texts.append(text))
    process_name = mocker.patch.object(Filing, '_process_name_correction')
    process_share = mocker.patch.object(Filing, '_process_share_correction')
    process_comment = mocker.patch.object(Filing, '_process_comment_correction')

    filing = Filing()
    filing.filing_type = 'correction'
    filing.filing_date = '2026-01-09T08:25:13-08:00'
    filing.header = {}
    filing.body = body
    filing.business = MagicMock(corp_type=legal_type, corp_num='CP0001296')
    filing.business.as_dict.return_value = {'business': {'legalType': legal_type}}

    result = Filing.add_correction_filings(MagicMock(), filing)
    for skipped in (process_name, process_share, process_comment):
        if legal_type == Business.TypeCodes.COOP.value:
            skipped.assert_not_called()
    return result, filing_codes, ledger_texts


def test_coop_office_and_director_correction(mocker):
    """Assert a coop correction is sent as OTADD + OTCDR with correction ledger notes."""
    result, filing_codes, ledger_texts = _correction(mocker, Business.TypeCodes.COOP.value, {
        'officeChanged': True,
        'partyChanged': True,
        'nameChanged': True,
        'parties': [{'roles': [{'roleType': 'Director', 'appointmentDate': '2021-11-29'}]}],
        'comment': 'Correction for Annual Report (2025).'
    })

    assert filing_codes == ['OTADD', 'OTCDR']
    assert [f['event_id'] for f in result] == [111, 222]
    assert ledger_texts == [
        'Correction: Change of address. Correction for Annual Report (2025).',
        'Correction: Director change. Correction for Annual Report (2025).'
    ]


def test_coop_director_correction_without_comment(mocker):
    """Assert the ledger note still marks it as a correction when there is no comment."""
    _, filing_codes, ledger_texts = _correction(mocker, Business.TypeCodes.COOP.value, {
        'partyChanged': True,
        'parties': []
    })

    assert filing_codes == ['OTCDR']
    assert ledger_texts == ['Correction: Director change.']


@pytest.mark.parametrize('body', [
    {'commentOnly': True, 'comment': 'note'},
    {'nameChanged': True},
    {'shareChanged': True, 'resolutionChanged': True},
])
def test_coop_correction_without_colin_changes(app, mocker, body):
    """Assert coop name/share/comment only corrections create no colin filing."""
    with app.app_context(), pytest.raises(GenericException) as err:
        _correction(mocker, Business.TypeCodes.COOP.value, body)
    assert 'No filing created' in err.value.error


def test_corps_correction_keeps_co_codes(mocker):
    """Assert corps corrections still use the CO_ codes and get no extra ledger note."""
    _, filing_codes, ledger_texts = _correction(mocker, Business.TypeCodes.BC_COMP.value, {
        'officeChanged': True,
        'partyChanged': True,
        'parties': []
    })

    assert filing_codes == ['CO_RR', 'CO_DI']
    assert ledger_texts == []


def test_unsupported_legal_type(app, mocker):
    """Assert other legal types are still rejected."""
    mocker.patch.dict(Filing.USERS, {'SP': 'FIRMS'})
    with app.app_context(), pytest.raises(GenericException) as err:
        _correction(mocker, 'SP', {'officeChanged': True})
    assert 'only implemented for CORPS and COOP' in err.value.error
