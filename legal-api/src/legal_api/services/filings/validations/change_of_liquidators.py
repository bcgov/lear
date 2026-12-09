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
"""Validation for the Change of Liquidators filing."""
from datetime import date
from http import HTTPStatus

from flask_babel import _

from business_common.utils.legislation_datetime import LegislationDatetime
from business_model.models import Business, Filing, PartyRole
from legal_api.errors import Error
from legal_api.services.filings.validations.common_validations import get_date, validate_offices, validate_relationships


def validate(business: Business, filing_json: dict, filing_id: int | None = None) -> Error | None:
    """Validate the Change of Liquidators filing."""
    filing_type = "changeOfLiquidators"
    filing_data = filing_json["filing"][filing_type]
    filing_sub_type = filing_data.get("type")

    msg = []

    msg.extend(_validate_liquidation_date(business, filing_json, filing_type, filing_sub_type))

    if filing_sub_type == "liquidationReport":
        msg.extend(_validate_liquidation_report_year(business, filing_data, filing_type, filing_id))

    if filing_data.get("relationships"):
        msg.extend(_validate_liquidator_relationships(business, filing_json, filing_type, filing_sub_type))

    offices = filing_data.get("offices")
    if filing_sub_type == "appointLiquidator" and not business.in_liquidation and not offices:
        msg.append({
            "error": _("Missing required offices ['liquidationRecordsOffice']."),
            "path": f"/filing/{filing_type}/offices"
        })
    elif offices:
        allowed = (
            ["liquidationRecordsOffice"]
            if filing_sub_type in ["intentToLiquidate", "appointLiquidator", "changeAddressLiquidator"]
            else []
        )
        msg.extend(validate_offices(filing_json, filing_type, allowed, allowed, True))

    if msg:
        return Error(HTTPStatus.BAD_REQUEST, msg)
    return None


def _validate_liquidation_report_year(
    business: Business,
    filing_data: dict,
    filing_type: str,
    filing_id: int | None,
) -> list:
    """Validate the liquidation report year is one that can be filed now."""
    lr_year = filing_data.get("liquidationReportYear")
    if lr_year is None or lr_year in business.get_outstanding_lr_years():
        return []

    # resubmitting a pending filing for the same year: its year is counted as filed by the filing itself
    if filing_id and (filing := Filing.find_by_id(filing_id)) and \
            filing.filing_json.get("filing", {}).get(filing_type, {}).get("liquidationReportYear") == lr_year:
        return []

    return [{
        "error": _("Liquidation report year is not available to file."),
        "path": f"/filing/{filing_type}/liquidationReportYear"
    }]


def _check_role_dates(
    business: Business,
    rel: dict,
    role: dict,
    role_path: str,
    filing_sub_type: str | None,
) -> list:
    """Validate required dates for a single liquidator role."""
    msg = []
    if filing_sub_type in ["appointLiquidator", "intentToLiquidate"]:
        if not role.get("appointmentDate"):
            msg.append({
                "error": _("Appointment date is required for this filing."),
                "path": f"{role_path}/appointmentDate",
            })
    elif filing_sub_type == "ceaseLiquidator":
        cessation_str = role.get("cessationDate")
        if not cessation_str:
            msg.append({
                "error": _("Cessation date is required for this filing."),
                "path": f"{role_path}/cessationDate",
            })
        elif entity_id := rel.get("entity", {}).get("identifier"):
            msg.extend(_validate_cease_not_before_appointment(business, entity_id, cessation_str, role_path))
    return msg


def _check_required_liquidator_dates(
    business: Business,
    relationships: list[dict],
    filing_type: str,
    filing_sub_type: str | None,
) -> list:
    """Check required appointment and cessation dates for liquidators."""
    msg = []
    base_path = f"/filing/{filing_type}/relationships"
    for rel_idx, rel in enumerate(relationships):
        roles = rel.get("roles", [])
        for role_idx, role in enumerate(roles):
            role_path = f"{base_path}/{rel_idx}/roles/{role_idx}"
            msg.extend(_check_role_dates(business, rel, role, role_path, filing_sub_type))
    return msg


def _validate_liquidator_relationships(
    business: Business,
    filing_json: dict,
    filing_type: str,
    filing_sub_type: str | None,
) -> list:
    """Validate relationships and role dates for changeOfLiquidators."""
    allow_new = filing_sub_type in ["appointLiquidator", "intentToLiquidate"]
    allow_edits = filing_sub_type in ["ceaseLiquidator", "changeAddressLiquidator"]

    raw_relationships = filing_json["filing"][filing_type].get("relationships", [])

    msg = _check_required_liquidator_dates(business, raw_relationships, filing_type, filing_sub_type)

    msg.extend(validate_relationships(
        business,
        filing_json,
        filing_type,
        [PartyRole.RoleTypes.LIQUIDATOR],
        allow_new,
        allow_edits,
    ))

    return msg


def _validate_cease_not_before_appointment(
    business: Business, entity_id: str, cessation_str: str, role_path: str
) -> list:
    """Validate that cessation date is not before existing appointment date."""
    msg = []
    try:
        cess_date = date.fromisoformat(str(cessation_str).strip())
    except (ValueError, TypeError):
        return msg

    try:
        party_id = int(entity_id)
    except (ValueError, TypeError):
        return msg

    roles = PartyRole.get_party_roles_by_party_id(business.id, party_id)
    liquidator_roles = [r for r in roles if r.role == PartyRole.RoleTypes.LIQUIDATOR.value and not r.cessation_date]
    for r in liquidator_roles:
        if r.appointment_date:
            appt_date = LegislationDatetime.as_legislation_timezone(r.appointment_date).date()
            if cess_date < appt_date:
                msg.append({
                    "error": _("Cessation date cannot be before appointment date."),
                    "path": f"{role_path}/cessationDate",
                })
    return msg


def _validate_liquidation_date(
    business: Business,
    filing_json: dict,
    filing_type: str = "changeOfLiquidators",
    filing_sub_type: str | None = None
) -> list:
    """Validate changeOfLiquidatorsDate for standard and correction filings."""
    msg = []
    date_path = f"/filing/{filing_type}/changeOfLiquidatorsDate"
    liquidation_date = get_date(filing_json, date_path)

    # Required for appointLiquidator when the business is not yet in liquidation
    is_correction = filing_type == "correction"
    if (
        filing_sub_type == "appointLiquidator"
        and not business.in_liquidation
        and not is_correction
        and not liquidation_date
    ):
        msg.append({
            "error": _("'changeOfLiquidatorsDate' is required when business is not yet in liquidation."),
            "path": date_path
        })
        return msg

    if liquidation_date:
        today = LegislationDatetime.datenow()
        if liquidation_date > today:
            msg.append({
                "error": _("'changeOfLiquidatorsDate' cannot be in the future."),
                "path": date_path
            })

    return msg