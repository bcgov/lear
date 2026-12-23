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

import requests

from legal_api.services.namex import METADATA_IDENTITY_URL, NameXService, namex_id_token_header

NAMEX_URL = "https://namex-api-dev.example.run.app/api/v1"


def _token_response(text="gcp-token"):
    resp = MagicMock()
    resp.text = text
    resp.raise_for_status.return_value = None
    return resp


def test_id_token_header_uses_origin_audience(app, mocker):
    """Assert the token is fetched for the namex origin and sent in X-Serverless-Authorization."""
    get = mocker.patch("requests.get", return_value=_token_response())
    with app.app_context():
        header = namex_id_token_header(NAMEX_URL)
    assert header == {"X-Serverless-Authorization": "Bearer gcp-token"}
    get.assert_called_once()
    assert get.call_args.args[0] == METADATA_IDENTITY_URL
    assert get.call_args.kwargs["params"] == {"audience": "https://namex-api-dev.example.run.app"}
    assert get.call_args.kwargs["headers"] == {"Metadata-Flavor": "Google"}


def test_id_token_header_skips_non_https(app, mocker):
    """Assert no token is fetched for local or http urls."""
    get = mocker.patch("requests.get")
    with app.app_context():
        assert namex_id_token_header("http://localhost:5000/api/v1") == {}
        assert namex_id_token_header(None) == {}
    get.assert_not_called()


def test_id_token_header_failure_is_ignored(app, mocker):
    """Assert a metadata server failure doesn't break the namex call."""
    mocker.patch("requests.get", side_effect=requests.exceptions.ConnectionError("no metadata"))
    with app.app_context():
        assert namex_id_token_header(NAMEX_URL) == {}


def test_query_nr_number_sends_both_tokens(app, mocker):
    """Assert the namex call keeps the keycloak token and adds the cloud run token."""
    app.config["NAMEX_SVC_URL"] = NAMEX_URL
    mocker.patch("legal_api.services.namex.AccountService.get_bearer_token", return_value="kc-token")
    get = mocker.patch("requests.get", side_effect=[_token_response(), MagicMock(status_code=200)])
    with app.app_context():
        NameXService.query_nr_number("NR 1234567")
    headers = get.call_args_list[1].kwargs["headers"]
    assert headers["Authorization"] == "Bearer kc-token"
    assert headers["X-Serverless-Authorization"] == "Bearer gcp-token"
