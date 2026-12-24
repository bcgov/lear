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
"""This module holds general utility functions and helpers for the main package."""
import json
from http import HTTPStatus
from typing import Any, ClassVar
from urllib.parse import urlparse

import requests
from flask import current_app, has_request_context

from flask_jwt_oidc import JwtManager


class AccountService:
    """Wrapper to call Authentication Services.

    @TODO:
      - Add init (set auth, jwt, etc. vars)
      - Add auth api call wrapper (see legal_api/services/authz.py).
      - Cache and refresh / retry token as needed to reduce calls.
    """

    BEARER: ClassVar[str] = "Bearer "
    CONTENT_TYPE_JSON: ClassVar[dict[str, str]] = {"Content-Type": "application/json"}
    METADATA_IDENTITY_URL: ClassVar[str] = (
        "http://metadata.google.internal/computeMetadata/v1/instance/service-accounts/default/identity"
    )

    jwt: ClassVar[JwtManager | None] = None

    try:
        timeout = int(current_app.config.get("ACCOUNT_SVC_TIMEOUT", 20))
    except Exception:
        timeout = 20

    @classmethod
    def get_id_token_header(cls, url: str) -> dict:
        """Return a cloud run id token header for calling url, empty if it can't be fetched."""
        parsed = urlparse(url or "")
        if parsed.scheme != "https":
            return {}
        try:
            # cloud run IAM token from the metadata server, sent next to the keycloak token in Authorization
            resp = requests.get(cls.METADATA_IDENTITY_URL,
                                params={"audience": f"{parsed.scheme}://{parsed.netloc}"},
                                headers={"Metadata-Flavor": "Google"},
                                timeout=5)
            resp.raise_for_status()
            return {"X-Serverless-Authorization": cls.BEARER + resp.text}
        except Exception as err:
            current_app.logger.warning(f"Cloud run id token fetch failed: {err}")
            return {}

    @classmethod
    def get_bearer_token(cls):
        """Get a valid Bearer token for the service to use."""
        token_url = current_app.config.get("ACCOUNT_SVC_AUTH_URL")
        client_id = current_app.config.get("ACCOUNT_SVC_CLIENT_ID")
        client_secret = current_app.config.get("ACCOUNT_SVC_CLIENT_SECRET")

        data = "grant_type=client_credentials"

        # get service account token
        res = requests.post(url=token_url,
                            data=data,
                            headers={"content-type": "application/x-www-form-urlencoded"},
                            auth=(client_id, client_secret),
                            timeout=cls.timeout)

        try:
            return res.json().get("access_token")
        except Exception:
            return None

    @classmethod
    def create_affiliation(cls,  # noqa: PLR0913
                           account: int,
                           business_registration: str,
                           business_name: str | None = None,
                           corp_type_code: str = "TMP",
                           corp_sub_type_code: str | None = None,
                           pass_code: str = "",
                           details: dict | None = None,
                           flags: Any | None = None):
        """Affiliate a business to an account."""
        current_app.logger.info(f"Creating affiliation of {business_registration} for {account}")
        auth_url = current_app.config.get("AUTH_SVC_URL")
        account_svc_entity_url = f"{auth_url}/entities"
        account_svc_affiliate_url = f"{auth_url}/orgs/{account}/affiliations"

        token = cls.get_bearer_token()

        if not token:
            current_app.logger.info("Missing token for affiliation call")
            return HTTPStatus.UNAUTHORIZED

        # Create an entity record
        entity_data = {
            "businessIdentifier": business_registration,
            "corpTypeCode": corp_type_code,
            "name": business_name or business_registration
        }
        if corp_sub_type_code:
            entity_data["corpSubTypeCode"] = corp_sub_type_code

        entity_record = requests.post(
            url=account_svc_entity_url,
            headers={**cls.CONTENT_TYPE_JSON,
                     "Authorization": cls.BEARER + token},
            data=json.dumps(entity_data),
            timeout=cls.timeout
        )

        # Create an account:business affiliation
        # headers with conditional sandbox override
        headers = {**cls.CONTENT_TYPE_JSON, "Authorization": cls.BEARER + token}
        if flags and flags.is_on("enable-sandbox"):
            current_app.logger.info("Appending Environment-Override = sandbox header to create affiliation call")
            headers["Environment-Override"] = "sandbox"

        affiliate_data = {
            "businessIdentifier": business_registration,
            "passCode": pass_code
        }
        if details:
            affiliate_data["entityDetails"] = details
        affiliate = requests.post(
            url=account_svc_affiliate_url,
            headers=headers,
            data=json.dumps(affiliate_data),
            timeout=cls.timeout
        )

        # @TODO delete affiliation and entity record next sprint when affiliation service is updated
        if affiliate.status_code != HTTPStatus.CREATED or entity_record.status_code != HTTPStatus.CREATED:
            return HTTPStatus.BAD_REQUEST
        return HTTPStatus.OK

    @classmethod
    def update_entity(cls,
                      business_registration: str,
                      business_name: str,
                      corp_type_code: str,
                      state: str | None = None):
        """Update an entity."""
        auth_url = current_app.config.get("AUTH_SVC_URL")
        account_svc_entity_url = f"{auth_url}/entities"

        token = cls.get_bearer_token()

        if not token:
            return HTTPStatus.UNAUTHORIZED

        # Create an entity record
        entity_data = {
            "businessIdentifier": business_registration,
            "corpTypeCode": corp_type_code,
            "name": business_name
        }
        if state:
            entity_data["state"] = state

        entity_record = requests.patch(
            url=account_svc_entity_url + "/" + business_registration,
            headers={**cls.CONTENT_TYPE_JSON,
                     "Authorization": cls.BEARER + token},
            data=json.dumps(entity_data),
            timeout=cls.timeout
        )

        if entity_record.status_code != HTTPStatus.OK:
            return HTTPStatus.BAD_REQUEST
        return HTTPStatus.OK

    @classmethod
    def delete_affiliation(cls, account: int, business_registration: str) -> dict:
        """Affiliate a business to an account.

        @TODO Update this when account affiliation is changed next sprint.
        """
        auth_url = current_app.config.get("AUTH_SVC_URL")
        account_svc_entity_url = f"{auth_url}/entities"
        account_svc_affiliate_url = f"{auth_url}/orgs/{account}/affiliations"

        token = cls.get_bearer_token()

        # Delete an account:business affiliation
        affiliate = requests.delete(
            url=account_svc_affiliate_url + "/" + business_registration,
            headers={**cls.CONTENT_TYPE_JSON,
                     "Authorization": cls.BEARER + token},
            timeout=cls.timeout
        )
        # Delete an entity record
        entity_record = requests.delete(
            url=account_svc_entity_url + "/" + business_registration,
            headers={**cls.CONTENT_TYPE_JSON,
                     "Authorization": cls.BEARER + token},
            timeout=cls.timeout
        )

        if affiliate.status_code != HTTPStatus.OK \
                or entity_record.status_code not in (HTTPStatus.OK, HTTPStatus.NO_CONTENT):
            return HTTPStatus.BAD_REQUEST
        return HTTPStatus.OK

    @classmethod
    def get_account_by_affiliated_identifier(cls, identifier: str, flags: Any | None = None):
        """Return the account affiliated to the business."""
        token = cls.get_bearer_token()
        auth_url = current_app.config.get("AUTH_SVC_URL")
        url = f"{auth_url}/orgs?affiliation={identifier}"

        # headers with conditional sandbox override
        headers = {**cls.CONTENT_TYPE_JSON, "Authorization": cls.BEARER + token}
        if flags and flags.is_on("enable-sandbox"):
            current_app.logger.info("Appending Environment-Override = sandbox header to get account affiliation info")
            headers["Environment-Override"] = "sandbox"
        res = requests.get(url=url, headers=headers)
        try:
            return res.json()
        except Exception:
            current_app.logger.error("Failed to get response")
            return None

    @classmethod
    def get_affiliations(cls, account: int):
        """Affiliate a business to an account."""
        auth_url = current_app.config.get("AUTH_SVC_URL")
        account_svc_affiliate_url = f"{auth_url}/orgs/{account}/affiliations"

        token = cls.get_bearer_token()

        if not token:
            current_app.logger.error("Not Authorized")
            return None

        affiliates = requests.get(
            url=account_svc_affiliate_url,
            headers={**cls.CONTENT_TYPE_JSON,
                     "Authorization": cls.BEARER + token},
            timeout=cls.timeout
        )

        if affiliates.status_code == HTTPStatus.OK:
            return affiliates.json().get("entities")

        return None

    @classmethod
    def get_contacts(cls, org_id: str, user_token: str | None = None):
        """Get contacts for the business.
        Fetch Completing Party Details from Auth API.
        - GET /orgs/{org_id}/memeberships for user contacts details
        - GET /orgs/{org_id} for org contacts details
        """
        auth_url = current_app.config.get("AUTH_SVC_URL")

        if user_token:
            token = user_token
        elif has_request_context():
            try:
                if not cls.jwt:
                    cls.jwt = JwtManager(current_app)
                token = cls.jwt.get_token_auth_header()
            except Exception:
                token = cls.get_bearer_token()
        else:
            token = cls.get_bearer_token()

        user_response = requests.get(
            url=f"{auth_url}/users/@me",
            headers={**cls.CONTENT_TYPE_JSON,
                     "Authorization": cls.BEARER + token},
            timeout=cls.timeout
        )

        org_info_response = requests.get(
            url=f"{auth_url}/orgs/{org_id}",
            headers={**cls.CONTENT_TYPE_JSON,
                     "Authorization": cls.BEARER + token},
            timeout=cls.timeout
        )

        if user_response.status_code != HTTPStatus.OK or org_info_response.status_code != HTTPStatus.OK:
            return None
        
        try:
            user_data = user_response.json()
            org_info = org_info_response.json()

            first_name = user_data.get("firstname", "")
            last_name = user_data.get("lastname", "")

            user_contacts = user_data.get("contacts", [])
            email = ""
            if user_contacts and len(user_contacts) > 0 and user_contacts[0].get("email"):
                # BCSC
                email = user_contacts[0].get("email", "")
            elif user_data.get("email"):
                # IDIR
                email = user_data.get("email", "")

            mailing_address = org_info.get("mailingAddress", {})
            if not mailing_address:
                current_app.logger.warning(f"No mailing address found for org {org_id}")
                mailing_address = {}
            contact = {
                "street": mailing_address.get("street", ""),
                "city": mailing_address.get("city", ""),
                "region": mailing_address.get("region", ""),
                "country": mailing_address.get("country", ""),
                "postalCode": mailing_address.get("postalCode", ""),
                "firstName": first_name,
                "lastName": last_name,
                "email": email,
                "streetAdditional": mailing_address.get("streetAdditional", ""),
                "deliveryInstructions": mailing_address.get("deliveryInstructions", "")
            }
            return {"contacts": [contact]}
        except Exception as e:
            current_app.logger.error(f"Error fetching contacts: {e}")
        return None
