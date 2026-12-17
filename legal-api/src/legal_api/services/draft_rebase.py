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
"""Draft rebase service.

Reports what changed on a business between a draft filing's base transaction and the
current watermark, and classifies conflicts between those changes and the draft's edits.
Parties, name translations, share classes and court orders are matched by row id where
both sides carry one (so a rename stays one entity), falling back to natural keys because
several filer paths delete and recreate rows (every share-structure filer but correction)
and new draft rows have no id yet; the other sections match by natural keys only.
"""
from datetime import date, datetime
from typing import Final

from sqlalchemy import Date, cast, or_

from business_common.utils.legislation_datetime import LegislationDatetime
from business_model.models import Alias, Business, CourtOrder, Filing, PartyRole, Resolution, db
from business_model.models.db import Transaction
from legal_api.core.utils import diff_dict, diff_list
from legal_api.services.authz import filed_by_staff
from legal_api.services.business_details_version import VersionedBusinessDetailsService

_ADDRESS_MATCH_FIELDS: Final = ("streetAddress", "streetAddressAdditional", "addressCity", "addressRegion",
                                "addressCountry", "postalCode", "deliveryInstructions")

SNAPSHOT_SECTIONS: Final = ("parties", "offices", "shareClasses", "nameTranslations", "resolutions", "courtOrders",
                            "business")
# business-level fields a filing can change; one entity per field so a name edit and a type change diff apart
BUSINESS_FIELDS: Final = ("legalName", "legalType")

# 'identifier' is the party id in the relationships shape; id churn is not a data change
DIFF_IGNORE_KEYS: Final = ["id", "identifier", "actions", "isEditing"]


def _norm_value(value):
    """Strip strings and collapse empties so '' and a missing key compare equal."""
    if isinstance(value, str):
        value = value.strip()
    return value if value not in ("", None) else None


def _norm_number(value):
    """Coerce numbers so 1, 1.0 and '1' compare equal."""
    try:
        return float(value) if value not in ("", None) else None
    except (TypeError, ValueError):
        return _norm_value(value)


def _norm_address(address: dict | None) -> tuple | None:
    if not address:
        return None
    return tuple(_norm_value(address.get(field)) for field in _ADDRESS_MATCH_FIELDS)


def _party_officer(row: dict) -> dict:
    """Return the person/org fields of a party row in any of its payload shapes."""
    return row.get("officer") or row.get("entity") or {}


def _party_name_key(row: dict) -> str | None:
    """Return the natural key of a party row: org name, or 'LAST, FIRST'."""
    officer = _party_officer(row)
    if org_name := _norm_value(officer.get("organizationName") or officer.get("businessName")):
        return str(org_name).upper()
    last_name = _norm_value(officer.get("lastName") or officer.get("familyName"))
    first_name = _norm_value(officer.get("firstName") or officer.get("givenName"))
    if not (last_name or first_name):
        return None
    return ", ".join(str(part).upper() for part in [last_name, first_name] if part)


def _party_roles(row: dict) -> set:
    """Return the row's active role names, normalized across payload shapes."""
    roles = set()
    if role := row.get("role"):
        roles.add(str(role).replace("_", " ").strip().lower())
    for role_json in row.get("roles") or []:
        if role_json.get("cessationDate"):
            continue
        if role_type := role_json.get("roleType"):
            roles.add(str(role_type).replace("_", " ").strip().lower())
    return roles


def _row_actions(row: dict) -> list:
    """Return the UI action tags on a draft row (ADDED/EDITED/REMOVED/...)."""
    actions = row.get("actions")
    if isinstance(actions, list):
        return actions
    if action := row.get("action"):
        return [action]
    return []


def _party_row_id(row: dict):
    """Return the row's party id across payload shapes.

    entity.identifier IS the party id in the person-roles shape; officer.identifier is
    NOT one — it is an org's business identifier. Snapshot rows (is_ia_or_after=False)
    carry the party id only at the top level, as a string.
    """
    if entity := row.get("entity"):
        return _int_or_none(entity.get("identifier"))
    officer = row.get("officer") or {}
    return _int_or_none(officer.get("id")) or _int_or_none(row.get("id"))


def _party_snapshot_to_relationship(row: dict) -> dict:
    """Convert a snapshot party row (officer shape) to the business-ui relationships shape.

    The report's party values go to Nuxt consumers, which only speak relationships.
    """
    if "entity" in row:
        return row
    officer = row.get("officer") or {}
    entity = {"identifier": _int_or_none(row.get("id"))}
    if organization_name := officer.get("organizationName"):
        entity["businessName"] = organization_name
        if business_identifier := officer.get("identifier"):
            entity["businessIdentifier"] = business_identifier
    else:
        entity["givenName"] = officer.get("firstName")
        entity["familyName"] = officer.get("lastName")
        if middle_initial := officer.get("middleInitial"):
            entity["middleInitial"] = middle_initial
    if email := officer.get("email"):
        entity["email"] = email

    relationship = {"entity": entity}
    for address_key in ("deliveryAddress", "mailingAddress"):
        if row.get(address_key):
            relationship[address_key] = row[address_key]
    if role := row.get("role"):
        role_type = " ".join(part.capitalize() for part in str(role).split("_"))
        relationship["roles"] = [{
            "id": role_type,  # diff_list pairs rows by id; same role compares in place
            "roleType": role_type,
            "appointmentDate": row.get("appointmentDate"),
            "cessationDate": row.get("cessationDate"),
        }]
    else:
        relationship["roles"] = row.get("roles") or []
    return relationship


def _party_detail_norm(row: dict) -> tuple:
    """Exact-value entity fields beyond the name; date fields are left out (format churn)."""
    detail = _party_officer(row)
    return (_norm_value(detail.get("middleInitial")),
            _norm_value(detail.get("email")))


def _merge_party_json(rows: list) -> dict:
    """Combine one-role-per-row snapshot rows into one row carrying every role."""
    if len(rows) == 1 or not any(isinstance(row.get("roles"), list) for row in rows):
        return rows[0]
    merged_roles, seen = [], set()
    for row in rows:
        for role in row.get("roles") or []:
            if (role_key := role.get("roleType") or role.get("id")) not in seen:
                seen.add(role_key)
                merged_roles.append(role)
    return {**rows[0], "roles": merged_roles}


def _party_entities(parties: list | None) -> dict:
    """Group party rows by row id (name key when absent); several roles become one entity."""
    entities = {}
    grouped_rows = {}
    for row in parties or []:
        row_id = _party_row_id(row)
        name_key = _party_name_key(row)
        if (key := row_id if row_id is not None else name_key) is None:
            continue
        entity = entities.setdefault(key, {"row_id": row_id, "name_key": name_key,
                                           "roles": set(), "actions": []})
        grouped_rows.setdefault(key, []).append(row)
        entity["roles"] |= _party_roles(row)
        entity["actions"].extend(_row_actions(row))
    for key, entity in entities.items():
        row = entity["json"] = _merge_party_json(grouped_rows[key])
        # the name is part of the norm (not only the key) so an id-paired rename still diffs
        entity["norm"] = (entity["name_key"],
                          tuple(sorted(entity["roles"])),
                          _norm_address(row.get("deliveryAddress")),
                          _norm_address(row.get("mailingAddress")),
                          _party_detail_norm(row))
        if "REMOVED" in entity["actions"]:
            entity["norm"] = None  # REMOVED: end state "gone", same as a staff cease
    return entities


def _office_entities(offices: dict | None) -> dict:
    entities = {}
    for office_type, office in (offices or {}).items():
        if not isinstance(office, dict):
            continue
        entities[office_type] = {
            "json": office,
            "norm": (_norm_address(office.get("deliveryAddress")), _norm_address(office.get("mailingAddress"))),
            "actions": _row_actions(office)
        }
    return entities


def _share_class_norm(share_class: dict) -> tuple:
    return (
        _norm_value(share_class.get("name")),
        bool(share_class.get("hasMaximumShares")),
        _norm_number(share_class.get("maxNumberOfShares")),
        bool(share_class.get("hasParValue")),
        _norm_number(share_class.get("parValue")),
        _norm_value(share_class.get("currency")),
        _norm_value(share_class.get("currencyAdditional")),
        _norm_number(share_class.get("priority")),
        bool(share_class.get("hasRightsOrRestrictions")),
        tuple(sorted((_share_series_norm(series) for series in share_class.get("series") or []), key=repr)),
    )


def _share_series_norm(series: dict) -> tuple:
    return (
        _norm_value(series.get("name")),
        bool(series.get("hasMaximumShares")),
        _norm_number(series.get("maxNumberOfShares")),
        bool(series.get("hasRightsOrRestrictions")),
    )


def _share_class_entities(share_classes: list | None) -> dict:
    entities = {}
    for row in share_classes or []:
        name = _norm_value(row.get("name"))
        name_key = str(name).upper() if name else None
        row_id = _int_or_none(row.get("id"))
        if (key := row_id if row_id is not None else name_key) is None:
            continue
        entities[key] = {"json": row, "row_id": row_id, "name_key": name_key,
                         "norm": _share_class_norm(row), "actions": _row_actions(row)}
    return entities


def _court_order_entities(court_orders: list | None) -> dict:
    """One entity per court order, keyed by id (file number when absent); documents are not compared."""
    entities = {}
    for row in court_orders or []:
        if not isinstance(row, dict):
            continue
        file_number = _norm_value(row.get("fileNumber"))
        name_key = str(file_number).upper() if file_number else None
        row_id = _int_or_none(row.get("id"))
        if (key := row_id if row_id is not None else name_key) is None:
            continue
        entities[key] = {"json": row, "row_id": row_id, "name_key": name_key,
                         "norm": (name_key, _norm_value(row.get("effectOfOrder")), _norm_value(row.get("orderDetails"))),
                         "actions": _row_actions(row)}
    return entities


def _business_entities(business: dict | None) -> dict:
    """One entity per tracked business field present on the row (absence is not a value)."""
    entities = {}
    for field in BUSINESS_FIELDS:
        value = (business or {}).get(field)
        if (norm := _norm_value(value)) is not None:
            entities[field] = {"json": {"field": field, "value": value}, "norm": norm, "actions": []}
    return entities


def _get_path(row: dict, path: str):
    """Walk a 'a/b/c' path through nested dicts, None when any step is missing."""
    for key in path.split("/"):
        if not isinstance(row, dict) or (row := row.get(key)) is None:
            return None
    return row


def _name_translation_entities(name_translations: list | None) -> dict:
    entities = {}
    for row in name_translations or []:
        if not isinstance(row, dict):
            continue
        name = _norm_value(row.get("name"))
        name_key = str(name).upper() if name else None
        row_id = _int_or_none(row.get("id"))
        if (key := row_id if row_id is not None else name_key) is None:
            continue
        entities[key] = {"json": row, "row_id": row_id, "name_key": name_key,
                         "norm": name_key, "actions": _row_actions(row)}
    return entities


def _norm_resolution_date(value) -> str:
    """Normalize a resolution date to ISO; snapshots render 'Month D, YYYY', drafts use ISO."""
    raw = str(value or "").strip()
    try:
        return date.fromisoformat(raw).isoformat()
    except ValueError:
        pass
    try:
        return datetime.strptime(raw, "%B %d, %Y").date().isoformat()
    except ValueError:
        return raw


def _resolution_entities(resolutions: list | None) -> dict:
    entities = {}
    for raw_row in resolutions or []:
        if isinstance(raw_row, dict):
            row = raw_row
            key = f'{_norm_resolution_date(raw_row.get("date"))} ({raw_row.get("type") or "SPECIAL"})'
            actions = _row_actions(raw_row)
            row_id = _int_or_none(raw_row.get("id"))
        else:  # resolutionDates payloads can be plain date strings
            key = f"{_norm_resolution_date(raw_row)} (SPECIAL)"
            row = {"date": raw_row}
            actions = []
            row_id = None
        entities[key] = {"json": row, "row_id": row_id, "norm": key, "actions": actions}
    return entities


# party roles each filing type manages (normalized as _party_roles produces them);
# snapshot/draft entities outside the scope are noise for that filing's diff
_FILING_PARTY_ROLE_SCOPE: Final = {
    "changeOfDirectors": {"director"},
    "changeOfLiquidators": {"liquidator"},
    "changeOfOfficers": {"ceo", "cfo", "president", "vice president", "chair",
                         "treasurer", "secretary", "assistant secretary", "other"},
    "changeOfReceivers": {"receiver"},
    "changeOfRegistration": {"partner", "proprietor"},
    "reviewImportedData": {"director"},
    "transition": {"director"},
}


# sections where a missing entity is untouched, not removed: every rebased filer updates offices per type / id
_DELTA_SECTIONS: Final = ("business", "offices", "courtOrders")
# filing types whose shareStructure.resolutionDates is the full list (rows carry ids)
# - alteration drafts hold new dates only, so their list is not a rebaseable section
# - add alteration after moved to business-ui and the filer uses the correction-style resolution updater
_RESOLUTION_LIST_FILING_TYPES: Final = ("correction", "transition")
# office types a filing type edits; out-of-scope offices are neither diffed nor reported
_FILING_OFFICE_TYPE_SCOPE: Final = {
    "changeOfAddress": {"registeredOffice", "recordsOffice"},
    "changeOfLiquidators": {"liquidationRecordsOffice"},
    "changeOfRegistration": {"businessOffice"},
    "reviewImportedData": {"registeredOffice", "recordsOffice"},
    "transition": {"registeredOffice", "recordsOffice"},
}


def _office_type_scope(filing_type: str, legal_type: str) -> set | None:
    """Return the office types the filing type manages; None means every type is in scope."""
    if filing_type == "correction":
        if legal_type in (Business.LegalTypes.SOLE_PROP.value, Business.LegalTypes.PARTNERSHIP.value):
            return {"businessOffice"}
        # corps corrections of a liquidator filing edit the liquidation office too (getCorrectableOfficeTypes)
        return {"registeredOffice", "recordsOffice", "liquidationRecordsOffice"}
    return _FILING_OFFICE_TYPE_SCOPE.get(filing_type)


def _party_role_scope(filing_type: str, legal_type: str) -> set | None:
    """Return the party roles the filing type manages; None means every role is in scope."""
    if filing_type == "correction":
        if legal_type in (Business.LegalTypes.SOLE_PROP.value, Business.LegalTypes.PARTNERSHIP.value):
            return {"partner", "proprietor"}
        return {"director", "custodian", "liquidator", "receiver"}
    return _FILING_PARTY_ROLE_SCOPE.get(filing_type)


def _scope_party_entities(entities: dict, scope_roles: set) -> dict:
    """Drop entities outside the role scope and re-norm the rest to their in-scope roles.

    - no role data (legacy row, role implied by the section): kept
    - REMOVED entity (norm None): stays None
    """
    scoped = {}
    for key, entity in entities.items():
        in_scope_roles = entity["roles"] & scope_roles
        if entity["roles"] and not in_scope_roles:
            continue
        scoped_entity = entity
        if in_scope_roles != entity["roles"]:
            scoped_entity = {**entity, "roles": in_scope_roles,
                             "json": _scope_party_json(entity["json"], scope_roles),
                             "norm": None if entity["norm"] is None
                             else (entity["norm"][0], tuple(sorted(in_scope_roles)), *entity["norm"][2:])}
        scoped[key] = scoped_entity
    return scoped


def _scope_party_json(row: dict, scope_roles: set) -> dict:
    """Drop out-of-scope role entries from the row's json so reported values match the section."""
    roles = row.get("roles")
    if not isinstance(roles, list):
        return row
    scoped_roles = [role for role in roles
                    if str(role.get("roleType") or "").replace("_", " ").strip().lower() in scope_roles]
    return {**row, "roles": scoped_roles} if len(scoped_roles) != len(roles) else row


def _entity_change(base_entity: dict | None, current_entity: dict | None) -> str:
    """What the intervening filings did to the entity: added / modified / removed."""
    if base_entity is None:
        return "added"
    return "removed" if current_entity is None else "modified"


def _first_row_id(*entities) -> int | None:
    """First known row id across the given entities (pass current first so its row wins)."""
    return next((entity["row_id"] for entity in entities
                 if entity and entity.get("row_id") is not None), None)


def _entity_display_names(base_entities: dict, current_entities: dict, draft_entities: dict) -> dict:
    """One name per row id; the current snapshot's spelling wins."""
    display_names = {}
    for entities in (draft_entities, base_entities, current_entities):
        for entity in entities.values():
            if entity["row_id"] is not None and entity["name_key"]:
                display_names[entity["row_id"]] = entity["name_key"]
    return display_names


def _ambiguous_entity_names(datasets: tuple, display_names: dict) -> set:
    """Names that pair by id, not by name.

    - two rows, one dataset: two real people
    - id-less draft row vs an id'd base party: new person, not the existing one
    - id-less draft row vs a staff-added party: same person, pairs by name
    - same name, different ids across datasets: id churn, pairs by name
    """
    ambiguous_names = set()
    new_row_names = set()
    for entities in datasets:
        claimants = {}
        for entity in entities.values():
            name = display_names.get(entity["row_id"]) if entity["row_id"] is not None else entity["name_key"]
            if name:
                claimants[name] = claimants.get(name, 0) + 1
                if entity["row_id"] is None:
                    new_row_names.add(name)
        ambiguous_names |= {name for name, count in claimants.items() if count > 1}
    base_names = {display_names.get(entity["row_id"]) for entity in datasets[0].values()}
    return ambiguous_names | (new_row_names & base_names)


def _canonical_entity_key(entity: dict, display_names: dict, ambiguous_names: set) -> str | None:
    """Pairing key for an entity: ambiguous names pair by id, everything else pairs by name."""
    if (row_id := entity["row_id"]) is None:
        return entity["name_key"]  # new row: bare name
    if (name := display_names.get(row_id)) is None:
        return f"#{row_id}"  # no name anywhere
    return f"{name} #{row_id}" if name in ambiguous_names else name


def _align_entities_by_row_id(base_entities: dict, current_entities: dict, draft_entities: dict) -> tuple:
    """Rekey entities so the same party pairs up across base, current and draft.

    - same id: pairs by id (a rename stays one entity)
    - same name, different ids: pairs by name (delete+recreate id churn)
    - ambiguous name (_ambiguous_entity_names): id'd rows key "NAME #id", id-less rows the bare name

    Example (entities shown as row_id/name_key; staff renamed id 101, draft added a Smith):
        base    {101: (101, "SMITH, JANE")}              -> {"DOE, JANE": ...}
        current {101: (101, "DOE, JANE")}                -> {"DOE, JANE": ...}
        draft   {101: (101, "SMITH, JANE"),              -> {"DOE, JANE": ...,
                 "SMITH, JANE": (None, "SMITH, JANE")}       "SMITH, JANE": ...}
    """
    datasets = (base_entities, current_entities, draft_entities)
    display_names = _entity_display_names(base_entities, current_entities, draft_entities)
    ambiguous_names = _ambiguous_entity_names(datasets, display_names)
    return tuple(
        {key: entity for entity in entities.values()
         if (key := _canonical_entity_key(entity, display_names, ambiguous_names)) is not None}
        for entities in datasets
    )


_ID_MATCHED_SECTIONS: Final = ("parties", "nameTranslations", "shareClasses", "courtOrders")

_SECTION_ENTITY_BUILDERS: Final = {
    "parties": _party_entities,
    "offices": _office_entities,
    "shareClasses": _share_class_entities,
    "nameTranslations": _name_translation_entities,
    "resolutions": _resolution_entities,
    "courtOrders": _court_order_entities,
    "business": _business_entities,
}


class DraftRebaseService:
    """Build the changes/conflict report for a draft filing and guard stale submissions."""

    # draft JSON section key -> snapshot section, per filing type; types absent here have
    # no rebaseable sections (bootstrap filings are excluded from this feature entirely)
    FILING_SECTION_MAP: Final = {
        "alteration": {"shareStructure": "shareClasses", "nameTranslations": "nameTranslations"},
        "changeOfAddress": {"offices": "offices"},
        "changeOfDirectors": {"directors": "parties", "relationships": "parties"},
        "changeOfLiquidators": {"relationships": "parties", "offices": "offices"},
        "changeOfOfficers": {"relationships": "parties"},
        "changeOfReceivers": {"relationships": "parties"},
        "changeOfRegistration": {"parties": "parties", "relationships": "parties", "offices": "offices"},
        "reviewImportedData": {"relationships": "parties", "offices": "offices"},
        # types with two party keys carry them under the legacy key ('directors'/'parties')
        # or 'relationships' (business-ui shape); a draft only ever holds one of the two
        "correction": {"parties": "parties", "relationships": "parties", "offices": "offices",
                       "shareStructure": "shareClasses", "nameTranslations": "nameTranslations",
                       "courtOrders": "courtOrders"},
        "transition": {"parties": "parties", "relationships": "parties", "offices": "offices",
                       "shareStructure": "shareClasses", "nameTranslations": "nameTranslations"},
    }
    # where a draft edits a business field (filer paths): correction only renames, alteration also retypes
    BUSINESS_FIELD_PATHS: Final = {
        "correction": {"legalName": "nameRequest/legalName"},
        "alteration": {"legalName": "nameRequest/legalName", "legalType": "business/legalType"},
    }

    @staticmethod
    def get_changes_report(business: Business, draft_filing: Filing) -> dict:
        """Return the changes and conflicts between the draft's base and the current business data."""
        # base = the state the draft was built on; watermark = the state now
        base_transaction_id = draft_filing.base_transaction_id or \
            DraftRebaseService.fallback_base_transaction_id(business, draft_filing)
        watermark_transaction_id = Filing.get_max_completed_transaction_id(business.id)

        report = {
            "baseTransactionId": base_transaction_id,
            "currentTransactionId": watermark_transaction_id,
            "upToDate": None,
            "interveningFilings": [],
            "businessChanges": {},
            "changedSections": [],
            "draftSections": [],
            "conflicts": [],
            "alreadyApplied": [],
            "absorbed": [],
            "staleIds": DraftRebaseService.find_stale_ids(business, draft_filing.filing_json),
        }

        if watermark_transaction_id is None:
            # no completed filing holds a transaction yet; nothing to diff against
            report["upToDate"] = True
            return report
        if base_transaction_id is None:
            # pre-anchor draft with no resolvable fallback
            return report

        # stale = a filing completed after the draft's base
        report["upToDate"] = base_transaction_id >= watermark_transaction_id
        draft_sections = DraftRebaseService._extract_draft_sections(draft_filing)
        report["draftSections"] = sorted(draft_sections.keys())
        if report["upToDate"]:
            return report

        report["interveningFilings"] = DraftRebaseService._intervening_filings_json(business, base_transaction_id)

        # the business at the two points in time, with parties in the relationships shape
        base_snapshot = VersionedBusinessDetailsService.get_company_details_at_transaction(
            base_transaction_id, business.id)
        current_snapshot = VersionedBusinessDetailsService.get_company_details_at_transaction(
            watermark_transaction_id, business.id)
        for snapshot in (base_snapshot, current_snapshot):
            snapshot["parties"] = [_party_snapshot_to_relationship(row)
                                   for row in snapshot.get("parties") or []]

        report["businessChanges"] = DraftRebaseService._business_changes(
            base_snapshot["business"], current_snapshot["business"])

        scopes = {"parties": _party_role_scope(draft_filing.filing_type, business.legal_type),
                  "offices": _office_type_scope(draft_filing.filing_type, business.legal_type)}
        # only sections this filing type can edit are absorbed; the rest stay a changedSections hint
        mapped_sections = set(DraftRebaseService.FILING_SECTION_MAP.get(draft_filing.filing_type, {}).values())
        if draft_filing.filing_type in _RESOLUTION_LIST_FILING_TYPES:
            mapped_sections.add("resolutions")
        if draft_filing.filing_type in DraftRebaseService.BUSINESS_FIELD_PATHS:
            mapped_sections.add("business")
        for section in SNAPSHOT_SECTIONS:
            base_entities, current_entities, draft_entities, draft_tagged = DraftRebaseService._section_entities(
                section, base_snapshot, current_snapshot, draft_sections, scopes)

            intervening_changed = DraftRebaseService._changed_keys(base_entities, current_entities)
            if intervening_changed:
                report["changedSections"].append(section)

            draft_touched = DraftRebaseService._draft_touched_entities(
                draft_entities, base_entities, section in draft_sections,
                full_replacement=section not in _DELTA_SECTIONS, tagged=draft_tagged)
            DraftRebaseService._classify_draft_overlaps(report, section, intervening_changed, draft_touched,
                                                        absorb=section in mapped_sections)

        return report

    @staticmethod
    def _section_entities(section: str,
                          base_snapshot: dict,
                          current_snapshot: dict,
                          draft_sections: dict,
                          scopes: dict) -> tuple:
        """Build the base/current/draft entities for one section, scoped to the filing type and id-aligned.

        - scopes: {"parties": role set | None, "offices": office type set | None}
        - draft_tagged: read before scoping, so a dropped tagged row keeps the section a delta
        """
        build_entities = _SECTION_ENTITY_BUILDERS[section]
        draft_entities = build_entities(draft_sections.get(section))
        draft_tagged = any(entity["actions"] for entity in draft_entities.values())
        entity_sets = (build_entities(base_snapshot.get(section)),
                       build_entities(current_snapshot.get(section)),
                       draft_entities)
        # parties: only the roles this filing type manages are in play
        if section == "parties" and (role_scope := scopes.get("parties")):
            entity_sets = tuple(_scope_party_entities(entities, role_scope) for entities in entity_sets)
        if section == "offices" and (office_scope := scopes.get("offices")):
            entity_sets = tuple({key: entity for key, entity in entities.items() if key in office_scope}
                                for entities in entity_sets)
        if section in _ID_MATCHED_SECTIONS:
            entity_sets = _align_entities_by_row_id(*entity_sets)
        return (*entity_sets, draft_tagged)

    @staticmethod
    def _classify_draft_overlaps(report: dict, section: str, intervening_changed: dict, draft_touched: dict,
                                 absorb: bool = True):
        """Classify the entities the intervening filings changed.

        - draft touched it too, same end value: alreadyApplied
        - draft touched it too, different value: conflict
        - draft left it alone: absorbed (mapped sections only), the UI refreshes it
        - every entry: `change` names what the intervening filings did (added / modified / removed)
        """
        for entity_key, (base_entity, current_entity) in intervening_changed.items():
            if (draft_entity := draft_touched.get(entity_key)) is None:
                if not absorb:
                    continue
                report["absorbed"].append({
                    "section": section,
                    "entityKey": entity_key,
                    "rowId": _first_row_id(current_entity, base_entity),
                    "change": _entity_change(base_entity, current_entity),
                    "currentValue": current_entity["json"] if current_entity else None,  # None = staff removed it
                })
                continue
            current_norm = current_entity["norm"] if current_entity else None
            if draft_entity["norm"] == current_norm:
                # rowId/draftValue let the UI find and drop the draft's duplicate row
                report["alreadyApplied"].append({
                    "section": section,
                    "entityKey": entity_key,
                    "rowId": _first_row_id(current_entity, base_entity, draft_entity),
                    "change": _entity_change(base_entity, current_entity),
                    "draftValue": draft_entity["json"],
                })
            else:
                report["conflicts"].append(DraftRebaseService._conflict_json(
                    section, entity_key, base_entity, current_entity, draft_entity))

    @staticmethod
    def _conflict_json(section: str, entity_key: str,
                       base_entity: dict | None, current_entity: dict | None, draft_entity: dict) -> dict:
        """Build one conflict report entry."""
        return {
            "section": section,
            "entityKey": entity_key,
            "rowId": _first_row_id(current_entity, base_entity, draft_entity),  # current row wins
            "change": _entity_change(base_entity, current_entity),
            "paths": DraftRebaseService._entity_diff_paths(base_entity, current_entity),
            "baseValue": base_entity["json"] if base_entity else None,
            "currentValue": current_entity["json"] if current_entity else None,
            "draftValue": draft_entity["json"],
        }

    @staticmethod
    def find_stale_ids(business: Business, filing_json: dict) -> dict:
        """Return draft-embedded row ids that no longer exist on the business.

        Only the ids the filer dereferences in place matter: party ids
        (changeOfDirectors / officer-type / changeOfRegistration / correction),
        nameTranslations ids (aliases), resolution ids and court order ids (correction).
        """
        party_ids, alias_ids, resolution_ids, court_order_ids = DraftRebaseService._collect_embedded_ids(filing_json)
        stale = {"parties": [], "nameTranslations": [], "resolutions": [], "courtOrders": []}
        if party_ids:
            party_query = db.session.query(PartyRole.party_id).filter(PartyRole.business_id == business.id)
            filing_type = (filing_json or {}).get("filing", {}).get("header", {}).get("name")
            if filing_type in ("changeOfDirectors", "reviewImportedData"):
                # these filers only accept active directors and raise on anything else;
                # the other filers dereference by Party.find_by_id, which works on ceased parties
                party_query = party_query.filter(PartyRole.role == PartyRole.RoleTypes.DIRECTOR.value)
                if filing_type == "changeOfDirectors":
                    # a back-dated changeOfDirectors may edit a director ceased after its effective date
                    as_of = _effective_date_leg(filing_json)
                    party_query = party_query.filter(or_(PartyRole.cessation_date.is_(None),
                                                         cast(PartyRole.cessation_date, Date) > as_of))
                else:
                    party_query = party_query.filter(PartyRole.cessation_date.is_(None))
            live_ids = {row.party_id for row in party_query.distinct().all()}
            stale["parties"] = sorted(party_ids - live_ids)
        if alias_ids:
            live_ids = {row.id for row in db.session.query(Alias.id)
                        .filter(Alias.business_id == business.id).all()}
            stale["nameTranslations"] = sorted(alias_ids - live_ids)
        if resolution_ids:
            live_ids = {row.id for row in db.session.query(Resolution.id)
                        .filter(Resolution.business_id == business.id).all()}
            stale["resolutions"] = sorted(resolution_ids - live_ids)
        if court_order_ids:
            live_ids = {row.id for row in db.session.query(CourtOrder.id)
                        .filter(CourtOrder.business_id == business.id).all()}
            stale["courtOrders"] = sorted(court_order_ids - live_ids)
        return stale

    @staticmethod
    def validate_no_stale_ids(business: Business, filing_json: dict) -> list:
        """Return per-path errors for stale embedded row ids; run before invoice creation."""
        filing_type = filing_json.get("filing", {}).get("header", {}).get("name")
        if filing_type not in DraftRebaseService.FILING_SECTION_MAP:
            return []
        stale = DraftRebaseService.find_stale_ids(business, filing_json)
        filing_body = filing_json.get("filing", {}).get(filing_type, {}) or {}
        labels = {"parties": "party", "nameTranslations": "name translation", "resolutions": "resolution",
                  "courtOrders": "court order"}
        return [
            {"error": f"A {labels[section]} record in this filing (id {stale_id}) no longer exists "
                      "on the business. Reload the filing to pick up the current data and try again.",
             "path": DraftRebaseService._stale_error_path(filing_type, section, filing_body)}
            for section, stale_ids in stale.items()
            for stale_id in stale_ids
        ]

    @staticmethod
    def _stale_error_path(filing_type: str, section: str, filing_body: dict) -> str:
        """Path of the payload key the stale id sits under, not the snapshot section name."""
        if section == "resolutions":
            return f"/filing/{filing_type}/shareStructure/resolutionDates"
        if section == "parties":
            section_map = DraftRebaseService.FILING_SECTION_MAP.get(filing_type, {})
            draft_key = next((key for key, snapshot_section in section_map.items()
                              if snapshot_section == "parties" and filing_body.get(key)), "parties")
            return f"/filing/{filing_type}/{draft_key}"
        return f"/filing/{filing_type}/{section}"

    @staticmethod
    def fallback_base_transaction_id(business: Business, draft_filing: Filing):
        """Approximate the base for pre-anchor drafts: last completed transaction before the draft's save."""
        if not draft_filing.filing_date:
            return None
        row = db.session.query(Filing.transaction_id) \
            .join(Transaction, Transaction.id == Filing.transaction_id) \
            .filter(Filing.business_id == business.id) \
            .filter(Filing._status.in_([Filing.Status.COMPLETED.value,  # pylint: disable=protected-access
                                        Filing.Status.TOMBSTONE.value])) \
            .filter(Transaction.issued_at < draft_filing.filing_date) \
            .order_by(Filing.transaction_id.desc()).first()
        return row.transaction_id if row else None

    @staticmethod
    def _intervening_filings_json(business: Business, base_transaction_id: int) -> list:
        """Return the completed filings that landed after the base, oldest first."""
        # importing here to avoid circular dependencies
        # pylint: disable=import-outside-toplevel
        from legal_api.core.meta import FilingMeta

        return [{
            "filingId": filing.id,
            "name": filing.filing_type,
            "filingSubType": filing.filing_sub_type,
            "displayName": FilingMeta.get_display_name(business.legal_type,
                                                       filing.filing_type,
                                                       filing.filing_sub_type),
            "effectiveDate": filing.effective_date.isoformat() if filing.effective_date else None,
            "filedByStaff": filed_by_staff(filing),
        } for filing in Filing.get_completed_filings_after_transaction(business.id, base_transaction_id)]

    @staticmethod
    def _business_changes(base_business: dict, current_business: dict) -> dict:
        """Compare the business fields that can invalidate a draft."""
        changes = {}
        for field in ("legalName", "legalType", "state"):
            base_value = base_business.get(field)
            current_value = current_business.get(field)
            changes[field] = None if base_value == current_value else \
                {"baseValue": base_value, "currentValue": current_value}
        return changes

    @staticmethod
    def _extract_draft_sections(draft_filing: Filing) -> dict:
        """Map the draft's JSON sections onto snapshot sections."""
        section_map = DraftRebaseService.FILING_SECTION_MAP.get(draft_filing.filing_type, {})
        filing_body = (draft_filing.filing_json or {}).get("filing", {}).get(draft_filing.filing_type, {}) or {}
        sections = {}
        for draft_key, snapshot_section in section_map.items():
            if (value := filing_body.get(draft_key)) is None:
                continue
            if draft_key == "shareStructure":
                sections.update(_share_structure_sections(draft_filing.filing_type, value))
                continue
            sections[snapshot_section] = value
        field_paths = DraftRebaseService.BUSINESS_FIELD_PATHS.get(draft_filing.filing_type, {})
        if business := {field: value for field, path in field_paths.items()
                        if (value := _get_path(filing_body, path)) is not None}:
            sections["business"] = business
        return sections

    @staticmethod
    def _changed_keys(base_entities: dict, current_entities: dict) -> dict:
        """Return {entity key: (base entity, current entity)} for entities the intervening filings changed."""
        changed = {}
        for key in base_entities.keys() | current_entities.keys():
            base_entity = base_entities.get(key)
            current_entity = current_entities.get(key)
            if base_entity is None or current_entity is None or base_entity["norm"] != current_entity["norm"]:
                changed[key] = (base_entity, current_entity)
        return changed

    @staticmethod
    def _draft_touched_entities(draft_entities: dict, base_entities: dict, section_present: bool,
                                full_replacement: bool = True, tagged: bool | None = None) -> dict:
        """Return the entities the draft edits.

        - tagged (flag or any row): tagged rows only
        - untagged: rows whose norm differs from the base
        - full replacement: base entity missing from the draft = removal (not business fields / offices)
        """
        if not section_present:
            return {}
        if tagged or any(entity["actions"] for entity in draft_entities.values()):
            return {key: entity for key, entity in draft_entities.items() if entity["actions"]}

        touched = {}
        for key, entity in draft_entities.items():
            base_entity = base_entities.get(key)
            if base_entity is None or base_entity["norm"] != entity["norm"]:
                touched[key] = entity
        for key in base_entities.keys() - draft_entities.keys() if full_replacement else ():
            # section presence means full replacement: a missing base entity is a removal
            touched[key] = {"json": None, "norm": None, "actions": ["REMOVED"]}
        return touched

    @staticmethod
    def _entity_diff_paths(base_entity: dict | None, current_entity: dict | None) -> list:
        """Return the changed paths between the base and current versions of one entity."""
        if not (base_entity and current_entity):
            return []
        nodes = diff_dict(current_entity["json"], base_entity["json"],
                          ignore_keys=DIFF_IGNORE_KEYS, diff_list_callback=diff_list) or []
        return [node.json["path"] for node in nodes]

    @staticmethod
    def _collect_embedded_ids(filing_json: dict) -> tuple[set, set, set, set]:
        """Collect the integer row ids embedded in the filing's rebaseable sections."""
        filing_type = (filing_json or {}).get("filing", {}).get("header", {}).get("name")
        filing_body = (filing_json or {}).get("filing", {}).get(filing_type, {}) or {}

        party_ids = _embedded_party_ids(filing_type, filing_body)
        alias_ids = _embedded_row_ids(filing_body.get("nameTranslations"))
        resolution_ids = _embedded_row_ids((filing_body.get("shareStructure") or {}).get("resolutionDates"))
        court_order_ids = _embedded_row_ids(filing_body.get("courtOrders")) if filing_type == "correction" else set()
        return party_ids, alias_ids, resolution_ids, court_order_ids


def _effective_date_leg(filing_json: dict) -> date:
    """Return the filing's header effective date as a legislation date, today when missing or invalid."""
    try:
        effective = datetime.fromisoformat(filing_json["filing"]["header"]["effectiveDate"])
    except (KeyError, TypeError, ValueError):
        return LegislationDatetime.datenow()
    return LegislationDatetime.as_legislation_timezone(effective).date()


def _int_or_none(value):
    """Return the value as an int, or None for new-row markers such as UUIDs."""
    if isinstance(value, bool):
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _strict_party_row_id(row: dict):
    """Party row id with no top-level id fallback; a false positive here rejects the submission."""
    if entity := row.get("entity"):
        return _int_or_none(entity.get("identifier"))
    return _int_or_none((row.get("officer") or {}).get("id"))


def _share_structure_sections(filing_type: str, share_structure: dict) -> dict:
    """Snapshot sections held in a draft's shareStructure; resolutionDates only where the draft holds the full list."""
    sections = {}
    if (share_classes := share_structure.get("shareClasses")) is not None:
        sections["shareClasses"] = share_classes
    if filing_type in _RESOLUTION_LIST_FILING_TYPES and \
            (resolution_dates := share_structure.get("resolutionDates")) is not None:
        sections["resolutions"] = resolution_dates
    return sections


def _embedded_party_ids(filing_type: str, filing_body: dict) -> set:
    """Integer party ids in the filing's party sections."""
    party_ids = set()
    section_map = DraftRebaseService.FILING_SECTION_MAP.get(filing_type, {})
    for draft_key, snapshot_section in section_map.items():
        if snapshot_section != "parties":
            continue
        for row in filing_body.get(draft_key) or []:
            if (row_id := _strict_party_row_id(row)) is not None:
                party_ids.add(row_id)
    return party_ids


def _embedded_row_ids(rows: list | None) -> set:
    """Integer ids on dict rows (nameTranslations / resolutionDates)."""
    row_ids = set()
    for row in rows or []:
        if isinstance(row, dict) and (row_id := _int_or_none(row.get("id"))) is not None:
            row_ids.add(row_id)
    return row_ids
