from alembic import command
from alembic.config import Config


def test_health(client):
    assert client.get("/healthz").json() == {"status": "ok"}


def test_models_match_migrations(_schema):
    # Fails if a model changed without a migration.
    command.check(Config("alembic.ini"))


def test_domain_errors_use_the_error_envelope(client):
    r = client.get("/v1/goals/019b0000-0000-7000-8000-000000000000")
    assert r.status_code == 404
    assert r.json() == {"error": {"code": "not_found", "message": "goal not found"}}


def test_openapi_contract_is_served(client):
    paths = client.get("/openapi.json").json()["paths"]
    assert "/v1/nutrition/meals" in paths and "/v1/dashboard" in paths
