# Copyright © 2020 Province of British Columbia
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
# limitations under the License
"""Filings are legal documents that alter the state of a business."""
# pylint: disable=unused-argument
from __future__ import annotations

import copy
from contextlib import suppress
from enum import Enum
from typing import TYPE_CHECKING, Final

from flask import current_app, url_for
from sqlalchemy import and_, desc, or_

from business_model.models import Business, ReviewResult, UserRoles
from business_model.models import Filing as FilingStorage
from legal_api.core.meta import FilingMeta
from legal_api.services import VersionedBusinessDetailsService
from legal_api.services.authz import filed_by_staff, has_any_roles, is_competent_authority
from legal_api.utils.util import is_temp_reg_identifier

from .constants import REDACTED_STAFF_SUBMITTER

if TYPE_CHECKING:
    from business_common.utils.datetime import date, datetime
    from flask_jwt_oidc import JwtManager


# @dataclass(init=False, repr=False)
class Filing:  # pylint: disable=too-many-public-methods
    """Domain class for Filings."""

    class Status(str, Enum):
        """Render an Enum of the Filing Statuses."""

        COMPLETED = "COMPLETED"
        CORRECTED = "CORRECTED"
        DRAFT = "DRAFT"
        EPOCH = "EPOCH"
        ERROR = "ERROR"
        PAID = "PAID"
        PENDING = "PENDING"
        PAPER_ONLY = "PAPER_ONLY"
        PENDING_CORRECTION = "PENDING_CORRECTION"
        WITHDRAWN = "WITHDRAWN"

        # filings with staff review
        APPROVED = "APPROVED"
        AWAITING_REVIEW = "AWAITING_REVIEW"
        CHANGE_REQUESTED = "CHANGE_REQUESTED"
        REJECTED = "REJECTED"

    class FilingTypes(str, Enum):
        """Render an Enum of all Filing Types."""

        ADMIN_FREEZE = "adminFreeze"
        AGMEXTENSION = "agmExtension"
        AGMLOCATIONCHANGE = "agmLocationChange"
        ALTERATION = "alteration"
        AMALGAMATIONAPPLICATION = "amalgamationApplication"
        AMALGAMATIONOUT = "amalgamationOut"
        AMENDEDAGM = "amendedAGM"
        AMENDEDANNUALREPORT = "amendedAnnualReport"
        AMENDEDCHANGEOFDIRECTORS = "amendedChangeOfDirectors"
        ANNUALREPORT = "annualReport"
        CHANGEOFADDRESS = "changeOfAddress"
        CHANGEOFDIRECTORS = "changeOfDirectors"
        CHANGEOFLIQUIDATORS = "changeOfLiquidators"
        CHANGEOFNAME = "changeOfName"
        CHANGEOFOFFICERS = "changeOfOfficers"
        CHANGEOFRECEIVERS = "changeOfReceivers"
        CHANGEOFREGISTRATION = "changeOfRegistration"
        CONSENTAMALGAMATIONOUT = "consentAmalgamationOut"
        CONSENTCONTINUATIONOUT = "consentContinuationOut"
        CONTINUATIONIN = "continuationIn"
        CONTINUATIONOUT = "continuationOut"
        CONTINUEDOUT = "continuedOut"
        CONVERSION = "conversion"
        CORRECTION = "correction"
        COURTORDER = "courtOrder"
        DISSOLUTION = "dissolution"
        DISSOLVED = "dissolved"
        INCORPORATIONAPPLICATION = "incorporationApplication"
        NOTICEOFWITHDRAWAL = "noticeOfWithdrawal"
        PUTBACKOFF = "putBackOff"
        PUTBACKON = "putBackOn"
        REGISTRARSNOTATION = "registrarsNotation"
        REGISTRARSORDER = "registrarsOrder"
        REGISTRATION = "registration"
        RESTORATION = "restoration"
        RESTORATIONAPPLICATION = "restorationApplication"
        REVIEWIMPORTEDDATA = "reviewImportedData"
        SPECIALRESOLUTION = "specialResolution"
        TRANSITION = "transition"
        TRANSPARENCY_REGISTER = "transparencyRegister"
        TOMBSTONE = "lear_tombstone"

    class FilingTypesCompact(str, Enum):
        """Render enum for filing types with sub-types."""

        CHANGEOFLIQUIDATORS_APPOINT_LIQUIDATOR = "changeOfLiquidators.appointLiquidator"
        CHANGEOFLIQUIDATORS_CEASE_LIQUIDATOR = "changeOfLiquidators.ceaseLiquidator"
        CHANGEOFLIQUIDATORS_CHANGE_ADDRESS_LIQUIDATOR = "changeOfLiquidators.changeAddressLiquidator"
        CHANGEOFLIQUIDATORS_INTENT_TO_LIQUIDATE = "changeOfLiquidators.intentToLiquidate"
        CHANGEOFLIQUIDATORS_LIQUIDATION_REPORT = "changeOfLiquidators.liquidationReport"
        CHANGEOFRECEIVERS_AMEND_RECEIVER = "changeOfReceivers.amendReceiver"
        CHANGEOFRECEIVERS_APPOINT_RECEIVER = "changeOfReceivers.appointReceiver"
        CHANGEOFRECEIVERS_CEASE_RECEIVER = "changeOfReceivers.ceaseReceiver"
        CHANGEOFRECEIVERS_CHANGE_ADDRESS_RECEIVER = "changeOfReceivers.changeAddressReceiver"
        DISSOLUTION_VOLUNTARY = "dissolution.voluntary"
        DISSOLUTION_ADMINISTRATIVE = "dissolution.administrative"
        DISSOLUTION_INVOLUNTARY = "dissolution.involuntary"
        DISSOLUTION_DELAY = "dissolution.delay"
        RESTORATION_FULL_RESTORATION = "restoration.fullRestoration"
        RESTORATION_LIMITED_RESTORATION = "restoration.limitedRestoration"
        RESTORATION_LIMITED_RESTORATION_EXT = "restoration.limitedRestorationExtension"
        RESTORATION_LIMITED_RESTORATION_TO_FULL = "restoration.limitedRestorationToFull"
        AMALGAMATION_APPLICATION_REGULAR = "amalgamationApplication.regular"
        AMALGAMATION_APPLICATION_VERTICAL = "amalgamationApplication.vertical"
        AMALGAMATION_APPLICATION_HORIZONTAL = "amalgamationApplication.horizontal"
        TRANSPARENCY_REGISTER_ANNUAL = "transparencyRegister.annual"
        TRANSPARENCY_REGISTER_CHANGE = "transparencyRegister.change"
        TRANSPARENCY_REGISTER_INITIAL = "transparencyRegister.initial"

    NEW_BUSINESS_FILING_TYPES: Final = [
        FilingTypes.AMALGAMATIONAPPLICATION,
        FilingTypes.CONTINUATIONIN,
        FilingTypes.INCORPORATIONAPPLICATION,
        FilingTypes.REGISTRATION,
    ]

    def __init__(self):
        """Create the Filing."""
        self._storage: FilingStorage | None = None
        self._id: str = ""
        self._raw: dict | None = None
        self._completion_date: datetime
        self._filing_date: datetime
        self._filing_type: str | None = None
        self._effective_date: datetime | None = None
        self._payment_status_code: str
        self._payment_token: str
        self._payment_completion_date: datetime
        self._status: str | None = None
        self._paper_only: bool = False
        self._payment_account: str | None = None
        self._jwt: JwtManager = None

    @property
    def id(self) -> str:  # pylint: disable=invalid-name; defining the std ID
        """Return the ID of the filing."""
        if not self._id and self._storage:
            self._id = self._storage.id
        return self._id

    @property
    def filing_type(self) -> str:
        """Property containing the filing type."""
        if not self._filing_type and self._storage:
            self._filing_type = self._storage.filing_type
        return self._filing_type

    @property
    def raw(self) -> dict | None:
        """Return the raw, submitted and unprocessed version on the filing."""
        if not self._raw and self._storage:
            self._raw = self._storage.json
        return self._raw

    @property
    def payment_account(self) -> str | None:
        """Return the account identifier of this filings payer."""
        if not self._payment_account and self._storage:
            self._payment_account = self._storage.payment_account
        return self._payment_account

    @payment_account.setter
    def payment_account(self, account_identifier):
        """Set the account identifier of this filings payer."""
        self._payment_account = account_identifier
        self.storage.payment_account = self._payment_account

    @property
    def status(self) -> str:
        """Return the status of this Filing."""
        if not self._status and self._storage:
            self._status = self._storage.status
        return self._status

    def redacted(self, filing: dict, jwt: JwtManager):
        """Redact the filing based on stored roles and those in JWT."""
        if (self._storage
            and (submitter_roles := self._storage.submitter_roles)
                and self.redact_submitter(submitter_roles, jwt)):
            filing["filing"]["header"]["submitter"] = REDACTED_STAFF_SUBMITTER

        return filing

    @property
    def is_future_effective(self) -> bool:
        """Return True if the effective date is in the future."""
        with suppress(AttributeError, TypeError):
            if self._storage.effective_date > self._storage.payment_completion_date:
                return True
        return False

    # json is returned as a property defined after this method
    def get_json(self) -> dict | None:
        """Return a dict representing the filing json."""
        if not self._storage or (self._storage and self._storage.status not in [Filing.Status.COMPLETED.value,
                                                                                Filing.Status.PAID.value,
                                                                                Filing.Status.PENDING.value,
                                                                                ]):
            filing_json = self.raw

        # this will return the raw filing instead of the versioned filing until
        # payment and processing are complete.
        # This ASSUMES that the JSONSchemas remain valid for that period of time
        # which fits with the N-1 approach to versioning, and
        # that handling of filings stuck in PENDING are handled appropriately.
        elif self._storage.status in [Filing.Status.PAID.value,
                                      Filing.Status.PENDING.value]:
            filing = self._storage.tech_correction_json if self._storage.tech_correction_json else self.raw

            filing_json = filing

        else:  # Filing.Status.COMPLETED.value
            filing_json = VersionedBusinessDetailsService.get_revision(self.id, self._storage.business_id)

        return filing_json
    json = property(get_json)

    @json.setter
    def json(self, filing_submission):
        """Add the raw json to the filing."""
        self._raw = filing_submission

    @property
    def storage(self) -> FilingStorage | None:
        """Return filing model.

        (Deprecated)

        Model is exposed to generate pdf. Used in GET api `/<string:identifier>/filings/<int:filing_id>`
        """
        if not self._storage:
            self._storage = FilingStorage()
        return self._storage

    @storage.setter
    def storage(self, filing: FilingStorage):
        """Set filing storage."""
        self._storage = filing

    def save(self):
        """Save the filing.

        This needs to be changed to fully implement the filing save rules currently in the storage class.
        """
        if self.storage:
            self._storage.filing_json = self._raw
            self._storage.payment_account = self._payment_account
            self.storage.save()

    @staticmethod
    def validate():
        """Validate the filing."""
        raise NotImplementedError

    @staticmethod
    def get(identifier, filing_id=None) -> Filing | None:
        """Return a Filing domain by the id."""
        if is_temp_reg_identifier(identifier):
            storage = FilingStorage.get_temp_reg_filing(identifier, filing_id)
        else:
            storage = Business.get_filing_by_id(identifier, filing_id)

        if storage:
            filing = Filing()
            filing._storage = storage  # pylint: disable=protected-access
            return filing

        return None

    @staticmethod
    def get_by_withdrawn_filing_id(filing_id, withdrawn_filing_id, filing_type: str | None = None) -> Filing | None:
        """Return a Filing domain by the id, withdrawn_filing_id and filing_type."""
        storage = FilingStorage.get_temp_reg_filing_by_withdrawn_filing(filing_id, withdrawn_filing_id, filing_type)

        if storage:
            filing = Filing()
            filing._storage = storage  # pylint: disable=protected-access
            return filing

        return None

    @staticmethod
    def find_by_id(filing_id) -> Filing | None:
        """Return a Filing domain by the id."""
        # TODO sleuth out the decorator issue
        if storage := FilingStorage.find_by_id(filing_id):
            filing = Filing()
            filing._storage = storage  # pylint: disable=protected-access; setter/getter decorators issue
            return filing
        return None

    @staticmethod
    def get_filings_by_status(business_id: int, status: list, after_date: date = None):
        """Return the filings with statuses in the status array input."""
        storages = FilingStorage.get_filings_by_status(business_id, status, after_date)
        filings = []
        for storage in storages:
            filing = Filing()
            filing.storage = storage
            filings.append(filing)

        return filings

    @staticmethod
    def get_most_recent_filing_json(business_id: str, filing_type: str | None = None, jwt: JwtManager = None):
        """Return the most recent filing json."""
        if storage := FilingStorage.get_most_recent_filing(business_id, filing_type):
            filing_json = storage.json
            filing_json["filing"]["header"]["submitter"] = Filing._get_submitter_displayname(storage, jwt)
            return filing_json
        return None

    def legal_filings(self) -> list | None:
        """Return a list of the filings extracted from this filing submission.

        Returns: {
            List: or None of the Legal Filing JSON segments.
            }
        """
        if not (filing := self.get_json()):
            return None

        legal_filings = []
        for k in filing["filing"]:  # pylint: disable=unsubscriptable-object
            if FilingStorage.FILINGS.get(k, None):
                legal_filings.append(
                    {k: copy.deepcopy(filing["filing"].get(k))})  # pylint: disable=unsubscriptable-object

        return legal_filings

    @staticmethod
    def redact_submitter(submitter_roles: list, jwt: JwtManager) -> bool | None:
        """Redact the submitter of the filing."""
        if not (submitter_roles or jwt):
            return None

        with suppress(KeyError, TypeError):
            if (UserRoles.staff in submitter_roles
                or UserRoles.system in submitter_roles) \
                    and not has_any_roles(jwt, [UserRoles.staff, ]):
                return True
        return False

    @staticmethod
    def _submitter_role_from_login_source(login_source: str | None) -> str | None:
        """Return the role associated with a recognized login source."""
        source = (login_source or "").strip().upper()
        return {
            "IDIR": UserRoles.staff.value,
            "BCSC": UserRoles.public_user.value,
            "BCEID": UserRoles.public_user.value,
        }.get(source)

    @staticmethod
    def _should_redact_submitter_name(filing_roles: str | None, stored_role: str,
                                      submitter_role: str | None, jwt: JwtManager) -> bool:
        """Check whether the submitter's name should be hidden."""
        if not stored_role:
            return submitter_role in {UserRoles.staff.value, UserRoles.system.value} \
                and not has_any_roles(jwt, [UserRoles.staff])
        return bool(Filing.redact_submitter(filing_roles, jwt))

    @staticmethod
    def _get_submitter_displayname(filing: FilingStorage, jwt: JwtManager = None) -> str:
        """Get the submitter display name, applying redaction and formatting rules."""
        submitter = filing.filing_submitter
        if not submitter or not submitter.username or not jwt:
            return REDACTED_STAFF_SUBMITTER

        stored_role = (filing.submitter_roles or "").strip()
        submitter_role = stored_role or Filing._submitter_role_from_login_source(submitter.login_source)
        if Filing._should_redact_submitter_name(filing.submitter_roles, stored_role, submitter_role, jwt):
            return REDACTED_STAFF_SUBMITTER

        submitter_displayname = submitter.display_name or submitter.username
        if submitter_role == UserRoles.public_user:
            firstname = (submitter.firstname or "").strip()
            lastname = (submitter.lastname or "").strip()
            if firstname and lastname:
                submitter_displayname = f"{firstname[0].upper()}. {lastname}"

        return submitter_displayname

    @staticmethod
    def ledger(business_id: int,  # noqa: PLR0913
               jwt: JwtManager = None,
               statuses: list[str] | None = None,
               start: int | None = None,
               size: int | None = None,
               effective_date=None,
               review_filing_types: list[str] | None = None,
               **kwargs) \
            -> list:
        """Return the ledger list by directly querying the storage objects.

        review_filing_types: filing types that are also listed while they wait on a staff decision,
        and after staff decline them.

        Note: Sort of breaks the "core" style, but searches are always interesting ducks.
        """
        base_url = current_app.config.get("LEGAL_API_BASE_URL")

        business = Business.find_by_internal_id(business_id)

        query = FilingStorage.query.filter(FilingStorage.business_id == business_id)

        if effective_date:
            query = query.filter(FilingStorage.effective_date <= effective_date)
        if statuses and isinstance(statuses, list):
            # pylint: disable=protected-access;required by SA
            status_filter = FilingStorage._status.in_(statuses)
            if review_filing_types:
                # no APPROVED: a filing held with a payment token goes to PAID or PENDING in the save that approves it
                review_statuses = [Filing.Status.AWAITING_REVIEW.value,
                                   Filing.Status.REJECTED.value]
                status_filter = or_(status_filter,
                                    and_(FilingStorage._filing_type.in_(review_filing_types),
                                         FilingStorage._status.in_(review_statuses)))
            query = query.filter(status_filter)

        if start:
            query = query.offset(start)
        if size:
            query = query.limit(size)

        query = query.order_by(desc(FilingStorage.filing_date))

        ledger = []
        for filing in query.all():

            submitter_displayname = Filing._get_submitter_displayname(filing, jwt)
            ledger_filing = {
                "availableOnPaperOnly": filing.paper_only,
                "businessIdentifier": business.identifier,
                "displayName": FilingMeta.display_name(business, filing=filing),
                "effectiveDate": filing.effective_date,
                "filingId": filing.id,
                "name": filing.filing_type,
                "paymentStatusCode": filing.payment_status_code,
                "status": filing.status,
                "submitter": submitter_displayname,
                "submittedDate": filing._filing_date,  # pylint: disable=protected-access
                "paymentDate": filing.payment_completion_date,

                **Filing.common_ledger_items(business.identifier, filing),
            }
            if filing.filing_sub_type:
                ledger_filing["filingSubType"] = filing.filing_sub_type

            # correction
            if filing.parent_filing:
                ledger_filing["correctionFilingId"] = filing.parent_filing.id
                ledger_filing["correctionLink"] = f"{base_url}/{business.identifier}/filings/{filing.parent_filing.id}"
                ledger_filing["correctionFilingStatus"] = filing.parent_filing.status

            Filing._add_meta_data(filing, ledger_filing)

            if filing.status == Filing.Status.REJECTED.value and \
                    (review_result := ReviewResult.get_last_review_result(filing.id)):
                ledger_filing["latestReviewComment"] = review_result.comments

            ledger.append(ledger_filing)

        return ledger

    @staticmethod
    def common_ledger_items(business_identifier: str, filing_storage: FilingStorage) -> dict:
        """Return attributes and links that also get included in T-business filings."""
        no_output_filing_types = ["Involuntary Dissolution", "conversion"]
        base_url = current_app.config.get("LEGAL_API_BASE_URL")
        filing = Filing()
        filing._storage = filing_storage  # pylint: disable=protected-access
        return {
            "displayLedger": not filing_storage.hide_in_ledger,
            "commentsCount": filing_storage.comments_count,
            "commentsLink": f"{base_url}/{business_identifier}/filings/{filing_storage.id}/comments",
            "documentsLink": f"{base_url}/{business_identifier}/filings/{filing_storage.id}/documents" if
            filing_storage.filing_type not in no_output_filing_types else None,
            "filedByStaff": filed_by_staff(filing_storage),
            "filingLink": f"{base_url}/{business_identifier}/filings/{filing_storage.id}",
            "isFutureEffective": filing.is_future_effective,
            "withdrawalPending": filing_storage.withdrawal_pending
        }

    @staticmethod
    def _add_meta_data(filing: FilingStorage, ledger_filing: dict):
        if not (meta_data := copy.deepcopy(filing.meta_data)):
            meta_data = {}

        court_order_data = {}
        if court_order := meta_data.get("courtOrder"):
            court_order.pop("files", None) # remove files if exists from court order
            court_order_data = court_order
            meta_data.pop("courtOrder") # remove courtOrder as it will be in ledger_filing["data"]["order"]

        # None of the filings have both court_order.order_details and filing.details and UI depends on the orderDetails
        # Future: would be ideal to sepatate the two and have both in the ledger_filing if they exist
        if filing.details:
            court_order_data["orderDetails"] = filing.details

        if court_order_data:
            meta_data["order"] = court_order_data

        if meta_data:
            ledger_filing["data"] = meta_data

    @staticmethod
    def has_documents_in_review(filing) -> bool:
        """Return True for a filing whose documents stay available while it is in review or declined."""
        return filing.filing_type == Filing.FilingTypes.AGMEXTENSION.value and filing.status in (
            Filing.Status.AWAITING_REVIEW,
            Filing.Status.REJECTED
        )

    @staticmethod
    def _is_invalid_status_for_document_list(filing) -> bool:
        if filing and Filing.has_documents_in_review(filing):
            return False
        return not filing or filing.status in (
            Filing.Status.PAPER_ONLY,
            Filing.Status.DRAFT,
            Filing.Status.PENDING,
            Filing.Status.AWAITING_REVIEW,
            Filing.Status.CHANGE_REQUESTED,
            Filing.Status.APPROVED,
            Filing.Status.REJECTED
        )

    @staticmethod
    def _get_identifier_for_doc_list(business, filing) -> str:
        identifier = business.identifier if business else filing.storage.temp_reg
        if not identifier and filing.storage.withdrawn_filing_id:
            withdrawn_filing = Filing.find_by_id(filing.storage.withdrawn_filing_id)
            identifier = withdrawn_filing.storage.temp_reg
        return identifier

    @staticmethod
    def _add_receipt(documents, filing, base_url, doc_url):
        if (
            filing.storage.payment_completion_date or
            filing.storage.source == filing.storage.Source.COLIN.value
        ):
            documents["documents"]["receipt"] = f"{base_url}{doc_url}/receipt"

    @staticmethod
    def _has_no_outputs_except_receipt(filing) -> bool:
        receipt_only_filings = [Filing.FilingTypes.CHANGEOFRECEIVERS.value, Filing.FilingTypes.REVIEWIMPORTEDDATA.value]
        receipt_only_sub_filings = [
            (Filing.FilingTypes.DISSOLUTION.value, "delay")
        ]

        return (
            filing.filing_type in receipt_only_filings or
            (filing.filing_type, filing.storage.filing_sub_type) in receipt_only_sub_filings
        )

    @staticmethod
    def _has_no_legal_filings_in_paid_or_withdrawn_status(filing, business) -> bool:
        no_legal_filings = [
            Filing.FilingTypes.AMALGAMATIONOUT.value,
            Filing.FilingTypes.REGISTRATION.value,
            Filing.FilingTypes.CONSENTAMALGAMATIONOUT.value,
            Filing.FilingTypes.COURTORDER.value,
            Filing.FilingTypes.CONTINUATIONOUT.value,
            Filing.FilingTypes.AGMEXTENSION.value,
            Filing.FilingTypes.AGMLOCATIONCHANGE.value,
            Filing.FilingTypes.TRANSPARENCY_REGISTER.value,
            Filing.FilingTypes.CHANGEOFLIQUIDATORS.value,
            Filing.FilingTypes.CHANGEOFOFFICERS.value
        ]
        return (
            filing.filing_type in no_legal_filings or
            (
                filing.filing_type == Filing.FilingTypes.DISSOLUTION.value and
                business.legal_type in (
                    Business.LegalTypes.SOLE_PROP.value,
                    Business.LegalTypes.PARTNERSHIP.value
                )
            )
        )

    @staticmethod
    def _populate_completed_filing_documents(  # noqa: PLR0913
        documents,
        filing,
        business,
        jwt,
        base_url,
        doc_url,
        legal_filings
    ):
        legal_filings_copy = copy.deepcopy(legal_filings)
        if (
            filing.filing_type == Filing.FilingTypes.SPECIALRESOLUTION.value and
            business.legal_type == Business.LegalTypes.COOP.value
        ):
            documents["documents"]["specialResolutionApplication"] = f"{base_url}{doc_url}/specialResolutionApplication"
            if Filing.FilingTypes.CHANGEOFNAME.value in legal_filings:
                legal_filings_copy.remove(Filing.FilingTypes.CHANGEOFNAME.value)
            if Filing.FilingTypes.ALTERATION.value in legal_filings:
                legal_filings_copy.remove(Filing.FilingTypes.ALTERATION.value)

        no_legal_filings = [
            Filing.FilingTypes.AMALGAMATIONOUT.value,
            Filing.FilingTypes.CONSENTAMALGAMATIONOUT.value,
            Filing.FilingTypes.CONTINUATIONOUT.value,
            Filing.FilingTypes.COURTORDER.value,
            Filing.FilingTypes.AGMEXTENSION.value,
            Filing.FilingTypes.AGMLOCATIONCHANGE.value,
            Filing.FilingTypes.TRANSPARENCY_REGISTER.value,
            Filing.FilingTypes.CHANGEOFOFFICERS.value
        ]
        if filing.filing_type not in no_legal_filings:
            documents["documents"]["legalFilings"] = [
                {doc: f"{base_url}{doc_url}/{doc}"}
                for doc in legal_filings_copy
            ]

        if (
            filing.storage.transaction_id and
            (business_rev := VersionedBusinessDetailsService.get_business_revision_obj(filing.storage, business.id))
        ):
            business_rev.identifier = business.identifier
            business = business_rev

        adds = [FilingMeta.get_all_outputs(business.legal_type, doc) for doc in legal_filings]
        additional = {item for sublist in adds for item in sublist}
        FilingMeta.alter_outputs(filing.storage, business, additional)
        for doc in additional:
            documents["documents"][doc] = f"{base_url}{doc_url}/{doc}"

        is_staff_or_system = has_any_roles(jwt, [UserRoles.staff, UserRoles.system])
        static_invisible = (
            filing.storage.filing_type == Filing.FilingTypes.CONTINUATIONIN.value and
            not is_staff_or_system
        )
        if (
            not static_invisible and
            (static_docs := FilingMeta.get_static_documents(filing.storage, f"{base_url}{doc_url}/static"))
        ):
            documents["documents"]["staticDocuments"] = static_docs

        # CORPS corrections NOA conditionally included based on what was corrected.
        # filing.meta_data["correction"]["hasNoa"] is set by the filer.
        # Not backwards compatable: previous corrections do not include a NOA filing report without a db patch.
        if (
            filing.filing_type == Filing.FilingTypes.CORRECTION.value and
            business.legal_type in Business.CORPS and
            documents["documents"].get("noticeOfArticles") and
            filing.storage.meta_data and
            not filing.storage.meta_data.get("correction", {}).get("hasNoa", False)
        ):
            del documents["documents"]["noticeOfArticles"]

    @staticmethod
    def get_document_list(business, filing, jwt: JwtManager) -> dict | None:  # NOSONAR(S3776)
        """Return a list of documents for a particular filing."""
        if Filing._is_invalid_status_for_document_list(filing):
            return None

        base_url = current_app.config.get("BUSINESS_API_GW_URL")
        identifier = Filing._get_identifier_for_doc_list(business, filing)
        doc_url = url_for("API2.get_documents", identifier=identifier, filing_id=filing.id, legal_filing_name=None)

        documents = {"documents": {}}
        if filing.storage and filing.storage.paper_only:
            return documents

        no_output_filings = [
            Filing.FilingTypes.CONVERSION.value,
            Filing.FilingTypes.PUTBACKOFF.value,
            Filing.FilingTypes.PUTBACKON.value,
            Filing.FilingTypes.REGISTRARSNOTATION.value,
            Filing.FilingTypes.REGISTRARSORDER.value
        ]
        if filing.storage and filing.storage.filing_type in no_output_filings:
            return documents

        user_is_ca = is_competent_authority(jwt)
        Filing._add_receipt(documents, filing, base_url, doc_url)

        only_receipt = Filing._has_no_outputs_except_receipt(filing)
        no_legal_filings_before_completion = Filing._has_no_legal_filings_in_paid_or_withdrawn_status(filing, business)

        is_paid_or_withdrawn = filing.status in (Filing.Status.PAID, Filing.Status.WITHDRAWN)
        is_completed_notice_of_withdrawal = (
            filing.status == Filing.Status.COMPLETED and
            filing.filing_type == Filing.FilingTypes.NOTICEOFWITHDRAWAL.value
        )

        if (
            (
                is_paid_or_withdrawn and
                not (only_receipt or no_legal_filings_before_completion)
            ) or
            is_completed_notice_of_withdrawal
        ):
            documents["documents"]["legalFilings"] = [
                {filing.filing_type: f"{base_url}{doc_url}/{filing.filing_type}"}
            ]
            if user_is_ca:
                del documents["documents"]["receipt"]
            return documents

        legal_filings = filing.storage.meta_data.get("legalFilings") if filing.storage.meta_data else None
        if not legal_filings and filing.storage.source == filing.storage.Source.COLIN.value:
            legal_filings = [filing.filing_type]

        if (
            filing.status in (Filing.Status.COMPLETED, Filing.Status.CORRECTED) and
            filing.storage.meta_data and legal_filings and
            not only_receipt
        ):
            Filing._populate_completed_filing_documents(
                documents,
                filing,
                business,
                jwt,
                base_url,
                doc_url,
                legal_filings
            )

        if user_is_ca:
            del documents["documents"]["receipt"]
        return documents
