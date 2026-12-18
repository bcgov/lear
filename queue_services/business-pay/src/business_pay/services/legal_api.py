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
"""Calls to legal-api, made with the entity service account."""
from http import HTTPStatus

import requests
from flask import current_app


class LegalApiError(Exception):
    """legal-api did not answer the call, so the queue message has to be retried."""


def _service_account_token() -> str:
    """Return a bearer token for the entity service account."""
    res = requests.post(
        url=current_app.config.get("ACCOUNT_SVC_AUTH_URL"),
        data="grant_type=client_credentials",
        headers={"content-type": "application/x-www-form-urlencoded"},
        auth=(
            current_app.config.get("ACCOUNT_SVC_CLIENT_ID"),
            current_app.config.get("ACCOUNT_SVC_CLIENT_SECRET"),
        ),
        timeout=current_app.config.get("ACCOUNT_SVC_TIMEOUT", 20),
    )
    if not (token := res.json().get("access_token") if res.ok else None):
        raise LegalApiError(f"no service account token: {res.status_code}")
    return token


def hold_for_staff_review(filing_id: int) -> bool:
    """Ask legal-api to hold the paid AGM Extension request for staff, when it is theirs to decide.

    legal-api opens the review and sets the filing to AWAITING_REVIEW. Returns True when the filing was held,
    False when it goes on to the filer as any filing. Raises LegalApiError when legal-api could not be asked.
    """
    url = f"{current_app.config.get('LEGAL_API_URL')}/internal/filings/{filing_id}/agm-extension-review"
    try:
        res = requests.post(
            url=url,
            headers={"Authorization": f"Bearer {_service_account_token()}"},
            timeout=current_app.config.get("ACCOUNT_SVC_TIMEOUT", 20),
        )
    except requests.RequestException as err:
        raise LegalApiError(
            f"legal-api not reached for filing {filing_id}: {err}"
        ) from err
    if res.status_code != HTTPStatus.OK:
        raise LegalApiError(
            f"legal-api answered {res.status_code} for filing {filing_id}"
        )
    return bool(res.json().get("held"))
