# Copyright © 2024 Province of British Columbia
#
# Licensed under the BSD 3 Clause License, (the 'License');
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
#
"""Test Suite to ensure the worker routines are working as expected."""
import asyncio
import base64
import random
from datetime import datetime
from datetime import timezone
from http import HTTPStatus

import pytest
from simple_cloudevent import SimpleCloudEvent, to_queue_message
from sqlalchemy import text

from business_pay.database import Filing


def create_filing(session, filing_id, filing_type, payment_token, status="PENDING"):
    sql = f"""
    INSERT into filings (id, effective_date,
    status, filing_type, payment_status_code,
    payment_id, payment_completion_date, source)
    VALUES (
    {filing_id}, '{datetime.now(timezone.utc)}',
    '{status}', '{filing_type}', 'PENDING',
    '{payment_token}', null, 'test runner');
    """
    try:
        session.execute(text(sql))
    except Exception as err:
        print(err)
        raise err


def create_review(session, filing_id, status):
    """Insert the review staff decide on for the filing."""
    now = datetime.now(timezone.utc)
    sql = f"""
    INSERT into reviews (id, filing_id, status, submission_date, creation_date)
    VALUES ({filing_id}, {filing_id}, '{status}', '{now}', '{now}');
    """
    session.execute(text(sql))


@pytest.mark.asyncio
async def test_not_message(app, client):
    # ... same code as before

    ##-# using test_client()
    def sync_test():
        # with app.test_client() as client:
        res = client.post("/")
        assert res.status_code == 200

    loop = asyncio.get_running_loop()
    await loop.run_in_executor(None, sync_test)


@pytest.mark.asyncio
async def test_no_message(app, session, client, client_id, future):  # , event_loop):
    """Return a 4xx when an no JSON present."""

    ##-# using test_client()
    def sync_test():
        # with app.test_client() as client:
        rv = client.post("/")
        assert rv.status_code == HTTPStatus.OK

    loop = asyncio.get_running_loop()
    await loop.run_in_executor(None, sync_test)


def create_test_payment_cloud_event(
    pay_token: str,
    pay_status: str = "COMPLETED",
    filing_id: int = None,
):
    ce = SimpleCloudEvent(
        id="fake-id",
        source="fake-for-tests",
        subject="fake-subject",
        type="bc.registry.payment",
        data={
            "id": pay_token,
            "statusCode": pay_status,
            "filingIdentifier": filing_id,
            "corpTypeCode": "BC",
        },
    )
    return ce


def create_test_envelope(ce: SimpleCloudEvent):
    #
    # This needs to mimic the envelope created by GCP PubSb when call a resource
    #
    envelope = {
        "subscription": "projects/PUBSUB_PROJECT_ID/subscriptions/SUBSCRIPTION_ID",
        "message": {
            "data": base64.b64encode(to_queue_message(ce)).decode("UTF-8"),
            "messageId": "10",
            "attributes": {},
        },
        "id": 1,
    }
    return envelope


def test_complete_worker(app, session, mocker):
    """Assert that payment tokens can be retrieved and decoded from the Queue."""
    filing_id = 12
    filing_type = "annualReport"
    payment_token = random.SystemRandom().getrandbits(0x58)

    # Mock the JWT callback for GCP
    claim = {
        "email_verified": app.config.get("SUB_SERVICE_ACCOUNT"),
        "email": app.config.get("SUB_SERVICE_ACCOUNT"),
    }
    mocker.patch("google.oauth2.id_token.verify_oauth2_token", return_value=claim)
    mocker.patch("business_pay.resources.pay_filer.publish_to_filer")
    mocker.patch("business_pay.resources.pay_filer.publish_to_emailer")

    #
    # TEST - Call the Flask endpoint with a GCP type message
    #
    with app.test_client() as client:
        create_filing(session, filing_id, filing_type, payment_token)
        ce = create_test_payment_cloud_event(
            pay_token=payment_token,
            pay_status="COMPLETED",
            filing_id=filing_id,
        )
        envelope = create_test_envelope(ce)
        headers = {
            "Authorization": "Bearer doesn't matter",
            "Content-Type": "application/json",
        }

        rv = client.post("/", json=envelope, headers=headers)

        # CHECK the call completed
        assert rv.status_code == HTTPStatus.OK


def send_payment_message(app, payment_token, filing_id):
    """Post a COMPLETED payment message for the payment token to the worker."""
    ce = create_test_payment_cloud_event(
        pay_token=payment_token,
        pay_status="COMPLETED",
        filing_id=filing_id,
    )
    headers = {
        "Authorization": "Bearer doesn't matter",
        "Content-Type": "application/json",
    }
    with app.test_client() as client:
        return client.post("/", json=create_test_envelope(ce), headers=headers)


def get_filing_payment_state(session, filing_id):
    """Return the status, payment status code and payment completion date saved for the filing."""
    sql = text(
        """
        SELECT status, payment_status_code, payment_completion_date
        FROM filings
        WHERE id = :filing_id
        """
    )
    return tuple(session.execute(sql, {"filing_id": filing_id}).one())


# rows saved by the worker stay in the test database for the whole run,
# so every case has its own filing id
@pytest.mark.parametrize(
    "test_name, filing_id, filing_type, status, review_status, expected_status, published",
    [
        ("pending", 13, "annualReport", "PENDING", None, "PAID", True),
        (
            "in review",
            14,
            "agmExtension",
            "AWAITING_REVIEW",
            "AWAITING_REVIEW",
            "AWAITING_REVIEW",
            False,
        ),
        ("rejected", 15, "agmExtension", "REJECTED", "REJECTED", "REJECTED", False),
        ("approved", 16, "agmExtension", "APPROVED", "APPROVED", "APPROVED", False),
        # the AGM Extension request is paid first, then held for staff
        (
            "paid before review",
            17,
            "agmExtension",
            "PENDING",
            "AWAITING_REVIEW",
            "AWAITING_REVIEW",
            False,
        ),
        # a continuation in is approved first, then paid
        (
            "paid after approval",
            18,
            "continuationIn",
            "PENDING",
            "APPROVED",
            "PAID",
            True,
        ),
    ],
)
def test_worker_payment_by_filing_status(
    app,
    session,
    mocker,
    test_name,
    filing_id,
    filing_type,
    status,
    review_status,
    expected_status,
    published,
):
    """Assert a filing staff decide on is held or kept, not published, when its payment completes."""
    payment_token = random.SystemRandom().getrandbits(0x58)
    expected_publish_count = 1 if published else 0

    # Mock the JWT callback for GCP
    claim = {
        "email_verified": app.config.get("SUB_SERVICE_ACCOUNT"),
        "email": app.config.get("SUB_SERVICE_ACCOUNT"),
    }
    mocker.patch("google.oauth2.id_token.verify_oauth2_token", return_value=claim)
    filer = mocker.patch("business_pay.resources.pay_filer.publish_to_filer")
    emailer = mocker.patch("business_pay.resources.pay_filer.publish_to_emailer")

    create_filing(session, filing_id, filing_type, payment_token, status)
    if review_status:
        create_review(session, filing_id, review_status)

    rv = send_payment_message(app, payment_token, filing_id)

    assert rv.status_code == HTTPStatus.OK
    saved_status, payment_status_code, payment_completion_date = (
        get_filing_payment_state(session, filing_id)
    )
    assert saved_status == expected_status
    assert payment_status_code == "COMPLETED"
    assert payment_completion_date
    assert filer.call_count == expected_publish_count
    assert emailer.call_count == expected_publish_count

    # the same payment message again is a duplicate, nothing changes
    rv = send_payment_message(app, payment_token, filing_id)

    assert rv.status_code == HTTPStatus.OK
    assert get_filing_payment_state(session, filing_id) == (
        expected_status,
        "COMPLETED",
        payment_completion_date,
    )
    assert filer.call_count == expected_publish_count
    assert emailer.call_count == expected_publish_count


def send_deleted_message(app, payment_token, filing_id, pay_status="DELETED"):
    """Post a DELETED or EXPIRED payment message (invoice deleted in pay) to the worker."""
    ce = create_test_payment_cloud_event(
        pay_token=payment_token,
        pay_status=pay_status,
        filing_id=filing_id,
    )
    headers = {
        "Authorization": "Bearer doesn't matter",
        "Content-Type": "application/json",
    }
    with app.test_client() as client:
        return client.post("/", json=create_test_envelope(ce), headers=headers)


def get_filing_status_and_token(session, filing_id):
    """Return the status and payment token saved for the filing."""
    sql = text("SELECT status, payment_id FROM filings WHERE id = :filing_id")
    return tuple(session.execute(sql, {"filing_id": filing_id}).one())


def mock_gcp_jwt(app, mocker):
    """Mock the JWT callback for GCP."""
    claim = {
        "email_verified": app.config.get("SUB_SERVICE_ACCOUNT"),
        "email": app.config.get("SUB_SERVICE_ACCOUNT"),
    }
    mocker.patch("google.oauth2.id_token.verify_oauth2_token", return_value=claim)


@pytest.mark.parametrize(
    "test_name, filing_id, filing_type, status, expected_status, token_cleared",
    [
        ("pending", 20, "annualReport", "PENDING", "DRAFT", True),
        (
            "pending staff approval type",
            21,
            "continuationIn",
            "PENDING",
            "APPROVED",
            True,
        ),
        (
            "approved awaiting payment",
            22,
            "continuationIn",
            "APPROVED",
            "APPROVED",
            True,
        ),
        ("in review", 23, "agmExtension", "AWAITING_REVIEW", "AWAITING_REVIEW", False),
        ("rejected", 24, "agmExtension", "REJECTED", "REJECTED", False),
    ],
)
def test_worker_invoice_deleted_by_filing_status(
    app,
    session,
    mocker,
    test_name,
    filing_id,
    filing_type,
    status,
    expected_status,
    token_cleared,
):
    """Assert a DELETED message resets a filing waiting on payment and leaves others alone."""
    payment_token = random.SystemRandom().getrandbits(0x58)
    mock_gcp_jwt(app, mocker)
    filer = mocker.patch("business_pay.resources.pay_filer.publish_to_filer")
    emailer = mocker.patch("business_pay.resources.pay_filer.publish_to_emailer")

    create_filing(session, filing_id, filing_type, payment_token, status)

    rv = send_deleted_message(app, payment_token, filing_id)

    assert rv.status_code == HTTPStatus.OK
    saved_status, saved_token = get_filing_status_and_token(session, filing_id)
    assert saved_status == expected_status
    assert (saved_token is None) == token_cleared
    filer.assert_not_called()
    emailer.assert_not_called()


def test_worker_invoice_deleted_before_review(app, session, mocker):
    """Assert a DELETED message resets an AGM Extension request waiting on its payment and drops its review."""
    filing_id = 28
    payment_token = random.SystemRandom().getrandbits(0x58)
    mock_gcp_jwt(app, mocker)
    filer = mocker.patch("business_pay.resources.pay_filer.publish_to_filer")

    create_filing(session, filing_id, "agmExtension", payment_token, "PENDING")
    create_review(session, filing_id, "AWAITING_REVIEW")

    rv = send_deleted_message(app, payment_token, filing_id)

    assert rv.status_code == HTTPStatus.OK
    assert get_filing_status_and_token(session, filing_id) == ("DRAFT", None)
    sql = text("SELECT count(*) FROM reviews WHERE filing_id = :filing_id")
    assert session.execute(sql, {"filing_id": filing_id}).scalar() == 0
    filer.assert_not_called()


def test_worker_invoice_expired(app, session, mocker):
    """Assert an EXPIRED message resets a filing waiting on payment, the same as DELETED."""
    filing_id = 27
    payment_token = random.SystemRandom().getrandbits(0x58)
    mock_gcp_jwt(app, mocker)
    filer = mocker.patch("business_pay.resources.pay_filer.publish_to_filer")

    create_filing(session, filing_id, "annualReport", payment_token, "PENDING")

    rv = send_deleted_message(app, payment_token, filing_id, pay_status="EXPIRED")

    assert rv.status_code == HTTPStatus.OK
    assert get_filing_status_and_token(session, filing_id) == ("DRAFT", None)
    filer.assert_not_called()


def test_worker_invoice_deleted_no_filing(app, session, mocker):
    """Assert a DELETED message with no matching filing is taken off the queue."""
    mock_gcp_jwt(app, mocker)

    rv = send_deleted_message(app, random.SystemRandom().getrandbits(0x58), 25)

    assert rv.status_code == HTTPStatus.OK


def test_worker_invoice_deleted_after_payment(app, session, mocker):
    """Assert a DELETED message after the payment completed leaves the paid filing alone."""
    filing_id = 26
    payment_token = random.SystemRandom().getrandbits(0x58)
    mock_gcp_jwt(app, mocker)
    mocker.patch("business_pay.resources.pay_filer.publish_to_filer")
    mocker.patch("business_pay.resources.pay_filer.publish_to_emailer")

    create_filing(session, filing_id, "annualReport", payment_token)
    send_payment_message(app, payment_token, filing_id)

    rv = send_deleted_message(app, payment_token, filing_id)

    assert rv.status_code == HTTPStatus.OK
    assert get_filing_status_and_token(session, filing_id) == (
        "PAID",
        str(payment_token),
    )
