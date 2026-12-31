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

"""Tests to assure the Authorization Services.

Test-Suite to ensure that the Authorization Service is working as expected.
"""
import random

import copy
from enum import Enum
from http import HTTPStatus

import pytest
import requests
from datedelta import datedelta
from unittest.mock import patch, PropertyMock
from flask import g, jsonify
from requests import Response

from business_common.utils.datetime import datetime
from business_model.models import Business, Filing, RegistrationBootstrap
from legal_api import create_app
from legal_api.services.authz import BASIC_USER, COLIN_SVC_ROLE, CONTACT_CENTRE_STAFF_ROLE , MAXIMUS_STAFF_ROLE, \
    PUBLIC_USER, STAFF_ROLE, SBC_STAFF_ROLE, SBC_FINANCE_STAFF_ROLE, AuthServiceUnavailableError, BusinessBlocker, \
    authorized, business_blocker_check, get_auth_identifier, is_allowed, get_allowed, get_allowed_filings, get_allowable_actions, get_allowable_filings_dict, \
    get_linked_account_id, get_staff_draft_bypass_filing_types, has_blocker_filing, is_draft_rebase_scoped_filing
from legal_api.services.permissions import PermissionService
from legal_api.services.warnings.business.business_checks import WarningType
from registry_schemas.example_data import (
    AGM_EXTENSION,
    AGM_LOCATION_CHANGE,
    ALTERATION_FILING_TEMPLATE,
    AMALGAMATION_OUT,
    ANNUAL_REPORT,
    CHANGE_OF_REGISTRATION_TEMPLATE,
    CONSENT_AMALGAMATION_OUT,
    CONSENT_CONTINUATION_OUT,
    CONTINUATION_IN,
    CONTINUATION_OUT,
    CORRECTION_AR,
    DISSOLUTION,
    FILING_TEMPLATE,
    INCORPORATION_FILING_TEMPLATE,
    PUT_BACK_OFF,
    PUT_BACK_ON,
    RESTORATION,
)
from tests import integration_authorization, not_github_ci
from tests.unit.models import factory_batch, factory_batch_processing, factory_business, factory_filing, factory_incomplete_statuses, factory_completed_filing
from tests.unit.services.utils import create_business, create_header, helper_create_jwt, jwt_request_context, \
    mock_new_feature


DELAY_DISSOLUTION = {
    "dissolutionType": "delay",
    "delayType": "default"
}

def test_jwt_manager_initialized(jwt):
    """Assert that the jwt_manager is created as part of the fixtures."""
    assert jwt


@not_github_ci
def test_jwt_manager_correct_test_config(app_request, jwt):
    """Assert that the test configuration for the JWT is working as expected."""
    message = 'This is a protected end-point'
    protected_route = '/fake_jwt_route'

    @app_request.route(protected_route)
    @jwt.has_one_of_roles([STAFF_ROLE])
    def get():
        return jsonify(message=message)

    # assert that JWT is setup correctly for a known role
    token = helper_create_jwt(jwt, [STAFF_ROLE])
    headers = {'Authorization': 'Bearer ' + token, 'Account-Id': 1}
    rv = app_request.test_client().get(protected_route, headers=headers)
    assert rv.status_code == HTTPStatus.OK

    # assert the JWT fails for an unknown role
    token = helper_create_jwt(jwt, ['SHOULD-FAIL'])
    headers = {'Authorization': 'Bearer ' + token, 'Account-Id': 1}
    rv = app_request.test_client().get(protected_route, headers=headers)
    assert rv.status_code == HTTPStatus.UNAUTHORIZED


TEST_AUTHZ_DATA = [
    ('staff_role',  # test name
     'CP1234567',  # business identifier
     'happy-staff',  # username
     [STAFF_ROLE],  # roles
     ['view', 'edit'],  # allowed actions
     ['edit'],  # requested action
     HTTPStatus.OK),  # expected response
    ('colin svc role', 'CP1234567', 'CP1234567', [COLIN_SVC_ROLE], ['view', 'edit'], ['edit'],
     HTTPStatus.OK),
    ('authorized_user', 'CP0001237', 'CP1234567', [BASIC_USER], ['view', 'edit'], ['edit'],
     HTTPStatus.OK),
    ('unauthorized_user', 'CP1234567', 'Not-Match-Identifier', [BASIC_USER], None, ['edit'],
     HTTPStatus.METHOD_NOT_ALLOWED),
    ('missing_action', 'CP1234567', 'Not-Match-Identifier', [BASIC_USER], None, None,
     HTTPStatus.METHOD_NOT_ALLOWED),
    ('invalid_action', 'CP1234567', 'Not-Match-Identifier', [BASIC_USER], None, ['scrum'],
     HTTPStatus.METHOD_NOT_ALLOWED),
    ('add_comment_not_allowed', 'CP0001237', 'CP1234567', [BASIC_USER], None, ['add_comment'],
     HTTPStatus.METHOD_NOT_ALLOWED),
]


class FilingKey(str, Enum):
    """Define an enum for expected allowable filing keys."""

    ADMN_FRZE = 'ADMN_FRZE'
    IA_CP = 'IA_CP'
    IA_BC = 'IA_BC'
    IA_BEN = 'IA_BEN'
    IA_CC = 'IA_CC'
    IA_ULC = 'IA_ULC'
    CONTINUATION_IN_C = 'CONTINUATION_IN_C'
    CONTINUATION_IN_CBEN = 'CONTINUATION_IN_CBEN'
    CONTINUATION_IN_CCC = 'CONTINUATION_IN_CCC'
    CONTINUATION_IN_CUL = 'CONTINUATION_IN_CUL'
    REG_SP = 'REG_SP'
    REG_GP = 'REG_GP'
    CORRCTN = 'CORRCTN'
    CORRCTN_FIRMS = 'CORRCTN_FIRMS'
    AR_CP = 'AR_CP'
    AR_CORPS = 'AR_CORPS'
    COA_CP = 'COA_CP'
    COA_CORPS = 'COA_CORPS'
    COD_CP = 'COD_CP'
    COD_CORPS = 'COD_CORPS'
    COO_CORPS = 'COO_CORPS'
    COURT_ORDER = 'COURT_ORDER'
    VOL_DISS = 'VOL_DISS'
    ADM_DISS = 'ADM_DISS'
    VOL_DISS_FIRMS = 'VOL_DISS_FIRMS'
    ADM_DISS_FIRMS = 'ADM_DISS_FIRMS'
    DELAY_DISS = 'DELAY_DISS'
    AMALGAMATION_OUT = 'AMALGAMATION_OUT'
    REGISTRARS_NOTATION = 'REGISTRARS_NOTATION'
    REGISTRARS_ORDER = 'REGISTRARS_ORDER'
    SPECIAL_RESOLUTION = 'SPECIAL_RESOLUTION'
    AGM_EXTENSION = 'AGM_EXTENSION'
    AGM_LOCATION_CHANGE = 'AGM_LOCATION_CHANGE'
    ALTERATION = 'ALTERATION'
    CONSENT_AMALGAMATION_OUT = 'CONSENT_AMALGAMATION_OUT'
    CONSENT_CONTINUATION_OUT = 'CONSENT_CONTINUATION_OUT'
    CONTINUATION_OUT = 'CONTINUATION_OUT'
    TRANSITION = 'TRANSITION'
    CHANGE_OF_REGISTRATION = 'CHANGE_OF_REGISTRATION'
    CONV_FIRMS = 'CONV_FIRM'
    RESTRN_FULL_CORPS = 'RESTRN_FULL_CORPS'
    RESTRN_LTD_CORPS = 'RESTRN_LTD_CORPS'
    RESTRN_LTD_EXT_CORPS = 'RESTRN_LTD_EXT_CORPS'
    RESTRN_LTD_EXT_LLC = 'RESTRN_LTD_EXT_LLC'
    RESTRN_LTD_TO_FULL_CORPS = 'RESTRN_LTD_TO_FULL_CORPS'
    RESTRN_LTD_TO_FULL_LLC = 'RESTRN_LTD_TO_FULL_LLC'
    PUT_BACK_OFF = 'PUT_BACK_OFF'
    PUT_BACK_ON = 'PUT_BACK_ON'
    AMALGAMATION_REGULAR = 'AMALGAMATION_REGULAR'
    AMALGAMATION_REGULAR_CP = 'AMALGAMATION_REGULAR_CP'
    AMALGAMATION_VERTICAL = 'AMALGAMATION_VERTICAL'
    AMALGAMATION_HORIZONTAL = 'AMALGAMATION_HORIZONTAL'
    NOTICE_OF_WITHDRAWAL = 'NOTICE_OF_WITHDRAWAL'
    TRANSPARENCY_REGISTER_ANNUAL = 'TRANSPARENCY_REGISTER_ANNUAL'
    TRANSPARENCY_REGISTER_CHANGE = 'TRANSPARENCY_REGISTER_CHANGE'
    TRANSPARENCY_REGISTER_INITIAL = 'TRANSPARENCY_REGISTER_INITIAL'
    CHANGE_OF_RECEIVERS_APPOINT = 'CHANGE_OF_RECEIVERS_APPOINT'
    CHANGE_OF_RECEIVERS_CEASE = 'CHANGE_OF_RECEIVERS_CEASE'
    CHANGE_OF_RECEIVERS_ADDRESS = 'CHANGE_OF_RECEIVERS_ADDRESS'
    CHANGE_OF_RECEIVERS_AMEND = 'CHANGE_OF_RECEIVERS_AMEND'
    CHANGE_OF_LIQUIDATORS_APPOINT = 'CHANGE_OF_LIQUIDATORS_APPOINT'
    CHANGE_OF_LIQUIDATORS_CEASE = 'CHANGE_OF_LIQUIDATORS_CEASE'
    CHANGE_OF_LIQUIDATORS_ADDRESS = 'CHANGE_OF_LIQUIDATORS_ADDRESS'
    CHANGE_OF_LIQUIDATORS_INTENT = 'CHANGE_OF_LIQUIDATORS_INTENT'
    CHANGE_OF_LIQUIDATORS_REPORT = 'CHANGE_OF_LIQUIDATORS_REPORT'
    REVIEW_IMPORTED_DATA = 'REVIEW_IMPORTED_DATA'


EXPECTED_DATA = {
    FilingKey.ADMN_FRZE: {'displayName': 'Admin Freeze', 'feeCode': 'NOFEE', 'name': 'adminFreeze'},
    FilingKey.AR_CP: {'displayName': 'Annual Report', 'feeCode': 'OTANN', 'name': 'annualReport'},
    FilingKey.AR_CORPS: {'displayName': 'Annual Report', 'feeCode': 'BCANN', 'name': 'annualReport'},
    FilingKey.COA_CP: {'displayName': 'Address Change', 'feeCode': 'OTADD', 'name': 'changeOfAddress'},
    FilingKey.COA_CORPS: {'displayName': 'Address Change', 'feeCode': 'BCADD', 'name': 'changeOfAddress'},
    FilingKey.COD_CP: {'displayName': 'Director Change', 'feeCode': 'OTCDR', 'name': 'changeOfDirectors'},
    FilingKey.COD_CORPS: {'displayName': 'Director Change', 'feeCode': 'BCCDR', 'name': 'changeOfDirectors'},
    FilingKey.COO_CORPS: {'displayName': 'Officer Change', 'feeCode': 'NOCOI', 'name': 'changeOfOfficers'},
    FilingKey.CORRCTN: {'displayName': 'Register Correction Application', 'feeCode': 'CRCTN', 'name': 'correction'},
    FilingKey.CORRCTN_FIRMS: {'displayName': 'Register Correction Application', 'feeCode': 'FMCORR',
                              'name': 'correction'},
    FilingKey.COURT_ORDER: {'displayName': 'Court Order', 'feeCode': 'COURT', 'name': 'courtOrder'},
    FilingKey.VOL_DISS: {'displayName': 'Voluntary Dissolution', 'feeCode': 'DIS_VOL',
                         'name': 'dissolution', 'type': 'voluntary'},
    FilingKey.ADM_DISS: {'displayName': 'Administrative Dissolution', 'feeCode': 'DIS_ADM',
                         'name': 'dissolution', 'type': 'administrative'},
    FilingKey.VOL_DISS_FIRMS: {'displayName': 'Statement of Dissolution', 'feeCode': 'DIS_VOL',
                               'name': 'dissolution', 'type': 'voluntary'},
    FilingKey.ADM_DISS_FIRMS: {'displayName': 'Statement of Dissolution', 'feeCode': 'DIS_ADM',
                               'name': 'dissolution', 'type': 'administrative'},
    FilingKey.DELAY_DISS: {'displayName': 'Delay of Dissolution', 'feeCode': 'DISDE',
                               'name': 'dissolution', 'type': 'delay'},
    FilingKey.AMALGAMATION_OUT: {'displayName': 'Amalgamation Out', 'feeCode': 'AMALO', 'name': 'amalgamationOut'},
    FilingKey.REGISTRARS_NOTATION: {'displayName': "Registrar's Notation", 'feeCode': 'NOFEE',
                                    'name': 'registrarsNotation'},
    FilingKey.REGISTRARS_ORDER: {'displayName': "Registrar's Order", 'feeCode': 'NOFEE', 'name': 'registrarsOrder'},
    FilingKey.SPECIAL_RESOLUTION: {'displayName': 'Special Resolution', 'feeCode': 'SPRLN', 'name': 'specialResolution'},
    FilingKey.AGM_EXTENSION: {'displayName': 'Annual General Meeting (AGM) Extension Request', 'feeCode': 'AGMDT', 'name': 'agmExtension'},
    FilingKey.AGM_LOCATION_CHANGE: {'displayName': 'AGM Location Change', 'feeCode': 'AGMLC', 'name': 'agmLocationChange'},
    FilingKey.ALTERATION: {'displayName': 'Alteration', 'feeCode': 'ALTER', 'name': 'alteration'},
    FilingKey.CONSENT_AMALGAMATION_OUT: {'displayName': '6-Month Consent to Amalgamate Out', 'feeCode': 'IAMGO',
                                         'name': 'consentAmalgamationOut'},
    FilingKey.CONSENT_CONTINUATION_OUT: {'displayName': '6-Month Consent to Continue Out', 'feeCode': 'CONTO',
                                         'name': 'consentContinuationOut'},
    FilingKey.CONTINUATION_OUT: {'displayName': 'Continuation Out', 'feeCode': 'COUTI', 'name': 'continuationOut'},
    FilingKey.TRANSITION: {'displayName': 'Post Restoration Transition Application', 'feeCode': 'TRANP', 'name': 'transition'},
    FilingKey.IA_CP: {'displayName': 'Incorporation Application', 'feeCode': 'OTINC',
                      'name': 'incorporationApplication'},
    FilingKey.IA_BC: {'displayName': 'BC Limited Company Incorporation Application', 'feeCode': 'BCINC',
                      'name': 'incorporationApplication'},
    FilingKey.IA_BEN: {'displayName': 'BC Benefit Company Incorporation Application', 'feeCode': 'BCINC',
                       'name': 'incorporationApplication'},
    FilingKey.IA_CC: {'displayName': 'BC Community Contribution Company Incorporation Application', 'feeCode': 'BCINC',
                      'name': 'incorporationApplication'},
    FilingKey.IA_ULC: {'displayName': 'BC Unlimited Liability Company Incorporation Application', 'feeCode': 'BCINC',
                       'name': 'incorporationApplication'},
    FilingKey.CONTINUATION_IN_C: {'displayName': 'BC Limited Company Continuation Application', 'feeCode': 'CONTI',
                                  'name': 'continuationIn'},
    FilingKey.CONTINUATION_IN_CBEN: {'displayName': 'BC Benefit Company Continuation Application', 'feeCode': 'CONTI',
                                     'name': 'continuationIn'},
    FilingKey.CONTINUATION_IN_CCC: {'displayName': 'BC Community Contribution Company Continuation Application',
                                    'feeCode': 'CONTI', 'name': 'continuationIn'},
    FilingKey.CONTINUATION_IN_CUL: {'displayName': 'BC Unlimited Liability Company Continuation Application',
                                    'feeCode': 'CONTI', 'name': 'continuationIn'},
    FilingKey.REG_SP: {'displayName': 'BC Sole Proprietorship Registration', 'feeCode': 'FRREG',
                       'name': 'registration'},
    FilingKey.REG_GP: {'displayName': 'BC General Partnership Registration', 'feeCode': 'FRREG',
                       'name': 'registration'},
    FilingKey.CHANGE_OF_REGISTRATION: {'displayName': 'Change of Registration Application', 'feeCode': 'FMCHANGE',
                                       'name': 'changeOfRegistration'},
    FilingKey.CONV_FIRMS: {'displayName': 'Record Conversion', 'feeCode': 'FMCONV', 'name': 'conversion'},
    FilingKey.RESTRN_FULL_CORPS: {'displayName': 'Full Restoration Application', 'feeCode': 'RESTF',
                                  'name': 'restoration', 'type': 'fullRestoration'},
    FilingKey.RESTRN_LTD_CORPS: {'displayName': 'Limited Restoration Application', 'feeCode': 'RESTL',
                                 'name': 'restoration', 'type': 'limitedRestoration'},
    FilingKey.RESTRN_LTD_EXT_CORPS: {'displayName': 'Limited Restoration Extension Application', 'feeCode': 'RESXL',
                                     'name': 'restoration', 'type': 'limitedRestorationExtension'},
    FilingKey.RESTRN_LTD_TO_FULL_CORPS: {'displayName': 'Conversion to Full Restoration Application', 'feeCode': 'RESXF',
                                         'name': 'restoration', 'type': 'limitedRestorationToFull'},
    FilingKey.RESTRN_LTD_EXT_LLC: {'displayName': 'Limited Restoration Extension Application', 'feeCode': None,
                                   'name': 'restoration', 'type': 'limitedRestorationExtension'},
    FilingKey.RESTRN_LTD_TO_FULL_LLC: {'displayName': 'Conversion to Full Restoration Application', 'feeCode': None,
                                       'name': 'restoration', 'type': 'limitedRestorationToFull'},
    FilingKey.PUT_BACK_OFF: {'displayName': 'Correction - Put Back Off', 'feeCode': 'NOFEE', 'name': 'putBackOff'},
    FilingKey.PUT_BACK_ON: {'displayName': 'Correction - Put Back On', 'feeCode': 'NOFEE', 'name': 'putBackOn'},
    FilingKey.AMALGAMATION_REGULAR: {'name': 'amalgamationApplication', 'type': 'regular', 'displayName': 'Amalgamation Application (Regular)', 'feeCode': 'AMALR'},
    FilingKey.AMALGAMATION_REGULAR_CP: {'name': 'amalgamationApplication', 'type': 'regular', 'displayName': 'Amalgamation Application', 'feeCode': 'OTAMA'},
    FilingKey.AMALGAMATION_VERTICAL: {'name': 'amalgamationApplication', 'type': 'vertical', 'displayName': 'Amalgamation Application Short-form (Vertical)', 'feeCode': 'AMALV'},
    FilingKey.AMALGAMATION_HORIZONTAL: {'name': 'amalgamationApplication', 'type': 'horizontal', 'displayName': 'Amalgamation Application Short-form (Horizontal)', 'feeCode': 'AMALH'},
    FilingKey.NOTICE_OF_WITHDRAWAL: {'displayName': 'Notice of Withdrawal', 'feeCode': 'NWITH', 'name': 'noticeOfWithdrawal'},
    FilingKey.TRANSPARENCY_REGISTER_ANNUAL: {'name': 'transparencyRegister', 'type': 'annual', 'displayName': 'Transparency Register - Annual Filing', 'feeCode': 'REGSIGIN'},
    FilingKey.TRANSPARENCY_REGISTER_CHANGE: {'name': 'transparencyRegister', 'type': 'change', 'displayName': 'Transparency Register Filing', 'feeCode': 'REGSIGIN'},
    FilingKey.TRANSPARENCY_REGISTER_INITIAL: {'name': 'transparencyRegister', 'type': 'initial', 'displayName': 'Transparency Register Filing', 'feeCode': 'REGSIGIN'},
    FilingKey.CHANGE_OF_RECEIVERS_APPOINT: {'name': 'changeOfReceivers', 'type': 'appointReceiver', 'displayName': 'Notice of Appointment of Receiver or Receiver Manager', 'feeCode': 'NOARM'},
    FilingKey.CHANGE_OF_RECEIVERS_CEASE: {'name': 'changeOfReceivers', 'type': 'ceaseReceiver', 'displayName': 'Notice of Ceasing to Act as Receiver or Receiver Manager', 'feeCode': 'NOCER'},
    FilingKey.CHANGE_OF_RECEIVERS_ADDRESS: {'name': 'changeOfReceivers', 'type': 'changeAddressReceiver', 'displayName': 'Notice of Receiver Change of Address Filing', 'feeCode': 'NOCRM'},
    FilingKey.CHANGE_OF_RECEIVERS_AMEND: {'name': 'changeOfReceivers', 'type': 'amendReceiver', 'displayName': 'Amend Receiver Information', 'feeCode': 'AMEND'},
    FilingKey.CHANGE_OF_LIQUIDATORS_APPOINT: {'name': 'changeOfLiquidators', 'type': 'appointLiquidator', 'displayName': 'Notice of Appointment of Liquidator', 'feeCode': 'NOAPL'},
    FilingKey.CHANGE_OF_LIQUIDATORS_CEASE: {'name': 'changeOfLiquidators', 'type': 'ceaseLiquidator', 'displayName': 'Notice of Ceasing to Act as Liquidator', 'feeCode': 'NOCEL'},
    FilingKey.CHANGE_OF_LIQUIDATORS_ADDRESS: {'name': 'changeOfLiquidators', 'type': 'changeAddressLiquidator', 'displayName': 'Notice of Change of Address of Liquidator and/or Liquidation Records Office', 'feeCode': 'NOCAL'},
    FilingKey.CHANGE_OF_LIQUIDATORS_INTENT: {'name': 'changeOfLiquidators', 'type': 'intentToLiquidate', 'displayName': 'Statement of Intent to Liquidate', 'feeCode': 'LQSIN'},
    FilingKey.CHANGE_OF_LIQUIDATORS_REPORT: {'name': 'changeOfLiquidators', 'type': 'liquidationReport', 'displayName': 'Liquidation Report', 'feeCode': 'LIQUR'},
    FilingKey.REVIEW_IMPORTED_DATA: {'name': 'reviewImportedData', 'displayName': 'Review Migrated Information', 'feeCode': 'NOFEE'}
}

EXPECTED_DATA_CONT_IN = {
    FilingKey.ADMN_FRZE: {'displayName': 'Admin Freeze', 'feeCode': 'NOFEE', 'name': 'adminFreeze'},
    FilingKey.AR_CP: {'displayName': 'Annual Report', 'feeCode': 'OTANN', 'name': 'annualReport'},
    FilingKey.AR_CORPS: {'displayName': 'Annual Report', 'feeCode': 'BCANN', 'name': 'annualReport'},
    FilingKey.COA_CP: {'displayName': 'Address Change', 'feeCode': 'OTADD', 'name': 'changeOfAddress'},
    FilingKey.COA_CORPS: {'displayName': 'Address Change', 'feeCode': 'BCADD', 'name': 'changeOfAddress'},
    FilingKey.COD_CP: {'displayName': 'Director Change', 'feeCode': 'OTCDR', 'name': 'changeOfDirectors'},
    FilingKey.COD_CORPS: {'displayName': 'Director Change', 'feeCode': 'BCCDR', 'name': 'changeOfDirectors'},
    FilingKey.COO_CORPS: {'displayName': 'Officer Change', 'feeCode': 'NOCOI', 'name': 'changeOfOfficers'},
    FilingKey.CORRCTN: {'displayName': 'Register Correction Application', 'feeCode': 'CRCTN', 'name': 'correction'},
    FilingKey.CORRCTN_FIRMS: {'displayName': 'Register Correction Application', 'feeCode': 'FMCORR',
                              'name': 'correction'},
    FilingKey.COURT_ORDER: {'displayName': 'Court Order', 'feeCode': 'COURT', 'name': 'courtOrder'},
    FilingKey.VOL_DISS: {'displayName': 'Voluntary Dissolution', 'feeCode': 'DIS_VOL',
                         'name': 'dissolution', 'type': 'voluntary'},
    FilingKey.ADM_DISS: {'displayName': 'Administrative Dissolution', 'feeCode': 'DIS_ADM',
                         'name': 'dissolution', 'type': 'administrative'},
    FilingKey.VOL_DISS_FIRMS: {'displayName': 'Statement of Dissolution', 'feeCode': 'DIS_VOL',
                               'name': 'dissolution', 'type': 'voluntary'},
    FilingKey.ADM_DISS_FIRMS: {'displayName': 'Statement of Dissolution', 'feeCode': 'DIS_ADM',
                               'name': 'dissolution', 'type': 'administrative'},
    FilingKey.REGISTRARS_NOTATION: {'displayName': "Registrar's Notation", 'feeCode': 'NOFEE',
                                    'name': 'registrarsNotation'},
    FilingKey.REGISTRARS_ORDER: {'displayName': "Registrar's Order", 'feeCode': 'NOFEE', 'name': 'registrarsOrder'},
    FilingKey.SPECIAL_RESOLUTION: {'displayName': 'Special Resolution', 'feeCode': 'SPRLN', 'name': 'specialResolution'},
    FilingKey.AGM_EXTENSION: {'displayName': 'Annual General Meeting (AGM) Extension Request', 'feeCode': 'AGMDT', 'name': 'agmExtension'},
    FilingKey.AGM_LOCATION_CHANGE: {'displayName': 'AGM Location Change', 'feeCode': 'AGMLC', 'name': 'agmLocationChange'},
    FilingKey.ALTERATION: {'displayName': 'Alteration', 'feeCode': 'ALTER', 'name': 'alteration'},
    FilingKey.AMALGAMATION_OUT: {'displayName': 'Amalgamation Out', 'feeCode': 'AMALO', 'name': 'amalgamationOut'},
    FilingKey.CONSENT_AMALGAMATION_OUT: {'displayName': '6-Month Consent to Amalgamate Out', 'feeCode': 'IAMGO',
                                         'name': 'consentAmalgamationOut'},
    FilingKey.CONSENT_CONTINUATION_OUT: {'displayName': '6-Month Consent to Continue Out', 'feeCode': 'CONTO',
                                         'name': 'consentContinuationOut'},
    FilingKey.CONTINUATION_OUT: {'displayName': 'Continuation Out', 'feeCode': 'COUTI', 'name': 'continuationOut'},
    FilingKey.TRANSITION: {'displayName': 'Post Restoration Transition Application', 'feeCode': 'TRANP', 'name': 'transition'},
    FilingKey.IA_CP: {'displayName': 'Incorporation Application', 'feeCode': 'OTINC',
                      'name': 'incorporationApplication'},
    FilingKey.IA_BC: {'displayName': 'BC Limited Company Incorporation Application', 'feeCode': 'BCINC',
                      'name': 'incorporationApplication'},
    FilingKey.IA_BEN: {'displayName': 'BC Benefit Company Incorporation Application', 'feeCode': 'BCINC',
                       'name': 'incorporationApplication'},
    FilingKey.IA_CC: {'displayName': 'BC Community Contribution Company Incorporation Application', 'feeCode': 'BCINC',
                      'name': 'incorporationApplication'},
    FilingKey.IA_ULC: {'displayName': 'BC Unlimited Liability Company Incorporation Application', 'feeCode': 'BCINC',
                       'name': 'incorporationApplication'},
    FilingKey.CONTINUATION_IN_C: {'displayName': 'BC Limited Company Continuation Application', 'feeCode': 'CONTI',
                                  'name': 'continuationIn'},
    FilingKey.CONTINUATION_IN_CBEN: {'displayName': 'BC Benefit Company Continuation Application', 'feeCode': 'CONTI',
                                     'name': 'continuationIn'},
    FilingKey.CONTINUATION_IN_CCC: {'displayName': 'BC Community Contribution Company Continuation Application',
                                    'feeCode': 'CONTI', 'name': 'continuationIn'},
    FilingKey.CONTINUATION_IN_CUL: {'displayName': 'BC Unlimited Liability Company Continuation Application',
                                    'feeCode': 'CONTI', 'name': 'continuationIn'},
    FilingKey.REG_SP: {'displayName': 'BC Sole Proprietorship Registration', 'feeCode': 'FRREG',
                       'name': 'registration'},
    FilingKey.REG_GP: {'displayName': 'BC General Partnership Registration', 'feeCode': 'FRREG',
                       'name': 'registration'},
    FilingKey.CHANGE_OF_REGISTRATION: {'displayName': 'Change of Registration Application', 'feeCode': 'FMCHANGE',
                                       'name': 'changeOfRegistration'},
    FilingKey.CONV_FIRMS: {'displayName': 'Record Conversion', 'feeCode': 'FMCONV', 'name': 'conversion'},
    FilingKey.RESTRN_FULL_CORPS: {'displayName': 'Full Restoration Application', 'feeCode': 'RESTF',
                                  'name': 'restoration', 'type': 'fullRestoration'},
    FilingKey.RESTRN_LTD_CORPS: {'displayName': 'Limited Restoration Application', 'feeCode': 'RESTL',
                                 'name': 'restoration', 'type': 'limitedRestoration'},
    FilingKey.RESTRN_LTD_EXT_CORPS: {'displayName': 'Limited Restoration Extension Application', 'feeCode': 'RESXL',
                                     'name': 'restoration', 'type': 'limitedRestorationExtension'},
    FilingKey.RESTRN_LTD_TO_FULL_CORPS: {'displayName': 'Conversion to Full Restoration Application', 'feeCode': 'RESXF',
                                         'name': 'restoration', 'type': 'limitedRestorationToFull'},
    FilingKey.RESTRN_LTD_EXT_LLC: {'displayName': 'Limited Restoration Extension Application', 'feeCode': None,
                                   'name': 'restoration', 'type': 'limitedRestorationExtension'},
    FilingKey.RESTRN_LTD_TO_FULL_LLC: {'displayName': 'Conversion to Full Restoration Application', 'feeCode': None,
                                       'name': 'restoration', 'type': 'limitedRestorationToFull'},
    FilingKey.PUT_BACK_OFF: {'displayName': 'Correction - Put Back Off', 'feeCode': 'NOFEE', 'name': 'putBackOff'},
    FilingKey.PUT_BACK_ON: {'displayName': 'Correction - Put Back On', 'feeCode': 'NOFEE', 'name': 'putBackOn'},
    FilingKey.AMALGAMATION_REGULAR: {'name': 'amalgamationApplication', 'type': 'regular',
                                     'displayName': 'Amalgamation Application (Regular)', 'feeCode': None},
    FilingKey.AMALGAMATION_VERTICAL: {'name': 'amalgamationApplication', 'type': 'vertical',
                                      'displayName': 'Amalgamation Application Short-form (Vertical)', 'feeCode': None},
    FilingKey.AMALGAMATION_HORIZONTAL: {'name': 'amalgamationApplication', 'type': 'horizontal',
                                        'displayName': 'Amalgamation Application Short-form (Horizontal)',
                                        'feeCode': None},
    FilingKey.NOTICE_OF_WITHDRAWAL: {'displayName': 'Notice of Withdrawal', 'feeCode': 'NWITH',
                                     'name': 'noticeOfWithdrawal'},
    FilingKey.TRANSPARENCY_REGISTER_ANNUAL: {'name': 'transparencyRegister', 'type': 'annual', 'displayName': 'Transparency Register - Annual Filing', 'feeCode': 'REGSIGIN'},
    FilingKey.TRANSPARENCY_REGISTER_CHANGE: {'name': 'transparencyRegister', 'type': 'change', 'displayName': 'Transparency Register Filing', 'feeCode': 'REGSIGIN'},
    FilingKey.TRANSPARENCY_REGISTER_INITIAL: {'name': 'transparencyRegister', 'type': 'initial', 'displayName': 'Transparency Register Filing', 'feeCode': 'REGSIGIN'},
    FilingKey.CHANGE_OF_RECEIVERS_APPOINT: {'name': 'changeOfReceivers', 'type': 'appointReceiver', 'displayName': 'Notice of Appointment of Receiver or Receiver Manager', 'feeCode': 'NOARM'},
    FilingKey.CHANGE_OF_RECEIVERS_CEASE: {'name': 'changeOfReceivers', 'type': 'ceaseReceiver', 'displayName': 'Notice of Ceasing to Act as Receiver or Receiver Manager', 'feeCode': 'NOCER'},
    FilingKey.CHANGE_OF_RECEIVERS_ADDRESS: {'name': 'changeOfReceivers', 'type': 'changeAddressReceiver', 'displayName': 'Notice of Receiver Change of Address Filing', 'feeCode': 'NOCRM'},
    FilingKey.CHANGE_OF_RECEIVERS_AMEND: {'name': 'changeOfReceivers', 'type': 'amendReceiver', 'displayName': 'Amend Receiver Information', 'feeCode': 'AMEND'},
    FilingKey.CHANGE_OF_LIQUIDATORS_APPOINT: {'name': 'changeOfLiquidators', 'type': 'appointLiquidator', 'displayName': 'Notice of Appointment of Liquidator', 'feeCode': 'NOAPL'},
    FilingKey.CHANGE_OF_LIQUIDATORS_CEASE: {'name': 'changeOfLiquidators', 'type': 'ceaseLiquidator', 'displayName': 'Notice of Ceasing to Act as Liquidator', 'feeCode': 'NOCEL'},
    FilingKey.CHANGE_OF_LIQUIDATORS_ADDRESS: {'name': 'changeOfLiquidators', 'type': 'changeAddressLiquidator', 'displayName': 'Notice of Change of Address of Liquidator and/or Liquidation Records Office', 'feeCode': 'NOCAL'},
    FilingKey.CHANGE_OF_LIQUIDATORS_INTENT: {'name': 'changeOfLiquidators', 'type': 'intentToLiquidate', 'displayName': 'Statement of Intent to Liquidate', 'feeCode': 'LQSIN'},
    FilingKey.CHANGE_OF_LIQUIDATORS_REPORT: {'name': 'changeOfLiquidators', 'type': 'liquidationReport', 'displayName': 'Liquidation Report', 'feeCode': 'LIQUR'},
    FilingKey.REVIEW_IMPORTED_DATA: {'name': 'reviewImportedData', 'displayName': 'Review Migrated Information', 'feeCode': 'NOFEE'}
}

BLOCKER_FILING_STATUSES = factory_incomplete_statuses()
BLOCKER_FILING_STATUSES_AND_ADDITIONAL = factory_incomplete_statuses(['unknown_status_1',
                                                                      'unknown_status_2'])
BLOCKER_DISSOLUTION_STATUSES_FOR_AMALG = [Filing.Status.PENDING.value, Filing.Status.PAID.value]
BLOCKER_FILING_TYPES = ['alteration', 'correction']

AGM_EXTENSION_FILING_TEMPLATE = copy.deepcopy(FILING_TEMPLATE)
AGM_EXTENSION_FILING_TEMPLATE['filing']['agmExtension'] = AGM_EXTENSION

AGM_LOCATION_CHANGE_FILING_TEMPLATE = copy.deepcopy(FILING_TEMPLATE)
AGM_LOCATION_CHANGE_FILING_TEMPLATE['filing']['agmLocationChange'] = AGM_LOCATION_CHANGE

AMALGAMATION_OUT_TEMPLATE = copy.deepcopy(FILING_TEMPLATE)
AMALGAMATION_OUT_TEMPLATE['filing']['amalgamationOut'] = AMALGAMATION_OUT

RESTORATION_FILING_TEMPLATE = copy.deepcopy(FILING_TEMPLATE)
RESTORATION_FILING_TEMPLATE['filing']['restoration'] = RESTORATION

DISSOLUTION_FILING_TEMPLATE = copy.deepcopy(FILING_TEMPLATE)
DISSOLUTION_FILING_TEMPLATE['filing']['dissolution'] = DISSOLUTION

PUT_BACK_OFF_FILING_TEMPLATE = copy.deepcopy(FILING_TEMPLATE)
PUT_BACK_OFF_FILING_TEMPLATE['filing']['putBackOff'] = PUT_BACK_OFF

PUT_BACK_ON_FILING_TEMPLATE = copy.deepcopy(FILING_TEMPLATE)
PUT_BACK_ON_FILING_TEMPLATE['filing']['putBackOn'] = PUT_BACK_ON

CONTINUATION_IN_TEMPLATE = copy.deepcopy(FILING_TEMPLATE)
CONTINUATION_IN_TEMPLATE['filing']['continuationIn'] = CONTINUATION_IN
CONTINUATION_IN_TEMPLATE['filing']['continuationIn']['nameRequest']['legalType'] = 'CBEN'

CONTINUATION_OUT_TEMPLATE = copy.deepcopy(FILING_TEMPLATE)
CONTINUATION_OUT_TEMPLATE['filing']['continuationOut'] = CONTINUATION_OUT

CONSENT_AMALGAMATION_OUT_TEMPLATE = copy.deepcopy(FILING_TEMPLATE)
CONSENT_AMALGAMATION_OUT_TEMPLATE['filing']['consentAmalgamationOut'] = CONSENT_AMALGAMATION_OUT

CONSENT_CONTINUATION_OUT_TEMPLATE = copy.deepcopy(FILING_TEMPLATE)
CONSENT_CONTINUATION_OUT_TEMPLATE['filing']['consentContinuationOut'] = CONSENT_CONTINUATION_OUT

FILING_DATA = {
    'agmExtension': AGM_EXTENSION_FILING_TEMPLATE,
    'agmLocationChange': AGM_LOCATION_CHANGE_FILING_TEMPLATE,
    'alteration': ALTERATION_FILING_TEMPLATE,
    'amalgamationOut': AMALGAMATION_OUT_TEMPLATE,
    'correction': CORRECTION_AR,
    'changeOfRegistration': CHANGE_OF_REGISTRATION_TEMPLATE,
    'restoration.limitedRestoration': RESTORATION_FILING_TEMPLATE,
    'restoration.fullRestoration': RESTORATION_FILING_TEMPLATE,
    'restoration.limitedRestorationExtension': RESTORATION_FILING_TEMPLATE,
    'dissolution': DISSOLUTION_FILING_TEMPLATE,
    'putBackOff': PUT_BACK_OFF_FILING_TEMPLATE,
    'putBackOn': PUT_BACK_ON_FILING_TEMPLATE,
    'continuationIn': CONTINUATION_IN_TEMPLATE,
    'continuationOut': CONTINUATION_OUT_TEMPLATE,
    'consentAmalgamationOut': CONSENT_AMALGAMATION_OUT_TEMPLATE,
    'consentContinuationOut': CONSENT_CONTINUATION_OUT_TEMPLATE
}

MISSING_BUSINESS_INFO_WARNINGS = [{'warningType': WarningType.MISSING_REQUIRED_BUSINESS_INFO,
                                   'code': 'NO_BUSINESS_OFFICE',
                                   'message': 'A business office is required.'}]


def expected_lookup(filing_keys: list):
    results = []
    for filing_key in filing_keys:
        results.append(EXPECTED_DATA[filing_key])
    return results


def expected_lookup_continue_in_corps(filing_keys: list):
    results = []
    for filing_key in filing_keys:
        results.append(EXPECTED_DATA_CONT_IN[filing_key])
    return results


@not_github_ci
@pytest.mark.parametrize('test_name,identifier,username,roles,allowed_actions,requested_actions,expected',
                         TEST_AUTHZ_DATA)
def test_authorized_user(monkeypatch, app_request, jwt,
                         test_name, identifier, username, roles, allowed_actions, requested_actions, expected):
    """Assert that the type of user authorization is correct, based on the expected outcome."""
    from requests import Response
    print(test_name)

    # mocks, the get and json calls for requests.Response
    def mock_get(*args, **kwargs):  # pylint: disable=unused-argument; mocks of library methods
        resp = Response()
        resp.status_code = 200
        return resp

    def mock_json(self, **kwargs):  # pylint: disable=unused-argument; mocks of library methods
        return {'roles': allowed_actions}

    monkeypatch.setattr('requests.sessions.Session.get', mock_get)
    monkeypatch.setattr('requests.Response.json', mock_json)

    # setup
    @app_request.route('/fake_jwt_route/<string:identifier>')
    @jwt.requires_auth
    def get_fake(identifier: str):
        if not authorized(identifier, jwt, ['view']):
            return jsonify(message='failed'), HTTPStatus.METHOD_NOT_ALLOWED
        return jsonify(message='success'), HTTPStatus.OK

    token = helper_create_jwt(jwt, roles=roles, username=username)
    headers = {'Authorization': 'Bearer ' + token, 'Account-Id': 1}

    # test it
    rv = app_request.test_client().get(f'/fake_jwt_route/{identifier}', headers=headers)

    # check it
    assert rv.status_code == expected


TEST_INTEG_AUTHZ_DATA = [
    ('staff_role',  # test name
     'CP1234567',  # business identifier
     'happy-staff',  # username
     [STAFF_ROLE],  # roles
     ['view', 'edit'],  # allowed actions
     ['edit'],  # requested action
     HTTPStatus.OK),  # expected response
    ('colin svc role', 'CP1234567', 'CP1234567', [COLIN_SVC_ROLE], ['view', 'edit'], ['edit'],
     HTTPStatus.OK),
    ('unauthorized_user', 'CP1234567', 'Not-Match-Identifier', [BASIC_USER], None, ['edit'],
     HTTPStatus.METHOD_NOT_ALLOWED),
    ('missing_action', 'CP1234567', 'Not-Match-Identifier', [BASIC_USER], None, None,
     HTTPStatus.METHOD_NOT_ALLOWED),
    ('invalid_action', 'CP1234567', 'Not-Match-Identifier', [BASIC_USER], None, ['scrum'],
     HTTPStatus.METHOD_NOT_ALLOWED),
    ('add_comment_not_allowed', 'CP0001237', 'CP1234567', [BASIC_USER], None, ['add_comment'],
     HTTPStatus.METHOD_NOT_ALLOWED),
]


@integration_authorization
@pytest.mark.parametrize('test_name,identifier,username,roles,allowed_actions,requested_actions,expected',
                         TEST_INTEG_AUTHZ_DATA)
def test_authorized_user_integ(monkeypatch, app, jwt,
                               test_name, identifier, username, roles, allowed_actions, requested_actions, expected):
    """Assert that the type of user authorization is correct, based on the expected outcome."""
    with jwt_request_context(app, jwt, roles=roles, username=username):
        rv = authorized(identifier, jwt, ['view'])

# check it
    if expected == HTTPStatus.OK:
        assert rv
    else:
        assert not rv


@pytest.mark.parametrize(
    'test_name, business_created, expected_auth_identifier',
    [
        ('completed bootstrap filing resolves to the business', True, 'BC1234567'),
        ('pending bootstrap filing keeps the temp identifier', False, 'Tb31yQIuBw'),
    ]
)
def test_authorized_temp_reg_identifier(monkeypatch, app, session, jwt, test_name, business_created,
                                        expected_auth_identifier):
    """Assert the auth lookup for a temp identifier moves to the business once the filing has created it."""
    temp_identifier = 'Tb31yQIuBw'
    temp_reg = RegistrationBootstrap()
    temp_reg._identifier = temp_identifier
    temp_reg.save()
    business = factory_business('BC1234567', entity_type='BC') if business_created else None
    filing = factory_filing(business, copy.deepcopy(INCORPORATION_FILING_TEMPLATE))
    filing.temp_reg = temp_identifier
    filing.save()

    assert get_auth_identifier(temp_identifier) == expected_auth_identifier

    called_paths = []

    def mock_call_auth_api(path, token, account_id=None):  # pylint: disable=unused-argument
        called_paths.append(path)
        resp = Response()
        resp.status_code = HTTPStatus.OK
        resp.json = lambda **kwargs: {'roles': ['view']}
        return resp

    monkeypatch.setattr('legal_api.services.authz._call_auth_api', mock_call_auth_api)
    with jwt_request_context(app, jwt, roles=[PUBLIC_USER]):
        assert authorized(temp_identifier, jwt, ['view'])

    entity_paths = [path for path in called_paths if path.startswith('entities/')]
    assert entity_paths == [f'entities/{expected_auth_identifier}/authorizations']


def test_authorized_missing_args():
    """Assert that the missing args return False."""
    identifier = 'a corp'
    jwt = 'fake'
    action = 'fake'

    rv = authorized(identifier, jwt, None)
    assert not rv

    rv = authorized(identifier, None, action)
    assert not rv

    rv = authorized(None, jwt, action)
    assert not rv


def test_call_auth_api_forwards_account_linking_key(app, jwt, requests_mock):
    """Assert that _call_auth_api forwards the Account-Linking-Key header when present on the request."""
    identifier = 'CP1234567'
    with jwt_request_context(app, jwt, roles=[BASIC_USER], username='test-user',
                             **{'Account-Linking-Key': 'test-linking-key'}):
        auth_mock = requests_mock.get(
            f"{app.config['AUTH_SVC_URL']}/entities/{identifier}/authorizations",
            json={'roles': ['view']},
            status_code=HTTPStatus.OK
        )
        authorized(identifier, jwt, ['view'])

    assert auth_mock.last_request.headers.get('Account-Linking-Key') == 'test-linking-key'


def test_authorized_bad_url(monkeypatch, app, jwt):
    """Assert that an unreachable auth service URL raises a 503 instead of reading as not authorized."""
    identifier = 'CP1234567'
    username = 'username'
    roles = [BASIC_USER]
    monkeypatch.setitem(app.config, 'AUTH_SVC_URL', 'http://no.way.this.works/dribble')
    with jwt_request_context(app, jwt, roles=roles, username=username), \
            pytest.raises(AuthServiceUnavailableError):
        authorized(identifier, jwt, ['view'])

@pytest.mark.parametrize(
    "test_name, roles_in_token, expected_role",
    [
        ('staff ', [STAFF_ROLE], STAFF_ROLE),
        ('sbc_staff ', [SBC_STAFF_ROLE], SBC_STAFF_ROLE), 
        ('contact_centre_staff ', [CONTACT_CENTRE_STAFF_ROLE], CONTACT_CENTRE_STAFF_ROLE),
        ('maximus_staff ', [MAXIMUS_STAFF_ROLE], MAXIMUS_STAFF_ROLE),
        ('sbc_finance_staff ', [SBC_FINANCE_STAFF_ROLE], SBC_FINANCE_STAFF_ROLE),
        ('public_user ', [PUBLIC_USER], PUBLIC_USER),
        ('multiple user roles ', [PUBLIC_USER, STAFF_ROLE], STAFF_ROLE), 
        ('no roles in token ', [], None),
        ('unauthorized_user_role ', ['unauthorized_user_role'], None),
    ]
)
def test_get_authorized_user_role(app, test_name, roles_in_token, expected_role):
    """Assert that the correct authorized role is returned or None."""

    with app.test_request_context():
        token_info = {'realm_access': {'roles': roles_in_token}}
        assert PermissionService.get_authorized_user_role(token_info=token_info) == expected_role

def test_authorized_invalid_roles(monkeypatch, app, jwt):
    """Assert that an invalid role returns False."""
    identifier = 'CP1234567'
    username = 'username'
    roles = ['NONE']
    with jwt_request_context(app, jwt, roles=roles, username=username):
        rv = authorized(identifier, jwt, ['view'])

    assert not rv


@pytest.mark.parametrize(
    'test_name,state,legal_types,username,roles,expected',
    [
        # active business
        ('staff_active_cp', Business.State.ACTIVE, ['CP'], 'staff', [STAFF_ROLE],
         ['adminFreeze', {'amalgamationApplication': ['regular']}, 'annualReport', 'changeOfAddress', 'changeOfDirectors', 'changeOfOfficers', 'correction', 'courtOrder',
          {'dissolution': ['voluntary', 'administrative', 'delay']}, 'incorporationApplication',
          'registrarsNotation', 'registrarsOrder', 'specialResolution']),
        ('staff_active_corps', Business.State.ACTIVE, ['BC', 'BEN', 'CC', 'ULC'], 'staff', [STAFF_ROLE],
         ['adminFreeze', 'agmExtension', 'agmLocationChange', 'alteration',
          {'amalgamationApplication': ['regular', 'vertical', 'horizontal']}, 'amalgamationOut', 'annualReport',
          'changeOfAddress', 'changeOfDirectors', {'changeOfLiquidators': ['appointLiquidator', 'ceaseLiquidator', 'changeAddressLiquidator', 'intentToLiquidate', 'liquidationReport']},
          'changeOfOfficers', {'changeOfReceivers': ['amendReceiver', 'appointReceiver', 'ceaseReceiver', 'changeAddressReceiver']},
          'consentAmalgamationOut', 'consentContinuationOut', 'continuationOut',
          'correction', 'courtOrder', {'dissolution': ['voluntary', 'administrative', 'delay']},
          'incorporationApplication', 'putBackOff', 'registrarsNotation', 'registrarsOrder', 'reviewImportedData', 'transition',
          {'restoration': ['limitedRestorationExtension', 'limitedRestorationToFull']}, 'noticeOfWithdrawal']),
        ('staff_active_continue_in_corps', Business.State.ACTIVE, ['C', 'CBEN', 'CUL', 'CCC'], 'staff', [STAFF_ROLE],
         ['adminFreeze', 'agmExtension', 'agmLocationChange', 'alteration',
          {'amalgamationApplication': ['regular', 'vertical', 'horizontal']}, 'amalgamationOut', 'annualReport',
          'changeOfAddress', 'changeOfDirectors', {'changeOfLiquidators': ['appointLiquidator', 'ceaseLiquidator', 'changeAddressLiquidator', 'intentToLiquidate', 'liquidationReport']},
          'changeOfOfficers', {'changeOfReceivers': ['amendReceiver', 'appointReceiver', 'ceaseReceiver', 'changeAddressReceiver']},
          'continuationIn', 'consentAmalgamationOut', 'consentContinuationOut',
          'continuationOut', 'correction', 'courtOrder', {'dissolution': ['voluntary', 'administrative', 'delay']},
          'putBackOff', 'registrarsNotation', 'registrarsOrder', 'reviewImportedData', 'transition',
          {'restoration': ['limitedRestorationExtension', 'limitedRestorationToFull']}, 'noticeOfWithdrawal']),
        ('staff_active_llc', Business.State.ACTIVE, ['LLC'], 'staff', [STAFF_ROLE], []),
        ('staff_active_firms', Business.State.ACTIVE, ['SP', 'GP'], 'staff', [STAFF_ROLE],
         ['adminFreeze', 'changeOfRegistration', 'conversion', 'correction', 'courtOrder',
          {'dissolution': ['voluntary', 'administrative']},
          'registrarsNotation', 'registrarsOrder', 'registration']),

        ('user_active_cp', Business.State.ACTIVE, ['CP'], 'general', [BASIC_USER],
         ['annualReport', 'changeOfAddress', 'changeOfDirectors', 'changeOfOfficers',
          {'dissolution': ['voluntary', 'delay']}, 'incorporationApplication', 'specialResolution']),
        ('user_active_corps', Business.State.ACTIVE, ['BC', 'BEN', 'CC', 'ULC'], 'general', [BASIC_USER],
         ['agmExtension', 'agmLocationChange', 'alteration', {'amalgamationApplication': ['regular', 'vertical', 'horizontal']},
          'annualReport', 'changeOfAddress', 'changeOfDirectors', 'changeOfOfficers', 'consentAmalgamationOut', 'consentContinuationOut',
          {'dissolution': ['voluntary', 'delay']}, 'incorporationApplication', 'reviewImportedData', 'transition', {'transparencyRegister': ['annual', 'change', 'initial']}]),
        ('user_active_continue_in_corps', Business.State.ACTIVE, ['C', 'CBEN', 'CUL', 'CCC'], 'general', [BASIC_USER],
         ['agmExtension', 'agmLocationChange', 'alteration', {'amalgamationApplication': ['regular', 'vertical', 'horizontal']},
          'annualReport', 'changeOfAddress', 'changeOfDirectors', 'changeOfOfficers', 'consentAmalgamationOut', 'consentContinuationOut', 'continuationIn',
          {'dissolution': ['voluntary', 'delay']}, 'reviewImportedData', 'transition', {'transparencyRegister': ['annual', 'change', 'initial']}]),
        ('user_active_llc', Business.State.ACTIVE, ['LLC'], 'general', [BASIC_USER], []),
        ('user_active_firms', Business.State.ACTIVE, ['SP', 'GP'], 'general', [BASIC_USER],
         ['changeOfRegistration', {'dissolution': ['voluntary']}, 'registration']),

        # historical business
        ('staff_historical_cp', Business.State.HISTORICAL, ['CP'], 'staff', [STAFF_ROLE],
         ['courtOrder', 'putBackOn', 'registrarsNotation', 'registrarsOrder']),
        ('staff_historical_corps', Business.State.HISTORICAL, ['BC', 'BEN', 'CC', 'ULC'], 'staff', [STAFF_ROLE],
         ['correction', 'courtOrder', 'putBackOn', 'registrarsNotation', 'registrarsOrder',
         {'restoration': ['fullRestoration', 'limitedRestoration']}]),
        ('staff_historical_continue_in_corps', Business.State.HISTORICAL, ['C', 'CBEN', 'CUL', 'CCC'], 'staff', [STAFF_ROLE],
         ['correction', 'courtOrder', 'putBackOn', 'registrarsNotation', 'registrarsOrder',
         {'restoration': ['fullRestoration', 'limitedRestoration']}]),
        ('staff_historical_llc', Business.State.HISTORICAL, ['LLC'], 'staff', [STAFF_ROLE], []),
        ('staff_historical_firms', Business.State.HISTORICAL, ['SP', 'GP'], 'staff', [STAFF_ROLE],
         ['courtOrder', 'putBackOn', 'registrarsNotation', 'registrarsOrder']),

        ('user_historical', Business.State.HISTORICAL, ['BC', 'BEN', 'CC', 'ULC', 'LLC'], 'staff', [BASIC_USER], [])
    ]
)
def test_get_allowed(monkeypatch, app, jwt, test_name, state, legal_types, username, roles, expected):
    """Assert that get allowed returns valid filings."""
    with jwt_request_context(app, jwt, roles=roles, username=username):
        monkeypatch.setattr(
            'legal_api.services.flags.value',
            lambda flag, _user, _account_id: "changeOfLiquidators.appointLiquidator,changeOfLiquidators.ceaseLiquidator,changeOfLiquidators.changeAddressLiquidator,changeOfLiquidators.intentToLiquidate,changeOfLiquidators.liquidationReport,changeOfReceivers.amendReceiver,changeOfReceivers.appointReceiver,changeOfReceivers.ceaseReceiver,changeOfReceivers.changeAddressReceiver,dissolution.delay,transition"
            if flag == 'enabled-specific-filings' else ['reviewImportedData'] if flag == 'enable-new-feature' else {}
        )
        for legal_type in legal_types:
            filing_types = get_allowed(state, legal_type, jwt)
            assert filing_types == expected


@pytest.mark.parametrize(
    'test_name,state,filing_type,sub_filing_type,legal_types,username,roles,expected',
    [
        # active business
        ('staff_active_allowed', Business.State.ACTIVE, 'agmExtension', None,
         ['BC', 'BEN', 'ULC', 'CC', 'C', 'CBEN', 'CUL', 'CCC'], 'staff', [STAFF_ROLE], True),
        ('staff_active', Business.State.ACTIVE, 'agmExtension', None,
         ['CP', 'LLC'], 'staff', [STAFF_ROLE], False),

        ('staff_active_allowed', Business.State.ACTIVE, 'agmLocationChange', None,
         ['BC', 'BEN', 'ULC', 'CC', 'C', 'CBEN', 'CUL', 'CCC'], 'staff', [STAFF_ROLE], True),
        ('staff_active', Business.State.ACTIVE, 'agmLocationChange', None,
         ['CP', 'LLC'], 'staff', [STAFF_ROLE], False),

        ('staff_active_allowed', Business.State.ACTIVE, 'alteration', None,
         ['BC', 'BEN', 'ULC', 'CC', 'C', 'CBEN', 'CUL', 'CCC'], 'staff', [STAFF_ROLE], True),
        ('staff_active', Business.State.ACTIVE, 'alteration', None,
         ['CP', 'LLC'], 'staff', [STAFF_ROLE], False),

        ('staff_active_allowed', Business.State.ACTIVE, 'amalgamationApplication', None,
         ['BC', 'BEN', 'ULC', 'CC'], 'staff', [STAFF_ROLE], True),
        ('staff_active_allowed', Business.State.ACTIVE, 'amalgamationApplication', None,
         ['C', 'CBEN', 'CUL', 'CCC'], 'staff', [STAFF_ROLE], False),

        ('staff_active_allowed', Business.State.ACTIVE, 'amalgamationOut', None,
         ['BC', 'BEN', 'ULC', 'CC', 'C', 'CBEN', 'CUL', 'CCC'], 'staff', [STAFF_ROLE], False),
        ('staff_active', Business.State.ACTIVE, 'amalgamationOut', None,
         ['CP', 'LLC'], 'staff', [STAFF_ROLE], False),

        ('staff_active_allowed', Business.State.ACTIVE, 'annualReport', None,
         ['CP', 'BEN', 'BC', 'CC', 'ULC', 'C', 'CBEN', 'CUL', 'CCC'], 'staff', [STAFF_ROLE], True),
        ('staff_active', Business.State.ACTIVE, 'annualReport', None,
         ['LLC'], 'staff', [STAFF_ROLE], False),

        ('staff_active_allowed', Business.State.ACTIVE, 'changeOfAddress', None,
         ['CP', 'BEN', 'BC', 'CC', 'ULC', 'C', 'CBEN', 'CUL', 'CCC'], 'staff', [STAFF_ROLE], True),
        ('staff_active', Business.State.ACTIVE, 'changeOfAddress', None,
         ['LLC'], 'staff', [STAFF_ROLE], False),

        ('staff_active_allowed', Business.State.ACTIVE, 'changeOfDirectors', None,
         ['CP', 'BEN', 'BC', 'CC', 'ULC', 'C', 'CBEN', 'CUL', 'CCC'], 'staff', [STAFF_ROLE], True),
        ('staff_active', Business.State.ACTIVE, 'changeOfDirectors', None,
         ['LLC'], 'staff', [STAFF_ROLE], False),

        ('staff_active_allowed', Business.State.ACTIVE, 'consentAmalgamationOut', None,
         ['BC', 'BEN', 'ULC', 'CC', 'C', 'CBEN', 'CUL', 'CCC'], 'staff', [STAFF_ROLE], True),
        ('staff_active', Business.State.ACTIVE, 'consentAmalgamationOut', None,
         ['CP', 'LLC'], 'staff', [STAFF_ROLE], False),

        ('staff_active_allowed', Business.State.ACTIVE, 'consentContinuationOut', None,
         ['BC', 'BEN', 'ULC', 'CC', 'C', 'CBEN', 'CUL', 'CCC'], 'staff', [STAFF_ROLE], True),
        ('staff_active', Business.State.ACTIVE, 'consentContinuationOut', None,
         ['CP', 'LLC'], 'staff', [STAFF_ROLE], False),

        ('staff_active_allowed', Business.State.ACTIVE, 'continuationOut', None,
         ['BC', 'BEN', 'ULC', 'CC', 'C', 'CBEN', 'CUL', 'CCC'], 'staff', [STAFF_ROLE], False),
        ('staff_active', Business.State.ACTIVE, 'continuationOut', None,
         ['CP', 'LLC'], 'staff', [STAFF_ROLE], False),

        ('staff_active_allowed', Business.State.ACTIVE, 'correction', None,
         ['CP', 'BEN', 'BC', 'CC', 'ULC', 'SP', 'GP', 'C', 'CBEN', 'CUL', 'CCC'], 'staff', [STAFF_ROLE], True),
        ('staff_active', Business.State.ACTIVE, 'correction', None,
         ['LLC'], 'staff', [STAFF_ROLE], False),

        ('staff_active_allowed', Business.State.ACTIVE, 'courtOrder', None,
         ['SP', 'GP', 'CP', 'BC', 'BEN', 'CC', 'ULC', 'C', 'CBEN', 'CUL', 'CCC'], 'staff', [STAFF_ROLE], True),

        ('staff_active_allowed', Business.State.ACTIVE, 'courtOrder', None,
         ['LLC'], 'staff', [STAFF_ROLE], False),

        ('staff_active_allowed', Business.State.ACTIVE, 'dissolution', 'voluntary',
         ['CP', 'BC', 'BEN', 'CC', 'ULC', 'SP', 'GP', 'C', 'CBEN', 'CUL', 'CCC'], 'staff', [STAFF_ROLE], True),

        ('staff_active_allowed', Business.State.ACTIVE, 'dissolution', 'administrative',
         ['CP', 'BC', 'BEN', 'CC', 'ULC', 'SP', 'GP'], 'staff', [STAFF_ROLE], True),

        ('staff_active_allowed', Business.State.ACTIVE, 'incorporationApplication', None,
         ['CP', 'BC', 'BEN', 'ULC', 'CC'], 'staff', [STAFF_ROLE], False),

        ('staff_active', Business.State.ACTIVE, 'restoration', 'limitedRestorationExtension',
         ['BC', 'BEN', 'CC', 'ULC', 'C', 'CBEN', 'CUL', 'CCC'], 'staff', [STAFF_ROLE], False),
        ('staff_active', Business.State.ACTIVE, 'restoration', 'limitedRestorationToFull',
         ['BC', 'BEN', 'CC', 'ULC', 'C', 'CBEN', 'CUL', 'CCC'], 'staff', [STAFF_ROLE], False),

        ('staff_active', Business.State.ACTIVE, 'restoration', 'fullRestoration',
         ['CP', 'BC', 'BEN', 'CC', 'ULC', 'LLC', 'C', 'CBEN', 'CUL', 'CCC'], 'staff', [STAFF_ROLE], False),
        ('staff_active', Business.State.ACTIVE, 'restoration', 'limitedRestoration',
         ['CP', 'BC', 'BEN', 'CC', 'ULC', 'LLC', 'C', 'CBEN', 'CUL', 'CCC'], 'staff', [STAFF_ROLE], False),

        ('staff_active_allowed', Business.State.ACTIVE, 'specialResolution', None, ['CP'], 'staff', [STAFF_ROLE], True),
        ('staff_active', Business.State.ACTIVE, 'specialResolution', None,
         ['BC', 'BEN', 'CC', 'ULC', 'LLC'], 'staff', [STAFF_ROLE], False),

        ('staff_active_allowed', Business.State.ACTIVE, 'transition', None,
         ['BC', 'BEN', 'CC', 'ULC', 'C', 'CBEN', 'CUL', 'CCC'], 'staff', [STAFF_ROLE], True),
        ('staff_active', Business.State.ACTIVE, 'transition', None,
         ['CP', 'LLC'], 'staff', [STAFF_ROLE], False),

        ('staff_active_allowed', Business.State.ACTIVE, 'registrarsNotation', None,
         ['CP', 'BC', 'BEN', 'CC', 'ULC', 'C', 'CBEN', 'CUL', 'CCC'], 'staff', [STAFF_ROLE], True),

        ('staff_active_allowed', Business.State.ACTIVE, 'registrarsOrder', None,
         ['SP', 'GP', 'CP', 'BC', 'BEN', 'CC', 'ULC', 'C', 'CBEN', 'CUL', 'CCC'], 'staff', [STAFF_ROLE], True),

        ('staff_active_allowed', Business.State.ACTIVE, 'registration', None,
         ['SP', 'GP'], 'staff', [STAFF_ROLE], False),

        ('staff_active_allowed', Business.State.ACTIVE, 'changeOfRegistration', None,
         ['SP', 'GP'], 'staff', [STAFF_ROLE], True),

        ('staff_active_allowed', Business.State.ACTIVE, 'reviewImportedData', None,
         ['BC', 'BEN', 'CC', 'ULC', 'C', 'CBEN', 'CUL', 'CCC'], 'staff', [STAFF_ROLE], True),

        ('user_active_allowed', Business.State.ACTIVE, 'agmExtension', None,
         ['BC', 'BEN', 'ULC', 'CC'], 'general', [BASIC_USER], True),
        ('user_active', Business.State.ACTIVE, 'agmExtension', None,
         ['CP', 'LLC'], 'general', [BASIC_USER], False),

        ('user_active_allowed', Business.State.ACTIVE, 'agmLocationChange', None,
         ['BC', 'BEN', 'ULC', 'CC', 'C', 'CBEN', 'CUL', 'CCC'], 'general', [BASIC_USER], True),
        ('user_active', Business.State.ACTIVE, 'agmLocationChange', None,
         ['CP', 'LLC'], 'general', [BASIC_USER], False),

        ('user_active_allowed', Business.State.ACTIVE, 'alteration', None,
         ['BC', 'BEN', 'ULC', 'CC', 'C', 'CBEN', 'CUL', 'CCC'], 'general', [BASIC_USER], True),
        ('user_active', Business.State.ACTIVE, 'alteration', None,
         ['CP', 'LLC'], 'general', [BASIC_USER], False),

        ('user_active_allowed', Business.State.ACTIVE, 'amalgamationApplication', None,
         ['BC', 'BEN', 'ULC', 'CC'], 'general', [BASIC_USER], True),
        ('user_active_allowed', Business.State.ACTIVE, 'amalgamationApplication', None,
         ['C', 'CBEN', 'CUL', 'CCC'], 'general', [BASIC_USER], False),

        ('user_active_allowed', Business.State.ACTIVE, 'annualReport', None,
         ['CP', 'BEN', 'BC', 'CC', 'ULC', 'C', 'CBEN', 'CUL', 'CCC'], 'general', [BASIC_USER], True),
        ('user_active', Business.State.ACTIVE, 'annualReport', None,
         ['LLC'], 'general', [BASIC_USER], False),

        ('user_active_allowed', Business.State.ACTIVE, 'changeOfAddress', None,
         ['CP', 'BEN', 'BC', 'CC', 'ULC', 'C', 'CBEN', 'CUL', 'CCC'], 'general', [BASIC_USER], True),
        ('user_active', Business.State.ACTIVE, 'changeOfAddress', None,
         ['LLC'], 'general', [BASIC_USER], False),

        ('user_active_allowed', Business.State.ACTIVE, 'changeOfDirectors', None,
         ['CP', 'BEN', 'BC', 'CC', 'ULC', 'C', 'CBEN', 'CUL', 'CCC'], 'general', [BASIC_USER], True),
        ('user_active', Business.State.ACTIVE, 'changeOfDirectors', None,
         ['LLC'], 'general', [BASIC_USER], False),

        ('user_active', Business.State.ACTIVE, 'correction', None,
         ['CP', 'BC', 'BEN', 'CC', 'ULC', 'LLC', 'C', 'CBEN', 'CUL', 'CCC'], 'general', [BASIC_USER], False),

        ('user_active', Business.State.ACTIVE, 'courtOrder', None,
         ['CP', 'BC', 'BEN', 'CC', 'ULC', 'LLC', 'C', 'CBEN', 'CUL', 'CCC'], 'general', [BASIC_USER], False),

        ('user_active_allowed', Business.State.ACTIVE, 'continuationOut', None,
         ['BC', 'BEN', 'ULC', 'CC', 'C', 'CBEN', 'CUL', 'CCC'], 'general', [BASIC_USER], False),

        ('user_active', Business.State.ACTIVE, 'continuationOut', None,
         ['CP', 'LLC'], 'general', [BASIC_USER], False),

        ('user_active_allowed', Business.State.ACTIVE, 'dissolution', 'voluntary',
         ['CP', 'BC', 'BEN', 'CC', 'ULC', 'SP', 'GP', 'C', 'CBEN', 'CUL', 'CCC'], 'general', [BASIC_USER], True),

        ('user_active_allowed', Business.State.ACTIVE, 'incorporationApplication', None,
         ['CP', 'BC', 'BEN', 'ULC', 'CC'], 'general', [BASIC_USER], False),

        ('user_active_allowed', Business.State.ACTIVE, 'registration', None,
         ['SP', 'GP'], 'general', [BASIC_USER], False),

        ('user_active_allowed', Business.State.ACTIVE, 'changeOfRegistration', None,
         ['SP', 'GP'], 'general', [BASIC_USER], True),

        ('user_active', Business.State.ACTIVE, 'restoration', 'fullRestoration',
         ['CP', 'BC', 'BEN', 'CC', 'ULC', 'LLC', 'C', 'CBEN', 'CUL', 'CCC'], 'general', [BASIC_USER], False),

        ('user_active', Business.State.ACTIVE, 'restoration', 'limitedRestoration',
         ['CP', 'BC', 'BEN', 'CC', 'ULC', 'LLC', 'C', 'CBEN', 'CUL', 'CCC'], 'general', [BASIC_USER], False),

        ('user_active_allowed', Business.State.ACTIVE, 'specialResolution', None, ['CP'], 'general', [BASIC_USER], True),
        ('user_active', Business.State.ACTIVE, 'specialResolution', None,
         ['BC', 'BEN', 'CC', 'ULC', 'LLC'], 'general', [BASIC_USER], False),

        ('user_active_allowed', Business.State.ACTIVE, 'transition', None,
         ['BC', 'BEN', 'CC', 'ULC', 'C', 'CBEN', 'CUL', 'CCC'], 'general', [BASIC_USER], True),
        ('user_active', Business.State.ACTIVE, 'transition', None,
         ['CP', 'LLC'], 'general', [BASIC_USER], False),

        ('user_active', Business.State.ACTIVE, 'registrarsNotation', None,
         ['CP', 'BC', 'BEN', 'CC', 'ULC', 'LLC', 'C', 'CBEN', 'CUL', 'CCC'], 'general', [BASIC_USER], False),

        ('user_active', Business.State.ACTIVE, 'registrarsOrder', None,
         ['CP', 'BC', 'BEN', 'CC', 'ULC', 'LLC', 'C', 'CBEN', 'CUL', 'CCC'], 'general', [BASIC_USER], False),

        ('user_active', Business.State.ACTIVE, 'consentAmalgamationOut', None,
         ['BC', 'BEN', 'ULC', 'CC', 'C', 'CBEN', 'CUL', 'CCC'], 'general', [BASIC_USER], True),

        ('user_active', Business.State.ACTIVE, 'consentContinuationOut', None,
         ['BC', 'BEN', 'ULC', 'CC', 'C', 'CBEN', 'CUL', 'CCC'], 'general', [BASIC_USER], True),

        ('user_active_allowed', Business.State.ACTIVE, 'reviewImportedData', None,
         ['BC', 'BEN', 'CC', 'ULC', 'C', 'CBEN', 'CUL', 'CCC'], 'user', [STAFF_ROLE], True),


        # historical business
        ('staff_historical', Business.State.HISTORICAL, 'alteration', None,
         ['SP', 'GP', 'CP', 'BC', 'BEN', 'CC', 'ULC', 'C', 'CBEN', 'CUL', 'CCC'], 'staff', [STAFF_ROLE], False),

        ('staff_historical', Business.State.HISTORICAL, 'annualReport', None,
         ['CP', 'BC', 'BEN', 'CC', 'ULC', 'LLC', 'C', 'CBEN', 'CUL', 'CCC'], 'staff', [STAFF_ROLE], False),

        ('staff_historical', Business.State.HISTORICAL, 'changeOfAddress', None,
         ['CP', 'BC', 'BEN', 'CC', 'ULC', 'LLC', 'C', 'CBEN', 'CUL', 'CCC'], 'staff', [STAFF_ROLE], False),

        ('staff_historical', Business.State.HISTORICAL, 'changeOfDirectors', None,
         ['CP', 'BC', 'BEN', 'CC', 'ULC', 'LLC', 'C', 'CBEN', 'CUL', 'CCC'], 'staff', [STAFF_ROLE], False),

        ('staff_historical', Business.State.HISTORICAL, 'correction', None,
         ['CP', 'LLC', 'SP', 'GP'], 'staff', [STAFF_ROLE], False),

        ('staff_historical_allowed', Business.State.HISTORICAL, 'correction', None,
         ['BC', 'BEN', 'CC', 'ULC', 'C', 'CBEN', 'CUL', 'CCC'], 'staff', [STAFF_ROLE], True),

        ('staff_historical_allowed', Business.State.HISTORICAL, 'courtOrder', None,
         ['SP', 'GP', 'CP', 'BC', 'BEN', 'CC', 'ULC', 'C', 'CBEN', 'CUL', 'CCC'], 'staff', [STAFF_ROLE], True),

        ('staff_historical', Business.State.HISTORICAL, 'dissolution', None,
         ['CP', 'BC', 'BEN', 'CC', 'ULC', 'LLC', 'SP', 'GP', 'C', 'CBEN', 'CUL', 'CCC'], 'staff', [STAFF_ROLE], False),

        ('staff_historical', Business.State.HISTORICAL, 'incorporationApplication', None,
         ['CP', 'BC', 'BEN', 'CC', 'ULC', 'LLC'], 'staff', [STAFF_ROLE], False),

        ('staff_historical_alloweds', Business.State.HISTORICAL, 'restoration', 'fullRestoration',
         ['BC', 'BEN', 'CC', 'ULC', 'C', 'CBEN', 'CUL', 'CCC'], 'staff', [STAFF_ROLE], True),

        ('staff_historical_allowed', Business.State.HISTORICAL, 'restoration', 'limitedRestoration',
         ['BC', 'BEN', 'CC', 'ULC', 'C', 'CBEN', 'CUL', 'CCC'], 'staff', [STAFF_ROLE], True),

        ('staff_historical', Business.State.HISTORICAL, 'restoration', 'fullRestoration',
         ['CP'], 'staff', [STAFF_ROLE], False),

        ('staff_historical', Business.State.HISTORICAL, 'restoration', 'limitedRestoration',
         ['CP'], 'staff', [STAFF_ROLE], False),

        ('staff_historical', Business.State.HISTORICAL, 'specialResolution', None,
         ['CP', 'BC', 'BEN', 'CC', 'ULC', 'LLC'], 'staff', [STAFF_ROLE], False),

        ('staff_historical', Business.State.HISTORICAL, 'transition', None,
         ['CP', 'BC', 'BEN', 'CC', 'ULC', 'LLC', 'C', 'CBEN', 'CUL', 'CCC'], 'staff', [STAFF_ROLE], False),

        ('staff_historical_allowed', Business.State.HISTORICAL, 'registrarsNotation', None,
         ['SP', 'GP', 'CP', 'BC', 'BEN', 'CC', 'ULC', 'C', 'CBEN', 'CUL', 'CCC'], 'staff', [STAFF_ROLE], True),

        ('staff_historical_allowed', Business.State.HISTORICAL, 'registrarsOrder', None,
         ['SP', 'GP', 'CP', 'BC', 'BEN', 'CC', 'ULC', 'C', 'CBEN', 'CUL', 'CCC'], 'staff', [STAFF_ROLE], True),

        ('staff_historical', Business.State.HISTORICAL, 'registration', None,
         ['SP', 'GP'], 'staff', [STAFF_ROLE], False),

        ('staff_historical', Business.State.HISTORICAL, 'changeOfRegistration', None,
         ['SP', 'GP'], 'staff', [STAFF_ROLE], False),

        ('staff_historical', Business.State.HISTORICAL, 'consentAmalgamationOut', None,
         ['BC', 'BEN', 'ULC', 'CC', 'C', 'CBEN', 'CUL', 'CCC'], 'staff', [STAFF_ROLE], False),

        ('staff_historical', Business.State.HISTORICAL, 'consentContinuationOut', None,
         ['BC', 'BEN', 'ULC', 'CC', 'C', 'CBEN', 'CUL', 'CCC'], 'staff', [STAFF_ROLE], False),


        ('user_historical', Business.State.HISTORICAL, 'alteration', None,
         ['CP', 'BC', 'BEN', 'CC', 'ULC', 'LLC', 'C', 'CBEN', 'CUL', 'CCC'], 'general', [BASIC_USER], False),

        ('user_historical', Business.State.HISTORICAL, 'annualReport', None,
         ['CP', 'BC', 'BEN', 'CC', 'ULC', 'LLC', 'C', 'CBEN', 'CUL', 'CCC'], 'general', [BASIC_USER], False),

        ('user_historical', Business.State.HISTORICAL, 'changeOfAddress', None,
         ['CP', 'BC', 'BEN', 'CC', 'ULC', 'LLC', 'C', 'CBEN', 'CUL', 'CCC'], 'general', [BASIC_USER], False),

        ('user_historical', Business.State.HISTORICAL, 'changeOfDirectors', None,
         ['CP', 'BC', 'BEN', 'CC', 'ULC', 'LLC', 'C', 'CBEN', 'CUL', 'CCC'], 'general', [BASIC_USER], False),

        ('user_historical', Business.State.HISTORICAL, 'correction', None,
         ['CP', 'BC', 'BEN', 'CC', 'ULC', 'LLC', 'C', 'CBEN', 'CUL', 'CCC'], 'general', [BASIC_USER], False),

        ('user_historical', Business.State.HISTORICAL, 'courtOrder', None,
         ['CP', 'BC', 'BEN', 'CC', 'ULC', 'LLC', 'C', 'CBEN', 'CUL', 'CCC'], 'general', [BASIC_USER], False),

        ('user_historical', Business.State.HISTORICAL, 'dissolution', None,
         ['CP', 'BC', 'BEN', 'CC', 'ULC', 'LLC', 'SP', 'GP', 'SP', 'GP', 'C', 'CBEN', 'CUL', 'CCC'],
         'general', [BASIC_USER], False),

        ('user_historical', Business.State.HISTORICAL, 'incorporationApplication', None,
         ['CP', 'BC', 'BEN', 'CC', 'ULC', 'LLC'], 'general', [BASIC_USER], False),

        ('user_historical', Business.State.HISTORICAL, 'restoration', 'fullRestoration',
         ['BC', 'BEN', 'CC', 'ULC', 'C', 'CBEN', 'CUL', 'CCC'], 'general', [BASIC_USER], False),

        ('user_historical', Business.State.HISTORICAL, 'restoration', 'limitedRestoration',
         ['BC', 'BEN', 'CC', 'ULC', 'C', 'CBEN', 'CUL', 'CCC'], 'general', [BASIC_USER], False),

        ('user_historical', Business.State.HISTORICAL, 'specialResolution', None,
         ['CP', 'BC', 'BEN', 'CC', 'ULC', 'LLC'], 'general', [BASIC_USER], False),

        ('user_historical', Business.State.HISTORICAL, 'transition', None,
         ['CP', 'BC', 'BEN', 'CC', 'ULC', 'LLC', 'C', 'CBEN', 'CUL', 'CCC'], 'general', [BASIC_USER], False),

        ('user_historical', Business.State.HISTORICAL, 'registrarsNotation', None,
         ['CP', 'BC', 'BEN', 'CC', 'ULC', 'LLC', 'C', 'CBEN', 'CUL', 'CCC'], 'general', [BASIC_USER], False),

        ('user_historical', Business.State.HISTORICAL, 'registrarsOrder', None,
         ['CP', 'BC', 'BEN', 'CC', 'ULC', 'LLC', 'C', 'CBEN', 'CUL', 'CCC'], 'general', [BASIC_USER], False),

        ('user_historical', Business.State.HISTORICAL, 'registration', None,
         ['SP', 'GP'], 'general', [BASIC_USER], False),

        ('user_historical', Business.State.HISTORICAL, 'changeOfRegistration', None,
         ['SP', 'GP'], 'general', [BASIC_USER], False),

        ('user_historical', Business.State.HISTORICAL, 'consentAmalgamationOut', None,
         ['BC', 'BEN', 'ULC', 'CC', 'C', 'CBEN', 'CUL', 'CCC'], 'general', [BASIC_USER], False),

        ('user_historical', Business.State.HISTORICAL, 'consentContinuationOut', None,
         ['BC', 'BEN', 'ULC', 'CC', 'C', 'CBEN', 'CUL', 'CCC'], 'general', [BASIC_USER], False),
    ]
)
def test_is_allowed(monkeypatch, app, session, jwt, test_name, state, filing_type, sub_filing_type,
                    legal_types, username, roles, expected):
    """Assert that get allowed returns valid filings."""
    with jwt_request_context(app, jwt, roles=roles, username=username):
        monkeypatch.setattr(
            'legal_api.services.flags.value',
            lambda flag, _user, _account_id: "changeOfLiquidators.appointLiquidator,changeOfLiquidators.ceaseLiquidator,changeOfLiquidators.changeAddressLiquidator,changeOfLiquidators.intentToLiquidate,changeOfLiquidators.liquidationReport,changeOfReceivers.amendReceiver,changeOfReceivers.appointReceiver,changeOfReceivers.ceaseReceiver,changeOfReceivers.changeAddressReceiver,dissolution.delay,transition"
            if flag == 'enabled-specific-filings' else ['reviewImportedData'] if flag == 'enable-new-feature' else {}
        )
        for legal_type in legal_types:
            business = create_business(legal_type, state)
            filing_types = is_allowed(business, state, filing_type, legal_type, jwt, sub_filing_type, None)
            assert filing_types == expected


@pytest.mark.parametrize(
    'test_name,business_exists,state,legal_types,username,roles,expected',
    [
        # active business - staff user
        ('staff_active_cp', True, Business.State.ACTIVE, ['CP'], 'staff', [STAFF_ROLE],
         expected_lookup([FilingKey.ADMN_FRZE,
                          FilingKey.AMALGAMATION_REGULAR_CP,
                          FilingKey.AR_CP,
                          FilingKey.COA_CP,
                          FilingKey.COD_CP,
                          FilingKey.COO_CORPS,
                          FilingKey.CORRCTN,
                          FilingKey.COURT_ORDER,
                          FilingKey.VOL_DISS,
                          FilingKey.ADM_DISS,
                          FilingKey.REGISTRARS_NOTATION,
                          FilingKey.REGISTRARS_ORDER,
                          FilingKey.SPECIAL_RESOLUTION])),
        ('staff_active_corps', True, Business.State.ACTIVE, ['BC', 'BEN', 'CC', 'ULC'], 'staff', [STAFF_ROLE],
         expected_lookup([FilingKey.ADMN_FRZE,
                          FilingKey.AGM_EXTENSION,
                          FilingKey.AGM_LOCATION_CHANGE,
                          FilingKey.ALTERATION,
                          FilingKey.AMALGAMATION_REGULAR,
                          FilingKey.AMALGAMATION_VERTICAL,
                          FilingKey.AMALGAMATION_HORIZONTAL,
                          FilingKey.AR_CORPS,
                          FilingKey.COA_CORPS,
                          FilingKey.COD_CORPS,
                          FilingKey.CHANGE_OF_LIQUIDATORS_APPOINT,
                          FilingKey.CHANGE_OF_LIQUIDATORS_INTENT,
                          FilingKey.COO_CORPS,
                          FilingKey.CHANGE_OF_RECEIVERS_AMEND,
                          FilingKey.CHANGE_OF_RECEIVERS_APPOINT,
                          FilingKey.CHANGE_OF_RECEIVERS_CEASE,
                          FilingKey.CHANGE_OF_RECEIVERS_ADDRESS,
                          FilingKey.CONSENT_AMALGAMATION_OUT,
                          FilingKey.CONSENT_CONTINUATION_OUT,
                          FilingKey.CORRCTN,
                          FilingKey.COURT_ORDER,
                          FilingKey.VOL_DISS,
                          FilingKey.ADM_DISS,
                          FilingKey.PUT_BACK_OFF,
                          FilingKey.REGISTRARS_NOTATION,
                          FilingKey.REGISTRARS_ORDER,
                          FilingKey.REVIEW_IMPORTED_DATA,
                          FilingKey.TRANSITION])),
        ('staff_active_continue_in_corps', True, Business.State.ACTIVE, ['C', 'CBEN', 'CCC', 'CUL'], 'staff',
         [STAFF_ROLE],
         expected_lookup_continue_in_corps([FilingKey.ADMN_FRZE,
                                            FilingKey.AGM_EXTENSION,
                                            FilingKey.AGM_LOCATION_CHANGE,
                                            FilingKey.ALTERATION,
                                            FilingKey.AMALGAMATION_REGULAR,
                                            FilingKey.AMALGAMATION_VERTICAL,
                                            FilingKey.AMALGAMATION_HORIZONTAL,
                                            FilingKey.AR_CORPS,
                                            FilingKey.COA_CORPS,
                                            FilingKey.COD_CORPS,
                                            FilingKey.CHANGE_OF_LIQUIDATORS_APPOINT,
                                            FilingKey.CHANGE_OF_LIQUIDATORS_INTENT,
                                            FilingKey.COO_CORPS,
                                            FilingKey.CHANGE_OF_RECEIVERS_AMEND,
                                            FilingKey.CHANGE_OF_RECEIVERS_APPOINT,
                                            FilingKey.CHANGE_OF_RECEIVERS_CEASE,
                                            FilingKey.CHANGE_OF_RECEIVERS_ADDRESS,
                                            FilingKey.CONSENT_AMALGAMATION_OUT,
                                            FilingKey.CONSENT_CONTINUATION_OUT,
                                            FilingKey.CORRCTN,
                                            FilingKey.COURT_ORDER,
                                            FilingKey.VOL_DISS,
                                            FilingKey.ADM_DISS,
                                            FilingKey.PUT_BACK_OFF,
                                            FilingKey.REGISTRARS_NOTATION,
                                            FilingKey.REGISTRARS_ORDER,
                                            FilingKey.REVIEW_IMPORTED_DATA,
                                            FilingKey.TRANSITION])),
        ('staff_active_llc', True, Business.State.ACTIVE, ['LLC'], 'staff', [STAFF_ROLE], []),
        ('staff_active_firms', True, Business.State.ACTIVE, ['SP', 'GP'], 'staff', [STAFF_ROLE],
         expected_lookup([FilingKey.ADMN_FRZE,
                          FilingKey.CHANGE_OF_REGISTRATION,
                          FilingKey.CONV_FIRMS,
                          FilingKey.CORRCTN_FIRMS,
                          FilingKey.COURT_ORDER,
                          FilingKey.VOL_DISS_FIRMS,
                          FilingKey.ADM_DISS_FIRMS,
                          FilingKey.REGISTRARS_NOTATION,
                          FilingKey.REGISTRARS_ORDER])),

        # active business - general user
        ('general_user_cp', True, Business.State.ACTIVE, ['CP'], 'general', [BASIC_USER],
         expected_lookup([FilingKey.AR_CP,
                          FilingKey.COA_CP,
                          FilingKey.COD_CP,
                          FilingKey.COO_CORPS,
                          FilingKey.VOL_DISS,
                          FilingKey.SPECIAL_RESOLUTION])),
        ('general_user_corps', True, Business.State.ACTIVE, ['BC', 'BEN', 'CC', 'ULC'], 'general', [BASIC_USER],
         expected_lookup([FilingKey.AGM_EXTENSION,
                          FilingKey.AGM_LOCATION_CHANGE,
                          FilingKey.ALTERATION,
                          FilingKey.AMALGAMATION_REGULAR,
                          FilingKey.AMALGAMATION_VERTICAL,
                          FilingKey.AMALGAMATION_HORIZONTAL,
                          FilingKey.AR_CORPS,
                          FilingKey.COA_CORPS,
                          FilingKey.COD_CORPS,
                          FilingKey.COO_CORPS,
                          FilingKey.CONSENT_AMALGAMATION_OUT,
                          FilingKey.CONSENT_CONTINUATION_OUT,
                          FilingKey.VOL_DISS,
                          FilingKey.REVIEW_IMPORTED_DATA,
                          FilingKey.TRANSITION,
                          FilingKey.TRANSPARENCY_REGISTER_ANNUAL,
                          FilingKey.TRANSPARENCY_REGISTER_CHANGE,
                          FilingKey.TRANSPARENCY_REGISTER_INITIAL])),
        ('general_user_continue_in_corps', True, Business.State.ACTIVE, ['C', 'CBEN', 'CCC', 'CUL'], 'general',
         [BASIC_USER],
         expected_lookup_continue_in_corps([FilingKey.AGM_EXTENSION,
                                            FilingKey.AGM_LOCATION_CHANGE,
                                            FilingKey.ALTERATION,
                                            FilingKey.AMALGAMATION_REGULAR,
                                            FilingKey.AMALGAMATION_VERTICAL,
                                            FilingKey.AMALGAMATION_HORIZONTAL,
                                            FilingKey.AR_CORPS,
                                            FilingKey.COA_CORPS,
                                            FilingKey.COD_CORPS,
                                            FilingKey.COO_CORPS,
                                            FilingKey.CONSENT_AMALGAMATION_OUT,
                                            FilingKey.CONSENT_CONTINUATION_OUT,
                                            FilingKey.VOL_DISS,
                                            FilingKey.REVIEW_IMPORTED_DATA,
                                            FilingKey.TRANSITION,
                                            FilingKey.TRANSPARENCY_REGISTER_ANNUAL,
                                            FilingKey.TRANSPARENCY_REGISTER_CHANGE,
                                            FilingKey.TRANSPARENCY_REGISTER_INITIAL])),
        ('general_user_llc', True, Business.State.ACTIVE, ['LLC'], 'general', [BASIC_USER], []),
        ('general_user_firms', True, Business.State.ACTIVE, ['SP', 'GP'], 'general', [BASIC_USER],
         expected_lookup([FilingKey.CHANGE_OF_REGISTRATION,
                          FilingKey.VOL_DISS_FIRMS])),

        # historical business - staff user
        ('staff_historical_cp', True, Business.State.HISTORICAL, ['CP'], 'staff', [STAFF_ROLE],
         expected_lookup([FilingKey.COURT_ORDER,
                          FilingKey.PUT_BACK_ON,
                          FilingKey.REGISTRARS_NOTATION,
                          FilingKey.REGISTRARS_ORDER])),
        ('staff_historical_corps', True, Business.State.HISTORICAL, ['BC', 'BEN', 'CC', 'ULC'], 'staff', [STAFF_ROLE],
         expected_lookup([FilingKey.CORRCTN,
                          FilingKey.COURT_ORDER,
                          FilingKey.PUT_BACK_ON,
                          FilingKey.REGISTRARS_NOTATION,
                          FilingKey.REGISTRARS_ORDER,
                          FilingKey.RESTRN_FULL_CORPS,
                          FilingKey.RESTRN_LTD_CORPS])),
        ('staff_historical_continue_in_corps', True, Business.State.HISTORICAL, ['C', 'CBEN', 'CCC', 'CUL'], 'staff',
         [STAFF_ROLE],
         expected_lookup([FilingKey.CORRCTN,
                          FilingKey.COURT_ORDER,
                          FilingKey.PUT_BACK_ON,
                          FilingKey.REGISTRARS_NOTATION,
                          FilingKey.REGISTRARS_ORDER,
                          FilingKey.RESTRN_FULL_CORPS,
                          FilingKey.RESTRN_LTD_CORPS])),
        ('staff_historical_llc', True, Business.State.HISTORICAL, ['LLC'], 'staff', [STAFF_ROLE], []),
        ('staff_historical_firms', True, Business.State.HISTORICAL, ['SP', 'GP'], 'staff', [STAFF_ROLE],
         expected_lookup([FilingKey.COURT_ORDER,
                          FilingKey.PUT_BACK_ON,
                          FilingKey.REGISTRARS_NOTATION,
                          FilingKey.REGISTRARS_ORDER])),

        # historical business - general user
        ('general_user_historical_cp', True, Business.State.HISTORICAL, ['CP'], 'general', [BASIC_USER], []),
        ('general_user_historical_corps', True, Business.State.HISTORICAL, ['BC', 'BEN', 'CC', 'ULC'], 'general',
         [BASIC_USER], []),
        ('general_user_historical_continue_in_corps', True, Business.State.HISTORICAL, ['C', 'CBEN', 'CCC', 'CUL'],
         'general', [BASIC_USER], []),
        ('general_user_historical_llc', True, Business.State.HISTORICAL, ['LLC'], 'general', [BASIC_USER], []),
        ('general_user_historical_firms', True, Business.State.HISTORICAL, ['SP', 'GP'], 'general', [BASIC_USER], []),
        ('comp_auth_corps', True, Business.State.ACTIVE, ['BC', 'BEN', 'CC', 'ULC'], 'comp-auth', [BASIC_USER], [])
    ]
)
def test_get_allowed_actions(monkeypatch, app, session, jwt, requests_mock,
                             test_name, business_exists, state, legal_types, username, roles, expected):
    """Assert that get_allowed_actions returns the expected allowable filing info."""
    is_comp_auth = username == 'comp-auth'
    # NOTE: it is important for the account id to be different for comp_auth due to the caching of account product subscriptions
    account_id = '1' if not is_comp_auth else '2'
    with jwt_request_context(app, jwt, roles=roles, username=username, account_id=account_id):
        app.app_ctx_globals_class.jwt_oidc_token_info = {'idp_userid': '123'}
        monkeypatch.setattr(
            'legal_api.services.flags.value',
            lambda flag, _user, _account_id: "changeOfLiquidators.appointLiquidator,changeOfLiquidators.ceaseLiquidator,changeOfLiquidators.changeAddressLiquidator,changeOfLiquidators.intentToLiquidate,changeOfLiquidators.liquidationReport,changeOfReceivers.amendReceiver,changeOfReceivers.appointReceiver,changeOfReceivers.ceaseReceiver,changeOfReceivers.changeAddressReceiver,dissolution.delay,transition"
            if flag == 'enabled-specific-filings' else ['reviewImportedData'] if flag == 'enable-new-feature' else {}
        )
        monkeypatch.setattr(
            'legal_api.services.flags.is_on',
            lambda flag, _user=None, _account_id=None: False
        )
        monkeypatch.setattr(
            'business_model.models.User.get_or_create_user_by_jwt',
            lambda _: None
        )

        account_products_mock = []
        if is_comp_auth:
            # add CA_SEARCH to account products mock
            account_products_mock.append({'code': 'CA_SEARCH', 'subscriptionStatus': 'ACTIVE'})

        requests_mock.get(f"{app.config['AUTH_SVC_URL']}/orgs/{account_id}/products?include_hidden=true",
                          json=account_products_mock,
                          status_code=HTTPStatus.OK)

        for legal_type in legal_types:
            business = None
            if business_exists:
                business = create_business(legal_type, state)
            result = get_allowable_actions(jwt, business)
            assert result
            assert result['filing']['filingSubmissionLink']
            assert result['filing']['filingTypes'] == expected
            assert result['viewAll'] == is_comp_auth
            if legal_type in Business.CORPS:
                if state == Business.State.ACTIVE:
                    assert result["arReminder"] == True
                else:
                    assert result["arReminder"] == False
            else:
                assert "arReminder" not in result



@pytest.mark.parametrize(
    'test_name,business_exists,state,legal_types,username,roles,expected',
    [
        # no business - staff user
        ('staff_no_business_cp', False, Business.State.ACTIVE, ['CP'], 'staff', [STAFF_ROLE],
         expected_lookup([FilingKey.AMALGAMATION_REGULAR_CP,
                          FilingKey.IA_CP])),
        ('staff_no_business_bc', False, Business.State.ACTIVE, ['BC'], 'staff', [STAFF_ROLE],
         expected_lookup([FilingKey.AMALGAMATION_REGULAR,
                          FilingKey.AMALGAMATION_VERTICAL,
                          FilingKey.AMALGAMATION_HORIZONTAL,
                          FilingKey.IA_BC,
                          FilingKey.NOTICE_OF_WITHDRAWAL])),
        ('staff_no_business_c', False, Business.State.ACTIVE, ['C'], 'staff', [STAFF_ROLE],
         expected_lookup_continue_in_corps([FilingKey.AMALGAMATION_REGULAR,
                                            FilingKey.AMALGAMATION_VERTICAL,
                                            FilingKey.AMALGAMATION_HORIZONTAL,
                                            FilingKey.CONTINUATION_IN_C,
                                            FilingKey.NOTICE_OF_WITHDRAWAL])),
        ('staff_no_business_ben', False, Business.State.ACTIVE, ['BEN'], 'staff', [STAFF_ROLE],
         expected_lookup([FilingKey.AMALGAMATION_REGULAR,
                          FilingKey.AMALGAMATION_VERTICAL,
                          FilingKey.AMALGAMATION_HORIZONTAL,
                          FilingKey.IA_BEN,
                          FilingKey.NOTICE_OF_WITHDRAWAL])),
        ('staff_no_business_cben', False, Business.State.ACTIVE, ['CBEN'], 'staff', [STAFF_ROLE],
         expected_lookup_continue_in_corps([FilingKey.AMALGAMATION_REGULAR,
                                            FilingKey.AMALGAMATION_VERTICAL,
                                            FilingKey.AMALGAMATION_HORIZONTAL,
                                            FilingKey.CONTINUATION_IN_CBEN,
                                            FilingKey.NOTICE_OF_WITHDRAWAL])),
        ('staff_no_business_cc', False, Business.State.ACTIVE, ['CC'], 'staff', [STAFF_ROLE],
         expected_lookup([FilingKey.AMALGAMATION_REGULAR,
                          FilingKey.AMALGAMATION_VERTICAL,
                          FilingKey.AMALGAMATION_HORIZONTAL,
                          FilingKey.IA_CC,
                          FilingKey.NOTICE_OF_WITHDRAWAL])),
        ('staff_no_business_ccc', False, Business.State.ACTIVE, ['CCC'], 'staff', [STAFF_ROLE],
         expected_lookup_continue_in_corps([FilingKey.AMALGAMATION_REGULAR,
                                            FilingKey.AMALGAMATION_VERTICAL,
                                            FilingKey.AMALGAMATION_HORIZONTAL,
                                            FilingKey.CONTINUATION_IN_CCC,
                                            FilingKey.NOTICE_OF_WITHDRAWAL])),
        ('staff_no_business_ulc', False, Business.State.ACTIVE, ['ULC'], 'staff', [STAFF_ROLE],
         expected_lookup([FilingKey.AMALGAMATION_REGULAR,
                          FilingKey.AMALGAMATION_VERTICAL,
                          FilingKey.AMALGAMATION_HORIZONTAL,
                          FilingKey.IA_ULC,
                          FilingKey.NOTICE_OF_WITHDRAWAL])),
        ('staff_no_business_cul', False, Business.State.ACTIVE, ['CUL'], 'staff', [STAFF_ROLE],
         expected_lookup_continue_in_corps([FilingKey.AMALGAMATION_REGULAR,
                                            FilingKey.AMALGAMATION_VERTICAL,
                                            FilingKey.AMALGAMATION_HORIZONTAL,
                                            FilingKey.CONTINUATION_IN_CUL,
                                            FilingKey.NOTICE_OF_WITHDRAWAL])),
        ('staff_no_business_llc', False, Business.State.ACTIVE, ['LLC'], 'staff', [STAFF_ROLE], []),
        ('staff_no_business_sp', False, Business.State.ACTIVE, ['SP'], 'staff', [STAFF_ROLE],
         expected_lookup([FilingKey.REG_SP])),
        ('staff_no_business_gp', False, Business.State.ACTIVE, ['GP'], 'staff', [STAFF_ROLE],
         expected_lookup([FilingKey.REG_GP])),

        # no business - general user
        ('general_user_no_business_cp', False, Business.State.ACTIVE, ['CP'], 'general', [BASIC_USER],
         expected_lookup([FilingKey.IA_CP])),
        ('general_user_no_business_bc', False, Business.State.ACTIVE, ['BC'], 'general', [BASIC_USER],
         expected_lookup([FilingKey.AMALGAMATION_REGULAR,
                          FilingKey.AMALGAMATION_VERTICAL,
                          FilingKey.AMALGAMATION_HORIZONTAL,
                          FilingKey.IA_BC])),
        ('general_user_no_business_c', False, Business.State.ACTIVE, ['C'], 'general', [BASIC_USER],
         expected_lookup_continue_in_corps([FilingKey.AMALGAMATION_REGULAR,
                                            FilingKey.AMALGAMATION_VERTICAL,
                                            FilingKey.AMALGAMATION_HORIZONTAL,
                                            FilingKey.CONTINUATION_IN_C])),
        ('general_user_no_business_ben', False, Business.State.ACTIVE, ['BEN'], 'general', [BASIC_USER],
         expected_lookup([FilingKey.AMALGAMATION_REGULAR,
                          FilingKey.AMALGAMATION_VERTICAL,
                          FilingKey.AMALGAMATION_HORIZONTAL,
                          FilingKey.IA_BEN])),
        ('general_user_no_business_cben', False, Business.State.ACTIVE, ['CBEN'], 'general', [BASIC_USER],
         expected_lookup_continue_in_corps([FilingKey.AMALGAMATION_REGULAR,
                                            FilingKey.AMALGAMATION_VERTICAL,
                                            FilingKey.AMALGAMATION_HORIZONTAL,
                                            FilingKey.CONTINUATION_IN_CBEN])),
        ('general_user_no_business_cc', False, Business.State.ACTIVE, ['CC'], 'general', [BASIC_USER],
         expected_lookup([FilingKey.AMALGAMATION_REGULAR,
                          FilingKey.AMALGAMATION_VERTICAL,
                          FilingKey.AMALGAMATION_HORIZONTAL,
                          FilingKey.IA_CC])),
        ('general_user_no_business_ccc', False, Business.State.ACTIVE, ['CCC'], 'general', [BASIC_USER],
         expected_lookup_continue_in_corps([FilingKey.AMALGAMATION_REGULAR,
                                            FilingKey.AMALGAMATION_VERTICAL,
                                            FilingKey.AMALGAMATION_HORIZONTAL,
                                            FilingKey.CONTINUATION_IN_CCC])),
        ('general_user_no_business_ulc', False, Business.State.ACTIVE, ['ULC'], 'general', [BASIC_USER],
         expected_lookup([FilingKey.AMALGAMATION_REGULAR,
                          FilingKey.AMALGAMATION_VERTICAL,
                          FilingKey.AMALGAMATION_HORIZONTAL,
                          FilingKey.IA_ULC])),
        ('general_user_no_business_cul', False, Business.State.ACTIVE, ['CUL'], 'general', [BASIC_USER],
         expected_lookup_continue_in_corps([FilingKey.AMALGAMATION_REGULAR,
                                            FilingKey.AMALGAMATION_VERTICAL,
                                            FilingKey.AMALGAMATION_HORIZONTAL,
                                            FilingKey.CONTINUATION_IN_CUL])),
        ('general_user_limited_restoration', False, Business.State.ACTIVE, ['ULC'], 'general', [BASIC_USER],
         expected_lookup([FilingKey.AMALGAMATION_REGULAR,
                          FilingKey.AMALGAMATION_VERTICAL,
                          FilingKey.AMALGAMATION_HORIZONTAL,
                          FilingKey.IA_ULC])),
        ('general_user_no_business_llc', False, Business.State.ACTIVE, ['LLC'], 'general', [BASIC_USER], []),
        ('general_user_no_business_sp', False, Business.State.ACTIVE, ['SP'], 'general', [BASIC_USER],
         expected_lookup([FilingKey.REG_SP])),
        ('general_user_no_business_gp', False, Business.State.ACTIVE, ['GP'], 'general', [BASIC_USER],
         expected_lookup([FilingKey.REG_GP])),

        # active business - staff user
        ('staff_active_cp', True, Business.State.ACTIVE, ['CP'], 'staff', [STAFF_ROLE],
         expected_lookup([FilingKey.ADMN_FRZE,
                          FilingKey.AMALGAMATION_REGULAR_CP,
                          FilingKey.AR_CP,
                          FilingKey.COA_CP,
                          FilingKey.COD_CP,
                          FilingKey.COO_CORPS,
                          FilingKey.CORRCTN,
                          FilingKey.COURT_ORDER,
                          FilingKey.VOL_DISS,
                          FilingKey.ADM_DISS,
                          FilingKey.REGISTRARS_NOTATION,
                          FilingKey.REGISTRARS_ORDER,
                          FilingKey.SPECIAL_RESOLUTION])),
        ('staff_active_corps', True, Business.State.ACTIVE, ['BC', 'BEN', 'CC', 'ULC'],
         'staff', [STAFF_ROLE],
         expected_lookup([FilingKey.ADMN_FRZE,
                          FilingKey.AGM_EXTENSION,
                          FilingKey.AGM_LOCATION_CHANGE,
                          FilingKey.ALTERATION,
                          FilingKey.AMALGAMATION_REGULAR,
                          FilingKey.AMALGAMATION_VERTICAL,
                          FilingKey.AMALGAMATION_HORIZONTAL,
                          FilingKey.AR_CORPS,
                          FilingKey.COA_CORPS,
                          FilingKey.COD_CORPS,
                          FilingKey.CHANGE_OF_LIQUIDATORS_APPOINT,
                          FilingKey.CHANGE_OF_LIQUIDATORS_INTENT,
                          FilingKey.COO_CORPS,
                          FilingKey.CHANGE_OF_RECEIVERS_AMEND,
                          FilingKey.CHANGE_OF_RECEIVERS_APPOINT,
                          FilingKey.CHANGE_OF_RECEIVERS_CEASE,
                          FilingKey.CHANGE_OF_RECEIVERS_ADDRESS,
                          FilingKey.CONSENT_AMALGAMATION_OUT,
                          FilingKey.CONSENT_CONTINUATION_OUT,
                          FilingKey.CORRCTN,
                          FilingKey.COURT_ORDER,
                          FilingKey.VOL_DISS,
                          FilingKey.ADM_DISS,
                          FilingKey.PUT_BACK_OFF,
                          FilingKey.REGISTRARS_NOTATION,
                          FilingKey.REGISTRARS_ORDER,
                          FilingKey.REVIEW_IMPORTED_DATA,
                          FilingKey.TRANSITION])),
        ('staff_active_continue_in_corps', True, Business.State.ACTIVE, ['C', 'CBEN', 'CCC', 'CUL'],
         'staff', [STAFF_ROLE],
         expected_lookup_continue_in_corps([FilingKey.ADMN_FRZE,
                                            FilingKey.AGM_EXTENSION,
                                            FilingKey.AGM_LOCATION_CHANGE,
                                            FilingKey.ALTERATION,
                                            FilingKey.AMALGAMATION_REGULAR,
                                            FilingKey.AMALGAMATION_VERTICAL,
                                            FilingKey.AMALGAMATION_HORIZONTAL,
                                            FilingKey.AR_CORPS,
                                            FilingKey.COA_CORPS,
                                            FilingKey.COD_CORPS,
                                            FilingKey.CHANGE_OF_LIQUIDATORS_APPOINT,
                                            FilingKey.CHANGE_OF_LIQUIDATORS_INTENT,
                                            FilingKey.COO_CORPS,
                                            FilingKey.CHANGE_OF_RECEIVERS_AMEND,
                                            FilingKey.CHANGE_OF_RECEIVERS_APPOINT,
                                            FilingKey.CHANGE_OF_RECEIVERS_CEASE,
                                            FilingKey.CHANGE_OF_RECEIVERS_ADDRESS,
                                            FilingKey.CONSENT_AMALGAMATION_OUT,
                                            FilingKey.CONSENT_CONTINUATION_OUT,
                                            FilingKey.CORRCTN,
                                            FilingKey.COURT_ORDER,
                                            FilingKey.VOL_DISS,
                                            FilingKey.ADM_DISS,
                                            FilingKey.PUT_BACK_OFF,
                                            FilingKey.REGISTRARS_NOTATION,
                                            FilingKey.REGISTRARS_ORDER,
                                            FilingKey.REVIEW_IMPORTED_DATA,
                                            FilingKey.TRANSITION])),
        ('staff_active_llc', True, Business.State.ACTIVE, ['LLC'], 'staff', [STAFF_ROLE], []),
        ('staff_active_firms', True, Business.State.ACTIVE, ['SP', 'GP'], 'staff', [STAFF_ROLE],
         expected_lookup([FilingKey.ADMN_FRZE,
                          FilingKey.CHANGE_OF_REGISTRATION,
                          FilingKey.CONV_FIRMS,
                          FilingKey.CORRCTN_FIRMS,
                          FilingKey.COURT_ORDER,
                          FilingKey.VOL_DISS_FIRMS,
                          FilingKey.ADM_DISS_FIRMS,
                          FilingKey.REGISTRARS_NOTATION,
                          FilingKey.REGISTRARS_ORDER])),

        # active business - general user
        ('general_user_cp', True, Business.State.ACTIVE, ['CP'], 'general', [BASIC_USER],
         expected_lookup([FilingKey.AR_CP,
                          FilingKey.COA_CP,
                          FilingKey.COD_CP,
                          FilingKey.COO_CORPS,
                          FilingKey.VOL_DISS,
                          FilingKey.SPECIAL_RESOLUTION])),
        ('general_user_corps', True, Business.State.ACTIVE, ['BC', 'BEN', 'CC', 'ULC',],
         'general', [BASIC_USER],
         expected_lookup([FilingKey.AGM_EXTENSION,
                          FilingKey.AGM_LOCATION_CHANGE,
                          FilingKey.ALTERATION,
                          FilingKey.AMALGAMATION_REGULAR,
                          FilingKey.AMALGAMATION_VERTICAL,
                          FilingKey.AMALGAMATION_HORIZONTAL,
                          FilingKey.AR_CORPS,
                          FilingKey.COA_CORPS,
                          FilingKey.COD_CORPS,
                          FilingKey.COO_CORPS,
                          FilingKey.CONSENT_AMALGAMATION_OUT,
                          FilingKey.CONSENT_CONTINUATION_OUT,
                          FilingKey.VOL_DISS,
                          FilingKey.REVIEW_IMPORTED_DATA,
                          FilingKey.TRANSITION,
                          FilingKey.TRANSPARENCY_REGISTER_ANNUAL,
                          FilingKey.TRANSPARENCY_REGISTER_CHANGE,
                          FilingKey.TRANSPARENCY_REGISTER_INITIAL])),
        ('general_user_continue_in_corps', True, Business.State.ACTIVE, ['C', 'CBEN', 'CCC', 'CUL'],
         'general', [BASIC_USER],
         expected_lookup_continue_in_corps([FilingKey.AGM_EXTENSION,
                                            FilingKey.AGM_LOCATION_CHANGE,
                                            FilingKey.ALTERATION,
                                            FilingKey.AMALGAMATION_REGULAR,
                                            FilingKey.AMALGAMATION_VERTICAL,
                                            FilingKey.AMALGAMATION_HORIZONTAL,
                                            FilingKey.AR_CORPS,
                                            FilingKey.COA_CORPS,
                                            FilingKey.COD_CORPS,
                                            FilingKey.COO_CORPS,
                                            FilingKey.CONSENT_AMALGAMATION_OUT,
                                            FilingKey.CONSENT_CONTINUATION_OUT,
                                            FilingKey.VOL_DISS,
                                            FilingKey.REVIEW_IMPORTED_DATA,
                                            FilingKey.TRANSITION,
                                            FilingKey.TRANSPARENCY_REGISTER_ANNUAL,
                                            FilingKey.TRANSPARENCY_REGISTER_CHANGE,
                                            FilingKey.TRANSPARENCY_REGISTER_INITIAL])),
        ('general_user_llc', True, Business.State.ACTIVE, ['LLC'], 'general', [BASIC_USER], []),
        ('general_user_firms', True, Business.State.ACTIVE, ['SP', 'GP'], 'general', [BASIC_USER],
         expected_lookup([FilingKey.CHANGE_OF_REGISTRATION,
                          FilingKey.VOL_DISS_FIRMS])),

        # historical business - staff user
        ('staff_historical_cp', True, Business.State.HISTORICAL, ['CP'], 'staff', [STAFF_ROLE],
         expected_lookup([FilingKey.COURT_ORDER,
                          FilingKey.PUT_BACK_ON,
                          FilingKey.REGISTRARS_NOTATION,
                          FilingKey.REGISTRARS_ORDER])),
        ('staff_historical_corps', True, Business.State.HISTORICAL,
         ['BC', 'BEN', 'CC', 'ULC', 'C', 'CBEN', 'CCC', 'CUL'], 'staff', [STAFF_ROLE],
         expected_lookup([FilingKey.CORRCTN,
                          FilingKey.COURT_ORDER,
                          FilingKey.PUT_BACK_ON,
                          FilingKey.REGISTRARS_NOTATION,
                          FilingKey.REGISTRARS_ORDER,
                          FilingKey.RESTRN_FULL_CORPS,
                          FilingKey.RESTRN_LTD_CORPS])),
        ('staff_historical_llc', True, Business.State.HISTORICAL, ['LLC'], 'staff', [STAFF_ROLE], []),
        ('staff_historical_firms', True, Business.State.HISTORICAL, ['SP', 'GP'], 'staff', [STAFF_ROLE],
         expected_lookup([FilingKey.COURT_ORDER,
                          FilingKey.PUT_BACK_ON,
                          FilingKey.REGISTRARS_NOTATION,
                          FilingKey.REGISTRARS_ORDER])),

        # historical business - general user
        ('general_user_historical_cp', True, Business.State.HISTORICAL, ['CP'], 'general', [BASIC_USER], []),
        ('general_user_historical_corps', True, Business.State.HISTORICAL,
         ['BC', 'BEN', 'CC', 'ULC', 'C', 'CBEN', 'CCC', 'CUL'], 'general',
         [BASIC_USER], []),
        ('general_user_historical_llc', True, Business.State.HISTORICAL, ['LLC'], 'general', [BASIC_USER], []),
        ('general_user_historical_firms', True, Business.State.HISTORICAL, ['SP', 'GP'], 'general', [BASIC_USER], []),
    ]
)
def test_get_allowed_filings(monkeypatch, app, session, jwt, test_name, business_exists, state, legal_types, username, roles, expected):
    """Assert that get allowed returns valid filings."""
    with jwt_request_context(app, jwt, roles=roles, username=username):
        monkeypatch.setattr(
            'legal_api.services.flags.value',
            lambda flag, _user, _account_id: "changeOfLiquidators.appointLiquidator,changeOfLiquidators.ceaseLiquidator,changeOfLiquidators.changeAddressLiquidator,changeOfLiquidators.intentToLiquidate,changeOfLiquidators.liquidationReport,changeOfReceivers.amendReceiver,changeOfReceivers.appointReceiver,changeOfReceivers.ceaseReceiver,changeOfReceivers.changeAddressReceiver,dissolution.delay,transition"
            if flag == 'enabled-specific-filings' else ['reviewImportedData'] if flag == 'enable-new-feature' else {}
        )
        monkeypatch.setattr(
            'business_model.models.User.get_or_create_user_by_jwt',
            lambda _: None
        )

        for legal_type in legal_types:
            business = None
            if business_exists:
                business = create_business(legal_type, state)
            filing_types = get_allowed_filings(business, state, legal_type, jwt)
            assert filing_types == expected


@pytest.mark.parametrize(
    'test_name,business_exists,state,legal_types,username,roles,expected',
    [
        # active business - staff user
        ('staff_active_cp', True, Business.State.ACTIVE, ['CP'], 'staff', [STAFF_ROLE],
         expected_lookup([FilingKey.ADMN_FRZE,
                          FilingKey.COURT_ORDER,
                          FilingKey.ADM_DISS,
                          FilingKey.REGISTRARS_NOTATION,
                          FilingKey.REGISTRARS_ORDER])),
        ('staff_active_corps', True, Business.State.ACTIVE, ['BC', 'BEN', 'CC', 'ULC'], 'staff', [STAFF_ROLE],
         expected_lookup([FilingKey.ADMN_FRZE,
                          FilingKey.COURT_ORDER,
                          FilingKey.ADM_DISS,
                          FilingKey.PUT_BACK_OFF,
                          FilingKey.REGISTRARS_NOTATION,
                          FilingKey.REGISTRARS_ORDER])),
        ('staff_active_continue_in_corps', True, Business.State.ACTIVE, ['C', 'CBEN', 'CCC', 'CUL'], 'staff',
         [STAFF_ROLE],
         expected_lookup([FilingKey.ADMN_FRZE,
                          FilingKey.COURT_ORDER,
                          FilingKey.ADM_DISS,
                          FilingKey.PUT_BACK_OFF,
                          FilingKey.REGISTRARS_NOTATION,
                          FilingKey.REGISTRARS_ORDER])),
        ('staff_active_llc', True, Business.State.ACTIVE, ['LLC'], 'staff', [STAFF_ROLE], []),
        ('staff_active_firms', True, Business.State.ACTIVE, ['SP', 'GP'], 'staff', [STAFF_ROLE],
         expected_lookup([FilingKey.ADMN_FRZE,
                          FilingKey.CONV_FIRMS,
                          FilingKey.COURT_ORDER,
                          FilingKey.ADM_DISS_FIRMS,
                          FilingKey.REGISTRARS_NOTATION,
                          FilingKey.REGISTRARS_ORDER])),

        # active business - general user
        ('general_user_cp', True, Business.State.ACTIVE, ['CP'], 'general', [BASIC_USER], []),
        ('general_user_corps', True, Business.State.ACTIVE, ['BC', 'BEN', 'CC', 'ULC'], 'general', [BASIC_USER],
         expected_lookup([])),
        ('general_user_continue_in_corps', True, Business.State.ACTIVE, ['C', 'CBEN', 'CCC', 'CUL'], 'general', [BASIC_USER],
         expected_lookup([])),
        ('general_user_llc', True, Business.State.ACTIVE, ['LLC'], 'general', [BASIC_USER], []),
        ('general_user_firms', True, Business.State.ACTIVE, ['SP', 'GP'], 'general', [BASIC_USER], []),

        # historical business - staff user
        ('staff_historical_cp', True, Business.State.HISTORICAL, ['CP'], 'staff', [STAFF_ROLE],
         expected_lookup([FilingKey.COURT_ORDER,
                          FilingKey.PUT_BACK_ON,
                          FilingKey.REGISTRARS_NOTATION,
                          FilingKey.REGISTRARS_ORDER])),
        ('staff_historical_corps', True, Business.State.HISTORICAL, ['BC', 'BEN', 'CC', 'ULC'], 'staff', [STAFF_ROLE],
         expected_lookup([FilingKey.COURT_ORDER,
                          FilingKey.PUT_BACK_ON,
                          FilingKey.REGISTRARS_NOTATION,
                          FilingKey.REGISTRARS_ORDER,
                          FilingKey.RESTRN_FULL_CORPS,
                          FilingKey.RESTRN_LTD_CORPS])),
        ('staff_historical_continue_in_corps', True, Business.State.HISTORICAL, ['C', 'CBEN', 'CCC', 'CUL'], 'staff',
         [STAFF_ROLE],
         expected_lookup([FilingKey.COURT_ORDER,
                          FilingKey.PUT_BACK_ON,
                          FilingKey.REGISTRARS_NOTATION,
                          FilingKey.REGISTRARS_ORDER,
                          FilingKey.RESTRN_FULL_CORPS,
                          FilingKey.RESTRN_LTD_CORPS])),
        ('staff_historical_llc', True, Business.State.HISTORICAL, ['LLC'], 'staff', [STAFF_ROLE], []),
        ('staff_historical_firms', True, Business.State.HISTORICAL, ['SP', 'GP'], 'staff', [STAFF_ROLE],
         expected_lookup([FilingKey.COURT_ORDER,
                          FilingKey.PUT_BACK_ON,
                          FilingKey.REGISTRARS_NOTATION,
                          FilingKey.REGISTRARS_ORDER])),

        # historical business - general user
        ('general_user_historical_cp', True, Business.State.HISTORICAL, ['CP'], 'general', [BASIC_USER], []),
        ('general_user_historical_corps', True, Business.State.HISTORICAL, ['BC', 'BEN', 'CC', 'ULC'], 'general',
         [BASIC_USER], []),
        ('general_user_historical_continue_in_corps', True, Business.State.HISTORICAL, ['BC', 'BEN', 'CC', 'ULC'],
         'general', [BASIC_USER], []),
        ('general_user_historical_llc', True, Business.State.HISTORICAL, ['LLC'], 'general', [BASIC_USER], []),
        ('general_user_historical_firms', True, Business.State.HISTORICAL, ['SP', 'GP'], 'general', [BASIC_USER], []),
    ]
)
def test_get_allowed_filings_blocker_admin_freeze(monkeypatch, app, session, jwt, test_name, business_exists, state,
                                                  legal_types, username, roles, expected):
    """Assert that get allowed returns valid filings when business is frozen."""
    with jwt_request_context(app, jwt, roles=roles, username=username):
        monkeypatch.setattr(
            'legal_api.services.flags.value',
            lambda flag, _user, _account_id: "changeOfLiquidators.appointLiquidator,changeOfLiquidators.ceaseLiquidator,changeOfLiquidators.changeAddressLiquidator,changeOfLiquidators.intentToLiquidate,changeOfLiquidators.liquidationReport,changeOfReceivers.amendReceiver,changeOfReceivers.appointReceiver,changeOfReceivers.ceaseReceiver,changeOfReceivers.changeAddressReceiver,dissolution.delay,transition"
            if flag == 'enabled-specific-filings' else {}
        )
        monkeypatch.setattr(
            'business_model.models.User.get_or_create_user_by_jwt',
            lambda _: None
        )

        for legal_type in legal_types:
            business = None
            if business_exists:
                identifier = (f'BC{random.SystemRandom().getrandbits(0x58)}')[:9]
                business = factory_business(identifier=identifier,
                                            entity_type=legal_type,
                                            state=state,
                                            admin_freeze=True)
            filing_types = get_allowed_filings(business, state, legal_type, jwt)
            assert filing_types == expected


@pytest.mark.parametrize(
    'test_name,business_exists,state,legal_types,username,roles,expected',
    [

        # historical business - staff user
        ('staff_historical_cp', True, Business.State.HISTORICAL, ['CP'], 'staff', [STAFF_ROLE],
         expected_lookup([FilingKey.COURT_ORDER,
                          FilingKey.PUT_BACK_ON,
                          FilingKey.REGISTRARS_NOTATION,
                          FilingKey.REGISTRARS_ORDER]),
         ),
        ('staff_historical_corps', True, Business.State.HISTORICAL, ['BC', 'BEN', 'CC', 'ULC'], 'staff', [STAFF_ROLE],
         expected_lookup([FilingKey.CORRCTN,
                          FilingKey.COURT_ORDER,
                          FilingKey.PUT_BACK_ON,
                          FilingKey.REGISTRARS_NOTATION,
                          FilingKey.REGISTRARS_ORDER])),
        ('staff_historical_continue_in_corps', True, Business.State.HISTORICAL, ['C', 'CBEN', 'CCC', 'CUL'], 'staff',
         [STAFF_ROLE],
         expected_lookup([FilingKey.CORRCTN,
                          FilingKey.COURT_ORDER,
                          FilingKey.PUT_BACK_ON,
                          FilingKey.REGISTRARS_NOTATION,
                          FilingKey.REGISTRARS_ORDER])),
        ('staff_historical_llc', True, Business.State.HISTORICAL, ['LLC'], 'staff', [STAFF_ROLE], []),
        ('staff_historical_firms', True, Business.State.HISTORICAL, ['SP', 'GP'], 'staff', [STAFF_ROLE],
         expected_lookup([FilingKey.COURT_ORDER,
                          FilingKey.PUT_BACK_ON,
                          FilingKey.REGISTRARS_NOTATION,
                          FilingKey.REGISTRARS_ORDER])),

        # historical business - general user
        ('general_user_historical_cp', True, Business.State.HISTORICAL, ['CP'], 'general', [BASIC_USER], []),
        ('general_user_historical_corps', True, Business.State.HISTORICAL, ['BC', 'BEN', 'CC', 'ULC'], 'general',
         [BASIC_USER], []),
        ('general_user_historical_continue_in_corps', True, Business.State.HISTORICAL, ['C', 'CBEN', 'CCC', 'CUL'],
         'general', [BASIC_USER], []),
        ('general_user_historical_llc', True, Business.State.HISTORICAL, ['LLC'], 'general', [BASIC_USER], []),
        ('general_user_historical_firms', True, Business.State.HISTORICAL, ['SP', 'GP'], 'general', [BASIC_USER], []),
    ]
)
def test_get_allowed_filings_blocker_for_amalgamating_business(monkeypatch, app, session, jwt, test_name, business_exists, state,
                                                               legal_types, username, roles, expected):
    """Assert that get allowed returns valid filings when business is not in good standing."""
    with jwt_request_context(app, jwt, roles=roles, username=username):
        monkeypatch.setattr(
            'legal_api.services.flags.value',
            lambda flag, _user, _account_id: "changeOfLiquidators.appointLiquidator,changeOfLiquidators.ceaseLiquidator,changeOfLiquidators.changeAddressLiquidator,changeOfLiquidators.intentToLiquidate,changeOfLiquidators.liquidationReport,changeOfReceivers.amendReceiver,changeOfReceivers.appointReceiver,changeOfReceivers.ceaseReceiver,changeOfReceivers.changeAddressReceiver,dissolution.delay,transition"
            if flag == 'enabled-specific-filings' else {}
        )
        monkeypatch.setattr(
            'business_model.models.User.get_or_create_user_by_jwt',
            lambda _: None
        )

        for legal_type in legal_types:
            business = None
            identifier = (f'BC{random.SystemRandom().getrandbits(0x58)}')[:9]
            business = factory_business(identifier=identifier,
                                        entity_type=legal_type,
                                        state=state)

            with patch.object(Business, 'get_amalgamated_into', return_value={'identifier': 'BC1234567'}):
                filing_types = get_allowed_filings(business, state, legal_type, jwt)
                assert filing_types == expected


@pytest.mark.parametrize(
    'test_name,business_exists,state,legal_types,username,roles,expected',
    [
        # active business - staff user
        ('staff_active_cp', True, Business.State.ACTIVE, ['CP'], 'staff', [STAFF_ROLE],
         expected_lookup([FilingKey.ADMN_FRZE,
                          FilingKey.AR_CP,
                          FilingKey.COA_CP,
                          FilingKey.COD_CP,
                          FilingKey.COO_CORPS,
                          FilingKey.CORRCTN,
                          FilingKey.COURT_ORDER,
                          FilingKey.VOL_DISS,
                          FilingKey.ADM_DISS,
                          FilingKey.REGISTRARS_NOTATION,
                          FilingKey.REGISTRARS_ORDER,
                          FilingKey.SPECIAL_RESOLUTION])),
        ('staff_active_corps', True, Business.State.ACTIVE, ['BC', 'BEN', 'CC', 'ULC'], 'staff', [STAFF_ROLE],
         expected_lookup([FilingKey.ADMN_FRZE,
                          FilingKey.ALTERATION,
                          FilingKey.AR_CORPS,
                          FilingKey.COA_CORPS,
                          FilingKey.COD_CORPS,
                          FilingKey.CHANGE_OF_LIQUIDATORS_APPOINT,
                          FilingKey.CHANGE_OF_LIQUIDATORS_INTENT,
                          FilingKey.COO_CORPS,
                          FilingKey.CHANGE_OF_RECEIVERS_AMEND,
                          FilingKey.CHANGE_OF_RECEIVERS_APPOINT,
                          FilingKey.CHANGE_OF_RECEIVERS_CEASE,
                          FilingKey.CHANGE_OF_RECEIVERS_ADDRESS,
                          FilingKey.CORRCTN,
                          FilingKey.COURT_ORDER,
                          FilingKey.VOL_DISS,
                          FilingKey.ADM_DISS,
                          FilingKey.PUT_BACK_OFF,
                          FilingKey.REGISTRARS_NOTATION,
                          FilingKey.REGISTRARS_ORDER,
                          FilingKey.REVIEW_IMPORTED_DATA,
                          FilingKey.TRANSITION])),
        ('staff_active_continue_in_corps', True, Business.State.ACTIVE, ['C', 'CBEN', 'CCC', 'CUL'], 'staff',
         [STAFF_ROLE],
         expected_lookup([FilingKey.ADMN_FRZE,
                          FilingKey.ALTERATION,
                          FilingKey.AR_CORPS,
                          FilingKey.COA_CORPS,
                          FilingKey.COD_CORPS,
                          FilingKey.CHANGE_OF_LIQUIDATORS_APPOINT,
                          FilingKey.CHANGE_OF_LIQUIDATORS_INTENT,
                          FilingKey.COO_CORPS,
                          FilingKey.CHANGE_OF_RECEIVERS_AMEND,
                          FilingKey.CHANGE_OF_RECEIVERS_APPOINT,
                          FilingKey.CHANGE_OF_RECEIVERS_CEASE,
                          FilingKey.CHANGE_OF_RECEIVERS_ADDRESS,
                          FilingKey.CORRCTN,
                          FilingKey.COURT_ORDER,
                          FilingKey.VOL_DISS,
                          FilingKey.ADM_DISS,
                          FilingKey.PUT_BACK_OFF,
                          FilingKey.REGISTRARS_NOTATION,
                          FilingKey.REGISTRARS_ORDER,
                          FilingKey.REVIEW_IMPORTED_DATA,
                          FilingKey.TRANSITION])),
        ('staff_active_llc', True, Business.State.ACTIVE, ['LLC'], 'staff', [STAFF_ROLE], []),
        ('staff_active_firms', True, Business.State.ACTIVE, ['SP', 'GP'], 'staff', [STAFF_ROLE],
         expected_lookup([FilingKey.ADMN_FRZE,
                          FilingKey.CHANGE_OF_REGISTRATION,
                          FilingKey.CONV_FIRMS,
                          FilingKey.CORRCTN_FIRMS,
                          FilingKey.COURT_ORDER,
                          FilingKey.VOL_DISS_FIRMS,
                          FilingKey.ADM_DISS_FIRMS,
                          FilingKey.REGISTRARS_NOTATION,
                          FilingKey.REGISTRARS_ORDER])),

        # active business - general user
        ('general_user_cp', True, Business.State.ACTIVE, ['CP'], 'general', [BASIC_USER],
         expected_lookup([FilingKey.AR_CP,
                          FilingKey.COA_CP,
                          FilingKey.COD_CP,
                          FilingKey.COO_CORPS])),
        ('general_user_corps', True, Business.State.ACTIVE, ['BC', 'BEN', 'CC', 'ULC'], 'general', [BASIC_USER],
         expected_lookup([FilingKey.ALTERATION,
                          FilingKey.AR_CORPS,
                          FilingKey.COA_CORPS,
                          FilingKey.COD_CORPS,
                          FilingKey.COO_CORPS,
                          FilingKey.REVIEW_IMPORTED_DATA,
                          FilingKey.TRANSITION,
                          FilingKey.TRANSPARENCY_REGISTER_ANNUAL,
                          FilingKey.TRANSPARENCY_REGISTER_CHANGE,
                          FilingKey.TRANSPARENCY_REGISTER_INITIAL])),
        ('general_user_continue_in_corps', True, Business.State.ACTIVE, ['C', 'CBEN', 'CCC', 'CUL'], 'general',
         [BASIC_USER],
         expected_lookup([FilingKey.ALTERATION,
                          FilingKey.AR_CORPS,
                          FilingKey.COA_CORPS,
                          FilingKey.COD_CORPS,
                          FilingKey.COO_CORPS,
                          FilingKey.REVIEW_IMPORTED_DATA,
                          FilingKey.TRANSITION,
                          FilingKey.TRANSPARENCY_REGISTER_ANNUAL,
                          FilingKey.TRANSPARENCY_REGISTER_CHANGE,
                          FilingKey.TRANSPARENCY_REGISTER_INITIAL])),
        ('general_user_llc', True, Business.State.ACTIVE, ['LLC'], 'general', [BASIC_USER], []),
        ('general_user_firms', True, Business.State.ACTIVE, ['SP', 'GP'], 'general', [BASIC_USER],
         expected_lookup([FilingKey.CHANGE_OF_REGISTRATION])),

        # historical business - staff user
        ('staff_historical_cp', True, Business.State.HISTORICAL, ['CP'], 'staff', [STAFF_ROLE],
         expected_lookup([FilingKey.COURT_ORDER,
                          FilingKey.PUT_BACK_ON,
                          FilingKey.REGISTRARS_NOTATION,
                          FilingKey.REGISTRARS_ORDER])),
        ('staff_historical_corps', True, Business.State.HISTORICAL, ['BC', 'BEN', 'CC', 'ULC'], 'staff', [STAFF_ROLE],
         expected_lookup([FilingKey.CORRCTN,
                          FilingKey.COURT_ORDER,
                          FilingKey.PUT_BACK_ON,
                          FilingKey.REGISTRARS_NOTATION,
                          FilingKey.REGISTRARS_ORDER,
                          FilingKey.RESTRN_FULL_CORPS,
                          FilingKey.RESTRN_LTD_CORPS])),
        ('staff_historical_continue_in_corps', True, Business.State.HISTORICAL, ['C', 'CBEN', 'CCC', 'CUL'], 'staff',
         [STAFF_ROLE],
         expected_lookup([FilingKey.CORRCTN,
                          FilingKey.COURT_ORDER,
                          FilingKey.PUT_BACK_ON,
                          FilingKey.REGISTRARS_NOTATION,
                          FilingKey.REGISTRARS_ORDER,
                          FilingKey.RESTRN_FULL_CORPS,
                          FilingKey.RESTRN_LTD_CORPS])),
        ('staff_historical_llc', True, Business.State.HISTORICAL, ['LLC'], 'staff', [STAFF_ROLE], []),
        ('staff_historical_firms', True, Business.State.HISTORICAL, ['SP', 'GP'], 'staff', [STAFF_ROLE],
         expected_lookup([FilingKey.COURT_ORDER,
                          FilingKey.PUT_BACK_ON,
                          FilingKey.REGISTRARS_NOTATION,
                          FilingKey.REGISTRARS_ORDER])),

        # historical business - general user
        ('general_user_historical_cp', True, Business.State.HISTORICAL, ['CP'], 'general', [BASIC_USER], []),
        ('general_user_historical_corps', True, Business.State.HISTORICAL, ['BC', 'BEN', 'CC', 'ULC'], 'general',
         [BASIC_USER], []),
        ('general_user_historical_continue_in_corps', True, Business.State.HISTORICAL, ['C', 'CBEN', 'CCC', 'CUL'],
         'general', [BASIC_USER], []),
        ('general_user_historical_llc', True, Business.State.HISTORICAL, ['LLC'], 'general', [BASIC_USER], []),
        ('general_user_historical_firms', True, Business.State.HISTORICAL, ['SP', 'GP'], 'general', [BASIC_USER], []),
    ]
)
def test_get_allowed_filings_blocker_not_in_good_standing(monkeypatch, app, session, jwt, test_name, business_exists, state,
                                                          legal_types, username, roles, expected):
    """Assert that get allowed returns valid filings when business is not in good standing."""
    with jwt_request_context(app, jwt, roles=roles, username=username):
        monkeypatch.setattr(
            'legal_api.services.flags.value',
            lambda flag, _user, _account_id: "changeOfLiquidators.appointLiquidator,changeOfLiquidators.ceaseLiquidator,changeOfLiquidators.changeAddressLiquidator,changeOfLiquidators.intentToLiquidate,changeOfLiquidators.liquidationReport,changeOfReceivers.amendReceiver,changeOfReceivers.appointReceiver,changeOfReceivers.ceaseReceiver,changeOfReceivers.changeAddressReceiver,dissolution.delay,transition"
            if flag == 'enabled-specific-filings' else ['reviewImportedData'] if flag == 'enable-new-feature' else {}
        )
        monkeypatch.setattr(
            'business_model.models.User.get_or_create_user_by_jwt',
            lambda _: None
        )

        for legal_type in legal_types:
            business = None
            identifier = (f'BC{random.SystemRandom().getrandbits(0x58)}')[:9]
            business = factory_business(identifier=identifier,
                                        entity_type=legal_type,
                                        state=state)
            with patch.object(type(business), 'good_standing', new_callable=PropertyMock) as mock_good_standing:
                mock_good_standing.return_value = False
                filing_types = get_allowed_filings(business, state, legal_type, jwt)
                assert filing_types == expected


@pytest.mark.parametrize(
    'test_name,state,legal_types,username,roles,filing_statuses,expected',
    [
        # active business - staff user
        ('staff_active_cp', Business.State.ACTIVE, ['CP'], 'staff', [STAFF_ROLE], BLOCKER_FILING_STATUSES,
         expected_lookup([FilingKey.ADMN_FRZE,
                          FilingKey.COURT_ORDER,
                          FilingKey.REGISTRARS_NOTATION,
                          FilingKey.REGISTRARS_ORDER])),
        ('staff_active_corps', Business.State.ACTIVE, ['BC', 'BEN', 'CC', 'ULC'], 'staff', [STAFF_ROLE],
         BLOCKER_FILING_STATUSES,
         expected_lookup([FilingKey.ADMN_FRZE,
                          FilingKey.COURT_ORDER,
                          FilingKey.PUT_BACK_OFF,
                          FilingKey.REGISTRARS_NOTATION,
                          FilingKey.REGISTRARS_ORDER])),
        ('staff_active_continue_in_corps', Business.State.ACTIVE, ['C', 'CBEN', 'CCC', 'CUL'], 'staff', [STAFF_ROLE],
         BLOCKER_FILING_STATUSES,
         expected_lookup_continue_in_corps([FilingKey.ADMN_FRZE,
                                            FilingKey.COURT_ORDER,
                                            FilingKey.PUT_BACK_OFF,
                                            FilingKey.REGISTRARS_NOTATION,
                                            FilingKey.REGISTRARS_ORDER])),
        ('staff_active_llc', Business.State.ACTIVE, ['LLC'], 'staff', [STAFF_ROLE], BLOCKER_FILING_STATUSES, []),
        ('staff_active_firms', Business.State.ACTIVE, ['SP', 'GP'], 'staff', [STAFF_ROLE], BLOCKER_FILING_STATUSES,
         expected_lookup([FilingKey.ADMN_FRZE,
                          FilingKey.CONV_FIRMS,
                          FilingKey.COURT_ORDER,
                          FilingKey.REGISTRARS_NOTATION,
                          FilingKey.REGISTRARS_ORDER])),

        # active business - general user
        ('general_user_cp', Business.State.ACTIVE, ['CP'], 'general', [BASIC_USER], BLOCKER_FILING_STATUSES, []),
        ('general_user_corps', Business.State.ACTIVE, ['BC', 'BEN', 'CC', 'ULC'], 'general', [BASIC_USER],
         BLOCKER_FILING_STATUSES, expected_lookup([FilingKey.TRANSPARENCY_REGISTER_ANNUAL,
                                                   FilingKey.TRANSPARENCY_REGISTER_CHANGE,
                                                   FilingKey.TRANSPARENCY_REGISTER_INITIAL])),
        ('general_user_continue_in_corps', Business.State.ACTIVE, ['C', 'CBEN', 'CCC', 'CUL'], 'general', [BASIC_USER],
         BLOCKER_FILING_STATUSES,
         expected_lookup_continue_in_corps([FilingKey.TRANSPARENCY_REGISTER_ANNUAL,
                                            FilingKey.TRANSPARENCY_REGISTER_CHANGE,
                                            FilingKey.TRANSPARENCY_REGISTER_INITIAL])),
        ('general_user_llc', Business.State.ACTIVE, ['LLC'], 'general', [BASIC_USER], BLOCKER_FILING_STATUSES, []),
        ('general_user_firms', Business.State.ACTIVE, ['SP', 'GP'], 'general', [BASIC_USER], BLOCKER_FILING_STATUSES,
         []),

        # historical business - staff user
        ('staff_historical_cp', Business.State.HISTORICAL, ['CP'], 'staff', [STAFF_ROLE], BLOCKER_FILING_STATUSES,
         expected_lookup([FilingKey.COURT_ORDER,
                          FilingKey.PUT_BACK_ON,
                          FilingKey.REGISTRARS_NOTATION,
                          FilingKey.REGISTRARS_ORDER])),
        ('staff_historical_corps', Business.State.HISTORICAL, ['BC', 'BEN', 'CC', 'ULC'], 'staff', [STAFF_ROLE],
         BLOCKER_FILING_STATUSES,
         expected_lookup([FilingKey.COURT_ORDER,
                          FilingKey.PUT_BACK_ON,
                          FilingKey.REGISTRARS_NOTATION,
                          FilingKey.REGISTRARS_ORDER,
                          FilingKey.RESTRN_FULL_CORPS,
                          FilingKey.RESTRN_LTD_CORPS])),
        ('staff_historical_continue_in_corps', Business.State.HISTORICAL, ['C', 'CBEN', 'CCC', 'CUL'], 'staff',
         [STAFF_ROLE],
         BLOCKER_FILING_STATUSES,
         expected_lookup([FilingKey.COURT_ORDER,
                          FilingKey.PUT_BACK_ON,
                          FilingKey.REGISTRARS_NOTATION,
                          FilingKey.REGISTRARS_ORDER,
                          FilingKey.RESTRN_FULL_CORPS,
                          FilingKey.RESTRN_LTD_CORPS])),
        ('staff_historical_llc', Business.State.HISTORICAL, ['LLC'], 'staff', [STAFF_ROLE],
         BLOCKER_FILING_STATUSES, []),
        ('staff_historical_firms', Business.State.HISTORICAL, ['SP', 'GP'], 'staff', [STAFF_ROLE],
         BLOCKER_FILING_STATUSES,
         expected_lookup([FilingKey.COURT_ORDER,
                          FilingKey.PUT_BACK_ON,
                          FilingKey.REGISTRARS_NOTATION,
                          FilingKey.REGISTRARS_ORDER])),

        # historical business - general user
        ('general_user_historical_cp', Business.State.HISTORICAL, ['CP'], 'general', [BASIC_USER],
         BLOCKER_FILING_STATUSES, []),
        ('general_user_historical_corps', Business.State.HISTORICAL, ['BC', 'BEN', 'CC', 'ULC'], 'general',
         [BASIC_USER], BLOCKER_FILING_STATUSES, []),
        ('general_user_historical_continue_in_corps', Business.State.HISTORICAL, ['C', 'CBEN', 'CCC', 'CUL'], 'general',
         [BASIC_USER], BLOCKER_FILING_STATUSES, []),
        ('general_user_historical_llc', Business.State.HISTORICAL, ['LLC'], 'general', [BASIC_USER],
         BLOCKER_FILING_STATUSES, []),
        ('general_user_historical_firms', Business.State.HISTORICAL, ['SP', 'GP'], 'general', [BASIC_USER],
         BLOCKER_FILING_STATUSES, []),
    ]
)
def test_allowed_filings_blocker_filing_incomplete(monkeypatch, app, session, jwt, test_name, state, legal_types,
                                                   username, roles, filing_statuses, expected):
    """Assert that get allowed returns valid filings when business has blocker filings.

       A blocker filing in this instance is any filing that has a status of DRAFT, PENDING, PENDING CORRECTION,
       ERROR or PAID.
    """
    with jwt_request_context(app, jwt, roles=roles, username=username):
        monkeypatch.setattr(
            'legal_api.services.flags.value',
            lambda flag, _user, _account_id: "changeOfLiquidators.appointLiquidator,changeOfLiquidators.ceaseLiquidator,changeOfLiquidators.changeAddressLiquidator,changeOfLiquidators.intentToLiquidate,changeOfLiquidators.liquidationReport,changeOfReceivers.amendReceiver,changeOfReceivers.appointReceiver,changeOfReceivers.ceaseReceiver,changeOfReceivers.changeAddressReceiver,dissolution.delay,transition"
            if flag == 'enabled-specific-filings' else {}
        )
        monkeypatch.setattr(
            'business_model.models.User.get_or_create_user_by_jwt',
            lambda _: None
        )

        for legal_type in legal_types:
            for filing_status in filing_statuses:
                business = create_business(legal_type, state)
                create_incomplete_filing(business=business,
                                         filing_name='unknownFiling',
                                         filing_status=filing_status)
                filing_types = get_allowed_filings(business, state, legal_type, jwt)
                assert filing_types == expected


@pytest.mark.parametrize(
    'test_name,state,legal_types,username,roles,filing_types,filing_statuses,expected',
    [
        # active business - staff user
        ('staff_active_cp', Business.State.ACTIVE, ['CP'], 'staff', [STAFF_ROLE],
         BLOCKER_FILING_TYPES, BLOCKER_FILING_STATUSES_AND_ADDITIONAL,
         expected_lookup([FilingKey.ADMN_FRZE,
                          FilingKey.COURT_ORDER,
                          FilingKey.REGISTRARS_NOTATION,
                          FilingKey.REGISTRARS_ORDER])),
        ('staff_active_corps', Business.State.ACTIVE, ['BC', 'BEN', 'CC', 'ULC'], 'staff', [STAFF_ROLE],
         BLOCKER_FILING_TYPES, BLOCKER_FILING_STATUSES_AND_ADDITIONAL,
         expected_lookup([FilingKey.ADMN_FRZE,
                          FilingKey.COURT_ORDER,
                          FilingKey.PUT_BACK_OFF,
                          FilingKey.REGISTRARS_NOTATION,
                          FilingKey.REGISTRARS_ORDER])),
        ('staff_active_continue_in_corps', Business.State.ACTIVE, ['C', 'CBEN', 'CCC', 'CUL'], 'staff', [STAFF_ROLE],
         BLOCKER_FILING_TYPES, BLOCKER_FILING_STATUSES_AND_ADDITIONAL,
         expected_lookup_continue_in_corps([FilingKey.ADMN_FRZE,
                                            FilingKey.COURT_ORDER,
                                            FilingKey.PUT_BACK_OFF,
                                            FilingKey.REGISTRARS_NOTATION,
                                            FilingKey.REGISTRARS_ORDER])),
        ('staff_active_llc', Business.State.ACTIVE, ['LLC'], 'staff', [STAFF_ROLE],
         BLOCKER_FILING_TYPES, BLOCKER_FILING_STATUSES_AND_ADDITIONAL, []),
        ('staff_active_firms', Business.State.ACTIVE, ['SP', 'GP'], 'staff', [STAFF_ROLE],
         BLOCKER_FILING_TYPES, BLOCKER_FILING_STATUSES_AND_ADDITIONAL,
         expected_lookup([FilingKey.ADMN_FRZE,
                          FilingKey.CONV_FIRMS,
                          FilingKey.COURT_ORDER,
                          FilingKey.REGISTRARS_NOTATION,
                          FilingKey.REGISTRARS_ORDER])),

        # active business - general user
        ('general_user_cp', Business.State.ACTIVE, ['CP'], 'general', [BASIC_USER],
         BLOCKER_FILING_TYPES, BLOCKER_FILING_STATUSES_AND_ADDITIONAL, []),
        ('general_user_corps', Business.State.ACTIVE, ['BC', 'BEN', 'CC', 'ULC'], 'general', [BASIC_USER],
         BLOCKER_FILING_TYPES, BLOCKER_FILING_STATUSES_AND_ADDITIONAL,
         expected_lookup([FilingKey.TRANSPARENCY_REGISTER_ANNUAL,
                          FilingKey.TRANSPARENCY_REGISTER_CHANGE,
                          FilingKey.TRANSPARENCY_REGISTER_INITIAL])),
        ('general_user_continu_in_corps', Business.State.ACTIVE, ['C', 'CBEN', 'CCC', 'CUL'], 'general', [BASIC_USER],
         BLOCKER_FILING_TYPES, BLOCKER_FILING_STATUSES_AND_ADDITIONAL,
         expected_lookup_continue_in_corps([FilingKey.TRANSPARENCY_REGISTER_ANNUAL,
                                            FilingKey.TRANSPARENCY_REGISTER_CHANGE,
                                            FilingKey.TRANSPARENCY_REGISTER_INITIAL])),
        ('general_user_llc', Business.State.ACTIVE, ['LLC'], 'general', [BASIC_USER], BLOCKER_FILING_TYPES,
         BLOCKER_FILING_STATUSES_AND_ADDITIONAL, []),
        ('general_user_firms', Business.State.ACTIVE, ['SP', 'GP'], 'general', [BASIC_USER], BLOCKER_FILING_TYPES,
         BLOCKER_FILING_STATUSES_AND_ADDITIONAL, []),

        # historical business - staff user
        ('staff_historical_cp', Business.State.HISTORICAL, ['CP'], 'staff', [STAFF_ROLE],
         BLOCKER_FILING_TYPES, BLOCKER_FILING_STATUSES_AND_ADDITIONAL,
         expected_lookup([FilingKey.COURT_ORDER,
                          FilingKey.PUT_BACK_ON,
                          FilingKey.REGISTRARS_NOTATION,
                          FilingKey.REGISTRARS_ORDER])),
        ('staff_historical_corps', Business.State.HISTORICAL, ['BC', 'BEN', 'CC', 'ULC'], 'staff', [STAFF_ROLE],
         BLOCKER_FILING_TYPES, BLOCKER_FILING_STATUSES_AND_ADDITIONAL,
         expected_lookup([FilingKey.COURT_ORDER,
                          FilingKey.PUT_BACK_ON,
                          FilingKey.REGISTRARS_NOTATION,
                          FilingKey.REGISTRARS_ORDER,
                          FilingKey.RESTRN_FULL_CORPS,
                          FilingKey.RESTRN_LTD_CORPS])),
        ('staff_historical_continue_in_corps', Business.State.HISTORICAL, ['C', 'CBEN', 'CCC', 'CUL'], 'staff',
         [STAFF_ROLE], BLOCKER_FILING_TYPES, BLOCKER_FILING_STATUSES_AND_ADDITIONAL,
         expected_lookup([FilingKey.COURT_ORDER,
                          FilingKey.PUT_BACK_ON,
                          FilingKey.REGISTRARS_NOTATION,
                          FilingKey.REGISTRARS_ORDER,
                          FilingKey.RESTRN_FULL_CORPS,
                          FilingKey.RESTRN_LTD_CORPS])),
        ('staff_historical_llc', Business.State.HISTORICAL, ['LLC'], 'staff', [STAFF_ROLE],
         BLOCKER_FILING_TYPES, BLOCKER_FILING_STATUSES_AND_ADDITIONAL, []),
        ('staff_historical_firms', Business.State.HISTORICAL, ['SP', 'GP'], 'staff', [STAFF_ROLE],
         BLOCKER_FILING_TYPES, BLOCKER_FILING_STATUSES_AND_ADDITIONAL,
         expected_lookup([FilingKey.COURT_ORDER,
                          FilingKey.PUT_BACK_ON,
                          FilingKey.REGISTRARS_NOTATION,
                          FilingKey.REGISTRARS_ORDER])),

        # historical business - general user
        ('general_user_historical_cp', Business.State.HISTORICAL, ['CP'], 'general', [BASIC_USER],
         BLOCKER_FILING_TYPES, BLOCKER_FILING_STATUSES_AND_ADDITIONAL, []),
        ('general_user_historical_corps', Business.State.HISTORICAL, ['BC', 'BEN', 'CC', 'ULC'], 'general',
         [BASIC_USER], BLOCKER_FILING_TYPES, BLOCKER_FILING_STATUSES_AND_ADDITIONAL, []),
        ('general_user_historical_continue_in__corps', Business.State.HISTORICAL, ['C', 'CBEN', 'CCC', 'CUL'],
         'general', [BASIC_USER], BLOCKER_FILING_TYPES, BLOCKER_FILING_STATUSES_AND_ADDITIONAL, []),
        ('general_user_historical_llc', Business.State.HISTORICAL, ['LLC'], 'general', [BASIC_USER],
         BLOCKER_FILING_TYPES, BLOCKER_FILING_STATUSES_AND_ADDITIONAL, []),
        ('general_user_historical_firms', Business.State.HISTORICAL, ['SP', 'GP'], 'general', [BASIC_USER],
         BLOCKER_FILING_TYPES, BLOCKER_FILING_STATUSES_AND_ADDITIONAL, []),
    ]
)
def test_allowed_filings_blocker_filing_specific_incomplete(monkeypatch, app, session, jwt, test_name, state,
                                                            legal_types, username, roles, filing_types, filing_statuses,
                                                            expected):
    """Assert that get allowed returns valid filings when business has blocker filings.

       A blocker filing in this instance is any filing incomplete filing where filing type is an alteration or a
       correction.  Note that this should also test unexpected incomplete status values.
    """
    with jwt_request_context(app, jwt, roles=roles, username=username):
        monkeypatch.setattr(
            'legal_api.services.flags.value',
            lambda flag, _user, _account_id: "changeOfLiquidators.appointLiquidator,changeOfLiquidators.ceaseLiquidator,changeOfLiquidators.changeAddressLiquidator,changeOfLiquidators.intentToLiquidate,changeOfLiquidators.liquidationReport,changeOfReceivers.amendReceiver,changeOfReceivers.appointReceiver,changeOfReceivers.ceaseReceiver,changeOfReceivers.changeAddressReceiver,dissolution.delay,transition"
            if flag == 'enabled-specific-filings' else {}
        )
        monkeypatch.setattr(
            'business_model.models.User.get_or_create_user_by_jwt',
            lambda _: None
        )

        for legal_type in legal_types:
            for filing_status in filing_statuses:
                for filing_type in filing_types:
                    business = create_business(legal_type, state)
                    filing_dict = FILING_DATA.get(filing_type, None)
                    create_incomplete_filing(business=business,
                                             filing_name=filing_type,
                                             filing_status=filing_status,
                                             filing_dict=filing_dict,
                                             filing_type=filing_type)
                    allowed_filing_types = get_allowed_filings(business, state, legal_type, jwt)
                    expected_filings = expected
                    if filing_type == 'correction':
                        expected_filings = [f for f in expected if f.get('name') != 'courtOrder']
                    assert allowed_filing_types == expected_filings


@pytest.mark.parametrize(
    'test_name,state,legal_types,username,roles,filing_types,filing_statuses,is_fed,expected',
    [
        # active business - staff user
        ('staff_active_corps', Business.State.ACTIVE, ['BC', 'BEN', 'CC', 'ULC'], 'staff', [STAFF_ROLE],
         ['dissolution.voluntary', 'dissolution.administrative'], BLOCKER_DISSOLUTION_STATUSES_FOR_AMALG, True,
         expected_lookup([FilingKey.ADMN_FRZE,
                          FilingKey.COURT_ORDER,
                          FilingKey.PUT_BACK_OFF,
                          FilingKey.REGISTRARS_NOTATION,
                          FilingKey.REGISTRARS_ORDER])),
        ('staff_active_continue_in_corps', Business.State.ACTIVE, ['C', 'CBEN', 'CCC', 'CUL'], 'staff', [STAFF_ROLE],
         ['dissolution.voluntary', 'dissolution.administrative'], BLOCKER_DISSOLUTION_STATUSES_FOR_AMALG, True,
         expected_lookup([FilingKey.ADMN_FRZE,
                          FilingKey.COURT_ORDER,
                          FilingKey.PUT_BACK_OFF,
                          FilingKey.REGISTRARS_NOTATION,
                          FilingKey.REGISTRARS_ORDER])),

        # active business - general user
        ('general_user_corps', Business.State.ACTIVE, ['BC', 'BEN', 'CC', 'ULC'], 'general', [BASIC_USER],
         ['dissolution.voluntary', 'dissolution.administrative'], BLOCKER_DISSOLUTION_STATUSES_FOR_AMALG, True,
         expected_lookup([FilingKey.TRANSPARENCY_REGISTER_ANNUAL,
                          FilingKey.TRANSPARENCY_REGISTER_CHANGE,
                          FilingKey.TRANSPARENCY_REGISTER_INITIAL])),
        ('general_usere_continue_in_corps', Business.State.ACTIVE, ['C', 'CBEN', 'CCC', 'CUL'], 'general', [BASIC_USER],
         ['dissolution.voluntary', 'dissolution.administrative'], BLOCKER_DISSOLUTION_STATUSES_FOR_AMALG, True,
         expected_lookup([FilingKey.TRANSPARENCY_REGISTER_ANNUAL,
                          FilingKey.TRANSPARENCY_REGISTER_CHANGE,
                          FilingKey.TRANSPARENCY_REGISTER_INITIAL])),
    ]
)
def test_allowed_filings_blocker_filing_amalgamations(monkeypatch, app, session, jwt, test_name, state,
                                                      legal_types, username, roles, filing_types, filing_statuses,
                                                      is_fed, expected):
    """Assert that get allowed returns valid filings when amalgamating business has blocker filings.

       A blocker filing in this instance is a pending future effective dissolution filing.
    """
    with jwt_request_context(app, jwt, roles=roles, username=username):
        monkeypatch.setattr(
            'legal_api.services.flags.value',
            lambda flag, _user, _account_id: "changeOfLiquidators.appointLiquidator,changeOfLiquidators.ceaseLiquidator,changeOfLiquidators.changeAddressLiquidator,changeOfLiquidators.intentToLiquidate,changeOfLiquidators.liquidationReport,changeOfReceivers.amendReceiver,changeOfReceivers.appointReceiver,changeOfReceivers.ceaseReceiver,changeOfReceivers.changeAddressReceiver,dissolution.delay,transition"
            if flag == 'enabled-specific-filings' else {}
        )
        monkeypatch.setattr(
            'business_model.models.User.get_or_create_user_by_jwt',
            lambda _: None
        )

        for legal_type in legal_types:
            for filing_status in filing_statuses:
                for filing in filing_types:
                    filing_type, filing_sub_type = filing.split('.')
                    business = create_business(legal_type, state)
                    filing_dict = FILING_DATA.get(filing_type, None)
                    create_incomplete_filing(business=business,
                                             filing_name=filing_type,
                                             filing_status=filing_status,
                                             filing_dict=filing_dict,
                                             filing_type=filing_type,
                                             filing_sub_type=filing_sub_type,
                                             is_future_effective=is_fed)
                    allowed_filing_types = get_allowed_filings(business, state, legal_type, jwt)

                    current_expected = expected.copy()
                    if username == 'staff' and filing_status == Filing.Status.PAID.value:
                        notice_of_withdrawal = expected_lookup([FilingKey.NOTICE_OF_WITHDRAWAL])[0]
                        if notice_of_withdrawal not in current_expected:
                            current_expected.append(notice_of_withdrawal)
                    assert allowed_filing_types == current_expected


@pytest.mark.parametrize(
    'test_name,state,legal_types,username,roles,expected',
    [
        # active business - staff user
        ('staff_active_cp', Business.State.ACTIVE, ['CP'], 'staff', [STAFF_ROLE],
         expected_lookup([FilingKey.ADMN_FRZE,
                          FilingKey.AMALGAMATION_REGULAR_CP,
                          FilingKey.AR_CP,
                          FilingKey.COA_CP,
                          FilingKey.COD_CP,
                          FilingKey.COO_CORPS,
                          FilingKey.CORRCTN,
                          FilingKey.COURT_ORDER,
                          FilingKey.VOL_DISS,
                          FilingKey.ADM_DISS,
                          FilingKey.REGISTRARS_NOTATION,
                          FilingKey.REGISTRARS_ORDER,
                          FilingKey.SPECIAL_RESOLUTION])),
        ('staff_active_corps', Business.State.ACTIVE, ['BC', 'BEN', 'CC', 'ULC'], 'staff', [STAFF_ROLE],
         expected_lookup([FilingKey.ADMN_FRZE,
                          FilingKey.AGM_EXTENSION,
                          FilingKey.AGM_LOCATION_CHANGE,
                          FilingKey.ALTERATION,
                          FilingKey.AMALGAMATION_REGULAR,
                          FilingKey.AMALGAMATION_VERTICAL,
                          FilingKey.AMALGAMATION_HORIZONTAL,
                          FilingKey.AR_CORPS,
                          FilingKey.COA_CORPS,
                          FilingKey.COD_CORPS,
                          FilingKey.CHANGE_OF_LIQUIDATORS_APPOINT,
                          FilingKey.CHANGE_OF_LIQUIDATORS_INTENT,
                          FilingKey.COO_CORPS,
                          FilingKey.CHANGE_OF_RECEIVERS_AMEND,
                          FilingKey.CHANGE_OF_RECEIVERS_APPOINT,
                          FilingKey.CHANGE_OF_RECEIVERS_CEASE,
                          FilingKey.CHANGE_OF_RECEIVERS_ADDRESS,
                          FilingKey.CONSENT_AMALGAMATION_OUT,
                          FilingKey.CONSENT_CONTINUATION_OUT,
                          FilingKey.CORRCTN,
                          FilingKey.COURT_ORDER,
                          FilingKey.VOL_DISS,
                          FilingKey.ADM_DISS,
                          FilingKey.PUT_BACK_OFF,
                          FilingKey.REGISTRARS_NOTATION,
                          FilingKey.REGISTRARS_ORDER,
                          FilingKey.REVIEW_IMPORTED_DATA,
                          FilingKey.TRANSITION])),
        ('staff_active_continue_in_corps', Business.State.ACTIVE, ['C', 'CBEN', 'CCC', 'CUL'], 'staff', [STAFF_ROLE],
         expected_lookup_continue_in_corps([FilingKey.ADMN_FRZE,
                                            FilingKey.AGM_EXTENSION,
                                            FilingKey.AGM_LOCATION_CHANGE,
                                            FilingKey.ALTERATION,
                                            FilingKey.AMALGAMATION_REGULAR,
                                            FilingKey.AMALGAMATION_VERTICAL,
                                            FilingKey.AMALGAMATION_HORIZONTAL,
                                            FilingKey.AR_CORPS,
                                            FilingKey.COA_CORPS,
                                            FilingKey.COD_CORPS,
                                            FilingKey.CHANGE_OF_LIQUIDATORS_APPOINT,
                                            FilingKey.CHANGE_OF_LIQUIDATORS_INTENT,
                                            FilingKey.COO_CORPS,
                                            FilingKey.CHANGE_OF_RECEIVERS_AMEND,
                                            FilingKey.CHANGE_OF_RECEIVERS_APPOINT,
                                            FilingKey.CHANGE_OF_RECEIVERS_CEASE,
                                            FilingKey.CHANGE_OF_RECEIVERS_ADDRESS,
                                            FilingKey.CONSENT_AMALGAMATION_OUT,
                                            FilingKey.CONSENT_CONTINUATION_OUT,
                                            FilingKey.CORRCTN,
                                            FilingKey.COURT_ORDER,
                                            FilingKey.VOL_DISS,
                                            FilingKey.ADM_DISS,
                                            FilingKey.PUT_BACK_OFF,
                                            FilingKey.REGISTRARS_NOTATION,
                                            FilingKey.REGISTRARS_ORDER,
                                            FilingKey.REVIEW_IMPORTED_DATA,
                                            FilingKey.TRANSITION])),
        ('staff_active_llc', Business.State.ACTIVE, ['LLC'], 'staff', [STAFF_ROLE], []),
        ('staff_active_firms', Business.State.ACTIVE, ['SP', 'GP'], 'staff', [STAFF_ROLE],
         expected_lookup([FilingKey.ADMN_FRZE,
                          FilingKey.CONV_FIRMS,
                          FilingKey.COURT_ORDER,
                          FilingKey.REGISTRARS_NOTATION,
                          FilingKey.REGISTRARS_ORDER])),

        # active business - general user
        ('general_user_cp', Business.State.ACTIVE, ['CP'], 'general', [BASIC_USER],
         expected_lookup([FilingKey.AR_CP,
                          FilingKey.COA_CP,
                          FilingKey.COD_CP,
                          FilingKey.COO_CORPS,
                          FilingKey.VOL_DISS,
                          FilingKey.SPECIAL_RESOLUTION])),
        ('general_user_corps', Business.State.ACTIVE, ['BC', 'BEN', 'CC', 'ULC'], 'general', [BASIC_USER],
         expected_lookup([FilingKey.AGM_EXTENSION,
                          FilingKey.AGM_LOCATION_CHANGE,
                          FilingKey.ALTERATION,
                          FilingKey.AMALGAMATION_REGULAR,
                          FilingKey.AMALGAMATION_VERTICAL,
                          FilingKey.AMALGAMATION_HORIZONTAL,
                          FilingKey.AR_CORPS,
                          FilingKey.COA_CORPS,
                          FilingKey.COD_CORPS,
                          FilingKey.COO_CORPS,
                          FilingKey.CONSENT_AMALGAMATION_OUT,
                          FilingKey.CONSENT_CONTINUATION_OUT,
                          FilingKey.VOL_DISS,
                          FilingKey.REVIEW_IMPORTED_DATA,
                          FilingKey.TRANSITION,
                          FilingKey.TRANSPARENCY_REGISTER_ANNUAL,
                          FilingKey.TRANSPARENCY_REGISTER_CHANGE,
                          FilingKey.TRANSPARENCY_REGISTER_INITIAL])),
        ('general_user_continue_in_corps', Business.State.ACTIVE, ['C', 'CBEN', 'CCC', 'CUL'], 'general', [BASIC_USER],
         expected_lookup_continue_in_corps([FilingKey.AGM_EXTENSION,
                                            FilingKey.AGM_LOCATION_CHANGE,
                                            FilingKey.ALTERATION,
                                            FilingKey.AMALGAMATION_REGULAR,
                                            FilingKey.AMALGAMATION_VERTICAL,
                                            FilingKey.AMALGAMATION_HORIZONTAL,
                                            FilingKey.AR_CORPS,
                                            FilingKey.COA_CORPS,
                                            FilingKey.COD_CORPS,
                                            FilingKey.COO_CORPS,
                                            FilingKey.CONSENT_AMALGAMATION_OUT,
                                            FilingKey.CONSENT_CONTINUATION_OUT,
                                            FilingKey.VOL_DISS,
                                            FilingKey.REVIEW_IMPORTED_DATA,
                                            FilingKey.TRANSITION,
                                            FilingKey.TRANSPARENCY_REGISTER_ANNUAL,
                                            FilingKey.TRANSPARENCY_REGISTER_CHANGE,
                                            FilingKey.TRANSPARENCY_REGISTER_INITIAL])),
        ('general_user_llc', Business.State.ACTIVE, ['LLC'], 'general', [BASIC_USER], []),
        ('general_user_firms', Business.State.ACTIVE, ['SP', 'GP'], 'general', [BASIC_USER], []),

        # historical business - staff user
        ('staff_historical_cp', Business.State.HISTORICAL, ['CP'], 'staff', [STAFF_ROLE],
         expected_lookup([FilingKey.COURT_ORDER,
                          FilingKey.PUT_BACK_ON,
                          FilingKey.REGISTRARS_NOTATION,
                          FilingKey.REGISTRARS_ORDER])),
        ('staff_historical_corps', Business.State.HISTORICAL, ['BC', 'BEN', 'CC', 'ULC'], 'staff', [STAFF_ROLE],
         expected_lookup([FilingKey.CORRCTN,
                          FilingKey.COURT_ORDER,
                          FilingKey.PUT_BACK_ON,
                          FilingKey.REGISTRARS_NOTATION,
                          FilingKey.REGISTRARS_ORDER,
                          FilingKey.RESTRN_FULL_CORPS,
                          FilingKey.RESTRN_LTD_CORPS])),
        ('staff_historical_continue_in_corps', Business.State.HISTORICAL, ['C', 'CBEN', 'CCC', 'CUL'], 'staff',
         [STAFF_ROLE],
         expected_lookup([FilingKey.CORRCTN,
                          FilingKey.COURT_ORDER,
                          FilingKey.PUT_BACK_ON,
                          FilingKey.REGISTRARS_NOTATION,
                          FilingKey.REGISTRARS_ORDER,
                          FilingKey.RESTRN_FULL_CORPS,
                          FilingKey.RESTRN_LTD_CORPS])),
        ('staff_historical_llc', Business.State.HISTORICAL, ['LLC'], 'staff', [STAFF_ROLE], []),
        ('staff_historical_firms', Business.State.HISTORICAL, ['SP', 'GP'], 'staff', [STAFF_ROLE],
         expected_lookup([FilingKey.COURT_ORDER,
                          FilingKey.PUT_BACK_ON,
                          FilingKey.REGISTRARS_NOTATION,
                          FilingKey.REGISTRARS_ORDER])),

        # historical business - general user
        ('general_user_historical_cp', Business.State.HISTORICAL, ['CP'], 'general', [BASIC_USER], []),
        ('general_user_historical_corps', Business.State.HISTORICAL, ['BC', 'BEN', 'CC', 'ULC'], 'general',
         [BASIC_USER], []),
        ('general_user_historical_continue_in_corps', Business.State.HISTORICAL, ['C', 'CBEN', 'CCC', 'CUL'], 'general',
         [BASIC_USER], []),
        ('general_user_historical_llc', Business.State.HISTORICAL, ['LLC'], 'general', [BASIC_USER], []),
        ('general_user_historical_firms', Business.State.HISTORICAL, ['SP', 'GP'], 'general', [BASIC_USER], []),
    ]
)
def test_allowed_filings_warnings(monkeypatch, app, session, jwt, test_name, state, legal_types, username, roles, expected):
    """Assert that get allowed returns valid filings when business has warnings."""
    with jwt_request_context(app, jwt, roles=roles, username=username):
        monkeypatch.setattr(
            'legal_api.services.flags.value',
            lambda flag, _user, _account_id: "changeOfLiquidators.appointLiquidator,changeOfLiquidators.ceaseLiquidator,changeOfLiquidators.changeAddressLiquidator,changeOfLiquidators.intentToLiquidate,changeOfLiquidators.liquidationReport,changeOfReceivers.amendReceiver,changeOfReceivers.appointReceiver,changeOfReceivers.ceaseReceiver,changeOfReceivers.changeAddressReceiver,dissolution.delay,transition"
            if flag == 'enabled-specific-filings' else ['reviewImportedData'] if flag == 'enable-new-feature' else {}
        )
        monkeypatch.setattr(
            'business_model.models.User.get_or_create_user_by_jwt',
            lambda _: None
        )
        for legal_type in legal_types:
            business = create_business(legal_type, state)
            if legal_type in ('SP', 'GP') and state == Business.State.ACTIVE:
                business.warnings = MISSING_BUSINESS_INFO_WARNINGS
            filing_types = get_allowed_filings(business, state, legal_type, jwt)
            assert filing_types == expected


@pytest.mark.parametrize('username, roles', [('staff', [STAFF_ROLE]), ('general', [BASIC_USER])])
def test_allowed_filings_corps_missing_info_warnings(monkeypatch, app, session, jwt, username, roles):
    """Assert corps with MISSING_REQUIRED_BUSINESS_INFO warnings can still file reviewImportedData but not correction."""
    with jwt_request_context(app, jwt, roles=roles, username=username):
        monkeypatch.setattr('legal_api.services.flags.value',
                            lambda flag, _user, _account_id: '' if flag == 'enabled-specific-filings'
                            else ['reviewImportedData'] if flag == 'enable-new-feature' else {})
        monkeypatch.setattr('business_model.models.User.get_or_create_user_by_jwt', lambda _: None)
        for legal_type in ['BC', 'BEN', 'CC', 'ULC', 'C', 'CBEN', 'CCC', 'CUL']:
            business = create_business(legal_type, Business.State.ACTIVE)
            business.warnings = [{**MISSING_BUSINESS_INFO_WARNINGS[0], 'code': 'NO_REGISTERED_OFFICE',
                                  'data': {'officeType': 'registeredOffice'}}]
            filing_names = [x['name'] for x in get_allowed_filings(business, Business.State.ACTIVE, legal_type, jwt)]
            assert 'reviewImportedData' in filing_names
            assert 'correction' not in filing_names
            assert 'dissolution' not in filing_names


@pytest.mark.parametrize(
    'test_name,state,legal_types,username,roles,state_filing_types,state_filing_sub_types,expected',
    [
        # active business - staff user
        ('staff_active_cp_unaffected', Business.State.ACTIVE, ['CP'], 'staff', [STAFF_ROLE],
         ['restoration', 'restoration', None, 'restoration'],
         ['limitedRestoration', 'limitedRestorationExtension', None, 'fullRestoration'],
         expected_lookup([FilingKey.ADMN_FRZE,
                          FilingKey.AMALGAMATION_REGULAR_CP,
                          FilingKey.AR_CP,
                          FilingKey.COA_CP,
                          FilingKey.COD_CP,
                          FilingKey.COO_CORPS,
                          FilingKey.CORRCTN,
                          FilingKey.COURT_ORDER,
                          FilingKey.VOL_DISS,
                          FilingKey.ADM_DISS,
                          FilingKey.REGISTRARS_NOTATION,
                          FilingKey.REGISTRARS_ORDER,
                          FilingKey.SPECIAL_RESOLUTION])),

        ('staff_active_corps_valid_state_filing_success', Business.State.ACTIVE, ['BC', 'BEN', 'CC', 'ULC'], 'staff',
         [STAFF_ROLE], ['restoration', 'restoration'], ['limitedRestoration', 'limitedRestorationExtension'],
         expected_lookup([FilingKey.ADMN_FRZE,
                          FilingKey.AGM_EXTENSION,
                          FilingKey.AGM_LOCATION_CHANGE,
                          FilingKey.ALTERATION,
                          FilingKey.AMALGAMATION_REGULAR,
                          FilingKey.AMALGAMATION_VERTICAL,
                          FilingKey.AMALGAMATION_HORIZONTAL,
                          FilingKey.AR_CORPS,
                          FilingKey.COA_CORPS,
                          FilingKey.COD_CORPS,
                          FilingKey.CHANGE_OF_LIQUIDATORS_APPOINT,
                          FilingKey.CHANGE_OF_LIQUIDATORS_INTENT,
                          FilingKey.COO_CORPS,
                          FilingKey.CHANGE_OF_RECEIVERS_AMEND,
                          FilingKey.CHANGE_OF_RECEIVERS_APPOINT,
                          FilingKey.CHANGE_OF_RECEIVERS_CEASE,
                          FilingKey.CHANGE_OF_RECEIVERS_ADDRESS,
                          FilingKey.CONSENT_AMALGAMATION_OUT,
                          FilingKey.CONSENT_CONTINUATION_OUT,
                          FilingKey.CORRCTN,
                          FilingKey.COURT_ORDER,
                          FilingKey.VOL_DISS,
                          FilingKey.ADM_DISS,
                          FilingKey.PUT_BACK_OFF,
                          FilingKey.REGISTRARS_NOTATION,
                          FilingKey.REGISTRARS_ORDER,
                          FilingKey.REVIEW_IMPORTED_DATA,
                          FilingKey.TRANSITION,
                          FilingKey.RESTRN_LTD_EXT_CORPS,
                          FilingKey.RESTRN_LTD_TO_FULL_CORPS])),
        ('staff_active_continue_in_corps_valid_state_filing_success', Business.State.ACTIVE,
         ['C', 'CBEN', 'CCC', 'CUL'], 'staff', [STAFF_ROLE],
         ['restoration', 'restoration'], ['limitedRestoration', 'limitedRestorationExtension'],
         expected_lookup_continue_in_corps([FilingKey.ADMN_FRZE,
                                            FilingKey.AGM_EXTENSION,
                                            FilingKey.AGM_LOCATION_CHANGE,
                                            FilingKey.ALTERATION,
                                            FilingKey.AMALGAMATION_REGULAR,
                                            FilingKey.AMALGAMATION_VERTICAL,
                                            FilingKey.AMALGAMATION_HORIZONTAL,
                                            FilingKey.AR_CORPS,
                                            FilingKey.COA_CORPS,
                                            FilingKey.COD_CORPS,
                                            FilingKey.CHANGE_OF_LIQUIDATORS_APPOINT,
                                            FilingKey.CHANGE_OF_LIQUIDATORS_INTENT,
                                            FilingKey.COO_CORPS,
                                            FilingKey.CHANGE_OF_RECEIVERS_AMEND,
                                            FilingKey.CHANGE_OF_RECEIVERS_APPOINT,
                                            FilingKey.CHANGE_OF_RECEIVERS_CEASE,
                                            FilingKey.CHANGE_OF_RECEIVERS_ADDRESS,
                                            FilingKey.CONSENT_AMALGAMATION_OUT,
                                            FilingKey.CONSENT_CONTINUATION_OUT,
                                            FilingKey.CORRCTN,
                                            FilingKey.COURT_ORDER,
                                            FilingKey.VOL_DISS,
                                            FilingKey.ADM_DISS,
                                            FilingKey.PUT_BACK_OFF,
                                            FilingKey.REGISTRARS_NOTATION,
                                            FilingKey.REGISTRARS_ORDER,
                                            FilingKey.REVIEW_IMPORTED_DATA,
                                            FilingKey.TRANSITION,
                                            FilingKey.RESTRN_LTD_EXT_CORPS,
                                            FilingKey.RESTRN_LTD_TO_FULL_CORPS])),
        ('staff_active_corps_valid_state_filing_fail', Business.State.ACTIVE, ['BC', 'BEN', 'CC', 'ULC'], 'staff',
         [STAFF_ROLE], [None, 'restoration'], [None, 'fullRestoration'],
         expected_lookup([FilingKey.ADMN_FRZE,
                          FilingKey.AGM_EXTENSION,
                          FilingKey.AGM_LOCATION_CHANGE,
                          FilingKey.ALTERATION,
                          FilingKey.AMALGAMATION_REGULAR,
                          FilingKey.AMALGAMATION_VERTICAL,
                          FilingKey.AMALGAMATION_HORIZONTAL,
                          FilingKey.AR_CORPS,
                          FilingKey.COA_CORPS,
                          FilingKey.COD_CORPS,
                          FilingKey.CHANGE_OF_LIQUIDATORS_APPOINT,
                          FilingKey.CHANGE_OF_LIQUIDATORS_INTENT,
                          FilingKey.COO_CORPS,
                          FilingKey.CHANGE_OF_RECEIVERS_AMEND,
                          FilingKey.CHANGE_OF_RECEIVERS_APPOINT,
                          FilingKey.CHANGE_OF_RECEIVERS_CEASE,
                          FilingKey.CHANGE_OF_RECEIVERS_ADDRESS,
                          FilingKey.CONSENT_AMALGAMATION_OUT,
                          FilingKey.CONSENT_CONTINUATION_OUT,
                          FilingKey.CORRCTN,
                          FilingKey.COURT_ORDER,
                          FilingKey.VOL_DISS,
                          FilingKey.ADM_DISS,
                          FilingKey.PUT_BACK_OFF,
                          FilingKey.REGISTRARS_NOTATION,
                          FilingKey.REGISTRARS_ORDER,
                          FilingKey.REVIEW_IMPORTED_DATA,
                          FilingKey.TRANSITION])),
        ('staff_active_continue_in_corps_valid_state_filing_fail', Business.State.ACTIVE, ['C', 'CBEN', 'CCC', 'CUL'],
         'staff', [STAFF_ROLE], [None, 'restoration'], [None, 'fullRestoration'],
         expected_lookup_continue_in_corps([FilingKey.ADMN_FRZE,
                                            FilingKey.AGM_EXTENSION,
                                            FilingKey.AGM_LOCATION_CHANGE,
                                            FilingKey.ALTERATION,
                                            FilingKey.AMALGAMATION_REGULAR,
                                            FilingKey.AMALGAMATION_VERTICAL,
                                            FilingKey.AMALGAMATION_HORIZONTAL,
                                            FilingKey.AR_CORPS,
                                            FilingKey.COA_CORPS,
                                            FilingKey.COD_CORPS,
                                            FilingKey.CHANGE_OF_LIQUIDATORS_APPOINT,
                                            FilingKey.CHANGE_OF_LIQUIDATORS_INTENT,
                                            FilingKey.COO_CORPS,
                                            FilingKey.CHANGE_OF_RECEIVERS_AMEND,
                                            FilingKey.CHANGE_OF_RECEIVERS_APPOINT,
                                            FilingKey.CHANGE_OF_RECEIVERS_CEASE,
                                            FilingKey.CHANGE_OF_RECEIVERS_ADDRESS,
                                            FilingKey.CONSENT_AMALGAMATION_OUT,
                                            FilingKey.CONSENT_CONTINUATION_OUT,
                                            FilingKey.CORRCTN,
                                            FilingKey.COURT_ORDER,
                                            FilingKey.VOL_DISS,
                                            FilingKey.ADM_DISS,
                                            FilingKey.PUT_BACK_OFF,
                                            FilingKey.REGISTRARS_NOTATION,
                                            FilingKey.REGISTRARS_ORDER,
                                            FilingKey.REVIEW_IMPORTED_DATA,
                                            FilingKey.TRANSITION])),
        ('staff_active_llc_valid_state_filing_success', Business.State.ACTIVE, ['LLC'], 'staff', [STAFF_ROLE],
         ['restoration', 'restoration'], ['limitedRestoration', 'limitedRestorationExtension'], []),
        ('staff_active_llc_valid_state_filing_fail', Business.State.ACTIVE, ['LLC'], 'staff', [STAFF_ROLE],
         [None, 'restoration'], [None, 'fullRestoration'], []),

        ('staff_active_firms_unaffected', Business.State.ACTIVE, ['SP', 'GP'], 'staff', [STAFF_ROLE],
         ['putBackOn', None], [None, None],
         expected_lookup([FilingKey.ADMN_FRZE,
                          FilingKey.CHANGE_OF_REGISTRATION,
                          FilingKey.CONV_FIRMS,
                          FilingKey.CORRCTN_FIRMS,
                          FilingKey.COURT_ORDER,
                          FilingKey.VOL_DISS_FIRMS,
                          FilingKey.ADM_DISS_FIRMS,
                          FilingKey.REGISTRARS_NOTATION,
                          FilingKey.REGISTRARS_ORDER])),

        # active business - general user
        ('general_user_cp_unaffected', Business.State.ACTIVE, ['CP'], 'general', [BASIC_USER],
         ['restoration', 'restoration', None, 'restoration'],
         ['limitedRestoration', 'limitedRestorationExtension', None, 'fullRestoration'],
         expected_lookup([FilingKey.AR_CP,
                          FilingKey.COA_CP,
                          FilingKey.COD_CP,
                          FilingKey.COO_CORPS,
                          FilingKey.VOL_DISS,
                          FilingKey.SPECIAL_RESOLUTION])),
        ('general_user_corps_unaffected', Business.State.ACTIVE, ['BC', 'BEN', 'CC', 'ULC'], 'general', [BASIC_USER],
         [None, 'restoration'],
         [None, 'fullRestoration'],
         expected_lookup([FilingKey.AGM_EXTENSION,
                          FilingKey.AGM_LOCATION_CHANGE,
                          FilingKey.ALTERATION,
                          FilingKey.AMALGAMATION_REGULAR,
                          FilingKey.AMALGAMATION_VERTICAL,
                          FilingKey.AMALGAMATION_HORIZONTAL,
                          FilingKey.AR_CORPS,
                          FilingKey.COA_CORPS,
                          FilingKey.COD_CORPS,
                          FilingKey.COO_CORPS,
                          FilingKey.CONSENT_AMALGAMATION_OUT,
                          FilingKey.CONSENT_CONTINUATION_OUT,
                          FilingKey.VOL_DISS,
                          FilingKey.REVIEW_IMPORTED_DATA,
                          FilingKey.TRANSITION,
                          FilingKey.TRANSPARENCY_REGISTER_ANNUAL,
                          FilingKey.TRANSPARENCY_REGISTER_CHANGE,
                          FilingKey.TRANSPARENCY_REGISTER_INITIAL])),
        ('general_user_corps_unaffected2', Business.State.ACTIVE, ['BC', 'BEN', 'CC', 'ULC'], 'general', [BASIC_USER],
         ['restoration', 'restoration'],
         ['limitedRestoration', 'limitedRestorationExtension'],
         expected_lookup([FilingKey.AGM_EXTENSION,
                          FilingKey.AGM_LOCATION_CHANGE,
                          FilingKey.ALTERATION,
                          FilingKey.AMALGAMATION_REGULAR,
                          FilingKey.AMALGAMATION_VERTICAL,
                          FilingKey.AMALGAMATION_HORIZONTAL,
                          FilingKey.AR_CORPS,
                          FilingKey.COA_CORPS,
                          FilingKey.COD_CORPS,
                          FilingKey.COO_CORPS,
                          FilingKey.CONSENT_AMALGAMATION_OUT,
                          FilingKey.CONSENT_CONTINUATION_OUT,
                          FilingKey.VOL_DISS,
                          FilingKey.REVIEW_IMPORTED_DATA,
                          FilingKey.TRANSITION,
                          FilingKey.TRANSPARENCY_REGISTER_ANNUAL,
                          FilingKey.TRANSPARENCY_REGISTER_CHANGE,
                          FilingKey.TRANSPARENCY_REGISTER_INITIAL])),
        ('general_user_continue_in_corps_unaffected', Business.State.ACTIVE, ['C', 'CBEN', 'CCC', 'CUL'], 'general',
         [BASIC_USER],
         [None, 'restoration'],
         [None, 'fullRestoration'],
         expected_lookup_continue_in_corps([FilingKey.AGM_EXTENSION,
                                            FilingKey.AGM_LOCATION_CHANGE,
                                            FilingKey.ALTERATION,
                                            FilingKey.AMALGAMATION_REGULAR,
                                            FilingKey.AMALGAMATION_VERTICAL,
                                            FilingKey.AMALGAMATION_HORIZONTAL,
                                            FilingKey.AR_CORPS,
                                            FilingKey.COA_CORPS,
                                            FilingKey.COD_CORPS,
                                            FilingKey.COO_CORPS,
                                            FilingKey.CONSENT_AMALGAMATION_OUT,
                                            FilingKey.CONSENT_CONTINUATION_OUT,
                                            FilingKey.VOL_DISS,
                                            FilingKey.REVIEW_IMPORTED_DATA,
                                            FilingKey.TRANSITION,
                                            FilingKey.TRANSPARENCY_REGISTER_ANNUAL,
                                            FilingKey.TRANSPARENCY_REGISTER_CHANGE,
                                            FilingKey.TRANSPARENCY_REGISTER_INITIAL])),
        ('general_user_continue_in_corps_unaffected2', Business.State.ACTIVE, ['C', 'CBEN', 'CCC', 'CUL'], 'general',
         [BASIC_USER],
         ['restoration', 'restoration'],
         ['limitedRestoration', 'limitedRestorationExtension'],
         expected_lookup_continue_in_corps([FilingKey.AGM_EXTENSION,
                                            FilingKey.AGM_LOCATION_CHANGE,
                                            FilingKey.ALTERATION,
                                            FilingKey.AMALGAMATION_REGULAR,
                                            FilingKey.AMALGAMATION_VERTICAL,
                                            FilingKey.AMALGAMATION_HORIZONTAL,
                                            FilingKey.AR_CORPS,
                                            FilingKey.COA_CORPS,
                                            FilingKey.COD_CORPS,
                                            FilingKey.COO_CORPS,
                                            FilingKey.CONSENT_AMALGAMATION_OUT,
                                            FilingKey.CONSENT_CONTINUATION_OUT,
                                            FilingKey.VOL_DISS,
                                            FilingKey.REVIEW_IMPORTED_DATA,
                                            FilingKey.TRANSITION,
                                            FilingKey.TRANSPARENCY_REGISTER_ANNUAL,
                                            FilingKey.TRANSPARENCY_REGISTER_CHANGE,
                                            FilingKey.TRANSPARENCY_REGISTER_INITIAL])),
        ('general_user_llc_unaffected', Business.State.ACTIVE, ['LLC'], 'general', [BASIC_USER],
         ['restoration', 'restoration', None, 'restoration'],
         ['limitedRestoration', 'limitedRestorationExtension', None, 'fullRestoration'], []),
        ('general_user_firms_unaffected', Business.State.ACTIVE, ['SP', 'GP'], 'general', [BASIC_USER],
         ['putBackOn', None], [None, None],
         expected_lookup([FilingKey.CHANGE_OF_REGISTRATION,
                          FilingKey.VOL_DISS_FIRMS])),

        # historical business - staff user
        ('staff_historical_cp_unaffected', Business.State.HISTORICAL, ['CP'], 'staff', [STAFF_ROLE],
         ['dissolution', None], [None, None],
         expected_lookup([FilingKey.COURT_ORDER,
                          FilingKey.PUT_BACK_ON,
                          FilingKey.REGISTRARS_NOTATION,
                          FilingKey.REGISTRARS_ORDER])),
        ('staff_historical_cp_invalid_state_filing_fail', Business.State.HISTORICAL, ['CP'], 'staff', [STAFF_ROLE],
         ['continuationIn'], [None],
         expected_lookup([FilingKey.COURT_ORDER,
                          FilingKey.PUT_BACK_ON,
                          FilingKey.REGISTRARS_NOTATION,
                          FilingKey.REGISTRARS_ORDER])),
        ('staff_historical_corps_unaffected', Business.State.HISTORICAL, ['BC', 'BEN', 'CC', 'ULC'], 'staff', [STAFF_ROLE],
         ['dissolution', None], [None, None],
         expected_lookup([FilingKey.CORRCTN,
                          FilingKey.COURT_ORDER,
                          FilingKey.PUT_BACK_ON,
                          FilingKey.REGISTRARS_NOTATION,
                          FilingKey.REGISTRARS_ORDER,
                          FilingKey.RESTRN_FULL_CORPS,
                          FilingKey.RESTRN_LTD_CORPS])),
        ('staff_historical_continue_in_corps_unaffected', Business.State.HISTORICAL, ['C', 'CBEN', 'CCC', 'CUL'],
         'staff', [STAFF_ROLE], ['dissolution', None], [None, None],
         expected_lookup([FilingKey.CORRCTN,
                          FilingKey.COURT_ORDER,
                          FilingKey.PUT_BACK_ON,
                          FilingKey.REGISTRARS_NOTATION,
                          FilingKey.REGISTRARS_ORDER,
                          FilingKey.RESTRN_FULL_CORPS,
                          FilingKey.RESTRN_LTD_CORPS])),
        ('staff_historical_corps_invalid_state_filing_fail', Business.State.HISTORICAL, ['BC', 'BEN', 'CC', 'ULC'],
         'staff', [STAFF_ROLE], ['amalgamationOut', 'continuationOut'], [None, None],
         expected_lookup([FilingKey.CORRCTN,
                          FilingKey.COURT_ORDER,
                          FilingKey.PUT_BACK_ON,
                          FilingKey.REGISTRARS_NOTATION,
                          FilingKey.REGISTRARS_ORDER])),
        ('staff_historical_continue_in_corps_invalid_state_filing_fail', Business.State.HISTORICAL,
         ['C', 'CBEN', 'CCC', 'CUL'], 'staff', [STAFF_ROLE], ['amalgamationOut', 'continuationOut'], [None, None],
         expected_lookup([FilingKey.CORRCTN,
                          FilingKey.COURT_ORDER,
                          FilingKey.PUT_BACK_ON,
                          FilingKey.REGISTRARS_NOTATION,
                          FilingKey.REGISTRARS_ORDER])),
        ('staff_historical_llc_unaffected', Business.State.HISTORICAL, ['LLC'], 'staff', [STAFF_ROLE],
         ['dissolution', None], [None, None], []),
        ('staff_historical_firms_unaffected', Business.State.HISTORICAL, ['SP', 'GP'], 'staff', [STAFF_ROLE],
         ['dissolution', None], [None, None],
         expected_lookup([FilingKey.COURT_ORDER,
                          FilingKey.PUT_BACK_ON,
                          FilingKey.REGISTRARS_NOTATION,
                          FilingKey.REGISTRARS_ORDER])),

        # historical business - general user
        ('general_user_historical_cp_unaffected', Business.State.HISTORICAL, ['CP'], 'general', [BASIC_USER],
         ['dissolution', None], [None, None, None], []),
        ('general_user_historical_corps_unaffected', Business.State.HISTORICAL, ['BC', 'BEN', 'CC', 'ULC'], 'general',
         [BASIC_USER], ['dissolution', 'continuationOut', None], [None, None, None, None], []),
        ('general_user_historical_continue_in_corps_unaffected', Business.State.HISTORICAL, ['C', 'CBEN', 'CCC', 'CUL'],
         'general', [BASIC_USER], ['dissolution', 'continuationOut', None],
         [None, None, None, None], []),
        ('general_user_historical_llc_unaffected', Business.State.HISTORICAL, ['LLC'], 'general', [BASIC_USER],
         ['dissolution', None], [None, None], []),
        ('general_user_historical_firms_unaffected', Business.State.HISTORICAL, ['SP', 'GP'], 'general', [BASIC_USER],
         ['dissolution', None], [None, None], [])
    ]
)
def test_allowed_filings_state_filing_check(monkeypatch, app, session, jwt, test_name, state, legal_types, username,
                                            roles, state_filing_types, state_filing_sub_types, expected):
    """Assert that get allowed returns valid filings when validStateFilings or invalidStateFilings blocker is defined.

       A filing with validStateFiling defined should only return a target filing if the business state filing matches
       one of the state filing types defined in validStateFiling.

       A filing with invalidStateFiling defined should only return a target filing if the business state filing does
       not match one of the state filing types defined in invalidStateFiling.
    """
    with jwt_request_context(app, jwt, roles=roles, username=username):
        monkeypatch.setattr(
            'legal_api.services.flags.value',
            lambda flag, _user, _account_id: "changeOfLiquidators.appointLiquidator,changeOfLiquidators.ceaseLiquidator,changeOfLiquidators.changeAddressLiquidator,changeOfLiquidators.intentToLiquidate,changeOfLiquidators.liquidationReport,changeOfReceivers.amendReceiver,changeOfReceivers.appointReceiver,changeOfReceivers.ceaseReceiver,changeOfReceivers.changeAddressReceiver,dissolution.delay,transition"
            if flag == 'enabled-specific-filings' else ['reviewImportedData'] if flag == 'enable-new-feature' else {}
        )
        monkeypatch.setattr(
            'business_model.models.User.get_or_create_user_by_jwt',
            lambda _: None
        )

        for legal_type in legal_types:
            for idx, state_filing_type in enumerate(state_filing_types):
                business = create_business(legal_type, state)
                state_filing_sub_type = state_filing_sub_types[idx]
                if state_filing_type:
                    state_filing = create_filing(business, state_filing_type, state_filing_sub_type)
                    business.state_filing_id = state_filing.id
                    business.save()
                allowed_filing_types = get_allowed_filings(business, state, legal_type, jwt)
                assert allowed_filing_types == expected


@pytest.mark.parametrize(
    'test_name,state,filing_type,sub_filing_type,legal_types,username,roles,filing_status,expected',
    [
        ('staff_user_active_allowed', Business.State.ACTIVE, 'changeOfRegistration', None,
         ['SP', 'GP'], 'general', [STAFF_ROLE], Filing.Status.DRAFT.value, True),
        ('staff_user_active_allowed', Business.State.ACTIVE, 'alteration', None,
         ['BEN', 'BC', 'ULC', 'CC'], 'general', [STAFF_ROLE], Filing.Status.DRAFT.value, True),

        ('staff_user_active', Business.State.ACTIVE, 'changeOfRegistration', None,
         ['SP', 'GP'], 'general', [STAFF_ROLE], Filing.Status.PENDING.value, False),
        ('staff_active_allowed', Business.State.ACTIVE, 'alteration', None,
         ['BEN', 'BC', 'ULC', 'CC'], 'general', [STAFF_ROLE], Filing.Status.PENDING.value, False),

        ('user_active_allowed', Business.State.ACTIVE, 'changeOfRegistration', None,
         ['SP', 'GP'], 'general', [BASIC_USER], Filing.Status.DRAFT.value, True),
        ('user_active_allowed', Business.State.ACTIVE, 'alteration', None,
         ['BEN', 'BC', 'ULC', 'CC'], 'general', [BASIC_USER], Filing.Status.DRAFT.value, True),

        ('user_active', Business.State.ACTIVE, 'changeOfRegistration', None,
         ['SP', 'GP'], 'general', [BASIC_USER], Filing.Status.PENDING.value, False),
        ('user_active_allowed', Business.State.ACTIVE, 'alteration', None,
         ['BEN', 'BC', 'ULC', 'CC'], 'general', [BASIC_USER], Filing.Status.PENDING.value, False),
    ]
)
def test_is_allowed_ignore_draft_filing(monkeypatch, app, session, jwt, test_name, state, filing_type, sub_filing_type,
                                        legal_types, username, roles, filing_status, expected):
    """Assert that get allowed returns valid filings when filing status is draft."""
    with jwt_request_context(app, jwt, roles=roles, username=username):
        monkeypatch.setattr(
            'legal_api.services.flags.value',
            lambda flag, _user, _account_id: "changeOfLiquidators.appointLiquidator,changeOfLiquidators.ceaseLiquidator,changeOfLiquidators.changeAddressLiquidator,changeOfLiquidators.intentToLiquidate,changeOfLiquidators.liquidationReport,changeOfReceivers.amendReceiver,changeOfReceivers.appointReceiver,changeOfReceivers.ceaseReceiver,changeOfReceivers.changeAddressReceiver,dissolution.delay,transition"
            if flag == 'enabled-specific-filings' else {}
        )
        monkeypatch.setattr(
            'business_model.models.User.get_or_create_user_by_jwt',
            lambda _: None
        )
        for legal_type in legal_types:
            business = create_business(legal_type, state)
            filing_dict = FILING_DATA.get(filing_type, None)
            filing = create_incomplete_filing(business=business,
                                              filing_name=filing_type,
                                              filing_status=filing_status,
                                              filing_dict=filing_dict,
                                              filing_type=filing_type)
            filing_types = is_allowed(business, state, filing_type, legal_type, jwt, sub_filing_type, filing)
            assert filing_types == expected


@pytest.mark.parametrize('filing_status, expected', [
    (Filing.Status.DRAFT.value, True),
    (Filing.Status.CHANGE_REQUESTED.value, True),
    (Filing.Status.APPROVED.value, True),
    (Filing.Status.PENDING.value, False),
    (Filing.Status.PAID.value, False),
    (Filing.Status.AWAITING_REVIEW.value, False),
    (Filing.Status.REJECTED.value, False),
    (Filing.Status.COMPLETED.value, False),
    (Filing.Status.CORRECTED.value, False),
    (Filing.Status.EPOCH.value, False),
    (Filing.Status.ERROR.value, False),
    (Filing.Status.PENDING_CORRECTION.value, False),
])
def test_is_allowed_to_resubmit(monkeypatch, app, session, jwt, filing_status, expected):
    """Assert that a filing can be resubmitted."""
    with jwt_request_context(app, jwt, roles=[BASIC_USER], username='username'):
        monkeypatch.setattr(
            'legal_api.services.flags.value',
            lambda flag, _user, _account_id: "changeOfLiquidators.appointLiquidator,changeOfLiquidators.ceaseLiquidator,changeOfLiquidators.changeAddressLiquidator,changeOfLiquidators.intentToLiquidate,changeOfLiquidators.liquidationReport,changeOfReceivers.amendReceiver,changeOfReceivers.appointReceiver,changeOfReceivers.ceaseReceiver,changeOfReceivers.changeAddressReceiver,dissolution.delay,transition"
            if flag == 'enabled-specific-filings' else {}
        )
        monkeypatch.setattr(
            'business_model.models.User.get_or_create_user_by_jwt',
            lambda _: None
        )
        filing_type = 'continuationIn'
        filing_dict = FILING_DATA.get(filing_type, None)
        filing = create_incomplete_filing(business=None,
                                          filing_name=filing_type,
                                          filing_status=filing_status,
                                          filing_dict=filing_dict,
                                          filing_type=filing_type)
        filing.save()

        filing_types = is_allowed(None, Business.State.ACTIVE, filing_type, 'CBEN', jwt, None, filing)
        assert filing_types == expected


@pytest.mark.parametrize(
    'test_name,state,legal_types,username,roles,filing_types,filing_sub_types,is_completed,expected',
    [
        # active business - staff user
        ('staff_active_corps_completed_filing_success', Business.State.ACTIVE, ['BC', 'BEN', 'CC', 'ULC'], 'staff',
         [STAFF_ROLE], ['consentContinuationOut', 'consentContinuationOut'], [None, None], [True, True],
         expected_lookup([FilingKey.ADMN_FRZE,
                          FilingKey.AGM_EXTENSION,
                          FilingKey.AGM_LOCATION_CHANGE,
                          FilingKey.ALTERATION,
                          FilingKey.AMALGAMATION_REGULAR,
                          FilingKey.AMALGAMATION_VERTICAL,
                          FilingKey.AMALGAMATION_HORIZONTAL,
                          FilingKey.AR_CORPS,
                          FilingKey.COA_CORPS,
                          FilingKey.COD_CORPS,
                          FilingKey.CHANGE_OF_LIQUIDATORS_APPOINT,
                          FilingKey.CHANGE_OF_LIQUIDATORS_INTENT,
                          FilingKey.COO_CORPS,
                          FilingKey.CHANGE_OF_RECEIVERS_AMEND,
                          FilingKey.CHANGE_OF_RECEIVERS_APPOINT,
                          FilingKey.CHANGE_OF_RECEIVERS_CEASE,
                          FilingKey.CHANGE_OF_RECEIVERS_ADDRESS,
                          FilingKey.CONSENT_AMALGAMATION_OUT,
                          FilingKey.CONSENT_CONTINUATION_OUT,
                          FilingKey.CONTINUATION_OUT,
                          FilingKey.CORRCTN,
                          FilingKey.COURT_ORDER,
                          FilingKey.VOL_DISS,
                          FilingKey.ADM_DISS,
                          FilingKey.PUT_BACK_OFF,
                          FilingKey.REGISTRARS_NOTATION,
                          FilingKey.REGISTRARS_ORDER,
                          FilingKey.REVIEW_IMPORTED_DATA,
                          FilingKey.TRANSITION])),
        ('staff_active_corps_completed_filing_success', Business.State.ACTIVE, ['BC', 'BEN', 'CC', 'ULC'], 'staff',
         [STAFF_ROLE], ['consentContinuationOut', 'consentContinuationOut'], [None, None], [True, False],
         expected_lookup([FilingKey.ADMN_FRZE,
                          FilingKey.COURT_ORDER,
                          FilingKey.PUT_BACK_OFF,
                          FilingKey.REGISTRARS_NOTATION,
                          FilingKey.REGISTRARS_ORDER])),
        ('staff_active_corps_completed_filing_success', Business.State.ACTIVE, ['BC', 'BEN', 'CC', 'ULC'], 'staff',
         [STAFF_ROLE], ['consentAmalgamationOut', 'consentAmalgamationOut'], [None, None], [True, True],
         expected_lookup([FilingKey.ADMN_FRZE,
                          FilingKey.AGM_EXTENSION,
                          FilingKey.AGM_LOCATION_CHANGE,
                          FilingKey.ALTERATION,
                          FilingKey.AMALGAMATION_REGULAR,
                          FilingKey.AMALGAMATION_VERTICAL,
                          FilingKey.AMALGAMATION_HORIZONTAL,
                          FilingKey.AMALGAMATION_OUT,
                          FilingKey.AR_CORPS,
                          FilingKey.COA_CORPS,
                          FilingKey.COD_CORPS,
                          FilingKey.CHANGE_OF_LIQUIDATORS_APPOINT,
                          FilingKey.CHANGE_OF_LIQUIDATORS_INTENT,
                          FilingKey.COO_CORPS,
                          FilingKey.CHANGE_OF_RECEIVERS_AMEND,
                          FilingKey.CHANGE_OF_RECEIVERS_APPOINT,
                          FilingKey.CHANGE_OF_RECEIVERS_CEASE,
                          FilingKey.CHANGE_OF_RECEIVERS_ADDRESS,
                          FilingKey.CONSENT_AMALGAMATION_OUT,
                          FilingKey.CONSENT_CONTINUATION_OUT,
                          FilingKey.CORRCTN,
                          FilingKey.COURT_ORDER,
                          FilingKey.VOL_DISS,
                          FilingKey.ADM_DISS,
                          FilingKey.PUT_BACK_OFF,
                          FilingKey.REGISTRARS_NOTATION,
                          FilingKey.REGISTRARS_ORDER,
                          FilingKey.REVIEW_IMPORTED_DATA,
                          FilingKey.TRANSITION])),
        ('staff_active_corps_completed_filing_success', Business.State.ACTIVE, ['BC', 'BEN', 'CC', 'ULC'], 'staff',
         [STAFF_ROLE], ['consentAmalgamationOut', 'consentAmalgamationOut'], [None, None], [True, False],
         expected_lookup([FilingKey.ADMN_FRZE,
                          FilingKey.COURT_ORDER,
                          FilingKey.PUT_BACK_OFF,
                          FilingKey.REGISTRARS_NOTATION,
                          FilingKey.REGISTRARS_ORDER])),
        ('staff_active_corps_completed_filing_fail', Business.State.ACTIVE, ['BC', 'BEN', 'CC', 'ULC'], 'staff',
         [STAFF_ROLE], ['consentContinuationOut', 'consentContinuationOut'], [None, None], [False, False],
         expected_lookup([FilingKey.ADMN_FRZE,
                          FilingKey.COURT_ORDER,
                          FilingKey.PUT_BACK_OFF,
                          FilingKey.REGISTRARS_NOTATION,
                          FilingKey.REGISTRARS_ORDER])),
        ('staff_active_corps_completed_filing_fail', Business.State.ACTIVE, ['BC', 'BEN', 'CC', 'ULC'], 'staff',
         [STAFF_ROLE], ['consentAmalgamationOut', 'consentAmalgamationOut'], [None, None], [False, False],
         expected_lookup([FilingKey.ADMN_FRZE,
                          FilingKey.COURT_ORDER,
                          FilingKey.PUT_BACK_OFF,
                          FilingKey.REGISTRARS_NOTATION,
                          FilingKey.REGISTRARS_ORDER])),
        ('staff_active_corps_completed_filing_fail', Business.State.ACTIVE, ['BC', 'BEN', 'CC', 'ULC'], 'staff',
         [STAFF_ROLE], [None, None], [None, None], [False, False],
         expected_lookup([FilingKey.ADMN_FRZE,
                          FilingKey.AGM_EXTENSION,
                          FilingKey.AGM_LOCATION_CHANGE,
                          FilingKey.ALTERATION,
                          FilingKey.AMALGAMATION_REGULAR,
                          FilingKey.AMALGAMATION_VERTICAL,
                          FilingKey.AMALGAMATION_HORIZONTAL,
                          FilingKey.AR_CORPS,
                          FilingKey.COA_CORPS,
                          FilingKey.COD_CORPS,
                          FilingKey.CHANGE_OF_LIQUIDATORS_APPOINT,
                          FilingKey.CHANGE_OF_LIQUIDATORS_INTENT,
                          FilingKey.COO_CORPS,
                          FilingKey.CHANGE_OF_RECEIVERS_AMEND,
                          FilingKey.CHANGE_OF_RECEIVERS_APPOINT,
                          FilingKey.CHANGE_OF_RECEIVERS_CEASE,
                          FilingKey.CHANGE_OF_RECEIVERS_ADDRESS,
                          FilingKey.CONSENT_AMALGAMATION_OUT,
                          FilingKey.CONSENT_CONTINUATION_OUT,
                          FilingKey.CORRCTN,
                          FilingKey.COURT_ORDER,
                          FilingKey.VOL_DISS,
                          FilingKey.ADM_DISS,
                          FilingKey.PUT_BACK_OFF,
                          FilingKey.REGISTRARS_NOTATION,
                          FilingKey.REGISTRARS_ORDER,
                          FilingKey.REVIEW_IMPORTED_DATA,
                          FilingKey.TRANSITION])),
    ]
)
def test_allowed_filings_completed_filing_check(monkeypatch, app, session, jwt, test_name, state, legal_types, username,
                                                roles, filing_types, filing_sub_types, is_completed, expected):
    """Assert that get allowed returns valid filings when completedFilings blocker is defined.

       A filing with completedFilings defined should only return a target filing if the business state filing matches
       one of the state filing types defined in completedFiling.
    """
    with jwt_request_context(app, jwt, roles=roles, username=username):
        monkeypatch.setattr(
            'legal_api.services.flags.value',
            lambda flag, _user, _account_id: "changeOfLiquidators.appointLiquidator,changeOfLiquidators.ceaseLiquidator,changeOfLiquidators.changeAddressLiquidator,changeOfLiquidators.intentToLiquidate,changeOfLiquidators.liquidationReport,changeOfReceivers.amendReceiver,changeOfReceivers.appointReceiver,changeOfReceivers.ceaseReceiver,changeOfReceivers.changeAddressReceiver,dissolution.delay,transition"
            if flag == 'enabled-specific-filings' else ['reviewImportedData'] if flag == 'enable-new-feature' else {}
        )
        monkeypatch.setattr(
            'legal_api.services.flags.value',
            lambda flag, _user, _account_id: "changeOfLiquidators.appointLiquidator,changeOfLiquidators.ceaseLiquidator,changeOfLiquidators.changeAddressLiquidator,changeOfLiquidators.intentToLiquidate,changeOfLiquidators.liquidationReport,changeOfReceivers.amendReceiver,changeOfReceivers.appointReceiver,changeOfReceivers.ceaseReceiver,changeOfReceivers.changeAddressReceiver,dissolution.delay,transition"
            if flag == 'enabled-specific-filings' else ['reviewImportedData'] if flag == 'enable-new-feature' else {}
        )
        monkeypatch.setattr(
            'business_model.models.User.get_or_create_user_by_jwt',
            lambda _: None
        )

        for legal_type in legal_types:
            business = create_business(legal_type, state)
            for idx, filing_type in enumerate(filing_types):
                filing_sub_type = filing_sub_types[idx]
                if filing_type:
                    if is_completed[idx]:
                        create_filing(business, filing_type, filing_sub_type)
                    else:
                        filing_dict = FILING_DATA.get(filing_type, filing_sub_type)
                        create_incomplete_filing(business=business,
                                                 filing_name='unknown',
                                                 filing_status=Filing.Status.DRAFT.value,
                                                 filing_dict=filing_dict,
                                                 filing_type=filing_type,
                                                 filing_sub_type=filing_sub_type)

            allowed_filing_types = get_allowed_filings(business, state, legal_type, jwt)
            assert allowed_filing_types == expected


@pytest.mark.parametrize(
    'test_name,business_exists,state,legal_types,username,roles,num_dods,expected',
    [
        # active business - staff user
        ('staff_active_cp', True, Business.State.ACTIVE, ['CP'], 'staff', [STAFF_ROLE], 0,
         expected_lookup([FilingKey.ADMN_FRZE,
                          FilingKey.AR_CP,
                          FilingKey.COA_CP,
                          FilingKey.COD_CP,
                          FilingKey.COO_CORPS,
                          FilingKey.CORRCTN,
                          FilingKey.COURT_ORDER,
                          FilingKey.ADM_DISS,
                          FilingKey.DELAY_DISS,
                          FilingKey.REGISTRARS_NOTATION,
                          FilingKey.REGISTRARS_ORDER,
                          FilingKey.SPECIAL_RESOLUTION])),
        ('staff_active_corps', True, Business.State.ACTIVE, ['BC', 'BEN', 'CC', 'ULC'], 'staff', [STAFF_ROLE], 0,
         expected_lookup([FilingKey.ADMN_FRZE,
                          FilingKey.AR_CORPS,
                          FilingKey.COA_CORPS,
                          FilingKey.COD_CORPS,
                          FilingKey.CHANGE_OF_LIQUIDATORS_APPOINT,
                          FilingKey.CHANGE_OF_LIQUIDATORS_INTENT,
                          FilingKey.COO_CORPS,
                          FilingKey.CHANGE_OF_RECEIVERS_AMEND,
                          FilingKey.CHANGE_OF_RECEIVERS_APPOINT,
                          FilingKey.CHANGE_OF_RECEIVERS_CEASE,
                          FilingKey.CHANGE_OF_RECEIVERS_ADDRESS,
                          FilingKey.CORRCTN,
                          FilingKey.COURT_ORDER,
                          FilingKey.ADM_DISS,
                          FilingKey.DELAY_DISS,
                          FilingKey.PUT_BACK_OFF,
                          FilingKey.REGISTRARS_NOTATION,
                          FilingKey.REGISTRARS_ORDER,
                          FilingKey.REVIEW_IMPORTED_DATA,
                          FilingKey.TRANSITION,
                          ])),
        ('staff_active_corps_2_dods', True, Business.State.ACTIVE, ['BC', 'BEN', 'CC', 'ULC'], 'staff', [STAFF_ROLE], 2,
         expected_lookup([FilingKey.ADMN_FRZE,
                          FilingKey.AR_CORPS,
                          FilingKey.COA_CORPS,
                          FilingKey.COD_CORPS,
                          FilingKey.CHANGE_OF_LIQUIDATORS_APPOINT,
                          FilingKey.CHANGE_OF_LIQUIDATORS_INTENT,
                          FilingKey.COO_CORPS,
                          FilingKey.CHANGE_OF_RECEIVERS_AMEND,
                          FilingKey.CHANGE_OF_RECEIVERS_APPOINT,
                          FilingKey.CHANGE_OF_RECEIVERS_CEASE,
                          FilingKey.CHANGE_OF_RECEIVERS_ADDRESS,
                          FilingKey.CORRCTN,
                          FilingKey.COURT_ORDER,
                          FilingKey.ADM_DISS,
                          FilingKey.DELAY_DISS,
                          FilingKey.PUT_BACK_OFF,
                          FilingKey.REGISTRARS_NOTATION,
                          FilingKey.REGISTRARS_ORDER,
                          FilingKey.REVIEW_IMPORTED_DATA,
                          FilingKey.TRANSITION,
                          ])),
        ('staff_active_llc', True, Business.State.ACTIVE, ['LLC'], 'staff', [STAFF_ROLE], 0, []),
        ('staff_active_firms', True, Business.State.ACTIVE, ['SP', 'GP'], 'staff', [STAFF_ROLE], 0,
         expected_lookup([FilingKey.ADMN_FRZE,
                          FilingKey.CHANGE_OF_REGISTRATION,
                          FilingKey.CONV_FIRMS,
                          FilingKey.CORRCTN_FIRMS,
                          FilingKey.COURT_ORDER,
                          FilingKey.ADM_DISS_FIRMS,
                          FilingKey.REGISTRARS_NOTATION,
                          FilingKey.REGISTRARS_ORDER])),

        # active business - general user
        ('general_user_cp', True, Business.State.ACTIVE, ['CP'], 'general', [BASIC_USER], 0,
         expected_lookup([FilingKey.AR_CP,
                          FilingKey.COA_CP,
                          FilingKey.COD_CP,
                          FilingKey.COO_CORPS,
                          FilingKey.DELAY_DISS])),
        ('general_user_corps', True, Business.State.ACTIVE, ['BC', 'BEN', 'CC', 'ULC'], 'general', [BASIC_USER], 0,
         expected_lookup([FilingKey.AR_CORPS,
                          FilingKey.COA_CORPS,
                          FilingKey.COD_CORPS,
                          FilingKey.COO_CORPS,
                          FilingKey.DELAY_DISS,
                          FilingKey.REVIEW_IMPORTED_DATA,
                          FilingKey.TRANSITION,
                          FilingKey.TRANSPARENCY_REGISTER_ANNUAL,
                          FilingKey.TRANSPARENCY_REGISTER_CHANGE,
                          FilingKey.TRANSPARENCY_REGISTER_INITIAL])),
        ('general_user_corps_1_dod', True, Business.State.ACTIVE, ['BC', 'BEN', 'CC', 'ULC'], 'general', [BASIC_USER], 1,
         expected_lookup([FilingKey.AR_CORPS,
                          FilingKey.COA_CORPS,
                          FilingKey.COD_CORPS,
                          FilingKey.COO_CORPS,
                          FilingKey.DELAY_DISS,
                          FilingKey.REVIEW_IMPORTED_DATA,
                          FilingKey.TRANSITION,
                          FilingKey.TRANSPARENCY_REGISTER_ANNUAL,
                          FilingKey.TRANSPARENCY_REGISTER_CHANGE,
                          FilingKey.TRANSPARENCY_REGISTER_INITIAL])),
        ('general_user_corps_2_dods', True, Business.State.ACTIVE, ['BC', 'BEN', 'CC', 'ULC'], 'general', [BASIC_USER], 2,
         expected_lookup([FilingKey.AR_CORPS,
                          FilingKey.COA_CORPS,
                          FilingKey.COD_CORPS,
                          FilingKey.COO_CORPS,
                          FilingKey.REVIEW_IMPORTED_DATA,
                          FilingKey.TRANSITION,
                          FilingKey.TRANSPARENCY_REGISTER_ANNUAL,
                          FilingKey.TRANSPARENCY_REGISTER_CHANGE,
                          FilingKey.TRANSPARENCY_REGISTER_INITIAL])),
        ('general_user_llc', True, Business.State.ACTIVE, ['LLC'], 'general', [BASIC_USER], 0, []),
        ('general_user_firms', True, Business.State.ACTIVE, ['SP', 'GP'], 'general', [BASIC_USER], 0,
         expected_lookup([FilingKey.CHANGE_OF_REGISTRATION])),

        # historical business - staff user
        ('staff_historical_cp', True, Business.State.HISTORICAL, ['CP'], 'staff', [STAFF_ROLE], 0,
         expected_lookup([FilingKey.COURT_ORDER,
                          FilingKey.PUT_BACK_ON,
                          FilingKey.REGISTRARS_NOTATION,
                          FilingKey.REGISTRARS_ORDER])),
        ('staff_historical_corps', True, Business.State.HISTORICAL, ['BC', 'BEN', 'CC', 'ULC'], 'staff', [STAFF_ROLE], 0,
         expected_lookup([FilingKey.CORRCTN,
                          FilingKey.COURT_ORDER,
                          FilingKey.PUT_BACK_ON,
                          FilingKey.REGISTRARS_NOTATION,
                          FilingKey.REGISTRARS_ORDER,
                          FilingKey.RESTRN_FULL_CORPS,
                          FilingKey.RESTRN_LTD_CORPS])),
        ('staff_historical_llc', True, Business.State.HISTORICAL, ['LLC'], 'staff', [STAFF_ROLE], 0, []),
        ('staff_historical_firms', True, Business.State.HISTORICAL, ['SP', 'GP'], 'staff', [STAFF_ROLE], 0,
         expected_lookup([FilingKey.COURT_ORDER,
                          FilingKey.PUT_BACK_ON,
                          FilingKey.REGISTRARS_NOTATION,
                          FilingKey.REGISTRARS_ORDER])),

        # historical business - general user
        ('general_user_historical_cp', True, Business.State.HISTORICAL, ['CP'], 'general', [BASIC_USER], 0, []),
        ('general_user_historical_corps', True, Business.State.HISTORICAL, ['BC', 'BEN', 'CC', 'ULC'], 'general',
         [BASIC_USER], 0, []),
        ('general_user_historical_llc', True, Business.State.HISTORICAL, ['LLC'], 'general', [BASIC_USER], 0, []),
        ('general_user_historical_firms', True, Business.State.HISTORICAL, ['SP', 'GP'], 'general', [BASIC_USER], 0, []),
    ]
)
def test_get_allowed_filings_blocker_in_dissolution(monkeypatch, app, session, jwt, test_name, business_exists, state,
                                                    legal_types, username, roles, num_dods, expected):
    """Assert that get allowed returns valid filings when business is in dissolution."""
    with jwt_request_context(app, jwt, roles=roles, username=username):
        monkeypatch.setattr(
            'legal_api.services.flags.value',
            lambda flag, _user, _account_id: "changeOfLiquidators.appointLiquidator,changeOfLiquidators.ceaseLiquidator,changeOfLiquidators.changeAddressLiquidator,changeOfLiquidators.intentToLiquidate,changeOfLiquidators.liquidationReport,changeOfReceivers.amendReceiver,changeOfReceivers.appointReceiver,changeOfReceivers.ceaseReceiver,changeOfReceivers.changeAddressReceiver,dissolution.delay,transition"
            if flag == 'enabled-specific-filings' else ['reviewImportedData'] if flag == 'enable-new-feature' else {}
        )
        monkeypatch.setattr(
            'business_model.models.User.get_or_create_user_by_jwt',
            lambda _: None
        )

        for legal_type in legal_types:
            business = None
            identifier = (f'BC{random.SystemRandom().getrandbits(0x58)}')[:9]
            business = factory_business(identifier=identifier,
                                        entity_type=legal_type,
                                        state=state)
            for i in range(num_dods):
                dod_filing_json = copy.deepcopy(FILING_TEMPLATE)
                dod_filing_json["filing"]["header"]["name"] = "dissolution"
                dod_filing_json["filing"]["dissolution"] = DELAY_DISSOLUTION
                factory_completed_filing(business, dod_filing_json, datetime.utcnow() - datedelta(days=i))

            batch = factory_batch()
            batch_processing = factory_batch_processing(
                batch_id=batch.id,
                business_id=business.id,
                identifier=identifier,
                trigger_date=datetime.utcnow() + datedelta(days=10)
            )
            batch_processing.created_date = datetime.utcnow() + datedelta(days=-10)
            batch_processing.save()

            filing_types = get_allowed_filings(business, state, legal_type, jwt)
            assert filing_types == expected


@pytest.mark.parametrize(
    'test_name,state,legal_types,username,roles,blocker_status,expected',
    [
        # active business - staff user
        ('staff_active_cp', Business.State.ACTIVE, ['CP'], 'staff', [STAFF_ROLE], None,
         expected_lookup([FilingKey.ADMN_FRZE,
                          FilingKey.AR_CP,
                          FilingKey.COA_CP,
                          FilingKey.COD_CP,
                          FilingKey.COO_CORPS,
                          FilingKey.CORRCTN,
                          FilingKey.COURT_ORDER,
                          FilingKey.VOL_DISS,
                          FilingKey.ADM_DISS,
                          FilingKey.REGISTRARS_NOTATION,
                          FilingKey.REGISTRARS_ORDER,
                          FilingKey.SPECIAL_RESOLUTION])),
        ('staff_active_corps',
         Business.State.ACTIVE, ['BC', 'BEN', 'CC', 'ULC'], 'staff', [STAFF_ROLE], None,
         expected_lookup([FilingKey.ADMN_FRZE,
                          FilingKey.ALTERATION,
                          FilingKey.AR_CORPS,
                          FilingKey.COA_CORPS,
                          FilingKey.COD_CORPS,
                          FilingKey.CHANGE_OF_LIQUIDATORS_APPOINT,
                          FilingKey.CHANGE_OF_LIQUIDATORS_INTENT,
                          FilingKey.COO_CORPS,
                          FilingKey.CHANGE_OF_RECEIVERS_AMEND,
                          FilingKey.CHANGE_OF_RECEIVERS_APPOINT,
                          FilingKey.CHANGE_OF_RECEIVERS_CEASE,
                          FilingKey.CHANGE_OF_RECEIVERS_ADDRESS,
                          FilingKey.CORRCTN,
                          FilingKey.COURT_ORDER,
                          FilingKey.VOL_DISS,
                          FilingKey.ADM_DISS,
                          FilingKey.PUT_BACK_OFF,
                          FilingKey.REGISTRARS_NOTATION,
                          FilingKey.REGISTRARS_ORDER,
                          FilingKey.REVIEW_IMPORTED_DATA,                      
                          FilingKey.TRANSITION,
                          ])),
        ('staff_active_corps_with_FED',
         Business.State.ACTIVE, ['BC', 'BEN', 'CC', 'ULC'], 'staff', [STAFF_ROLE], 'FUTURE_EFFECTIVE',
         expected_lookup([FilingKey.ADMN_FRZE,
                          FilingKey.COURT_ORDER,
                          FilingKey.PUT_BACK_OFF,
                          FilingKey.REGISTRARS_NOTATION,
                          FilingKey.REGISTRARS_ORDER,
                          FilingKey.NOTICE_OF_WITHDRAWAL
                          ])),
        ('staff_active_corps_business_frozen',
         Business.State.ACTIVE, ['BC', 'BEN', 'CC', 'ULC'], 'staff', [STAFF_ROLE], 'FROZEN',
         expected_lookup([FilingKey.ADMN_FRZE,
                          FilingKey.COURT_ORDER,
                          FilingKey.ADM_DISS,
                          FilingKey.PUT_BACK_OFF,
                          FilingKey.REGISTRARS_NOTATION,
                          FilingKey.REGISTRARS_ORDER
                          ])),
        ('staff_active_corps_with_draft_filing',
         Business.State.ACTIVE, ['BC', 'BEN', 'CC', 'ULC'], 'staff', [STAFF_ROLE], 'DRAFT',
         expected_lookup([FilingKey.ADMN_FRZE,
                          FilingKey.COURT_ORDER,
                          FilingKey.PUT_BACK_OFF,
                          FilingKey.REGISTRARS_NOTATION,
                          FilingKey.REGISTRARS_ORDER
                          ])),
        ('staff_active_continue_in_corps', Business.State.ACTIVE, ['C', 'CBEN', 'CCC', 'CUL'], 'staff', [STAFF_ROLE],
         None,
         expected_lookup([
             FilingKey.ADMN_FRZE,
             FilingKey.ALTERATION,
             FilingKey.AR_CORPS,
             FilingKey.COA_CORPS,
             FilingKey.COD_CORPS,
             FilingKey.CHANGE_OF_LIQUIDATORS_APPOINT,
             FilingKey.CHANGE_OF_LIQUIDATORS_INTENT,
             FilingKey.COO_CORPS,
             FilingKey.CHANGE_OF_RECEIVERS_AMEND,
             FilingKey.CHANGE_OF_RECEIVERS_APPOINT,
             FilingKey.CHANGE_OF_RECEIVERS_CEASE,
             FilingKey.CHANGE_OF_RECEIVERS_ADDRESS,
             FilingKey.CORRCTN,
             FilingKey.COURT_ORDER,
             FilingKey.VOL_DISS,
             FilingKey.ADM_DISS,
             FilingKey.PUT_BACK_OFF,
             FilingKey.REGISTRARS_NOTATION,
             FilingKey.REGISTRARS_ORDER,
             FilingKey.REVIEW_IMPORTED_DATA,
             FilingKey.TRANSITION])),
        ('staff_active_llc', Business.State.ACTIVE, ['LLC'], 'staff', [STAFF_ROLE], None, []),
        ('staff_active_firms', Business.State.ACTIVE, ['SP', 'GP'], 'staff', [STAFF_ROLE], None,
         expected_lookup([FilingKey.ADMN_FRZE,
                          FilingKey.CHANGE_OF_REGISTRATION,
                          FilingKey.CONV_FIRMS,
                          FilingKey.CORRCTN_FIRMS,
                          FilingKey.COURT_ORDER,
                          FilingKey.VOL_DISS_FIRMS,
                          FilingKey.ADM_DISS_FIRMS,
                          FilingKey.REGISTRARS_NOTATION,
                          FilingKey.REGISTRARS_ORDER])),

        # active business - general user
        ('general_user_cp', Business.State.ACTIVE, ['CP'], 'general', [BASIC_USER], None,
         expected_lookup([FilingKey.AR_CP,
                          FilingKey.COA_CP,
                          FilingKey.COD_CP,
                          FilingKey.COO_CORPS])),
        ('general_user_corps', Business.State.ACTIVE, ['BC', 'BEN', 'CC', 'ULC'], 'general', [BASIC_USER], None,
         expected_lookup([FilingKey.ALTERATION,
                          FilingKey.AR_CORPS,
                          FilingKey.COA_CORPS,
                          FilingKey.COD_CORPS,
                          FilingKey.COO_CORPS,
                          FilingKey.REVIEW_IMPORTED_DATA,
                          FilingKey.TRANSITION,
                          FilingKey.TRANSPARENCY_REGISTER_ANNUAL,
                          FilingKey.TRANSPARENCY_REGISTER_CHANGE,
                          FilingKey.TRANSPARENCY_REGISTER_INITIAL])),
        ('general_user_continue_in_corps', Business.State.ACTIVE, ['C', 'CBEN', 'CCC', 'CUL'], 'general', [BASIC_USER],
         None,
         expected_lookup([FilingKey.ALTERATION,
                          FilingKey.AR_CORPS,
                          FilingKey.COA_CORPS,
                          FilingKey.COD_CORPS,
                          FilingKey.COO_CORPS,
                          FilingKey.REVIEW_IMPORTED_DATA,
                          FilingKey.TRANSITION,
                          FilingKey.TRANSPARENCY_REGISTER_ANNUAL,
                          FilingKey.TRANSPARENCY_REGISTER_CHANGE,
                          FilingKey.TRANSPARENCY_REGISTER_INITIAL])),
        ('general_user_llc', Business.State.ACTIVE, ['LLC'], 'general', [BASIC_USER], None, []),
        ('general_user_firms', Business.State.ACTIVE, ['SP', 'GP'], 'general', [BASIC_USER], None,
         expected_lookup([FilingKey.CHANGE_OF_REGISTRATION,
                          FilingKey.VOL_DISS_FIRMS])),

        # historical business - staff user
        ('staff_historical_corps', Business.State.HISTORICAL, ['BC', 'BEN', 'CC', 'ULC'], 'staff', [STAFF_ROLE], None,
         expected_lookup([FilingKey.CORRCTN,
                          FilingKey.COURT_ORDER,
                          FilingKey.PUT_BACK_ON,
                          FilingKey.REGISTRARS_NOTATION,
                          FilingKey.REGISTRARS_ORDER,
                          FilingKey.RESTRN_FULL_CORPS,
                          FilingKey.RESTRN_LTD_CORPS])),
        ('staff_historical_continue_in_corps', Business.State.HISTORICAL, ['C', 'CBEN', 'CCC', 'CUL'], 'staff',
         [STAFF_ROLE], None,
         expected_lookup([FilingKey.CORRCTN,
                          FilingKey.COURT_ORDER,
                          FilingKey.PUT_BACK_ON,
                          FilingKey.REGISTRARS_NOTATION,
                          FilingKey.REGISTRARS_ORDER,
                          FilingKey.RESTRN_FULL_CORPS,
                          FilingKey.RESTRN_LTD_CORPS])),

        # historical business - general user
        ('general_user_historical_corps', Business.State.HISTORICAL, ['BC', 'BEN', 'CC', 'ULC'], 'general',
         [BASIC_USER], None, []),
        ('general_user_historical_continue_in_corps', Business.State.HISTORICAL, ['C', 'CBEN', 'CCC', 'CUL'],
         'general', [BASIC_USER], None, []),
    ]
)
def test_allowed_filings_notice_of_withdrawal(monkeypatch, app, session, jwt, test_name, state, legal_types, username,
                                              roles, blocker_status, expected):
    """Assert that get allowed returns valid filings for notice of withdrawal."""
    with jwt_request_context(app, jwt, roles=roles, username=username):
        monkeypatch.setattr(
            'legal_api.services.flags.value',
            lambda flag, _user, _account_id: "changeOfLiquidators.appointLiquidator,changeOfLiquidators.ceaseLiquidator,changeOfLiquidators.changeAddressLiquidator,changeOfLiquidators.intentToLiquidate,changeOfLiquidators.liquidationReport,changeOfReceivers.amendReceiver,changeOfReceivers.appointReceiver,changeOfReceivers.ceaseReceiver,changeOfReceivers.changeAddressReceiver,dissolution.delay,transition"
            if flag == 'enabled-specific-filings' else ['reviewImportedData'] if flag == 'enable-new-feature' else {}
        )
        monkeypatch.setattr(
            'business_model.models.User.get_or_create_user_by_jwt',
            lambda _: None
        )

        for legal_type in legal_types:
            identifier = (f'BC{random.SystemRandom().getrandbits(0x58)}')[:9]
            business = factory_business(identifier=identifier,
                                        entity_type=legal_type,
                                        state=state)

            if blocker_status == 'FROZEN':
                business = factory_business(identifier=identifier,
                                            entity_type=legal_type,
                                            state=state,
                                            admin_freeze=True)
            elif blocker_status == 'DRAFT':
                create_incomplete_filing(business=business,
                                         filing_name='unknownFiling',
                                         filing_status='DRAFT')
            elif blocker_status == 'FUTURE_EFFECTIVE':
                create_incomplete_filing(business=business,
                                         filing_name='unknownFiling',
                                         filing_status='PAID',
                                         is_future_effective=True)

            allowed_filing_types = get_allowed_filings(business, state, legal_type, jwt)
            assert allowed_filing_types == expected


@pytest.mark.parametrize(
    'test_name,state,legal_types,username,roles,enabled_filings,expected',
    [
        # active business - staff user
        ('staff_active_corps_none_enabled', Business.State.ACTIVE, ['BC', 'BEN', 'CC', 'ULC'], 'staff', [STAFF_ROLE], '',
         expected_lookup([FilingKey.ADMN_FRZE,
                          FilingKey.ALTERATION,
                          FilingKey.AR_CORPS,
                          FilingKey.COA_CORPS,
                          FilingKey.COD_CORPS,
                          FilingKey.COO_CORPS,
                          FilingKey.CORRCTN,
                          FilingKey.COURT_ORDER,
                          FilingKey.VOL_DISS,
                          FilingKey.ADM_DISS,
                          FilingKey.PUT_BACK_OFF,
                          FilingKey.REGISTRARS_NOTATION,
                          FilingKey.REGISTRARS_ORDER,
                          FilingKey.REVIEW_IMPORTED_DATA])),
        ('staff_active_corps_receivers_enabled', Business.State.ACTIVE, ['BC', 'BEN', 'CC', 'ULC'], 'staff', [STAFF_ROLE], 'changeOfReceivers.amendReceiver,changeOfReceivers.appointReceiver,changeOfReceivers.ceaseReceiver,changeOfReceivers.changeAddressReceiver',
         expected_lookup([FilingKey.ADMN_FRZE,
                          FilingKey.ALTERATION,
                          FilingKey.AR_CORPS,
                          FilingKey.COA_CORPS,
                          FilingKey.COD_CORPS,
                          FilingKey.COO_CORPS,
                          FilingKey.CHANGE_OF_RECEIVERS_AMEND,
                          FilingKey.CHANGE_OF_RECEIVERS_APPOINT,
                          FilingKey.CHANGE_OF_RECEIVERS_CEASE,
                          FilingKey.CHANGE_OF_RECEIVERS_ADDRESS,
                          FilingKey.CORRCTN,
                          FilingKey.COURT_ORDER,
                          FilingKey.VOL_DISS,
                          FilingKey.ADM_DISS,
                          FilingKey.PUT_BACK_OFF,
                          FilingKey.REGISTRARS_NOTATION,
                          FilingKey.REGISTRARS_ORDER,
                          FilingKey.REVIEW_IMPORTED_DATA])),
        ('staff_active_corps_liquidators_partial_enabled', Business.State.ACTIVE, ['BC', 'BEN', 'CC', 'ULC'], 'staff', [STAFF_ROLE], 'changeOfLiquidators.appointLiquidator,changeOfLiquidators.ceaseLiquidator,changeOfLiquidators.changeAddressLiquidator,changeOfLiquidators.intentToLiquidate',
         expected_lookup([FilingKey.ADMN_FRZE,
                          FilingKey.ALTERATION,
                          FilingKey.AR_CORPS,
                          FilingKey.COA_CORPS,
                          FilingKey.COD_CORPS,
                          FilingKey.CHANGE_OF_LIQUIDATORS_APPOINT,
                          FilingKey.CHANGE_OF_LIQUIDATORS_INTENT,
                          FilingKey.COO_CORPS,
                          FilingKey.CORRCTN,
                          FilingKey.COURT_ORDER,
                          FilingKey.VOL_DISS,
                          FilingKey.ADM_DISS,
                          FilingKey.PUT_BACK_OFF,
                          FilingKey.REGISTRARS_NOTATION,
                          FilingKey.REGISTRARS_ORDER,
                          FilingKey.REVIEW_IMPORTED_DATA])),
    ]
)
def test_allowed_filings_specific_disabled(monkeypatch, app, session, jwt,
                                           test_name, state, legal_types, username, roles, enabled_filings, expected):
    """Assert that filings requiring the enabled-specific-filings flag are not allowed when the flag doesn't specifiy them."""
    with jwt_request_context(app, jwt, roles=roles, username=username):
        monkeypatch.setattr(
            'legal_api.services.flags.value',
            lambda flag, _user, _account_id: enabled_filings
            if flag == 'enabled-specific-filings' else ['reviewImportedData'] if flag == 'enable-new-feature' else {}
        )
        monkeypatch.setattr(
            'business_model.models.User.get_or_create_user_by_jwt',
            lambda _: None
        )
        for legal_type in legal_types:
            identifier = (f'BC{random.SystemRandom().getrandbits(0x58)}')[:9]
            business = factory_business(identifier=identifier,
                                        entity_type=legal_type,
                                        state=state)
            allowed_filing_types = get_allowed_filings(business, state, legal_type, jwt)
            assert allowed_filing_types == expected


@pytest.mark.parametrize(
    'enabled_features, expected',
    [
        (['reviewImportedData'], True),
        ([], False),
    ],
)
def test_allowed_filings_review_imported_data_feature_flag(monkeypatch, app, jwt, enabled_features, expected):
    """Assert that Review Imported Data is exposed only when its feature flag is enabled."""
    with jwt_request_context(app, jwt, roles=[STAFF_ROLE], username='staff'):
        monkeypatch.setattr(
            'legal_api.services.flags.value',
            lambda flag, _user, _account_id: enabled_features if flag == 'enable-new-feature' else '',
        )
        allowable_filings = get_allowable_filings_dict()

    assert ('reviewImportedData' in allowable_filings['staff'][Business.State.ACTIVE]) is expected
    assert ('reviewImportedData' in allowable_filings['general'][Business.State.ACTIVE]) is expected
    if not expected:
        assert all(
            'reviewImportedData' not in business_state_dict
            for user_type_dict in allowable_filings.values()
            for business_state_dict in user_type_dict.values()
        )


@pytest.mark.parametrize(
    'test_name,username,roles,dods,expected',
    [
        # active business - staff user
        ('staff_allowed_no_dod_filings', 'staff', [STAFF_ROLE], [],
         expected_lookup([FilingKey.ADMN_FRZE,
                          FilingKey.AR_CORPS,
                          FilingKey.COA_CORPS,
                          FilingKey.COD_CORPS,
                          FilingKey.CHANGE_OF_LIQUIDATORS_APPOINT,
                          FilingKey.CHANGE_OF_LIQUIDATORS_INTENT,
                          FilingKey.COO_CORPS,
                          FilingKey.CHANGE_OF_RECEIVERS_AMEND,
                          FilingKey.CHANGE_OF_RECEIVERS_APPOINT,
                          FilingKey.CHANGE_OF_RECEIVERS_CEASE,
                          FilingKey.CHANGE_OF_RECEIVERS_ADDRESS,
                          FilingKey.CORRCTN,
                          FilingKey.COURT_ORDER,
                          FilingKey.ADM_DISS,
                          FilingKey.DELAY_DISS,
                          FilingKey.PUT_BACK_OFF,
                          FilingKey.REGISTRARS_NOTATION,
                          FilingKey.REGISTRARS_ORDER,
                          FilingKey.REVIEW_IMPORTED_DATA,
                          FilingKey.TRANSITION,
                          ])),
        ('staff_allowed_public_user_dod_filings',
         'staff',
         [STAFF_ROLE],
         [{ 'date': datetime.utcnow() + datedelta(days=-3), 'user': 'public' }, { 'date': datetime.utcnow() + datedelta(days=-2), 'user': 'public' }],
         expected_lookup([FilingKey.ADMN_FRZE,
                          FilingKey.AR_CORPS,
                          FilingKey.COA_CORPS,
                          FilingKey.COD_CORPS,
                          FilingKey.CHANGE_OF_LIQUIDATORS_APPOINT,
                          FilingKey.CHANGE_OF_LIQUIDATORS_INTENT,
                          FilingKey.COO_CORPS,
                          FilingKey.CHANGE_OF_RECEIVERS_AMEND,
                          FilingKey.CHANGE_OF_RECEIVERS_APPOINT,
                          FilingKey.CHANGE_OF_RECEIVERS_CEASE,
                          FilingKey.CHANGE_OF_RECEIVERS_ADDRESS,
                          FilingKey.CORRCTN,
                          FilingKey.COURT_ORDER,
                          FilingKey.ADM_DISS,
                          FilingKey.DELAY_DISS,
                          FilingKey.PUT_BACK_OFF,
                          FilingKey.REGISTRARS_NOTATION,
                          FilingKey.REGISTRARS_ORDER,
                          FilingKey.REVIEW_IMPORTED_DATA,
                          FilingKey.TRANSITION,
                          ])),
        ('basic_user_allowed_no_dod_filings',
         'basic_user',
         [BASIC_USER],
         [],
         expected_lookup([FilingKey.AR_CORPS,
                          FilingKey.COA_CORPS,
                          FilingKey.COD_CORPS,
                          FilingKey.COO_CORPS,
                          FilingKey.DELAY_DISS,
                          FilingKey.REVIEW_IMPORTED_DATA,
                          FilingKey.TRANSITION,
                          FilingKey.TRANSPARENCY_REGISTER_ANNUAL,
                          FilingKey.TRANSPARENCY_REGISTER_CHANGE,
                          FilingKey.TRANSPARENCY_REGISTER_INITIAL])),
        ('basic_user_allowed_staff_dod_filings',
         'basic_user',
         [BASIC_USER],
         [{ 'date': datetime.utcnow() + datedelta(days=-3), 'user': 'staff' }, { 'date': datetime.utcnow() + datedelta(days=-2), 'user': 'staff' }],
         expected_lookup([FilingKey.AR_CORPS,
                          FilingKey.COA_CORPS,
                          FilingKey.COD_CORPS,
                          FilingKey.COO_CORPS,
                          FilingKey.DELAY_DISS,
                          FilingKey.REVIEW_IMPORTED_DATA,
                          FilingKey.TRANSITION,
                          FilingKey.TRANSPARENCY_REGISTER_ANNUAL,
                          FilingKey.TRANSPARENCY_REGISTER_CHANGE,
                          FilingKey.TRANSPARENCY_REGISTER_INITIAL])),
        ('basic_user_allowed_1_public_user_dod_filings',
         'basic_user',
         [BASIC_USER],
         [{ 'date': datetime.utcnow() + datedelta(days=-3), 'user': 'public' }, { 'date': datetime.utcnow() + datedelta(days=-2), 'user': 'staff' }],
         expected_lookup([FilingKey.AR_CORPS,
                          FilingKey.COA_CORPS,
                          FilingKey.COD_CORPS,
                          FilingKey.COO_CORPS,
                          FilingKey.DELAY_DISS,
                          FilingKey.REVIEW_IMPORTED_DATA,
                          FilingKey.TRANSITION,
                          FilingKey.TRANSPARENCY_REGISTER_ANNUAL,
                          FilingKey.TRANSPARENCY_REGISTER_CHANGE,
                          FilingKey.TRANSPARENCY_REGISTER_INITIAL])),
        ('basic_user_not_allowed_2_public_user_dod_filings',
         'basic_user',
         [BASIC_USER],
         [{ 'date': datetime.utcnow() + datedelta(days=-3), 'user': 'public' }, { 'date': datetime.utcnow() + datedelta(days=-2), 'user': 'public' }],
         expected_lookup([FilingKey.AR_CORPS,
                          FilingKey.COA_CORPS,
                          FilingKey.COD_CORPS,
                          FilingKey.COO_CORPS,
                          FilingKey.REVIEW_IMPORTED_DATA,
                          FilingKey.TRANSITION,
                          FilingKey.TRANSPARENCY_REGISTER_ANNUAL,
                          FilingKey.TRANSPARENCY_REGISTER_CHANGE,
                          FilingKey.TRANSPARENCY_REGISTER_INITIAL])),
        ('basic_user_allowed_1_current_1_prev',
         'basic_user',
         [BASIC_USER],
         [{ 'date': datetime.utcnow() + datedelta(days=-3), 'user': 'public' }, { 'date': datetime.utcnow() + datedelta(days=-40), 'user': 'public' }],
         expected_lookup([FilingKey.AR_CORPS,
                          FilingKey.COA_CORPS,
                          FilingKey.COD_CORPS,
                          FilingKey.COO_CORPS,
                          FilingKey.DELAY_DISS,
                          FilingKey.REVIEW_IMPORTED_DATA,
                          FilingKey.TRANSITION,
                          FilingKey.TRANSPARENCY_REGISTER_ANNUAL,
                          FilingKey.TRANSPARENCY_REGISTER_CHANGE,
                          FilingKey.TRANSPARENCY_REGISTER_INITIAL])),
    ]
)
def test_get_allowed_filings_blocker_max_delays(monkeypatch, app, session, jwt, test_name, username, roles, dods, expected):
    """Assert that get allowed returns valid filings when business is in dissolution."""
    with jwt_request_context(app, jwt, roles=roles, username=username):
        monkeypatch.setattr(
            'legal_api.services.flags.value',
            lambda flag, _user, _account_id: "changeOfLiquidators.appointLiquidator,changeOfLiquidators.ceaseLiquidator,changeOfLiquidators.changeAddressLiquidator,changeOfLiquidators.intentToLiquidate,changeOfLiquidators.liquidationReport,changeOfReceivers.amendReceiver,changeOfReceivers.appointReceiver,changeOfReceivers.ceaseReceiver,changeOfReceivers.changeAddressReceiver,dissolution.delay,transition"
            if flag == 'enabled-specific-filings' else ['reviewImportedData'] if flag == 'enable-new-feature' else {}
        )
        monkeypatch.setattr(
            'business_model.models.User.get_or_create_user_by_jwt',
            lambda _: None
        )

        identifier = 'BC7654321'
        business = factory_business(identifier=identifier, entity_type=Business.LegalTypes.COMP)
        delay_filing_json = {
            'filing': {
                'header': {
                    'name': 'dissolution'
                },
                'dissolution': {
                    'dissolutionType': 'delay',
                    'delayType': 'custom'
                }
            }
        }
        for delay in dods:
            filing = factory_completed_filing(business, delay_filing_json, delay['date'], None, None, 'dissolution', 'delay')
            if delay['user'] == 'staff':
                filing.submitter_roles = 'staff'
                filing.save()
        batch = factory_batch()
        batch_processing = factory_batch_processing(
            batch_id=batch.id,
            business_id=business.id,
            identifier=identifier,
            trigger_date=datetime.utcnow() + datedelta(days=10)
        )
        batch_processing.created_date = datetime.utcnow() + datedelta(days=-10)
        batch_processing.save()

        filing_types = get_allowed_filings(business, Business.State.ACTIVE, Business.LegalTypes.COMP, jwt)
        assert filing_types == expected


@pytest.mark.parametrize(
    'test_name,username,roles,in_liquidation_date,last_lr_year,expected',
    [
        ('staff_allowed_all_1', 'staff', [STAFF_ROLE], datetime.now() - datedelta(years=2), None,
         expected_lookup([FilingKey.ADMN_FRZE,
                          FilingKey.ALTERATION,
                          FilingKey.COA_CORPS,
                          FilingKey.COD_CORPS,
                          FilingKey.CHANGE_OF_LIQUIDATORS_APPOINT,
                          FilingKey.CHANGE_OF_LIQUIDATORS_CEASE,
                          FilingKey.CHANGE_OF_LIQUIDATORS_ADDRESS,
                          # FilingKey.CHANGE_OF_LIQUIDATORS_INTENT, - Block intentToLiquidate when business is in liquidation
                          FilingKey.CHANGE_OF_LIQUIDATORS_REPORT,
                          FilingKey.COO_CORPS,
                          FilingKey.CHANGE_OF_RECEIVERS_AMEND,
                          FilingKey.CHANGE_OF_RECEIVERS_APPOINT,
                          FilingKey.CHANGE_OF_RECEIVERS_CEASE,
                          FilingKey.CHANGE_OF_RECEIVERS_ADDRESS,
                          FilingKey.CORRCTN,
                          FilingKey.COURT_ORDER,
                          FilingKey.VOL_DISS,
                          FilingKey.ADM_DISS,
                          FilingKey.PUT_BACK_OFF,
                          FilingKey.REGISTRARS_NOTATION,
                          FilingKey.REGISTRARS_ORDER,
                          FilingKey.REVIEW_IMPORTED_DATA,
                          FilingKey.TRANSITION,
                          ])),
        ('staff_allowed_no_lr_1', 'staff', [STAFF_ROLE], datetime.now() - datedelta(years=2), datetime.now().year,
         expected_lookup([FilingKey.ADMN_FRZE,
                          FilingKey.ALTERATION,
                          FilingKey.COA_CORPS,
                          FilingKey.COD_CORPS,
                          FilingKey.CHANGE_OF_LIQUIDATORS_APPOINT,
                          FilingKey.CHANGE_OF_LIQUIDATORS_CEASE,
                          FilingKey.CHANGE_OF_LIQUIDATORS_ADDRESS,
                          # FilingKey.CHANGE_OF_LIQUIDATORS_INTENT, - Block intentToLiquidate when business is in liquidation
                          FilingKey.COO_CORPS,
                          FilingKey.CHANGE_OF_RECEIVERS_AMEND,
                          FilingKey.CHANGE_OF_RECEIVERS_APPOINT,
                          FilingKey.CHANGE_OF_RECEIVERS_CEASE,
                          FilingKey.CHANGE_OF_RECEIVERS_ADDRESS,
                          FilingKey.CORRCTN,
                          FilingKey.COURT_ORDER,
                          FilingKey.VOL_DISS,
                          FilingKey.ADM_DISS,
                          FilingKey.PUT_BACK_OFF,
                          FilingKey.REGISTRARS_NOTATION,
                          FilingKey.REGISTRARS_ORDER,
                          FilingKey.REVIEW_IMPORTED_DATA,
                          FilingKey.TRANSITION,
                          ])),
        ('staff_allowed_no_lr_2', 'staff', [STAFF_ROLE], datetime.now(), None,
         expected_lookup([FilingKey.ADMN_FRZE,
                          FilingKey.ALTERATION,
                          FilingKey.COA_CORPS,
                          FilingKey.COD_CORPS,
                          FilingKey.CHANGE_OF_LIQUIDATORS_APPOINT,
                          FilingKey.CHANGE_OF_LIQUIDATORS_CEASE,
                          FilingKey.CHANGE_OF_LIQUIDATORS_ADDRESS,
                          # FilingKey.CHANGE_OF_LIQUIDATORS_INTENT, - Block intentToLiquidate when business is in liquidation
                          FilingKey.COO_CORPS,
                          FilingKey.CHANGE_OF_RECEIVERS_AMEND,
                          FilingKey.CHANGE_OF_RECEIVERS_APPOINT,
                          FilingKey.CHANGE_OF_RECEIVERS_CEASE,
                          FilingKey.CHANGE_OF_RECEIVERS_ADDRESS,
                          FilingKey.CORRCTN,
                          FilingKey.COURT_ORDER,
                          FilingKey.VOL_DISS,
                          FilingKey.ADM_DISS,
                          FilingKey.PUT_BACK_OFF,
                          FilingKey.REGISTRARS_NOTATION,
                          FilingKey.REGISTRARS_ORDER,
                          FilingKey.REVIEW_IMPORTED_DATA,
                          FilingKey.TRANSITION,
                          ])),
        ('basic_user_not_allowed',
         'basic_user',
         [BASIC_USER],
         datetime.now() - datedelta(years=2),
         None,
         expected_lookup([FilingKey.ALTERATION,
                          FilingKey.COA_CORPS,
                          FilingKey.COD_CORPS,
                          FilingKey.COO_CORPS,
                          FilingKey.REVIEW_IMPORTED_DATA,
                          FilingKey.TRANSITION,
                          FilingKey.TRANSPARENCY_REGISTER_ANNUAL,
                          FilingKey.TRANSPARENCY_REGISTER_CHANGE,
                          FilingKey.TRANSPARENCY_REGISTER_INITIAL]))
    ]
)
def test_get_allowed_filings_in_liquidation(monkeypatch, app, session, jwt, test_name, username, roles, in_liquidation_date, last_lr_year, expected):
    """Assert that get allowed returns valid filings when business is in liquidation."""
    with jwt_request_context(app, jwt, roles=roles, username=username):
        monkeypatch.setattr(
            'legal_api.services.flags.value',
            lambda flag, _user, _account_id: "changeOfLiquidators.appointLiquidator,changeOfLiquidators.ceaseLiquidator,changeOfLiquidators.changeAddressLiquidator,changeOfLiquidators.intentToLiquidate,changeOfLiquidators.liquidationReport,changeOfReceivers.amendReceiver,changeOfReceivers.appointReceiver,changeOfReceivers.ceaseReceiver,changeOfReceivers.changeAddressReceiver,dissolution.delay,transition"
            if flag == 'enabled-specific-filings' else ['reviewImportedData'] if flag == 'enable-new-feature' else {}
        )
        monkeypatch.setattr(
            'business_model.models.User.get_or_create_user_by_jwt',
            lambda _: None
        )

        identifier = 'BC7654321'
        business: Business = factory_business(identifier=identifier, entity_type=Business.LegalTypes.COMP, in_liquidation_date=in_liquidation_date, last_lr_year=last_lr_year)
        filing_types = get_allowed_filings(business, Business.State.ACTIVE, Business.LegalTypes.COMP, jwt)
        assert filing_types == expected


def test_get_allowed_filings_in_liquidation_intent_to_liquidate_blocked_when_in_liquidation(monkeypatch, app, session, jwt):
    """Assert that intentToLiquidate is blocked if already in liquidation."""
    with jwt_request_context(app, jwt, roles=[STAFF_ROLE], username='staff'):
        monkeypatch.setattr(
            'legal_api.services.flags.value',
            lambda flag, _user, _account_id: "changeOfLiquidators.intentToLiquidate"
            if flag == 'enabled-specific-filings' else {}
        )
        monkeypatch.setattr(
            'legal_api.models.User.get_or_create_user_by_jwt',
            lambda _: None
        )

        identifier = 'BC7654321'

        # intentToLiquidate allowed when business not in liquidation
        business_normal = factory_business(
            identifier=identifier, 
            entity_type=Business.LegalTypes.COMP, 
            in_liquidation_date=None
        )
        filings_normal = get_allowed_filings(business_normal, Business.State.ACTIVE, Business.LegalTypes.COMP, jwt)
        assert any(f['name'] == 'changeOfLiquidators' and f.get('type') == 'intentToLiquidate' for f in filings_normal)

        # intentToLiquidate NOT allowed when business in liquidation
        business_in_liquidation = factory_business(
            identifier=identifier, 
            entity_type=Business.LegalTypes.COMP, 
            in_liquidation_date=datetime.now()
        )
        filings_in_liquidation = get_allowed_filings(business_in_liquidation, Business.State.ACTIVE, Business.LegalTypes.COMP, jwt)
        assert not any(f['name'] == 'changeOfLiquidators' and f.get('type') == 'intentToLiquidate' for f in filings_in_liquidation)


def create_incomplete_filing(business,
                             filing_name,
                             filing_status,
                             filing_dict: dict = copy.deepcopy(ANNUAL_REPORT),
                             filing_type=None,
                             filing_sub_type=None,
                             is_future_effective=False):
    """Create an incomplete filing of a given status."""
    filing_dict['filing']['header']['name'] = filing_name
    if filing_dict:
        filing_dict = copy.deepcopy(filing_dict)
    filing = factory_filing(business=business,
                            data_dict=filing_dict,
                            filing_sub_type=filing_sub_type,
                            is_future_effective=is_future_effective)
    filing.skip_status_listener = True
    filing._status = filing_status
    filing._filing_type = filing_type
    filing._filing_sub_type = filing_sub_type
    return filing


def create_filing(business, filing_type, filing_sub_type=None):
    """Create a state filing."""
    filing_key = filing_type
    if filing_sub_type:
        filing_key = f'{filing_type}.{filing_sub_type}'
    filing_dict = copy.deepcopy(FILING_DATA.get(filing_key, None))
    filing_dict['filing']['header']['name'] = filing_type
    if filing_sub_type:
        filing_sub_type_key = Filing.FILING_SUB_TYPE_KEYS.get(filing_type, None)
        filing_dict['filing'][filing_type][filing_sub_type_key] = filing_sub_type
    filing = factory_completed_filing(business=business,
                                      data_dict=filing_dict,
                                      filing_type=filing_type,
                                      filing_sub_type=filing_sub_type)
    return filing


# ----------------------------------------------------------------------------
# get_allowable_actions — DBC field wiring.
#
# Confirms the authorization response includes ``digitalBusinessCard`` and
# ``digitalBusinessCardPreconditions`` and that they're sourced from the
# legal-api DBC wrappers (which themselves resolve the LD flag and delegate
# to ``business_registry_digital_credentials``).
# ----------------------------------------------------------------------------


@patch('legal_api.services.authz.get_digital_credentials_preconditions',
       return_value={"attestBusiness": "Test Co", "attestName": "Test User", "attestRoles": []})
@patch('legal_api.services.authz.are_digital_credentials_allowed', return_value=True)
@patch('legal_api.services.authz.get_allowed_filings', return_value=[])
@patch('legal_api.services.authz.is_competent_authority', return_value=False)
def test_get_allowable_actions_includes_dbc_fields(
    mock_comp_auth, mock_allowed_filings, mock_dbc_allowed, mock_dbc_preconditions,
    app, session, jwt,
):
    """``get_allowable_actions`` exposes digitalBusinessCard + preconditions, sourced from the DBC wrappers."""
    with jwt_request_context(app, jwt, roles=[PUBLIC_USER], username='test'):
        business = create_business(Business.LegalTypes.SOLE_PROP.value, Business.State.ACTIVE)

        result = get_allowable_actions(jwt, business)

    assert result['digitalBusinessCard'] is True
    assert result['digitalBusinessCardPreconditions'] == {
        "attestBusiness": "Test Co",
        "attestName": "Test User",
        "attestRoles": [],
    }
    mock_dbc_allowed.assert_called_once_with(business, jwt)
    mock_dbc_preconditions.assert_called_once_with(business)


@patch('legal_api.services.authz.get_digital_credentials_preconditions', return_value={})
@patch('legal_api.services.authz.are_digital_credentials_allowed', return_value=False)
@patch('legal_api.services.authz.get_allowed_filings', return_value=[])
@patch('legal_api.services.authz.is_competent_authority', return_value=False)
def test_get_allowable_actions_dbc_fields_when_not_allowed(
    mock_comp_auth, mock_allowed_filings, mock_dbc_allowed, mock_dbc_preconditions,
    app, session, jwt,
):
    """When DBC is not allowed for the business, the field is False but still present."""
    with jwt_request_context(app, jwt, roles=[PUBLIC_USER], username='test'):
        business = create_business(Business.LegalTypes.SOLE_PROP.value, Business.State.ACTIVE)

        result = get_allowable_actions(jwt, business)

    assert result['digitalBusinessCard'] is False
    assert result['digitalBusinessCardPreconditions'] == {}


@pytest.mark.parametrize('legal_type', ['BC', 'BEN', 'CP', 'SP', 'GP', 'ULC'])
@pytest.mark.parametrize(
    'filing_status',
    [
        Filing.Status.DRAFT.value,
        Filing.Status.PENDING.value,
        Filing.Status.PAID.value,
        Filing.Status.ERROR.value,
    ],
)
def test_court_order_blocked_by_incomplete_correction(monkeypatch, app, session, jwt, legal_type, filing_status):
    """Assert courtOrder is not allowed when business has an incomplete correction filing."""
    with jwt_request_context(app, jwt, roles=[STAFF_ROLE], username='staff'):
        monkeypatch.setattr('legal_api.services.flags.value', lambda *a, **kw: '')
        monkeypatch.setattr(
            'legal_api.models.User.get_or_create_user_by_jwt',
            lambda _: None
        )
        business = create_business(legal_type, Business.State.ACTIVE)
        create_incomplete_filing(
            business=business,
            filing_name='correction',
            filing_status=filing_status,
            filing_dict=FILING_DATA.get('correction', None),
            filing_type='correction',
        )
        assert is_allowed(business, Business.State.ACTIVE, 'courtOrder', legal_type, jwt) is False
        allowed_filings = get_allowed_filings(business, Business.State.ACTIVE, legal_type, jwt)
        assert 'courtOrder' not in [f['name'] for f in allowed_filings]


def test_court_order_allowed_when_correction_completed_or_other_incomplete(monkeypatch, app, session, jwt):
    """Assert courtOrder is allowed when correction is completed or other filings are incomplete."""
    with jwt_request_context(app, jwt, roles=[STAFF_ROLE], username='staff'):
        monkeypatch.setattr('legal_api.services.flags.value', lambda *a, **kw: '')
        monkeypatch.setattr(
            'legal_api.models.User.get_or_create_user_by_jwt',
            lambda _: None
        )
        # other draft filing eg annualReport should not block courtOrder
        business = create_business('BC', Business.State.ACTIVE)
        create_incomplete_filing(
            business=business,
            filing_name='annualReport',
            filing_status=Filing.Status.DRAFT.value,
            filing_type='annualReport',
        )
        assert is_allowed(business, Business.State.ACTIVE, 'courtOrder', 'BC', jwt) is True
        allowed_filings = get_allowed_filings(business, Business.State.ACTIVE, 'BC', jwt)
        assert 'courtOrder' in [f['name'] for f in allowed_filings]

        # completed correction should not block courtOrder
        business2 = create_business('BEN', Business.State.ACTIVE)
        factory_completed_filing(
            business2,
            FILING_DATA.get('correction', copy.deepcopy(FILING_TEMPLATE)),
            filing_type='correction',
        )
        assert is_allowed(business2, Business.State.ACTIVE, 'courtOrder', 'BEN', jwt) is True
        allowed_filings2 = get_allowed_filings(business2, Business.State.ACTIVE, 'BEN', jwt)
        assert 'courtOrder' in [f['name'] for f in allowed_filings2]


@pytest.mark.parametrize('legal_type', ['BC', 'BEN', 'CC', 'ULC', 'CP', 'SP', 'GP'])
def test_court_order_blocked_by_incomplete_correction_historical(monkeypatch, app, session, jwt, legal_type):
    """Assert courtOrder is blocked by incomplete correction for historical business."""
    with jwt_request_context(app, jwt, roles=[STAFF_ROLE], username='staff'):
        monkeypatch.setattr('legal_api.services.flags.value', lambda *a, **kw: '')
        monkeypatch.setattr(
            'legal_api.models.User.get_or_create_user_by_jwt',
            lambda _: None
        )

        business = create_business(legal_type, Business.State.HISTORICAL)

        # no incomplete correction -> allow courtOrder
        assert is_allowed(business, Business.State.HISTORICAL, 'courtOrder', legal_type, jwt) is True

        # incomplete correction -> block courtOrder
        create_incomplete_filing(
            business=business,
            filing_name='correction',
            filing_status=Filing.Status.DRAFT.value,
            filing_dict=FILING_DATA.get('correction', None),
            filing_type='correction',
        )
        assert is_allowed(business, Business.State.HISTORICAL, 'courtOrder', legal_type, jwt) is False
        allowed_filings = get_allowed_filings(business, Business.State.HISTORICAL, legal_type, jwt)
        assert 'courtOrder' not in [f['name'] for f in allowed_filings]


BYPASS_PERMISSION = 'FILE_OVER_EXISTING_DRAFT'


def _mock_bypass_flags(monkeypatch, bypass_types):
    """Mock the LD flags consumed by get_allowed_filings and the draft bypass."""
    def _value(flag, *_args, **_kwargs):
        if flag == 'enable-staff-draft-filing-bypass':
            return bypass_types
        if flag == 'enabled-specific-filings':
            return 'changeOfLiquidators.appointLiquidator,changeOfLiquidators.ceaseLiquidator'
        return {}

    monkeypatch.setattr('legal_api.services.flags.value', _value)
    monkeypatch.setattr('business_model.models.User.get_or_create_user_by_jwt', lambda _: None)


@pytest.mark.parametrize('test_name,permissions,flag_value,expected', [
    ('no_permission', [], ['changeOfAddress'], []),
    ('none_permissions', None, ['changeOfAddress'], []),
    ('other_permission', ['STAFF_FILINGS'], ['changeOfAddress'], []),
    ('single', [BYPASS_PERMISSION], ['changeOfAddress'], ['changeOfAddress']),
    ('multiple', [BYPASS_PERMISSION], ['changeOfAddress', 'changeOfDirectors'],
     ['changeOfAddress', 'changeOfDirectors']),
    ('sub_type_key', [BYPASS_PERMISSION], ['changeOfLiquidators.appointLiquidator'],
     ['changeOfLiquidators.appointLiquidator']),
    ('empty_flag', [BYPASS_PERMISSION], [], []),
    ('none_flag', [BYPASS_PERMISSION], None, []),
    # a comma string would substring-match in callers; non-list values fail closed
    ('string_flag_fails_closed', [BYPASS_PERMISSION], 'changeOfAddress,changeOfDirectors', []),
])
def test_get_staff_draft_bypass_filing_types(monkeypatch, app, jwt, test_name, permissions, flag_value, expected):
    """Assert the bypass allowlist is read from the flag only when the user holds the permission."""
    with jwt_request_context(app, jwt, roles=[STAFF_ROLE], username='staff'):
        _mock_bypass_flags(monkeypatch, flag_value)
        with patch.object(PermissionService, 'get_authorized_permissions_for_user', return_value=permissions):
            assert get_staff_draft_bypass_filing_types() == expected


@pytest.mark.parametrize('test_name,flag_value,filing_type,filing_sub_type,expected', [
    ('parent_key', ['changeOfAddress'], 'changeOfAddress', None, True),
    ('parent_key_covers_sub_types', ['changeOfLiquidators'], 'changeOfLiquidators', 'appointLiquidator', True),
    ('sub_type_key', ['changeOfLiquidators.appointLiquidator'], 'changeOfLiquidators', 'appointLiquidator', True),
    ('sub_type_key_other_sub_type', ['changeOfLiquidators.appointLiquidator'],
     'changeOfLiquidators', 'ceaseLiquidator', False),
    ('not_listed', ['changeOfAddress'], 'annualReport', None, False),
    ('no_substring_match', ['dissolution.delay'], 'dissolution', None, False),
    ('string_flag_fails_closed', 'changeOfAddress', 'changeOfAddress', None, False),
    ('none_flag', None, 'changeOfAddress', None, False),
])
def test_is_draft_rebase_scoped_filing(monkeypatch, app, jwt, test_name, flag_value, filing_type,
                                       filing_sub_type, expected):
    """Assert the enforcement scope matches the allowlist keys without a permission check."""
    with jwt_request_context(app, jwt, roles=[STAFF_ROLE], username='staff'):
        _mock_bypass_flags(monkeypatch, flag_value)
        assert is_draft_rebase_scoped_filing(filing_type, filing_sub_type) is expected


def _allowed_names(business, jwt, permissions):
    with patch.object(PermissionService, 'get_authorized_permissions_for_user', return_value=permissions):
        allowed = get_allowed_filings(business, Business.State.ACTIVE, 'BC', jwt)
    return {(f['name'], f.get('type')) for f in allowed}


@pytest.mark.parametrize('test_name,permissions,blocker_status,expected_address,expected_directors', [
    ('draft_bypassed', [BYPASS_PERMISSION], Filing.Status.DRAFT.value, True, False),
    ('draft_no_permission', [], Filing.Status.DRAFT.value, False, False),
    ('paid_still_blocks', [BYPASS_PERMISSION], Filing.Status.PAID.value, False, False),
    ('pending_still_blocks', [BYPASS_PERMISSION], Filing.Status.PENDING.value, False, False),
    ('error_still_blocks', [BYPASS_PERMISSION], Filing.Status.ERROR.value, False, False),
    ('awaiting_review_still_blocks', [BYPASS_PERMISSION], Filing.Status.AWAITING_REVIEW.value, False, False),
    ('change_requested_still_blocks', [BYPASS_PERMISSION], Filing.Status.CHANGE_REQUESTED.value, False, False),
    ('approved_still_blocks', [BYPASS_PERMISSION], Filing.Status.APPROVED.value, False, False),
])
def test_get_allowed_filings_staff_draft_bypass(monkeypatch, app, session, jwt, test_name, permissions,
                                                blocker_status, expected_address, expected_directors):
    """Assert only allowlisted types bypass a DRAFT blocker and only for users holding the permission."""
    with jwt_request_context(app, jwt, roles=[STAFF_ROLE], username='staff'):
        _mock_bypass_flags(monkeypatch, ['changeOfAddress'])
        business = create_business('BC', Business.State.ACTIVE)
        create_incomplete_filing(business=business, filing_name='annualReport', filing_status=blocker_status,
                                 filing_type='annualReport')

        allowed = _allowed_names(business, jwt, permissions)

        assert (('changeOfAddress', None) in allowed) is expected_address
        assert (('changeOfDirectors', None) in allowed) is expected_directors


@pytest.mark.parametrize('test_name,permissions,correction_status,expected_court_order', [
    ('draft_correction_bypassed', [BYPASS_PERMISSION], Filing.Status.DRAFT.value, True),
    ('draft_correction_no_permission', [], Filing.Status.DRAFT.value, False),
    ('pending_correction_still_blocks', [BYPASS_PERMISSION], Filing.Status.PENDING.value, False),
])
def test_get_allowed_filings_bypass_ignores_draft_corrections(monkeypatch, app, session, jwt, test_name,
                                                              permissions, correction_status, expected_court_order):
    """Assert a DRAFT correction's INCOMPLETE_CORRECTION blocker is bypassed for allowlisted types."""
    with jwt_request_context(app, jwt, roles=[STAFF_ROLE], username='staff'):
        _mock_bypass_flags(monkeypatch, ['courtOrder'])
        business = create_business('BC', Business.State.ACTIVE)
        create_incomplete_filing(business=business, filing_name='correction', filing_status=correction_status,
                                 filing_type='correction')

        allowed = _allowed_names(business, jwt, permissions)

        assert (('courtOrder', None) in allowed) is expected_court_order


def test_get_allowed_filings_no_blockers_unchanged_by_bypass(monkeypatch, app, session, jwt):
    """Assert the bypass permission does not alter the allowed filings when the business has no blockers."""
    with jwt_request_context(app, jwt, roles=[STAFF_ROLE], username='staff'):
        _mock_bypass_flags(monkeypatch, ['changeOfAddress'])
        business = create_business('BC', Business.State.ACTIVE)

        assert _allowed_names(business, jwt, [BYPASS_PERMISSION]) == _allowed_names(business, jwt, [])


def test_get_allowed_filings_bypass_ignored_when_ignoring_draft_blockers(monkeypatch, app, session, jwt):
    """Assert the allowlist is not consulted when draft blockers are already ignored."""
    with jwt_request_context(app, jwt, roles=[STAFF_ROLE], username='staff'):
        _mock_bypass_flags(monkeypatch, ['changeOfAddress'])
        business = create_business('BC', Business.State.ACTIVE)
        create_incomplete_filing(business=business, filing_name='annualReport',
                                 filing_status=Filing.Status.DRAFT.value, filing_type='annualReport')
        with patch.object(PermissionService, 'get_authorized_permissions_for_user',
                          return_value=[BYPASS_PERMISSION]):
            allowed = get_allowed_filings(business, Business.State.ACTIVE, 'BC', jwt, is_ignore_draft_blockers=True)

        names = {f['name'] for f in allowed}
        assert {'changeOfAddress', 'changeOfDirectors'} <= names


@pytest.mark.parametrize('test_name,bypass_types,expect_appoint,expect_cease', [
    ('sub_type_key', ['changeOfLiquidators.appointLiquidator'], True, False),
    ('parent_key', ['changeOfLiquidators'], True, True),
    ('other_sub_type_key', ['changeOfLiquidators.intentToLiquidate'], False, False),
])
def test_get_allowed_filings_staff_draft_bypass_sub_types(monkeypatch, app, session, jwt, test_name, bypass_types,
                                                          expect_appoint, expect_cease):
    """Assert sub-type allowlist entries use 'filingType.subType' keys while the parent key covers all sub-types."""
    with jwt_request_context(app, jwt, roles=[STAFF_ROLE], username='staff'):
        _mock_bypass_flags(monkeypatch, bypass_types)
        business = create_business('BC', Business.State.ACTIVE)
        create_incomplete_filing(business=business, filing_name='annualReport',
                                 filing_status=Filing.Status.DRAFT.value, filing_type='annualReport')

        allowed = _allowed_names(business, jwt, [BYPASS_PERMISSION])

        assert (('changeOfLiquidators', 'appointLiquidator') in allowed) is expect_appoint
        # ceaseLiquidator additionally requires the business to be in liquidation, so only assert the exclusion
        if not expect_cease:
            assert ('changeOfLiquidators', 'ceaseLiquidator') not in allowed


@pytest.mark.parametrize('test_name,filing_status,ignore_drafts,draft_only,expected', [
    ('draft_blocks', Filing.Status.DRAFT.value, False, False, True),
    ('awaiting_review_blocks', Filing.Status.AWAITING_REVIEW.value, False, False, True),
    ('change_requested_blocks', Filing.Status.CHANGE_REQUESTED.value, False, False, True),
    ('approved_blocks', Filing.Status.APPROVED.value, False, False, True),
    ('draft_ignored', Filing.Status.DRAFT.value, True, False, False),
    ('awaiting_review_ignored', Filing.Status.AWAITING_REVIEW.value, True, False, False),
    ('change_requested_ignored', Filing.Status.CHANGE_REQUESTED.value, True, False, False),
    ('approved_ignored', Filing.Status.APPROVED.value, True, False, False),
    ('draft_only_ignores_draft', Filing.Status.DRAFT.value, True, True, False),
    ('draft_only_awaiting_review_blocks', Filing.Status.AWAITING_REVIEW.value, True, True, True),
    ('draft_only_change_requested_blocks', Filing.Status.CHANGE_REQUESTED.value, True, True, True),
    ('draft_only_approved_blocks', Filing.Status.APPROVED.value, True, True, True),
    ('draft_only_paid_blocks', Filing.Status.PAID.value, True, True, True),
    ('draft_only_pending_blocks', Filing.Status.PENDING.value, True, True, True),
    ('draft_only_ignored_without_ignore_flag', Filing.Status.DRAFT.value, False, True, True),
])
def test_has_blocker_filing_draft_status_only(app, session, test_name, filing_status, ignore_drafts, draft_only,
                                              expected):
    """Assert has_blocker_filing only ignores DRAFT filings when draft_status_only is set."""
    business = create_business('BC', Business.State.ACTIVE)
    create_incomplete_filing(business=business, filing_name='annualReport', filing_status=filing_status,
                             filing_type='annualReport')

    assert has_blocker_filing(business, ignore_drafts, draft_status_only=draft_only) is expected
    # the blocker check loads the filings once and gets the same answer from that list
    blockers = business_blocker_check(business, ignore_drafts, draft_status_only=draft_only)
    assert blockers[BusinessBlocker.DRAFT_PENDING] is expected


@pytest.mark.parametrize('test_name, roles, in_review_type, in_review_status, expected_blocked, expected_allowed', [
    ('staff_in_review', [STAFF_ROLE], 'agmExtension', Filing.Status.AWAITING_REVIEW.value,
     ['agmExtension', 'annualReport'], ['changeOfAddress', 'changeOfDirectors']),
    ('general_in_review', [BASIC_USER], 'agmExtension', Filing.Status.AWAITING_REVIEW.value,
     ['agmExtension', 'annualReport'], ['changeOfAddress', 'changeOfDirectors']),
    ('staff_declined', [STAFF_ROLE], 'agmExtension', Filing.Status.REJECTED.value,
     [], ['agmExtension', 'annualReport', 'changeOfAddress', 'changeOfDirectors']),
    ('general_declined', [BASIC_USER], 'agmExtension', Filing.Status.REJECTED.value,
     [], ['agmExtension', 'annualReport', 'changeOfAddress', 'changeOfDirectors']),
    ('staff_other_filing_in_review', [STAFF_ROLE], 'agmLocationChange', Filing.Status.AWAITING_REVIEW.value,
     ['agmExtension', 'annualReport', 'changeOfAddress', 'changeOfDirectors'], []),
])
def test_is_allowed_agm_extension_in_review(monkeypatch, app, session, jwt, test_name, roles, in_review_type,
                                            in_review_status, expected_blocked, expected_allowed):
    """Assert that an AGM Extension in review only blocks the Annual Report and another AGM Extension."""
    with jwt_request_context(app, jwt, roles=roles, username='username'):
        monkeypatch.setattr('legal_api.services.flags.value', lambda *a, **kw: '')
        monkeypatch.setattr('legal_api.models.User.get_or_create_user_by_jwt', lambda _: None)
        business = create_business('BC', Business.State.ACTIVE)
        create_incomplete_filing(business=business, filing_name=in_review_type, filing_status=in_review_status,
                                 filing_dict=FILING_DATA[in_review_type], filing_type=in_review_type)
        is_agm_extension_in_review = (in_review_type == 'agmExtension'
                                      and in_review_status == Filing.Status.AWAITING_REVIEW.value)

        blockers = business_blocker_check(business)
        assert blockers[BusinessBlocker.AGM_EXTENSION_IN_REVIEW] is is_agm_extension_in_review
        assert has_blocker_filing(business) is (in_review_type != 'agmExtension')
        for filing_type in expected_blocked:
            assert is_allowed(business, Business.State.ACTIVE, filing_type, 'BC', jwt) is False
        for filing_type in expected_allowed:
            assert is_allowed(business, Business.State.ACTIVE, filing_type, 'BC', jwt) is True

        # an existing draft skips the draft blockers, not the request in review
        draft = create_incomplete_filing(business=business, filing_name='annualReport',
                                         filing_status=Filing.Status.DRAFT.value, filing_type='annualReport')
        assert is_allowed(business, Business.State.ACTIVE, 'annualReport', 'BC', jwt, None, draft) \
            is not is_agm_extension_in_review


def test_get_allowed_filings_staff_draft_bypass_agm_extension_in_review(monkeypatch, app, session, jwt):
    """Assert the staff draft bypass does not lift the block of an AGM Extension in review."""
    with jwt_request_context(app, jwt, roles=[STAFF_ROLE], username='staff'):
        _mock_bypass_flags(monkeypatch, ['annualReport', 'changeOfAddress'])
        business = create_business('BC', Business.State.ACTIVE)
        create_incomplete_filing(business=business, filing_name='agmExtension',
                                 filing_status=Filing.Status.AWAITING_REVIEW.value,
                                 filing_dict=FILING_DATA['agmExtension'], filing_type='agmExtension')
        create_incomplete_filing(business=business, filing_name='changeOfDirectors',
                                 filing_status=Filing.Status.DRAFT.value, filing_type='changeOfDirectors')

        allowed = _allowed_names(business, jwt, [BYPASS_PERMISSION])

        assert ('changeOfAddress', None) in allowed
        assert ('annualReport', None) not in allowed


@pytest.mark.parametrize('test_name, flag_value, expected', [
    ('feature_present', ['reviewImportedData', 'authV2Tasks'], True),
    ('feature_absent', ['reviewImportedData'], False),
    ('flag_value_none', None, False),
])
def test_is_new_feature_enabled(monkeypatch, app, jwt, test_name, flag_value, expected):
    """Assert that a feature is enabled only when it is in the enable-new-feature flag."""
    from legal_api.services.authz import is_new_feature_enabled
    with jwt_request_context(app, jwt, roles=[PUBLIC_USER]):
        monkeypatch.setattr('legal_api.services.flags.value',
                            lambda flag, _user, _account_id: flag_value if flag == 'enable-new-feature' else '')
        assert is_new_feature_enabled('authV2Tasks') is expected


def test_log_unauthorized_request_logs_account_id_header(app, jwt, caplog):
    """Assert that the denial warning carries the Account-Id header, username and app-name."""
    from legal_api.services.authz import log_unauthorized_request
    headers = {'app-name': 'business-dashboard-ui'}
    with jwt_request_context(app, jwt, roles=[PUBLIC_USER], account_id='2468', **headers), \
            caplog.at_level('WARNING'):
        log_unauthorized_request('tasks', 'CP7654321')

    assert 'Unauthorized request for tasks: CP7654321, from username: ' in caplog.text
    assert 'accountId: 2468, app-name: business-dashboard-ui' in caplog.text


def test_log_unauthorized_request_strips_line_breaks(app, jwt, caplog):
    """Assert that line breaks in request input cannot start a new log entry."""
    from legal_api.services.authz import log_unauthorized_request
    with jwt_request_context(app, jwt, roles=[PUBLIC_USER]), caplog.at_level('WARNING'):
        log_unauthorized_request('tasks', 'CP7654321\r\nforged entry')

    assert 'Unauthorized request for tasks: CP7654321forged entry, from username: ' in caplog.text


@pytest.mark.parametrize('test_name, flag_on, is_authorized, expected', [
    ('gate_on_not_authorized', True, False, True),
    ('gate_on_authorized', True, True, False),
    ('gate_off_not_authorized', False, False, False),
])
def test_auth_v2_denied(monkeypatch, app, jwt, caplog, test_name, flag_on, is_authorized, expected):
    """Assert that the auth-v2 gate denies (and logs) only when it is on and the caller is not authorized."""
    from legal_api.services import authz
    monkeypatch.setattr(authz, 'is_new_feature_enabled', lambda feature: flag_on)
    monkeypatch.setattr(authz, 'authorized', lambda identifier, jwt, action: is_authorized)
    with jwt_request_context(app, jwt, roles=[PUBLIC_USER]), caplog.at_level('WARNING'):
        assert authz.auth_v2_denied('authV2Tasks', 'tasks', 'CP7654321', jwt, ['view']) is expected

    assert ('Unauthorized request for tasks: CP7654321' in caplog.text) is expected


@pytest.mark.parametrize('test_name, flag_on, account_id, linking_key, expected_header', [
    ('gate_on_account_sent', True, '2468', None, '2468'),
    ('gate_off_account_sent', False, '2468', None, None),
    ('gate_on_no_account', True, '', None, None),
    ('gate_on_placeholder_zero', True, '0', None, None),
    ('gate_on_placeholder_undefined', True, 'undefined', None, None),
    ('gate_on_placeholder_null', True, 'null', None, None),
    ('gate_on_linking_key', True, '2468', 'test-linking-key', '2468'),
    ('gate_off_linking_key', False, '2468', 'test-linking-key', None),
])
def test_authorized_scopes_to_account(monkeypatch, app, jwt, requests_mock,
                                      test_name, flag_on, account_id, linking_key, expected_header):
    """Assert that only a real Account-Id reaches auth, with the gate on, with or without a linking key."""
    from legal_api.services import authz
    monkeypatch.setattr(authz, 'is_new_feature_enabled', lambda feature: flag_on)
    auth_mock = requests_mock.get(f"{app.config['AUTH_SVC_URL']}/entities/CP7654321/authorizations",
                                  json={'roles': ['view', 'edit']})
    extra_headers = {'Account-Linking-Key': linking_key} if linking_key else {}
    with jwt_request_context(app, jwt, roles=[PUBLIC_USER], account_id=account_id, **extra_headers):
        assert authz.authorized('CP7654321', jwt, ['edit'])

    assert auth_mock.last_request.headers.get('Account-Id') == expected_header
    assert auth_mock.last_request.headers.get('Account-Linking-Key') == linking_key


@pytest.mark.parametrize('test_name, flag_on, expected_log', [
    ('gate_on', True, True),
    ('gate_off', False, False),
])
def test_authorized_account_denied(monkeypatch, app, jwt, requests_mock, caplog, test_name, flag_on, expected_log):
    """Assert that an account without the roles is denied, and logged when the account-scoped gate is on."""
    from legal_api.services import authz
    monkeypatch.setattr(authz, 'is_new_feature_enabled', lambda feature: flag_on)
    requests_mock.get(f"{app.config['AUTH_SVC_URL']}/entities/CP7654321/authorizations", json={})
    with jwt_request_context(app, jwt, roles=[PUBLIC_USER], account_id='2468'), caplog.at_level('WARNING'):
        assert not authz.authorized('CP7654321', jwt, ['edit'])

    assert ('Unauthorized request for account-scoped entity access: CP7654321' in caplog.text) is expected_log


@pytest.mark.parametrize('test_name, validate_status, validate_json, expected', [
    ('linked_key_valid', HTTPStatus.OK, {'accountId': 999, 'vendorAccountId': 2468}, 999),
    ('linked_key_refused', HTTPStatus.FORBIDDEN, {'message': 'Invalid or unauthorized linking key.'}, None),
    ('linked_key_or_claim_missing', HTTPStatus.BAD_REQUEST, {'message': 'Account-Linking-Key header required.'}, None),
])
def test_get_linked_account_id(app, jwt, requests_mock, test_name, validate_status, validate_json, expected):
    """Assert the firm account is returned when auth validates the linking key."""
    requests_mock.get(f"{app.config['AUTH_SVC_URL']}/linking-keys/validate",
                      json=validate_json, status_code=validate_status)
    with jwt_request_context(app, jwt, roles=[PUBLIC_USER], **{'Account-Linking-Key': 'test-linking-key'}):
        assert get_linked_account_id(jwt.get_token_auth_header()) == expected


@pytest.mark.parametrize('test_name, account_scope_on, account_id, expected_header', [
    ('linked_key_account_scope_on', True, '2468', '2468'),
    ('linked_key_account_scope_off', False, '2468', None),
])
def test_get_linked_account_id_forwards_headers(monkeypatch, app, jwt, requests_mock,
                                                test_name, account_scope_on, account_id, expected_header):
    """Assert validate gets the linking key, and the vendor Account-Id scoped the same as other auth calls."""
    mock_new_feature(monkeypatch, 'authV2AccountId', account_scope_on)
    validate_mock = requests_mock.get(f"{app.config['AUTH_SVC_URL']}/linking-keys/validate",
                                      json={'accountId': 999, 'vendorAccountId': 2468})
    with jwt_request_context(app, jwt, roles=[PUBLIC_USER], account_id=account_id,
                             **{'Account-Linking-Key': 'test-linking-key'}):
        get_linked_account_id(jwt.get_token_auth_header())

    assert validate_mock.last_request.headers.get('Account-Linking-Key') == 'test-linking-key'
    assert validate_mock.last_request.headers.get('Account-Id') == expected_header


def test_account_products_cached_per_caller(app, jwt, requests_mock):
    """Assert one member's cached products are not served to another caller sending the same Account-Id."""
    from legal_api.services.authz import get_account_products
    products_url = f"{app.config['AUTH_SVC_URL']}/orgs/2468/products?include_hidden=true"

    requests_mock.get(products_url, json=[{'code': 'CA_SEARCH', 'subscriptionStatus': 'ACTIVE'}])
    with jwt_request_context(app, jwt, roles=[PUBLIC_USER], username='member', account_id='2468'):
        assert get_account_products(jwt.get_token_auth_header())

    requests_mock.get(products_url, status_code=HTTPStatus.FORBIDDEN)
    with jwt_request_context(app, jwt, roles=[PUBLIC_USER], username='not-a-member', account_id='2468',
                             extra_claims={'sub': 'a-different-caller'}):
        assert get_account_products(jwt.get_token_auth_header()) is None


@pytest.mark.parametrize('test_name, auth_response', [
    ('connection_error', {'exc': requests.exceptions.ConnectionError}),
    ('timeout', {'exc': requests.exceptions.Timeout}),
    ('server_error', {'status_code': HTTPStatus.BAD_GATEWAY}),
])
def test_authorized_auth_unavailable(app, jwt, requests_mock, test_name, auth_response):
    """Assert that an auth outage raises a 503 instead of reading as not authorized."""
    requests_mock.get(f"{app.config['AUTH_SVC_URL']}/entities/CP7654321/authorizations", **auth_response)
    with jwt_request_context(app, jwt, roles=[PUBLIC_USER], account_id=''), \
            pytest.raises(AuthServiceUnavailableError) as excinfo:
        authorized('CP7654321', jwt, ['edit'])

    assert excinfo.value.code == HTTPStatus.SERVICE_UNAVAILABLE


def test_authorized_auth_denial_is_not_an_outage(app, jwt, requests_mock):
    """Assert that a 4xx from auth still reads as not authorized."""
    requests_mock.get(f"{app.config['AUTH_SVC_URL']}/entities/CP7654321/authorizations",
                      status_code=HTTPStatus.FORBIDDEN)
    with jwt_request_context(app, jwt, roles=[PUBLIC_USER], account_id=''):
        assert not authorized('CP7654321', jwt, ['edit'])


def test_has_product_auth_unavailable(app, jwt, requests_mock):
    """Assert that an auth outage reads as no product, so the CA_SEARCH pass never fails a request."""
    from legal_api.services.authz import has_product
    requests_mock.get(f"{app.config['AUTH_SVC_URL']}/orgs/1357/products?include_hidden=true",
                      exc=requests.exceptions.ConnectionError)
    with jwt_request_context(app, jwt, roles=[PUBLIC_USER], account_id='1357'):
        assert not has_product('CA_SEARCH', jwt.get_token_auth_header())


def test_is_account_member_auth_unavailable_not_cached(app, jwt, requests_mock):
    """Assert that an auth outage raises a 503 for a membership check and is not cached as a denial."""
    from legal_api.services.authz import is_account_member
    products_url = f"{app.config['AUTH_SVC_URL']}/orgs/1359/products?include_hidden=true"

    with jwt_request_context(app, jwt, roles=[PUBLIC_USER], account_id='1359'):
        requests_mock.get(products_url, exc=requests.exceptions.ConnectionError)
        with pytest.raises(AuthServiceUnavailableError):
            is_account_member(jwt, '1359')

        requests_mock.get(products_url, json=[])
        assert is_account_member(jwt, '1359')


@pytest.mark.parametrize('test_name, roles, flag_on, expected, calls_auth', [
    ('public_user_gate_on', [PUBLIC_USER], True, True, True),
    ('basic_gate_on', [BASIC_USER], True, True, True),
    ('other_role_gate_on', ['NONE'], True, False, False),
    ('no_roles_gate_on', [], True, False, False),
    ('other_role_gate_off', ['NONE'], False, True, True),
])
def test_authorized_user_roles(monkeypatch, app, jwt, requests_mock, caplog,
                               test_name, roles, flag_on, expected, calls_auth):
    """Assert that a caller without a basic / public user role never reaches auth when authV2UserRoles is on."""
    mock_new_feature(monkeypatch, 'authV2UserRoles', flag_on)
    auth_mock = requests_mock.get(f"{app.config['AUTH_SVC_URL']}/entities/CP7654321/authorizations",
                                  json={'roles': ['view', 'edit']})
    with jwt_request_context(app, jwt, roles=roles, account_id=''), caplog.at_level('WARNING'):
        assert authorized('CP7654321', jwt, ['edit']) is expected

    assert auth_mock.called is calls_auth
    assert ('Unauthorized request for entity access without a basic or public user role: CP7654321'
            in caplog.text) is not expected
