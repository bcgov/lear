# Copyright © 2025 Province of British Columbia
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
"""Manages the parties and party role filing processing using the relationships schema."""
from __future__ import annotations

import datetime
from typing import TYPE_CHECKING

from business_model.models import Address, Business, Filing, Party, PartyRole, db

from business_filer.filing_processors.filing_components import create_address, update_address

if TYPE_CHECKING:
    from business_model.models.types.party_class_type import PartyClassType

RELATIONSHIP_ROLE_CONVERTER = {
    "custodian": PartyRole.RoleTypes.CUSTODIAN.value,
    "completing party": PartyRole.RoleTypes.COMPLETING_PARTY.value,
    "director": PartyRole.RoleTypes.DIRECTOR.value,
    "incorporator": PartyRole.RoleTypes.INCORPORATOR.value,
    "liquidator": PartyRole.RoleTypes.LIQUIDATOR.value,
    "proprietor": PartyRole.RoleTypes.PROPRIETOR.value,
    "partner": PartyRole.RoleTypes.PARTNER.value,
    "applicant": PartyRole.RoleTypes.APPLICANT.value,
    "receiver": PartyRole.RoleTypes.RECEIVER.value,
    # below is for role class officer
    "ceo": PartyRole.RoleTypes.CEO.value,
    "cfo": PartyRole.RoleTypes.CFO.value,
    "president": PartyRole.RoleTypes.PRESIDENT.value,
    "vice president": PartyRole.RoleTypes.VICE_PRESIDENT.value,
    "chair": PartyRole.RoleTypes.CHAIR.value,
    "treasurer": PartyRole.RoleTypes.TREASURER.value,
    "secretary": PartyRole.RoleTypes.SECRETARY.value,
    "assistant secretary": PartyRole.RoleTypes.ASSISTANT_SECRETARY.value,
    "other": PartyRole.RoleTypes.OTHER.value,
}

# Configurable mapping of role types to allowed meta property keys
ALLOWED_ROLE_META_PROPERTIES = {
    PartyRole.RoleTypes.LIQUIDATOR.value: {"appointmentMethod", "courtOrderNumber"},
}

# Roles that support rendering submitted appointment/cessation dates
ROLES_SUPPORTING_SUBMITTED_DATES = {
    PartyRole.RoleTypes.LIQUIDATOR.value,
}


def _extract_role_meta(role: str, role_info: dict) -> dict | None:
    """Extract and filter meta properties allowed for the role."""
    if not isinstance(role_info, dict):
        return None

    meta = role_info.get("meta")
    if not isinstance(meta, dict):
        return None

    allowed_properties = ALLOWED_ROLE_META_PROPERTIES.get(role)
    if not allowed_properties:
        return None

    filtered_meta = {
        key: meta[key]
        for key in allowed_properties
        if key in meta and meta[key] is not None
    }
    return filtered_meta if filtered_meta else None


def _create_party(relationship: dict):
    """Create a new party."""
    entity = relationship.get("entity", {})
    org_name = _str_to_upper(entity.get("businessName", ""))
    party_type = Party.PartyTypes.ORGANIZATION.value if org_name else Party.PartyTypes.PERSON.value
    party = Party(
        first_name=_str_to_upper(entity.get("givenName", "")),
        last_name=_str_to_upper(entity.get("familyName", "")),
        middle_initial=_str_to_upper(entity.get("middleInitial", "")),
        alternate_name=_str_to_upper(entity.get("alternateName", "")),
        organization_name=org_name,
        email=_str_to_upper(entity.get("email", "")),
        identifier=entity.get("businessIdentifier", ""),
        party_type=party_type
    )

    # add addresses to party
    if relationship.get("deliveryAddress"):
        address = create_address(relationship["deliveryAddress"], Address.DELIVERY)
        party.delivery_address = address
    if relationship.get("mailingAddress"):
        mailing_address = create_address(relationship["mailingAddress"], Address.MAILING)
        party.mailing_address = mailing_address

    db.session.add(party)
    return party


def _create_role(party: Party,
                 role_info: dict,
                 default_appointment: datetime.datetime,
                 role_class: PartyClassType | None) -> PartyRole:
    """Create a new party role and link to party."""
    role = RELATIONSHIP_ROLE_CONVERTER.get((role_info.get("roleType") or "").lower(), "")
    if role in ROLES_SUPPORTING_SUBMITTED_DATES and role_info.get("appointmentDate"):
        appointment_date = role_info.get("appointmentDate")
    else:
        appointment_date = default_appointment or role_info.get("appointmentDate")

    party_role = PartyRole(
        role=role,
        appointment_date=appointment_date,
        cessation_date=role_info.get("cessationDate"),
        party=party,
        meta=_extract_role_meta(role, role_info)
    )
    if role_class:
        party_role.party_class_type = role_class

    return party_role


def _str_to_int(str: str | None) -> int | None:
    if str:
        try:
            return int(str)
        except (ValueError, TypeError):
            return None
    return None


def _str_to_upper(str: str | None) -> str:
    if str:
        return str.strip().upper()
    return None


def _get_party_roles_for_party(
    business_id: int,
    party_id: int,
    filing_id: int | None = None,
) -> list[PartyRole]:
    """Return PartyRole rows for a party across business_id and (for Incorporators) filing_id."""
    roles = list(PartyRole.get_party_roles_by_party_id(business_id, party_id))
    if filing_id:
        existing_ids = {r.id for r in roles}
        filing_roles = PartyRole.get_party_roles_by_filing(
            filing_id,
            datetime.datetime.now(datetime.UTC).date(),
            role=PartyRole.RoleTypes.INCORPORATOR.value,
        )
        roles.extend(r for r in filing_roles if r.party_id == party_id and r.id not in existing_ids)
    return roles


def _has_creatable_roles(roles: list[dict], is_correction: bool, filing_id: int | None) -> bool:
    """Return True if at least one role in the list will be created (avoids orphaned Party rows)."""
    return any(
        not r.get("cessationDate") and not (
            is_correction
            and filing_id is None
            and RELATIONSHIP_ROLE_CONVERTER.get(r.get("roleType", "").lower(), "")
            == PartyRole.RoleTypes.INCORPORATOR.value
        )
        for r in roles
    )


def _attach_party_role(
    party_role: PartyRole,
    business: Business,
    filing: Filing,
    filing_id: int | None = None,
) -> None:
    """Attach a newly created PartyRole to the appropriate filing or business."""
    if filing.filing_type == "correction" and party_role.role == PartyRole.RoleTypes.INCORPORATOR.value:
        if filing_id is None:
            return
        party_role.appointment_date = business.founding_date
        party_role.filing_id = filing_id
        db.session.add(party_role)
        return

    if party_role.role in [
        PartyRole.RoleTypes.COMPLETING_PARTY.value,
        PartyRole.RoleTypes.INCORPORATOR.value,
        PartyRole.RoleTypes.APPLICANT.value,
    ]:
        filing.filing_party_roles.append(party_role)
    else:
        business.party_roles.append(party_role)


def create_relationships(relationships: list[dict],
                        business: Business,
                        filing: Filing,
                        role_class: PartyClassType | None = None,
                        filing_id: int | None = None) -> list | None:
    """Create new party and party roles for a business.

    Assumption: The structure has already been validated, upon submission.

    Other errors are recorded and will be managed out of band.
    Relationships with existing records will be ignored.
    """
    err = []
    is_correction = filing.filing_type == "correction"

    # Only create new records for relationships without an existing id
    if relationships:
        try:
            for relationship_info in relationships:
                roles_to_process = relationship_info.get("roles", [])
                party_id = _str_to_int(relationship_info.get("entity", {}).get("identifier"))
                if party_id:
                    party = Party.find_by_id(party_id)
                    if not party:
                        # ignore updates for unknown party id
                        continue
                else:
                    if not _has_creatable_roles(roles_to_process, is_correction, filing_id):
                        continue
                    party = _create_party(relationship_info)

                party_roles: list[PartyRole] = _get_party_roles_for_party(business.id, party.id, filing_id)
                # FUTURE: rely on api validation to check existing party is allowed to be updated instead of ignoring the update here
                if not party_roles and party_id:
                    # ignore updates
                    continue

                active_party_role_types = [party_role.role for party_role in party_roles if party_role.cessation_date is None]
                for role_info in roles_to_process:
                    role_type = RELATIONSHIP_ROLE_CONVERTER.get(role_info.get("roleType", "").lower(), "")
                    if role_type not in active_party_role_types and not role_info.get("cessationDate"):
                        party_role = _create_role(party=party,
                                                  role_info=role_info,
                                                  default_appointment=filing.effective_date,
                                                  role_class=role_class)
                        _attach_party_role(party_role, business, filing, filing_id)
        except KeyError:
            err.append(
                {"error_code": "FILER_UNABLE_TO_SAVE_PARTIES",
                 "error_message": f"Filer: unable to save new parties for :'{business.identifier}'"}
            )
    return err


def cease_relationships(
    relationships: list[dict],
    business: Business,
    allowed_roles: list[str],
    date_time: datetime.datetime | None = None,
    allow_submitted_dates: bool = False):
    """Cease the party role types for the given parties for a business.
    
    Assumption: The structure has already been validated, upon submission.
    """
    default_cessation = date_time or datetime.datetime.now(datetime.UTC)

    def get_ceased_role_info(roles: list[dict], role: str):
        return next(
            (
                ceased_role for ceased_role in roles
                if RELATIONSHIP_ROLE_CONVERTER.get(ceased_role.get("roleType", "").lower(), "") == role and
                ceased_role.get("cessationDate")
            ),
            None
        )
    
    existing_relationships = [
        relationship
        for relationship in relationships
        if relationship.get("entity", {}).get("identifier") is not None
    ]
    for relationship in existing_relationships:
        party_id = _str_to_int(relationship["entity"]["identifier"])
        party_roles: list[PartyRole] = PartyRole.get_party_roles_by_party_id(business.id, party_id)

        for party_role in party_roles:
            if (party_role.role in allowed_roles
                and (ceased_info := get_ceased_role_info(relationship.get("roles", []), party_role.role))
                and not party_role.cessation_date
            ):
                if (
                    allow_submitted_dates
                    and party_role.role in ROLES_SUPPORTING_SUBMITTED_DATES
                    and ceased_info.get("cessationDate")
                ):
                    party_role.cessation_date = ceased_info.get("cessationDate")
                else:
                    party_role.cessation_date = default_cessation


def update_relationships_appointment_date(
    relationships: list[dict],
    business: Business,
    allowed_roles: list[str]):
    """Update the appointment date for the given parties for a business.
    
    Assumption: The structure has already been validated, upon submission.
    """
    def _get_info_by_role(roles: list[dict], role: str):
        return next(
            (
                role_info for role_info in roles
                if RELATIONSHIP_ROLE_CONVERTER.get(role_info.get("roleType", "").lower(), "") == role and
                role_info.get("appointmentDate")
            ),
            None
        )
    
    existing_relationships = [
        relationship
        for relationship in relationships
        if relationship.get("entity", {}).get("identifier") is not None
    ]
    for relationship in existing_relationships:
        party_id = _str_to_int(relationship["entity"]["identifier"])
        party_roles: list[PartyRole] = PartyRole.get_party_roles_by_party_id(business.id, party_id)

        for party_role in party_roles:
            if (party_role.role in allowed_roles
                and (role_info := _get_info_by_role(relationship.get("roles", []), party_role.role))
            ):
                party_role.appointment_date = role_info.get("appointmentDate")


def update_relationships_cessation_date(
    relationships: list[dict],
    business: Business,
    allowed_roles: list[str]):
    """Update the cessation date for the given parties for a business.
    
    Assumption: The structure has already been validated, upon submission.
    """
    def _get_info_by_role(roles: list[dict], role: str):
        return next(
            (
                role_info for role_info in roles
                if RELATIONSHIP_ROLE_CONVERTER.get(role_info.get("roleType", "").lower(), "") == role and
                role_info.get("cessationDate")
            ),
            None
        )
    
    existing_relationships = [
        relationship
        for relationship in relationships
        if relationship.get("entity", {}).get("identifier") is not None
    ]
    for relationship in existing_relationships:
        party_id = _str_to_int(relationship["entity"]["identifier"])
        party_roles: list[PartyRole] = PartyRole.get_party_roles_by_party_id(business.id, party_id)

        for party_role in party_roles:
            if (party_role.role in allowed_roles
                and (role_info := _get_info_by_role(relationship.get("roles", []), party_role.role))
            ):
                party_role.cessation_date = role_info.get("cessationDate")


def update_relationships_meta(
    relationships: list[dict],
    business: Business,
    allowed_roles: list[str] | None = None
) -> None:
    """Update the meta for the given parties for a business.

    Assumption: The structure has already been validated, upon submission.
    """
    if allowed_roles is None:
        allowed_roles = list(ALLOWED_ROLE_META_PROPERTIES.keys())

    def _get_info_by_role(roles: list[dict], role: str):
        return next(
            (
                role_info for role_info in roles
                if RELATIONSHIP_ROLE_CONVERTER.get((role_info.get("roleType") or "").lower(), "") == role and
                "meta" in role_info
            ),
            None
        )

    existing_relationships = [
        relationship
        for relationship in (relationships or [])
        if (relationship.get("entity") or {}).get("identifier") is not None
    ]
    for relationship in existing_relationships:
        party_id = _str_to_int((relationship.get("entity") or {}).get("identifier"))
        if not party_id:
            continue
        party_roles: list[PartyRole] = PartyRole.get_party_roles_by_party_id(business.id, party_id)

        for party_role in party_roles:
            if (party_role.role in allowed_roles
                and party_role.role in ALLOWED_ROLE_META_PROPERTIES
                and (role_info := _get_info_by_role(relationship.get("roles", []), party_role.role))
            ):
                party_role.meta = _extract_role_meta(party_role.role, role_info)


def update_relationship_addresses(
    relationships: list[dict],
    business: Business,
    filing_id: int | None = None,
) -> None:
    """Update the relationship addresses for existing party relationships.
    
    Assumption: The structure has already been validated, upon submission.
    """
    for relationship in relationships:
        if (
            (existing_party_id := _str_to_int(relationship.get("entity", {}).get("identifier"))) and
            (party := Party.find_by_id(existing_party_id)) and
            # FUTURE: rely on api validation to check party is allowed to be updated instead of ignoring the update here
            _get_party_roles_for_party(business.id, party.id, filing_id)
        ):
            if new_delivery_address := relationship.get("deliveryAddress"):
                if party.delivery_address:
                    party.delivery_address = update_address(party.delivery_address, new_delivery_address)
                else:
                    new_address = create_address(new_delivery_address, Address.DELIVERY)
                    party.delivery_address = new_address

            if new_mailing_address := relationship.get("mailingAddress"):
                if party.mailing_address:
                    party.mailing_address = update_address(party.mailing_address, new_mailing_address)
                else:
                    new_address = create_address(new_mailing_address, Address.MAILING)
                    party.mailing_address = new_address


def update_relationship_entity_info(
    relationships: list[dict],
    business: Business,
    filing_id: int | None = None,
) -> None:
    """Update the party info for existing relationships.
    
    Assumption: The structure has already been validated, upon submission.
    """
    for relationship in relationships:
        if (
            (existing_party_id := _str_to_int(relationship.get("entity", {}).get("identifier"))) and
            (party := Party.find_by_id(existing_party_id)) and
            # FUTURE: rely on api validation to check party is allowed to be updated instead of ignoring the update here
            _get_party_roles_for_party(business.id, party.id, filing_id)
        ):
            org_name = _str_to_upper(relationship["entity"].get("businessName", ""))
            party_type = Party.PartyTypes.ORGANIZATION.value if org_name else Party.PartyTypes.PERSON.value
            party.first_name=_str_to_upper(relationship["entity"].get("givenName", ""))
            party.last_name=_str_to_upper(relationship["entity"].get("familyName", ""))
            party.middle_initial=_str_to_upper(relationship["entity"].get("middleInitial", ""))
            party.alternate_name=_str_to_upper(relationship["entity"].get("alternateName", ""))
            party.organization_name=org_name
            party.identifier=_str_to_upper(relationship["entity"].get("businessIdentifier", ""))
            party.email=_str_to_upper(relationship["entity"].get("email", ""))
            party.party_type=party_type
            