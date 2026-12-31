# Copyright © 2021 Province of British Columbia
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
"""Meta Filing support for the core domain used by the application."""
import re
from collections.abc import MutableMapping
from contextlib import suppress
from enum import Enum, auto
from typing import Final

from business_model.models import Business, DocumentType
from business_model.models import Filing as FilingStorage
from business_model.models.types.filings import FilingTypes
from legal_api.services import VersionedBusinessDetailsService as VersionService


class AutoName(str, Enum):
    """Replace autoname from Enum class."""

    # pragma warning disable S5720;
    # disable sonar cloud complaining about this signature
    def _generate_next_value_(name, start, count, last_values):  # pylint: disable=W0221,E0213 # noqa: N805
        """Return the name of the key, but in lowercase."""
        names = name.split("_")
        return "".join([x.lower() if i == 0 else x.capitalize() for i, x in enumerate(names)])
    # pragma warning enable S5720;


class ReportTitles(str, Enum):
    """Enum of the report titles."""

    ALTERATION_NOTICE = "Alteration Notice"
    CERTIFICATE = "Certificate"
    CERTIFICATE_OF_NAME_CHANGE = "Certificate Of Name Change"
    CERTIFIED_MEMORANDUM = "Certified Memorandum"
    CERTIFIED_RULES = "Certified Rules"
    NOTICE_OF_ARTICLES = "Notice of Articles"
    AMENDED_REGISTRATION_STATEMENT = "Amended Registration Statement"
    CORRECTED_REGISTRATION_STATEMENT = "Corrected Registration Statement"
    VOLUNTARY_DISSOLUTION = "Voluntary Dissolution"
    ADMINISTRATIVE_DISSOLUTION = "Administrative Dissolution"
    STATEMENT_DISSOLUTION = "Statement of Dissolution"


class ReportNames(AutoName):
    """Enum of the report names."""

    ALTERATION_NOTICE = auto()
    CERTIFICATE = auto()
    CERTIFICATE_OF_NAME_CHANGE = auto()
    CERTIFIED_MEMORANDUM = auto()
    CERTIFIED_RULES = auto()
    NOTICE_OF_ARTICLES = auto()
    AMENDED_REGISTRATION_STATEMENT = auto()


class FilingTitles(str, Enum):
    """Enum of the filing titles."""

    INCORPORATION_APPLICATION_DEFAULT = "Incorporation Application"


FILINGS: Final = {
    "adminFreeze": {
        "name": "adminFreeze",
        "title": "Admin Freeze",
        "displayName": "Admin Freeze",
        "code": "NOFEE"
    },
    "affidavit": {
        "name": "affidavit",
        "title": "Affidavit",
        "codes": {
            "CP": "AFDVT"
        }
    },
    "agmExtension": {
        "name": "agmExtension",
        "title": "AGM Extension",
        "displayName": "Annual General Meeting (AGM) Extension Request",
        "codes": {
            "BC": "AGMDT",
            "BEN": "AGMDT",
            "ULC": "AGMDT",
            "CC": "AGMDT",
            "C": "AGMDT",
            "CBEN": "AGMDT",
            "CUL": "AGMDT",
            "CCC": "AGMDT"
        },
        "additional": [
            {
                "types": ["BC", "BEN", "CC", "ULC", "C", "CBEN", "CCC", "CUL"],
                "outputs": ["letterOfAgmExtension"]
            },
        ],
    },
    "agmLocationChange": {
        "name": "agmLocationChange",
        "title": "AGM Location Change",
        "displayName": "AGM Location Change",
        "codes": {
            "BC": "AGMLC",
            "BEN": "AGMLC",
            "ULC": "AGMLC",
            "CC": "AGMLC",
            "C": "AGMLC",
            "CBEN": "AGMLC",
            "CUL": "AGMLC",
            "CCC": "AGMLC"
        },
        "additional": [
            {
                "types": ["BC", "BEN", "CC", "ULC", "C", "CBEN", "CCC", "CUL"],
                "outputs": ["letterOfAgmLocationChange"]
            },
        ]
    },
    "alteration": {
        "name": "alteration",
        "title": "Notice of Alteration Filing",
        "displayName": "Alteration",
        "codes": {
            "BC": "ALTER",
            "BEN": "ALTER",
            "ULC": "ALTER",
            "CC": "ALTER",
            "C": "ALTER",
            "CBEN": "ALTER",
            "CUL": "ALTER",
            "CCC": "ALTER",
            "BC_TO_ULC": "NOALU",
            "C_TO_CUL": "NOALU"
        },
        "additional": [
            {
                "types": ["BC", "BEN", "CC", "ULC", "C", "CBEN", "CCC", "CUL"],
                "outputs": ["noticeOfArticles"]
            },
        ]
    },
    "amalgamationApplication": {
        "name": "amalgamationApplication",
        "additional": [
            {
                "types": ["CP"],
                "outputs": ["certificateOfAmalgamation", "certifiedRules", "certifiedMemorandum",
                            "specialResolution"]
            },
            {
                "types": ["BC", "BEN", "CC", "ULC"],
                "outputs": ["noticeOfArticles", "certificateOfAmalgamation"]
            },
        ],
        "regular": {
            "name": "regularAmalgamation",
            "title": "Amalgamation Application (Regular)",
            "displayName": {
                "BC": "Amalgamation Application (Regular)",
                "BEN": "Amalgamation Application (Regular)",
                "ULC": "Amalgamation Application (Regular)",
                "CC": "Amalgamation Application (Regular)",
                "C": "Amalgamation Application (Regular)",
                "CBEN": "Amalgamation Application (Regular)",
                "CUL": "Amalgamation Application (Regular)",
                "CCC": "Amalgamation Application (Regular)",
                # coops only have the regular form, so the form type is not shown
                "CP": "Amalgamation Application",
            },
            "codes": {
                "BEN": "AMALR",
                "BC": "AMALR",
                "ULC": "AMALR",
                "CC": "AMALR",
                "CP": "OTAMA"
            }
        },
        "vertical": {
            "name": "verticalAmalgamation",
            "title": "Amalgamation Application Short-form (Vertical)",
            "displayName": "Amalgamation Application Short-form (Vertical)",
            "codes": {
                "BEN": "AMALV",
                "BC": "AMALV",
                "ULC": "AMALV",
                "CC": "AMALV"
            }
        },
        "horizontal": {
            "name": "horizontalAmalgamation",
            "title": "Amalgamation Application Short-form (Horizontal)",
            "displayName": "Amalgamation Application Short-form (Horizontal)",
            "codes": {
                "BEN": "AMALH",
                "BC": "AMALH",
                "ULC": "AMALH",
                "CC": "AMALH"
            }
        }
    },
    "amalgamationOut": {
        "name": "amalgamationOut",
        "title": "Amalgamation Out",
        "displayName": "Amalgamation Out",
        "codes": {
            "BC": "AMALO",
            "BEN": "AMALO",
            "ULC": "AMALO",
            "CC": "AMALO",
            "C": "AMALO",
            "CBEN": "AMALO",
            "CUL": "AMALO",
            "CCC": "AMALO"
        }
    },
    "annualReport": {
        "name": "annualReport",
        "title": "Annual Report Filing",
        "displayName": "Annual Report",
        "codes": {
            "CP": "OTANN",
            "BEN": "BCANN",
            "BC": "BCANN",
            "ULC": "BCANN",
            "CC": "BCANN",
            "CBEN": "BCANN",
            "C": "BCANN",
            "CUL": "BCANN",
            "CCC": "BCANN"
        }
    },
    "changeOfAddress": {
        "name": "changeOfAddress",
        "title": "Change of Address Filing",
        "displayName": "Address Change",
        "codes": {
            "CP": "OTADD",
            "BEN": "BCADD",
            "BC": "BCADD",
            "ULC": "BCADD",
            "CC": "BCADD",
            "CBEN": "BCADD",
            "C": "BCADD",
            "CUL": "BCADD",
            "CCC": "BCADD"
        },
        "additional": [
            {
                "types": ["BC", "BEN", "CC", "ULC", "C", "CBEN", "CCC", "CUL"],
                "outputs": ["noticeOfArticles"]
            },
        ]
    },
    "changeOfDirectors": {
        "name": "changeOfDirectors",
        "title": "Change of Directors Filing",
        "displayName": "Director Change",
        "codes": {
            "CP": "OTCDR",
            "BEN": "BCCDR",
            "BC": "BCCDR",
            "ULC": "BCCDR",
            "CC": "BCCDR",
            "CBEN": "BCCDR",
            "C": "BCCDR",
            "CUL": "BCCDR",
            "CCC": "BCCDR"
        },
        "free": {
            "codes": {
                "CP": "OTFDR",
                "BEN": "BCFDR",
                "BC": "BCFDR",
                "ULC": "BCFDR",
                "CC": "BCFDR",
                "CBEN": "BCFDR",
                "C": "BCFDR",
                "CUL": "BCFDR",
                "CCC": "BCFDR"
            }
        },
        "additional": [
            {
                "types": ["BC", "BEN", "CC", "ULC", "C", "CBEN", "CCC", "CUL"],
                "outputs": ["noticeOfArticles"]
            },
        ]
    },
    "changeOfLiquidators": {
        "name": "changeOfLiquidators",
        "appointLiquidator": {
            "name": "appointLiquidator",
            "title": "Notice of Appointment of Liquidator",
            "displayName": "Notice of Appointment of Liquidator",
            "codes": {
                "BEN": "NOAPL",
                "BC": "NOAPL",
                "ULC": "NOAPL",
                "CC": "NOAPL",
                "CBEN": "NOAPL",
                "C": "NOAPL",
                "CUL": "NOAPL",
                "CCC": "NOAPL"
            }
        },
        "ceaseLiquidator": {
            "name": "ceaseLiquidator",
            "title": "Notice of Ceasing to Act as Liquidator",
            "displayName": "Notice of Ceasing to Act as Liquidator",
            "codes": {
                "BEN": "NOCEL",
                "BC": "NOCEL",
                "ULC": "NOCEL",
                "CC": "NOCEL",
                "CBEN": "NOCEL",
                "C": "NOCEL",
                "CUL": "NOCEL",
                "CCC": "NOCEL"
            }
        },
        "changeAddressLiquidator": {
            "name": "changeAddressLiquidator",
            "title": "Notice of Change of Address of Liquidator and/or Liquidation Records Office",
            "displayName": "Notice of Change of Address of Liquidator and/or Liquidation Records Office",
            "codes": {
                "BEN": "NOCAL",
                "BC": "NOCAL",
                "ULC": "NOCAL",
                "CC": "NOCAL",
                "CBEN": "NOCAL",
                "C": "NOCAL",
                "CUL": "NOCAL",
                "CCC": "NOCAL"
            }
        },
        "intentToLiquidate": {
            "name": "intentToLiquidate",
            "title": "Statement of Intent to Liquidate",
            "displayName": "Statement of Intent to Liquidate",
            "codes": {
                "BEN": "LQSIN",
                "BC": "LQSIN",
                "ULC": "LQSIN",
                "CC": "LQSIN",
                "CBEN": "LQSIN",
                "C": "LQSIN",
                "CUL": "LQSIN",
                "CCC": "LQSIN"
            }
        },
        "liquidationReport": {
            "name": "liquidationReport",
            "title": "Liquidation Report",
            "displayName": "Liquidation Report",
            "codes": {
                "BEN": "LIQUR",
                "BC": "LIQUR",
                "ULC": "LIQUR",
                "CC": "LIQUR",
                "CBEN": "LIQUR",
                "C": "LIQUR",
                "CUL": "LIQUR",
                "CCC": "LIQUR"
            }
        },
    },
    "changeOfName": {
        "name": "changeOfName",
        "title": "Change of Name Filing",
        "displayName": "Legal Name Change",
        "codes": {
            "CP": "OTCON"
        }
    },
    "changeOfOfficers": {
        "name": "changeOfOfficers",
        "title": "Change of Officers Filing",
        "displayName": "Officer Change",
        "codes": {
            "CP": "NOCOI",
            "BEN": "NOCOI",
            "BC": "NOCOI",
            "ULC": "NOCOI",
            "CC": "NOCOI",
            "CBEN": "NOCOI",
            "C": "NOCOI",
            "CUL": "NOCOI",
            "CCC": "NOCOI"
        }
    },
    "changeOfReceivers": {
        "name": "changeOfReceivers",
        "amendReceiver": {
            "name": "amendReceiver",
            "title": "Amend Receiver Filing",
            "displayName": "Amend Receiver Information",
            "codes": {
                "BEN": "AMEND",
                "BC": "AMEND",
                "ULC": "AMEND",
                "CC": "AMEND",
                "CBEN": "AMEND",
                "C": "AMEND",
                "CUL": "AMEND",
                "CCC": "AMEND"
            }
        },
        "appointReceiver": {
            "name": "appointReceiver",
            "title": "Notice of Appointment of Receiver or Receiver Manager",
            "displayName": "Notice of Appointment of Receiver or Receiver Manager",
            "codes": {
                "BEN": "NOARM",
                "BC": "NOARM",
                "ULC": "NOARM",
                "CC": "NOARM",
                "CBEN": "NOARM",
                "C": "NOARM",
                "CUL": "NOARM",
                "CCC": "NOARM"
            }
        },
        "ceaseReceiver": {
            "name": "ceaseReceiver",
            "title": "Notice of Ceasing to Act as Receiver or Receiver Manager",
            "displayName": "Notice of Ceasing to Act as Receiver or Receiver Manager",
            "codes": {
                "BEN": "NOCER",
                "BC": "NOCER",
                "ULC": "NOCER",
                "CC": "NOCER",
                "CBEN": "NOCER",
                "C": "NOCER",
                "CUL": "NOCER",
                "CCC": "NOCER"
            }
        },
        "changeAddressReceiver": {
            "name": "changeAddressReceiver",
            "title": "Notice of Receiver Change of Address Filing",
            "displayName": "Notice of Receiver Change of Address Filing",
            "codes": {
                "BEN": "NOCRM",
                "BC": "NOCRM",
                "ULC": "NOCRM",
                "CC": "NOCRM",
                "CBEN": "NOCRM",
                "C": "NOCRM",
                "CUL": "NOCRM",
                "CCC": "NOCRM"
            }
        },
    },
    "changeOfRegistration": {
        "name": "changeOfRegistration",
        "title": "Change of Registration",
        "displayName": {
            "SP": "Change of Registration Application",
            "GP": "Change of Registration Application"
        },
        "codes": {
            "SP": "FMCHANGE",
            "GP": "FMCHANGE"
        },
        "additional": [
            {
                "types": ["SP", "GP"],
                "outputs": ["amendedRegistrationStatement"]
            },
        ]
    },
    "consentAmalgamationOut": {
        "name": "consentAmalgamationOut",
        "title": "Consent Amalgamation Out",
        "displayName": "6-Month Consent to Amalgamate Out",
        "codes": {
            "BC": "IAMGO",
            "BEN": "IAMGO",
            "ULC": "IAMGO",
            "CC": "IAMGO",
            "C": "IAMGO",
            "CBEN": "IAMGO",
            "CUL": "IAMGO",
            "CCC": "IAMGO"
        },
        "additional": [
            {
                "types": ["BC", "BEN", "CC", "ULC", "C", "CBEN", "CCC", "CUL"],
                "outputs": ["letterOfConsentAmalgamationOut"]
            },
        ]
    },
    "consentContinuationOut": {
        "name": "consentContinuationOut",
        "title": "Consent Continuation Out",
        "displayName": "6-Month Consent to Continue Out",
        "codes": {
            "BC": "CONTO",
            "BEN": "CONTO",
            "ULC": "CONTO",
            "CC": "CONTO",
            "C": "CONTO",
            "CBEN": "CONTO",
            "CUL": "CONTO",
            "CCC": "CONTO"
        },
        "additional": [
            {
                "types": ["BC", "BEN", "CC", "ULC", "C", "CBEN", "CCC", "CUL"],
                "outputs": ["letterOfConsent"]
            },
        ]
    },
    "continuationIn": {
        "name": "continuationIn",
        "title": "Continuation In",
        "displayName": {
            "C": "BC Limited Company Continuation Application",
            "CBEN": "BC Benefit Company Continuation Application",
            "CCC": "BC Community Contribution Company Continuation Application",
            "CUL": "BC Unlimited Liability Company Continuation Application",
        },
        "codes": {
            "C": "CONTI",
            "CBEN": "CONTI",
            "CUL": "CONTI",
            "CCC": "CONTI"
        },
        "additional": [
            {
                "types": ["C", "CBEN", "CCC", "CUL"],
                "outputs": ["noticeOfArticles", "certificateOfContinuation"]
            },
        ]
    },
    "continuationOut": {
        "name": "continuationOut",
        "title": "Continuation Out",
        "displayName": "Continuation Out",
        "codes": {
            "BC": "COUTI",
            "BEN": "COUTI",
            "ULC": "COUTI",
            "CC": "COUTI",
            "C": "COUTI",
            "CBEN": "COUTI",
            "CUL": "COUTI",
            "CCC": "COUTI"
        }
    },
    "conversion": {
        "name": "conversion",
        "title": "Conversion Ledger",
        "displayName": {
            "BEN": "Conversion",
            "SP": "Record Conversion",
            "GP": "Record Conversion",
        },
        "codes": {
            "SP": "FMCONV",
            "GP": "FMCONV"
        }
    },
    "correction": {
        "name": "correction",
        "title": "Correction",
        "displayName": "Register Correction Application",
        "codes": {
            "BEN": "CRCTN",
            "BC": "CRCTN",
            "ULC": "CRCTN",
            "CC": "CRCTN",
            "CP": "CRCTN",
            "SP": "FMCORR",
            "GP": "FMCORR",
            "CBEN": "CRCTN",
            "C": "CRCTN",
            "CUL": "CRCTN",
            "CCC": "CRCTN"
        },
        "additional": [
            {
                "types": ["BC", "BEN", "CC", "ULC", "C", "CBEN", "CCC", "CUL"],
                "outputs": ["noticeOfArticles"]
            },
            {
                "types": ["SP", "GP"],
                "outputs": ["correctedRegistrationStatement"]
            }
        ]
    },
    "courtOrder": {
        "name": "courtOrder",
        "title": "Court Order",
        "displayName": "Court Order",
        "codes": {
                "SP": "COURT",
                "GP": "COURT",
                "CP": "COURT",
                "BC": "COURT",
                "BEN": "COURT",
                "CC": "COURT",
                "ULC": "COURT",
                "C": "COURT",
                "CBEN": "COURT",
                "CUL": "COURT",
                "CCC": "COURT",
        }
    },
    "dissolution": {
        "name": "dissolution",
        "additional": [
            {
                "types": ["CP"],
                "outputs": ["certificateOfDissolution", "affidavit"]
            },
            {
                "types": ["BC", "BEN", "CC", "ULC", "C", "CBEN", "CCC", "CUL"],
                "outputs": ["certificateOfDissolution"]
            },
        ],
        "voluntary": {
            "title": ReportTitles.VOLUNTARY_DISSOLUTION.value,
            "displayName": {
                "CP": ReportTitles.VOLUNTARY_DISSOLUTION.value,
                "BC": ReportTitles.VOLUNTARY_DISSOLUTION.value,
                "BEN": ReportTitles.VOLUNTARY_DISSOLUTION.value,
                "ULC": ReportTitles.VOLUNTARY_DISSOLUTION.value,
                "CC": ReportTitles.VOLUNTARY_DISSOLUTION.value,
                "SP": ReportTitles.STATEMENT_DISSOLUTION.value,
                "GP": ReportTitles.STATEMENT_DISSOLUTION.value,
                "C": ReportTitles.VOLUNTARY_DISSOLUTION.value,
                "CBEN": ReportTitles.VOLUNTARY_DISSOLUTION.value,
                "CUL": ReportTitles.VOLUNTARY_DISSOLUTION.value,
                "CCC": ReportTitles.VOLUNTARY_DISSOLUTION.value,
            },
            "codes": {
                "CP": "DIS_VOL",
                "BC": "DIS_VOL",
                "BEN": "DIS_VOL",
                "ULC": "DIS_VOL",
                "CC": "DIS_VOL",
                "SP": "DIS_VOL",
                "GP": "DIS_VOL",
                "C": "DIS_VOL",
                "CBEN": "DIS_VOL",
                "CUL": "DIS_VOL",
                "CCC": "DIS_VOL"
            },
        },
        "administrative": {
            "title": ReportTitles.ADMINISTRATIVE_DISSOLUTION.value,
            "displayName": {
                "CP": ReportTitles.ADMINISTRATIVE_DISSOLUTION.value,
                "BC": ReportTitles.ADMINISTRATIVE_DISSOLUTION.value,
                "BEN": ReportTitles.ADMINISTRATIVE_DISSOLUTION.value,
                "ULC": ReportTitles.ADMINISTRATIVE_DISSOLUTION.value,
                "CC": ReportTitles.ADMINISTRATIVE_DISSOLUTION.value,
                "SP": ReportTitles.STATEMENT_DISSOLUTION.value,
                "GP": ReportTitles.STATEMENT_DISSOLUTION.value,
                "C": ReportTitles.ADMINISTRATIVE_DISSOLUTION.value,
                "CBEN": ReportTitles.ADMINISTRATIVE_DISSOLUTION.value,
                "CUL": ReportTitles.ADMINISTRATIVE_DISSOLUTION.value,
                "CCC": ReportTitles.ADMINISTRATIVE_DISSOLUTION.value,
            },
            "codes": {
                "CP": "DIS_VOL",
                "BC": "DIS_VOL",
                "BEN": "DIS_VOL",
                "ULC": "DIS_VOL",
                "CC": "DIS_VOL",
                "SP": "DIS_VOL",
                "GP": "DIS_VOL",
                "C": "DIS_ADM",
                "CBEN": "DIS_ADM",
                "CUL": "DIS_ADM",
                "CCC": "DIS_ADM"
            },
        },
        "delay": {
            "name": "delay",
            "title": "Delay of Dissolution",
            "displayName": "Delay of Dissolution",
            "codes": {
                "CP": "DISDE",
                "BC": "DISDE",
                "BEN": "DISDE",
                "ULC": "DISDE",
                "CC": "DISDE",
                "LLC": "DISDE",
                "C": "DISDE",
                "CBEN": "DISDE",
                "CUL": "DISDE",
                "CCC": "DISDE"
            }
        }
    },
    "incorporationApplication": {
        "name": "incorporationApplication",
        "title": "Incorporation Application",
        "displayName": {
            "BC": "BC Limited Company Incorporation Application",
            "ULC": "BC Unlimited Liability Company Incorporation Application",
            "CC": "BC Community Contribution Company Incorporation Application",
            "BEN": "BC Benefit Company Incorporation Application",
            "CP": "Incorporation Application",
        },
        "codes": {
            "BEN": "BCINC",
            "BC": "BCINC",
            "ULC": "BCINC",
            "CC": "BCINC",
            "CP": "OTINC"
        },
        "additional": [
            {
                "types": ["CP"],
                "outputs": ["certificateOfIncorporation", "certifiedRules", "certifiedMemorandum"]
            },
            {
                "types": ["BC", "BEN", "CC", "ULC"],
                "outputs": ["noticeOfArticles", "certificateOfIncorporation"]
            },
        ]
    },
    "noticeOfWithdrawal": {
        "name": "noticeOfWithdrawal",
        "title": "Notice of Withdrawal",
        "displayName": "Notice of Withdrawal",
        "codes": {
            "BC": "NWITH",
            "BEN": "NWITH",
            "ULC": "NWITH",
            "CC": "NWITH",
            "C": "NWITH",
            "CBEN": "NWITH",
            "CUL": "NWITH",
            "CCC": "NWITH"
        }
    },
    "putBackOff": {
        "name": "putBackOff",
        "title": "Put Back Off",
        "displayName": "Correction - Put Back Off",
        "code": "NOFEE"
    },
    "putBackOn": {
        "name": "putBackOn",
        "title": "Put Back On",
        "displayName": "Correction - Put Back On",
        "code": "NOFEE"
    },
    "registrarsNotation": {
        "name": "registrarsNotation",
        "title": "Registrars Notation",
        "displayName": "Registrar's Notation",
        "code": "NOFEE"
    },
    "registrarsOrder": {
        "name": "registrarsOrder",
        "title": "Registrars Order",
        "displayName": "Registrar's Order",
        "code": "NOFEE"
    },
    "registration": {
        "name": "registration",
        "title": "Registration",
        "displayName": {
            "SP": "BC Sole Proprietorship Registration",
            "GP": "BC General Partnership Registration"
        },
        "codes": {
            "SP": "FRREG",
            "GP": "FRREG"
        },
    },
    "restoration": {
        "name": "restoration",
        "additional": [
            {
                "types": ["BC", "BEN", "CC", "ULC", "C", "CBEN", "CCC", "CUL"],
                "outputs": ["noticeOfArticles", "certificateOfRestoration"]
            },
        ],
        "fullRestoration": {
            "name": "fullRestoration",
            "title": "Full Restoration",
            "displayName": "Full Restoration Application",
            "codes": {
                "BC": "RESTF",
                "BEN": "RESTF",
                "ULC": "RESTF",
                "CC": "RESTF",
                "C": "RESTF",
                "CBEN": "RESTF",
                "CUL": "RESTF",
                "CCC": "RESTF"
            }
        },
        "limitedRestoration": {
            "name": "limitedRestoration",
            "title": "Limited Restoration",
            "displayName": "Limited Restoration Application",
            "codes": {
                "BC": "RESTL",
                "BEN": "RESTL",
                "ULC": "RESTL",
                "CC": "RESTL",
                "C": "RESTL",
                "CBEN": "RESTL",
                "CUL": "RESTL",
                "CCC": "RESTL"
            }
        },
        "limitedRestorationExtension": {
            "name": "limitedRestorationExtension",
            "title": "Limited Restoration Extension",
            "displayName": "Limited Restoration Extension Application",
            "codes": {
                "BC": "RESXL",
                "BEN": "RESXL",
                "ULC": "RESXL",
                "CC": "RESXL",
                "C": "RESXL",
                "CBEN": "RESXL",
                "CUL": "RESXL",
                "CCC": "RESXL"
            }
        },
        "limitedRestorationToFull": {
            "name": "limitedRestorationToFull",
            "title": "Limited Restoration To Full",
            "displayName": "Conversion to Full Restoration Application",
            "codes": {
                "BC": "RESXF",
                "BEN": "RESXF",
                "ULC": "RESXF",
                "CC": "RESXF",
                "C": "RESXF",
                "CBEN": "RESXF",
                "CUL": "RESXF",
                "CCC": "RESXF"
            }
        }
    },
    "reviewImportedData": {
        "name": "reviewImportedData",
        "title": "Review Imported Data",
        "displayName": "Review Migrated Information",
        "code": "NOFEE"
    },
    "specialResolution": {
        "name": "specialResolution",
        "title": "Special Resolution",
        "displayName": "Special Resolution",
        "codes": {
            "CP": "SPRLN"
        },
        "additional": [
            {
                "types": ["CP"],
                "outputs": ["certifiedRules", "certifiedMemorandum"]
            },
        ]
    },
    "transition": {
        "name": "transition",
        "title": "Transition",
        "displayName": "Post Restoration Transition Application",
        "codes": {
            "BC": "TRANP",
            "BEN": "TRANP",
            "ULC": "TRANP",
            "CC": "TRANP",
            "C": "TRANP",
            "CBEN": "TRANP",
            "CUL": "TRANP",
            "CCC": "TRANP"
        },
        "additional": [
            {
                "types": ["BC", "BEN", "CC", "ULC", "C", "CBEN", "CCC", "CUL"],
                "outputs": ["noticeOfArticles"]
            },
        ]
    },
    "transparencyRegister": {
        "name": "transparencyRegister",
        "annual": {
            "name": "transparencyRegister",
            "title": "Transparency Register - Annual Filing",
            "displayName": "Transparency Register - Annual Filing",
            "codes": {
                "BC": "REGSIGIN",
                "BEN": "REGSIGIN",
                "ULC": "REGSIGIN",
                "CC": "REGSIGIN",
                "C": "REGSIGIN",
                "CBEN": "REGSIGIN",
                "CUL": "REGSIGIN",
                "CCC": "REGSIGIN"
            }
        },
        "change": {
            "name": "transparencyRegister",
            "title": "Transparency Register Filing",
            "displayName": "Transparency Register Filing",
            "codes": {
                "BC": "REGSIGIN",
                "BEN": "REGSIGIN",
                "ULC": "REGSIGIN",
                "CC": "REGSIGIN",
                "C": "REGSIGIN",
                "CBEN": "REGSIGIN",
                "CUL": "REGSIGIN",
                "CCC": "REGSIGIN"
            }
        },
        "initial": {
            "name": "transparencyRegister",
            "title": "Transparency Register Filing",
            "displayName": "Transparency Register Filing",
            "codes": {
                "BC": "REGSIGIN",
                "BEN": "REGSIGIN",
                "ULC": "REGSIGIN",
                "CC": "REGSIGIN",
                "C": "REGSIGIN",
                "CBEN": "REGSIGIN",
                "CUL": "REGSIGIN",
                "CCC": "REGSIGIN"
            }
        }
    },
}


class FilingMeta:  # pylint: disable=too-few-public-methods
    """Create all the information about a filing."""

    @staticmethod
    def display_name(business: Business, filing: FilingStorage) -> str | None:
        """Return the name of the filing to display on outputs."""
        # if filing is imported from COLIN and has custom disaply name
        if filing.meta_data and\
                (display_name := filing.meta_data.get("colinDisplayName")):
            return display_name
        # if there is no lookup
        if (
            not (names := FILINGS.get(filing.filing_type, {}).get("displayName")) and
            not (filing.filing_sub_type and
                 (names := FILINGS.get(filing.filing_type, {}).get(filing.filing_sub_type, {}).get("displayName")))
        ):
            return " ".join(word.capitalize()
                            for word in
                            re.sub(r"([A-Z])", r":\1", filing.filing_type).split(":"))

        business_revision = business
        # retrieve business revision at time of filing so legal type is correct when returned for display name
        if filing.transaction_id and \
                (bus_rev_temp := VersionService.get_business_revision_obj(filing, business.id)):
            business_revision = bus_rev_temp

        name = names.get(business_revision.legal_type) if isinstance(names, MutableMapping) else names

        if (
            (filing.filing_type in ("annualReport") and
             (year := FilingMeta.get_effective_display_year(filing.meta_data))) or
            (filing.filing_type == "changeOfLiquidators" and
             filing.filing_sub_type == "liquidationReport" and
             filing.meta_data and
             (year := filing.meta_data.get("changeOfLiquidators", {}).get("liquidationReportYear")))
        ):
            name = f"{name} ({year})"

        elif filing.filing_type in ("correction") and filing.meta_data:
            with suppress(Exception):
                # Depending on filing_json to get corrected filing until changing the parent_filing logic.
                # Now staff can correct a filing multiple time and parent_filing in the original filing will be
                # overriden with the latest correction, which cause loosing the previous correction link.
                name = FilingMeta.get_corrected_filing_name(filing, business_revision, name)

        elif filing.filing_type in ("dissolution"):
            dissolution_data = filing.meta_data.get("dissolution") if filing.meta_data else None
            if dissolution_data and dissolution_data.get("dissolutionType") == "administrative":
                name = "Administrative Dissolution"

        elif (
            filing.filing_type in ("adminFreeze") and
            filing.meta_data and
            filing.meta_data["adminFreeze"].get("freeze") is False
        ):
            name = "Admin Unfreeze"

        return name

    @staticmethod
    def get_effective_display_year(filing_meta_data: dict) -> str | None:
        """Render a year as a string, given all filing mechanisms."""
        with suppress(IndexError, KeyError, TypeError):
            return str(filing_meta_data["annualReport"]["annualReportFilingYear"])
        return None

    @staticmethod
    def get_all_outputs(business_type: str, filing_name: str) -> list:
        """Return list of all outputs."""
        filing = FILINGS.get(filing_name)

        # try to find filing sub type config if filing_name not found
        if not filing:
            for parent_filing in FILINGS.values():
                if isinstance(parent_filing, dict) and filing_name in parent_filing:
                    filing = parent_filing.get(filing_name)
                    break

        for docs in filing.get("additional", []):
            if business_type in docs.get("types", []):
                return docs.get("outputs")
        return []

    @staticmethod
    def alter_outputs(filing: FilingStorage, business: Business, outputs: set):
        """Add or remove outputs conditionally."""
        outputs = FilingMeta.alter_outputs_alteration(filing, outputs)
        outputs = FilingMeta.alter_outputs_correction(filing, business, outputs)
        outputs = FilingMeta.alter_outputs_special_resolution(filing, outputs)
        outputs = FilingMeta.alter_outputs_dissolution(filing, outputs)

    @staticmethod
    def alter_outputs_alteration(filing, outputs):
        """Handle output file list modification for alterations."""
        if filing.filing_type == "alteration" and filing.meta_data.get("alteration", {}).get("toLegalName"):
            outputs.add("certificateOfNameChange")
        return outputs

    @staticmethod
    def alter_outputs_correction(filing, business, outputs):
        """Handle output file list modification for corrections."""
        if filing.filing_type == "correction":
            correction = filing.meta_data.get("correction", {})
            if (
                correction.get("commentOnly") and
                business.legal_type in Business.CORPS and
                not correction.get("correctionBenStatement")  # BEN correction statement require NOA
            ):
                outputs.remove("noticeOfArticles")

            corrected_filing_type = filing.meta_data.get("correction", {}).get("correctedFilingType")
            if corrected_filing_type == FilingTypes.AMALGAMATIONAPPLICATION:
                if (
                    correction.get("toLegalName") or
                    correction.get("amalgamation", {}).get("amalgamatingBusinessesCorrected")
                ):
                    outputs.add("certificateOfAmalgamation")
            elif corrected_filing_type == FilingTypes.CONTINUATIONIN:
                if (
                    correction.get("toLegalName") or
                    correction.get("continuationIn")
                ):
                    outputs.add("certificateOfContinuation")
            elif (
                corrected_filing_type == FilingTypes.INCORPORATIONAPPLICATION and
                correction.get("toLegalName")
            ):
                if business.legal_type == Business.LegalTypes.COOP.value:
                    outputs.add("certificateOfNameCorrection")
                else:
                    outputs.add("certificateOfIncorporation")

            if correction.get("uploadNewRules"):
                outputs.add("certifiedRules")
            if correction.get("uploadNewMemorandum"):
                outputs.add("certifiedMemorandum")
            if correction.get("hasResolution"):
                outputs.add("specialResolution")
        return outputs

    @staticmethod
    def alter_outputs_dissolution(filing, outputs):
        """Handle output file list modification for dissolution."""
        if filing.filing_type == "dissolution":
            # Suppress Certificate of Dissolution for Admin Dissolution
            if filing.filing_sub_type == "administrative":
                outputs.discard("certificateOfDissolution")
            # Suppress Certified Memorandum and Certified Rules for Coop Voluntary Dissolution
            if filing.filing_sub_type == "voluntary" and filing.json_legal_type == Business.LegalTypes.COOP:
                outputs.discard("certifiedRules")
                outputs.discard("certifiedMemorandum")
        return outputs

    @staticmethod
    def alter_outputs_special_resolution(filing, outputs):
        """Handle output file list modification for special resolution."""
        if filing.filing_type == "specialResolution":
            outputs.discard("certifiedMemorandum")
            if "changeOfName" in filing.meta_data.get("legalFilings", []):
                outputs.add("certificateOfNameChange")
            if not filing.meta_data.get("alteration", {}).get("uploadNewRules"):
                outputs.discard("certifiedRules")
        return outputs

    @staticmethod
    def get_static_documents(filing, url_prefix):
        """Get static documents."""
        outputs = []
        if filing.filing_type == "continuationIn":
            FilingMeta._get_continuation_in_static_documents(filing, url_prefix, outputs)
        elif filing.filing_type == "continuationOut":
            FilingMeta._get_continuation_out_static_documents(filing, url_prefix, outputs)
        elif filing.filing_type == "courtOrder":
            court_order = filing.meta_data.get("courtOrder", {})
            FilingMeta._get_court_order_static_documents(court_order, url_prefix, outputs)
        elif filing.filing_type == "correction":
            FilingMeta._get_correction_static_documents(filing, url_prefix, outputs)
        return outputs

    @staticmethod
    def _get_continuation_in_static_documents(filing, url_prefix, outputs):
        continuation_in = filing.meta_data.get("continuationIn", {})
        if file_key := continuation_in.get("affidavitFileKey"):
            outputs.append({
                "name": "Unlimited Liability Corporation Information",
                "url": f"{url_prefix}/{file_key}"
            })
        if authorization_files := continuation_in.get("authorizationFiles"):
            for file in authorization_files:
                file_key = file.get("fileKey")
                outputs.append({
                    "name": file.get("fileName"),
                    "url": f"{url_prefix}/{file_key}"
                })

    @staticmethod
    def _get_continuation_out_static_documents(filing, url_prefix, outputs):
        continuation_out = filing.meta_data.get("continuationOut", {})
        for file in continuation_out.get("uploadedDocuments", []):
            if file_key := file.get("fileKey"):
                outputs.append({
                    "name": file.get("fileName"),
                    "url": f"{url_prefix}/{file_key}"
                })

    @staticmethod
    def _get_court_order_static_documents(court_order, url_prefix, outputs):
        if files := court_order.get("files"):
            for file in files:
                file_key = file.get("fileKey")
                file_name = file.get("fileName")
                document_type = file.get("documentType") or DocumentType.COURT_ORDER.value
                if file_name.lower().endswith(".pdf"):
                    # This may not be required. Doing this to align with the current behavior
                    file_name = file_name[:-4]
                outputs.append({
                    "name": file_name,
                    "url": f"{url_prefix}/{file_key}",
                    "documentType": document_type
                })

    @staticmethod
    def _get_correction_static_documents(filing, url_prefix, outputs):
        court_orders = filing.meta_data.get("courtOrders", [])
        for court_order in court_orders:
            FilingMeta._get_court_order_static_documents(court_order, url_prefix, outputs)

    @staticmethod
    def get_display_name(legal_type: str, filing_type: str, filing_sub_type: str | None = None) -> str:
        """Return display name for filing."""
        filing_dict = FILINGS.get(filing_type, None)

        if filing_sub_type:
            display_name = filing_dict[filing_sub_type]["displayName"]
            if isinstance(display_name, dict):
                display_name = display_name.get(legal_type)
        else:
            display_name = filing_dict["displayName"]
            if isinstance(display_name, dict):
                display_name = display_name.get(legal_type)

        return display_name

    @staticmethod
    def get_corrected_filing_name(filing: FilingStorage, business_revision: Business, name: str):
        """Return filing name for correction."""
        corrected_filing_type = filing.filing_json["filing"]["correction"]["correctedFilingType"]
        corrected_filing_id = filing.filing_json["filing"]["correction"]["correctedFilingId"]

        if corrected_filing_type in ["annualReport"]:
            corrected_filing = FilingStorage.find_by_id(corrected_filing_id)
            display_name = FilingMeta.display_name(business_revision, corrected_filing)
            if corrected_filing_type == "annualReport":
                return f"Correction - {display_name}"
        elif corrected_filing_type == "correction":
            corrected_filing = FilingStorage.find_by_id(corrected_filing_id)
            return FilingMeta.get_corrected_filing_name(corrected_filing, business_revision, name)
        return name
