"""The bundled scripts' way in: device sign-in through R2P, and the settings they read."""

import json
import os
import runpy
import stat
import sys
from pathlib import Path

import httpx
import pytest

from fitness.client_signin import SignInError, gateway_origin, save_token, sign_in
from fitness.config import client_headers, client_verify, default_api_url, get_settings

SCRIPTS = Path(__file__).resolve().parent.parent / "scripts"

GRANT = {
    "device_code": "dc-secret",
    "user_code": "WDJB-MJHT",
    "verification_uri": "https://r2p.test/pair",
    "verification_uri_complete": "https://r2p.test/pair?code=WDJB-MJHT",
    "expires_in": 600,
    "interval": 5,
}


def gateway(answers):
    """A fake R2P: /auth/device grants, /auth/device/token answers from `answers`."""
    seen = []

    def handle(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        seen.append((request.url.path, body))
        if request.url.path == "/auth/device":
            return httpx.Response(200, json=GRANT)
        status, payload = answers.pop(0)
        return httpx.Response(status, json=payload)

    client = httpx.Client(base_url="https://r2p.test", transport=httpx.MockTransport(handle))
    return client, seen


def refused(code):
    return 400, {"error": {"code": code, "message": code}}


def test_sign_in_waits_for_approval_and_returns_the_apps_token():
    client, seen = gateway(
        [refused("authorization_pending"), refused("slow_down"), (200, {"token": "tok-1"})]
    )
    shown, waits = [], []
    token = sign_in(client, lambda c, link: shown.append((c, link)), sleep=waits.append)

    assert token == "tok-1"
    assert shown == [("WDJB-MJHT", "https://r2p.test/pair?code=WDJB-MJHT")]
    assert waits == [5, 5, 10], "waits the interval, and 5 s more after slow_down"
    path, start = seen[0]
    assert path == "/auth/device"
    assert start["app_id"] == "fitness", "the token must be bound to the fitness app"
    assert start["platform"] == "other"
    assert {b["device_code"] for p, b in seen[1:]} == {"dc-secret"}


@pytest.mark.parametrize(
    ("code", "says"), [("access_denied", "denied"), ("expired_token", "expired")]
)
def test_sign_in_stops_when_denied_or_expired(code, says):
    client, _ = gateway([refused(code)])
    with pytest.raises(SignInError, match=says):
        sign_in(client, lambda *_: None, sleep=lambda _: None)


def test_sign_in_never_shows_the_device_code():
    client, _ = gateway([(200, {"token": "tok-1"})])
    shown = []
    sign_in(client, lambda *a: shown.extend(a), sleep=lambda _: None)
    assert "dc-secret" not in " ".join(shown)


def test_r2ps_routes_are_at_the_origin_over_https():
    assert gateway_origin("https://r2p-shamu.local/apps/fitness") == "https://r2p-shamu.local"
    with pytest.raises(SignInError):
        gateway_origin("http://r2p-shamu.local/apps/fitness")


def test_the_token_is_saved_for_this_user_only(tmp_path):
    path = tmp_path / "dev" / "client-token"
    save_token(str(path), "tok-1")
    save_token(str(path), "tok-2")
    assert path.read_text() == "tok-2\n"
    assert stat.S_IMODE(os.stat(path).st_mode) == 0o600
    assert os.listdir(path.parent) == ["client-token"], "no temporary file is left"


@pytest.fixture
def settings(monkeypatch, tmp_path):
    def apply(**env):
        for name, value in env.items():
            monkeypatch.setenv(f"FITNESS_{name}", value)
        monkeypatch.setenv("FITNESS_CLIENT_TOKEN_FILE", str(tmp_path / "client-token"))
        get_settings.cache_clear()
        return tmp_path / "client-token"

    yield apply
    get_settings.cache_clear()


def test_scripts_use_the_shared_token_in_dev_mode(settings):
    settings(API_TOKEN="shared-1")
    assert default_api_url() == "http://127.0.0.1:8000"
    assert client_headers(default_api_url()) == {"Authorization": "Bearer shared-1"}


def test_scripts_reach_r2p_with_the_signed_in_token(settings):
    token_file = settings(
        AUTH_MODE="r2p",
        CLIENT_URL="https://r2p-shamu.local/apps/fitness/",
        CLIENT_CA_FILE="/etc/r2p-browser-root.pem",
    )
    assert client_headers(default_api_url()) == {}, "not signed in yet: no token"
    token_file.write_text("tok-1\n")
    assert default_api_url() == "https://r2p-shamu.local/apps/fitness"
    assert client_headers(default_api_url()) == {"Authorization": "Bearer tok-1"}
    assert client_verify() == "/etc/r2p-browser-root.pem"


def test_scripts_say_what_to_set_when_r2p_has_no_client_url(settings):
    settings(AUTH_MODE="r2p")
    with pytest.raises(SystemExit, match="FITNESS_CLIENT_URL"):
        default_api_url()


def test_the_r2p_token_never_goes_over_plain_http(settings):
    token_file = settings(AUTH_MODE="r2p", CLIENT_URL="https://r2p-shamu.local/apps/fitness")
    token_file.write_text("tok-1\n")
    with pytest.raises(SystemExit, match="plain http"):
        client_headers("http://r2p-shamu.local/apps/fitness")  # e.g. from --url


def test_an_http_client_url_is_refused(settings):
    settings(AUTH_MODE="r2p", CLIENT_URL="http://r2p-shamu.local/apps/fitness")
    with pytest.raises(SystemExit, match="must be https"):
        default_api_url()
    settings(AUTH_MODE="r2p", CLIENT_URL="HTTP://r2p-shamu.local/apps/fitness")
    with pytest.raises(SystemExit, match="must be https"):
        default_api_url()


def test_the_scheme_check_ignores_case_and_never_shows_the_token(settings):
    token_file = settings(AUTH_MODE="r2p", CLIENT_URL="https://r2p-shamu.local/apps/fitness")
    token_file.write_text("tok-secret\n")
    with pytest.raises(SystemExit) as refused:
        client_headers("HTTP://r2p-shamu.local/apps/fitness")
    assert "tok-secret" not in str(refused.value)
    assert client_headers("HTTPS://r2p-shamu.local/apps/fitness") == {
        "Authorization": "Bearer tok-secret"
    }


@pytest.mark.parametrize("script", ["chat.py", "meal.py", "plan.py"])
def test_each_script_checks_the_url_it_will_use(settings, monkeypatch, script):
    token_file = settings(AUTH_MODE="r2p", CLIENT_URL="https://r2p-shamu.local/apps/fitness")
    token_file.write_text("tok-1\n")
    monkeypatch.setattr(httpx, "Client", lambda **_: pytest.fail("no client before the check"))
    monkeypatch.setattr(sys, "argv", [script, "a note", "--url", "http://r2p-shamu.local/x"])
    with pytest.raises(SystemExit, match="plain http: http://r2p-shamu.local/x"):
        runpy.run_path(str(SCRIPTS / script), run_name="__main__")


def test_dev_mode_never_sends_a_saved_token_over_plain_http(settings):
    token_file = settings(AUTH_MODE="dev")  # no shared token: the saved one is used
    token_file.write_text("tok-1\n")
    with pytest.raises(SystemExit, match="plain http"):
        client_headers(default_api_url())


def test_dev_mode_sends_the_shared_token_over_http_beside_a_saved_token(settings):
    token_file = settings(API_TOKEN="shared-1")
    token_file.write_text("tok-1\n")
    assert client_headers(default_api_url()) == {"Authorization": "Bearer shared-1"}


def test_the_scripts_paths_stay_under_the_apps_prefix():
    seen = []
    transport = httpx.MockTransport(lambda r: seen.append(r.url.path) or httpx.Response(200))
    api = httpx.Client(base_url="https://r2p-shamu.local/apps/fitness", transport=transport)
    api.get("/v1/profile")
    assert seen == ["/apps/fitness/v1/profile"]


def test_r2p_mode_never_sends_the_shared_token(settings):
    token_file = settings(
        AUTH_MODE="r2p", API_TOKEN="shared-1", CLIENT_URL="https://r2p-shamu.local/apps/fitness"
    )
    assert client_headers(default_api_url()) == {}, "the shared token is not for the Gateway"
    token_file.write_text("tok-1\n")
    assert client_headers(default_api_url()) == {"Authorization": "Bearer tok-1"}


def test_sign_in_waits_while_r2p_is_busy_or_asks_it_to_slow_down():
    client, _ = gateway(
        [refused("auth_unavailable"), refused("rate_limited"), (200, {"token": "tok-1"})]
    )
    waits = []
    assert sign_in(client, lambda *_: None, sleep=waits.append) == "tok-1"
    assert waits == [5, 5, 10], "auth_unavailable keeps waiting; rate_limited adds 5 s"


def test_sign_in_gives_up_at_the_codes_deadline(monkeypatch):
    clock = [0.0]
    monkeypatch.setattr("fitness.client_signin.time.monotonic", lambda: clock[0])
    client, seen = gateway([refused("authorization_pending")] * 200)

    def sleep(seconds):
        clock[0] += seconds

    with pytest.raises(SignInError, match="expired"):
        sign_in(client, lambda *_: None, sleep=sleep)
    assert len(seen) - 1 == 600 // 5, "polls every 5 s for expires_in, then stops"


def test_an_unexpected_refusal_names_the_code_not_the_secret():
    client, _ = gateway([refused("invalid_request")])
    with pytest.raises(SignInError) as raised:
        sign_in(client, lambda *_: None, sleep=lambda _: None)
    assert "invalid_request" in str(raised.value)
    assert "dc-secret" not in str(raised.value)
