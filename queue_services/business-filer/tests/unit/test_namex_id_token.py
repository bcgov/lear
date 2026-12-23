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

from business_filer.filing_processors.filing_components.name_request import (
    METADATA_IDENTITY_URL,
    namex_id_token_header,
)

NAMEX_URL = "https://namex-api-dev.example.run.app/api/v1"


def test_id_token_header_uses_origin_audience(app, mocker):
    """Assert the token is fetched for the namex origin and sent in X-Serverless-Authorization."""
    resp = MagicMock(text="gcp-token")
    get = mocker.patch("requests.get", return_value=resp)
    with app.app_context():
        header = namex_id_token_header(NAMEX_URL)
    assert header == {"X-Serverless-Authorization": "Bearer gcp-token"}
    assert get.call_args.args[0] == METADATA_IDENTITY_URL
    assert get.call_args.kwargs["params"] == {"audience": "https://namex-api-dev.example.run.app"}


def test_id_token_header_skips_non_https(app, mocker):
    """Assert no token is fetched for local or http urls."""
    get = mocker.patch("requests.get")
    with app.app_context():
        assert namex_id_token_header("http://localhost:5000/api/v1") == {}
    get.assert_not_called()


def test_id_token_header_failure_is_ignored(app, mocker):
    """Assert a metadata server failure doesn't break the namex call."""
    mocker.patch("requests.get", side_effect=requests.exceptions.ConnectionError("no metadata"))
    with app.app_context():
        assert namex_id_token_header(NAMEX_URL) == {}
