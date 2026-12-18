# Copyright © 2025 Province of British Columbia
#
# Licensed under the BSD 3 Clause License, (the "License");
# you may not use this file except in compliance with the License.
# The template for the license can be found here
#    https://opensource.org/license/bsd-3-clause/
#
# Redistribution and use in source and binary forms,
# with or without modification, are permitted provided that the
# following conditions are met:
#
# 1. Redistributions of source code must retain the above copyright notice,
#    this list of conditions and the following disclaimer.
#
# 2. Redistributions in binary form must reproduce the above copyright notice,
#    this list of conditions and the following disclaimer in the documentation
#    and/or other materials provided with the distribution.
#
# 3. Neither the name of the copyright holder nor the names of its contributors
#    may be used to endorse or promote products derived from this software
#    without specific prior written permission.
#
# THIS SOFTWARE IS PROVIDED BY THE COPYRIGHT HOLDERS AND CONTRIBUTORS “AS IS”
# AND ANY EXPRESS OR IMPLIED WARRANTIES, INCLUDING, BUT NOT LIMITED TO,
# THE IMPLIED WARRANTIES OF MERCHANTABILITY AND FITNESS FOR A PARTICULAR PURPOSE
# ARE DISCLAIMED. IN NO EVENT SHALL THE COPYRIGHT HOLDER OR CONTRIBUTORS BE
# LIABLE FOR ANY DIRECT, INDIRECT, INCIDENTAL, SPECIAL, EXEMPLARY, OR
# CONSEQUENTIAL DAMAGES (INCLUDING, BUT NOT LIMITED TO, PROCUREMENT OF
# SUBSTITUTE GOODS OR SERVICES; LOSS OF USE, DATA, OR PROFITS; OR BUSINESS
# INTERRUPTION) HOWEVER CAUSED AND ON ANY THEORY OF LIABILITY, WHETHER IN
# CONTRACT, STRICT LIABILITY, OR TORT (INCLUDING NEGLIGENCE OR OTHERWISE)
# ARISING IN ANY WAY OUT OF THE USE OF THIS SOFTWARE, EVEN IF ADVISED OF THE
# POSSIBILITY OF SUCH DAMAGE.
"""Tests for the legal-api call that holds a paid filing for staff."""
from http import HTTPStatus

import pytest
import requests

from business_pay.services import legal_api


class _Response:
    """What requests returns, reduced to what the client reads."""

    def __init__(self, status_code, payload):
        self.status_code = status_code
        self.ok = status_code == HTTPStatus.OK
        self.payload = payload

    def json(self):
        return self.payload


def _response(_mocker, status_code, payload):
    return _Response(status_code, payload)


@pytest.mark.parametrize("held", [True, False])
def test_hold_for_staff_review(app, mocker, held):
    """Assert the service account asks legal-api to hold the filing and returns its answer."""
    post = mocker.patch(
        "business_pay.services.legal_api.requests.post",
        side_effect=[
            _response(mocker, HTTPStatus.OK, {"access_token": "svc-token"}),
            _response(mocker, HTTPStatus.OK, {"held": held, "reviewId": 7}),
        ],
    )

    with app.app_context():
        assert legal_api.hold_for_staff_review(123) is held

    token_call, hold_call = post.call_args_list
    assert token_call.kwargs["url"] == "https://auth-token-url"
    assert token_call.kwargs["auth"] == ("client-id", "client-secret")
    assert hold_call.kwargs["url"] == (
        "https://legal-api-url/api/v2/internal/filings/123/agm-extension-review"
    )
    assert hold_call.kwargs["headers"] == {"Authorization": "Bearer svc-token"}


@pytest.mark.parametrize(
    "test_name, responses",
    [
        ("no token", [_response(None, HTTPStatus.UNAUTHORIZED, {})]),
        (
            "legal-api error",
            [
                _response(None, HTTPStatus.OK, {"access_token": "svc-token"}),
                _response(None, HTTPStatus.SERVICE_UNAVAILABLE, {}),
            ],
        ),
        (
            "legal-api not reached",
            [
                _response(None, HTTPStatus.OK, {"access_token": "svc-token"}),
                requests.ConnectionError("refused"),
            ],
        ),
    ],
)
def test_hold_for_staff_review_errors(app, mocker, test_name, responses):
    """Assert a call that did not get an answer from legal-api raises, so the queue message is retried."""
    mocker.patch("business_pay.services.legal_api.requests.post", side_effect=responses)

    with app.app_context(), pytest.raises(legal_api.LegalApiError):
        legal_api.hold_for_staff_review(123)
