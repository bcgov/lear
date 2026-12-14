from http import HTTPStatus
from unittest.mock import patch

import pytest
from simple_cloudevent import from_queue_message

from future_effective_filings import file_future_effective
from future_effective_filings.file_future_effective import get_bearer_token, get_filing_ids, run

TOKEN_URL = "https://auth.test/token"
FILINGS_URL = "https://lear.test/api/v2/internal/filings/future_effective"


def test_get_bearer_token(app, requests_mock):
    """Assert that the access token is returned when the auth service responds with one."""
    token_request = requests_mock.post(TOKEN_URL, json={"access_token": "token"})

    assert get_bearer_token(app, 2) == "token"
    assert token_request.last_request.text == "grant_type=client_credentials"


def test_get_bearer_token_invalid_response(app, requests_mock):
    """Assert that no token is returned when the auth service response is not JSON."""
    requests_mock.post(TOKEN_URL, text="not json")

    assert get_bearer_token(app, 2) is None


def test_get_filing_ids(app, requests_mock):
    """Assert that the filing ids are returned when legal-api responds OK."""
    requests_mock.post(TOKEN_URL, json={"access_token": "token"})
    filings_request = requests_mock.get(FILINGS_URL, json=[1, 2])

    assert get_filing_ids(app) == [1, 2]
    assert filings_request.last_request.headers["Authorization"] == "Bearer token"


def test_get_filing_ids_error_response(app, requests_mock):
    """Assert that an exception is raised when legal-api responds with an error."""
    requests_mock.post(TOKEN_URL, json={"access_token": "token"})
    requests_mock.get(FILINGS_URL, json={"message": "error"}, status_code=HTTPStatus.INTERNAL_SERVER_ERROR)

    with pytest.raises(Exception):  # noqa: B017
        get_filing_ids(app)


@patch.object(file_future_effective.gcp_queue, "publish")
def test_run_publishes_each_filing(mock_publish, app, requests_mock):
    """Assert that a filer message is published for every filing id when filings are found."""
    requests_mock.post(TOKEN_URL, json={"access_token": "token"})
    requests_mock.get(FILINGS_URL, json=[1, 2])

    run(app)

    published = [from_queue_message(call.args[1]) for call in mock_publish.call_args_list]
    assert [call.args[0] for call in mock_publish.call_args_list] == ["filer-topic", "filer-topic"]
    assert [ce.data for ce in published] == [
        {"filingMessage": {"filingIdentifier": 1}},
        {"filingMessage": {"filingIdentifier": 2}},
    ]


@patch.object(file_future_effective.gcp_queue, "publish")
def test_run_no_filings(mock_publish, app, requests_mock):
    """Assert that nothing is published when no filings are found."""
    requests_mock.post(TOKEN_URL, json={"access_token": "token"})
    requests_mock.get(FILINGS_URL, json=[])

    run(app)

    mock_publish.assert_not_called()


@patch.object(file_future_effective.gcp_queue, "publish")
def test_run_fetch_failure(mock_publish, app, requests_mock):
    """Assert that the error is swallowed and nothing is published when legal-api fails."""
    requests_mock.post(TOKEN_URL, json={"access_token": "token"})
    requests_mock.get(FILINGS_URL, json={"message": "error"}, status_code=HTTPStatus.INTERNAL_SERVER_ERROR)

    run(app)

    mock_publish.assert_not_called()
