import os

# Must be set before anything imports fitness.config.
# FITNESS_TEST_DATABASE_URL points them at another server: its database is emptied.
os.environ["FITNESS_DATABASE_URL"] = (
    os.environ.get("FITNESS_TEST_DATABASE_URL")
    or "postgresql+psycopg://fitness@127.0.0.1:54329/fitness_test"
)
# Tests never reach real services, whatever the developer's .env points at.
os.environ["FITNESS_USDA_API_KEY"] = ""
os.environ["FITNESS_INFERENCE_BASE_URL"] = ""
os.environ["FITNESS_INFERENCE_MODEL"] = ""
os.environ["FITNESS_INFERENCE_API_KEY"] = ""
os.environ["FITNESS_CORS_ORIGINS"] = ""
os.environ["FITNESS_API_TOKEN"] = ""
os.environ["FITNESS_INFERENCE_LOAD_ON_DEMAND"] = "false"
os.environ["FITNESS_TLS_CERT_FILE"] = ""
os.environ["FITNESS_TLS_KEY_FILE"] = ""
os.environ["FITNESS_TLS_CA_FILE"] = ""
os.environ["FITNESS_PROACTIVE_INTERVAL_SECONDS"] = "0"  # tests run the checks themselves

import pytest
from alembic import command
from alembic.config import Config
from fastapi import Request
from fastapi.testclient import TestClient
from sqlalchemy import text

from fitness.app import create_app
from fitness.config import Settings
from fitness.identity.provider import Identity, get_identity_provider
from fitness.infrastructure.database.base import Base
from fitness.infrastructure.database.session import get_engine

# Tests never read the checkout's .env: it holds the live service's settings (on
# this host, R2P mode on a socket), which tests must neither depend on nor reach.
# Only the environment above, and each test's own overrides, apply. Nothing builds
# settings at import time, so this is in place before the first get_settings().
Settings.model_config["env_file"] = None


class HeaderIdentityProvider:
    """Test-only: the subject comes from a header, so tests can act as several users."""

    def resolve(self, request: Request) -> Identity:
        return Identity(provider="test", subject=request.headers.get("x-test-user", "alice"))


@pytest.fixture(scope="session")
def _schema():
    # Build the schema through the real migrations so they are exercised on every run.
    engine = get_engine()
    with engine.begin() as conn:
        conn.execute(text("DROP SCHEMA public CASCADE; CREATE SCHEMA public"))
    command.upgrade(Config("alembic.ini"), "head")
    yield
    engine.dispose()


@pytest.fixture
def app(_schema):
    tables = ", ".join(t.name for t in Base.metadata.sorted_tables)
    with get_engine().begin() as conn:
        conn.execute(text(f"TRUNCATE {tables} CASCADE"))
    app = create_app()
    app.dependency_overrides[get_identity_provider] = HeaderIdentityProvider
    return app


@pytest.fixture
def client(app):
    return TestClient(app)


@pytest.fixture
def bob(app):
    return TestClient(app, headers={"x-test-user": "bob"})
