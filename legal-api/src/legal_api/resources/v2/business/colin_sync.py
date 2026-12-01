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
"""Calls used by internal services jobs (update_colin_filings, update_legal_filings).

These endpoint are reqired as long as we sync to colin.
"""
import copy
from http import HTTPStatus

from flask import current_app, jsonify, request
from flask_cors import cross_origin
from sqlalchemy import or_, text

from business_common.utils.relationship_director import relationship_to_director
from business_common.utils.relationship_party import (
    COLIN_PARTY_SHAPE_FILING_TYPES,
    RELATIONSHIPS_KEY,
    get_parties,
    party_key,
)
from business_model.models import (
    Address,
    Alias,
    BatchProcessing,
    Business,
    Filing,
    Office,
    Party,
    PartyRole,
    Resolution,
    ShareClass,
    ShareSeries,
    UserRoles,
    db,
)
from business_model.models.colin_event_id import ColinEventId
from business_model.models.db import VersioningProxy
from legal_api.exceptions import BusinessException
from legal_api.services.business_details_version import VersionedBusinessDetailsService
from legal_api.utils.auth import jwt

from .bp import bp


@bp.route("/internal/filings", methods=["GET"])
@cross_origin()
@jwt.has_one_of_roles([UserRoles.colin])
def get_completed_filings_for_colin():
    """Get filings by status formatted in json."""
    filings = []

    limit = int(request.args.get("limit", 20))
    offset = int(request.args.get("offset", 0))
    pending_filings = Filing.get_completed_filings_for_colin(limit, offset)
    for filing in pending_filings:
        business = Business.find_by_internal_id(filing.business_id)

        filing_json = _get_initial_filing_json(filing, business)

        if filing.filing_type in COLIN_PARTY_SHAPE_FILING_TYPES:
            _convert_relationships_to_parties(filing_json["filing"].get(filing.filing_type) or {})

        if filing.filing_type == "correction":
            try:
                set_correction_flags(filing_json, filing)
                inner_filing_json = filing_json["filing"].get(filing.filing_type, {})
                if not _has_colin_relevant_correction(filing, filing_json, business.legal_type):
                    # nothing to sync - colin-api would reject it with 'No filing created' on every run
                    current_app.logger.info(
                        f"correction: filingId={filing.id} has no COLIN relevant changes - marking lear_only")
                    filing.lear_only = True
                    filing.save()
                    continue
                if inner_filing_json.get("relationships"):
                    # set directors and completing party from the db when filing_json is using relationships schema - ignore other parties
                    # NOTE: in the case where only non director parties were changed then set_correction_flags will not set partyChanged and parties will not be processed by the colin-api
                    #       if no other colin relevant corrections were made then the lear_only flag will be set during the filer processing and it will not be picked up by 'get_completed_filings_for_colin'
                    _set_relationship_parties(business, filing, inner_filing_json)
            except Exception as ex:
                current_app.logger.error(f"correction: filingId={filing.id}, error: {ex!s}")
                # to skip this filing and block subsequent filing from syncing in update-colin-filings
                filing_json["filing"]["header"]["name"] = None

        elif (filing.filing_type == "changeOfDirectors"
              and filing_json["filing"]["changeOfDirectors"].get("relationships")):
            try:
                _convert_cod_relationships_to_directors(filing, filing_json)
            except Exception as ex:
                current_app.logger.error(f"changeOfDirectors: filingId={filing.id}, error: {ex!s}")
                # to skip this filing and block subsequent filing from syncing in update-colin-filings
                filing_json["filing"]["header"]["name"] = None
        elif (filing.filing_type == "dissolution" and filing.filing_sub_type == "involuntary"):
            if batch_processings := BatchProcessing.find_by(filing_id=filing.id):
                filing_json["filing"]["dissolution"]["metaData"] = batch_processings[0].meta_data
            else:
                current_app.logger.error(f"dissolution: filingId={filing.id}, missing batch processing info")
                # to skip this filing and block subsequent filing from syncing in update-colin-filings
                filing_json["filing"]["header"]["name"] = None
        elif (filing.filing_type == "dissolution"
              and filing.filing_sub_type == "voluntary"
              and (mailing := business.mailing_address.one_or_none())):
            filing_json["filing"]["dissolution"]["mailingAddress"] = mailing.json
        filings.append(filing_json)
    return jsonify({"filings": filings}), HTTPStatus.OK


def _get_initial_filing_json(filing: Filing, business: Business):
    """Return the initial filing json with common colin sync values set."""
    filing_json = copy.deepcopy(filing.filing_json)
    filing_json["filingId"] = filing.id
    filing_json["filing"]["header"]["source"] = Filing.Source.LEAR.value
    filing_json["filing"]["header"]["date"] = (filing.payment_completion_date or filing.filing_date).isoformat()
    filing_json["filing"]["header"]["learEffectiveDate"] = filing.effective_date.isoformat()
    filing_json["filing"]["header"]["isFutureEffective"] = filing.is_future_effective
    filing_json["filing"]["header"]["hideInLedger"] = filing.hide_in_ledger

    if filing.submitter_roles:
        filing_json["filing"]["header"]["isStaff"] = (
            UserRoles.staff in filing.submitter_roles or UserRoles.system in filing.submitter_roles
        )
    if filing.filing_submitter:
        filing_json["filing"]["header"]["filedBy"] = {
            "userName": filing.filing_submitter.username,
            "firstName": filing.filing_submitter.firstname,
            "lastName": filing.filing_submitter.lastname,
            "email": filing.filing_submitter.email
        }

    if not filing_json["filing"].get("business"):
        if filing.transaction_id:
            business_revision = VersionedBusinessDetailsService.get_business_revision_obj(filing, business.id)
            filing_json["filing"]["business"] = VersionedBusinessDetailsService.business_revision_json(
                business_revision, business.json())
        else:
            # should never happen unless its a test data created directly in db.
            # found some filing in DEV, adding this check to avoid exception
            filing_json["filing"]["business"] = business.json()
    else:
        # old filings may predate these fields in the business block; without legalType the
        # update-colin-filings job cannot build the colin-api url and silently skips the filing
        if not filing_json["filing"]["business"].get("legalName"):
            filing_json["filing"]["business"]["legalName"] = business.legal_name
        if not filing_json["filing"]["business"].get("legalType"):
            filing_json["filing"]["business"]["legalType"] = business.legal_type

    return filing_json


def _has_colin_relevant_correction(filing: Filing, filing_json: dict, legal_type: str) -> bool:
    """Return whether the correction changes anything the colin-api can create a filing for."""
    correction_json = filing_json["filing"].get("correction", {})
    if legal_type == Business.LegalTypes.COOP.value:
        # colin has no coop correction filing, colin-api sends office/director changes as OTADD/OTCDR;
        # names, association type, rules, memorandum, resolutions and comment only stay in lear
        return any(correction_json.get(flag) for flag in ("officeChanged", "partyChanged"))

    colin_correction_flags = ("nameChanged", "nameTranslationsChanged", "officeChanged",
                              "partyChanged", "resolutionChanged", "shareChanged", "commentOnly")
    return ((filing.meta_data or {}).get("commentOnly", False)
            or filing_json["filing"]["header"].get("correctionBenStatement", False)
            or any(correction_json.get(flag) for flag in colin_correction_flags))


def set_correction_flags(filing_json, filing: Filing):
    """Set what section changed in this correction."""
    if filing.meta_data.get("commentOnly", False):
        return

    if filing.meta_data.get("correction", {}).get("toLegalName"):
        filing_json["filing"]["correction"]["nameChanged"] = True

    if has_alias_changed(filing):
        filing_json["filing"]["correction"]["nameTranslationsChanged"] = True

    if has_office_changed(filing):
        filing_json["filing"]["correction"]["officeChanged"] = True

    if has_party_changed(filing):
        filing_json["filing"]["correction"]["partyChanged"] = True

    if has_resolution_changed(filing):
        filing_json["filing"]["correction"]["resolutionChanged"] = True

    if has_share_changed(filing):
        filing_json["filing"]["correction"]["shareChanged"] = True


def has_alias_changed(filing) -> bool:
    """Has alias changed in the given filing."""
    alias_version = VersioningProxy.version_class(db.session(), Alias)
    aliases_query = (db.session.query(alias_version)
                     .filter(or_(alias_version.transaction_id == filing.transaction_id,
                                 alias_version.end_transaction_id == filing.transaction_id))
                     .filter(alias_version.business_id == filing.business_id)
                     .exists())
    return db.session.query(aliases_query).scalar()


def has_office_changed(filing) -> bool:
    """Has office changed in the given filing."""
    offices = db.session.query(Office).filter(Office.business_id == filing.business_id).all()

    address_version = VersioningProxy.version_class(db.session(), Address)
    addresses_query = (db.session.query(address_version)
                       .filter(or_(address_version.transaction_id == filing.transaction_id,
                                   address_version.end_transaction_id == filing.transaction_id))
                       .filter(address_version.office_id.in_([office.id for office in offices]))
                       .filter(address_version.address_type.in_(["mailing", "delivery"]))
                       .exists())
    return db.session.query(addresses_query).scalar()


def has_party_changed(filing: Filing) -> bool:
    """Has party changed in the given filing."""
    party_role_version = VersioningProxy.version_class(db.session(), PartyRole)
    party_roles_query = (db.session.query(party_role_version)
                         .filter(or_(party_role_version.transaction_id == filing.transaction_id,
                                     party_role_version.end_transaction_id == filing.transaction_id))
                         .filter(party_role_version.business_id == filing.business_id)
                         .filter(party_role_version.role == PartyRole.RoleTypes.DIRECTOR.value)
                         .exists())
    if db.session.query(party_roles_query).scalar():  # Has new party added/deleted by setting cessation_date
        return True

    # Has existing party modified
    party_roles = VersionedBusinessDetailsService.get_party_role_revision(filing,
                                                                          filing.business_id,
                                                                          role=PartyRole.RoleTypes.DIRECTOR.value)

    party_version = VersioningProxy.version_class(db.session(), Party)
    for party_role in party_roles:
        try:
            party_id = int(party_role["id"])
        except (TypeError, ValueError):
            return True  # Unresolvable ID — treat as changed

        parties_query = (db.session.query(party_version)
                         .filter(or_(party_version.transaction_id == filing.transaction_id,
                                     party_version.end_transaction_id == filing.transaction_id))
                         .filter(party_version.id == party_id)
                         .exists())
        if db.session.query(parties_query).scalar():  # Modified party
            return True

        party = VersionedBusinessDetailsService.get_party_revision(filing, party_id)
        if party is None:
            return True  # Party revision missing — treat as changed

        address_version = VersioningProxy.version_class(db.session(), Address)
        # Has party delivery/mailing address modified
        address_query = (db.session.query(address_version)
                         .filter(or_(address_version.transaction_id == filing.transaction_id,
                                     address_version.end_transaction_id == filing.transaction_id))
                         .filter(address_version.id.in_([party.delivery_address_id, party.mailing_address_id]))
                         .exists())
        if db.session.query(address_query).scalar():  # Modified party delivery/mailing address
            return True

    return False


def has_resolution_changed(filing: Filing) -> bool:
    """Has resolution changed in the given filing."""
    resolution_version = VersioningProxy.version_class(db.session(), Resolution)
    resolution_query = (db.session.query(resolution_version)
                        .filter(or_(resolution_version.transaction_id == filing.transaction_id,
                                    resolution_version.end_transaction_id == filing.transaction_id))
                        .filter(resolution_version.business_id == filing.business_id)
                        .exists())
    return db.session.query(resolution_query).scalar()


def has_share_changed(filing: Filing) -> bool:
    """Has share changed in the given filing."""
    share_class_version = VersioningProxy.version_class(db.session(), ShareClass)
    share_class_query = (db.session.query(share_class_version)
                         .filter(or_(share_class_version.transaction_id == filing.transaction_id,
                                     share_class_version.end_transaction_id == filing.transaction_id))
                         .filter(share_class_version.business_id == filing.business_id)
                         .exists())
    if db.session.query(share_class_query).scalar():
        return True

    share_classes = VersionedBusinessDetailsService.get_share_class_revision(filing.transaction_id, filing.business_id)
    series_version = VersioningProxy.version_class(db.session(), ShareSeries)
    share_series_query = (db.session.query(series_version)
                          .filter(or_(series_version.transaction_id == filing.transaction_id,
                                      series_version.end_transaction_id == filing.transaction_id))
                          .filter(series_version.share_class_id.in_(
                              [int(share_class["id"]) for share_class in share_classes]))
                          .exists())
    return bool(db.session.query(share_series_query).scalar())


_COLIN_ADDRESS_COMPARE_FIELDS = ("streetAddress", "streetAddressAdditional", "addressCity",
                                 "addressRegion", "addressCountry", "postalCode")


def _prev_party_json(prev_completed_filing: Filing, party_id) -> dict | None:
    """Return the party's revision json as of the previous completed filing."""
    if not prev_completed_filing or not party_id:
        return None
    prev_party = VersionedBusinessDetailsService.get_party_revision(prev_completed_filing, party_id)
    if not prev_party:
        return None
    return VersionedBusinessDetailsService.party_revision_json(
        prev_completed_filing.transaction_id, prev_party, True)


def _norm(value):
    return (value or "").strip().upper()


def _names_differ(officer: dict, prev_officer: dict) -> bool:
    return any(_norm(officer.get(field)) != _norm(prev_officer.get(field))
               for field in ("firstName", "middleInitial", "lastName"))


def _addresses_differ(director: dict, prev_party_json: dict) -> bool:
    for address_type in ("deliveryAddress", "mailingAddress"):
        address = director.get(address_type)
        prev_address = prev_party_json.get(address_type)
        if bool(address) != bool(prev_address):
            return True
        if address and any(_norm(address.get(field)) != _norm(prev_address.get(field))
                           for field in _COLIN_ADDRESS_COMPARE_FIELDS):
            return True
    return False


def _convert_relationships_to_parties(filing_section: dict):
    """Down-convert relationships to the legacy parties shape colin-api reads."""
    if party_key(filing_section) == RELATIONSHIPS_KEY:
        filing_section["parties"] = get_parties(filing_section)
        del filing_section[RELATIONSHIPS_KEY]


def _convert_cod_relationships_to_directors(filing: Filing, filing_json: dict):
    """Convert relationships-shaped changeOfDirectors to the legacy directors shape."""
    cod_json = filing_json["filing"]["changeOfDirectors"]
    prev_completed_filing = Filing.get_previous_completed_filing(filing)

    directors = []
    for relationship in cod_json["relationships"]:
        director = relationship_to_director(relationship)
        prev_party_json = _prev_party_json(prev_completed_filing, director["officer"].get("id"))
        prev_officer = (prev_party_json or {}).get("officer", {})

        if not director["actions"] and prev_party_json:
            # derive the specific legacy actions from the db revisions
            actions = []
            if _names_differ(director["officer"], prev_officer):
                actions.append("nameChanged")
            if _addresses_differ(director, prev_party_json):
                actions.append("addressChanged")
            # NOTE: director processing with no actions will be skipped in the colin-api
            director["actions"] = actions

        if "nameChanged" in director["actions"] and prev_officer:
            director["officer"]["prevFirstName"] = prev_officer.get("firstName")
            director["officer"]["prevMiddleInitial"] = prev_officer.get("middleInitial")
            director["officer"]["prevLastName"] = prev_officer.get("lastName")

        directors.append(director)

    cod_json["directors"] = directors
    del cod_json["relationships"]


def _map_entity_to_officer(entity: dict[str, str]):
    return {
        "firstName": entity.get("givenName"),
        "lastName": entity.get("familyName"),
        "middleInitial": entity.get("middleInitial"),
        "organizationName": entity.get("businessName"),
        "id": entity.get("identifier")
    }


def _set_relationship_parties(business: Business, filing: Filing, filing_json: dict):
    """Override filing_json with parties set from the db. Only Directors and Completing Party will be added."""
    parties: list = VersionedBusinessDetailsService.get_party_role_revision(filing,
                                                                            business.id,
                                                                            True,
                                                                            role=PartyRole.RoleTypes.DIRECTOR.value)

    # copy completing party from filing json
    for party_info in filing_json.get("relationships"):
        if comp_party_role := next((x for x in party_info.get("roles")
                                    if x["roleType"].lower() == "completing party"), None):
            mapped_party_info = {
                "officer": _map_entity_to_officer(party_info["entity"]),
                "roles": [comp_party_role]
            }
            parties.append(mapped_party_info)
            break

    filing_json["parties"] = parties


@bp.route("/internal/filings/<int:filing_id>", methods=["PATCH"])
@cross_origin()
@jwt.has_one_of_roles([UserRoles.colin])
def update_colin_id(filing_id):
    """Patch the colin_event_id for a filing."""
    # check authorization
    try:
        json_input = request.get_json()
        if not json_input:
            return None, None, {"message": f"No filing json data in body of patch for {filing_id}."}, \
                HTTPStatus.BAD_REQUEST

        colin_ids = json_input["colinIds"]
        filing = Filing.find_by_id(filing_id)
        if not filing:
            return {"message": f"{filing_id} no filings found"}, HTTPStatus.NOT_FOUND
        for colin_id in colin_ids:
            try:
                colin_event_id_obj = ColinEventId()
                colin_event_id_obj.colin_event_id = colin_id
                filing.colin_event_ids.append(colin_event_id_obj)
                filing.save()
            except BusinessException as err:
                current_app.logger.Error(f"Error adding colin event id {colin_id} to filing with id {filing_id}")
                return None, None, {"message": err.error}, err.status_code

        return jsonify(filing.json), HTTPStatus.ACCEPTED
    except Exception as err:
        current_app.logger.Error(f"Error patching colin event id for filing with id {filing_id}")
        raise err


@bp.route("/internal/filings/colin_id", methods=["GET"])
@bp.route("/internal/filings/colin_id/<int:colin_id>", methods=["GET"])
@cross_origin()
@jwt.has_one_of_roles([UserRoles.colin])
def get_colin_event_id(colin_id=None):
    """Get the last colin id updated in legal."""
    try:
        if colin_id:
            colin_id_obj = ColinEventId.get_by_colin_id(colin_id)
            if not colin_id_obj:
                return {"message": "No colin ids found"}, HTTPStatus.NOT_FOUND
            return {"colinId": colin_id_obj.colin_event_id}, HTTPStatus.OK
    except Exception as err:
        current_app.logger.Error(f"Failed to get last updated colin event id: {err!r}")
        raise err

    query = db.session.execute(text(
        """
        select last_event_id from colin_last_update
        order by id desc
        """
    ))
    last_event_id = query.fetchone()
    if not last_event_id or not last_event_id[0]:
        return {"message": "No colin ids found"}, HTTPStatus.NOT_FOUND

    return {"maxId": last_event_id[0]}, HTTPStatus.OK if request.method == "GET" else HTTPStatus.CREATED


@bp.route("/internal/last-event-id/<identifier>", methods=["GET"])
@cross_origin()
@jwt.has_one_of_roles([UserRoles.colin])
def get_last_event_id(identifier):
    """Get the last colin event id for the identifier."""
    query = db.session.execute(text(
        """
        select max(colin_event_id) from colin_event_ids
            join filings on filings.id = colin_event_ids.filing_id
            join businesses on businesses.id = filings.business_id
        where businesses.identifier = :identifier
        limit 1
        """
    ), {"identifier": identifier})
    last_event_id = query.scalar()
    if not last_event_id:
        return {"message": "No colin ids found"}, HTTPStatus.NOT_FOUND

    return {"maxId": last_event_id}, HTTPStatus.OK


@bp.route("/internal/filings/colin_id/<int:colin_id>", methods=["POST"])
@cross_origin()
@jwt.has_one_of_roles([UserRoles.colin])
def update_colin_event_id(colin_id):
    """Add a row to the colin_last_update table."""
    try:
        db.session.execute(text(
            """
            insert into colin_last_update (last_update, last_event_id)
            values (current_timestamp, :colin_id)
            """
        ), {"colin_id": colin_id})
        db.session.commit()
        return get_colin_event_id()

    except Exception as err:  # pylint: disable=broad-except
        current_app.logger.error(f"Error updating colin_last_update table in legal db: {err}")
        return {"message": "failed to update colin_last_update."}, HTTPStatus.INTERNAL_SERVER_ERROR


@bp.route("/internal/tax_ids", methods=["GET"])
@cross_origin()
@jwt.has_one_of_roles([UserRoles.colin])
def get_all_identifiers_without_tax_id():
    """Return all identifiers with no tax_id set that are supposed to have a tax_id.

    Excludes COOPS because they do not get a tax id/business number.
    Excludes SP/GP we don't sync firms to colin, we use entity-bn to get tax id/business number from CRA.
    """
    identifiers = []
    bussinesses_no_taxid = Business.get_all_by_no_tax_id()
    for business in bussinesses_no_taxid:
        identifiers.append(business.identifier)
    return jsonify({"identifiers": identifiers}), HTTPStatus.OK


@bp.route("/internal/tax_ids", methods=["POST"])
@cross_origin()
@jwt.has_one_of_roles([UserRoles.colin])
def set_tax_ids():
    """Set tax ids for businesses for given identifiers."""
    json_input = request.get_json()
    if not json_input:
        return ({"message": "No identifiers in body of post."}, HTTPStatus.BAD_REQUEST)

    for identifier in json_input:
        # json input is a dict -> identifier: tax id
        business = Business.find_by_identifier(identifier)
        if business:
            business.tax_id = json_input[identifier]
            business.save()
        else:
            current_app.logger.error(f"Unable to update tax_id for business ({identifier}), which is missing in lear")
    return jsonify({"message": "Successfully updated tax ids."}), HTTPStatus.CREATED
