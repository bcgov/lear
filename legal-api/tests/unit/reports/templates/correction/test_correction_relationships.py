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
"""Correction Relationships template tests."""
import pytest

from tests.unit.reports.templates import get_template

TEMPLATE_PATH = '/template-parts/correction/relationships.html'

LABELS = {
    'labelCorrected': lambda: 'CORRECTED',
    'labelAdded': lambda: 'ADDED',
    'labelCeased': lambda: 'CEASED',
}


def _relationship(
    family_name='NORMAN',
    given_name='MATHEW',
    middle_initial='UPDATED',
    business_name=None,
    identifier='1178718',
    **extra,
):
    rel = {
        'entity': {
            'identifier': identifier,
            'givenName': given_name,
            'middleInitial': middle_initial,
            'familyName': family_name,
            'businessName': business_name,
        },
        'deliveryAddress': {
            'streetAddress': '51063 Zander Pl',
            'addressCity': 'Chilliwack',
            'addressRegion': 'BC',
            'postalCode': 'V4Z 0C1',
            'addressCountry': 'Canada',
        },
        'mailingAddress': {
            'streetAddress': '51063 Zander Pl',
            'addressCity': 'Chilliwack',
            'addressRegion': 'BC',
            'postalCode': 'V4Z 0C1',
            'addressCountry': 'Canada',
        },
    }
    rel.update(extra)
    return rel


@pytest.mark.parametrize(
    'name_changed, previous_name, expect_former_name, expect_label_corrected',
    [
        (True, 'Darkmore, Ryan', True, True),
        (False, 'Darkmore, Ryan', False, False),
        (True, '', False, True),
        (True, None, False, True),
    ]
)
def test_render_correction_relationships_name(
    session,
    name_changed,
    previous_name,
    expect_former_name,
    expect_label_corrected,
):
    """Test former name and labelCorrected rendering."""
    template = get_template(TEMPLATE_PATH)

    rel = _relationship(nameChanged=name_changed)
    if previous_name is not None:
        rel['previousName'] = previous_name

    rendered = template.render(
        relationships={
            'director': {
                'current': {
                    'title': 'Current Directors as of October 21, 2026',
                    'items': [rel],
                },
                'ceased': {
                    'title': 'Ceased Directors as of October 21, 2026',
                    'items': [],
                },
            }
        },
        **LABELS,
    )

    if expect_former_name:
        assert f'(Formerly {previous_name})' in rendered
        assert 'director-former-name' in rendered
    else:
        assert 'director-former-name' not in rendered
        if previous_name:
            assert f'(Formerly {previous_name})' not in rendered

    if expect_label_corrected:
        assert 'CORRECTED' in rendered
    else:
        assert 'CORRECTED' not in rendered


def test_render_correction_relationships_sections_and_badges(session):
    """Test Current and Ceased sections and Added/Ceased/Address Corrected badges."""
    template = get_template(TEMPLATE_PATH)

    added_current = _relationship(
        family_name='DONAVON', given_name='CLAUDIA', middle_initial='', added=True
    )
    added_current['mailingAddress']['changed'] = True

    newly_ceased = _relationship(
        family_name='VON', given_name='LARS', middle_initial='', ceased=True
    )
    newly_ceased['deliveryAddress']['changed'] = True

    rendered = template.render(
        relationships={
            'director': {
                'current': {
                    'title': 'Current Directors as of October 21, 2026',
                    'items': [added_current],
                },
                'ceased': {
                    'title': 'Ceased Directors as of October 21, 2026',
                    'items': [newly_ceased],
                },
            }
        },
        **LABELS,
    )

    assert 'Current Directors as of October 21, 2026' in rendered
    assert 'Ceased Directors as of October 21, 2026' in rendered
    assert 'ADDED' in rendered
    assert 'CEASED' in rendered
    assert rendered.count('CORRECTED') == 2


def test_render_correction_relationships_empty_section_shows_none(session):
    """Test empty relationship section renders None. instead of being omitted."""
    template = get_template(TEMPLATE_PATH)

    rendered = template.render(
        relationships={
            'director': {
                'current': {
                    'title': 'Current Directors as of October 21, 2026',
                    'items': [_relationship()],
                },
                'ceased': {
                    'title': 'Ceased Directors as of October 21, 2026',
                    'items': [],
                },
            }
        },
        **LABELS,
    )

    assert 'Current Directors as of October 21, 2026' in rendered
    assert 'Ceased Directors as of October 21, 2026' in rendered
    assert '<td>None.</td>' in rendered


def test_render_correction_relationships_multi_role_and_organization(session):
    """Test multiple role groups and organization entity rendering."""
    template = get_template(TEMPLATE_PATH)

    director = _relationship(family_name='WONG', given_name='CHARLOTTE', middle_initial='')
    org_liquidator = _relationship(
        family_name=None,
        given_name=None,
        middle_initial=None,
        business_name='ACME LIQUIDATION LTD.',
        nameChanged=True,
        previousName='Old Acme Ltd.',
    )

    rendered = template.render(
        relationships={
            'director': {
                'current': {
                    'title': 'Current Directors as of October 21, 2026',
                    'items': [director],
                },
                'ceased': {
                    'title': 'Ceased Directors as of October 21, 2026',
                    'items': [],
                },
            },
            'liquidator': {
                'current': {
                    'title': 'Current Liquidators as of October 21, 2026',
                    'items': [org_liquidator],
                },
                'ceased': {
                    'title': 'Ceased Liquidators as of October 21, 2026',
                    'items': [],
                },
            },
        },
        **LABELS,
    )

    assert 'Current Directors as of October 21, 2026' in rendered
    assert 'Current Liquidators as of October 21, 2026' in rendered
    assert 'ACME LIQUIDATION LTD.' in rendered
    assert '(Formerly Old Acme Ltd.)' in rendered
