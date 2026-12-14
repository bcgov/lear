"""Common setup and fixtures for the pytest suite used by this service."""

import pytest

from future_effective_filings import create_app


@pytest.fixture
def app():
    """Return the application configured with fixed service URLs."""
    app = create_app("testing")
    app.config.update(
        ACCOUNT_SVC_AUTH_URL="https://auth.test/token",
        ACCOUNT_SVC_CLIENT_ID="client-id",
        ACCOUNT_SVC_CLIENT_SECRET="client-secret",
        BUSINESS_FILER_TOPIC="filer-topic",
        LEAR_SVC_URL="https://lear.test/api/v2",
    )
    return app
