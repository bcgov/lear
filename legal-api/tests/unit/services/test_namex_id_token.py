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
"""Tests for the cloud run id token sent on namex api calls."""
from unittest.mock import MagicMock

from legal_api.services.namex import NameXService

NAMEX_URL = "https://namex-api-dev.example.run.app/api/v1"


def test_query_nr_number_sends_both_tokens(app, mocker):
    """Assert the namex call keeps the keycloak token and adds the cloud run token."""
    app.config["NAMEX_SVC_URL"] = NAMEX_URL
    mocker.patch("legal_api.services.namex.AccountService.get_bearer_token", return_value="kc-token")
    get = mocker.patch("requests.get", side_effect=[MagicMock(text="gcp-token"), MagicMock(status_code=200)])
    with app.app_context():
        NameXService.query_nr_number("NR 1234567")
    assert get.call_args_list[0].kwargs["params"] == {"audience": "https://namex-api-dev.example.run.app"}
    headers = get.call_args_list[1].kwargs["headers"]
    assert headers["Authorization"] == "Bearer kc-token"
    assert headers["X-Serverless-Authorization"] == "Bearer gcp-token"
