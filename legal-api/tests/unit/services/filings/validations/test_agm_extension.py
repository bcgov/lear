# Copyright © 2023 Province of British Columbia
#
# Licensed under the Apache License, Version 2.0 (the 'License');
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an 'AS IS' BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.
"""Test suite to ensure AGM Extension is validated correctly."""
import copy
from datetime import UTC, date, datetime
from dateutil.relativedelta import relativedelta
from http import HTTPStatus
from unittest.mock import patch

import pytest

from business_common.utils.legislation_datetime import LegislationDatetime
from legal_api.services.filings.validations.agm_extension import (
    get_agm_extension_eligibility,
    get_current_agm_deadline,
    get_extension_to_date,
    get_original_agm_deadline,
    set_granted_extension,
)
from legal_api.services.filings.validations.validation import validate
from registry_schemas.example_data import FILING_HEADER
from tests.unit.models import factory_business
from tests.unit.services.utils import mock_new_feature, mock_sandbox

pytestmark = pytest.mark.usefixtures("authorized_filing_validation_user")


@pytest.mark.parametrize(
    'test_name, founding_date, agm_ext_json, expected_code, message',
    [
        ('SUCCESS_FIRST_AGM_FIRST_EXT', '2023-10-01', 
         {'year': '2023','isFirstAgm': True, 'extReqForAgmYear': False, 'totalApprovedExt': 6, 'extensionDuration': 6},
         None, None),
        ('FAIL_FIRST_AGM_FIRST_EXT_TOO_LATE', '2020-10-01', {'year': '2023','isFirstAgm': True, 'extReqForAgmYear': False},
         HTTPStatus.BAD_REQUEST, 'Allotted period to request extension has expired.'),
        ('SUCCESS_FIRST_AGM_MORE_EXT', '2022-10-01', 
         {'year': '2023','isFirstAgm': True, 'extReqForAgmYear': True, 'expireDateCurrExt': '2024-10-01', 'totalApprovedExt': 12, 'extensionDuration': 6},
           None, None),
        ('FAIL_FIRST_AGM_MORE_EXT_TOO_LATE', '2022-10-01', {'year': '2023','isFirstAgm': True, 'extReqForAgmYear': True, 'expireDateCurrExt': '2023-12-01'},
         HTTPStatus.BAD_REQUEST, 'Allotted period to request extension has expired.'),
        ('FAIL_FIRST_AGM_MORE_EXT_EXCEED_LIMIT', '2021-10-01', {'year': '2023','isFirstAgm': True, 'extReqForAgmYear': True, 'expireDateCurrExt': '2024-10-01'},
         HTTPStatus.BAD_REQUEST, 'Company has received the maximum 12 months of allowable extensions.'),
        ('SUCCESS_SUBSEQUENT_AGM_FIRST_EXT', '2020-10-01', 
         {'year': '2024','isFirstAgm': False, 'extReqForAgmYear': False, 'prevAgmRefDate':'2023-10-01', 'totalApprovedExt': 6, 'extensionDuration': 6},
           None, None),
        ('FAIL_SUBSEQUENT_AGM_FIRST_EXT_TOO_LATE', '2020-10-01', {'year': '2023','isFirstAgm': False, 'extReqForAgmYear': False, 'prevAgmRefDate':'2022-06-01'},
         HTTPStatus.BAD_REQUEST, 'Allotted period to request extension has expired.'),
        ('SUCCESS_SUBSEQUENT_AGM_MORE_EXT', '2022-10-01',
         {'year': '2023','isFirstAgm': False, 'extReqForAgmYear': True, 'prevAgmRefDate':'2023-06-01', 'expireDateCurrExt':'2024-05-01', 'totalApprovedExt': 10, 'extensionDuration': 6},
         None, None),
        ('FAIL_SUBSEQUENT_AGM_MORE_EXT_TOO_LATE', '2022-10-01',
         {'year': '2023','isFirstAgm': False, 'extReqForAgmYear': True, 'prevAgmRefDate':'2023-06-01', 'expireDateCurrExt':'2023-12-01'},
          HTTPStatus.BAD_REQUEST, 'Allotted period to request extension has expired.'),
        ('FAIL_SUBSEQUENT_AGM_MORE_EXT_EXCEED_LIMIT', '2022-10-01',
         {'year': '2023','isFirstAgm': False, 'extReqForAgmYear': True, 'prevAgmRefDate':'2023-06-01', 'expireDateCurrExt':'2024-12-31'},
          HTTPStatus.BAD_REQUEST, 'Company has received the maximum 12 months of allowable extensions.'),
        ('SUCCESS_AGM_YEAR_EQUALS_INCORPORATION', '2023-10-01',
         {'year': '2023', 'isFirstAgm': True, 'extReqForAgmYear': False,
         'totalApprovedExt': 6, 'extensionDuration': 6},
         None, None),
        ('FAIL_AGM_YEAR_BEFORE_INCORPORATION', '2023-10-01',
         {'year': '2022', 'isFirstAgm': True, 'extReqForAgmYear': False,
         'totalApprovedExt': 6, 'extensionDuration': 6},
         HTTPStatus.BAD_REQUEST, 'AGM year cannot be earlier than the incorporation year.'),
        ('FAIL_AGM_YEAR_0000', '2022-01-01',
         {'year': '0000', 'isFirstAgm': False, 'prevAgmRefDate': '2023-06-01', 'extReqForAgmYear': False,
          'totalApprovedExt': 6, 'extensionDuration': 6},
         HTTPStatus.BAD_REQUEST, 'AGM year cannot be earlier than the incorporation year.'),
        ('SUCCESS_FIRST_AGM_FIRST_EXT_ON_DEADLINE', '2022-07-01',
         {'year': '2023', 'isFirstAgm': True, 'extReqForAgmYear': False, 'totalApprovedExt': 6, 'extensionDuration': 6},
         None, None),
        ('FAIL_FIRST_AGM_FIRST_EXT_AFTER_DEADLINE', '2022-06-30',
         {'year': '2023', 'isFirstAgm': True, 'extReqForAgmYear': False, 'totalApprovedExt': 6, 'extensionDuration': 6},
         HTTPStatus.BAD_REQUEST, 'Allotted period to request extension has expired.'),
        ('SUCCESS_FIRST_AGM_MORE_EXT_ON_EXPIRY', '2022-01-01',
         {'year': '2023', 'isFirstAgm': True, 'extReqForAgmYear': True, 'expireDateCurrExt': '2024-01-01',
          'totalApprovedExt': 12, 'extensionDuration': 6},
         None, None),
        ('FAIL_FIRST_AGM_MORE_EXT_AFTER_EXPIRY', '2022-01-01',
         {'year': '2023', 'isFirstAgm': True, 'extReqForAgmYear': True, 'expireDateCurrExt': '2023-12-31',
          'totalApprovedExt': 11, 'extensionDuration': 6},
         HTTPStatus.BAD_REQUEST, 'Allotted period to request extension has expired.'),
        ('FAIL_SUBSEQUENT_AGM_FIRST_EXT_AFTER_AGM_YEAR', '2020-10-01',
         {'year': '2023', 'isFirstAgm': False, 'extReqForAgmYear': False, 'prevAgmRefDate': '2023-10-01',
          'totalApprovedExt': 6, 'extensionDuration': 6},
         HTTPStatus.BAD_REQUEST, 'Allotted period to request extension has expired.'),
        ('SUCCESS_SUBSEQUENT_AGM_MORE_EXT_LESS_THAN_SIX_MONTHS_LEFT', '2020-10-01',
         {'year': '2023', 'isFirstAgm': False, 'extReqForAgmYear': True, 'prevAgmRefDate': '2022-10-01',
          'expireDateCurrExt': '2024-08-15', 'totalApprovedExt': 12, 'extensionDuration': 5},
         None, None),
        ('SUCCESS_SUBSEQUENT_AGM_MORE_EXT_FORM_NUMBERS_IGNORED', '2022-10-01',
         {'year': '2023', 'isFirstAgm': False, 'extReqForAgmYear': True, 'prevAgmRefDate': '2023-06-01',
          'expireDateCurrExt': '2024-05-01', 'totalApprovedExt': 12, 'extensionDuration': 1},
         None, None),
    ]
)
def test_validate_agm_extension(session, mocker, test_name, founding_date, agm_ext_json, expected_code, message, monkeypatch):
    """Assert validate AGM extension."""
    business = factory_business(
        identifier='BC1234567', entity_type='BC', founding_date=LegislationDatetime.as_legislation_timezone_from_date_str(founding_date)
    )
    filing = copy.deepcopy(FILING_HEADER)
    filing['filing']['agmExtension'] = agm_ext_json
    filing['filing']['header']['name'] = 'agmExtension'
    monkeypatch.setattr(
        'legal_api.services.flags.value',
        lambda flag, *args: "BC BEN CC ULC C CBEN CCC CUL" if flag == 'support-agm-extension-entities' else None
    )
    with patch.object(LegislationDatetime, 'now', return_value=LegislationDatetime.as_legislation_timezone_from_date_str('2024-01-01')):
        err = validate(business, filing)
        
        if not test_name.startswith('SUCCESS'):
            assert expected_code == err.code
            if message:
                assert message == err.msg[0]['error']
        else:
            assert not err


@pytest.mark.parametrize(
    'test_name, founding_date, agm_ext_json, expected_msg',
    [
        ('FIRST_AGM_FIRST_EXT_TOO_LATE', '2020-10-01',
         {'year': '2023', 'isFirstAgm': True, 'extReqForAgmYear': False},
         [{'error': 'Allotted period to request extension has expired.', 'path': '/filing/agmExtension/isFirstAgm'}]),
        ('SUBSEQUENT_AGM_FIRST_EXT_TOO_LATE', '2020-10-01',
         {'year': '2023', 'isFirstAgm': False, 'extReqForAgmYear': False, 'prevAgmRefDate': '2022-06-01'},
         [{'error': 'Allotted period to request extension has expired.',
           'path': '/filing/agmExtension/prevAgmRefDate'}]),
        ('MORE_EXT_TOO_LATE', '2022-10-01',
         {'year': '2023', 'isFirstAgm': True, 'extReqForAgmYear': True, 'expireDateCurrExt': '2023-12-01'},
         [{'error': 'Allotted period to request extension has expired.',
           'path': '/filing/agmExtension/expireDateCurrExt'}]),
        ('MORE_EXT_TOO_LATE_AND_EXCEED_LIMIT', '2021-01-01',
         {'year': '2023', 'isFirstAgm': True, 'extReqForAgmYear': True, 'expireDateCurrExt': '2023-07-01'},
         [{'error': 'Allotted period to request extension has expired.',
           'path': '/filing/agmExtension/expireDateCurrExt'},
          {'error': 'Company has received the maximum 12 months of allowable extensions.',
           'path': '/filing/agmExtension/expireDateCurrExt'}]),
        ('SUBSEQUENT_AGM_NO_PREV_AGM_REF_DATE', '2022-10-01',
         {'year': '2023', 'isFirstAgm': False, 'extReqForAgmYear': False},
         [{'error': 'Previous AGM date or a reference date is required.',
           'path': '/filing/agmExtension/prevAgmRefDate'}]),
        ('MORE_EXT_NO_EXPIRY_DATE', '2022-10-01',
         {'year': '2023', 'isFirstAgm': True, 'extReqForAgmYear': True},
         [{'error': 'Expiry date for current extension is required.',
           'path': '/filing/agmExtension/expireDateCurrExt'}]),
    ]
)
def test_validate_agm_extension_errors(session, monkeypatch, test_name, founding_date, agm_ext_json, expected_msg):
    """Assert every rule the request fails is returned with its path."""
    business = factory_business(
        identifier='BC1234567', entity_type='BC', founding_date=LegislationDatetime.as_legislation_timezone_from_date_str(founding_date)
    )
    filing = copy.deepcopy(FILING_HEADER)
    filing['filing']['agmExtension'] = agm_ext_json
    filing['filing']['header']['name'] = 'agmExtension'
    monkeypatch.setattr(
        'legal_api.services.flags.value',
        lambda flag, *args: "BC BEN CC ULC C CBEN CCC CUL" if flag == 'support-agm-extension-entities' else None
    )
    with patch.object(LegislationDatetime, 'now', return_value=LegislationDatetime.as_legislation_timezone_from_date_str('2024-01-01')):
        err = validate(business, filing)

    assert err.code == HTTPStatus.BAD_REQUEST
    assert err.msg == expected_msg


@pytest.mark.parametrize(
    'test_name, founding_date, agm_ext_json, expected_msg',
    [
        ('ELIGIBLE', '2023-10-01',
         {'year': '2023', 'isFirstAgm': True, 'extReqForAgmYear': False, 'totalApprovedExt': 6, 'extensionDuration': 6},
         None),
        ('TOO_LATE', '2020-10-01', {'year': '2023', 'isFirstAgm': True, 'extReqForAgmYear': False}, None),
        ('TOO_LATE_AND_EXCEED_LIMIT', '2021-01-01',
         {'year': '2023', 'isFirstAgm': True, 'extReqForAgmYear': True, 'expireDateCurrExt': '2023-07-01'}, None),
        ('AGM_YEAR_BEFORE_INCORPORATION', '2023-10-01',
         {'year': '2022', 'isFirstAgm': True, 'extReqForAgmYear': False, 'totalApprovedExt': 6, 'extensionDuration': 6},
         [{'error': 'AGM year cannot be earlier than the incorporation year.', 'path': '/filing/agmExtension/year'}]),
        ('SUBSEQUENT_AGM_NO_PREV_AGM_REF_DATE', '2022-10-01',
         {'year': '2023', 'isFirstAgm': False, 'extReqForAgmYear': False},
         [{'error': 'Previous AGM date or a reference date is required.',
           'path': '/filing/agmExtension/prevAgmRefDate'}]),
        ('MORE_EXT_NO_EXPIRY_DATE', '2022-10-01',
         {'year': '2023', 'isFirstAgm': True, 'extReqForAgmYear': True},
         [{'error': 'Expiry date for current extension is required.',
           'path': '/filing/agmExtension/expireDateCurrExt'}]),
    ]
)
def test_validate_agm_extension_for_staff_review(session, monkeypatch, test_name, founding_date, agm_ext_json,
                                                 expected_msg):
    """Assert a request that fails the extension rules is not refused when staff decide on the requests."""
    business = factory_business(
        identifier='BC1234567', entity_type='BC', founding_date=LegislationDatetime.as_legislation_timezone_from_date_str(founding_date)
    )
    filing = copy.deepcopy(FILING_HEADER)
    filing['filing']['agmExtension'] = agm_ext_json
    filing['filing']['header']['name'] = 'agmExtension'
    mock_new_feature(monkeypatch, 'agmExtensionStaffReview', True)
    with patch.object(LegislationDatetime, 'now', return_value=LegislationDatetime.as_legislation_timezone_from_date_str('2024-01-01')):
        err = validate(business, filing)

    if expected_msg:
        assert err.code == HTTPStatus.BAD_REQUEST
        assert err.msg == expected_msg
    else:
        assert not err


@pytest.mark.parametrize(
    'test_name, founding_date, agm_ext_json, expected_msg',
    [
        ('ELIGIBLE', '2023-10-01',
         {'year': '2023', 'isFirstAgm': True, 'extReqForAgmYear': False, 'totalApprovedExt': 6, 'extensionDuration': 6},
         None),
        ('TOO_LATE', '2020-10-01', {'year': '2023', 'isFirstAgm': True, 'extReqForAgmYear': False},
         [{'error': 'Allotted period to request extension has expired.', 'path': '/filing/agmExtension/isFirstAgm'}]),
    ]
)
def test_validate_agm_extension_in_sandbox(session, monkeypatch, test_name, founding_date, agm_ext_json, expected_msg):
    """Assert a request that fails the extension rules is refused in the sandbox, where no staff decide on it."""
    business = factory_business(
        identifier='BC1234567', entity_type='BC', founding_date=LegislationDatetime.as_legislation_timezone_from_date_str(founding_date)
    )
    filing = copy.deepcopy(FILING_HEADER)
    filing['filing']['agmExtension'] = agm_ext_json
    filing['filing']['header']['name'] = 'agmExtension'
    mock_new_feature(monkeypatch, 'agmExtensionStaffReview', True)
    mock_sandbox(monkeypatch)
    with patch.object(LegislationDatetime, 'now', return_value=LegislationDatetime.as_legislation_timezone_from_date_str('2024-01-01')):
        err = validate(business, filing)

    if expected_msg:
        assert err.code == HTTPStatus.BAD_REQUEST
        assert err.msg == expected_msg
    else:
        assert not err


@pytest.mark.parametrize(
    'test_name, founding_date, agm_ext_json, expected',
    [
        ('FIRST_AGM', datetime(2025, 6, 5, 19, tzinfo=UTC), {'year': '2026', 'isFirstAgm': True}, date(2026, 12, 5)),
        # 8:00 pm Pacific on June 5 is stored as June 6 UTC
        ('FIRST_AGM_FOUNDED_IN_THE_EVENING', datetime(2025, 6, 6, 3, tzinfo=UTC),
         {'year': '2026', 'isFirstAgm': True}, date(2026, 12, 5)),
        ('SUBSEQUENT_AGM_15_MONTHS', datetime(2020, 6, 5, 19, tzinfo=UTC),
         {'year': '2026', 'isFirstAgm': False, 'prevAgmRefDate': '2025-06-01'}, date(2026, 9, 1)),
        ('SUBSEQUENT_AGM_END_OF_AGM_YEAR', datetime(2020, 6, 5, 19, tzinfo=UTC),
         {'year': '2026', 'isFirstAgm': False, 'prevAgmRefDate': '2025-11-15'}, date(2026, 12, 31)),
    ]
)
def test_get_original_agm_deadline(session, test_name, founding_date, agm_ext_json, expected):
    """Assert the date the AGM is due before any extension."""
    business = factory_business(identifier='BC1234567', entity_type='BC', founding_date=founding_date)

    assert get_original_agm_deadline(business, agm_ext_json) == expected


@pytest.mark.parametrize(
    'test_name, agm_ext_json, request_date, expected',
    [
        ('FIRST_AGM_ON_DEADLINE', {'year': '2026', 'isFirstAgm': True, 'extReqForAgmYear': False}, '2026-12-05',
         {'eligible': True, 'reasons': [], 'extensionDuration': 6, 'totalApprovedExt': 6,
          'expireDateApprovedExt': '2027-06-05'}),
        ('FIRST_AGM_AFTER_DEADLINE', {'year': '2026', 'isFirstAgm': True, 'extReqForAgmYear': False}, '2026-12-06',
         {'eligible': False, 'reasons': ['REQUEST_PERIOD_EXPIRED']}),
        ('SUBSEQUENT_AGM_15_MONTHS',
         {'year': '2026', 'isFirstAgm': False, 'extReqForAgmYear': False, 'prevAgmRefDate': '2025-06-01'}, '2026-09-01',
         {'eligible': True, 'reasons': [], 'extensionDuration': 6, 'totalApprovedExt': 6,
          'expireDateApprovedExt': '2027-03-01'}),
        ('SUBSEQUENT_AGM_END_OF_AGM_YEAR',
         {'year': '2026', 'isFirstAgm': False, 'extReqForAgmYear': False, 'prevAgmRefDate': '2025-11-15'}, '2026-12-31',
         {'eligible': True, 'reasons': [], 'extensionDuration': 6, 'totalApprovedExt': 6,
          'expireDateApprovedExt': '2027-06-30'}),
        ('SUBSEQUENT_AGM_AFTER_AGM_YEAR',
         {'year': '2026', 'isFirstAgm': False, 'extReqForAgmYear': False, 'prevAgmRefDate': '2025-11-15'}, '2027-01-01',
         {'eligible': False, 'reasons': ['REQUEST_PERIOD_EXPIRED']}),
        ('MORE_EXT',
         {'year': '2026', 'isFirstAgm': False, 'extReqForAgmYear': True, 'prevAgmRefDate': '2025-06-01',
          'expireDateCurrExt': '2027-03-01'}, '2027-03-01',
         {'eligible': True, 'reasons': [], 'extensionDuration': 6, 'totalApprovedExt': 12,
          'expireDateApprovedExt': '2027-09-01'}),
        ('MORE_EXT_FROM_MONTH_END',
         {'year': '2026', 'isFirstAgm': False, 'extReqForAgmYear': True, 'prevAgmRefDate': '2025-11-15',
          'expireDateCurrExt': '2027-06-30'}, '2027-06-01',
         {'eligible': True, 'reasons': [], 'extensionDuration': 6, 'totalApprovedExt': 12,
          'expireDateApprovedExt': '2027-12-31'}),
        ('MORE_EXT_AFTER_TWO_FROM_MONTH_END',
         {'year': '2026', 'isFirstAgm': False, 'extReqForAgmYear': True, 'prevAgmRefDate': '2025-11-15',
          'expireDateCurrExt': '2027-12-31'}, '2027-12-01',
         {'eligible': False, 'reasons': ['MAXIMUM_EXTENSION_REACHED']}),
        ('MORE_EXT_FROM_PART_MONTH',
         {'year': '2026', 'isFirstAgm': False, 'extReqForAgmYear': True, 'prevAgmRefDate': '2025-06-01',
          'expireDateCurrExt': '2026-11-11'}, '2026-11-01',
         {'eligible': True, 'reasons': [], 'extensionDuration': 6, 'totalApprovedExt': 8,
          'expireDateApprovedExt': '2027-05-11'}),
        ('MORE_EXT_LESS_THAN_SIX_MONTHS_LEFT',
         {'year': '2026', 'isFirstAgm': False, 'extReqForAgmYear': True, 'prevAgmRefDate': '2025-06-01',
          'expireDateCurrExt': '2027-05-11'}, '2027-05-01',
         {'eligible': True, 'reasons': [], 'extensionDuration': 4, 'totalApprovedExt': 12,
          'expireDateApprovedExt': '2027-09-01'}),
        ('MORE_EXT_EXCEED_LIMIT',
         {'year': '2026', 'isFirstAgm': False, 'extReqForAgmYear': True, 'prevAgmRefDate': '2025-06-01',
          'expireDateCurrExt': '2027-09-01'}, '2027-08-01',
         {'eligible': False, 'reasons': ['MAXIMUM_EXTENSION_REACHED']}),
        ('MORE_EXT_TOO_LATE_AND_EXCEED_LIMIT',
         {'year': '2026', 'isFirstAgm': False, 'extReqForAgmYear': True, 'prevAgmRefDate': '2025-06-01',
          'expireDateCurrExt': '2027-09-01'}, '2027-09-02',
         {'eligible': False, 'reasons': ['REQUEST_PERIOD_EXPIRED', 'MAXIMUM_EXTENSION_REACHED']}),
    ]
)
def test_get_agm_extension_eligibility(session, test_name, agm_ext_json, request_date, expected):
    """Assert the extension a request is granted, or the reasons it cannot be granted."""
    business = factory_business(
        identifier='BC1234567', entity_type='BC', founding_date=datetime(2025, 6, 5, 19, tzinfo=UTC)
    )

    assert get_agm_extension_eligibility(business, agm_ext_json, date.fromisoformat(request_date)) == expected


@pytest.mark.parametrize('test_name, founding_date, agm_ext_json, request_date, expected_result, expected_json', [
    ('FIRST_EXT_REPLACES_FORM_NUMBERS', '2025-01-15',
     {'year': '2026', 'isFirstAgm': True, 'extReqForAgmYear': False,
      'totalApprovedExt': 12, 'extensionDuration': 1, 'expireDateApprovedExt': '2020-01-01'},
     '2026-07-01', True,
     {'year': '2026', 'isFirstAgm': True, 'extReqForAgmYear': False,
      'totalApprovedExt': 6, 'extensionDuration': 6, 'expireDateApprovedExt': '2027-01-15'}),
    ('MORE_EXT_FROM_MONTH_END_ANCHORED', '2020-10-01',
     {'year': '2026', 'isFirstAgm': False, 'extReqForAgmYear': True, 'prevAgmRefDate': '2025-11-15',
      'expireDateCurrExt': '2027-06-30', 'totalApprovedExt': 12, 'extensionDuration': 6,
      'expireDateApprovedExt': '2027-12-30'},
     '2027-06-01', True,
     {'year': '2026', 'isFirstAgm': False, 'extReqForAgmYear': True, 'prevAgmRefDate': '2025-11-15',
      'expireDateCurrExt': '2027-06-30', 'totalApprovedExt': 12, 'extensionDuration': 6,
      'expireDateApprovedExt': '2027-12-31'}),
    ('FORM_NUMBERS_ABSENT', '2025-01-15',
     {'year': '2026', 'isFirstAgm': True, 'extReqForAgmYear': False},
     '2026-07-01', True,
     {'year': '2026', 'isFirstAgm': True, 'extReqForAgmYear': False,
      'totalApprovedExt': 6, 'extensionDuration': 6, 'expireDateApprovedExt': '2027-01-15'}),
    ('EXPIRED_LEAVES_REQUEST_UNTOUCHED', '2025-01-15',
     {'year': '2026', 'isFirstAgm': True, 'extReqForAgmYear': False,
      'totalApprovedExt': 6, 'extensionDuration': 6, 'expireDateApprovedExt': '2027-01-15'},
     '2026-08-01', False,
     {'year': '2026', 'isFirstAgm': True, 'extReqForAgmYear': False,
      'totalApprovedExt': 6, 'extensionDuration': 6, 'expireDateApprovedExt': '2027-01-15'}),
])
def test_set_granted_extension(session, test_name, founding_date, agm_ext_json, request_date, expected_result,
                               expected_json):
    """Assert the extension the rules grant replaces the numbers the form sent."""
    business = factory_business(
        identifier='BC1234567', entity_type='BC',
        founding_date=LegislationDatetime.as_legislation_timezone_from_date_str(founding_date)
    )
    agm_extension = copy.deepcopy(agm_ext_json)
    with patch.object(LegislationDatetime, 'datenow', return_value=date.fromisoformat(request_date)):
        assert set_granted_extension(business, agm_extension) is expected_result
    assert agm_extension == expected_json


@pytest.mark.parametrize(
    'test_name, agm_ext_json, expected',
    [
        ('NO_EXTENSION_YET', {'year': '2026', 'isFirstAgm': True, 'extReqForAgmYear': False}, date(2026, 12, 5)),
        ('EXTENSION_ALREADY_GRANTED',
         {'year': '2026', 'isFirstAgm': True, 'extReqForAgmYear': True, 'expireDateCurrExt': '2027-06-05'},
         date(2027, 6, 5)),
    ]
)
def test_get_current_agm_deadline(session, test_name, agm_ext_json, expected):
    """Assert the date the AGM is due now."""
    business = factory_business(
        identifier='BC1234567', entity_type='BC', founding_date=datetime(2025, 6, 5, 19, tzinfo=UTC)
    )

    assert get_current_agm_deadline(business, agm_ext_json) == expected


@pytest.mark.parametrize(
    'test_name, agm_ext_json, expire_date, expected_duration, expected_total',
    [
        ('FIRST_EXT_WHOLE_MONTHS', {'year': '2026', 'isFirstAgm': True, 'extReqForAgmYear': False}, '2027-06-05', 6, 6),
        ('FIRST_EXT_PART_MONTH', {'year': '2026', 'isFirstAgm': True, 'extReqForAgmYear': False}, '2027-03-20', 4, 4),
        ('FIRST_EXT_LESS_THAN_A_MONTH',
         {'year': '2026', 'isFirstAgm': True, 'extReqForAgmYear': False}, '2026-12-20', 1, 1),
        ('FIRST_EXT_ONE_DAY', {'year': '2026', 'isFirstAgm': True, 'extReqForAgmYear': False}, '2026-12-06', 1, 1),
        ('FIRST_EXT_PAST_12_MONTHS', {'year': '2026', 'isFirstAgm': True, 'extReqForAgmYear': False}, '2028-02-05', 14, 14),
        ('MORE_EXT',
         {'year': '2026', 'isFirstAgm': False, 'extReqForAgmYear': True, 'prevAgmRefDate': '2025-06-01',
          'expireDateCurrExt': '2027-03-01'}, '2027-09-01', 6, 12),
        ('MORE_EXT_LESS_THAN_A_MONTH',
         {'year': '2026', 'isFirstAgm': False, 'extReqForAgmYear': True, 'prevAgmRefDate': '2025-06-01',
          'expireDateCurrExt': '2027-03-01'}, '2027-03-15', 1, 7),
        ('MORE_EXT_FROM_MONTH_END',
         {'year': '2026', 'isFirstAgm': False, 'extReqForAgmYear': True, 'prevAgmRefDate': '2025-11-15',
          'expireDateCurrExt': '2027-06-30'}, '2027-12-31', 6, 12),
        ('MORE_EXT_FROM_PART_MONTH',
         {'year': '2026', 'isFirstAgm': False, 'extReqForAgmYear': True, 'prevAgmRefDate': '2025-06-01',
          'expireDateCurrExt': '2026-11-11'}, '2027-05-11', 6, 8),
        ('MORE_EXT_FROM_PART_MONTH_LESS_THAN_A_MONTH',
         {'year': '2026', 'isFirstAgm': False, 'extReqForAgmYear': True, 'prevAgmRefDate': '2025-06-01',
          'expireDateCurrExt': '2026-11-11'}, '2026-11-25', 1, 3),
        ('MORE_EXT_AFTER_THE_MAXIMUM',
         {'year': '2026', 'isFirstAgm': False, 'extReqForAgmYear': True, 'prevAgmRefDate': '2025-06-01',
          'expireDateCurrExt': '2027-09-01'}, '2027-11-15', 3, 15),
    ]
)
def test_get_extension_to_date(session, test_name, agm_ext_json, expire_date, expected_duration, expected_total):
    """Assert the extension that ends on a given date counts a part of a month as a whole month."""
    business = factory_business(
        identifier='BC1234567', entity_type='BC', founding_date=datetime(2025, 6, 5, 19, tzinfo=UTC)
    )

    assert get_extension_to_date(business, agm_ext_json, date.fromisoformat(expire_date)) == {
        'extensionDuration': expected_duration,
        'totalApprovedExt': expected_total,
        'expireDateApprovedExt': expire_date
    }


@pytest.mark.parametrize(
    'test_name, agm_ext_json, request_date',
    [
        ('FIRST_AGM', {'year': '2026', 'isFirstAgm': True, 'extReqForAgmYear': False}, '2026-12-05'),
        ('SUBSEQUENT_AGM_END_OF_AGM_YEAR',
         {'year': '2026', 'isFirstAgm': False, 'extReqForAgmYear': False, 'prevAgmRefDate': '2025-11-15'}, '2026-12-31'),
        ('MORE_EXT_FROM_MONTH_END',
         {'year': '2026', 'isFirstAgm': False, 'extReqForAgmYear': True, 'prevAgmRefDate': '2025-11-15',
          'expireDateCurrExt': '2027-06-30'}, '2027-06-01'),
        ('MORE_EXT_FROM_PART_MONTH',
         {'year': '2026', 'isFirstAgm': False, 'extReqForAgmYear': True, 'prevAgmRefDate': '2025-06-01',
          'expireDateCurrExt': '2026-11-11'}, '2026-11-01'),
        ('MORE_EXT_LESS_THAN_SIX_MONTHS_LEFT',
         {'year': '2026', 'isFirstAgm': False, 'extReqForAgmYear': True, 'prevAgmRefDate': '2025-06-01',
          'expireDateCurrExt': '2027-05-11'}, '2027-05-01'),
    ]
)
def test_get_extension_to_date_matches_the_rules(session, test_name, agm_ext_json, request_date):
    """Assert the date the rules grant gives back the months the rules grant."""
    business = factory_business(
        identifier='BC1234567', entity_type='BC', founding_date=datetime(2025, 6, 5, 19, tzinfo=UTC)
    )
    eligibility = get_agm_extension_eligibility(business, agm_ext_json, date.fromisoformat(request_date))
    assert eligibility['eligible']

    extension = get_extension_to_date(
        business, agm_ext_json, date.fromisoformat(eligibility['expireDateApprovedExt']))

    assert extension == {key: eligibility[key] for key in extension}
