# Copyright © 2019 Province of British Columbia
#
# Licensed under the Apache License, Version 2.0 (the "License"); you may not use this file except in compliance with
# the License. You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on
# an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for the
# specific language governing permissions and limitations under the License.
"""Produces a PDF output based on templates and JSON messages."""
import base64
import copy
import json
import os
import re
from contextlib import suppress
from http import HTTPStatus
from pathlib import Path
from typing import Final

import pycountry
import requests
from dateutil.relativedelta import relativedelta
from flask import current_app, jsonify

from business_common.utils.datetime import datetime
from business_common.utils.legislation_datetime import LegislationDatetime
from business_common.utils.relationship_director import relationship_to_director
from business_common.utils.relationship_party import (
    PARTY_SHAPE_FILING_TYPES,
    RELATIONSHIPS_KEY,
    get_parties,
    party_key,
)
from business_model.models import (
    AmalgamatingBusiness,
    Business,
    ConsentContinuationOut,
    CorpType,
    Document,
    Filing,
    OfficeType,
    PartyRole,
    ReviewResult,
    UserRoles,
)
from business_model.models.business import ASSOCIATION_TYPE_DESC
from legal_api.core.meta.filing import FILINGS, FilingMeta
from legal_api.exceptions import BusinessException
from legal_api.reports.document_service import DocumentService, ReportTypes
from legal_api.reports.registrar_meta import RegistrarInfo
from legal_api.reports.utils import get_formatted_amalg_business_data
from legal_api.services import VersionedBusinessDetailsService, flags
from legal_api.utils.auth import jwt
from legal_api.utils.formatting import float_to_str

OUTPUT_DATE_FORMAT: Final = "%B %-d, %Y"

CORRECTION_ROLE_TITLES: Final[dict[PartyRole.RoleTypes, str]] = {
    PartyRole.RoleTypes.DIRECTOR: "Directors",
    PartyRole.RoleTypes.LIQUIDATOR: "Liquidators",
    PartyRole.RoleTypes.RECEIVER: "Receivers",
    PartyRole.RoleTypes.INCORPORATOR: "Incorporators",
}

CORRECTION_FILING_ROLES: Final[dict[tuple[str, str | None], list[PartyRole.RoleTypes]]] = {
    ("incorporationApplication", None): [PartyRole.RoleTypes.DIRECTOR],
    ("changeOfDirectors", None): [PartyRole.RoleTypes.DIRECTOR],
    ("amalgamationApplication", "regular"): [PartyRole.RoleTypes.DIRECTOR],
    ("continuationIn", None): [PartyRole.RoleTypes.DIRECTOR],
}


class Report:  # pylint: disable=too-few-public-methods, too-many-lines
    # TODO review pylint warning and alter as required
    """Service to create report outputs."""

    def __init__(self, filing: Filing):
        """Create the Report instance."""
        self._filing = filing
        self._business = None
        self._report_key = None
        self._report_date_time = LegislationDatetime.now()
        self._document_service = DocumentService()

    def get_pdf(self, report_type=None, regenerate: bool=False):
        """
        Render a pdf for the report.
        Regenerate if true will replace a report in the DRS if a DRS record already exists.
        """
        self._report_key = report_type if report_type else self._filing.filing_type
        if self._report_key in ReportMeta.static_reports:
            return self._get_static_report()
        return self._get_report(regenerate)

    def _get_static_report(self):
        document_type = ReportMeta.static_reports[self._report_key]["documentType"]
        document: Document = self._filing.documents.filter(Document.type == document_type).first()
        # DRS-backed keys are "{documentClass}-{documentServiceId}", e.g. "COOP-DS0000101951";
        if not (match := re.match(r"^([A-Z]+)-(DS\d+)$", document.file_key or "")):
            return current_app.response_class(status=HTTPStatus.NOT_FOUND)
        # the DRS applies the certified copy stamp itself for configured combinations
        # (e.g. COOP-COSD), so DRS-served documents must not be stamped again here
        from legal_api.services import doc_service
        drs_response = doc_service.get_document(match.group(2), match.group(1), doc_binary=True)
        document_data, status = drs_response.content, drs_response.status_code
        return current_app.response_class(
            response=document_data,
            status=status,
            mimetype="application/pdf"
        )

    def _get_report(self, regenerate: bool = False):
        # Try to get report from DRS first: get to here if duplicate UI request before refreshing filing documents.
        if self._filing.business_id:
            self._business: Business = Business.find_by_internal_id(self._filing.business_id)
            Report._populate_business_info_to_filing(self._filing, self._business)
        business_identifier = self._business.identifier if self._business else self._filing.temp_reg
        report_meta: dict = ReportMeta.reports.get(self._report_key)
        if not report_meta:
            report_meta = ReportMeta.reports.get("default")
        if self._report_key == "specialResolution" and self._filing.filing_type != "specialResolution":
            # A special resolution accompanying another filing (e.g. a coop dissolution) must not share
            # the FILING report type with that filing's own report, or the DRS lookup below serves
            # whichever of the two documents was stored first (#34299).
            report_meta = {**report_meta, "reportType": ReportTypes.FILING_2.value}
        if self._filing.filing_type == "annualReport" and \
                (accompanying_type := {"changeOfDirectors": ReportTypes.FILING_2.value,
                                       "changeOfAddress": ReportTypes.FILING_4.value}.get(self._report_key)):
            # A coop annual report can bundle director and address changes as additional legal filings;
            # each output must have its own report type or the DRS lookup below serves whichever of the
            # documents was stored first (#34457).
            report_meta = {**report_meta, "reportType": accompanying_type}
        report_type = report_meta.get("reportType")
        if business_identifier and not regenerate:  # Skip if regenerating and replacing DRS doc.
            document, status = self._document_service.get_filing_report_by_filing_id(
                business_identifier,
                self._filing.id,
                report_type)
            if status == HTTPStatus.OK:
                return current_app.response_class(
                    response=document,
                    status=status,
                    mimetype="application/pdf"
                )

        # Added "alteration" to ReportMeta, can these 2 lines be removed?
        if self._report_key == "alteration":
            self._report_key = "alterationNotice"
        headers = {
            "Authorization": f"Bearer {jwt.get_token_auth_header()}",
            "Content-Type": "application/json"
        }
        data = {
            "reportName": self._get_report_filename(),
            "template": "'" + base64.b64encode(bytes(self._get_template(), "utf-8")).decode() + "'",
            "templateVars": self._get_template_data()
        }

        response = requests.post(url=current_app.config.get("REPORT_SVC_URL"), headers=headers, data=json.dumps(data))

        if response.status_code != HTTPStatus.OK:
            return jsonify(message=str(response.content)), response.status_code
        elif self._filing.status not in [Filing.Status.WITHDRAWN.value, Filing.Status.COMPLETED.value]:
            # some sections are available only when filing is completed.
            return current_app.response_class(
                response=response.content,
                status=response.status_code,
                mimetype="application/pdf"
            )

        if regenerate:
            response_drs = self._document_service.replace_filing_report(
                business_identifier,
                self._filing,
                report_meta,
                response
            )
        else:
            response_drs = self._document_service.create_filing_report(
                business_identifier,
                self._filing,
                report_meta,
                response
            )
        return current_app.response_class(
            response=response_drs.content,
            status=response_drs.status_code,
            mimetype="application/pdf"
        )

    def _get_report_filename(self):
        filing_date = str(self._filing.filing_date)[:19]
        legal_entity_number = self._business.identifier if self._business else \
            self._filing.filing_json["filing"].get("business", {}).get("identifier", "")
        description = ReportMeta.reports[self._report_key]["filingDescription"]
        return f"{legal_entity_number}_{filing_date}_{description}.pdf".replace(" ", "_")

    def _get_template(self):
        try:
            template_path = current_app.config.get("REPORT_TEMPLATE_PATH")
            template_code = Path(f"{template_path}/{self._get_template_filename()}").read_text()
            # substitute template parts
            template_code = self._substitute_template_parts(template_code)
        except Exception as err:
            current_app.logger.error(err)
            raise err
        return template_code

    @staticmethod
    def _substitute_template_parts(template_code):
        """Substitute template parts in main template.

        Template parts are marked by [[partname.html]] in templates.

        This functionality is restricted by:
        - markup must be exactly [[partname.html]] and have no extra spaces around file name
        - template parts can only be one level deep, ie: this rudimentary framework does not handle nested template
        parts. There is no recursive search and replace.

        :param template_code: string
        :return: template_code string, modified.
        """
        template_path = current_app.config.get("REPORT_TEMPLATE_PATH")
        template_parts = [
            "amalgamation/certificateFooter",
            "amalgamation/certificateStyle",
            "amalgamation/amalgamatingCorp",
            "amalgamation/amalgamationName",
            "amalgamation/amalgamationStmt",
            "amalgamation/approvalType",
            "amalgamation/cooperativeAssociationType",
            "amalgamation/effectiveDate",
            "bc-annual-report/legalObligations",
            "common/certificateFooter",
            "common/certificateLogo",
            "common/certificateRegistrarSignature",
            "common/certificateSeal",
            "common/certificateStyle",
            "common/certificateWatermark",
            "common/addresses",
            "common/shareStructure",
            "common/correctedOnCertificate",
            "common/style",
            "common/styleLetterOverride",
            "common/businessDetails",
            "common/footerMOCS",
            "common/directors",
            "common/watermark",
            "continuation/authorization",
            "continuation/effectiveDate",
            "continuation/exproRegistrationInBc",
            "continuation/foreignJurisdiction",
            "continuation/nameRequest",
            "correction/businessDetails",
            "correction/addresses",
            "correction/associateType",
            "correction/relationships",
            "correction/courtOrders",
            "correction/custodianOfRecords",
            "correction/legalNameChange",
            "correction/resolution",
            "correction/rulesMemorandum",
            "change-of-registration/legal-name",
            "change-of-registration/nature-of-business",
            "change-of-registration/addresses",
            "change-of-registration/proprietor",
            "change-of-registration/partner",
            "notice-of-withdrawal/recordToBeWithdrawn",
            "incorporation-application/benefitCompanyStmt",
            "incorporation-application/completingPartyCoop",
            "incorporation-application/completingPartyCorp",
            "incorporation-application/effectiveDate",
            "incorporation-application/incorporator",
            "incorporation-application/nameRequest",
            "incorporation-application/cooperativeAssociationType",
            "liquidation/liquidators",
            "liquidation/legalObligations",
            "liquidation/meta",
            "liquidation/recordsOffice",
            "restoration-application/nameRequest",
            "restoration-application/legalName",
            "restoration-application/legalNameDissolution",
            "restoration-application/approvalType",
            "restoration-application/applicant",
            "restoration-application/expiry",
            "registration/nameRequest",
            "registration/addresses",
            "registration/party",
            "registration-statement/party",
            "registration-statement/business-info",
            "registration-statement/completingParty",
            "receivers/receivers",
            "common/statement",
            "common/benefitCompanyStmt",
            "dissolution/custodianOfRecords",
            "dissolution/dissolutionStatement",
            "dissolution/firmsDissolutionDate",
            "notice-of-articles/directors",
            "notice-of-articles/restrictions",
            "common/resolutionDates",
            "alteration-notice/businessTypeChange",
            "alteration-notice/legalNameChange",
            "alteration-notice/statement",
            "common/effectiveDate",
            "common/nameTranslation",
            "alteration-notice/companyProvisions",
            "special-resolution/resolution",
            "special-resolution/resolutionApplication",
            "addresses",
            "certification",
            "directors",
            "dissolution",
            "footer",
            "legalNameChange",
            "logo",
            "macros",
            "style"
        ]

        # substitute template parts - marked up by [[filename]]
        for template_part in template_parts:
            template_part_code = Path(f"{template_path}/template-parts/{template_part}.html").read_text()
            template_code = template_code.replace(f"[[{template_part}.html]]", template_part_code)

        return template_code

    def _get_template_filename(self):
        if ReportMeta.reports[self._report_key].get("hasDifferentTemplates", False):
            # Get template specific to legal type
            file_name = None
            specific_template = ReportMeta.reports[self._report_key].get(self._business.legal_type, None)
            if file_name is None:
                # Fallback to default if specific template not found
                file_name = specific_template["fileName"] if specific_template else \
                    ReportMeta.reports[self._report_key]["default"]["fileName"]
        else:
            file_name = ReportMeta.reports[self._report_key]["fileName"]

        return f"{file_name}.html"

    def _get_template_data(self):
        if self._report_key in ["noticeOfArticles", "amendedRegistrationStatement", "correctedRegistrationStatement"]:
            filing = VersionedBusinessDetailsService.get_company_details_revision(self._filing.id, self._business.id)
            self._format_noa_data(filing)
        else:
            filing = copy.deepcopy(self._filing.filing_json["filing"])
            filing["header"]["filingId"] = self._filing.id
            filing["header"]["status"] = self._filing.status
            self._normalize_party_shape(filing)
            self._format_filing_json(filing)

        filing["header"]["reportType"] = self._report_key

        self._format_par_value(filing)
        self._set_dates(filing)
        self._set_description(filing)
        self._set_tax_id(filing)
        self._set_meta_info(filing)
        self._set_registrar_info(filing)
        self._set_completing_party(filing)
        self._set_corp_flag(filing)

        filing["enable_new_ben_statements"] = flags.is_on("enable-new-ben-statements")
        filing["enable_sandbox"] = flags.is_on("enable-sandbox")
        return filing

    def _normalize_party_shape(self, filing):
        """Convert relationships to the legacy parties shape the party-shape filing templates read."""
        filing_type = self._filing.filing_type
        section = filing.get(filing_type) or {}
        if filing_type in PARTY_SHAPE_FILING_TYPES and party_key(section) == RELATIONSHIPS_KEY:
            section["parties"] = get_parties(section)
            for party in section["parties"]:
                # common/directors.html renders officer.middleName; business-ui sends the middle name as middleInitial
                officer = party["officer"]
                officer["middleName"] = officer.get("middleName") or officer.get("middleInitial") or ""

    def _format_par_value(self, filing):
        if share_classes := filing.get("shareClasses"):
            for share_class in share_classes:
                if (par_value := share_class.get("parValue")) and isinstance(par_value, float):
                    share_class["parValue"] = float_to_str(par_value)

    def _format_filing_json(self, filing):  # noqa: PLR0912
        if self._report_key == "incorporationApplication":
            self._format_incorporation_data(filing)
        elif self._report_key in ["specialResolution", "specialResolutionApplication"]:
            self._handle_special_resolution_filing_data(filing)
        elif self._report_key == "alterationNotice":
            self._format_alteration_data(filing)
        elif self._report_key == "registration":
            self._format_registration_data(filing)
        elif self._report_key == "changeOfRegistration":
            self._format_change_of_registration_data(filing, "changeOfRegistration")
        elif self._report_key in ["certificateOfNameChange", "certificateOfNameCorrection"]:
            self._format_name_change_data(filing)
        elif self._report_key == "certificateOfRestoration":
            self._format_certificate_of_restoration_data(filing)
        elif self._report_key == "restoration":
            self._format_restoration_data(filing)
        elif self._report_key in {"letterOfConsent", "letterOfConsentAmalgamationOut", "consentContinuationOut"}:
            self._format_consent_continuation_amalgamation_out_data(filing)
        elif self._report_key == "correction":
            self._format_correction_data(filing)
        elif self._report_key == "transition":
            self._format_transition_data(filing)
        elif self._report_key == "dissolution":
            self._format_dissolution_data(filing)
        elif self._report_key == "agmExtension":
            self._format_agm_extension_request_data(filing)
        elif self._report_key == "letterOfAgmExtension":
            self._format_agm_extension_data(filing)
        elif self._report_key == "letterOfAgmLocationChange":
            self._format_agm_location_change_data(filing)
        elif self._report_key == "amalgamationApplication":
            self._format_amalgamation_data(filing)
        elif self._report_key == "certificateOfAmalgamation":
            self._format_certificate_of_amalgamation_data(filing)
        elif self._report_key == "continuationIn":
            self._format_continuation_in_data(filing)
        elif self._report_key == "certificateOfContinuation":
            self._format_certificate_of_continuation_in_data(filing)
        elif self._report_key == "noticeOfWithdrawal":
            self._format_notice_of_withdrawal_data(filing)
        elif self._report_key in {"appointReceiver", "ceaseReceiver"}:
            self._format_receiver_data(filing)
        elif self._report_key == "changeOfLiquidators":
            self._format_liquidator_data(filing)
        else:
            # set registered office address from either the COA filing or status quo data in AR filing
            with suppress(KeyError):
                self._set_addresses(filing)
            # set director list from either the COD filing or status quo data in AR filing
            with suppress(KeyError):
                self._set_directors(filing)

    def _handle_special_resolution_filing_data(self, filing):
        """Handle special resolution (and correction), special resolution application (non correction)."""
        if self._report_key == "specialResolution":
            self._format_special_resolution(filing)
        elif self._report_key == "specialResolutionApplication":
            self._format_special_resolution_application(filing, "alteration")

    def _set_corp_flag(self, filing):
        """Set a flag indicating whether the entity is a corporation."""
        if self._business:
            legal_type = self._business.legal_type
        else:
            filing_json = self._filing.filing_json.get("filing", {})
            filing_type = self._filing.filing_type
            legal_type = filing_json.get(filing_type, {}).get("nameRequest", {}).get("legalType")
        filing["business"]["isCorp"] = legal_type in Business.CORPS

    def _set_completing_party(self, filing):
        is_corp_incorp = (
            self._filing.filing_type == "incorporationApplication"
            and self._business
            and self._business.legal_type in Business.CORPS
        )

        if is_corp_incorp:
            # staff and API gateway users supply the completing party name via header certifiedBy;
            # for API users the token resolves to the account name, not a user name, so it can't be
            # sourced from the submitter (API users are identified by the jwt loginSource, not a role).
            api_login_source = "API_GW"  # jwt loginSource of an API gateway user
            submitter = self._filing.filing_submitter
            if (self._filing.submitter_roles == UserRoles.staff
                    or (submitter and submitter.login_source == api_login_source)):
                filing["header"]["certifiedBy"] = self._filing.filing_json["filing"]["header"].get("certifiedBy")
            else:
                filing["header"]["certifiedBy"] = submitter.display_name

            if not filing["header"]["certifiedBy"]:
                raise BusinessException(
                    error="Missing data for the completing party statement.",
                    status_code=HTTPStatus.UNPROCESSABLE_ENTITY
                )
        else:
            completing_party_role = PartyRole.get_party_roles_by_filing(
                self._filing.id, datetime.utcnow(), PartyRole.RoleTypes.COMPLETING_PARTY.value)
            if completing_party_role:
                filing["completingParty"] = completing_party_role[0].party.json
                with suppress(KeyError):
                    self._format_address(filing["completingParty"]["deliveryAddress"])
                with suppress(KeyError):
                    self._format_address(filing["completingParty"]["mailingAddress"])

    def _set_registrar_info(self, filing):
        if self._filing.filing_type in ["annualReport", "changeOfDirectors"]:
            # effective_date in annualReport will be ar_date or agm_date, which could be in past.
            # effective_date in changeOfDirectors could be in past.
            filing["registrarInfo"] = {**RegistrarInfo.get_registrar_info(
                self._filing.payment_completion_date or self._filing.filing_date)}
        else:
            filing["registrarInfo"] = {**RegistrarInfo.get_registrar_info(self._filing.effective_date)}

    def _set_tax_id(self, filing):
        if self._business and self._business.tax_id:
            filing["taxId"] = self._business.tax_id

    def _set_description(self, filing):
        legal_type = None
        filing_json = self._filing.filing_json.get("filing", {})
        filing_type = self._filing.filing_type

        # Check for alteration filing type
        if filing_type == "alteration":
            legal_type = filing_json.get("alteration", {}).get("business", {}).get("legalType")
        else:
            legal_type = filing_json.get(filing_type, {}).get("nameRequest", {}).get("legalType")

        # Fallback: Check the general business section
        if not legal_type:
            legal_type = filing_json.get("business", {}).get("legalType")

        # Final fallback: Check the _business object
        if not legal_type and self._business:
            legal_type = self._business.legal_type

        filing["numberedDescription"] = Business.BUSINESSES.get(legal_type, {}).get("numberedDescription")
        filing["numberedLegalNameSuffix"] = Business.BUSINESSES.get(legal_type, {}).get("numberedLegalNameSuffix")

        corp_type = CorpType.find_by_id(legal_type)
        filing["entityDescription"] = corp_type.full_desc

        act = {
            Business.LegalTypes.COOP.value: "Cooperative Association Act",
            Business.LegalTypes.SOLE_PROP.value: "Partnership Act",
            Business.LegalTypes.PARTNERSHIP.value: "Partnership Act"
        }  # This could be the legislation column from CorpType. Yet to discuss.
        # BEN, BC, CC, ULC, CBEN, C, CCC, CUL: Business Corporations Act
        filing["entityAct"] = act.get(legal_type, "Business Corporations Act")

    def _set_dates(self, filing):
        # Filing Date
        # use payment date if available else use filing date
        if self._filing.payment_completion_date:
            filing_datetime = LegislationDatetime.as_legislation_timezone(self._filing.payment_completion_date)
        else:
            filing_datetime = LegislationDatetime.as_legislation_timezone(self._filing.filing_date)
        filing["filing_date_time"] = LegislationDatetime.format_as_report_string(filing_datetime)

        # Effective Date
        effective_date = filing_datetime if self._filing.effective_date is None \
            else LegislationDatetime.as_legislation_timezone(self._filing.effective_date)

        if self._report_key == "noticeOfArticles" and self._filing.filing_type == "changeOfDirectors":
            # NOA generated for COD, effective date (Issued Date and Time) is the payment date / filing date
            filing["effective_date_time"] = filing["filing_date_time"]
        else:
            filing["effective_date_time"] = LegislationDatetime.format_as_report_string(effective_date)

        filing["effective_date"] = effective_date.strftime(OUTPUT_DATE_FORMAT)
        # Recognition Date
        if self._business:
            recognition_datetime = LegislationDatetime.as_legislation_timezone(self._business.founding_date)
            filing["recognition_date_time"] = LegislationDatetime.format_as_report_string(recognition_datetime)
            filing["recognition_date_utc"] = recognition_datetime.strftime(OUTPUT_DATE_FORMAT)
            if self._business.start_date:
                filing["start_date_utc"] = self._business.start_date.strftime(OUTPUT_DATE_FORMAT)
        # For Annual Report - Set AGM date as the effective date
        if self._filing.filing_type == "annualReport":
            agm_date_str = filing.get("annualReport", {}).get("annualGeneralMeetingDate", None)
            if agm_date_str:
                agm_date = datetime.fromisoformat(agm_date_str)
                filing["agm_date"] = agm_date.strftime(OUTPUT_DATE_FORMAT)
                # for AR, the effective date is the AGM date
                filing["effective_date"] = agm_date.strftime(OUTPUT_DATE_FORMAT)
            else:
                filing["agm_date"] = "No AGM"

        if filing.get("correction"):
            original_filing = Filing.find_by_id(filing.get("correction").get("correctedFilingId"))
            original_filing_datetime = LegislationDatetime.as_legislation_timezone(
                original_filing.payment_completion_date or original_filing.filing_date)
            filing["original_filing_date_time"] = LegislationDatetime.format_as_report_string(original_filing_datetime)
        filing["report_date_time"] = LegislationDatetime.format_as_report_string(self._report_date_time)
        filing["report_date"] = self._report_date_time.strftime(OUTPUT_DATE_FORMAT)

    def _set_directors(self, filing):
        if change_of_directors := filing.get("changeOfDirectors"):
            if relationships := change_of_directors.get("relationships"):
                filing["listOfDirectors"] = {
                    "directors": [relationship_to_director(relationship) for relationship in relationships]
                }
            else:
                filing["listOfDirectors"] = change_of_directors
        else:
            filing["listOfDirectors"] = {
                "directors": filing["annualReport"].get("directors", [])
            }

        if filing["listOfDirectors"]["directors"]:
            # create helper lists of appointed and ceased directors
            directors = self._format_directors(filing["listOfDirectors"]["directors"])
            filing["listOfDirectors"]["directorsAppointed"] = [el for el in directors if "appointed" in el["actions"]]
            filing["listOfDirectors"]["directorsCeased"] = [el for el in directors if "ceased" in el["actions"]]
            for director in filing["listOfDirectors"]["directors"]:
                if "addressChanged" in director["actions"]:  # find which address changed
                    self._set_director_address_changed_flag(director)

    def _set_director_address_changed_flag(self, director):
        if not (prev_completed_filing := Filing.get_previous_completed_filing(self._filing)):
            return
        if not (party_id := director["officer"].get("id")):
            # fallback: id is not available for older/colin filings
            party_id = self._find_director_id_using_name(director, prev_completed_filing)
        if not party_id:
            return  # no previous director to compare against (e.g. renamed in the same filing)

        prev_party = VersionedBusinessDetailsService.get_party_revision(prev_completed_filing, party_id)
        if not prev_party:
            return
        prev_party_json = VersionedBusinessDetailsService.party_revision_json(
            prev_completed_filing.transaction_id, prev_party, True)
        # mailingAddress is optional on directors (older CP filings omit it)
        if (mailing_address := director.get("mailingAddress")) and \
                self._compare_address(mailing_address, prev_party_json.get("mailingAddress")):
            mailing_address["changed"] = True
        if (delivery_address := director.get("deliveryAddress")) and \
                self._compare_address(delivery_address, prev_party_json.get("deliveryAddress")):
            delivery_address["changed"] = True

    def _find_director_id_using_name(self, director, prev_completed_filing):
        director_name = "".join([
            x.strip() for x in [
                director["officer"].get("firstName"),
                director["officer"].get("middleInitial"),
                director["officer"].get("lastName")] if x and x.strip()
        ]).upper()
        previous_directors = VersionedBusinessDetailsService.get_party_role_revision(
            prev_completed_filing, self._business.id, role=PartyRole.RoleTypes.DIRECTOR.value)
        for previous_director in previous_directors:
            previous_director_name = "".join([
                x.strip() for x in [
                    previous_director["officer"].get("firstName"),
                    previous_director["officer"].get("middleInitial"),
                    previous_director["officer"].get("lastName")] if x and x.strip()
            ]).upper()
            if previous_director_name == director_name and previous_director["cessationDate"] is None:
                return previous_director["id"]

    def _format_directors(self, directors):
        for director in directors:
            with suppress(KeyError):
                self._format_address(director["deliveryAddress"])
            with suppress(KeyError):
                self._format_address(director["mailingAddress"])
        return directors

    def _set_addresses(self, filing):
        if filing.get("changeOfAddress"):
            prev_completed_filing = Filing.get_previous_completed_filing(self._filing)
            self._format_office_data(filing, prev_completed_filing, "changeOfAddress")
            filing["registeredOfficeAddress"] = filing["offices"]["registeredOffice"]
            if filing["changeOfAddress"]["offices"].get("recordsOffice", None):
                filing["recordsOfficeAddress"] = filing["offices"]["recordsOffice"]

        elif filing.get("annualReport"):  # COOP specific
            filing["registeredOfficeAddress"] = {
                "deliveryAddress": self._format_address(
                    filing["annualReport"]["offices"]["registeredOffice"]["deliveryAddress"]),
                "mailingAddress": self._format_address(
                    filing["annualReport"]["offices"]["registeredOffice"]["mailingAddress"])
            }

    @staticmethod
    def _format_address(address):
        address["streetAddressAdditional"] = address.get("streetAddressAdditional") or ""
        address["addressRegion"] = address.get("addressRegion") or ""
        address["deliveryInstructions"] = address.get("deliveryInstructions") or ""

        country = address["addressCountry"]
        country = pycountry.countries.search_fuzzy(country)[0].name
        address["addressCountry"] = country
        return address

    @staticmethod
    def _populate_business_info_to_filing(filing: Filing, business: Business):
        founding_datetime = LegislationDatetime.as_legislation_timezone(business.founding_date)
        if filing.transaction_id:
            business_json = VersionedBusinessDetailsService.get_business_revision(filing, business)
        else:
            business_json = business.json()
            business_json["legalName"] = business.legal_name  # legal name easy fix
        business_json["formatted_founding_date_time"] = LegislationDatetime.format_as_report_string(founding_datetime)
        business_json["formatted_founding_date"] = founding_datetime.strftime(OUTPUT_DATE_FORMAT)
        filing.filing_json["filing"]["business"] = business_json
        filing.filing_json["filing"]["header"]["filingId"] = filing.id

    def _format_transition_data(self, filing):
        filing.update(filing["transition"])

        filing["parties"] = []
        if relationships := filing.get("relationships"):
            # map relationships to parties for pdf templates
            filing["parties"].extend([self._map_relationship_to_party(relationship) for relationship in relationships])
        self._format_directors(filing["parties"])

        self._format_address(filing["offices"]["registeredOffice"]["deliveryAddress"])
        self._format_address(filing["offices"]["registeredOffice"]["mailingAddress"])
        if "recordsOffice" in filing["offices"]:
            self._format_address(filing["offices"]["recordsOffice"]["deliveryAddress"])
            self._format_address(filing["offices"]["recordsOffice"]["mailingAddress"])
        if filing.get("shareStructure", {}).get("shareClasses", None):
            filing["shareClasses"] = filing["shareStructure"]["shareClasses"]
            filing["resolutions"] = self._format_resolution_dates(filing["shareStructure"].get("resolutionDates", []))

    def _format_receiver_data(self, filing):
        if self._filing.filing_type == "appointReceiver":
            new_receivers = filing.get("appointReceiver").get("parties", [])
            filing["newReceivers"] = self._format_receiver_dates(new_receivers)

        if self._filing.filing_type == "ceaseReceiver":
            ceased_receivers = filing.get("ceaseReceiver").get("parties", [])
            filing["ceasedReceivers"] = self._format_receiver_dates(ceased_receivers)

        all_receivers = PartyRole.get_party_roles(self._business.id,
                                                  datetime.utcnow().date(),
                                                  PartyRole.RoleTypes.RECEIVER.value)
        current_receivers = []  # Initialize the receivers list
        for receiver in all_receivers:
            if receiver.cessation_date is None:
                receiver_json = receiver.party.json
                receiver_json["appointmentDate"] = receiver.appointment_date.strftime(OUTPUT_DATE_FORMAT)
                receiver_json["cessationDate"] = receiver.cessation_date.strftime(
                    OUTPUT_DATE_FORMAT) if receiver.cessation_date else None
                current_receivers.append(receiver_json)
        filing["currentReceivers"] = current_receivers

    def _format_receiver_dates(self, receivers):
        for receiver in receivers:
            for role in receiver["roles"]:
                if role.get("appointmentDate"):
                    appointment_date = LegislationDatetime.as_legislation_timezone_from_date_str(
                        role["appointmentDate"])
                    receiver["appointmentDate"] = appointment_date.strftime(OUTPUT_DATE_FORMAT)
                if role.get("cessationDate"):
                    cessation_date = LegislationDatetime.as_legislation_timezone_from_date_str(
                        role["cessationDate"])
                    receiver["cessationDate"] = cessation_date.strftime(OUTPUT_DATE_FORMAT)
        return receivers

    def _format_incorporation_data(self, filing):
        self._format_address(filing["incorporationApplication"]["offices"]["registeredOffice"]["deliveryAddress"])
        self._format_address(filing["incorporationApplication"]["offices"]["registeredOffice"]["mailingAddress"])
        if "recordsOffice" in filing["incorporationApplication"]["offices"]:
            self._format_address(filing["incorporationApplication"]["offices"]["recordsOffice"]["deliveryAddress"])
            self._format_address(filing["incorporationApplication"]["offices"]["recordsOffice"]["mailingAddress"])
        self._format_directors(filing["incorporationApplication"]["parties"])
        # create helper lists
        filing["nameRequest"] = filing["incorporationApplication"].get("nameRequest")
        filing["listOfTranslations"] = filing["incorporationApplication"].get("nameTranslations", [])
        filing["offices"] = filing["incorporationApplication"]["offices"]
        filing["parties"] = filing["incorporationApplication"]["parties"]
        if filing["incorporationApplication"].get("shareClasses", None):
            filing["shareClasses"] = filing["incorporationApplication"]["shareClasses"]
        elif "shareStructure" in filing["incorporationApplication"]:
            filing["shareClasses"] = filing["incorporationApplication"]["shareStructure"]["shareClasses"]

        if cooperative := filing["incorporationApplication"].get("cooperative", None):
            cooperative["associationTypeName"] = \
                ASSOCIATION_TYPE_DESC.get(cooperative["cooperativeAssociationType"], "")

    def _set_party_name(self, parties):
        for party in parties:
            party["officer"]["name"] = self._get_party_name(party)

    def _format_registration_data(self, filing):
        with suppress(KeyError):
            self._format_address(filing["registration"]["offices"]["businessOffice"]["deliveryAddress"])
        with suppress(KeyError):
            self._format_address(filing["registration"]["offices"]["businessOffice"]["mailingAddress"])
        self._format_directors(filing["registration"]["parties"])
        self._set_party_name(filing["registration"]["parties"])

        start_date = LegislationDatetime.as_legislation_timezone_from_date_str(filing["registration"]["startDate"])
        filing["registration"]["startDate"] = start_date.strftime(OUTPUT_DATE_FORMAT)

    def _format_name_change_data(self, filing):
        meta_data = self._filing.meta_data or {}
        from_legal_name = ""
        to_legal_name = ""
        if self._filing.filing_type == "alteration":
            from_legal_name = meta_data.get("alteration", {}).get("fromLegalName")
            to_legal_name = meta_data.get("alteration", {}).get("toLegalName")
        if self._filing.filing_type == "correction":
            from_legal_name = meta_data.get("correction", {}).get("fromLegalName")
            to_legal_name = meta_data.get("correction", {}).get("toLegalName")
            corrected_on = LegislationDatetime.as_legislation_timezone(
                self._filing.payment_completion_date or self._filing.filing_date)
            filing["correctedOn"] = corrected_on.strftime(OUTPUT_DATE_FORMAT)
        if self._filing.filing_type == "specialResolution" and "changeOfName" in meta_data.get("legalFilings", []):
            from_legal_name = meta_data.get("changeOfName", {}).get("fromLegalName")
            to_legal_name = meta_data.get("changeOfName", {}).get("toLegalName")
        filing["fromLegalName"] = from_legal_name
        filing["toLegalName"] = to_legal_name

    def _format_certificate_of_restoration_data(self, filing):
        meta_data = self._filing.meta_data or {}
        filing["fromLegalName"] = meta_data.get("restoration", {}).get("fromLegalName")
        filing["toLegalName"] = meta_data.get("restoration", {}).get("toLegalName")
        if expiry_date_str := meta_data.get("restoration", {}).get("expiry"):
            expiry_date = LegislationDatetime.as_legislation_timezone_from_date_str(expiry_date_str)
            filing["restoration_expiry_date"] = expiry_date.strftime(OUTPUT_DATE_FORMAT)
        if self._filing.filing_sub_type == "limitedRestorationToFull":
            business_previous_restoration_expiry = \
                VersionedBusinessDetailsService.find_last_value_from_business_revision(self._filing,
                                                                                       is_restoration_expiry_date=True)
            restoration_expiry_datetime = LegislationDatetime.as_legislation_timezone(
                business_previous_restoration_expiry.restoration_expiry_date)
            filing["previous_restoration_expiry_date"] = restoration_expiry_datetime.strftime(OUTPUT_DATE_FORMAT)

        business_dissolution = VersionedBusinessDetailsService.find_last_value_from_business_revision(
            self._filing, is_dissolution_date=True)
        filing["formatted_dissolution_date"] = \
            LegislationDatetime.format_as_report_string(business_dissolution.dissolution_date)

    def _format_dissolution_data(self, filing):
        if self._business.legal_type in ["SP", "GP"] and filing["dissolution"]["dissolutionType"] == "voluntary":
            filing["dissolution"]["dissolution_date_str"] = LegislationDatetime. \
                as_legislation_timezone_from_date_str(filing["dissolution"]["dissolutionDate"]). \
                strftime(OUTPUT_DATE_FORMAT)
        self._format_directors(filing["dissolution"]["parties"])
        filing["parties"] = filing["dissolution"]["parties"]

    def _format_restoration_data(self, filing):
        filing["nameRequest"] = filing["restoration"].get("nameRequest")
        filing["parties"] = filing["restoration"].get("parties")
        filing["offices"] = filing["restoration"]["offices"]
        if self._filing.meta_data:  # available when filing is COMPLETED
            filing["fromLegalName"] = self._filing.meta_data.get("restoration", {}).get("fromLegalName")
        else:
            filing["fromLegalName"] = self._business.legal_name

        if relationships := filing["restoration"].get("relationships"):
            filing["relationshipsDesc"] = ", ".join(relationships)

        approval_type = filing["restoration"].get("approvalType")
        filing["approvalType"] = approval_type
        if approval_type == "courtOrder":
            filing["courtOrder"] = filing["restoration"].get("courtOrder")
        else:
            filing["applicationDate"] = filing["restoration"].get("applicationDate", "Not Applicable")
            filing["noticeDate"] = filing["restoration"].get("noticeDate", "Not Applicable")

        if self._filing.transaction_id:  # available when filing is COMPLETED
            business_dissolution = VersionedBusinessDetailsService.find_last_value_from_business_revision(
                self._filing, is_dissolution_date=True)
            filing["dissolutionLegalName"] = business_dissolution.legal_name
        else:
            filing["dissolutionLegalName"] = self._business.legal_name

        if expiry_date := filing["restoration"].get("expiry"):
            expiry_date = LegislationDatetime.as_legislation_timezone_from_date_str(expiry_date)
            filing["restoration_expiry_date"] = LegislationDatetime.format_as_report_expiry_string_1159(expiry_date)

    def _format_consent_continuation_amalgamation_out_data(self, filing):
        cco = ConsentContinuationOut.get_by_filing_id(self._filing.id)

        country = pycountry.countries.get(alpha_2=cco.foreign_jurisdiction)
        region = None
        if cco.foreign_jurisdiction_region and cco.foreign_jurisdiction_region != "FEDERAL":
            region = pycountry.subdivisions.\
                get(code=f"{cco.foreign_jurisdiction}-{cco.foreign_jurisdiction_region}")
        filing["jurisdiction"] = region.name if region else country.name

        expiry_date = LegislationDatetime.as_legislation_timezone(cco.expiry_date)
        filing["cco_expiry_date"] = expiry_date.strftime(OUTPUT_DATE_FORMAT)

        filing["offices"] = VersionedBusinessDetailsService.\
            get_office_revision(self._filing.id, self._filing.transaction_id, self._business.id)

        with suppress(KeyError):
            self._format_address(filing["offices"]["registeredOffice"]["deliveryAddress"])
        with suppress(KeyError):
            self._format_address(filing["offices"]["registeredOffice"]["mailingAddress"])

    def _format_agm_extension_data(self, filing):
        from legal_api.services.filings.validations.agm_extension import get_original_agm_deadline
        meta_data = self._filing.meta_data or {}
        filing["is_first_agm"] = meta_data.get("agmExtension", {}).get("isFirstAgm", "")
        filing["agm_year"] = meta_data.get("agmExtension", {}).get("year", "")
        filing["is_final_agm"] = meta_data.get("agmExtension", {}).get("isFinalExtension", "")

        number_words = ["one", "two", "three", "four", "five", "six"]
        duration_numeric = meta_data.get("agmExtension", {}).get("extensionDuration", "")
        filing["duration_numeric"] = duration_numeric
        filing["duration_spelling"] = number_words[int(duration_numeric) - 1]

        if filing["is_first_agm"]:
            # Check if this is first extension or subsequent extension for first AGM
            has_ext_req_for_agm_year = meta_data.get("agmExtension", {}).get("extReqForAgmYear", False)

            if not has_ext_req_for_agm_year:
                # First extension for first AGM - calculate from founding date
                original_date = get_original_agm_deadline(self._business, meta_data.get("agmExtension", {}))
                filing["original_agm_date"] = original_date.strftime(OUTPUT_DATE_FORMAT)
            else:
                # Subsequent extension for first AGM - use expireDateCurrExt
                expire_date_current_string = meta_data.get("agmExtension", {}).get("expireDateCurrExt", "")
                date_current_obj = LegislationDatetime.as_legislation_timezone_from_date_str(expire_date_current_string)
                filing["original_agm_date"] = date_current_obj.strftime(OUTPUT_DATE_FORMAT)
        else:
            # Check if this is first extension or subsequent extension for subsequent AGM
            has_ext_req_for_agm_year = meta_data.get("agmExtension", {}).get("extReqForAgmYear", False)

            if not has_ext_req_for_agm_year:
                # First extension for subsequent AGM - calculate from prev_agm_ref_date
                original_date = get_original_agm_deadline(self._business, meta_data.get("agmExtension", {}))
                # An extension granted before the December 31 limit ends later than that limit allows,
                # so its letter keeps the previous AGM date plus 15 months.
                expire_date_approved_string = meta_data.get("agmExtension", {}).get("expireDateApprovedExt", "")
                if expire_date_approved_string and (
                    LegislationDatetime.as_legislation_timezone_from_date_str(expire_date_approved_string).date()
                    > original_date + relativedelta(months=int(duration_numeric))
                ):
                    prev_agm_ref_date_str = meta_data.get("agmExtension", {}).get("prevAgmRefDate", "")
                    prev_agm_ref_date = LegislationDatetime.as_legislation_timezone_from_date_str(prev_agm_ref_date_str)
                    original_date = prev_agm_ref_date + relativedelta(months=15)
                filing["original_agm_date"] = original_date.strftime(OUTPUT_DATE_FORMAT)
            else:
                # Subsequent extension for subsequent AGM - use expireDateCurrExt
                expire_date_current_string = meta_data.get("agmExtension", {}).get("expireDateCurrExt", "")
                date_current_obj = LegislationDatetime.as_legislation_timezone_from_date_str(expire_date_current_string)
                filing["original_agm_date"] = date_current_obj.strftime(OUTPUT_DATE_FORMAT)

        if expire_date_approved_string := meta_data.get("agmExtension", {}).get("expireDateApprovedExt", ""):
            date_approved_obj = LegislationDatetime.as_legislation_timezone_from_date_str(expire_date_approved_string)
            filing["extended_agm_date"] = date_approved_obj.strftime(OUTPUT_DATE_FORMAT)

        filing["offices"] = VersionedBusinessDetailsService.\
            get_office_revision(self._filing.id, self._filing.transaction_id, self._business.id)
        with suppress(KeyError):
            self._format_address(filing["offices"]["registeredOffice"]["mailingAddress"])

    def _format_agm_extension_request_data(self, filing):
        """Set the request detail and the outcome of the AGM Extension Request.

        The request is rendered while it waits for staff and once it is declined, so the detail comes from the
        filing json rather than the meta data the filer writes on completion.
        """
        agm_extension = filing.get("agmExtension", {})
        filing["is_first_agm"] = agm_extension.get("isFirstAgm", False)
        filing["agm_year"] = agm_extension.get("year", "")
        filing["ext_req_for_agm_year"] = agm_extension.get("extReqForAgmYear", False)
        filing["prev_agm_ref_date"] = Report._format_report_date(agm_extension.get("prevAgmRefDate"))
        filing["expire_date_curr_ext"] = Report._format_report_date(agm_extension.get("expireDateCurrExt"))

        filing["decline_reason"] = ""
        filing["extended_agm_date"] = ""
        if self._filing.status == Filing.Status.REJECTED.value:
            # the staff comment is free text, so it is shown as written with its line breaks kept
            review_result = ReviewResult.get_last_review_result(self._filing.id)
            filing["decline_reason"] = ((review_result.comments if review_result else None) or "").strip()
        elif self._filing.status in (Filing.Status.APPROVED.value,
                                     Filing.Status.PAID.value,
                                     Filing.Status.COMPLETED.value):
            meta_agm_extension = (self._filing.meta_data or {}).get("agmExtension", {})
            filing["extended_agm_date"] = Report._format_report_date(
                agm_extension.get("expireDateApprovedExt") or meta_agm_extension.get("expireDateApprovedExt"))

    @staticmethod
    def _format_report_date(date_str: str | None) -> str:
        """Return the date string in the report's date format, or an empty string."""
        if not date_str:
            return ""
        return LegislationDatetime.as_legislation_timezone_from_date_str(date_str).strftime(OUTPUT_DATE_FORMAT)

    def _format_agm_location_change_data(self, filing):
        agm_location = filing.get("agmLocationChange", {}).get("agmLocation", "")

        if isinstance(agm_location, dict):
            country_code = agm_location.get("country", "")
            country = pycountry.countries.get(alpha_2=country_code)
            region_code = agm_location.get("region")
            region = None

            if region_code:
                if country_code in ("CA", "US"):
                    subdivision = pycountry.subdivisions.get(
                        code=f"{country_code}-{region_code}"
                    )
                    region = subdivision.name if subdivision else region_code
                else:
                    region = region_code

            location_parts = [
                agm_location.get("city"),
                region,
                country.name if country else country_code,
            ]
            filing["location"] = ", ".join(part for part in location_parts if part)
        else:
            filing["location"] = agm_location

        filing["agm_year"] = filing.get("agmLocationChange", {}).get("year", "")

        filing["offices"] = VersionedBusinessDetailsService.\
            get_office_revision(self._filing.id, self._filing.transaction_id, self._business.id)

        with suppress(KeyError):
            self._format_address(filing["offices"]["registeredOffice"]["mailingAddress"])

    def _format_alteration_data(self, filing):
        # Get current list of translations in alteration. None if it is deletion
        if "nameTranslations" in filing["alteration"]:
            filing["listOfTranslations"] = filing["alteration"].get("nameTranslations", [])
            if self._filing.transaction_id:
                # Get previous translations for deleted translations. No record created in version for deletions
                filing["previousNameTranslations"] = (
                    VersionedBusinessDetailsService.get_name_translations_before_revision(
                        self._filing.transaction_id,
                        self._business.id))
            else:
                filing["previousNameTranslations"] = [alias.json for alias in self._business.aliases.all()]
        if filing["alteration"].get("shareStructure", None):
            filing["shareClasses"] = filing["alteration"]["shareStructure"].get("shareClasses", [])
            filing["resolutions"] = self._format_resolution_dates(
                filing["alteration"]["shareStructure"].get("resolutionDates", [])
            )

        to_legal_name = None
        if self._filing.status in (Filing.Status.COMPLETED, Filing.Status.CORRECTED):
            meta_data = self._filing.meta_data or {}
            prev_legal_type = meta_data.get("alteration", {}).get("fromLegalType")
            new_legal_type = meta_data.get("alteration", {}).get("toLegalType")
            prev_legal_name = meta_data.get("alteration", {}).get("fromLegalName")
            to_legal_name = meta_data.get("alteration", {}).get("toLegalName")
        else:
            prev_legal_type = filing.get("business").get("legalType")
            new_legal_type = filing.get("alteration").get("business").get("legalType")
            prev_legal_name = filing.get("business").get("legalName")
            identifier = filing.get("business").get("identifier")
            name_request_json = filing.get("alteration").get("nameRequest", {})
            if name_request_json and not (to_legal_name := name_request_json.get("legalName")):
                to_legal_name = Business.generate_numbered_legal_name(new_legal_type, identifier)

        if prev_legal_name and to_legal_name and prev_legal_name != to_legal_name:
            filing["previousLegalName"] = prev_legal_name
            filing["newLegalName"] = to_legal_name
        filing["nameRequest"] = filing.get("alteration").get("nameRequest", {})
        filing["provisionsRemoved"] = filing.get("alteration").get("provisionsRemoved")

        filing["previousLegalType"] = prev_legal_type
        filing["newLegalType"] = new_legal_type
        filing["previousLegalTypeDescription"] = self._get_legal_type_description(prev_legal_type)\
            if prev_legal_type else None
        filing["newLegalTypeDescription"] = self._get_legal_type_description(new_legal_type)\
            if new_legal_type else None

    def _format_amalgamation_data(self, filing):
        amalgamation = filing["amalgamationApplication"]

        filing["nameRequest"] = amalgamation.get("nameRequest", {})
        filing["listOfTranslations"] = amalgamation.get("nameTranslations", [])
        filing["contactPoint"] = amalgamation.get("contactPoint", {})
        filing["courtApproval"] = amalgamation.get("courtApproval")
        filing["incorporationAgreement"] = amalgamation.get("incorporationAgreement", {})

        self._set_amalgamating_businesses(filing)
        filing["offices"] = amalgamation.get("offices", {})
        filing["parties"] = amalgamation["parties"]
        filing["shareClasses"] = amalgamation.get("shareStructure", {}).get("shareClasses", [])
        filing["resolutions"] = self._format_resolution_dates(
            amalgamation.get("shareStructure", {}).get("resolutionDates", [])
        )

        if cooperative := amalgamation.get("cooperative"):
            cooperative["associationTypeName"] = \
                ASSOCIATION_TYPE_DESC.get(cooperative.get("cooperativeAssociationType"), "")

        # Formatting addresses for registered and records office
        if "registeredOffice" in filing["offices"]:
            self._format_address(filing["offices"]["registeredOffice"]["deliveryAddress"])
            self._format_address(filing["offices"]["registeredOffice"]["mailingAddress"])
        if "recordsOffice" in filing["offices"]:
            self._format_address(filing["offices"]["recordsOffice"]["deliveryAddress"])
            self._format_address(filing["offices"]["recordsOffice"]["mailingAddress"])

        # Formatting parties
        self._format_directors(filing["parties"])

    def _format_certificate_of_amalgamation_data(self, filing):
        self._set_amalgamating_businesses(filing)

    def _format_notice_of_withdrawal_data(self, filing):
        withdrawn_filing_id = filing["noticeOfWithdrawal"]["filingId"]
        withdrawn_filing = Filing.find_by_id(withdrawn_filing_id)
        formatted_withdrawn_filing_type = FilingMeta.get_display_name(
            withdrawn_filing.filing_json["filing"]["business"]["legalType"],
            withdrawn_filing.filing_type,
            withdrawn_filing.filing_sub_type
        )
        filing["withdrawnFilingType"] = formatted_withdrawn_filing_type
        withdrawn_filing_date = LegislationDatetime.as_legislation_timezone(withdrawn_filing.effective_date)
        filing["withdrawnFilingEffectiveDate"] = LegislationDatetime.format_as_report_string(withdrawn_filing_date)

    def _set_amalgamating_businesses(self, filing):
        ting_businesses = []
        # Determine the source filing for amalgamating businesses
        if filing.get("correction"):
            amalgamation = self._business.amalgamation.first()
            amalgamating_businesses_revision = AmalgamatingBusiness.get_revision(
                self._filing.transaction_id, amalgamation.id
            )
            amalgamating_businesses = []
            for ting_business in amalgamating_businesses_revision:
                ting = {}
                if ting_business.foreign_jurisdiction:
                    ting["foreignJurisdiction"] = {
                        "country": ting_business.foreign_jurisdiction,
                        "region": ting_business.foreign_jurisdiction_region
                    }
                    ting["legalName"] = ting_business.foreign_name
                    ting["identifier"] = ting_business.foreign_identifier
                elif ting_business.colin_identifier:
                    ting["identifier"] = ting_business.colin_identifier
                else:
                    _ting = Business.find_by_internal_id(ting_business.business_id)
                    ting["identifier"] = _ting.identifier

                amalgamating_businesses.append(ting)
        else:
            amalgamating_businesses = filing.get("amalgamationApplication", {}).get("amalgamatingBusinesses", [])

        for amalgamating_business in amalgamating_businesses:
            identifier = amalgamating_business.get("identifier")
            ting_business = None
            foreign_name = None
            if foreign_jurisdiction := amalgamating_business.get("foreignJurisdiction"):
                foreign_name = amalgamating_business.get("legalName")
            else:
                # a LEAR business, or a COLIN business not loaded in LEAR (no LEAR row)
                ting_business = self._get_versioned_amalgamating_business(identifier)
            amalgamated_businesses_info = get_formatted_amalg_business_data(identifier,
                                                                            foreign_name,
                                                                            (foreign_jurisdiction or {}).get("country"),
                                                                            (foreign_jurisdiction or {}).get("region"),
                                                                            ting_business)
            ting_businesses.append(amalgamated_businesses_info)

        filing["amalgamatingBusinesses"] = ting_businesses

    def _get_versioned_amalgamating_business(self, identifier):
        # until TED business is created, get it from business table
        ting_business = Business.find_by_identifier(identifier)
        if ting_business and self._filing.transaction_id:
            # get TING business from version
            # when TED is dissolved by staff (with court order) and TING is restored, user can modify TING data
            # which should not be reflected here
            ting_business = VersionedBusinessDetailsService.get_business_revision_obj(
                self._filing, ting_business.id)
        return ting_business

    def _format_change_of_registration_data(self, filing, filing_type):  # noqa: PLR0912, PLR0915
        prev_completed_filing = Filing.get_previous_completed_filing(self._filing)
        versioned_business = VersionedBusinessDetailsService.\
            get_business_revision_obj(prev_completed_filing, self._business.id)

        # Change of Name
        prev_legal_name = versioned_business.legal_name
        name_request_json = filing.get(filing_type).get("nameRequest")
        filing["nameRequest"] = name_request_json
        if name_request_json:
            to_legal_name = name_request_json.get("legalName")
            if prev_legal_name and to_legal_name and prev_legal_name != to_legal_name:
                filing["previousLegalName"] = prev_legal_name
                filing["newLegalName"] = to_legal_name

        # Change of Nature of Business
        prev_naics_description = versioned_business.naics_description
        naics_json = filing.get(filing_type).get("business", {}).get("naics")
        if naics_json:
            to_naics_description = naics_json.get("naicsDescription")
            if prev_naics_description and to_naics_description and prev_naics_description != to_naics_description:
                filing["newNaicsDescription"] = to_naics_description

        # Change of start date
        if filing_type == "correction":
            prev_start_date = versioned_business.start_date
            new_start_date_str = filing.get(filing_type).get("startDate")
            if new_start_date_str != LegislationDatetime.format_as_legislation_date(prev_start_date):
                filing["newStartDate"] = new_start_date_str

        # Change of Address
        if business_office := filing.get(filing_type).get("offices", {}).get("businessOffice"):
            filing["offices"] = {}
            filing["offices"]["businessOffice"] = business_office
            offices_json = VersionedBusinessDetailsService.get_office_revision(
                prev_completed_filing.id,
                prev_completed_filing.transaction_id,
                self._filing.business_id)
            filing["offices"]["businessOffice"]["mailingAddress"]["changed"] = \
                self._compare_address(business_office.get("mailingAddress"),
                                      offices_json["businessOffice"]["mailingAddress"])
            filing["offices"]["businessOffice"]["deliveryAddress"]["changed"] = \
                self._compare_address(business_office.get("deliveryAddress"),
                                      offices_json["businessOffice"]["deliveryAddress"])
            filing["offices"]["businessOffice"]["changed"] = \
                filing["offices"]["businessOffice"]["mailingAddress"]["changed"]\
                or filing["offices"]["businessOffice"]["deliveryAddress"]["changed"]
            with suppress(KeyError):
                self._format_address(filing[filing_type]["offices"]["businessOffice"]["deliveryAddress"])
            with suppress(KeyError):
                self._format_address(filing[filing_type]["offices"]["businessOffice"]["mailingAddress"])

        # Change of party
        if filing.get(filing_type).get("parties"):
            filing["parties"] = filing.get(filing_type).get("parties")
            self._format_directors(filing["parties"])
            filing["partyChange"] = False
            filing["newParties"] = []
            parties_to_edit = []
            for party in filing.get("parties"):
                if party["officer"].get("id"):
                    parties_to_edit.append(str(party["officer"].get("id")))
                    prev_party =\
                        VersionedBusinessDetailsService.get_party_revision(
                            prev_completed_filing, party["officer"].get("id"))
                    prev_party_json = VersionedBusinessDetailsService.party_revision_json(
                        prev_completed_filing.transaction_id, prev_party, True)
                    if self._has_party_name_change(prev_party_json, party):
                        party["nameChanged"] = True
                        party["previousName"] = self._get_party_name(prev_party_json)
                        filing["partyChange"] = True
                    if self._compare_address(party.get("mailingAddress"), prev_party_json.get("mailingAddress")):
                        party["mailingAddress"]["changed"] = True
                        filing["partyChange"] = True
                    if self._compare_address(party.get("deliveryAddress"), prev_party_json.get("deliveryAddress")):
                        party["deliveryAddress"]["changed"] = True
                        filing["partyChange"] = True
                elif [
                    role for role in party.get("roles", []) if role["roleType"].lower() in [
                        PartyRole.RoleTypes.PARTNER.value,
                        PartyRole.RoleTypes.PROPRIETOR.value]
                ]:
                    filing["newParties"].append(party)

            existing_party_json = VersionedBusinessDetailsService.get_party_role_revision(
                prev_completed_filing, self._business.id, True)
            parties_deleted = [p for p in existing_party_json if p["officer"]["id"] not in parties_to_edit]
            filing["ceasedParties"] = parties_deleted

    def _format_certificate_of_continuation_in_data(self, filing):
        if filing.get("correction"):
            continuation_in = VersionedBusinessDetailsService.get_jurisdiction_revision(
                self._filing.transaction_id, self._business.id)
            filing["prevJurisdictionLegalName"] = continuation_in.get("legalName")
        else:
            continuation_in = self._filing.meta_data.get("continuationIn")
            filing["prevJurisdictionLegalName"] = filing["continuationIn"].get("foreignJurisdiction").get("legalName")

        country_code = continuation_in["country"]
        region_code = continuation_in["region"]

        country = pycountry.countries.get(alpha_2=country_code)
        region = None
        if region_code and region_code.upper() != "FEDERAL":
            region = pycountry.subdivisions.get(code=f"{country_code}-{region_code}")
        filing["jurisdiction"] = region.name if region else country.name

    def _format_continuation_in_data(self, filing):
        self._format_address(filing["continuationIn"]["offices"]["registeredOffice"]["deliveryAddress"])
        self._format_address(filing["continuationIn"]["offices"]["registeredOffice"]["mailingAddress"])
        if "recordsOffice" in filing["continuationIn"]["offices"]:
            self._format_address(filing["continuationIn"]["offices"]["recordsOffice"]["deliveryAddress"])
            self._format_address(filing["continuationIn"]["offices"]["recordsOffice"]["mailingAddress"])
        self._format_directors(filing["continuationIn"]["parties"])
        # create helper lists
        filing["nameRequest"] = filing["continuationIn"].get("nameRequest")
        filing["listOfTranslations"] = filing["continuationIn"].get("nameTranslations", [])
        filing["offices"] = filing["continuationIn"]["offices"]
        filing["parties"] = filing["continuationIn"]["parties"]
        if filing["continuationIn"].get("shareClasses", None):
            filing["shareClasses"] = filing["continuationIn"]["shareClasses"]
        elif "shareStructure" in filing["continuationIn"]:
            filing["shareClasses"] = filing["continuationIn"]["shareStructure"]["shareClasses"]

        # set expro business
        if filing["continuationIn"].get("business"):
            filing["exproBusiness"] = filing["continuationIn"]["business"]
            # format founding date
            founding_date_str = filing["exproBusiness"]["foundingDate"]
            founding_date_datetime = datetime.fromisoformat(founding_date_str)
            founding_date = LegislationDatetime.as_legislation_timezone(founding_date_datetime)
            filing["exproBusiness"]["formattedFoundingDate"] = founding_date.strftime(OUTPUT_DATE_FORMAT)

        filing["authorization"] = filing["continuationIn"].get("authorization")
        filing["foreignJurisdiction"] = filing["continuationIn"].get("foreignJurisdiction")

        # set foreign jurisdiction region and country name
        foreign_jurisdiction = filing["continuationIn"].get("foreignJurisdiction")
        region_code = None
        if filing.get("continuationIn").get("foreignJurisdiction").get("region"):
            region_code = foreign_jurisdiction["region"]
        country_code = foreign_jurisdiction["country"]
        country = pycountry.countries.get(alpha_2=country_code)
        region = None
        if region_code and region_code.upper() != "FEDERAL":
            region = pycountry.subdivisions.get(code=f"{country_code}-{region_code}")
            filing["foreignJurisdiction"]["region"] = region.name if region_code else ""
        filing["foreignJurisdiction"]["country"] = country.name

        # format incorporation date
        incorp_date = \
            LegislationDatetime.as_legislation_timezone_from_date_str(foreign_jurisdiction.get("incorporationDate"))
        filing["foreignJurisdiction"]["incorporationDate"] = incorp_date.strftime(OUTPUT_DATE_FORMAT)

    @staticmethod
    def _get_party_name(party_json):
        party_name = ""
        if party_json.get("officer").get("partyType") == "person":
            last_name = party_json["officer"].get("lastName")
            first_name = party_json["officer"].get("firstName", "")
            middle_name = party_json["officer"].get("middleName", party_json["officer"].get("middleInitial", ""))
            if not middle_name and not first_name:
                party_name = f"{last_name}"
            else:
                party_name = f"{last_name}, {first_name} {middle_name}"
        elif party_json.get("officer").get("partyType") == "organization":
            party_name = party_json["officer"].get("organizationName")
        return party_name

    @staticmethod
    def _has_party_name_change(prev_party_json, current_party_json):
        changed = False
        officer = current_party_json.get("officer")
        prev_officer = prev_party_json.get("officer")

        if officer.get("partyType") != prev_officer.get("partyType"):
            # This is not a common scenario, adding it for migrated data
            changed = True
        elif officer.get("partyType") == "person":
            middle_name = officer.get("middleName", officer.get("middleInitial")) or ""
            if (
                (prev_officer.get("firstName") or "").upper() != (officer.get("firstName") or "").upper() or
                (prev_officer.get("middleName") or "").upper() != middle_name.upper() or
                prev_officer.get("lastName").upper() != officer.get("lastName").upper()
            ):
                changed = True
        elif (
            officer.get("partyType") == "organization" and
            prev_officer.get("organizationName").upper() != officer.get("organizationName").upper()
        ):
            changed = True
        return changed

    @staticmethod
    def _compare_address(new_address, existing_address):
        if not new_address and not existing_address:
            return False
        if new_address and not existing_address:
            return True
        if not new_address:
            return False  # optional address omitted from the filing: nothing to compare

        changed = False
        excluded_keys = ["addressCountryDescription", "addressType", "addressCountry"]
        for key in existing_address:
            if (
                key not in excluded_keys and
                (new_address.get(key, "") or "") != (existing_address.get(key) or "")
            ):
                changed = True
        return changed

    @staticmethod
    def _delivery_same_as_mailing(address1: dict, address2: dict) -> bool:
        """Evaluate if delivery address is the same as the mailing address."""
        if not address1 and not address2:
            return True
        if (not address1 and address2) or (address1 and not address2):
            return False
        if (
            address1.get("postalCode", "") != address2.get("postalCode", "") or
            address1.get("addressCity", "") != address2.get("addressCity", "") or
            address1.get("addressRegion", "") != address2.get("addressRegion", "") or
            address1.get("streetAddress", "") != address2.get("streetAddress", "")
        ):
            return False
        return (
            address1.get("addressCountry", "") == address2.get("addressCountry", "") and
            address1.get("deliveryInstructions", "") == address2.get("deliveryInstructions", "") and
            address1.get("streetAddressAdditional", "") == address2.get("streetAddressAdditional", "")
        )

    @staticmethod
    def _get_legal_type_description(legal_type):
        corp_type = CorpType.find_by_id(legal_type)
        return corp_type.full_desc if corp_type else None

    def _format_correction_data(self, filing):
        current_app.logger.info(f"FORMATTING CORRECTION DATA")
        current_app.logger.info(f"FILING: {filing}")
        if bool(filing.get("correction", {}).get("commentOnly", False)) or \
           bool(filing.get("header", {}).get("correctionBenStatement", False)):
            return
        if self._business.legal_type in ["SP", "GP"]:
            self._format_change_of_registration_data(filing, "correction")
        else:
            prev_completed_filing = Filing.get_previous_completed_filing(self._filing)
            versioned_business = VersionedBusinessDetailsService.\
                get_business_revision_obj(prev_completed_filing, self._business.id)

            self._format_name_request_data(filing, versioned_business)
            self._format_name_translations_data(filing, prev_completed_filing)
            self._format_office_data(filing, prev_completed_filing)
            self._format_party_data(filing, prev_completed_filing)
            corrected_filing_id = filing.get("correction", {}).get("correctedFilingId")
            corrected_filing = Filing.find_by_id(corrected_filing_id) if corrected_filing_id else None
            corrected_filing_type = (
                corrected_filing.filing_type
                if corrected_filing
                else filing.get("correction", {}).get("correctedFilingType")
            )
            corrected_filing_sub_type = corrected_filing.filing_sub_type if corrected_filing else None
            correction_roles = self._get_correction_roles(corrected_filing_type, corrected_filing_sub_type)
            self._format_correction_relationships_data(filing, prev_completed_filing, correction_roles)
            self._format_share_class_data(filing, prev_completed_filing)
            self._format_resolution_data(filing)
            self._format_court_order_data(filing, prev_completed_filing)

    def _format_name_request_data(self, filing, versioned_business: Business):
        name_request_json = filing.get("correction").get("nameRequest", {})
        if name_request_json:
            filing["nameRequest"] = name_request_json
            prev_legal_name = versioned_business.legal_name

            if name_request_json and not (new_legal_name := name_request_json.get("legalName")):
                new_legal_name = Business.generate_numbered_legal_name(name_request_json["legalType"],
                                                                       versioned_business.identifier)

            if new_legal_name and prev_legal_name != new_legal_name:
                filing["previousLegalName"] = prev_legal_name
                filing["newLegalName"] = new_legal_name

    def _format_name_translations_data(self, filing, prev_completed_filing: Filing):
        if "nameTranslations" in filing["correction"]:
            filing["listOfTranslations"] = filing["correction"].get("nameTranslations", [])
            versioned_name_translations = VersionedBusinessDetailsService.\
                get_name_translations_revision(prev_completed_filing.transaction_id, self._business.id)
            filing["previousNameTranslations"] = versioned_name_translations
            filing["nameTranslationsChange"] = \
                sorted([translation["name"] for translation in filing["listOfTranslations"]]) != \
                sorted([translation["name"] for translation in versioned_name_translations])

    def _format_office_data(self, filing, prev_completed_filing: Filing, filing_type="correction"):
        filing["offices"] = {}
        if offices := filing.get(filing_type).get("offices"):
            offices_json = VersionedBusinessDetailsService.get_office_revision(prev_completed_filing.id,
                                                                               prev_completed_filing.transaction_id,
                                                                               self._filing.business_id)
            if registered_office := offices.get("registeredOffice"):
                filing["offices"]["registeredOffice"] = registered_office
                filing["offices"]["registeredOffice"]["mailingAddress"]["changed"] = \
                    self._compare_address(registered_office.get("mailingAddress"),
                                          offices_json["registeredOffice"]["mailingAddress"])
                filing["offices"]["registeredOffice"]["deliveryAddress"]["changed"] = \
                    self._compare_address(registered_office.get("deliveryAddress"),
                                          offices_json["registeredOffice"]["deliveryAddress"])
                filing["offices"]["registeredOffice"]["changed"] = \
                    filing["offices"]["registeredOffice"]["mailingAddress"]["changed"] \
                    or filing["offices"]["registeredOffice"]["deliveryAddress"]["changed"]
                with suppress(KeyError):
                    self._format_address(filing["offices"]["registeredOffice"]["deliveryAddress"])
                with suppress(KeyError):
                    self._format_address(filing["offices"]["registeredOffice"]["mailingAddress"])

            if records_office := offices.get("recordsOffice"):
                filing["offices"]["recordsOffice"] = records_office
                filing["offices"]["recordsOffice"]["mailingAddress"]["changed"] = \
                    self._compare_address(records_office.get("mailingAddress"),
                                          offices_json["recordsOffice"]["mailingAddress"])
                filing["offices"]["recordsOffice"]["deliveryAddress"]["changed"] = \
                    self._compare_address(records_office.get("deliveryAddress"),
                                          offices_json["recordsOffice"]["deliveryAddress"])
                filing["offices"]["recordsOffice"]["changed"] = \
                    filing["offices"]["recordsOffice"]["mailingAddress"]["changed"] \
                    or filing["offices"]["recordsOffice"]["deliveryAddress"]["changed"]
                with suppress(KeyError):
                    self._format_address(filing["offices"]["recordsOffice"]["deliveryAddress"])
                with suppress(KeyError):
                    self._format_address(filing["offices"]["recordsOffice"]["mailingAddress"])

    def _format_party_data(self, filing, prev_completed_filing: Filing):
        filing["parties"] = filing.get("correction").get("parties", [])
        if relationships := filing.get("correction").get("relationships"):
            # map relationships to parties for pdf templates
            filing["parties"].extend([self._map_relationship_to_party(relationship) for relationship in relationships])

        if filing.get("parties"):
            self._format_directors(filing["parties"])
            filing["partyChange"] = False
            filing["newParties"] = []
            parties_to_edit = []
            for party in filing.get("parties"):
                if party_id := party["officer"].get("id"):
                    parties_to_edit.append(str(party_id))
                    prev_party =\
                        VersionedBusinessDetailsService.get_party_revision(
                            prev_completed_filing, int(party_id))
                    prev_party_json = VersionedBusinessDetailsService.party_revision_json(
                        prev_completed_filing.transaction_id, prev_party, True)
                    if self._has_party_name_change(prev_party_json, party):
                        party["nameChanged"] = True
                        party["previousName"] = self._get_party_name(prev_party_json)
                        filing["partyChange"] = True
                    if self._compare_address(party.get("mailingAddress"), prev_party_json.get("mailingAddress")):
                        party["mailingAddress"]["changed"] = True
                        filing["partyChange"] = True
                    if self._compare_address(party.get("deliveryAddress"), prev_party_json.get("deliveryAddress")):
                        party["deliveryAddress"]["changed"] = True
                        filing["partyChange"] = True
                        party["deliveryAddress"]["sameAsMailing"] = (
                            self._delivery_same_as_mailing(party.get("deliveryAddress"), party.get("mailingAddress"))
                        )
                    self._set_party_email_changed(prev_party_json, party)
                elif [role for role in party.get("roles", []) if role["roleType"].lower() in ["director"]]:
                    filing["newParties"].append(party)

            existing_party_json = VersionedBusinessDetailsService.get_party_role_revision(
                prev_completed_filing, self._business.id, True)
            parties_deleted = [p for p in existing_party_json if p["officer"]["id"] not in parties_to_edit]
            filing["ceasedParties"] = parties_deleted

    @staticmethod
    def _map_party_to_relationship(party: dict) -> dict:
        """Map a legacy party dict into the relationship schema."""
        officer = party.get("officer", {})
        return {
            "entity": {
                "identifier": officer.get("id"),
                "givenName": officer.get("firstName"),
                "middleInitial": officer.get("middleInitial") or officer.get("middleName"),
                "familyName": officer.get("lastName"),
                "businessName": officer.get("organizationName"),
                "email": officer.get("email", ""),
            },
            "deliveryAddress": party.get("deliveryAddress"),
            "mailingAddress": party.get("mailingAddress"),
            "roles": party.get("roles", []),
        }

    @staticmethod
    def _get_correction_roles(
        corrected_filing_type: str | None,
        corrected_filing_sub_type: str | None = None,
    ) -> list[PartyRole.RoleTypes]:
        """Return the party roles to format for a given corrected filing type and sub-type."""
        if not corrected_filing_type:
            return []
        return (
            CORRECTION_FILING_ROLES.get((corrected_filing_type, corrected_filing_sub_type))
            or CORRECTION_FILING_ROLES.get((corrected_filing_type, None))
            or []
        )

    @staticmethod
    def _has_relationship_name_change(prev_party_json: dict, relationship: dict) -> bool:
        """Check if a person or organization relationship's name changed compared to the previous party revision."""
        prev_officer = prev_party_json.get("officer", {})
        entity = relationship.get("entity", {})
        is_org = bool(entity.get("businessName"))
        prev_is_org = prev_officer.get("partyType") == "organization"
        if is_org != prev_is_org:
            return True
        if is_org:
            return (prev_officer.get("organizationName") or "").upper() != (entity.get("businessName") or "").upper()
        prev_middle = prev_officer.get("middleName", prev_officer.get("middleInitial")) or ""
        curr_middle = entity.get("middleInitial") or ""
        return (
            (prev_officer.get("firstName") or "").upper() != (entity.get("givenName") or "").upper()
            or prev_middle.upper() != curr_middle.upper()
            or (prev_officer.get("lastName") or "").upper() != (entity.get("familyName") or "").upper()
        )

    def _annotate_correction_relationship(
        self,
        rel: dict,
        prev_completed_filing: Filing | None,
        prev_active_ids: set[str],
    ):
        """Annotate a relationship with added, ceased, nameChanged, and address diff flags."""
        if not prev_completed_filing:
            return

        try:
            rel_id = int(rel.get("entity", {}).get("identifier", ""))
        except (ValueError, TypeError):
            rel["added"] = True
            return

        prev_party = VersionedBusinessDetailsService.get_party_revision(prev_completed_filing, rel_id)
        if not prev_party:
            rel["added"] = True
            return

        prev_party_json = VersionedBusinessDetailsService.party_revision_json(
            prev_completed_filing.transaction_id, prev_party, True
        )

        if rel.get("cessationDate") and str(rel_id) in prev_active_ids:
            rel["ceased"] = True

        if self._has_relationship_name_change(prev_party_json, rel):
            rel["nameChanged"] = True
            rel["previousName"] = self._get_party_name(prev_party_json).strip()

        mailing_address = rel.get("mailingAddress")
        mailing_changed = (
            self._compare_address(mailing_address, prev_party_json.get("mailingAddress"))
            if mailing_address else False
        )

        delivery_address = rel.get("deliveryAddress")
        delivery_changed = False
        if delivery_address:
            changed = self._compare_address(delivery_address, prev_party_json.get("deliveryAddress"))
            same_as_mail = (
                self._delivery_same_as_mailing(delivery_address, mailing_address)
                if mailing_address else False
            )
            delivery_changed = changed and not same_as_mail

        if mailing_address:
            mailing_address["changed"] = mailing_changed
        if delivery_address:
            delivery_address["changed"] = delivery_changed

    @staticmethod
    def _relationship_sort_key(rel: dict) -> str:
        """Return the case-insensitive sort key for a relationship (organization name or family name)."""
        entity = rel.get("entity", {})
        return (entity.get("businessName") or entity.get("familyName") or "").lower()

    def _format_correction_relationships_data(
        self,
        filing: dict,
        prev_completed_filing: Filing | None,
        roles: list[PartyRole.RoleTypes],
    ):
        """Format all current and ceased relationships for matching roles in correction reports."""
        if not roles:
            return

        correction = filing.get("correction", {})
        submitted_relationships = list(correction.get("relationships") or [])
        if legacy_parties := correction.get("parties"):
            submitted_relationships.extend(self._map_party_to_relationship(party) for party in legacy_parties)

        submitted_role_values = {
            role.get("roleType", "").lower().replace(" ", "_")
            for rel in submitted_relationships
            for role in rel.get("roles", [])
        }
        matched_roles = [role_type for role_type in roles if role_type.value in submitted_role_values]
        if not matched_roles:
            return

        if "effective_date" not in filing:
            self._set_dates(filing)

        prev_active_roles = (
            VersionedBusinessDetailsService.get_party_roles_at_transaction(
                prev_completed_filing.transaction_id,
                self._business.id,
            )
            if prev_completed_filing
            else []
        )

        filing["relationships"] = {}
        for role_type in matched_roles:
            db_roles = PartyRole.get_party_roles(
                self._business.id,
                end_date=None,
                role=role_type.value,
            )
            all_items = self._map_party_roles_to_relationships_json(db_roles)
            prev_active_ids = {
                str(p["id"])
                for p in prev_active_roles
                if p.get("role") == role_type.value and p.get("id") is not None
            }

            for rel in all_items:
                self._annotate_correction_relationship(rel, prev_completed_filing, prev_active_ids)

            current_items = sorted(
                [rel for rel in all_items if not rel.get("cessationDate")],
                key=self._relationship_sort_key,
            )
            ceased_items = sorted(
                [rel for rel in all_items if rel.get("cessationDate")],
                key=self._relationship_sort_key,
            )

            role_label = CORRECTION_ROLE_TITLES.get(
                role_type, f"{role_type.value.replace('_', ' ').title()}s"
            )
            filing["relationships"][role_type.value] = {
                "current": {
                    "title": f"Current {role_label} as of {filing['effective_date']}",
                    "items": current_items,
                },
                "ceased": {
                    "title": f"Ceased {role_label} as of {filing['effective_date']}",
                    "items": ceased_items,
                },
            }

    def _format_resolution_dates(self, resolution_dates: list[str | dict]) -> list[dict]:
        formatted_dates = []
        for rd in resolution_dates:
            date_str = rd.get("date") if isinstance(rd, dict) else rd
            formatted_dates.append({"date": datetime.fromisoformat(date_str).strftime(OUTPUT_DATE_FORMAT)})

        return formatted_dates

    def _format_share_class_data(self, filing, prev_completed_filing: Filing):  # pylint: disable=too-many-locals;
        if filing.get("correction").get("shareStructure") is None:
            return
        filing["shareClasses"] = filing.get("correction").get("shareStructure", {}).get("shareClasses")
        filing["resolutions"] = self._format_resolution_dates(
            filing["correction"]["shareStructure"].get("resolutionDates", []))
        filing["newShareClasses"] = []
        if filing.get("shareClasses"):
            prev_share_class_json = VersionedBusinessDetailsService.get_share_class_revision(
                prev_completed_filing.transaction_id,
                prev_completed_filing.business_id)
            prev_share_class_ids = [x["id"] for x in prev_share_class_json]

            share_class_to_edit = []
            for share_class in filing.get("shareClasses"):
                if share_class_id := share_class.get("id"):
                    if (share_class_id := str(share_class_id)) in prev_share_class_ids:
                        share_class_to_edit.append(share_class_id)
                        if self._compare_json(share_class,
                                              next(x for x in prev_share_class_json if x["id"] == share_class_id),
                                              ["id", "series", "type"]):
                            share_class["changed"] = True
                            filing["shareClassesChange"] = True

                        self._format_share_series_data(share_class, filing, prev_completed_filing)
                    else:
                        del share_class["id"]
                        filing["newShareClasses"].append(share_class)
                else:
                    filing["newShareClasses"].append(share_class)

            ceased_share_classes = [s for s in prev_share_class_json if s["id"] not in share_class_to_edit]
            filing["ceasedShareClasses"] = ceased_share_classes

    @staticmethod
    def _set_party_email_changed(prev_party_json: dict, party: dict):
        """Conditionally set value party email address changed flag for parties."""
        if not prev_party_json or not party or not prev_party_json.get("officer") or not party.get("officer"):
            return
        if party["officer"].get("email") in (None, "") and prev_party_json["officer"].get("email") in (None, ""):
            return
        if party["officer"].get("email") != prev_party_json["officer"].get("email"):
            party["emailChanged"] = True

    @staticmethod
    def _set_court_order_changed(prev_court_order: dict, court_order: dict):
        """Conditionally set value changed flags for court orders."""
        if not prev_court_order or not court_order:
            return
        if prev_court_order.get("fileNumber") != court_order.get("fileNumber"):
            court_order["fileNumberChanged"] = True
        if prev_court_order.get("effectOfOrder") != court_order.get("effectOfOrder"):
            court_order["effectOfOrderChanged"] = True
        if prev_court_order.get("orderDetails") != court_order.get("orderDetails"):
            court_order["orderDetailsChanged"] = True

    def _format_court_order_data(self, filing, prev_completed_filing: Filing):
        if filing.get("correction", {}).get("courtOrders") is None:
            return
        prev_court_order_json = {}
        filing["courtOrders"] = copy.deepcopy(filing.get("correction").get("courtOrders"))
        if filing.get("courtOrders"):
            prev_court_order_json = VersionedBusinessDetailsService.get_court_orders_revision(
                prev_completed_filing.transaction_id,
                prev_completed_filing.business_id)
        if not prev_court_order_json:
            for court_order in filing.get("courtOrders"):
                court_order["courtOrderAdded"] = True
            return
        for court_order in filing.get("courtOrders"):
            if (court_order_id := court_order.get("filingId")) and (
                prev_court_order := next(
                    (x for x in prev_court_order_json if x.get("filingId") == court_order_id),
                    None,
                )
            ):
                self._set_court_order_changed(prev_court_order, court_order)

    def _format_share_series_data(self, share_class, filing, prev_completed_filing: Filing):  # pylint: disable=too-many-locals;
        if share_class.get("series"):
            prev_share_series_json = VersionedBusinessDetailsService.get_share_series_revision(
                prev_completed_filing.transaction_id,
                share_class.get("id"))
            prev_share_series_ids = [x["id"] for x in prev_share_series_json]
            share_series_to_edit = []
            for share_series in share_class.get("series"):
                if share_series_id := share_series.get("id"):
                    if (share_series_id := str(share_series_id)) in prev_share_series_ids:
                        share_series_to_edit.append(share_series_id)
                        if self._compare_json(share_series,
                                              next(x for x in prev_share_series_json if x["id"] == share_series_id),
                                              ["id", "type"]):
                            share_series["changed"] = True
                            filing["shareClassesChange"] = True
                    else:
                        del share_series["id"]
                        filing["shareClassesChange"] = True
                else:
                    filing["shareClassesChange"] = True

            ceased_share_series = [s for s in prev_share_series_json if s["id"] not in share_series_to_edit]
            if ceased_share_series:
                filing["shareClassesChange"] = True

    def _format_resolution_data(self, filing: Filing):
        meta_data = self._filing.meta_data or {}
        filing_source = "correction"
        prev_association_type = meta_data.get(filing_source, {}).get("fromCooperativeAssociationType")
        to_association_type = meta_data.get(filing_source, {}).get("toCooperativeAssociationType")
        if prev_association_type and to_association_type and prev_association_type != to_association_type:
            filing["prevCoopAssociationType"] = ASSOCIATION_TYPE_DESC.get(prev_association_type, "")
            filing["newCoopAssociationType"] = ASSOCIATION_TYPE_DESC.get(to_association_type, "")
        filing["rulesInResolution"] = filing.get(filing_source, {}).get("rulesInResolution")
        filing["uploadNewRules"] = meta_data.get(filing_source, {}).get("uploadNewRules")
        filing["uploadNewMemorandum"] = meta_data.get(filing_source, {}).get("uploadNewMemorandum")
        filing["memorandumInResolution"] = filing.get(filing_source, {}).get("memorandumInResolution")
        if (resolution_date_str := filing.get(filing_source, {}).get("resolutionDate", None)):
            resolution_date = LegislationDatetime.as_legislation_timezone_from_date_str(resolution_date_str)
            filing[filing_source]["resolutionDate"] = resolution_date.strftime(OUTPUT_DATE_FORMAT)

    @staticmethod
    def _compare_json(new_json, existing_json, excluded_keys):
        if not new_json and not existing_json:
            return False
        if new_json and not existing_json:
            return True

        changed = False
        for key in existing_json:
            if key not in excluded_keys and (new_json.get(key, "") or "") != (existing_json.get(key) or ""):
                changed = True
        return changed

    def _format_special_resolution(self, filing):
        """For special resolutions."""
        display_name = FILINGS.get(self._filing.filing_type, {}).get("displayName")
        if isinstance(display_name, dict):
            display_name = display_name.get(self._business.legal_type)
        # coop dissolutions carry a specialResolution section alongside the dissolution filing, and
        # coop amalgamations carry the resolution inline
        if self._filing.filing_type == "specialResolution" or filing.get("specialResolution"):
            filing_source = "specialResolution"
        elif self._filing.filing_type == "amalgamationApplication":
            # surface the inline resolution as its own section — shared template parts
            # (businessDetails, resolution) resolve attributes on `specialResolution`
            amalgamation_json = filing.get("amalgamationApplication", {})
            filing["specialResolution"] = {
                key: amalgamation_json[key]
                for key in ("resolution", "resolutionDate", "signingDate", "signatory")
                if key in amalgamation_json
            }
            filing_source = "specialResolution"
        else:
            filing_source = "correction"
        filing["header"]["displayName"] = display_name
        resolution_date_str = filing.get(filing_source, {}).get("resolutionDate", None)
        signing_date_str = filing.get(filing_source, {}).get("signingDate", None)
        if resolution_date_str:
            resolution_date = LegislationDatetime.as_legislation_timezone_from_date_str(resolution_date_str)
            filing[filing_source]["resolutionDate"] = resolution_date.strftime(OUTPUT_DATE_FORMAT)
        if signing_date_str:
            signing_date = LegislationDatetime.as_legislation_timezone_from_date_str(signing_date_str)
            filing[filing_source]["signingDate"] = signing_date.strftime(OUTPUT_DATE_FORMAT)

    def _format_special_resolution_application(self, filing, filing_source):
        """For special resolutions."""
        meta_data = self._filing.meta_data or {}
        if filing_source == "alteration":
            prev_legal_name = meta_data.get("changeOfName", {}).get("fromLegalName")
            to_legal_name = meta_data.get("changeOfName", {}).get("toLegalName")
            if prev_legal_name and to_legal_name and prev_legal_name != to_legal_name:
                filing["fromLegalName"] = prev_legal_name
                filing["toLegalName"] = to_legal_name
                filing["nrNumber"] = filing.get("changeOfName").get("nameRequest", {}).get("nrNumber", None)
        elif filing_source == "correction":
            prev_legal_name = meta_data.get(filing_source, {}).get("fromLegalName")
            to_legal_name = meta_data.get(filing_source, {}).get("toLegalName")
            if prev_legal_name and to_legal_name and prev_legal_name != to_legal_name:
                filing["fromLegalName"] = prev_legal_name
                filing["toLegalName"] = to_legal_name
                filing["nrNumber"] = filing.get(filing_source).get("nameRequest", {}).get("nrNumber", None)
        self._format_resolution_data(filing)

    def _format_noa_data(self, filing):
        filing["header"] = {}
        filing["header"]["filingId"] = self._filing.id
        if self._filing.filing_type == "transition":
            has_provisions = self._filing.filing_json["filing"].get("transition", {}).get("hasProvisions")
            filing["hasProvisions"] = has_provisions

    def _format_liquidation_records_office(self, business, col):
        """Format liquidation records office from filing or fallback to active office."""
        filing_offices = (col.get("offices") or {}).get("liquidationRecordsOffice")
        if not filing_offices:
            filing_offices = {}
            if existing_office := business.offices.filter_by(office_type=OfficeType.LIQUIDATION, deactivated_date=None).first():
                for address in existing_office.addresses.all():
                    filing_offices[f"{address.address_type}Address"] = address.json

        if filing_offices:
            if mailing_address := filing_offices.get("mailingAddress"):
                self._format_address(mailing_address)
            if delivery_address := filing_offices.get("deliveryAddress"):
                self._format_address(delivery_address)

        return filing_offices

    def _format_appointed_liquidators(self, relationships_submitted, fallback_date_str):
        """Format list of newly appointed liquidators."""
        appointed = []
        for rel in relationships_submitted:
            appointed_liquidator = next(
                (r for r in rel.get("roles", []) if r.get("roleType") == "Liquidator" and not r.get("cessationDate")),
                None,
            )
            if not appointed_liquidator:
                continue

            rel["effectiveDateDisplay"] = self._format_role_effective_date_display({
                "appointmentDate": appointed_liquidator.get("appointmentDate") or fallback_date_str
            })
            rel["meta"] = appointed_liquidator.get("meta")
            appointed.append(rel)
        return appointed

    def _format_ceased_liquidators(self, relationships_submitted, fallback_date_str):
        """Format list of ceased liquidators."""
        ceased = []
        for rel in relationships_submitted:
            ceased_liquidator = next(
                (r for r in rel.get("roles", []) if r.get("roleType") == "Liquidator" and r.get("cessationDate")),
                None,
            )
            if not ceased_liquidator:
                continue

            rel_id = rel.get("entity", {}).get("identifier")
            existing_role = next(
                (
                    pr for pr in self._business.party_roles
                    if str(pr.party_id) == str(rel_id) and pr.role.lower() == "liquidator"
                ),
                None,
            ) if rel_id else None

            appoint_date_str = existing_role.appointment_date.strftime("%Y-%m-%d") if existing_role else None
            cease_date_str = ceased_liquidator.get("cessationDate") or fallback_date_str
            rel["effectiveDateDisplay"] = self._format_role_effective_date_display({
                "appointmentDate": appoint_date_str,
                "cessationDate": cease_date_str,
            })
            rel["meta"] = existing_role.meta if existing_role else None
            ceased.append(rel)
        return ceased

    def _diff_records_office_address(self, records_office, office_revision):
        """Flag changed addresses for liquidation records office."""
        liq_records = office_revision.get("liquidationRecordsOffice", {})
        mailing_changed = self._compare_address(
            liq_records.get("mailingAddress"),
            records_office.get("mailingAddress"),
        )
        delivery_changed = self._compare_address(
            liq_records.get("deliveryAddress"),
            records_office.get("deliveryAddress"),
        )
        delivery_same_as_mailing = not self._compare_address(
            records_office.get("mailingAddress"),
            records_office.get("deliveryAddress"),
        )

        if "mailingAddress" in records_office:
            records_office["mailingAddress"]["changed"] = mailing_changed
        if "deliveryAddress" in records_office:
            records_office["deliveryAddress"]["changed"] = delivery_changed and not delivery_same_as_mailing

    def _diff_relationship_address(self, prev_completed_filing, rel, relationships_at_effective_date):
        """Flag changed addresses for a single submitted relationship."""
        try:
            rel_id = int(rel.get("entity", {}).get("identifier", ""))
        except (ValueError, TypeError):
            return

        party_revision = VersionedBusinessDetailsService.get_party_revision(prev_completed_filing, rel_id)
        if not party_revision:
            return

        party_json = VersionedBusinessDetailsService.party_revision_json(
            prev_completed_filing.transaction_id, party_revision, True
        )

        mailing_address = rel.get("mailingAddress")
        mailing_changed = self._compare_address(party_json.get("mailingAddress"), mailing_address) if mailing_address else False

        delivery_address = rel.get("deliveryAddress")
        delivery_changed = False
        if delivery_address:
            changed = self._compare_address(party_json.get("deliveryAddress"), delivery_address)
            same_as_mail = not self._compare_address(mailing_address, delivery_address) if mailing_address else False
            delivery_changed = changed and not same_as_mail

        found_rel = next(
            (item for item in relationships_at_effective_date if str(item.get("entity", {}).get("identifier")) == str(rel_id)),
            None,
        )
        if found_rel:
            if "mailingAddress" in found_rel and mailing_address:
                found_rel["mailingAddress"]["changed"] = mailing_changed
            if "deliveryAddress" in found_rel and delivery_address:
                found_rel["deliveryAddress"]["changed"] = delivery_changed

    def _format_address_diffs(self, filing, col, relationships_submitted, relationships_at_effective_date):
        """Flag changed addresses for records office and liquidators against the previous filing."""
        prev_completed_filing = Filing.get_previous_completed_filing(self._filing)
        records_office = filing.get("recordsOffice", {})

        if col.get("offices"):
            office_revision = VersionedBusinessDetailsService.get_office_revision(
                prev_completed_filing.id,
                prev_completed_filing.transaction_id,
                self._business.id,
            )
            self._diff_records_office_address(records_office, office_revision)

        if relationships_submitted:
            for rel in relationships_submitted:
                self._diff_relationship_address(prev_completed_filing, rel, relationships_at_effective_date)

    def _set_liquidator_titles(self, filing, sub_type, meta_data):
        """Set reportTitle and reportDateAndTimeTitle for liquidator filings."""
        lr_report_year = meta_data.get("liquidationReportYear")
        report_title_config = {
            "appointLiquidator": "Liquidator Appointment",
            "ceaseLiquidator": "Liquidator Cessation",
            "changeAddressLiquidator": "Liquidator (or Records) Address Change",
            "intentToLiquidate": "Statement of Intent to Liquidate",
            "liquidationReport": f"{lr_report_year} Liquidation Report" if lr_report_year else "Liquidation Report",
        }
        filing["reportTitle"] = report_title_config[sub_type]

        report_date_and_time_title_config = {
            "appointLiquidator": "Appointed Date and Time:",
            "ceaseLiquidator": "Ceased Date and Time:",
            "changeAddressLiquidator": "Change Date and Time:",
            "intentToLiquidate": "Summary Date and Time:",
            "liquidationReport": "Filed Date and Time:",
        }
        filing["reportDateAndTimeTitle"] = report_date_and_time_title_config[sub_type]

    def _populate_liquidator_common_meta(self, filing, business, col, meta_data):
        """Populate common metadata flags and records office for non-liquidationReport filings."""
        if last_lr_date_str := meta_data.get("lastLiquidationReportDate"):
            last_lr_date = LegislationDatetime.as_legislation_timezone_from_date_str(last_lr_date_str)
            filing["lastLiquidationReportDate"] = last_lr_date.strftime(OUTPUT_DATE_FORMAT)

        filing["hasReceivers"] = bool(PartyRole.get_party_roles(
            business_id=business.id,
            end_date=datetime.utcnow().date(),
            role=PartyRole.RoleTypes.RECEIVER.value,
        ))

        court_order = col.get("courtOrder", {})
        filing["hasPoa"] = court_order.get("hasPlanOfArrangement", False)
        filing["courtOrderNumber"] = court_order.get("fileNumber", False)

        if commencement_date_str := meta_data.get("commencementDate"):
            commencement_date = LegislationDatetime.as_legislation_timezone_from_date_str(commencement_date_str)
            filing["commencementDate"] = commencement_date.strftime(OUTPUT_DATE_FORMAT)

        filing["recordsOffice"] = self._format_liquidation_records_office(business, col)

    def _set_liquidator_relationships(self, filing, business, sub_type, col, relationships_submitted):
        """Set relationship sections (appointed, ceased, effectiveDate) on the filing."""
        fallback_date_str = LegislationDatetime.as_legislation_timezone(self._filing.effective_date).strftime("%Y-%m-%d")
        filing["relationships"] = {}

        if sub_type in {"appointLiquidator", "intentToLiquidate"}:
            filing["relationships"]["appointed"] = {
                "title": "Appointed Liquidators",
                "items": self._format_appointed_liquidators(relationships_submitted, fallback_date_str),
            }

        if sub_type == "ceaseLiquidator":
            filing["relationships"]["ceased"] = {
                "title": "Ceased Liquidators",
                "items": self._format_ceased_liquidators(relationships_submitted, fallback_date_str),
            }

        if sub_type in {"appointLiquidator", "ceaseLiquidator", "changeAddressLiquidator"}:
            roles = PartyRole.get_party_roles(
                business.id,
                self._filing.effective_date,
                PartyRole.RoleTypes.LIQUIDATOR.value,
            )
            relationships_at_effective_date = self._map_party_roles_to_relationships_json(roles)

            if sub_type == "changeAddressLiquidator":
                self._format_address_diffs(filing, col, relationships_submitted, relationships_at_effective_date)

            filing["relationships"]["effectiveDate"] = {
                "title": f"Liquidators as of {filing['effective_date']}",
                "items": relationships_at_effective_date,
            }

    def _format_liquidator_data(self, filing):
        self._set_dates(filing)  # required to use effective_date inside this method
        business = self._business
        col = filing.get("changeOfLiquidators", {})
        meta_data = (self._filing.meta_data or {}).get("changeOfLiquidators", {})

        sub_type = col.get("type")
        filing["subType"] = sub_type

        self._set_liquidator_titles(filing, sub_type, meta_data)

        if sub_type == "liquidationReport":
            if lr_report_date_str := meta_data.get("liquidationReportDate"):
                lr_report_date = LegislationDatetime.as_legislation_timezone_from_date_str(lr_report_date_str)
                filing["liquidationReportDate"] = lr_report_date.strftime(OUTPUT_DATE_FORMAT)
            else:
                filing["liquidationReportDate"] = "Not Available"
            return  # no further data needed for liquidationReport

        self._populate_liquidator_common_meta(filing, business, col, meta_data)

        relationships_submitted = col.get("relationships", [])
        for rel in relationships_submitted:
            if "mailingAddress" in rel:
                rel["mailingAddress"] = self._format_address(rel["mailingAddress"])
            if "deliveryAddress" in rel:
                rel["deliveryAddress"] = self._format_address(rel["deliveryAddress"])

        self._set_liquidator_relationships(filing, business, sub_type, col, relationships_submitted)

    def _set_meta_info(self, filing):
        filing["environment"] = f"{self._get_environment()} FILING #{self._filing.id}".lstrip()
        # Get source
        filing["source"] = self._filing.source
        # Appears in the Description section of the PDF Document Properties as Title.
        if (
            not (title := self._filing.FILINGS[self._filing.filing_type].get("title")) and
            not (
                self._filing.filing_sub_type and
                (title := self._filing.FILINGS[self._filing.filing_type]
                 .get(self._filing.filing_sub_type, {})
                 .get("title"))
            )
        ):
            title = self._filing.filing_type
        filing["meta_title"] = "{} on {}".format(title, filing["filing_date_time"])

        # Appears in the Description section of the PDF Document Properties as Subject.
        if self._report_key == "noticeOfArticles":
            filing["meta_subject"] = f"{self._business.legal_name} ({self._business.identifier})"
        else:
            legal_name = self._filing.filing_json["filing"].get("business", {}).get("legalName", "NA")
            filing["meta_subject"] = "{} ({})".format(
                legal_name,
                self._filing.filing_json["filing"].get("business", {}).get("identifier", "NA"))

    @staticmethod
    def _get_environment():
        namespace = os.getenv("POD_NAMESPACE", "").lower()
        if namespace.endswith("dev"):
            return "DEV"
        if namespace.endswith("test"):
            return "TEST"
        return ""

    @staticmethod
    def _map_relationship_to_party(relationship):
        # FUTURE: update pdf templates to expect relationships schema and remove this
        organization_name = relationship["entity"].get("businessName")
        return {
            "officer": {
                "id": relationship["entity"].get("identifier"),
                "firstName": relationship["entity"].get("givenName"),
                "middleName": relationship["entity"].get("middleInitial"),
                "lastName": relationship["entity"].get("familyName"),
                "organizationName": organization_name,
                "partyType": "organization" if organization_name else "person",
                "email": relationship["entity"].get("email", ""),
            },
            "deliveryAddress": relationship.get("deliveryAddress"),
            "mailingAddress": relationship.get("mailingAddress"),
            "roles": relationship.get("roles", [])
        }

    @staticmethod
    def _format_role_effective_date_display(role_json: dict) -> str:
        """Format and return the effective date display string from a role dict."""
        role_json = role_json or {}

        appoint_display = None
        if appoint_str := role_json.get("appointmentDate"):
            appoint_display = LegislationDatetime.as_legislation_timezone_from_date_str(appoint_str).strftime(OUTPUT_DATE_FORMAT)

        cease_display = None
        if cease_str := role_json.get("cessationDate"):
            cease_display = LegislationDatetime.as_legislation_timezone_from_date_str(cease_str).strftime(OUTPUT_DATE_FORMAT)

        appoint_text = appoint_display or "Not Available"
        if cease_display:
            return f"{appoint_text} to<br/>{cease_display}"
        return appoint_text

    def _map_party_roles_to_relationships_json(self, party_roles: list[PartyRole]):
        formatted_rels = []
        for role in party_roles:
            p = role.json
            o = p.get("officer", {})

            if mailing_address := p.get("mailingAddress"):
                mailing_address = self._format_address(mailing_address)

            if delivery_address := p.get("deliveryAddress"):
                delivery_address = self._format_address(delivery_address)

            rel = {
                "entity": {
                    "givenName": o.get("firstName"),
                    "familyName": o.get("lastName"),
                    "identifier": f"{role.party.id}",
                    "businessName": o.get("organizationName"),
                    "alternateName": o.get("alternateName"),
                    "middleInitial": o.get("middleInitial"),
                },
                "mailingAddress": mailing_address,
                "deliveryAddress": delivery_address,
                "appointmentDate": p.get("appointmentDate"),
                "cessationDate": p.get("cessationDate"),
                "effectiveDateDisplay": self._format_role_effective_date_display(p),
                "meta": p.get("meta")
            }

            formatted_rels.append(rel)
        return formatted_rels

class ReportMeta:  # pylint: disable=too-few-public-methods
    """Helper class to maintain the report meta information."""

    reports = {
        "amalgamationApplication": {
            "filingDescription": "Amalgamation Application",
            "fileName": "amalgamationApplication",
            "reportType": ReportTypes.FILING.value
        },
        "certificateOfAmalgamation": {
            "filingDescription": "Certificate Of Amalgamation",
            "fileName": "certificateOfAmalgamation",
            "reportType": ReportTypes.CERT.value
        },
        "certificateOfIncorporation": {
            "filingDescription": "Certificate of Incorporation",
            "fileName": "certificateOfIncorporation",
            "reportType": ReportTypes.CERT.value
        },
        "incorporationApplication": {
            "filingDescription": "Incorporation Application",
            "fileName": "incorporationApplication",
            "reportType": ReportTypes.FILING.value
        },
        "noticeOfArticles": {
            "filingDescription": "Notice of Articles",
            "fileName": "noticeOfArticles",
            "reportType": ReportTypes.NOA.value
        },
        "alteration": {
            "filingDescription": "Alteration Notice",
            "fileName": "alterationNotice",
            "reportType": ReportTypes.FILING.value
        },
        "alterationNotice": {
            "filingDescription": "Alteration Notice",
            "fileName": "alterationNotice",
            "reportType": ReportTypes.FILING.value
        },
        "transition": {
            "filingDescription": "Transition Application",
            "fileName": "transitionApplication",
            "reportType": ReportTypes.FILING.value
        },
        "changeOfAddress": {
            "filingDescription": "Change of Address",
            "reportType": ReportTypes.FILING.value,
            "fileName": "changeOfAddress"
        },
        "changeOfDirectors": {
            "filingDescription": "Change of Directors",
            "reportType": ReportTypes.FILING.value,
            "fileName": "changeOfDirectors"
        },
        "annualReport": {
            "filingDescription": "Annual Report",
            "reportType": ReportTypes.FILING.value,
            "fileName": "annualReport"
        },
        "changeOfName": {
            "filingDescription": "Change of Name",
            "fileName": "changeOfName",
            "reportType": ReportTypes.FILING.value
        },
        "specialResolution": {
            "filingDescription": "Special Resolution",
            "fileName": "specialResolution",
            "reportType": ReportTypes.FILING.value
        },
        "specialResolutionApplication": {
            "filingDescription": "Special Resolution Application",
            "fileName": "specialResolutionApplication",
            "reportType": ReportTypes.FILING_2.value
        },
        "voluntaryDissolution": {
            "filingDescription": "Voluntary Dissolution",
            "fileName": "voluntaryDissolution",
            "reportType": ReportTypes.FILING.value
        },
        "certificateOfNameChange": {
            "filingDescription": "Certificate of Name Change",
            "fileName": "certificateOfNameChange",
            "reportType": ReportTypes.CERT.value
        },
        "certificateOfNameCorrection": {
            "filingDescription": "Certificate of Name Correction",
            "fileName": "certificateOfNameChange",
            "reportType": ReportTypes.CERT.value
        },
        "certificateOfDissolution": {
            "filingDescription": "Certificate of Dissolution",
            "fileName": "certificateOfDissolution",
            "reportType": ReportTypes.CERT.value
        },
        "dissolution": {
            "filingDescription": "Dissolution Application",
            "fileName": "dissolution",
            "reportType": ReportTypes.FILING.value
        },
        "registration": {
            "filingDescription": "Statement of Registration",
            "fileName": "registration",
            "reportType": ReportTypes.FILING.value
        },
        "amendedRegistrationStatement": {
            "filingDescription": "Amended Registration Statement",
            "fileName": "amendedRegistrationStatement",
            "reportType": ReportTypes.FILING_2.value
        },
        "correctedRegistrationStatement": {
            "filingDescription": "Corrected Registration Statement",
            "fileName": "amendedRegistrationStatement",
            "reportType": ReportTypes.FILING_2.value
        },
        "changeOfRegistration": {
            "filingDescription": "Change of Registration",
            "fileName": "changeOfRegistration",
            "reportType": ReportTypes.FILING.value
        },
        "correction": {
            "hasDifferentTemplates": True,
            "filingDescription": "Correction",
            "reportType": ReportTypes.FILING.value,
            "default": {
                "fileName": "correction"
            },
            "SP": {
                "fileName": "firmCorrection"
            },
            "GP": {
                "fileName": "firmCorrection"
            }
        },
        "certificateOfRestoration": {
            "filingDescription": "Certificate of Restoration",
            "fileName": "certificateOfRestoration",
            "reportType": ReportTypes.CERT.value
        },
        "restoration": {
            "filingDescription": "Restoration Application",
            "fileName": "restoration",
            "reportType": ReportTypes.FILING.value
        },
        "letterOfConsent": {
            "filingDescription": "Letter Of Consent",
            "fileName": "letterOfConsent",
            "reportType": ReportTypes.FILING_3.value
        },
        "letterOfConsentAmalgamationOut": {
            "filingDescription": "Letter Of Consent",
            "fileName": "letterOfConsentAmalgamationOut",
            "reportType": ReportTypes.FILING_2.value  # change to filing-3 to omit stamp
        },
        "consentContinuationOut": {
            "filingDescription": "Continue Out Application",
            "fileName": "consentContinuationOut",
            "reportType": ReportTypes.FILING.value
        },
        "agmExtension": {
            "filingDescription": "AGM Extension Request",
            "fileName": "agmExtension",
            "reportType": ReportTypes.FILING.value
        },
        "letterOfAgmExtension": {
            "filingDescription": "Letter Of AGM Extension",
            "fileName": "letterOfAgmExtension",
            "reportType": ReportTypes.FILING_2.value  # change to filing-3 to omit stamp
        },
        "letterOfAgmLocationChange": {
            "filingDescription": "Letter Of AGM Location Change",
            "fileName": "letterOfAgmLocationChange",
            "reportType": ReportTypes.FILING_2.value  # change to filing-3 to omit stamp
        },
        "continuationIn": {
            "filingDescription": "Continuation Application",
            "fileName": "continuationApplication",
            "reportType": ReportTypes.FILING.value
        },
        "certificateOfContinuation": {
            "filingDescription": "Certificate of Continuation",
            "fileName": "certificateOfContinuation",
            "reportType": ReportTypes.CERT.value
        },
        "noticeOfWithdrawal": {
            "filingDescription": "Notice of Withdrawal",
            "fileName": "noticeOfWithdrawal",
            "reportType": ReportTypes.FILING.value
        },
        "appointReceiver": {
            "filingDescription": "Appoint Receiver",
            "fileName": "appointReceiver",
            "reportType": ReportTypes.FILING.value
        },
        "ceaseReceiver": {
            "filingDescription": "Cease Receiver",
            "fileName": "ceaseReceiver",
            "reportType": ReportTypes.FILING.value
        },
        "changeOfLiquidators": {
            "filingDescription": "Change of Liquidators",
            "fileName": "changeOfLiquidators",
            "reportType": ReportTypes.FILING.value
        },
        "default": {  # Used as DRS fallback if no report key configuration found.
            "fileName": "filing",
            "reportType": ReportTypes.FILING.value
        }
    }

    static_reports = {
        "certifiedRules": {
            "documentType": "coop_rules"
        },
        "certifiedMemorandum": {
            "documentType": "coop_memorandum"
        },
        "affidavit": {
            "documentType": "affidavit"
        }
    }
