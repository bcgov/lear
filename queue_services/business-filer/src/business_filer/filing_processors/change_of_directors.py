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
"""File processing rules and actions for the change of directors."""
import copy
from datetime import UTC, date, datetime

from business_common.utils.relationship_director import relationship_to_director
from business_model.models import Business, Filing, PartyRole
from business_model.utils.legislation_datetime import LegislationDatetime
from flask import current_app

from business_filer.exceptions import QueueException
from business_filer.filing_meta import FilingMeta
from business_filer.filing_processors.filing_components import (
    create_party,
    create_role,
    update_director,
)
from business_filer.filing_processors.filing_components.relationships import _str_to_int


def _update_director_using_name(director: dict, business_id: int):
    """Update director information based on name matching."""
    if "nameChanged" in director["actions"]:
        director_name = (director["officer"].get("prevFirstName") +
                        director["officer"].get("prevMiddleInitial", "") +
                        director["officer"].get("prevLastName"))
    else:
        director_name = (director["officer"].get("firstName") +
                        director["officer"].get("middleInitial", "") +
                        director["officer"].get("lastName"))
    if not director_name:
        current_app.logger.error("Could not resolve director name from json %s.", director)
        raise QueueException(f"Could not resolve director name from json {director}.")

    for current_director in PartyRole.get_parties_by_role(business_id, PartyRole.RoleTypes.DIRECTOR.value):
        current_director_name = ((current_director.party.first_name or "") +
                                (current_director.party.middle_initial or "") +
                                current_director.party.last_name)
        if current_director_name.upper() == director_name.upper() and current_director.cessation_date is None:
            update_director(director=current_director, new_info=director)
            break    

def _effective_date_leg(application_date: date | datetime) -> date:
    """Return the filing's effective date as a legislation date; a bare date is taken as is."""
    if isinstance(application_date, datetime):
        return LegislationDatetime.as_legislation_timezone(application_date).date()
    return application_date


def _is_active_on(director_role: PartyRole, effective_date: date) -> bool:
    """Return True if the director role has not ceased on or before the given date."""
    return director_role.cessation_date is None or director_role.cessation_date.date() > effective_date


def _update_director_using_party_id(director: dict, business_id: int, effective_date: date):
    """Update director information based on party ID matching.

    The director must be active on the filing's effective date. A back-dated filing may edit a director
    ceased after that date; the existing cessation date stays as it is.
    """
    # id may arrive as an int or a numeric string
    party_id = _str_to_int(director["officer"].get("id"))
    if not party_id:
        current_app.logger.error("Could not resolve party id from json %s.", director)
        raise QueueException(f"Could not resolve party id from json {director}.")

    matched = False
    for current_director in PartyRole.get_parties_by_role(business_id, PartyRole.RoleTypes.DIRECTOR.value):
        if current_director.party_id == party_id and _is_active_on(current_director, effective_date):
            cessation_date = current_director.cessation_date
            update_director(director=current_director, new_info=director)
            if cessation_date is not None:
                current_director.cessation_date = cessation_date
            matched = True
            break

    if not matched:
        current_app.logger.error("Could not find active director with party id %s for business %s.",
                                party_id, business_id)
        raise QueueException(f"Could not find active director with party id {party_id} for business {business_id}.")

def process(business: Business, filing_rec: Filing, filing_meta: FilingMeta):  # noqa: PLR0912 
    """Render the change_of_directors onto the business model objects."""
    filing_json = copy.deepcopy(filing_rec.filing_json)
    cod = filing_json["filing"]["changeOfDirectors"]
    if relationships := cod.get("relationships"):
        directors = [relationship_to_director(relationship) for relationship in relationships]
    elif not (directors := cod.get("directors")):
        return

    business.last_cod_date = filing_meta.application_date
    effective_date = _effective_date_leg(filing_meta.application_date)
    colin_director_names = []
    new_directors = []

    for director in directors:  # pylint: disable=too-many-nested-blocks;
        # Applies to CoD filings originating from COLIN (currently COOPs only).
        # Continue using name-based matching for directors.
        if filing_rec.colin_event_ids:
            director_found = False
            director_name = ((director["officer"].get("firstName") or "") +
                             (director["officer"].get("middleInitial") or "") +
                             director["officer"].get("lastName"))
            colin_director_names.append(director_name.upper())

            for current_director in PartyRole.get_parties_by_role(business.id, PartyRole.RoleTypes.DIRECTOR.value):
                current_director_name = ((current_director.party.first_name or "") +
                                         (current_director.party.middle_initial or "")+
                                         current_director.party.last_name)
                if current_director_name.upper() == director_name.upper():
                    # Creates a new director record in Lear if a matching ceased director exists in Lear
                    # and the colin json contains the same director record with cessation date null.
                    if current_director.cessation_date is not None and director.get("cessationDate") is None:
                        director_found = False
                    else:
                        director_found = True
                        if director.get("cessationDate"):
                            director["actions"] = ["ceased"]
                        else:
                            # For force updating address always as of now.
                            director["actions"] = ["addressChanged"]
                    break
            if not director_found:
                director["actions"] = ["appointed"]

            filing_rec._filing_json = filing_json  # pylint: disable=protected-access; bypass to update filing json

        if "appointed" in director["actions"]:
            new_directors.append(director)

        # relationships items with no actions are unspecific edits; legacy items with no actions are no-ops
        elif director["actions"] or relationships:
            if filing_rec.colin_event_ids:
                # Colin path: retain name-based matching for now.
                _update_director_using_name(director=director, business_id=business.id)
            else:
                # Lear path: match by party ID instead of name
                _update_director_using_party_id(director=director, business_id=business.id,
                                                effective_date=effective_date)

    for director in new_directors:
        # add new diretor party role to the business
        party = create_party(business_id=business.id, party_info=director, create=False)
        role = {
            "roleType": "Director",
            "appointmentDate": director.get("appointmentDate"),
            "cessationDate": director.get("cessationDate")
        }
        new_director_role = create_role(party=party, role_info=role)
        business.party_roles.append(new_director_role)

    if filing_rec.colin_event_ids:
        for current_director in PartyRole.get_parties_by_role(business.id, PartyRole.RoleTypes.DIRECTOR.value):
            # get name of director in database for comparison *
            current_director_name = ((current_director.party.first_name or "") +
                                     (current_director.party.middle_initial or "") +
                                     current_director.party.last_name)
            if current_director_name.upper() not in colin_director_names and current_director.cessation_date is None:
                current_director.cessation_date = datetime.now(UTC)
