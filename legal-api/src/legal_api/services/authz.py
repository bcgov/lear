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

# pylint: disable=too-many-lines
"""This manages all of the authentication and authorization service."""
from datetime import UTC, datetime
from enum import Enum
from http import HTTPStatus

from flask import Response, current_app, g, request
from flask.globals import request_ctx
from requests import Session, exceptions
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry
from werkzeug.exceptions import ServiceUnavailable

from business_common.utils.legislation_datetime import LegislationDatetime
from business_model.models import Business, Filing, User, UserRoles
from flask_jwt_oidc import JwtManager
from legal_api.services import flags
from legal_api.services.cache import cache
from legal_api.services.digital_credentials_auth import (
    are_digital_credentials_allowed,
    get_digital_credentials_preconditions,
)
from legal_api.services.request_context import add_account_linking_key_header, get_request_context
from legal_api.services.warnings.business.business_checks import WarningType
from legal_api.utils.util import is_temp_reg_identifier

SYSTEM_ROLE = "system"
SBC_STAFF_ROLE = "sbc_staff"
STAFF_ROLE = "staff"
CONTACT_CENTRE_STAFF_ROLE = "contact_centre_staff"
MAXIMUS_STAFF_ROLE = "maximus_staff"
SBC_FINANCE_STAFF_ROLE = "sbc_finance_staff"
BASIC_USER = "basic"
COLIN_SVC_ROLE = "colin"
PUBLIC_USER = "public_user"
ACCOUNT_IDENTITY = "account_identity"

MAX_PUBLIC_USER_DOD_FILINGS = 2

# single source for this permission name: ListActionsPermissionsAllowed.FILE_OVER_EXISTING_DRAFT
# takes its value from here, since permissions.py imports this module and not the other way around
FILE_OVER_EXISTING_DRAFT_PERMISSION = "FILE_OVER_EXISTING_DRAFT"
STAFF_DRAFT_FILING_BYPASS_FLAG = "enable-staff-draft-filing-bypass"
DRAFT_REBASE_CHECKS_FEATURE = "draftRebaseChecks"  # a value inside the enable-new-feature flag
MIGRATED_COURT_ORDER_FEATURE = "migratedCourtOrder"  # a value inside the enable-new-feature flag
ACCOUNT_SCOPED_AUTH_FEATURE = "authV2AccountId"  # a value inside the enable-new-feature flag
USER_ROLES_FEATURE = "authV2UserRoles"  # a value inside the enable-new-feature flag
AGM_EXTENSION_STAFF_REVIEW_FEATURE = "agmExtensionStaffReview"  # a value inside the enable-new-feature flag

# roles authorized() passes before any auth api call
ROLES_AUTHORIZED_BY_ROLE = [STAFF_ROLE, SYSTEM_ROLE, COLIN_SVC_ROLE, MAXIMUS_STAFF_ROLE, SBC_STAFF_ROLE,
                            CONTACT_CENTRE_STAFF_ROLE, SBC_FINANCE_STAFF_ROLE]
# Account-Id values UIs send when no account is selected
PLACEHOLDER_ACCOUNT_IDS = ["0", "undefined", "null"]


class BusinessBlocker(str, Enum):
    """Define an enum for business level blocker checks."""

    # Currently DEFAULT encapsulates a bunch of business level blocker checks
    # to make it easier to check if a business is blocked.  If there is ever a need to be more granular,
    # the individual checks within DEFAULT could be added as an individual enum item.
    DEFAULT = "DEFAULT"
    BUSINESS_FROZEN = "BUSINESS_FROZEN"
    DRAFT_PENDING = "DRAFT_PENDING"
    NOT_IN_GOOD_STANDING = "NOT_IN_GOOD_STANDING"
    AMALGAMATING_BUSINESS = "AMALGAMATING_BUSINESS"
    IN_DISSOLUTION = "IN_DISSOLUTION"
    IN_LIQUIDATION = "IN_LIQUIDATION"
    FILING_WITHDRAWAL = "FILING_WITHDRAWAL"
    MAX_DISSOLUTION_DELAYS_REACHED = "MAX_DISSOLUTION_DELAYS_REACHED"
    MIN_LR_DATE_REACHED = "MIN_LR_DATE_REACHED"
    INCOMPLETE_CORRECTION = "INCOMPLETE_CORRECTION"
    AGM_EXTENSION_IN_REVIEW = "AGM_EXTENSION_IN_REVIEW"


class BusinessRequirement(str, Enum):
    """Define an enum for business requirement scenarios."""

    EXIST = "EXIST"
    NOT_EXIST = "NOT_EXIST"
    NO_RESTRICTION = "NO_RESTRICTION"


class AuthServiceUnavailableError(ServiceUnavailable):
    """Auth api gave no usable answer, so access can be neither granted nor denied (503)."""

    description = "Authorization service is unavailable, please try again later."


def _call_auth_api(path: str, token: str, account_id: str | None = None) -> Response:
    """Return the auth api response for the given endpoint path.

    - account_id given: sent as Account-Id, so auth scopes the lookup to that account
    - no answer or a 5xx: raises AuthServiceUnavailableError
    """
    if not token:
        return None

    current_app.logger.debug(f"Auth get {path}...")
    template_url = current_app.config.get("AUTH_SVC_URL")
    auth_url = template_url + "/" if template_url[-1] != "/" else template_url
    auth_url += path

    headers = {"Authorization": "Bearer " + token}
    add_account_linking_key_header(headers)
    if account_id:
        headers["Account-Id"] = account_id
    try:
        http = Session()
        retries = Retry(total=5,
                        backoff_factor=0.1,
                        status_forcelist=[500, 502, 503, 504])
        http.mount("http://", HTTPAdapter(max_retries=retries))
        http.mount("https://", HTTPAdapter(max_retries=retries))
        resp = http.get(url=auth_url, headers=headers)
        current_app.logger.debug(f"Auth get {path} response status: {resp.status_code!s}")

    except (exceptions.ConnectionError,  # pylint: disable=broad-except
            exceptions.Timeout,
            ValueError,
            Exception) as err:
        current_app.logger.debug(err.with_traceback(None))
        current_app.logger.error(f"Auth connection failure, url: {auth_url}")
        raise AuthServiceUnavailableError from err

    if resp.status_code >= HTTPStatus.INTERNAL_SERVER_ERROR:
        current_app.logger.error(f"Auth server error {resp.status_code!s}, url: {auth_url}")
        raise AuthServiceUnavailableError
    return resp


def authorized(  # noqa: PLR0911
        identifier: str, jwt: JwtManager, action: list[str]) -> bool:
    """Assert that the user is authorized to create filings against the business identifier."""
    # if they are registry staff, they are always authorized
    if not action or not identifier or not jwt:
        return False

    if jwt.validate_roles(request_ctx.current_user, [STAFF_ROLE]) \
            or jwt.validate_roles(request_ctx.current_user, [SYSTEM_ROLE]) \
            or jwt.validate_roles(request_ctx.current_user, [COLIN_SVC_ROLE]):
        return True

    # Temporary, until granular permission in authorized_role_permissions table is implemented
    if (jwt.validate_roles(request_ctx.current_user, [MAXIMUS_STAFF_ROLE]) or
        jwt.validate_roles(request_ctx.current_user, [SBC_STAFF_ROLE]) or
        jwt.validate_roles(request_ctx.current_user, [CONTACT_CENTRE_STAFF_ROLE]) or
            jwt.validate_roles(request_ctx.current_user, [SBC_FINANCE_STAFF_ROLE])):
        return True

    # allow IDIM and Competent Authorities view access on everything
    if (
        len(action) == 1 and action[0] == "view" and
        (
            jwt.validate_roles(request_ctx.current_user, [ACCOUNT_IDENTITY]) or
            has_product("CA_SEARCH", jwt.get_token_auth_header())
        )
    ):
        return True

    if not has_any_roles(jwt, [BASIC_USER, PUBLIC_USER]) and is_new_feature_enabled(USER_ROLES_FEATURE):
        log_unauthorized_request("entity access without a basic or public user role", identifier)
        return False

    # disallow - only staff are allowed
    staff_only_actions = ["add_comment"]
    if any(elem in action for elem in staff_only_actions):
        return False

    return _has_entity_roles(identifier, jwt, action)


def _has_entity_roles(identifier: str, jwt: JwtManager, action: list[str]) -> bool:
    """Return True when auth grants the caller every action on the entity.

    - request scoped to an account (get_scoped_account_id): the caller must hold the roles through that account
    - otherwise: any account the caller belongs to counts
    """
    account_id = get_scoped_account_id()
    auth_identifier = get_auth_identifier(identifier)
    rv = _call_auth_api(f"entities/{auth_identifier}/authorizations", jwt.get_token_auth_header(), account_id)
    roles = rv.json().get("roles") if rv and rv.status_code == HTTPStatus.OK else None
    if roles and all(elem.lower() in roles for elem in action):
        return True

    if account_id:
        log_unauthorized_request("account-scoped entity access", identifier)
    return False


def get_scoped_account_id() -> str | None:
    """Return the Account-Id header when auth and pay lookups must be scoped to that account.

    - header missing or a UI placeholder: None
    - authV2AccountId off: None
    - Account-Linking-Key sent: still returned, auth validates the key against this (vendor) account
    """
    account_id = (request.headers.get("Account-Id") or "").strip()
    if not account_id or account_id.lower() in PLACEHOLDER_ACCOUNT_IDS:
        return None
    return account_id if is_new_feature_enabled(ACCOUNT_SCOPED_AUTH_FEATURE) else None


def get_auth_identifier(identifier: str) -> str:
    """Return the identifier auth holds the affiliation under.

    - temp identifier whose filing created a business: that business identifier (auth drops the temp affiliation)
    - anything else: unchanged
    """
    if not is_temp_reg_identifier(identifier):
        return identifier

    filing = Filing.get_temp_reg_filing(identifier)
    if filing and filing.business_id and (business := Business.find_by_internal_id(filing.business_id)):
        return business.identifier
    return identifier


def has_roles(jwt: JwtManager, roles: list[str]) -> bool:
    """Assert the users JWT has the required role(s).

    Assumes the JWT is already validated.
    """
    return bool(jwt.validate_roles(request_ctx.current_user, roles))


def has_any_roles(jwt: JwtManager, roles: list[str]) -> bool:
    """Assert the users JWT has any of the required role(s).

    Assumes the JWT is already validated.
    """
    return any(bool(jwt.validate_roles(request_ctx.current_user, [role])) for role in roles)


def get_allowable_filings_dict(is_authorization: bool = False):  # noqa: PLR0912
    """Return dictionary containing rules for when filings are allowed."""
    # importing here to avoid circular dependencies
    # pylint: disable=import-outside-toplevel
    from legal_api.core.filing import Filing as CoreFiling

    filing_types_compact = CoreFiling.FilingTypesCompact
    allowable_filings_dict = {
        "staff": {
            Business.State.ACTIVE: {
                "adminFreeze": {
                    "legalTypes": ["SP", "GP", "CP", "BC", "BEN", "CC", "ULC", "C", "CBEN", "CUL", "CCC"],
                },
                "agmExtension": {
                    "legalTypes": ["BC", "BEN", "ULC", "CC", "C", "CBEN", "CUL", "CCC"],
                    "blockerChecks": {
                        "business": [BusinessBlocker.DEFAULT,
                                     BusinessBlocker.NOT_IN_GOOD_STANDING,
                                     BusinessBlocker.AGM_EXTENSION_IN_REVIEW]
                    }
                },
                "agmLocationChange": {
                    "legalTypes": ["BC", "BEN", "ULC", "CC", "C", "CBEN", "CUL", "CCC"],
                    "blockerChecks": {
                        "business": [BusinessBlocker.DEFAULT, BusinessBlocker.NOT_IN_GOOD_STANDING]
                    }
                },
                "alteration": {
                    "legalTypes": ["BC", "BEN", "ULC", "CC", "C", "CBEN", "CUL", "CCC"],
                    "blockerChecks": {
                        "business": [BusinessBlocker.DEFAULT, BusinessBlocker.IN_DISSOLUTION],
                        "invalidStateFilings": ["restoration.limitedRestoration",
                                                "restoration.limitedRestorationExtension"]
                    }
                },
                "amalgamationApplication": {
                    "businessRequirement": BusinessRequirement.NO_RESTRICTION,
                    "regular": {
                        "legalTypes": ["BEN", "BC", "ULC", "CC", "C", "CBEN", "CUL", "CCC", "CP"],
                        "blockerChecks": {
                            "business": [BusinessBlocker.DEFAULT,
                                         BusinessBlocker.NOT_IN_GOOD_STANDING,
                                         BusinessBlocker.IN_DISSOLUTION],
                            "futureEffectiveFilings": [filing_types_compact.DISSOLUTION_VOLUNTARY,
                                                       filing_types_compact.DISSOLUTION_ADMINISTRATIVE]
                        }
                    },
                    "vertical": {
                        "legalTypes": ["BEN", "BC", "ULC", "CC", "C", "CBEN", "CUL", "CCC"],
                        "blockerChecks": {
                            "business": [BusinessBlocker.DEFAULT,
                                         BusinessBlocker.NOT_IN_GOOD_STANDING,
                                         BusinessBlocker.IN_DISSOLUTION],
                            "futureEffectiveFilings": [filing_types_compact.DISSOLUTION_VOLUNTARY,
                                                       filing_types_compact.DISSOLUTION_ADMINISTRATIVE]
                        }
                    },
                    "horizontal": {
                        "legalTypes": ["BEN", "BC", "ULC", "CC", "C", "CBEN", "CUL", "CCC"],
                        "blockerChecks": {
                            "business": [BusinessBlocker.DEFAULT,
                                         BusinessBlocker.NOT_IN_GOOD_STANDING,
                                         BusinessBlocker.IN_DISSOLUTION],
                            "futureEffectiveFilings": [filing_types_compact.DISSOLUTION_VOLUNTARY,
                                                       filing_types_compact.DISSOLUTION_ADMINISTRATIVE]
                        }
                    }
                },
                "amalgamationOut": {
                    "legalTypes": ["BC", "BEN", "CC", "ULC", "C", "CBEN", "CUL", "CCC"],
                    "blockerChecks": {
                        "business": [BusinessBlocker.DEFAULT, BusinessBlocker.NOT_IN_GOOD_STANDING],
                        "completedFilings": ["consentAmalgamationOut"]
                    }
                },
                "annualReport": {
                    "legalTypes": ["CP", "BEN", "BC", "ULC", "CC", "C", "CBEN", "CUL", "CCC"],
                    "blockerChecks": {
                        "business": [BusinessBlocker.DEFAULT,
                                     BusinessBlocker.IN_LIQUIDATION,
                                     BusinessBlocker.AGM_EXTENSION_IN_REVIEW]
                    }
                },
                "changeOfAddress": {
                    "legalTypes": ["CP", "BEN", "BC", "ULC", "CC", "C", "CBEN", "CUL", "CCC"],
                    "blockerChecks": {
                        "business": [BusinessBlocker.DEFAULT]
                    }
                },
                "changeOfDirectors": {
                    "legalTypes": ["CP", "BEN", "BC", "ULC", "CC", "C", "CBEN", "CUL", "CCC"],
                    "blockerChecks": {
                        "business": [BusinessBlocker.DEFAULT]
                    }
                },
                "changeOfLiquidators": {
                    "appointLiquidator": {
                        "legalTypes": ["BC", "BEN", "ULC", "CC", "C", "CBEN", "CUL", "CCC"],
                        "blockerChecks": {
                            "business": [BusinessBlocker.DEFAULT]
                        }
                    },
                    "ceaseLiquidator": {
                        "legalTypes": ["BC", "BEN", "ULC", "CC", "C", "CBEN", "CUL", "CCC"],
                        "blockerChecks": {
                            "business": [BusinessBlocker.DEFAULT],
                            "validBusiness": [BusinessBlocker.IN_LIQUIDATION]
                        }
                    },
                    "changeAddressLiquidator": {
                        "legalTypes": ["BC", "BEN", "ULC", "CC", "C", "CBEN", "CUL", "CCC"],
                        "blockerChecks": {
                            "business": [BusinessBlocker.DEFAULT],
                            "validBusiness": [BusinessBlocker.IN_LIQUIDATION]
                        }
                    },
                    "intentToLiquidate": {
                        "legalTypes": ["BC", "BEN", "ULC", "CC", "C", "CBEN", "CUL", "CCC"],
                        "blockerChecks": {
                            "business": [BusinessBlocker.DEFAULT, BusinessBlocker.IN_LIQUIDATION]
                        }
                    },
                    "liquidationReport": {
                        "legalTypes": ["BC", "BEN", "ULC", "CC", "C", "CBEN", "CUL", "CCC"],
                        "blockerChecks": {
                            "business": [BusinessBlocker.DEFAULT],
                            "validBusiness": [BusinessBlocker.IN_LIQUIDATION, BusinessBlocker.MIN_LR_DATE_REACHED]
                        }
                    },
                },
                "changeOfOfficers": {
                    "legalTypes": ["CP", "BEN", "BC", "ULC", "CC", "C", "CBEN", "CUL", "CCC"],
                    "blockerChecks": {
                        "business": [BusinessBlocker.DEFAULT]
                    }
                },
                "changeOfReceivers": {
                    "amendReceiver": {
                        "legalTypes": ["BC", "BEN", "ULC", "CC", "C", "CBEN", "CUL", "CCC"],
                        "blockerChecks": {
                            "business": [BusinessBlocker.DEFAULT]
                        }
                    },
                    "appointReceiver": {
                        "legalTypes": ["BC", "BEN", "ULC", "CC", "C", "CBEN", "CUL", "CCC"],
                        "blockerChecks": {
                            "business": [BusinessBlocker.DEFAULT]
                        }
                    },
                    "ceaseReceiver": {
                        "legalTypes": ["BC", "BEN", "ULC", "CC", "C", "CBEN", "CUL", "CCC"],
                        "blockerChecks": {
                            "business": [BusinessBlocker.DEFAULT]
                        }
                    },
                    "changeAddressReceiver": {
                        "legalTypes": ["BC", "BEN", "ULC", "CC", "C", "CBEN", "CUL", "CCC"],
                        "blockerChecks": {
                            "business": [BusinessBlocker.DEFAULT]
                        }
                    }
                },
                "changeOfRegistration": {
                    "legalTypes": ["SP", "GP"],
                    "blockerChecks": {
                        "warningTypes": [WarningType.MISSING_REQUIRED_BUSINESS_INFO],
                        "business": [BusinessBlocker.DEFAULT]
                    }
                },
                "continuationIn": {
                    "legalTypes": ["C", "CBEN", "CUL", "CCC"],
                    # only show filing when providing allowable filings not specific to a business
                    "businessRequirement": BusinessRequirement.NOT_EXIST
                },
                "consentAmalgamationOut": {
                    "legalTypes": ["BC", "BEN", "CC", "ULC", "C", "CBEN", "CUL", "CCC"],
                    "blockerChecks": {
                        "business": [BusinessBlocker.DEFAULT, BusinessBlocker.NOT_IN_GOOD_STANDING]
                    }
                },
                "consentContinuationOut": {
                    "legalTypes": ["BC", "BEN", "CC", "ULC", "C", "CBEN", "CUL", "CCC"],
                    "blockerChecks": {
                        "business": [BusinessBlocker.DEFAULT, BusinessBlocker.NOT_IN_GOOD_STANDING]
                    }
                },
                "continuationOut": {
                    "legalTypes": ["BC", "BEN", "CC", "ULC", "C", "CBEN", "CUL", "CCC"],
                    "blockerChecks": {
                        "business": [BusinessBlocker.DEFAULT, BusinessBlocker.NOT_IN_GOOD_STANDING],
                        "completedFilings": ["consentContinuationOut"]
                    }
                },
                "conversion": {
                    "legalTypes": ["SP", "GP"]
                },
                "correction": {
                    "legalTypes": ["CP", "BEN", "SP", "GP", "BC", "ULC", "CC", "C", "CBEN", "CUL", "CCC"],
                    "blockerChecks": {
                        "warningTypes": [WarningType.MISSING_REQUIRED_BUSINESS_INFO],
                        "business": [BusinessBlocker.DEFAULT]
                    }
                },
                "courtOrder": {
                    "legalTypes": ["SP", "GP", "CP", "BC", "BEN", "CC", "ULC", "C", "CBEN", "CUL", "CCC"],
                    "blockerChecks": {
                        "business": [BusinessBlocker.INCOMPLETE_CORRECTION]
                    }
                },
                "dissolution": {
                    "voluntary": {
                        "legalTypes": ["CP", "BC", "BEN", "CC", "ULC", "SP", "GP", "C", "CBEN", "CUL", "CCC"],
                        "blockerChecks": {
                            "warningTypes": [WarningType.MISSING_REQUIRED_BUSINESS_INFO],
                            "business": [BusinessBlocker.DEFAULT,
                                         BusinessBlocker.IN_DISSOLUTION]
                        }
                    },
                    "administrative": {
                        "legalTypes": ["CP", "BC", "BEN", "CC", "ULC", "SP", "GP", "C", "CBEN", "CUL", "CCC"],
                        "blockerChecks": {
                            "warningTypes": [WarningType.MISSING_REQUIRED_BUSINESS_INFO],
                            "business": [BusinessBlocker.DRAFT_PENDING]
                        }
                    },
                    "delay": {
                        "legalTypes": ["CP", "BC", "BEN", "CC", "ULC", "C", "CBEN", "CUL", "CCC"],
                        "blockerChecks": {
                            "business": [BusinessBlocker.DEFAULT],
                            "validBusiness": [BusinessBlocker.IN_DISSOLUTION]
                        }
                    }
                },
                "incorporationApplication": {
                    "legalTypes": ["CP", "BC", "BEN", "ULC", "CC"],
                    # only show filing when providing allowable filings not specific to a business
                    "businessRequirement": BusinessRequirement.NOT_EXIST
                },
                "putBackOff": {
                    "legalTypes": ["BEN", "BC", "CC", "ULC", "C", "CBEN", "CUL", "CCC"]
                },
                "registrarsNotation": {
                    "legalTypes": ["SP", "GP", "CP", "BC", "BEN", "CC", "ULC", "C", "CBEN", "CUL", "CCC"]
                },
                "registrarsOrder": {
                    "legalTypes": ["SP", "GP", "CP", "BC", "BEN", "CC", "ULC", "C", "CBEN", "CUL", "CCC"]
                },
                "registration": {
                    "legalTypes": ["SP", "GP"],
                    # only show filing when providing allowable filings not specific to a business
                    "businessRequirement": BusinessRequirement.NOT_EXIST
                },
                "reviewImportedData": {
                    "legalTypes": ["BC", "BEN", "CC", "ULC", "C", "CBEN", "CUL", "CCC"],
                    "blockerChecks": {
                        "business": [BusinessBlocker.DEFAULT]
                    }
                },
                "specialResolution": {
                    "legalTypes": ["CP"],
                    "blockerChecks": {
                        "business": [BusinessBlocker.DEFAULT]
                    }
                },
                "transition": {
                    "legalTypes": ["BC", "BEN", "CC", "ULC", "C", "CBEN", "CUL", "CCC"],
                    "blockerChecks": {
                        "business": [BusinessBlocker.DEFAULT]
                    }
                },
                "restoration": {
                    "limitedRestorationExtension": {
                        "legalTypes": ["BC", "BEN", "CC", "ULC", "C", "CBEN", "CUL", "CCC"],
                        "blockerChecks": {
                            "validStateFilings": [filing_types_compact.RESTORATION_LIMITED_RESTORATION,
                                                  filing_types_compact.RESTORATION_LIMITED_RESTORATION_EXT],
                            "business": [BusinessBlocker.DEFAULT]
                        }
                    },
                    "limitedRestorationToFull": {
                        "legalTypes": ["BC", "BEN", "CC", "ULC", "C", "CBEN", "CUL", "CCC"],
                        "blockerChecks": {
                            "validStateFilings": [filing_types_compact.RESTORATION_LIMITED_RESTORATION,
                                                  filing_types_compact.RESTORATION_LIMITED_RESTORATION_EXT],
                            "business": [BusinessBlocker.DEFAULT]
                        }
                    }
                },
                "noticeOfWithdrawal": {
                    "legalTypes": ["BC", "BEN", "CC", "ULC", "C", "CBEN", "CUL", "CCC"],
                    "blockerChecks": {
                        "business": [BusinessBlocker.FILING_WITHDRAWAL]
                    },
                    "businessRequirement": BusinessRequirement.NO_RESTRICTION
                }
            },
            Business.State.HISTORICAL: {
                "correction": {
                    "legalTypes": ["BEN", "BC", "ULC", "CC", "C", "CBEN", "CUL", "CCC"],
                    "blockerChecks": {
                        "warningTypes": [WarningType.MISSING_REQUIRED_BUSINESS_INFO],
                        "business": [BusinessBlocker.DEFAULT]
                    }
                },
                "courtOrder": {
                    "legalTypes": ["SP", "GP", "CP", "BC", "BEN", "CC", "ULC", "C", "CBEN", "CUL", "CCC"],
                    "blockerChecks": {
                        "business": [BusinessBlocker.INCOMPLETE_CORRECTION]
                    }
                },
                "putBackOn": {
                    "legalTypes": ["SP", "GP", "BEN", "CP", "BC", "CC", "ULC", "C", "CBEN", "CUL", "CCC"],
                },
                "registrarsNotation": {
                    "legalTypes": ["SP", "GP", "CP", "BC", "BEN", "CC", "ULC", "C", "CBEN", "CUL", "CCC"]
                },
                "registrarsOrder": {
                    "legalTypes": ["SP", "GP", "CP", "BC", "BEN", "CC", "ULC", "C", "CBEN", "CUL", "CCC"]
                },
                "restoration": {
                    "fullRestoration": {
                        "legalTypes": ["BC", "BEN", "CC", "ULC", "C", "CBEN", "CUL", "CCC"],
                        "blockerChecks": {
                            "invalidStateFilings": ["amalgamationOut", "continuationOut"],
                            "business": [BusinessBlocker.AMALGAMATING_BUSINESS]
                        }
                    },
                    "limitedRestoration": {
                        "legalTypes": ["BC", "BEN", "CC", "ULC", "C", "CBEN", "CUL", "CCC"],
                        "blockerChecks": {
                            "invalidStateFilings": ["amalgamationOut", "continuationOut"],
                            "business": [BusinessBlocker.AMALGAMATING_BUSINESS]
                        }
                    }
                }
            }
        },
        "general": {
            Business.State.ACTIVE: {
                "agmExtension": {
                    "legalTypes": ["BC", "BEN", "ULC", "CC", "C", "CBEN", "CUL", "CCC"],
                    "blockerChecks": {
                        "business": [BusinessBlocker.DEFAULT,
                                     BusinessBlocker.NOT_IN_GOOD_STANDING,
                                     BusinessBlocker.AGM_EXTENSION_IN_REVIEW]
                    }
                },
                "agmLocationChange": {
                    "legalTypes": ["BC", "BEN", "ULC", "CC", "C", "CBEN", "CUL", "CCC"],
                    "blockerChecks": {
                        "business": [BusinessBlocker.DEFAULT, BusinessBlocker.NOT_IN_GOOD_STANDING]
                    }
                },
                "alteration": {
                    "legalTypes": ["BC", "BEN", "ULC", "CC", "C", "CBEN", "CUL", "CCC"],
                    "blockerChecks": {
                        "business": [BusinessBlocker.DEFAULT,
                                     BusinessBlocker.NOT_IN_GOOD_STANDING,
                                     BusinessBlocker.IN_DISSOLUTION],
                        "invalidStateFilings": ["restoration.limitedRestoration",
                                                "restoration.limitedRestorationExtension"]
                    }
                },
                "amalgamationApplication": {
                    "businessRequirement": BusinessRequirement.NO_RESTRICTION,
                    "regular": {
                        "legalTypes": ["BEN", "BC", "ULC", "CC", "C", "CBEN", "CUL", "CCC"],
                        "blockerChecks": {
                            "business": [BusinessBlocker.DEFAULT,
                                         BusinessBlocker.NOT_IN_GOOD_STANDING,
                                         BusinessBlocker.IN_DISSOLUTION],
                            "futureEffectiveFilings": [filing_types_compact.DISSOLUTION_VOLUNTARY,
                                                       filing_types_compact.DISSOLUTION_ADMINISTRATIVE]
                        }
                    },
                    "vertical": {
                        "legalTypes": ["BEN", "BC", "ULC", "CC", "C", "CBEN", "CUL", "CCC"],
                        "blockerChecks": {
                            "business": [BusinessBlocker.DEFAULT,
                                         BusinessBlocker.NOT_IN_GOOD_STANDING,
                                         BusinessBlocker.IN_DISSOLUTION],
                            "futureEffectiveFilings": [filing_types_compact.DISSOLUTION_VOLUNTARY,
                                                       filing_types_compact.DISSOLUTION_ADMINISTRATIVE]
                        }
                    },
                    "horizontal": {
                        "legalTypes": ["BEN", "BC", "ULC", "CC", "C", "CBEN", "CUL", "CCC"],
                        "blockerChecks": {
                            "business": [BusinessBlocker.DEFAULT,
                                         BusinessBlocker.NOT_IN_GOOD_STANDING,
                                         BusinessBlocker.IN_DISSOLUTION],
                            "futureEffectiveFilings": [filing_types_compact.DISSOLUTION_VOLUNTARY,
                                                       filing_types_compact.DISSOLUTION_ADMINISTRATIVE]
                        }
                    }
                },
                "annualReport": {
                    "legalTypes": ["CP", "BEN", "BC", "ULC", "CC", "C", "CBEN", "CUL", "CCC"],
                    "blockerChecks": {
                        "business": [BusinessBlocker.DEFAULT,
                                     BusinessBlocker.IN_LIQUIDATION,
                                     BusinessBlocker.AGM_EXTENSION_IN_REVIEW]
                    }
                },
                "changeOfAddress": {
                    "legalTypes": ["CP", "BEN", "BC", "ULC", "CC", "C", "CBEN", "CUL", "CCC"],
                    "blockerChecks": {
                        "business": [BusinessBlocker.DEFAULT],
                    }
                },
                "changeOfDirectors": {
                    "legalTypes": ["CP", "BEN", "BC", "ULC", "CC", "C", "CBEN", "CUL", "CCC"],
                    "blockerChecks": {
                        "business": [BusinessBlocker.DEFAULT]
                    }
                },
                "changeOfOfficers": {
                    "legalTypes": ["CP", "BEN", "BC", "ULC", "CC", "C", "CBEN", "CUL", "CCC"],
                    "blockerChecks": {
                        "business": [BusinessBlocker.DEFAULT]
                    }
                },
                "changeOfRegistration": {
                    "legalTypes": ["SP", "GP"],
                    "blockerChecks": {
                        "warningTypes": [WarningType.MISSING_REQUIRED_BUSINESS_INFO],
                        "business": [BusinessBlocker.DEFAULT]
                    }
                },
                "consentAmalgamationOut": {
                    "legalTypes": ["BC", "BEN", "CC", "ULC", "C", "CBEN", "CUL", "CCC"],
                    "blockerChecks": {
                        "business": [BusinessBlocker.DEFAULT, BusinessBlocker.NOT_IN_GOOD_STANDING]
                    }
                },
                "consentContinuationOut": {
                    "legalTypes": ["BC", "BEN", "CC", "ULC", "C", "CBEN", "CUL", "CCC"],
                    "blockerChecks": {
                        "business": [BusinessBlocker.DEFAULT, BusinessBlocker.NOT_IN_GOOD_STANDING]
                    }
                },
                "continuationIn": {
                    "legalTypes": ["C", "CBEN", "CUL", "CCC"],
                    # only show filing when providing allowable filings not specific to a business
                    "businessRequirement": BusinessRequirement.NOT_EXIST
                },
                "dissolution": {
                    "voluntary": {
                        "legalTypes": ["CP", "BC", "BEN", "CC", "ULC", "SP", "GP", "C", "CBEN", "CUL", "CCC"],
                        "blockerChecks": {
                            "warningTypes": [WarningType.MISSING_REQUIRED_BUSINESS_INFO],
                            "business": [BusinessBlocker.DEFAULT,
                                         BusinessBlocker.NOT_IN_GOOD_STANDING,
                                         BusinessBlocker.IN_DISSOLUTION]
                        }
                    },
                    "delay": {
                        "legalTypes": ["CP", "BC", "BEN", "CC", "ULC", "C", "CBEN", "CUL", "CCC"],
                        "blockerChecks": {
                            "business": [BusinessBlocker.DEFAULT, BusinessBlocker.MAX_DISSOLUTION_DELAYS_REACHED],
                            "validBusiness": [BusinessBlocker.IN_DISSOLUTION]
                        }
                    }
                },
                "incorporationApplication": {
                    "legalTypes": ["CP", "BC", "BEN", "ULC", "CC"],
                    # only show filing when providing allowable filings not specific to a business
                    "businessRequirement": BusinessRequirement.NOT_EXIST
                },
                "registration": {
                    "legalTypes": ["SP", "GP"],
                    # only show filing when providing allowable filings not specific to a business
                    "businessRequirement": BusinessRequirement.NOT_EXIST
                },
                "specialResolution": {
                    "legalTypes": ["CP"],
                    "blockerChecks": {
                        "business": [BusinessBlocker.DEFAULT,
                                     BusinessBlocker.NOT_IN_GOOD_STANDING]
                    }
                },
                "reviewImportedData": {
                    "legalTypes": ["BC", "BEN", "CC", "ULC", "C", "CBEN", "CUL", "CCC"],
                    "blockerChecks": {
                        "business": [BusinessBlocker.DEFAULT]
                    }
                },
                "transition": {
                    "legalTypes": ["BC", "BEN", "CC", "ULC", "C", "CBEN", "CUL", "CCC"],
                    "blockerChecks": {
                        "business": [BusinessBlocker.DEFAULT]
                    }
                },
                CoreFiling.FilingTypes.TRANSPARENCY_REGISTER.value: {
                    "annual": {
                        "legalTypes": ["BC", "BEN", "CC", "ULC", "C", "CBEN", "CUL", "CCC"],
                        "blockerChecks": {
                            "business": [BusinessBlocker.BUSINESS_FROZEN],
                            "futureEffectiveFilings": [CoreFiling.FilingTypes.INCORPORATIONAPPLICATION.value]
                        }
                    },
                    "change": {
                        "legalTypes": ["BC", "BEN", "CC", "ULC", "C", "CBEN", "CUL", "CCC"],
                        "blockerChecks": {
                            "business": [BusinessBlocker.BUSINESS_FROZEN],
                            "futureEffectiveFilings": [CoreFiling.FilingTypes.INCORPORATIONAPPLICATION.value]
                        }
                    },
                    "initial": {
                        "legalTypes": ["BC", "BEN", "CC", "ULC", "C", "CBEN", "CUL", "CCC"],
                        "blockerChecks": {
                            "business": [BusinessBlocker.BUSINESS_FROZEN],
                            "futureEffectiveFilings": [CoreFiling.FilingTypes.INCORPORATIONAPPLICATION.value]
                        }
                    }
                }
            },
            Business.State.HISTORICAL: {}
        }
    }

    request_context = get_request_context()
    enabled_filings: list[str] = (flags.value("enabled-specific-filings",
                                              request_context.user,
                                              request_context.account_id)).split(",")

    filings_to_check = [
        ("changeOfLiquidators", "appointLiquidator", "staff"),
        ("changeOfLiquidators", "ceaseLiquidator", "staff"),
        ("changeOfLiquidators", "changeAddressLiquidator", "staff"),
        ("changeOfLiquidators", "intentToLiquidate", "staff"),
        ("changeOfLiquidators", "liquidationReport", "staff"),
        ("changeOfReceivers", "amendReceiver", "staff"),
        ("changeOfReceivers", "appointReceiver", "staff"),
        ("changeOfReceivers", "ceaseReceiver", "staff"),
        ("changeOfReceivers", "changeAddressReceiver", "staff"),
        ("dissolution", "delay", "staff"),
        ("dissolution", "delay", "general"),
        ("transition", None, "staff"),
        ("transition", None, "general")
    ]
    for filing_type, filing_sub_type, user_type in filings_to_check:
        filing_key = f"{filing_type}.{filing_sub_type}" if filing_sub_type else filing_type
        if filing_key not in enabled_filings:
            # the filing is not enabled so remove the filing information from the allowable filings dict
            if filing_sub_type:
                del allowable_filings_dict[user_type][Business.State.ACTIVE.value][filing_type][filing_sub_type]
            else:
                del allowable_filings_dict[user_type][Business.State.ACTIVE.value][filing_type]

    enabled_features = flags.value(
        "enable-new-feature",
        request_context.user,
        request_context.account_id,
    ) or []
    if "reviewImportedData" not in enabled_features:
        for user_type_dict in allowable_filings_dict.values():
            for business_state_dict in user_type_dict.values():
                business_state_dict.pop("reviewImportedData", None)

    # Remove some alteration blockers when authorization is not required
    if not is_authorization:
        for user_type_dict in allowable_filings_dict.values():
            alteration_blockers = (
                user_type_dict
                    .get(Business.State.ACTIVE, {})
                    .get("alteration", {})
                    .get("blockerChecks", {})
            )

            if not alteration_blockers:
                continue

            if BusinessBlocker.NOT_IN_GOOD_STANDING in alteration_blockers.get("business", []):
                alteration_blockers["business"].remove(BusinessBlocker.NOT_IN_GOOD_STANDING)

            if "restoration.limitedRestoration" in alteration_blockers.get("invalidStateFilings", []):
                alteration_blockers["invalidStateFilings"].remove("restoration.limitedRestoration")

            if "restoration.limitedRestorationExtension" in alteration_blockers.get("invalidStateFilings", []):
                alteration_blockers["invalidStateFilings"].remove(
                    "restoration.limitedRestorationExtension"
                )

    return allowable_filings_dict


def is_allowed(business: Business, # noqa: PLR0913
               state: Business.State,
               filing_type: str,
               legal_type: str,
               jwt: JwtManager,
               sub_filing_type: str | None = None,
               filing: Filing = None):
    """Is allowed to do filing."""
    is_ignore_draft_blockers = False
    is_authorization = True

    if filing:
        if filing.status not in [Filing.Status.DRAFT.value,
                                 Filing.Status.CHANGE_REQUESTED.value,
                                 Filing.Status.APPROVED.value]:
            return False  # common for all filings
        else:
            is_ignore_draft_blockers = True

    # Special case: handling authorization for amalgamation application
    # this check is to make sure that amalgamation application is not allowed/authorized with continue in corps
    if filing_type == "amalgamationApplication" and legal_type in ["C", "CBEN", "CUL", "CCC"]:
        return False
    allowable_filings = get_allowed_filings(business, state, legal_type, jwt, is_ignore_draft_blockers, is_authorization)

    for allowable_filing in allowable_filings:
        if (
            allowable_filing["name"] == filing_type and
            (not sub_filing_type or allowable_filing["type"] == sub_filing_type)
        ):
            return True

    return False


def get_could_files(jwt: JwtManager, business_type: str, business_state: str):
    """Get allowable actions."""
    allowed_filings = [] if is_competent_authority(jwt) else get_could_file(business_type, business_state, jwt)

    result = {
        "filing": {
            "filingTypes": allowed_filings
        }
    }
    return result


def get_allowable_actions(jwt: JwtManager, business: Business):
    """Get allowable actions."""
    if is_competent_authority(jwt):
        allowed_filings = []
    else:
        allowed_filings = get_allowed_filings(business, business.state, business.legal_type, jwt)

    base_url = current_app.config.get("LEGAL_API_BASE_URL")
    filing_submission_url = f"{base_url}/{business.identifier}/filings"

    result = {
        "filing": {
            "filingSubmissionLink": filing_submission_url,
            "filingTypes": allowed_filings
        },
        "digitalBusinessCard": are_digital_credentials_allowed(business, jwt),
        "digitalBusinessCardPreconditions": get_digital_credentials_preconditions(business),
        "viewAll": is_competent_authority(jwt)
    }
    if business.legal_type in Business.CORPS:
        result["arReminder"] = (business.state == Business.State.ACTIVE)

    return result


def get_could_file(legal_type: str,
                   state: str,
                   jwt: JwtManager):
    """Get allowed type of filing types for the current user."""
    # importing here to avoid circular dependencies
    # pylint: disable=import-outside-toplevel
    from legal_api.core.meta import FilingMeta

    user_role = "general"
    if jwt.contains_role(request_ctx.current_user, [STAFF_ROLE, SYSTEM_ROLE, COLIN_SVC_ROLE]):
        user_role = "staff"

    bs_state = getattr(Business.State, state, "")

    allowable_filings = get_allowable_filings_dict().get(user_role, {}).get(bs_state, {})
    could_filing_types = []

    for allowable_filing_key, allowable_filing_value in allowable_filings.items():
        allowable_filing_legal_types = allowable_filing_value.get("legalTypes", [])

        if allowable_filing_legal_types:
            is_allowable = legal_type in allowable_filing_legal_types
            allowable_filing_type = {"name": allowable_filing_key,
                                     "displayName": FilingMeta.get_display_name(legal_type, allowable_filing_key)}
            could_filing_types = add_allowable_filing_type(is_allowable,
                                                           could_filing_types,
                                                           allowable_filing_type)
            continue

        filing_sub_type_items = \
            filter(lambda x: isinstance(x[1], dict) and legal_type in
                   x[1].get("legalTypes", []), allowable_filing_value.items())

        for filing_sub_type_item_key, _ in filing_sub_type_items:

            allowable_filing_sub_type = {"name": allowable_filing_key,
                                         "type": filing_sub_type_item_key,
                                         "displayName": FilingMeta.get_display_name(legal_type,
                                                                                    allowable_filing_key,
                                                                                    filing_sub_type_item_key)}
            could_filing_types = add_allowable_filing_type(True,
                                                           could_filing_types,
                                                           allowable_filing_sub_type)

    return could_filing_types


def get_draft_bypass_blockers(business: Business,
                              is_ignore_draft_blockers: bool,
                              business_blocker_dict: dict) -> tuple[list, dict]:
    """Return (bypass allowlist, DRAFT-ignoring blocker dict) for the staff draft bypass."""
    bypass_filing_types = [] if is_ignore_draft_blockers else get_staff_draft_bypass_filing_types()
    if not bypass_filing_types:
        return [], business_blocker_dict
    return bypass_filing_types, business_blocker_check(business, True, draft_status_only=True)


def select_blocker_dict(filing_key: str,
                        sub_type_key: str | None,
                        bypass_filing_types: list,
                        bypass_blocker_dict: dict,
                        business_blocker_dict: dict) -> dict:
    """Pick the DRAFT-ignoring blockers when the filing (or 'filingType.subType') key is allowlisted."""
    if filing_key in bypass_filing_types or \
            (sub_type_key and f"{filing_key}.{sub_type_key}" in bypass_filing_types):
        return bypass_blocker_dict
    return business_blocker_dict


def get_allowed_filings(business: Business,   # noqa: PLR0913
                        state: Business.State,
                        legal_type: str,
                        jwt: JwtManager,
                        is_ignore_draft_blockers: bool = False,
                        is_authorization: bool = False
                        ):
    """Get allowed type of filing types for the current user."""
    # importing here to avoid circular dependencies
    # pylint: disable=import-outside-toplevel
    from legal_api.core.meta import FilingMeta

    user_role = "general"
    if jwt.contains_role(request_ctx.current_user, [STAFF_ROLE, SYSTEM_ROLE, COLIN_SVC_ROLE]):
        user_role = "staff"

    state_filing = None
    if business and business.state_filing_id:
        state_filing = Filing.find_by_id(business.state_filing_id)

    # doing this check up front to cache result
    business_blocker_dict: dict = business_blocker_check(business, is_ignore_draft_blockers)
    bypass_filing_types, bypass_blocker_dict = get_draft_bypass_blockers(business,
                                                                         is_ignore_draft_blockers,
                                                                         business_blocker_dict)
    allowable_filings = get_allowable_filings_dict(is_authorization).get(user_role, {}).get(state, {})
    allowable_filing_types = []

    for allowable_filing_key, allowable_filing_value in allowable_filings.items():
        # skip if business does not exist and filing is not required
        # skip if this filing does not need to be returned for existing businesses

        business_status = allowable_filing_value.get("businessRequirement", BusinessRequirement.EXIST)

        if business_status != BusinessRequirement.NO_RESTRICTION and \
                bool(business) ^ (business_status == BusinessRequirement.EXIST):
            continue

        allowable_filing_legal_types = allowable_filing_value.get("legalTypes", [])

        if allowable_filing_legal_types:
            blocker_dict = select_blocker_dict(allowable_filing_key, None, bypass_filing_types,
                                               bypass_blocker_dict, business_blocker_dict)
            is_blocker = has_blocker(business, state_filing, allowable_filing_value, blocker_dict)
            is_include_legal_type = legal_type in allowable_filing_legal_types
            is_allowable = not is_blocker and is_include_legal_type
            allowable_filing_type = {"name": allowable_filing_key,
                                     "displayName": FilingMeta.get_display_name(legal_type, allowable_filing_key),
                                     "feeCode": Filing.get_fee_code(legal_type, allowable_filing_key)}
            allowable_filing_types = add_allowable_filing_type(is_allowable,
                                                               allowable_filing_types,
                                                               allowable_filing_type)
            continue

        filing_sub_type_items = \
            filter(lambda x: isinstance(x[1], dict) and legal_type in
                   x[1].get("legalTypes", []), allowable_filing_value.items())

        for filing_sub_type_item_key, filing_sub_type_item_value in filing_sub_type_items:
            blocker_dict = select_blocker_dict(allowable_filing_key, filing_sub_type_item_key,
                                               bypass_filing_types, bypass_blocker_dict, business_blocker_dict)
            is_allowable = not has_blocker(business, state_filing, filing_sub_type_item_value, blocker_dict)

            allowable_filing_sub_type = {"name": allowable_filing_key,
                                         "type": filing_sub_type_item_key,
                                         "displayName": FilingMeta.get_display_name(legal_type,
                                                                                    allowable_filing_key,
                                                                                    filing_sub_type_item_key),
                                         "feeCode": Filing.get_fee_code(legal_type,
                                                                        allowable_filing_key,
                                                                        filing_sub_type_item_key)}
            allowable_filing_types = add_allowable_filing_type(is_allowable,
                                                               allowable_filing_types,
                                                               allowable_filing_sub_type)

    return allowable_filing_types


def is_new_feature_enabled(feature: str, user: User | None = None, account_id: str | None = None) -> bool:
    """Return True when the feature is in the enable-new-feature flag.

    Evaluated for the request's user and account, or for the user and account given (eg: the submitter of a
    filing, when the request comes from a service account).
    """
    if user is None and account_id is None:
        request_context = get_request_context()
        user, account_id = request_context.user, request_context.account_id
    enabled_features = flags.value("enable-new-feature", user, account_id) or []
    return feature in enabled_features


def _without_line_breaks(value) -> str:
    """Return the value as one line, so request input cannot forge log entries."""
    return str(value).replace("\r", "").replace("\n", "")


def log_unauthorized_request(subject: str, identifier: str) -> None:
    """Warn that an authenticated caller was denied."""
    current_app.logger.warning(
        "Unauthorized request for %s: %s, from username: %s, accountId: %s, app-name: %s",
        subject,
        _without_line_breaks(identifier),
        g.jwt_oidc_token_info.get("preferred_username"),
        _without_line_breaks(get_request_context().account_id),
        _without_line_breaks(request.headers.get("app-name")))


def auth_v2_denied(feature: str, subject: str, identifier: str, jwt: JwtManager, action: list[str]) -> bool:
    """Return True (and log) when the auth-v2 gate is on and the caller is not authorized."""
    if is_new_feature_enabled(feature) and not authorized(identifier, jwt, action):
        log_unauthorized_request(subject, identifier)
        return True
    return False


def is_account_member(jwt: JwtManager, account_id: str) -> bool:
    """Return True when the caller is staff / system or belongs to the account."""
    if has_any_roles(jwt, [STAFF_ROLE, SYSTEM_ROLE]):
        return True
    return get_account_products(jwt.get_token_auth_header(), str(account_id)) is not None


def account_membership_denied(feature: str, subject: str, account_id: str, jwt: JwtManager) -> bool:
    """Return True (and log) when the auth-v2 gate is on and the caller does not belong to the account."""
    if is_new_feature_enabled(feature) and not is_account_member(jwt, account_id):
        log_unauthorized_request(subject, account_id)
        return True
    return False


def is_draft_rebase_checks_enabled() -> bool:
    """Return True when draftRebaseChecks is in the enable-new-feature flag."""
    return is_new_feature_enabled(DRAFT_REBASE_CHECKS_FEATURE)


def staff_draft_bypass_flag_value() -> list:
    """Return the bypass allowlist of filing types (or 'filingType.subType' keys) from the LD flag.

    Non-list values fail closed: a comma string would substring-match in callers
    ('dissolution' would match inside 'dissolution.delay').
    """
    request_context = get_request_context()
    bypass_filing_types = flags.value(STAFF_DRAFT_FILING_BYPASS_FLAG,
                                      request_context.user,
                                      request_context.account_id)
    return bypass_filing_types if isinstance(bypass_filing_types, list) else []


def filed_by_staff(filing: Filing) -> bool | None:
    """Return the filing's submitter side: True staff/system, False public user, None when never recorded."""
    if filing.submitter_roles is None:
        return None
    return filing.submitter_roles in [UserRoles.staff.value, UserRoles.system.value]


def is_draft_rebase_scoped_filing(filing_type: str, filing_sub_type: str | None = None) -> bool:
    """Return True when the bypass allowlist covers the filing type.

    Draft-rebase enforcement (ownership 403s, tasks lockout) only applies where the
    feature is live; legacy filing types keep today's behavior. Unlike
    get_staff_draft_bypass_filing_types, this is not permission-gated — enforcement
    scope is about the filing, not the caller.
    """
    bypass_filing_types = staff_draft_bypass_flag_value()
    return filing_type in bypass_filing_types or \
        (filing_sub_type is not None and f"{filing_type}.{filing_sub_type}" in bypass_filing_types)


def get_staff_draft_bypass_filing_types() -> list:
    """Return the filing type keys the current user may file while other drafts exist.

    Empty unless the user holds FILE_OVER_EXISTING_DRAFT; the LD flag holds the
    allowlist of filing types (or 'filingType.subType' keys).
    """
    # importing here to avoid circular dependencies
    # pylint: disable=import-outside-toplevel
    from legal_api.services.permissions import PermissionService

    authorized_permissions = PermissionService.get_authorized_permissions_for_user()
    if not authorized_permissions or \
            FILE_OVER_EXISTING_DRAFT_PERMISSION not in authorized_permissions:
        return []

    return staff_draft_bypass_flag_value()


def has_blocker(business: Business, # noqa: PLR0911
                state_filing: Filing,
                allowable_filing: dict,
                business_blocker_dict: dict):
    """Return True if allowable filing has a blocker."""
    if not business:
        return False

    if not (blocker_checks := allowable_filing.get("blockerChecks", {})):
        return False

    if has_business_blocker(blocker_checks, business_blocker_dict):
        return True

    if has_blocker_valid_state_filing(state_filing, blocker_checks):
        return True

    if has_blocker_invalid_state_filing(state_filing, blocker_checks):
        return True

    if has_blocker_completed_filing(business, blocker_checks):
        return True
    
    if has_blocker_max_filing(business, blocker_checks):
        return True

    if has_blocker_future_effective_filing(business, blocker_checks):
        return True

    return bool(has_blocker_warning_filing(business.warnings, blocker_checks))


def has_business_blocker(blocker_checks: dict, business_blocker_dict: dict):
    """Return True if the business has a default blocker."""
    invalid_business_blocker_checks = blocker_checks.get("business", [])
    valid_business_blocker_checks = blocker_checks.get("validBusiness", [])
    if not (invalid_business_blocker_checks or valid_business_blocker_checks):
        return False

    for business_blocker_check_type in invalid_business_blocker_checks:
        if business_blocker_dict[business_blocker_check_type]:
            return True
    
    for valid_business_blocker_check_type in valid_business_blocker_checks:
        if not business_blocker_dict[valid_business_blocker_check_type]:
            return True

    return False


def business_blocker_check(business: Business, is_ignore_draft_blockers: bool = False,
                           draft_status_only: bool = False):
    """Return True if the business has a default blocker condition."""
    business_blocker_checks: dict = {
        BusinessBlocker.DEFAULT: False,
        BusinessBlocker.BUSINESS_FROZEN: False,
        BusinessBlocker.DRAFT_PENDING: False,
        BusinessBlocker.NOT_IN_GOOD_STANDING: False,
        BusinessBlocker.AMALGAMATING_BUSINESS: False,
        BusinessBlocker.IN_DISSOLUTION: False,
        BusinessBlocker.IN_LIQUIDATION: False,
        BusinessBlocker.FILING_WITHDRAWAL: False,
        BusinessBlocker.MAX_DISSOLUTION_DELAYS_REACHED: False,
        BusinessBlocker.MIN_LR_DATE_REACHED: False,
        BusinessBlocker.INCOMPLETE_CORRECTION: False,
        BusinessBlocker.AGM_EXTENSION_IN_REVIEW: False
    }

    if not business:
        return business_blocker_checks

    # loaded once for the default blocker and the AGM Extension in review. Every blocker status is loaded,
    # as a request in review still blocks when the draft blockers are ignored
    blocker_filings = Filing.get_filings_by_status(business.id, get_blocker_filing_statuses())
    if has_blocker_filing(business, is_ignore_draft_blockers, draft_status_only, blocker_filings):
        business_blocker_checks[BusinessBlocker.DRAFT_PENDING] = True
        business_blocker_checks[BusinessBlocker.DEFAULT] = True

    if business.admin_freeze:
        business_blocker_checks[BusinessBlocker.BUSINESS_FROZEN] = True
        business_blocker_checks[BusinessBlocker.DEFAULT] = True

    if not business.good_standing:
        business_blocker_checks[BusinessBlocker.NOT_IN_GOOD_STANDING] = True

    if business.get_amalgamated_into():
        business_blocker_checks[BusinessBlocker.AMALGAMATING_BUSINESS] = True

    if business.in_dissolution:
        business_blocker_checks[BusinessBlocker.IN_DISSOLUTION] = True

    if business.in_liquidation:
        business_blocker_checks[BusinessBlocker.IN_LIQUIDATION] = True
        if business.next_lr_min_date and LegislationDatetime.datenow() >= business.next_lr_min_date:
            business_blocker_checks[BusinessBlocker.MIN_LR_DATE_REACHED] = True

    if has_notice_of_withdrawal_filing_blocker(business, is_ignore_draft_blockers):
        business_blocker_checks[BusinessBlocker.FILING_WITHDRAWAL] = True

    if len(business.public_user_dod_filings) >= MAX_PUBLIC_USER_DOD_FILINGS:
        business_blocker_checks[BusinessBlocker.MAX_DISSOLUTION_DELAYS_REACHED] = True

    if has_incomplete_correction_filing(business, exclude_drafts=draft_status_only):
        business_blocker_checks[BusinessBlocker.INCOMPLETE_CORRECTION] = True

    if any(is_agm_extension_in_review(f) for f in blocker_filings):
        business_blocker_checks[BusinessBlocker.AGM_EXTENSION_IN_REVIEW] = True

    return business_blocker_checks


def get_blocker_filing_statuses(is_ignore_draft_blockers: bool = False, draft_status_only: bool = False) -> list:
    """Return the filing statuses that block a new filing. With no flag set it is every one of them."""
    filing_statuses = [Filing.Status.PENDING.value,
                       Filing.Status.PENDING_CORRECTION.value,
                       Filing.Status.ERROR.value,
                       Filing.Status.PAID.value]
    if not is_ignore_draft_blockers:
        filing_statuses.extend([Filing.Status.DRAFT.value,
                                Filing.Status.AWAITING_REVIEW.value,
                                Filing.Status.CHANGE_REQUESTED.value,
                                Filing.Status.APPROVED.value])
    elif draft_status_only:
        # the staff draft bypass ignores DRAFT filings only; in-review filings still block
        filing_statuses.extend([Filing.Status.AWAITING_REVIEW.value,
                                Filing.Status.CHANGE_REQUESTED.value,
                                Filing.Status.APPROVED.value])
    return filing_statuses


def has_blocker_filing(business: Business, is_ignore_draft_blockers: bool = False,
                       draft_status_only: bool = False, blocker_filings: list | None = None):
    """Check if there are any incomplete states filings. This is a blocker because it needs to be completed first.

    blocker_filings: the filings in every blocker status, when the caller has already loaded them.
    """
    # importing here to avoid circular dependencies
    # pylint: disable=import-outside-toplevel
    from legal_api.core.filing import Filing as CoreFiling

    filing_statuses = get_blocker_filing_statuses(is_ignore_draft_blockers, draft_status_only)
    if blocker_filings is None:
        blocker_filings = Filing.get_filings_by_status(business.id, filing_statuses)
    # an AGM Extension in review only blocks the filings that list AGM_EXTENSION_IN_REVIEW
    if any(f.status in filing_statuses and not is_agm_extension_in_review(f) for f in blocker_filings):
        return True

    filing_types = [CoreFiling.FilingTypes.ALTERATION.value, CoreFiling.FilingTypes.CORRECTION.value]
    excluded_statuses = [Filing.Status.DRAFT.value] if is_ignore_draft_blockers else []
    blocker_filing_matches = Filing.get_incomplete_filings_by_types(business.id, filing_types, excluded_statuses)
    return any(blocker_filing_matches)


def is_agm_extension_in_review(filing: Filing) -> bool:
    """Return True for an AGM Extension request that is waiting on a staff decision."""
    # importing here to avoid circular dependencies
    # pylint: disable=import-outside-toplevel
    from legal_api.core.filing import Filing as CoreFiling

    return (filing.filing_type == CoreFiling.FilingTypes.AGMEXTENSION.value
            and filing.status == Filing.Status.AWAITING_REVIEW.value)


def has_blocker_valid_state_filing(state_filing: Filing, blocker_checks: dict):
    """Check if there is a required state filing that business does not have."""
    if not (state_filing_types := blocker_checks.get("validStateFilings", [])):
        return False

    if not state_filing:
        return True

    return not has_filing_match(state_filing, state_filing_types)


def has_blocker_invalid_state_filing(state_filing: Filing, blocker_checks: dict):
    """Check if business has an invalid state filing."""
    if not (state_filing_types := blocker_checks.get("invalidStateFilings", [])):
        return False

    if not state_filing:
        return False

    return has_filing_match(state_filing, state_filing_types)


def has_blocker_completed_filing(business: Business, blocker_checks: dict):
    """Check if business has an completed filing."""
    if not (complete_filing_types := blocker_checks.get("completedFilings", [])):
        return False

    filing_type_pairs = [(parse_filing_info(x)) for x in complete_filing_types]
    completed_filings = Filing.get_filings_by_type_pairs(business.id,
                                                         filing_type_pairs,
                                                         [Filing.Status.COMPLETED.value],
                                                         True)

    return len(completed_filings) != len(complete_filing_types)


def has_blocker_max_filing(business: Business, blocker_checks: dict):
    """Check if business has too many of the filing."""
    for filing_type_pair_info, max in blocker_checks.get("maxFilings", {}).items():
        filing_type_pair = parse_filing_info(filing_type_pair_info)
        filings = Filing.get_filings_by_type_pairs(business.id,
                                                             [filing_type_pair],
                                                             [Filing.Status.COMPLETED.value,
                                                              Filing.Status.PAID.value,
                                                              Filing.Status.PENDING.value])
        if len(filings) >= max:
            return True

    return False


def has_blocker_future_effective_filing(business: Business, blocker_checks: dict):
    """Check if business has a future effective filing."""
    if not (fed_filing_types := blocker_checks.get("futureEffectiveFilings", [])):
        return False

    filing_type_pairs = [(parse_filing_info(x)) for x in fed_filing_types]

    pending_filings = Filing.get_filings_by_type_pairs(business.id,
                                                       filing_type_pairs,
                                                       [Filing.Status.PENDING.value, Filing.Status.PAID.value],
                                                       True)

    now = datetime.now(UTC)
    is_fed = any(f.effective_date > now for f in pending_filings)

    return is_fed


def has_filing_match(filing: Filing, filing_types: list):
    """Return if filing matches any filings provided in filing_types arg ."""
    for type in filing_types:
        filing_type, filing_sub_type = parse_filing_info(type)
        if is_filing_type_match(filing, filing_type, filing_sub_type):
            return True

    return False


def is_filing_type_match(filing: Filing, filing_type: str, filing_sub_type: str):
    """Return if the filing type and filing sub-type matches.  Skip matching on sub-type if value is None."""
    if not filing_sub_type:
        return filing.filing_type == filing_type

    return filing.filing_type == filing_type and filing.filing_sub_type == filing_sub_type


def parse_filing_info(filing_info: str):
    """Parse the filing info from a string that separates filing type and filing sub-type with a period."""
    filing_info = filing_info.split(".")
    filing_type = filing_info[0]
    filing_sub_type = filing_info[1] if len(filing_info) > 1 else None
    return filing_type, filing_sub_type


def has_blocker_warning_filing(warnings: list, blocker_checks: dict):
    """Return if business has a warning that blocks filing."""
    if not (blocker_warning_filings := blocker_checks.get("warningTypes", [])):
        return False

    warning_types = [x["warningType"] for x in warnings]
    # update to only keep unique warning types
    warning_types = list(set(warning_types))
    warning_matches = any(x for x in warning_types if x in blocker_warning_filings)
    return warning_matches


def has_notice_of_withdrawal_filing_blocker(business: Business, is_ignore_draft_blockers: bool = False):
    """Check if there are any blockers specific to Notice of Withdrawal."""
    if business.admin_freeze:
        return True

    filing_statuses = [Filing.Status.PENDING.value,
                       Filing.Status.PENDING_CORRECTION.value,
                       Filing.Status.ERROR.value]
    if not is_ignore_draft_blockers:
        filing_statuses.append(Filing.Status.DRAFT.value)
    blocker_filing_matches = Filing.get_filings_by_status(business.id, filing_statuses)
    if any(blocker_filing_matches):
        return True

    now = datetime.now(UTC)
    paid_filings = Filing.get_filings_by_status(business.id, [Filing.Status.PAID.value])
    return not any(f.effective_date and f.effective_date > now for f in paid_filings)


def has_incomplete_correction_filing(business: Business, exclude_drafts: bool = False) -> bool:
    """Check if the business has an incomplete correction filing."""
    # importing here to avoid circular dependencies
    # pylint: disable=import-outside-toplevel
    from legal_api.core.filing import Filing as CoreFiling

    if not business or not business.id:
        return False

    excluded_statuses = [Filing.Status.DRAFT.value] if exclude_drafts else []
    blocker_filing_matches = Filing.get_incomplete_filings_by_types(business.id,
                                                                    [CoreFiling.FilingTypes.CORRECTION.value],
                                                                    excluded_statuses)
    return any(blocker_filing_matches)


def get_allowed(state: Business.State, legal_type: str, jwt: JwtManager):
    """Get allowed type of filing types for the current user."""
    user_role = "general"
    if jwt.contains_role(request_ctx.current_user, [STAFF_ROLE, SYSTEM_ROLE, COLIN_SVC_ROLE]):
        user_role = "staff"

    allowable_filings = get_allowable_filings_dict().get(user_role, {}).get(state, {})
    allowable_filing_types = []
    for allowable_filing_key, allowable_filing_value in allowable_filings.items():
        if legal_types := allowable_filing_value.get("legalTypes", None):
            if legal_type in legal_types:
                allowable_filing_types.append(allowable_filing_key)
        else:
            sub_filing_types = [x for x in allowable_filing_value.items()
                                if isinstance(x[1], dict) and legal_type in x[1].get("legalTypes")]
            if sub_filing_types:
                allowable_filing_types.append({
                    allowable_filing_key: [sub_filing_type[0] for sub_filing_type in sub_filing_types]
                })

    return allowable_filing_types


def add_allowable_filing_type(is_allowable: bool = False,
                              allowable_filing_types: list | None = None,
                              allowable_filing_type: dict | None = None):
    """Append allowable filing type."""
    if is_allowable:
        allowable_filing_types.append(allowable_filing_type)

    return allowable_filing_types


def _account_products_cache_key(_, account_id: str | None = None) -> str:
    """Return the cache key: account plus caller, so one member's result is never served to another caller."""
    account_id = account_id or request.headers.get("Account-Id", None)
    caller = (getattr(g, "jwt_oidc_token_info", None) or {}).get("sub")
    return f"account_products_{account_id}_{caller}"


@cache.cached(timeout=600, make_cache_key=_account_products_cache_key, cache_none=True)
def get_account_products(token: str, account_id: str | None = None) -> list:
    """Return the account products of the org identified by the account id."""
    account_id = account_id or request.headers.get("Account-Id", None)
    resp = _call_auth_api(f"orgs/{account_id}/products?include_hidden=true", token)
    if not resp or resp.status_code != HTTPStatus.OK or not isinstance(resp.json(), list):
        return None
    return resp.json()


def get_linked_account_id(token: str) -> int | str | None:
    """Return the source (firm) account bound to the request's Account-Linking-Key, or None if auth refuses it.

    - requires Account-Linking-Key header which is forwarded by _call_auth_api
    """
    resp = _call_auth_api("linking-keys/validate", token, get_scoped_account_id())
    if not resp or resp.status_code != HTTPStatus.OK:
        return None
    return (resp.json() or {}).get("accountId")


def has_product(code: str, token: str) -> bool:
    """Return if the user has the active product subscription for the given code.

    - auth unavailable: False, a product pass is only ever an extra grant
    """
    try:
        user_products = get_account_products(token)
    except AuthServiceUnavailableError:
        return False
    if not user_products or not isinstance(user_products, list):
        return False

    return any(p["code"] == code and p["subscriptionStatus"] == "ACTIVE" for p in user_products)


def is_competent_authority(jwt: JwtManager) -> bool:
    """Return if the user has the active ca_search subscription."""
    return has_product("CA_SEARCH", jwt.get_token_auth_header())
