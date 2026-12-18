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


def test_access_token_guards_the_api_when_set(monkeypatch):
    from fastapi.testclient import TestClient

    from fitness.app import create_app
    from fitness.config import get_settings

    monkeypatch.setenv("FITNESS_API_TOKEN", "t" * 40)
    monkeypatch.setenv("FITNESS_CORS_ORIGINS", "http://localhost:5173")
    get_settings.cache_clear()
    try:
        c = TestClient(create_app())
        assert c.get("/healthz").status_code == 200
        r = c.get("/v1/profile")
        assert r.status_code == 401 and r.json()["error"]["code"] == "unauthorized"
        assert c.get("/v1/profile", headers={"Authorization": "Bearer wrong"}).status_code == 401
        assert c.get("/v1/calendar.ics").status_code == 401
        ok = {"Authorization": "Bearer " + "t" * 40}
        assert c.get("/v1/profile", headers=ok).status_code == 200
        # A browser's preflight has no token and must still be answered.
        ask = {"Origin": "http://localhost:5173", "Access-Control-Request-Method": "GET"}
        assert c.options("/v1/profile", headers=ask).status_code == 200
        # The refusal itself is readable by the allowed page.
        r = c.get("/v1/profile", headers={"Origin": "http://localhost:5173"})
        assert r.status_code == 401
        assert r.headers["access-control-allow-origin"] == "http://localhost:5173"
    finally:
        monkeypatch.undo()
        get_settings.cache_clear()


def test_network_server_refuses_unsafe_settings(tmp_path):
    from types import SimpleNamespace

    from fitness.serve import check

    def settings(token="t" * 40, cert=None, key=None):
        return SimpleNamespace(
            auth_mode="dev", api_token=token, tls_cert_file=cert, tls_key_file=key
        )

    assert check(settings()) == []
    assert "FITNESS_API_TOKEN" in check(settings(token=None))[0]
    assert "FITNESS_API_TOKEN" in check(settings(token="short"))[0]
    assert "both" in check(settings(cert="cert.pem"))[0]
    missing = check(settings(cert=str(tmp_path / "no.pem"), key=str(tmp_path / "no.key")))
    assert "cannot be used" in missing[0]
