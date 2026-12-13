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


def test_other_origins_are_refused_unless_named(app, monkeypatch):
    from fastapi.testclient import TestClient

    from fitness.app import create_app
    from fitness.config import get_settings

    ask = {"Origin": "http://localhost:5173", "Access-Control-Request-Method": "POST"}
    assert "access-control-allow-origin" not in TestClient(app).get("/healthz", headers=ask).headers

    monkeypatch.setenv("FITNESS_CORS_ORIGINS", "http://localhost:5173, http://127.0.0.1:5173")
    get_settings.cache_clear()
    try:
        allowed = TestClient(create_app())
        r = allowed.options("/v1/nutrition/meals", headers=ask)
        assert r.headers["access-control-allow-origin"] == "http://localhost:5173"
        other = {**ask, "Origin": "http://evil.example"}
        assert (
            "access-control-allow-origin"
            not in allowed.options("/v1/nutrition/meals", headers=other).headers
        )
    finally:
        monkeypatch.undo()
        get_settings.cache_clear()
