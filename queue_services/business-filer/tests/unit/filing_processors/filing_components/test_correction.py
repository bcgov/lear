# Copyright © 2026 Province of British Columbia
#
# Licensed under the BSD 3 Clause License, (the "License");
# you may not use this file except in compliance with the License.
# The template for the license can be found here
#    https://opensource.org/license/bsd-3-clause/
#
# Redistribution and use in source and binary forms,
# with or without modification, are permitted provided that the
# following conditions are met:
#
# 1. Redistributions of source code must retain the above copyright notice,
#    this list of conditions and the following disclaimer.
#
# 2. Redistributions in binary form must reproduce the above copyright notice,
#    this list of conditions and the following disclaimer in the documentation
#    and/or other materials provided with the distribution.
#
# 3. Neither the name of the copyright holder nor the names of its contributors
#    may be used to endorse or promote products derived from this software
#    without specific prior written permission.
#
# THIS SOFTWARE IS PROVIDED BY THE COPYRIGHT HOLDERS AND CONTRIBUTORS “AS IS”
# AND ANY EXPRESS OR IMPLIED WARRANTIES, INCLUDING, BUT NOT LIMITED TO,
# THE IMPLIED WARRANTIES OF MERCHANTABILITY AND FITNESS FOR A PARTICULAR PURPOSE
# ARE DISCLAIMED. IN NO EVENT SHALL THE COPYRIGHT HOLDER OR CONTRIBUTORS BE
# LIABLE FOR ANY DIRECT, INDIRECT, INCIDENTAL, SPECIAL, EXEMPLARY, OR
# CONSEQUENTIAL DAMAGES (INCLUDING, BUT NOT LIMITED TO, PROCUREMENT OF
# SUBSTITUTE GOODS OR SERVICES; LOSS OF USE, DATA, OR PROFITS; OR BUSINESS
# INTERRUPTION) HOWEVER CAUSED AND ON ANY THEORY OF LIABILITY, WHETHER IN
# CONTRACT, STRICT LIABILITY, OR TORT (INCLUDING NEGLIGENCE OR OTHERWISE)
# ARISING IN ANY WAY OUT OF THE USE OF THIS SOFTWARE, EVEN IF ADVISED OF THE
# POSSIBILITY OF SUCH DAMAGE.
"""Unit Tests for the correction filing component processor: relationships in correct_corp_data."""
import copy
from datetime import datetime, timezone
import pytest
from business_model.models import Address, Business, Filing, Party, PartyRole, ShareClass

from business_filer.filing_meta import FilingMeta
from business_filer.filing_processors.filing_components import create_address
from business_filer.filing_processors.filing_components.correction import correct_corp_data
from tests.unit import create_business, create_filing, create_share_class

DELIVERY_ADDRESS = {
    'streetAddress': '123 Delivery St',
    'addressCity': 'Victoria',
    'addressCountry': 'CA',
    'postalCode': 'V8W 1W4',
    'addressRegion': 'BC'
}

MAILING_ADDRESS = {
    'streetAddress': '456 Mailing Ave',
    'addressCity': 'Vancouver',
    'addressCountry': 'CA',
    'postalCode': 'V6B 2T9',
    'addressRegion': 'BC'
}


@pytest.fixture
def business(session):
    """Return a test business."""
    import random
    identifier = f'BC{random.randint(1000000, 9999999)}'
    return create_business(identifier, legal_type='BEN')


@pytest.fixture
def filing_rec(session, business):
    """Return a test filing record associated with the business."""
    effective_dt = datetime(2023, 6, 15, 12, 0, 0, tzinfo=timezone.utc)
    filing = create_filing(business_id=business.id, filing_date=effective_dt)
    filing.effective_date = effective_dt
    filing.save()
    return filing


def _create_filing_meta(app_date=None) -> FilingMeta:
    """Return a FilingMeta instance configured for correction."""
    meta = FilingMeta(application_date=app_date or datetime(2023, 7, 1, tzinfo=timezone.utc))
    meta.correction = {}
    return meta


def test_correct_corp_data_relationships_create_director(app, session, business, filing_rec):
    """Test creating a new director via correction relationships."""
    filing_meta = _create_filing_meta()
    correction_filing = {
        'correction': {
            'relationships': [
                {
                    'entity': {'givenName': 'Alice', 'familyName': 'Wonderland'},
                    'deliveryAddress': copy.deepcopy(DELIVERY_ADDRESS),
                    'mailingAddress': copy.deepcopy(MAILING_ADDRESS),
                    'roles': [{'roleType': 'Director'}]
                }
            ]
        }
    }

    correct_corp_data(business, filing_rec, correction_filing, filing_meta)
    session.commit()

    roles = business.party_roles.all()
    assert len(roles) == 1
    assert roles[0].role == PartyRole.RoleTypes.DIRECTOR.value
    assert roles[0].party.first_name == 'ALICE'
    assert roles[0].party.last_name == 'WONDERLAND'
    assert roles[0].cessation_date is None

    # NOA flag should be True because a director changed
    assert filing_meta.correction.get('hasNoa') is True
    # lear_only should NOT be True because director changes are supported in colin
    assert filing_rec.lear_only is not True


def test_correct_corp_data_relationships_create_liquidator_receiver(app, session, business, filing_rec):
    """Test creating liquidator/receiver via correction relationships sets lear_only and hasNoa=False."""
    filing_meta = _create_filing_meta()
    correction_filing = {
        'correction': {
            'relationships': [
                {
                    'entity': {'businessName': 'Liquidators Inc.'},
                    'deliveryAddress': copy.deepcopy(DELIVERY_ADDRESS),
                    'roles': [{'roleType': 'Liquidator'}]
                },
                {
                    'entity': {'givenName': 'Bob', 'familyName': 'Receiver'},
                    'deliveryAddress': copy.deepcopy(DELIVERY_ADDRESS),
                    'roles': [{'roleType': 'Receiver'}]
                }
            ]
        }
    }

    correct_corp_data(business, filing_rec, correction_filing, filing_meta)
    session.commit()

    roles = business.party_roles.all()
    assert len(roles) == 2
    role_names = {r.role for r in roles}
    assert role_names == {PartyRole.RoleTypes.LIQUIDATOR.value, PartyRole.RoleTypes.RECEIVER.value}

    # NOA flag should remain False because no director changed
    assert filing_meta.correction.get('hasNoa') is False
    # lear_only should be set to True because only liquidators and receivers were changed
    assert filing_rec.lear_only is True


def test_correct_corp_data_relationships_cease_roles(app, session, business, filing_rec):
    """Test ceasing roles via correction: only director, liquidator, and receiver are allowed to cease."""
    app_date = datetime(2023, 7, 15, 10, 0, 0, tzinfo=timezone.utc)
    filing_meta = _create_filing_meta(app_date=app_date)

    # Setup active director, liquidator, receiver, and CEO
    dir_party = Party(first_name='DIR', last_name='ONE')
    dir_party.save()
    dir_role = PartyRole(role=PartyRole.RoleTypes.DIRECTOR.value, party_id=dir_party.id, business_id=business.id)
    dir_role.save()

    liq_party = Party(first_name='LIQ', last_name='ONE')
    liq_party.save()
    liq_role = PartyRole(role=PartyRole.RoleTypes.LIQUIDATOR.value, party_id=liq_party.id, business_id=business.id)
    liq_role.save()

    rec_party = Party(first_name='REC', last_name='ONE')
    rec_party.save()
    rec_role = PartyRole(role=PartyRole.RoleTypes.RECEIVER.value, party_id=rec_party.id, business_id=business.id)
    rec_role.save()

    ceo_party = Party(first_name='CEO', last_name='ONE')
    ceo_party.save()
    ceo_role = PartyRole(role=PartyRole.RoleTypes.CEO.value, party_id=ceo_party.id, business_id=business.id)
    ceo_role.save()

    session.commit()

    correction_filing = {
        'correction': {
            'relationships': [
                {
                    'entity': {'identifier': str(dir_party.id)},
                    'roles': [{'roleType': 'Director', 'cessationDate': '2023-07-15'}]
                },
                {
                    'entity': {'identifier': str(liq_party.id)},
                    'roles': [{'roleType': 'Liquidator', 'cessationDate': '2023-07-15'}]
                },
                {
                    'entity': {'identifier': str(rec_party.id)},
                    'roles': [{'roleType': 'Receiver', 'cessationDate': '2023-07-15'}]
                },
                {
                    'entity': {'identifier': str(ceo_party.id)},
                    'roles': [{'roleType': 'CEO', 'cessationDate': '2023-07-15'}]
                }
            ]
        }
    }

    correct_corp_data(business, filing_rec, correction_filing, filing_meta)
    session.commit()

    # Liquidator cessation date is updated/corrected to payload's cessationDate via update_relationships_cessation_date
    assert PartyRole.find_by_internal_id(liq_role.id).cessation_date.date().isoformat() == '2023-07-15'
    # Receiver is ceased with application_date (not in update_relationships_cessation_date allowed_roles)
    assert PartyRole.find_by_internal_id(rec_role.id).cessation_date == app_date

    # Director cessation date is updated/corrected to the payload's cessationDate
    assert PartyRole.find_by_internal_id(dir_role.id).cessation_date.date().isoformat() == '2023-07-15'

    # CEO role should NOT be ceased (not in allowed cease roles in correction)
    assert PartyRole.find_by_internal_id(ceo_role.id).cessation_date is None

    # NOA flag is True because director was in the relationships
    assert filing_meta.correction.get('hasNoa') is True


def test_correct_corp_data_relationships_update_appointment_date(app, session, business, filing_rec):
    """Test updating appointment date: only director role is updated."""
    filing_meta = _create_filing_meta()

    original_appt = datetime(2020, 1, 1, tzinfo=timezone.utc)
    new_appt = datetime(2018, 5, 20, tzinfo=timezone.utc)

    dir_party = Party(first_name='DIR', last_name='TWO')
    dir_party.save()
    dir_role = PartyRole(
        role=PartyRole.RoleTypes.DIRECTOR.value,
        party_id=dir_party.id,
        business_id=business.id,
        appointment_date=original_appt
    )
    dir_role.save()

    rec_party = Party(first_name='REC', last_name='TWO')
    rec_party.save()
    rec_role = PartyRole(
        role=PartyRole.RoleTypes.RECEIVER.value,
        party_id=rec_party.id,
        business_id=business.id,
        appointment_date=original_appt
    )
    rec_role.save()

    session.commit()

    correction_filing = {
        'correction': {
            'relationships': [
                {
                    'entity': {'identifier': str(dir_party.id)},
                    'roles': [{'roleType': 'Director', 'appointmentDate': new_appt}]
                },
                {
                    'entity': {'identifier': str(rec_party.id)},
                    'roles': [{'roleType': 'Receiver', 'appointmentDate': new_appt}]
                }
            ]
        }
    }

    correct_corp_data(business, filing_rec, correction_filing, filing_meta)
    session.commit()

    # Director appointment date is updated
    assert PartyRole.find_by_internal_id(dir_role.id).appointment_date == new_appt
    # Receiver appointment date is NOT updated (only DIRECTOR and LIQUIDATOR allowed)
    assert PartyRole.find_by_internal_id(rec_role.id).appointment_date == original_appt


def test_correct_corp_data_relationships_update_liquidator_dates(app, session, business, filing_rec):
    """Test updating appointment and cessation dates on an existing liquidator role via correction."""
    filing_meta = _create_filing_meta()

    original_appt = datetime(2020, 1, 1, tzinfo=timezone.utc)
    original_cease = datetime(2022, 1, 1, tzinfo=timezone.utc)
    new_appt = datetime(2019, 5, 10, tzinfo=timezone.utc)
    new_cease = datetime(2022, 8, 15, tzinfo=timezone.utc)

    liq_party = Party(first_name='LIQ', last_name='CORRECTED')
    liq_party.save()
    liq_role = PartyRole(
        role=PartyRole.RoleTypes.LIQUIDATOR.value,
        party_id=liq_party.id,
        business_id=business.id,
        appointment_date=original_appt,
        cessation_date=original_cease,
    )
    liq_role.save()
    session.commit()

    correction_filing = {
        'correction': {
            'relationships': [
                {
                    'entity': {'identifier': str(liq_party.id)},
                    'roles': [
                        {
                            'roleType': 'Liquidator',
                            'appointmentDate': new_appt,
                            'cessationDate': new_cease,
                        }
                    ]
                }
            ]
        }
    }

    correct_corp_data(business, filing_rec, correction_filing, filing_meta)
    session.commit()

    updated = PartyRole.find_by_internal_id(liq_role.id)
    assert updated.appointment_date == new_appt
    assert updated.cessation_date == new_cease


def test_correct_corp_data_relationships_update_cessation_date(app, session, business, filing_rec):
    """Test updating cessation date on an existing director role."""
    filing_meta = _create_filing_meta()

    original_cease = datetime(2022, 1, 1, tzinfo=timezone.utc)
    new_cease = datetime(2022, 6, 30, tzinfo=timezone.utc)

    dir_party = Party(first_name='DIR', last_name='THREE')
    dir_party.save()
    dir_role = PartyRole(
        role=PartyRole.RoleTypes.DIRECTOR.value,
        party_id=dir_party.id,
        business_id=business.id,
        appointment_date=datetime(2020, 1, 1, tzinfo=timezone.utc),
        cessation_date=original_cease
    )
    dir_role.save()
    session.commit()

    correction_filing = {
        'correction': {
            'relationships': [
                {
                    'entity': {'identifier': str(dir_party.id)},
                    'roles': [{'roleType': 'Director', 'cessationDate': new_cease}]
                }
            ]
        }
    }

    correct_corp_data(business, filing_rec, correction_filing, filing_meta)
    session.commit()

    assert PartyRole.find_by_internal_id(dir_role.id).cessation_date == new_cease


def test_correct_corp_data_relationships_update_addresses_and_entity_info(app, session, business, filing_rec):
    """Test updating address and personal information for an existing party relationship."""
    filing_meta = _create_filing_meta()

    party = Party(first_name='OLDGIVEN', last_name='OLDLAST')
    party.delivery_address = create_address(DELIVERY_ADDRESS, Address.DELIVERY)
    party.save()
    role = PartyRole(role=PartyRole.RoleTypes.DIRECTOR.value, party_id=party.id, business_id=business.id)
    role.save()
    session.commit()

    updated_delivery = copy.deepcopy(DELIVERY_ADDRESS)
    updated_delivery['streetAddress'] = '789 Corrected Blvd'

    correction_filing = {
        'correction': {
            'relationships': [
                {
                    'entity': {
                        'identifier': str(party.id),
                        'givenName': 'NewGiven',
                        'familyName': 'NewLast',
                        'email': 'new.email@example.com'
                    },
                    'deliveryAddress': updated_delivery
                }
            ]
        }
    }

    correct_corp_data(business, filing_rec, correction_filing, filing_meta)
    session.commit()

    updated_party = Party.find_by_id(party.id)
    assert updated_party.first_name == 'NEWGIVEN'
    assert updated_party.last_name == 'NEWLAST'
    assert updated_party.email == 'NEW.EMAIL@EXAMPLE.COM'
    assert updated_party.delivery_address.street == '789 Corrected Blvd'


def test_correct_corp_data_relationships_lear_only_not_set_if_other_changes(app, session, business, filing_rec):
    """Test lear_only is False if liquidator/receiver relationships coexist with other changes like offices."""
    filing_meta = _create_filing_meta()
    correction_filing = {
        'correction': {
            'relationships': [
                {
                    'entity': {'businessName': 'Liquidators Inc.'},
                    'roles': [{'roleType': 'Liquidator'}]
                }
            ],
            'offices': {
                'registeredOffice': {
                    'deliveryAddress': copy.deepcopy(DELIVERY_ADDRESS),
                    'mailingAddress': copy.deepcopy(MAILING_ADDRESS)
                }
            }
        }
    }

    correct_corp_data(business, filing_rec, correction_filing, filing_meta)
    session.commit()

    # Even though relationships only had Liquidator, offices was also present, so lear_only must not be True
    assert filing_rec.lear_only is not True


def test_correct_corp_data_relationships_missing_or_empty(app, session, business, filing_rec):
    """Test correction filing when relationships key is absent or empty list."""
    # Case 1: missing relationships
    filing_meta1 = _create_filing_meta()
    correct_corp_data(business, filing_rec, {'correction': {}}, filing_meta1)
    session.commit()
    assert filing_meta1.correction.get('hasNoa') is False
    assert filing_rec.lear_only is not True

    # Case 2: empty relationships list
    filing_meta2 = _create_filing_meta()
    correct_corp_data(business, filing_rec, {'correction': {'relationships': []}}, filing_meta2)
    session.commit()
    assert filing_meta2.correction.get('hasNoa') is False
    assert filing_rec.lear_only is not True


def test_correct_corp_data_relationships_update_liquidator_meta(app, session, business, filing_rec):
    """Test updating liquidator meta property via correction relationships."""
    filing_meta = _create_filing_meta()

    party = Party(first_name='LIQ', last_name='ONE')
    party.save()
    liq_role = PartyRole(
        role=PartyRole.RoleTypes.LIQUIDATOR.value,
        party_id=party.id,
        business_id=business.id,
        appointment_date=datetime(2021, 1, 1, tzinfo=timezone.utc),
        meta={'appointmentMethod': 'company'}
    )
    liq_role.save()
    session.commit()

    correction_filing = {
        'correction': {
            'relationships': [
                {
                    'entity': {'identifier': str(party.id)},
                    'roles': [
                        {
                            'roleType': 'Liquidator',
                            'meta': {
                                'appointmentMethod': 'court',
                                'courtOrderNumber': '9988776',
                                'extraField': 'notAllowed'
                            }
                        }
                    ]
                }
            ]
        }
    }

    correct_corp_data(business, filing_rec, correction_filing, filing_meta)
    session.commit()

    updated = PartyRole.find_by_internal_id(liq_role.id)
    assert updated.meta == {
        'appointmentMethod': 'court',
        'courtOrderNumber': '9988776'
    }
    assert 'extraField' not in updated.meta


def test_correct_corp_data_relationships_create_liquidator_with_meta(app, session, business, filing_rec):
    """Test creating a new liquidator with meta via correction relationships."""
    filing_meta = _create_filing_meta()

    correction_filing = {
        'correction': {
            'relationships': [
                {
                    'entity': {'businessName': 'Court Appointed Liquidators Inc.'},
                    'deliveryAddress': copy.deepcopy(DELIVERY_ADDRESS),
                    'roles': [
                        {
                            'roleType': 'Liquidator',
                            'meta': {
                                'appointmentMethod': 'court',
                                'courtOrderNumber': '1234567',
                                'unwanted': 'data'
                            }
                        }
                    ]
                }
            ]
        }
    }

    correct_corp_data(business, filing_rec, correction_filing, filing_meta)
    session.commit()

    roles = business.party_roles.all()
    liquidator = next(r for r in roles if r.role == PartyRole.RoleTypes.LIQUIDATOR.value)
    assert liquidator.meta == {
        'appointmentMethod': 'court',
        'courtOrderNumber': '1234567'
    }
    assert 'unwanted' not in liquidator.meta


def test_correct_corp_data_relationships_clear_liquidator_meta(app, session, business, filing_rec):
    """Test clearing existing liquidator meta by submitting meta=None in correction."""
    filing_meta = _create_filing_meta()

    party = Party(first_name='LIQ', last_name='TWO')
    party.save()
    liq_role = PartyRole(
        role=PartyRole.RoleTypes.LIQUIDATOR.value,
        party_id=party.id,
        business_id=business.id,
        appointment_date=datetime(2021, 1, 1, tzinfo=timezone.utc),
        meta={'appointmentMethod': 'court', 'courtOrderNumber': '55555'}
    )
    liq_role.save()
    session.commit()

    correction_filing = {
        'correction': {
            'relationships': [
                {
                    'entity': {'identifier': str(party.id)},
                    'roles': [
                        {
                            'roleType': 'Liquidator',
                            'meta': None
                        }
                    ]
                }
            ]
        }
    }

    correct_corp_data(business, filing_rec, correction_filing, filing_meta)
    session.commit()

    updated = PartyRole.find_by_internal_id(liq_role.id)
    assert updated.meta is None


def test_correct_corp_data_relationships_director_meta_ignored(app, session, business, filing_rec):
    """Test that submitting meta for a director in correction is safely ignored and not saved."""
    filing_meta = _create_filing_meta()

    party = Party(first_name='DIR', last_name='FOUR')
    party.save()
    dir_role = PartyRole(
        role=PartyRole.RoleTypes.DIRECTOR.value,
        party_id=party.id,
        business_id=business.id,
        appointment_date=datetime(2021, 1, 1, tzinfo=timezone.utc),
    )
    dir_role.save()
    session.commit()

    correction_filing = {
        'correction': {
            'relationships': [
                {
                    'entity': {'identifier': str(party.id)},
                    'roles': [
                        {
                            'roleType': 'Director',
                            'meta': {
                                'appointmentMethod': 'court',
                                'courtOrderNumber': '12345'
                            }
                        }
                    ]
                }
            ]
        }
    }

    correct_corp_data(business, filing_rec, correction_filing, filing_meta)
    session.commit()

    updated = PartyRole.find_by_internal_id(dir_role.id)
    assert updated.meta is None


def test_correct_corp_data_applies_every_section_when_an_earlier_one_changed(app, session, business, filing_rec):
    """Test name, offices and shares all apply in one correction (no short-circuit on has_noa)."""
    create_share_class(business, no_of_shares=1, no_of_series_in_each_share=1)
    business.save()
    address = business.offices[0].addresses[0]
    share_class = business.share_classes[0]
    filing_meta = _create_filing_meta()
    correction_filing = {
        'correction': {
            'nameRequest': {'legalName': 'CORRECTED NAME LTD.'},
            'offices': {
                'registeredOffice': {
                    'deliveryAddress': {**copy.deepcopy(DELIVERY_ADDRESS), 'id': address.id},
                    'mailingAddress': copy.deepcopy(MAILING_ADDRESS)
                }
            },
            'shareStructure': {
                'shareClasses': [{
                    'id': share_class.id,
                    'name': 'Corrected Shares',
                    'priority': 1,
                    'hasMaximumShares': True,
                    'maxNumberOfShares': 777,
                    'hasRightsOrRestrictions': False,
                    'hasParValue': True,
                    'parValue': 10,
                    'currency': 'CAD',
                    'currencyAdditional': None,
                    'series': []
                }],
                'resolutionDates': []
            }
        }
    }

    correct_corp_data(business, filing_rec, correction_filing, filing_meta)
    session.commit()

    assert business.legal_name == 'CORRECTED NAME LTD.'
    assert Address.find_by_id(address.id).street == DELIVERY_ADDRESS['streetAddress']
    assert ShareClass.find_by_share_class_id(share_class.id).name == 'Corrected Shares'
    assert filing_meta.correction['hasNoa'] is True


def test_correct_corp_data_parties_applies_every_party_after_the_first_director(app, session, business, filing_rec):
    """Test every legacy `parties` row is created when an earlier row already flagged a director change."""
    filing_meta = _create_filing_meta()

    def _director(first, last):
        return {
            'officer': {'firstName': first, 'lastName': last, 'partyType': 'person'},
            'deliveryAddress': copy.deepcopy(DELIVERY_ADDRESS),
            'mailingAddress': copy.deepcopy(MAILING_ADDRESS),
            'roles': [{'roleType': 'Director', 'appointmentDate': '2023-07-01'}]
        }

    correction_filing = {'correction': {'parties': [_director('Jane', 'Smith'), _director('Bob', 'Lee')]}}

    correct_corp_data(business, filing_rec, correction_filing, filing_meta)
    session.commit()

    directors = PartyRole.get_parties_by_role(business.id, PartyRole.RoleTypes.DIRECTOR.value)
    assert sorted(role.party.last_name for role in directors) == ['LEE', 'SMITH']
    assert filing_meta.correction['hasNoa'] is True


def _existing_director(business) -> Party:
    party = Party(first_name='CAROL', last_name='PILBASIAN')
    party.save()
    PartyRole(
        role=PartyRole.RoleTypes.DIRECTOR.value,
        appointment_date=datetime(2020, 1, 1, tzinfo=timezone.utc),
        party_id=party.id,
        business_id=business.id
    ).save()
    return party


def _director_correction(party_id) -> dict:
    return {'correction': {'parties': [{
        'officer': {'id': party_id, 'firstName': 'Carole', 'lastName': 'Pilbasian', 'partyType': 'person'},
        'deliveryAddress': copy.deepcopy(DELIVERY_ADDRESS),
        'mailingAddress': copy.deepcopy(MAILING_ADDRESS),
        'roles': [{'roleType': 'Director', 'appointmentDate': '2023-07-01'}]
    }]}}


@pytest.mark.parametrize('to_json_id', [int, str])
def test_correct_corp_data_parties_id_int_or_string_updates_party(app, session, business, filing_rec, to_json_id):
    """Test a legacy `parties` row with an int or numeric string id updates the existing party."""
    party = _existing_director(business)

    correct_corp_data(business, filing_rec, _director_correction(to_json_id(party.id)), _create_filing_meta())
    session.commit()

    directors = PartyRole.get_parties_by_role(business.id, PartyRole.RoleTypes.DIRECTOR.value)
    assert len(directors) == 1
    assert directors[0].party_id == party.id
    assert directors[0].cessation_date is None
    assert directors[0].party.first_name == 'CAROLE'


def test_correct_corp_data_parties_guid_id_creates_party(app, session, business, filing_rec):
    """Test a legacy `parties` row with a UI GUID id is handled as if no id was provided."""
    party = _existing_director(business)

    correction_filing = _director_correction('9f1c2b7e-3d4a-4c5b-8e6f-0a1b2c3d4e5f')
    correct_corp_data(business, filing_rec, correction_filing, _create_filing_meta())
    session.commit()

    directors = PartyRole.get_parties_by_role(business.id, PartyRole.RoleTypes.DIRECTOR.value)
    assert len(directors) == 2
    active = [role for role in directors if role.cessation_date is None]
    assert len(active) == 1
    assert active[0].party_id != party.id
    assert active[0].party.first_name == 'CAROLE'


def test_correct_corp_data_relationships_create_incorporator(app, session, business, filing_rec):
    """Test creating person and org Incorporators attaches them to original_filing with business founding_date."""
    founding_dt = datetime(2020, 1, 1, 18, 0, 0, tzinfo=timezone.utc)
    business.founding_date = founding_dt
    business.save()

    ia_filing = create_filing(business_id=business.id, filing_date=founding_dt)
    ia_filing._filing_type = 'incorporationApplication'
    ia_filing.save()

    filing_rec._filing_type = 'correction'
    filing_rec.save()

    filing_meta = _create_filing_meta()
    correction_filing = {
        'correction': {
            'correctedFilingId': ia_filing.id,
            'correctedFilingType': 'incorporationApplication',
            'relationships': [
                {
                    'entity': {'givenName': 'Alice', 'familyName': 'Incorp'},
                    'deliveryAddress': copy.deepcopy(DELIVERY_ADDRESS),
                    'mailingAddress': copy.deepcopy(MAILING_ADDRESS),
                    'roles': [{'roleType': 'Incorporator'}],
                },
                {
                    'entity': {'businessName': 'Acme Corp'},
                    'deliveryAddress': copy.deepcopy(DELIVERY_ADDRESS),
                    'mailingAddress': copy.deepcopy(MAILING_ADDRESS),
                    'roles': [{'roleType': 'Incorporator'}],
                },
            ],
        }
    }

    correct_corp_data(business, filing_rec, correction_filing, filing_meta)
    session.commit()

    ia_roles = ia_filing.filing_party_roles.all()
    assert len(ia_roles) == 2
    assert all(r.role == PartyRole.RoleTypes.INCORPORATOR.value for r in ia_roles)
    assert all(r.business_id is None for r in ia_roles)
    assert all(r.filing_id == ia_filing.id for r in ia_roles)
    assert all(r.appointment_date.date() == founding_dt.date() for r in ia_roles)
    assert filing_rec.filing_party_roles.all() == []
    assert filing_meta.correction.get('hasNoa') is False
    assert filing_rec.lear_only is True


def test_correct_corp_data_relationships_edit_lear_and_migrated_incorporator(app, session, business, filing_rec):
    """Test editing LEAR (filing-scoped) and migrated (business-scoped) Incorporators while excluding Completing Party."""
    founding_dt = datetime(2020, 1, 1, 18, 0, 0, tzinfo=timezone.utc)
    business.founding_date = founding_dt
    business.save()

    ia_filing = create_filing(business_id=business.id, filing_date=founding_dt)
    ia_filing._filing_type = 'incorporationApplication'
    ia_filing.save()

    filing_rec._filing_type = 'correction'
    filing_rec.save()

    # LEAR filing-scoped incorporator (business_id=None, filing_id=ia_filing.id)
    lear_party = Party(
        first_name='OLD',
        last_name='LEAR',
        party_type=Party.PartyTypes.PERSON.value,
        delivery_address=create_address(DELIVERY_ADDRESS, Address.DELIVERY),
        mailing_address=create_address(MAILING_ADDRESS, Address.MAILING),
    )
    lear_party.save()
    lear_role = PartyRole(
        role=PartyRole.RoleTypes.INCORPORATOR.value,
        appointment_date=founding_dt,
        party_id=lear_party.id,
    )
    ia_filing.filing_party_roles.append(lear_role)

    # Completing Party on IA filing (must remain excluded from edits)
    comp_party = Party(first_name='COMP', last_name='PARTY', party_type=Party.PartyTypes.PERSON.value)
    comp_party.save()
    ia_filing.filing_party_roles.append(PartyRole(
        role=PartyRole.RoleTypes.COMPLETING_PARTY.value,
        appointment_date=founding_dt,
        party_id=comp_party.id,
    ))

    # Migrated business-scoped incorporator (business_id=business.id)
    mig_party = Party(
        organization_name='OLD ORG',
        party_type=Party.PartyTypes.ORGANIZATION.value,
        delivery_address=create_address(DELIVERY_ADDRESS, Address.DELIVERY),
        mailing_address=create_address(MAILING_ADDRESS, Address.MAILING),
    )
    mig_party.save()
    business.party_roles.append(PartyRole(
        role=PartyRole.RoleTypes.INCORPORATOR.value,
        appointment_date=founding_dt,
        party_id=mig_party.id,
    ))
    ia_filing.save()
    business.save()

    updated_mailing = {**MAILING_ADDRESS, 'streetAddress': '999 Updated Ave'}
    correction_filing = {
        'correction': {
            'correctedFilingId': ia_filing.id,
            'correctedFilingType': 'incorporationApplication',
            'relationships': [
                {
                    'entity': {'identifier': str(lear_party.id), 'givenName': 'New', 'familyName': 'Lear'},
                    'mailingAddress': updated_mailing,
                    'roles': [{'roleType': 'Incorporator', 'appointmentDate': '2025-01-01', 'cessationDate': '2025-02-01'}],
                },
                {
                    'entity': {'identifier': str(mig_party.id), 'businessName': 'New Org'},
                    'mailingAddress': updated_mailing,
                    'roles': [{'roleType': 'Incorporator'}],
                },
                {
                    'entity': {'identifier': str(comp_party.id), 'givenName': 'Hacked', 'familyName': 'Party'},
                    'roles': [{'roleType': 'Completing Party'}],
                },
            ],
        }
    }

    filing_meta = _create_filing_meta()
    correct_corp_data(business, filing_rec, correction_filing, filing_meta)
    session.commit()

    assert Party.find_by_id(lear_party.id).first_name == 'NEW'
    assert Party.find_by_id(lear_party.id).mailing_address.street == '999 Updated Ave'
    assert lear_role.appointment_date.date() == founding_dt.date()
    assert lear_role.cessation_date is None

    assert Party.find_by_id(mig_party.id).organization_name == 'NEW ORG'
    assert Party.find_by_id(mig_party.id).mailing_address.street == '999 Updated Ave'

    # Completing Party on original IA was NOT modified
    assert Party.find_by_id(comp_party.id).first_name == 'COMP'


def test_correct_corp_data_relationships_shared_director_and_incorporator(app, session, business, filing_rec):
    """Test editing/adding Incorporator on an active Director party triggers hasNoa, keeps COLIN sync, and is idempotent."""
    founding_dt = datetime(2020, 1, 1, 18, 0, 0, tzinfo=timezone.utc)
    business.founding_date = founding_dt
    business.save()

    ia_filing = create_filing(business_id=business.id, filing_date=founding_dt)
    ia_filing._filing_type = 'incorporationApplication'
    ia_filing.save()

    filing_rec._filing_type = 'correction'
    filing_rec.save()

    party = _existing_director(business)
    correction_filing = {
        'correction': {
            'correctedFilingId': ia_filing.id,
            'correctedFilingType': 'incorporationApplication',
            'relationships': [
                {
                    'entity': {'identifier': str(party.id), 'givenName': 'Updated', 'familyName': 'Director'},
                    'mailingAddress': {**MAILING_ADDRESS, 'streetAddress': '777 Dual St'},
                    'roles': [{'roleType': 'Incorporator'}],
                }
            ],
        }
    }

    filing_meta = _create_filing_meta()
    correct_corp_data(business, filing_rec, correction_filing, filing_meta)
    session.commit()

    # Re-run to verify idempotency (no duplicate Incorporator role created)
    correct_corp_data(business, filing_rec, correction_filing, _create_filing_meta())
    session.commit()

    assert Party.find_by_id(party.id).first_name == 'UPDATED'
    ia_roles = [r for r in ia_filing.filing_party_roles.all() if r.party_id == party.id]
    assert len(ia_roles) == 1
    assert ia_roles[0].role == PartyRole.RoleTypes.INCORPORATOR.value
    assert ia_roles[0].appointment_date.date() == founding_dt.date()

    # Because party also holds an active Director role in DB, NOA and COLIN sync are preserved
    assert filing_meta.correction.get('hasNoa') is True
    assert filing_rec.lear_only is not True


def test_correct_corp_data_relationships_skips_incorporator_for_non_ia_and_no_orphan_party(
    app, session, business, filing_rec
):
    """Test Incorporator creation is skipped with no orphaned Party when correctedFilingType is not IA."""
    founding_dt = datetime(2020, 1, 1, 18, 0, 0, tzinfo=timezone.utc)
    business.founding_date = founding_dt
    business.save()

    cod_filing = create_filing(business_id=business.id, filing_date=founding_dt)
    cod_filing._filing_type = 'changeOfDirectors'
    cod_filing.save()

    filing_rec._filing_type = 'correction'
    filing_rec.save()

    party_count_before = session.query(Party).count()
    correction_filing = {
        'correction': {
            'correctedFilingId': cod_filing.id,
            'correctedFilingType': 'changeOfDirectors',
            'relationships': [
                {
                    'entity': {'givenName': 'Orphan', 'familyName': 'Check'},
                    'deliveryAddress': copy.deepcopy(DELIVERY_ADDRESS),
                    'mailingAddress': copy.deepcopy(MAILING_ADDRESS),
                    'roles': [{'roleType': 'Incorporator'}],
                }
            ],
        }
    }

    correct_corp_data(business, filing_rec, correction_filing, _create_filing_meta())
    session.commit()

    assert session.query(Party).count() == party_count_before
    assert cod_filing.filing_party_roles.all() == []
    assert filing_rec.filing_party_roles.all() == []


def test_correct_corp_data_relationships_ceased_director_incorporator_no_noa(app, session, business, filing_rec):
    """Test editing an Incorporator whose Director role is ceased does not trigger NOA or block lear_only."""
    founding_dt = datetime(2020, 1, 1, 18, 0, 0, tzinfo=timezone.utc)
    business.founding_date = founding_dt
    business.save()

    ia_filing = create_filing(business_id=business.id, filing_date=founding_dt)
    ia_filing._filing_type = 'incorporationApplication'
    ia_filing.save()

    filing_rec._filing_type = 'correction'
    filing_rec.save()

    party = Party(first_name='CEASED', last_name='DIR', party_type=Party.PartyTypes.PERSON.value)
    party.save()
    business.party_roles.append(PartyRole(
        role=PartyRole.RoleTypes.DIRECTOR.value,
        appointment_date=founding_dt,
        cessation_date=datetime(2021, 1, 1, 18, 0, 0, tzinfo=timezone.utc),
        party_id=party.id,
    ))
    ia_filing.filing_party_roles.append(PartyRole(
        role=PartyRole.RoleTypes.INCORPORATOR.value,
        appointment_date=founding_dt,
        party_id=party.id,
    ))
    business.save()
    ia_filing.save()

    filing_meta = _create_filing_meta()
    correction_filing = {
        'correction': {
            'correctedFilingId': ia_filing.id,
            'correctedFilingType': 'incorporationApplication',
            'relationships': [
                {
                    'entity': {'identifier': str(party.id), 'givenName': 'Updated', 'familyName': 'Dir'},
                    'mailingAddress': copy.deepcopy(MAILING_ADDRESS),
                    'roles': [{'roleType': 'Incorporator'}],
                }
            ],
        }
    }

    correct_corp_data(business, filing_rec, correction_filing, filing_meta)
    session.commit()

    assert Party.find_by_id(party.id).first_name == 'UPDATED'
    assert filing_meta.correction.get('hasNoa') is False
    assert filing_rec.lear_only is True
