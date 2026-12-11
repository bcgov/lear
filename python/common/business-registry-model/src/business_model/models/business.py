# Copyright © 2019 Province of British Columbia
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
"""This module holds all of the basic data about a business.

The Business class and Schema are held in this module
"""
import re
from enum import Enum, auto
from typing import Final, Optional

import datedelta
import pytz
from flask import current_app
from pg8000.exceptions import InterfaceError
from sql_versioning import Versioned
from sqlalchemy import func, text
from sqlalchemy.exc import OperationalError, ResourceClosedError
from sqlalchemy.ext.hybrid import hybrid_property
from sqlalchemy.orm import aliased, backref
from sqlalchemy.sql import and_, exists, func, not_, text

from business_model.exceptions import BusinessException
from business_model.utils.base import BaseEnum
from business_model.utils.datetime import date, datetime
from business_model.utils.legislation_datetime import LegislationDatetime

from .address import (
    Address,
)
from .alias import (
    Alias,
)
from .amalgamation import (
    Amalgamation,
)
from .batch import Batch
from .batch_processing import (
    BatchProcessing,
)
from .db import VersioningProxy, db
from .filing import (
    Filing,
)
from .office import (
    Office,
)
from .party import Party
from .party_role import (
    PartyRole,
)
from .resolution import (
    Resolution,
)
from .share_class import (
    ShareClass,
)
from .types.filings import FilingTypes, RestorationSubTypes
from .user import (
    User,
    UserRoles,
)


class Business(db.Model, Versioned):  # pylint: disable=too-many-instance-attributes,disable=too-many-public-methods
    """This class manages all of the base data about a business.

    A business is base form of any entity that can interact directly
    with people and other businesses.
    Businesses can be sole-proprietors, corporations, societies, etc.
    """

    class State(BaseEnum):
        """Enum for the Business state."""

        ACTIVE = auto()
        HISTORICAL = auto()

    # NB: commented out items that exist in namex but are not yet supported by Lear
    class LegalTypes(str, Enum):
        """Render an Enum of the Business Legal Types."""

        COOP = 'CP'  # aka COOPERATIVE in namex
        BCOMP = 'BEN'  # aka BENEFIT_COMPANY in namex
        BCOMP_CONTINUE_IN = 'CBEN'
        COMP = 'BC'  # aka CORPORATION in namex
        CONTINUE_IN = 'C'
        CO_1860 = 'QA'
        CO_1862 = 'QB'
        CO_1878 = 'QC'
        CO_1890 = 'QD'
        CO_1897 = 'QE'
        BC_ULC_COMPANY = 'ULC'
        ULC_CONTINUE_IN = 'CUL'
        ULC_CO_1860 = 'UQA'
        ULC_CO_1862 = 'UQB'
        ULC_CO_1878 = 'UQC'
        ULC_CO_1890 = 'UQD'
        ULC_CO_1897 = 'UQE'
        BC_CCC = 'CC'
        CCC_CONTINUE_IN = 'CCC'
        EXTRA_PRO_A = 'A'
        EXTRA_PRO_B = 'B'
        CEMETARY = 'CEM'
        EXTRA_PRO_REG = 'EPR'
        FOREIGN = 'FOR'
        LICENSED = 'LIC'
        LIBRARY = 'LIB'
        LIMITED_CO = 'LLC'
        PRIVATE_ACT = 'PA'
        PARISHES = 'PAR'
        PENS_FUND_SOC = 'PFS'
        REGISTRATION = 'REG'
        RAILWAYS = 'RLY'
        SOCIETY_BRANCH = 'SB'
        TRUST = 'T'
        TRAMWAYS = 'TMY'
        XPRO_COOP = 'XCP'
        SOCIETY = 'S'
        XPRO_SOCIETY = 'XS'
        SOLE_PROP = 'SP'
        PARTNERSHIP = 'GP'
        LIM_PARTNERSHIP = 'LP'
        XPRO_LIM_PARTNR = 'XP'
        LL_PARTNERSHIP = 'LL'
        XPRO_LL_PARTNR = 'XL'
        MISC_FIRM = 'MF'
        FINANCIAL = 'FI'
        CONT_IN_SOCIETY = 'CS'
        # *** The following are not yet supported by legal-api: ***
        # DOING_BUSINESS_AS = 'DBA' # noqa: ERA001
        # XPRO_CORPORATION = 'XCR' # noqa: ERA001
        # XPRO_UNLIMITED_LIABILITY_COMPANY = 'XUL' # noqa: ERA001

    CORPS: Final = [
        LegalTypes.BCOMP.value,
        LegalTypes.COMP.value,
        LegalTypes.BC_CCC.value,
        LegalTypes.BC_ULC_COMPANY.value,
        LegalTypes.BCOMP_CONTINUE_IN.value,
        LegalTypes.CONTINUE_IN.value,
        LegalTypes.CCC_CONTINUE_IN.value,
        LegalTypes.ULC_CONTINUE_IN.value,
    ]

    LIMITED_COMPANIES: Final = [LegalTypes.COMP,
                                LegalTypes.CONTINUE_IN,
                                LegalTypes.CO_1860,
                                LegalTypes.CO_1862,
                                LegalTypes.CO_1878,
                                LegalTypes.CO_1890,
                                LegalTypes.CO_1897]

    UNLIMITED_COMPANIES: Final = [LegalTypes.BC_ULC_COMPANY,
                                  LegalTypes.ULC_CONTINUE_IN,
                                  LegalTypes.ULC_CO_1860,
                                  LegalTypes.ULC_CO_1862,
                                  LegalTypes.ULC_CO_1878,
                                  LegalTypes.ULC_CO_1890,
                                  LegalTypes.ULC_CO_1897]

    class AssociationTypes(Enum):
        """Render an Enum of the Business Association Types."""

        CP_COOPERATIVE = 'CP'
        CP_HOUSING_COOPERATIVE = 'HC'
        CP_COMMUNITY_SERVICE_COOPERATIVE = 'CSC'

        SP_SOLE_PROPRIETORSHIP = 'SP'
        SP_DOING_BUSINESS_AS = 'DBA'

    BUSINESSES = {
        LegalTypes.BCOMP: {
            'numberedLegalNameSuffix': 'B.C. LTD.',
            'numberedDescription': 'Numbered Benefit Company'
        },
        LegalTypes.COMP: {
            'numberedLegalNameSuffix': 'B.C. LTD.',
            'numberedDescription': 'Numbered Limited Company'
        },
        LegalTypes.BC_ULC_COMPANY: {
            'numberedLegalNameSuffix': 'B.C. UNLIMITED LIABILITY COMPANY',
            'numberedDescription': 'Numbered Unlimited Liability Company'
        },
        LegalTypes.BC_CCC: {
            'numberedLegalNameSuffix': 'B.C. COMMUNITY CONTRIBUTION COMPANY LTD.',
            'numberedDescription': 'Numbered Community Contribution Company'
        }
    }

    # CORPS Continuation In has the same suffix and desc
    BUSINESSES[LegalTypes.BCOMP_CONTINUE_IN] = BUSINESSES[LegalTypes.BCOMP]
    BUSINESSES[LegalTypes.CONTINUE_IN] = BUSINESSES[LegalTypes.COMP]
    BUSINESSES[LegalTypes.ULC_CONTINUE_IN] = BUSINESSES[LegalTypes.BC_ULC_COMPANY]
    BUSINESSES[LegalTypes.CCC_CONTINUE_IN] = BUSINESSES[LegalTypes.BC_CCC]

    __versioned__ = {}
    __tablename__ = 'businesses'
    __mapper_args__ = {
        'include_properties': [
            'id',
            'accession_number',
            'admin_freeze',
            'amalgamation_out_date',
            'association_type',
            'backfill_cutoff_filing_id',
            'continuation_out_date',
            'dissolution_date',
            'fiscal_year_end_date',
            'foreign_jurisdiction_region',
            'foreign_legal_name',
            'founding_date',
            'identifier',
            'in_liquidation',
            'in_liquidation_date',
            'jurisdiction',
            'last_agm_date',
            'last_ar_date',
            'last_ar_year',
            'last_ar_reminder_year',
            'last_coa_date',
            'last_cod_date',
            'last_ledger_id',
            'last_ledger_timestamp',
            'last_lr_year',
            'last_modified',
            'last_remote_ledger_id',
            'last_tr_year',
            'legal_name',
            'legal_type',
            'naics_code',
            'naics_description',
            'naics_key',
            'no_dissolution',
            'restoration_expiry_date',
            'restriction_ind',
            'send_ar_ind',
            'state',
            'start_date',
            'state_filing_id',
            'submitter_userid',
            'tax_id',
        ]
    }

    id = db.Column(db.Integer, primary_key=True)
    last_modified = db.Column('last_modified', db.DateTime(timezone=True), onupdate=func.now(), default=func.now())
    last_ledger_id = db.Column('last_ledger_id', db.Integer)
    last_remote_ledger_id = db.Column('last_remote_ledger_id', db.Integer, default=0)
    last_ledger_timestamp = db.Column('last_ledger_timestamp', db.DateTime(timezone=True), default=func.now())
    last_ar_date = db.Column('last_ar_date', db.DateTime(timezone=True))
    last_agm_date = db.Column('last_agm_date', db.DateTime(timezone=True))
    last_coa_date = db.Column('last_coa_date', db.DateTime(timezone=True))
    last_cod_date = db.Column('last_cod_date', db.DateTime(timezone=True))
    legal_name = db.Column('legal_name', db.String(1000), index=True)
    legal_type = db.Column('legal_type', db.String(10))
    founding_date = db.Column('founding_date', db.DateTime(timezone=True), default=func.now())
    start_date = db.Column('start_date', db.DateTime(timezone=True))
    restoration_expiry_date = db.Column('restoration_expiry_date', db.DateTime(timezone=True))
    dissolution_date = db.Column('dissolution_date', db.DateTime(timezone=True), default=None)
    continuation_out_date = db.Column('continuation_out_date', db.DateTime(timezone=True))
    amalgamation_out_date = db.Column('amalgamation_out_date', db.DateTime(timezone=True))
    _identifier = db.Column('identifier', db.String(10), index=True)
    tax_id = db.Column('tax_id', db.String(15), index=True)
    fiscal_year_end_date = db.Column('fiscal_year_end_date', db.DateTime(timezone=True), default=func.now())
    restriction_ind = db.Column('restriction_ind', db.Boolean, unique=False, default=False)
    # last annual report filing year
    last_ar_year = db.Column('last_ar_year', db.Integer)
    last_ar_reminder_year = db.Column('last_ar_reminder_year', db.Integer)
    # last liquidation report filing year
    last_lr_year = db.Column('last_lr_year', db.Integer)
    # last transparency register filing year
    last_tr_year = db.Column('last_tr_year', db.Integer)
    association_type = db.Column('association_type', db.String(50))
    state = db.Column('state', db.Enum(State), default=State.ACTIVE.value)
    state_filing_id = db.Column('state_filing_id', db.Integer)
    admin_freeze = db.Column('admin_freeze', db.Boolean, unique=False, default=False)
    in_liquidation = db.Column('in_liquidation', db.Boolean, unique=False, default=False)
    in_liquidation_date = db.Column('in_liquidation_date', db.DateTime(timezone=True))
    submitter_userid = db.Column('submitter_userid', db.Integer, db.ForeignKey('users.id'))
    submitter = db.relationship('User', backref=backref('submitter', uselist=False), foreign_keys=[submitter_userid])
    send_ar_ind = db.Column('send_ar_ind', db.Boolean, unique=False, default=True)
    no_dissolution = db.Column('no_dissolution', db.Boolean, unique=False, default=False)
    accession_number = db.Column('accession_number', db.String(10))
    backfill_cutoff_filing_id = db.Column('backfill_cutoff_filing_id', db.Integer)

    naics_key = db.Column(db.String(50))
    naics_code = db.Column(db.String(10))
    naics_description = db.Column(db.String(150))

    jurisdiction = db.Column('foreign_jurisdiction', db.String(10))
    foreign_jurisdiction_region = db.Column('foreign_jurisdiction_region', db.String(10))
    foreign_legal_name = db.Column(db.String(1000))

    # relationships
    filings = db.relationship('Filing', lazy='dynamic')
    offices = db.relationship('Office', backref='business', lazy='dynamic', cascade='all, delete, delete-orphan')
    party_roles = db.relationship('PartyRole', lazy='dynamic')
    share_classes = db.relationship('ShareClass', backref='business', lazy='dynamic',
                                    cascade='all, delete, delete-orphan')
    aliases = db.relationship('Alias', lazy='dynamic')
    resolutions = db.relationship('Resolution', lazy='dynamic')
    documents = db.relationship('Document', lazy='dynamic')
    consent_continuation_outs = db.relationship('ConsentContinuationOut', lazy='dynamic')
    amalgamating_businesses = db.relationship('AmalgamatingBusiness', lazy='dynamic')
    amalgamation = db.relationship('Amalgamation', lazy='dynamic')
    batch_processing = db.relationship('BatchProcessing', lazy='dynamic')
    jurisdictions = db.relationship('Jurisdiction', lazy='dynamic')
    court_orders = db.relationship('CourtOrder', lazy='dynamic')

    @hybrid_property
    def identifier(self):
        """Return the unique business identifier."""
        return self._identifier

    @identifier.setter
    def identifier(self, value: str):
        """Set the business identifier."""
        if Business.validate_identifier(value):
            self._identifier = value
        else:
            raise BusinessException('invalid-identifier-format', 406)

    @hybrid_property
    def business_legal_name(self):
        """
        Return correct legal name based on feature flag.

        Legal Name Easy Fix
        """
        max_partner_names = 2
        if self.is_firm:
            sort_name = func.trim(
                func.coalesce(Party.organization_name, '') +
                func.coalesce(Party.last_name + ' ', '') +
                func.coalesce(Party.first_name + ' ', '') +
                func.coalesce(Party.middle_initial, '')
            )

            parties_query = self.party_roles.join(Party).filter(
                func.lower(PartyRole.role).in_([
                    PartyRole.RoleTypes.PARTNER.value,
                    PartyRole.RoleTypes.PROPRIETOR.value
                ]),
                PartyRole.cessation_date.is_(None)
            ).order_by(sort_name)

            parties = [party_role.party for party_role in parties_query.all()]

            legal_names = ', '.join(party.name for party in parties[:2])
            if len(parties) > max_partner_names:
                legal_names += ', et al'
            return legal_names

        return self.legal_name

    @property
    def next_anniversary(self):
        """Retrieve the next anniversary date for which an AR filing is due."""
        if not self.founding_date or self.founding_date.year <= 1:
            return None
        _founding_date = LegislationDatetime.as_legislation_timezone(self.founding_date)
        next_ar_year = (self.last_ar_year if self.last_ar_year else _founding_date.year) + 1
        no_of_years_to_add = next_ar_year - _founding_date.year
        return LegislationDatetime.as_utc_timezone(
            _founding_date + datedelta.datedelta(years=no_of_years_to_add)
        )

    @property
    def next_annual_tr_due_datetime(self) -> datetime:
        """Retrieve the next annual TR filing due datetime for the business."""
        due_year_offset = 1
        # NOTE: Converting to pacific time to ensure we get the right date
        #       for comparisons and when replacing time at the end
        founding_datetime = LegislationDatetime.as_legislation_timezone(self.founding_date)

        tr_start_datetime = None
        if tr_start_date := current_app.config.get('TR_START_DATE', None):
            tr_start_datetime = LegislationDatetime.as_legislation_timezone_from_date(
                datetime.fromisoformat(tr_start_date))

        last_restoration_datetime = None
        if restoration_filing := Filing.get_most_recent_filing(self.id, FilingTypes.RESTORATION.value):
            if restoration_filing.effective_date:
                last_restoration_datetime = LegislationDatetime.as_legislation_timezone(
                    restoration_filing.effective_date)
            else:
                last_restoration_datetime = LegislationDatetime.as_legislation_timezone(
                    restoration_filing.filing_date)

        if (
            last_restoration_datetime and
            last_restoration_datetime.year > (self.last_tr_year or tr_start_datetime.year or 0)
        ):
            # Set offset based on the year of the restoration
            # NOTE: Currently could end up being due before the initial filing - policy still getting worked out
            due_year_offset = last_restoration_datetime.year - founding_datetime.year
            if (
                last_restoration_datetime.month > founding_datetime.month or
                (
                    last_restoration_datetime.month == founding_datetime.month and
                    last_restoration_datetime.day >= founding_datetime.day
                )
            ):
                # Month/day of the founding date has already passed for this year so add 1
                due_year_offset += 1

        elif self.last_tr_year:
            # i.e. founding_date.year=2023, last_tr_year=2024, then due_year_offset=2 and next due date for 2025
            due_year_offset = (self.last_tr_year - founding_datetime.year) + 1

        elif tr_start_datetime:
            # Case examples:
            # ---- Founded before TR start, month/day are earlier or the same
            #   -> tr_start_date=2025-02-01, founding_date=2023-01-01..,
            #      then due_year_offset=3 and next due date for 2026
            #   -> tr_start_date=2025-02-01, founding_date=2024-01-01..,
            #      then due_year_offset=2 and next due date for 2026
            # ---- Founded before TR start, month/day are after
            #   -> tr_start_date=2025-02-01, founding_date=2023-02-02..,
            #      then due_year_offset=2 and next due date for 2025
            #   -> tr_start_date=2025-02-01, founding_date=2024-02-02..,
            #      then due_year_offset=1 and next due date for 2025
            # ---- Founded after TR start, nothing needed
            #   -> tr_start_date=2025-02-01, founding_date=2025-02-02..,
            #      then due_year_offset=1 and next due date for 2026 (regular)
            #   -> tr_start_date=2025-02-01, founding_date=2026-02-02..,
            #      then due_year_offset=1 and next due date for 2027 (regular)
            if tr_start_datetime > founding_datetime:
                # Set offset based on the year of the tr start
                due_year_offset = tr_start_datetime.year - founding_datetime.year
                if (
                    tr_start_datetime.month > founding_datetime.month or
                    (
                        tr_start_datetime.month == founding_datetime.month and
                        tr_start_datetime.day >= founding_datetime.day
                    )
                ):
                    # Month/day of the founding date had already passed for that year so add 1
                    due_year_offset += 1

        due_datetime = founding_datetime + datedelta.datedelta(years=due_year_offset, months=2)

        # return as this date at 23:59:59
        return due_datetime.replace(hour=23, minute=59, second=59, microsecond=0)

    @property
    def next_lr_min_date(self) -> datetime | None:
        """Retrieve the next minimum date that a Liquidation Report can be filed."""
        if self.in_liquidation and self.in_liquidation_date:
            founding_date = LegislationDatetime.as_legislation_timezone(self.founding_date).date()
            in_liquidation_date = LegislationDatetime.as_legislation_timezone(self.in_liquidation_date).date()

            next_lr_year = in_liquidation_date.year + 1
            if self.last_lr_year:
                next_lr_year = self.last_lr_year + 1

            # min date for liquidation report is based on the anniversary date
            years_to_add = next_lr_year - founding_date.year
            return founding_date + datedelta.datedelta(years=years_to_add)

    def get_lr_dates(self, lr_year: int) -> tuple[date, date]:
        """Get the liquidation report min date (anniversary) and due date for the specific year."""
        founding_date = LegislationDatetime.as_legislation_timezone(self.founding_date).date()
        lr_min_date = founding_date + datedelta.datedelta(years=lr_year - founding_date.year)
        lr_due_date = lr_min_date + datedelta.datedelta(months=2)
        return lr_min_date, lr_due_date

    def get_filed_lr_years(self, statuses: list[str]) -> set[int]:
        """Return the liquidation report years of this business's liquidation report filings in the given statuses."""
        filings = Filing.get_filings_by_type_pairs(
            self.id, [('changeOfLiquidators', 'liquidationReport')], statuses
        )
        return {
            int(lr_year) for filing in filings
            if (lr_year := filing.filing_json.get('filing', {}).get('changeOfLiquidators', {})
                .get('liquidationReportYear'))
        }

    def get_outstanding_lr_years(self, today: date | None = None) -> list[int]:
        """Return the liquidation report years that can be filed by today and have not been filed or submitted."""
        if not (self.in_liquidation and self.in_liquidation_date and self.founding_date):
            return []

        if self.last_lr_year:
            lr_year = self.last_lr_year + 1
        else:
            lr_year = LegislationDatetime.as_legislation_timezone(self.in_liquidation_date).year + 1

        filed_lr_years = self.get_filed_lr_years([
            Filing.Status.COMPLETED.value,
            Filing.Status.PAID.value,
            Filing.Status.PENDING.value,
        ])
        today = today or LegislationDatetime.datenow()

        outstanding_lr_years = []
        while self.get_lr_dates(lr_year)[0] <= today:
            if lr_year not in filed_lr_years:
                outstanding_lr_years.append(lr_year)
            lr_year += 1
        return outstanding_lr_years

    def _get_ar_date_values(self, next_ar_year):
        """Get ar min date and uncapped max date for the specific year."""
        ar_min_date = datetime(next_ar_year, 1, 1).date()
        ar_max_date = datetime(next_ar_year, 12, 31).date()
        covid_year = 2020

        if self.legal_type == self.LegalTypes.COOP.value:
            # This could extend by moving it into a table with start and end date against each year when extension
            # is required. We need more discussion to understand different scenario's which can come across in future.
            if next_ar_year == covid_year:
                # For year 2020, set the max date as October 31th next year (COVID extension).
                ar_max_date = datetime(next_ar_year + 1, 10, 31).date()
            else:
                # If this is a CO-OP, set the max date as April 30th next year.
                ar_max_date = datetime(next_ar_year + 1, 4, 30).date()
        elif self.legal_type in self.CORPS:
            # For BCOMP min date is next anniversary date.
            _founding_date = LegislationDatetime.as_legislation_timezone(self.founding_date)
            no_of_years_to_add = next_ar_year - _founding_date.year
            ar_min_date = _founding_date.date() + datedelta.datedelta(years=no_of_years_to_add)

            ar_max_date = ar_min_date + datedelta.datedelta(days=60)

        return ar_min_date, ar_max_date

    def get_ar_dates(self, next_ar_year):
        """Get ar min and max date for the specific year."""
        ar_min_date, ar_max_date = self._get_ar_date_values(next_ar_year)

        ar_max_date = min(ar_max_date, LegislationDatetime.datenow())  # ar_max_date cannot be in future

        return ar_min_date, ar_max_date

    def get_ar_due_date(self, next_ar_year):
        """Get the uncapped annual report due date for the specific year."""
        _, ar_due_date = self._get_ar_date_values(next_ar_year)

        return ar_due_date

    @property
    def mailing_address(self):
        """Return the mailing address."""
        registered_office = db.session.query(Office).filter(Office.business_id == self.id).\
            filter(Office.office_type == 'registeredOffice').one_or_none()
        if registered_office:
            return registered_office.addresses.filter(Address.address_type == 'mailing')
        elif (business_office := db.session.query(Office)  # SP/GP
              .filter(Office.business_id == self.id)
              .filter(Office.office_type == 'businessOffice').one_or_none()):
            return business_office.addresses.filter(Address.address_type == 'mailing')

        return db.session.query(Address).filter(Address.business_id == self.id). \
            filter(Address.address_type == Address.MAILING)

    @property
    def delivery_address(self):
        """Return the delivery address."""
        registered_office = db.session.query(Office).filter(Office.business_id == self.id).\
            filter(Office.office_type == 'registeredOffice').one_or_none()
        if registered_office:
            return registered_office.addresses.filter(Address.address_type == 'delivery')
        elif (business_office := db.session.query(Office)  # SP/GP
              .filter(Office.business_id == self.id)
              .filter(Office.office_type == 'businessOffice').one_or_none()):
            return business_office.addresses.filter(Address.address_type == 'delivery')

        return db.session.query(Address).filter(Address.business_id == self.id).\
            filter(Address.address_type == Address.DELIVERY)

    @property
    def is_firm(self):
        """Return if is firm, otherwise false."""
        return self.legal_type in (self.LegalTypes.SOLE_PROP, self.LegalTypes.PARTNERSHIP)

    @property
    def good_standing(self):
        """Return true if in good standing, otherwise false."""
        # A firm is always in good standing
        if self.is_firm:
            return True

        # A business in liquidation is always not in good standing
        if self.in_liquidation:
            return False

        # check transition filing for corps
        if self.legal_type in self.CORPS and self.transition_needed_but_not_filed():
            return False

        # Date of last AR or founding date if they haven't yet filed one
        last_ar_date = self.last_ar_date or self.founding_date
        # Good standing is if last AR was filed within the past 1 year, 2 months and 1 day and is in an active state
        if self.state == Business.State.ACTIVE:
            if self.restoration_expiry_date:
                return False  # A business in limited restoration is not in good standing
            else:
                # This cutoff date is a naive datetime. We need to use replace to make it timezone aware
                date_cutoff = last_ar_date + datedelta.datedelta(years=1, months=2, days=1)
                return date_cutoff.replace(tzinfo=pytz.UTC) > datetime.utcnow()
        return True

    
    def transition_needed_but_not_filed(self) -> bool:
        """Return True if no transition filed after restoration check. Otherwise, return False.

        Check whether the business needs to file Transition but has not done so.
        """
        new_act_date = LegislationDatetime.as_legislation_timezone_from_date_str('2004-03-29')
        if (
            self.legal_type == Business.LegalTypes.EXTRA_PRO_A.value or
            self.founding_date >= new_act_date
        ):
            return False  # No transition needed

        restoration_filing = aliased(Filing)
        transition_filing = aliased(Filing)

        # Transition exists condition
        transition_exists_condition = exists().where(
            and_(
                transition_filing.business_id == self.id,
                transition_filing._filing_type == FilingTypes.TRANSITION.value,
                transition_filing._status == Filing.Status.COMPLETED.value,
                transition_filing.effective_date >= restoration_filing.effective_date
            )
        )

        # Main condition
        condition = exists().where(
            and_(
                restoration_filing.business_id == self.id,
                restoration_filing._filing_type == FilingTypes.RESTORATION.value,
                restoration_filing._filing_sub_type.in_([
                    RestorationSubTypes.FULL.value,
                    RestorationSubTypes.LIMITED_TO_FULL.value
                ]),
                restoration_filing._status == Filing.Status.COMPLETED.value,
                not_(transition_exists_condition)
            )
        )

        return db.session.query(condition).scalar()

    @property
    def in_dissolution(self):
        """Return true if in dissolution, otherwise false."""
        # businesses in liquidation are not eligible for dissolution due to overdue ARs
        if self.in_liquidation and not self.transition_needed_but_not_filed():
            return False
        # check a business has a batch_processing entry that matches business_id and status is not COMPLETED
        find_in_batch_processing = db.session.query(BatchProcessing, Batch).\
            filter(BatchProcessing.business_id == self.id).\
            filter(BatchProcessing.status.notin_([BatchProcessing.BatchProcessingStatus.COMPLETED,
                                                  BatchProcessing.BatchProcessingStatus.WITHDRAWN])). \
            filter(Batch.id == BatchProcessing.batch_id).\
            filter(Batch.status != Batch.BatchStatus.COMPLETED).\
            filter(Batch.batch_type == Batch.BatchType.INVOLUNTARY_DISSOLUTION).\
            one_or_none()
        return find_in_batch_processing is not None
    
    @property
    def public_user_dod_filings(self):
        """Return the list of public user filed delay of dissolution filings for the current in progress dissolution process."""
        batch_processings: list[BatchProcessing] = BatchProcessing.find_by(business_id=self.id)
        if self.in_dissolution and len(batch_processings):
            most_recent_batch_processing = batch_processings[0]
            dissolution_start_date = most_recent_batch_processing.created_date
            relevant_filings: list[Filing] = Filing.get_filings_by_status(
                self.id,
                [Filing.Status.COMPLETED, Filing.Status.PENDING, Filing.Status.PAID],
                dissolution_start_date
            )
            return [
                filing for filing in relevant_filings
                if filing.filing_type == "dissolution"
                    and filing.filing_sub_type == "delay"
                    and not filing.submitter_roles in [UserRoles.staff, UserRoles.system]
            ]

        return []

    @property
    def is_tombstone(self):
        """Return True if it's a tombstone business, otherwise False."""
        tombstone_filing = Filing.get_filings_by_status(self.id, [Filing.Status.TOMBSTONE])
        return bool(tombstone_filing)

    def save(self):
        """Render a Business to the local cache."""
        db.session.add(self)
        db.session.commit()

    def delete(self):
        """Businesses cannot be deleted.

        TODO: Hook SQLAlchemy to block deletes
        """
        if self.dissolution_date:
            self.save()
        return self

    def json(self, slim=False):
        """Return the Business as a json object.

        None fields are not included.
        """
        slim_json = self._slim_json()
        if slim:
            return slim_json

        ar_min_date = None
        ar_max_date = None
        if self.last_ar_year or self.founding_date:
            ar_min_date, ar_max_date = self.get_ar_dates(
                (self.last_ar_year if self.last_ar_year else self.founding_date.year) + 1
            )

        next_anniversary = self.next_anniversary
        d = {
            **slim_json,
            'arMinDate': ar_min_date.isoformat() if ar_min_date else '',
            'arMaxDate': ar_max_date.isoformat() if ar_max_date else '',
            'hasRestrictions': self.restriction_ind,
            'complianceWarnings': self.compliance_warnings,
            'warnings': self.warnings,
            'lastAnnualGeneralMeetingDate': datetime.date(self.last_agm_date).isoformat() if self.last_agm_date else '',
            'lastAnnualReportDate': datetime.date(self.last_ar_date).isoformat() if self.last_ar_date else '',
            'lastLedgerTimestamp': self.last_ledger_timestamp.isoformat() if self.last_ledger_timestamp else '',
            'lastAddressChangeDate': '',
            'lastDirectorChangeDate': '',
            'naicsKey': self.naics_key,
            'naicsCode': self.naics_code,
            'naicsDescription': self.naics_description,
            'nextAnnualReport': next_anniversary.isoformat() if next_anniversary else '',
            'noDissolution': self.no_dissolution,
            'associationType': self.association_type,
            'allowedActions': self.allowable_actions,
            'alternateNames': self.get_alternate_names()
        }
        self._extend_json(d)

        return d

    def _slim_json(self):
        """Return a smaller/faster version of the business json."""
        d = {
            'adminFreeze': self.admin_freeze or False,
            'foundingDate': self.founding_date.isoformat() if self.founding_date else '',
            'goodStanding': self.good_standing,
            'identifier': self.identifier,
            'inDissolution': self.in_dissolution,
            'inLiquidation': self.in_liquidation or False,
            'legalName': self.business_legal_name,
            'legalType': self.legal_type,
            'state': self.state.name if self.state else Business.State.ACTIVE.name,
            'lastModified': self.last_modified.isoformat()
        }

        if self.tax_id:
            d['taxId'] = self.tax_id

        if self.state_filing_id:
            if (amalgamated_into := self.get_amalgamated_into()):
                d['amalgamatedInto'] = amalgamated_into
            else:
                base_url = current_app.config.get('LEGAL_API_BASE_URL')
                d['stateFiling'] = f'{base_url}/{self.identifier}/filings/{self.state_filing_id}'

        return d

    def _extend_json(self, d):
        """Include conditional fields to json."""
        if self.last_coa_date and self.last_coa_date.year > 1:
            d['lastAddressChangeDate'] = LegislationDatetime.format_as_legislation_date(self.last_coa_date)
        if self.last_cod_date and self.last_cod_date.year > 1:
            d['lastDirectorChangeDate'] = LegislationDatetime.format_as_legislation_date(self.last_cod_date)

        if self.dissolution_date:
            d['dissolutionDate'] = LegislationDatetime.format_as_legislation_date(self.dissolution_date)

        if self.fiscal_year_end_date:
            d['fiscalYearEndDate'] = datetime.date(self.fiscal_year_end_date).isoformat()

        if self.start_date:
            d['startDate'] = LegislationDatetime.format_as_legislation_date(self.start_date)

        if self.restoration_expiry_date:
            d['restorationExpiryDate'] = LegislationDatetime.format_as_legislation_date(self.restoration_expiry_date)
        if self.continuation_out_date:
            d['continuationOutDate'] = LegislationDatetime.format_as_legislation_date(self.continuation_out_date)
        if self.amalgamation_out_date:
            d['amalgamationOutDate'] = LegislationDatetime.format_as_legislation_date(self.amalgamation_out_date)

        if self.jurisdiction:
            d['jurisdiction'] = self.jurisdiction
            d['jurisdictionRegion'] = self.foreign_jurisdiction_region
            d['foreignLegalName'] = self.foreign_legal_name

        if self.accession_number:
            d['accessionNumber'] = self.accession_number

        d['hasCorrections'] = Filing.has_completed_filing(self.id, FilingTypes.CORRECTION.value)
        d['hasCourtOrders'] = Filing.has_completed_filing(self.id, FilingTypes.COURTORDER.value)

    @property
    def compliance_warnings(self):
        """Return compliance warnings."""
        if not hasattr(self, '_compliance_warnings'):
            return []

        return self._compliance_warnings

    @compliance_warnings.setter
    def compliance_warnings(self, value):
        """Set compliance warnings."""
        self._compliance_warnings = value

    @property
    def warnings(self):
        """Return warnings."""
        if not hasattr(self, '_warnings'):
            return []

        return self._warnings

    @warnings.setter
    def warnings(self, value):
        """Set warnings."""
        self._warnings = value

    @property
    def allowable_actions(self):
        """Return warnings."""
        if not hasattr(self, '_allowable_actions'):
            return {}

        return self._allowable_actions

    @allowable_actions.setter
    def allowable_actions(self, value):
        """Set warnings."""
        self._allowable_actions = value

    @classmethod
    def find_by_legal_name(cls, legal_name: str = None):
        """Given a legal_name, this will return an Active Business."""
        business = None
        if legal_name:
            try:
                business = cls.query.filter_by(legal_name=legal_name).\
                    filter_by(dissolution_date=None).one_or_none()
            except (InterfaceError, OperationalError, ResourceClosedError):
                # TODO: This usually means a misconfigured database.
                # This is not a business error if the cache is unavailable.
                return None
            except Exception:
                return None
        return business

    @classmethod
    def find_by_identifier(cls, identifier: str = None):
        """Return a Business by the id assigned by the Registrar."""
        business = None
        if identifier:
            business = cls.query.filter_by(identifier=identifier).one_or_none()
        return business

    @classmethod
    def find_by_internal_id(cls, internal_id: int = None):
        """Return a Business by the internal id."""
        business = None
        if internal_id:
            business = cls.query.filter_by(id=internal_id).one_or_none()
        return business

    @classmethod
    def find_by_tax_id(cls, tax_id: str):
        """Return a Business by the tax_id."""
        business = None
        if tax_id:
            business = cls.query.filter_by(tax_id=tax_id).one_or_none()
        return business

    @classmethod
    def get_all_by_no_tax_id(cls):
        """Return all businesses with no tax_id."""
        no_tax_id_types = [
            Business.LegalTypes.COOP.value,
            Business.LegalTypes.SOLE_PROP.value,
            Business.LegalTypes.PARTNERSHIP.value,
        ]
        businesses = (db.session.query(Business.identifier)
                      .filter(
                          ~Business.legal_type.in_(no_tax_id_types),
                          Business.tax_id == None)  # pylint: disable=singleton-comparison
                      .all())
        return businesses

    @classmethod
    def get_expired_restoration(cls):
        """Return business identifiers and legal types with an expired restoration_expiry_date."""
        businesses = (db.session.query(Business.identifier, Business.legal_type)
                      .filter(Business.restoration_expiry_date <= datetime.utcnow())
                      .all())
        return businesses

    @classmethod
    def get_filing_by_id(cls, business_identifier: int, filing_id: str):
        """Return the filings for a specific business and filing_id."""
        filing = db.session.query(Business, Filing). \
            filter(Business.id == Filing.business_id). \
            filter(Business.identifier == business_identifier). \
            filter(Filing.id == filing_id). \
            one_or_none()
        return None if not filing else filing[1]

    def get_alternate_names(self) -> dict:
        """Get alternate names for this business.

        - Return name translation (alias table) entries if any
        - Return SP DBA entries in alternate name entries if not SP
        - For SP or GP, also return an alternate name from existing business record
        - Return empty list if there are no alternate name entries
        """
        alternate_names = []

        # Get SP DBA entries if not SP
        if self.legal_type != Business.LegalTypes.SOLE_PROP:
            proprietors_query = db.session.query(
                Business.legal_type,
                Business.identifier,
                Business.legal_name,
                Business.founding_date,
                Business.start_date
            ).join(
                PartyRole, PartyRole.business_id == Business.id
            ).join(
                Party, and_(
                    Party.id == PartyRole.party_id,
                    Party.identifier == self._identifier
                )
            ).filter(
                Party.party_type == Party.PartyTypes.ORGANIZATION.value,
                PartyRole.role == PartyRole.RoleTypes.PROPRIETOR.value
            )

            for legal_type, identifier, legal_name, founding_date, start_date in proprietors_query:
                alternate_names.append({
                    'entityType': legal_type,
                    'identifier': identifier,
                    'name': legal_name,
                    'registeredDate': founding_date.isoformat(),
                    'startDate': LegislationDatetime.format_as_legislation_date(start_date) if start_date else None,
                    'type': 'DBA'
                })

        # For firms also get existing business record
        if self.is_firm:
            alternate_names.append({
                'entityType': self.legal_type,
                'identifier': self.identifier,
                'name': self.legal_name,
                'registeredDate': self.founding_date.isoformat(),
                'startDate':
                    LegislationDatetime.format_as_legislation_date(self.start_date) if self.start_date else None,
                'type': 'DBA'
            })

        return alternate_names

    def get_amalgamated_into(self) -> dict:
        """Get amalgamated into if this business is part of an amalgamation.

        Return TED:
            1. TED is Active and TING is Historical
            2. TED is Historical and TING is Historical (Yet to be Active)
        Return None:
            1. Not a TING (not part of an amalgamation)
            2. TED is Historical and TING is Active (through putBackOn filing)
        """
        if (self.state == Business.State.HISTORICAL and
            self.state_filing_id and
            (state_filing := Filing.find_by_id(self.state_filing_id)) and
                state_filing.is_amalgamation_application):
            return Amalgamation.get_revision_json(state_filing.transaction_id, state_filing.business_id)
        return None

    @classmethod
    def is_pending_amalgamating_business(cls, business_identifier):
        """Check if a business has a pending amalgamation with the provided business identifier."""
        where_clause = {'identifier': business_identifier}

        # Query the database to find amalgamation filings
        # pylint: disable=protected-access
        # pylint: disable=unsubscriptable-object
        filing = db.session.query(Filing).filter(
            Filing._status == Filing.Status.PAID.value,
            Filing._filing_type == FilingTypes.AMALGAMATIONAPPLICATION.value,
            Filing.filing_json['filing'][FilingTypes.AMALGAMATIONAPPLICATION.value]
            ['amalgamatingBusinesses'].contains([where_clause])
        ).one_or_none()

        return filing

    @classmethod
    def generate_numbered_legal_name(cls, legal_type, identifier):
        """Generate legal name for a numbered business."""
        if legal_type not in Business.BUSINESSES:
            return None

        numbered_legal_name_suffix = Business.BUSINESSES[legal_type]['numberedLegalNameSuffix']
        numbered_legal_name_prefix = ''
        if legal_type in (Business.LegalTypes.BCOMP_CONTINUE_IN.value,
                          Business.LegalTypes.ULC_CONTINUE_IN.value,
                          Business.LegalTypes.CCC_CONTINUE_IN.value,
                          Business.LegalTypes.CONTINUE_IN.value):
            numbered_legal_name_prefix = identifier[1:]
        else:
            numbered_legal_name_prefix = identifier[2:]
        return f'{numbered_legal_name_prefix} {numbered_legal_name_suffix}'

    @classmethod
    def get_next_value_from_sequence(cls, business_type: str) -> int | None:
        """Return the next value from the sequence."""
        sequence_mapping = {
            'BC': 'business_identifier_bc',  # only available in sandbox now
            'C': 'business_identifier_c',  # only available in sandbox now
            'CP': 'business_identifier_coop',
            'FM': 'business_identifier_sp_gp',
        }
        if sequence_name := sequence_mapping.get(business_type):
            return db.session.execute(text(f"SELECT nextval('{sequence_name}')")).scalar()
        return None

    @staticmethod
    def validate_identifier(identifier: str) -> bool:
        """Validate the identifier meets the Registry naming standards.

        All legal entities with BC Reg are PREFIX + 7 digits

        CP = BC COOPS prefix;
        XCP = Expro COOP prefix
        BC = BC CORPS (BEN, BC, CC, ULC)
        C = Continuation In BC CORPS (CBEN, C, CCC, CUL)
        FM = Firms (SP, GP)

        Examples:
            ie: CP1234567 or XCP1234567

        """
        if identifier[:2] == 'NR':
            return True

        if not re.match(r'^(CP|XCP|BC|C|FM)\d{7}$', identifier):
            return False

        try:
            d = int(identifier[-7:])
            if d == 0:
                return False
        except ValueError:
            return False

        return True


ASSOCIATION_TYPE_DESC: Final = {
    Business.AssociationTypes.CP_COOPERATIVE.value: 'Ordinary Cooperative',
    Business.AssociationTypes.CP_HOUSING_COOPERATIVE.value: 'Housing Cooperative',
    Business.AssociationTypes.CP_COMMUNITY_SERVICE_COOPERATIVE.value: 'Community Service Cooperative',

    Business.AssociationTypes.SP_SOLE_PROPRIETORSHIP.value: 'Sole Proprietorship',
    Business.AssociationTypes.SP_DOING_BUSINESS_AS.value: 'Sole Proprietorship (DBA)'
}


class BusinessType(BaseEnum):
    """The business type."""

    CONTINUE_IN = 'C'
    COOPERATIVE = 'CP'
    CORPORATION = 'BC'
    INDIVIDUAL = 'FP'
    PARTNERSHIP_AND_SOLE_PROP = 'FM'
    TRUST = 'TRUST'
    OTHER = 'OT'
    DEFAULT = 'OT'

    @classmethod
    def get_enum_by_value(cls, value: str) -> str | None:
        """Return the enum by value."""
        for enum_value in cls:
            if enum_value.value == value:
                return enum_value
        return None


MAX_IDENTIFIER_NUM_LENGTH: Final[int] = 7


class BusinessIdentifier:
    """The business identifier."""

    @staticmethod
    def validate_format(value: str) -> bool:
        """Validate the business identifier."""
        legal_type = value[:re.search(r'\d', value).start()]

        if legal_type not in BusinessType or (not value[value.find(legal_type) + len(legal_type):].isdigit()):
            return False

        return True

    @staticmethod
    def next_identifier(business_type: BusinessType) -> str | None:
        """Get the next identifier."""
        if not (business_type in BusinessType and
                (sequence_val := Business.get_next_value_from_sequence(business_type))):
            return None

        return f'{business_type.value}{str(sequence_val).zfill(MAX_IDENTIFIER_NUM_LENGTH)}'
