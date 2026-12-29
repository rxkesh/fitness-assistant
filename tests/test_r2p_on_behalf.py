"""Model calls as the person they are for, with fitness's service token (R2P ADR 0016),
against r2p-app's fake Gateway."""

import json
import time

import pytest
from fastapi import Request
from r2p_app.fake import FakeGateway

from fitness.config import get_settings
from fitness.errors import ProviderUnavailableError
from fitness.identity.models import User
from fitness.integrations.inference import r2p_service, registry
from fitness.integrations.inference.key_keeper import KeyKeeper
from fitness.integrations.inference.openai_compatible import (
    OpenAICompatibleProvider,
    request_body,
)
from fitness.integrations.inference.r2p_service import (
    R2PServiceProvider,
    SignInRequiredError,
    gateway_base,
    service_client,
)

HELLO = [{"role": "user", "content": "How was my week?"}]


@pytest.fixture
def gateway(monkeypatch):
    """R2P with fitness registered to call models and load them for its people, its
    service token in fitness's settings, and alice started it."""
    fake = FakeGateway()
    fake.register_app("fitness", ["identity"], on_behalf=["inference", "load"], everyone=True)
    service_token = fake.add_service_token("fitness")
    fake.start_app("alice", "fitness")
    settings(
        monkeypatch,
        AUTH_MODE="r2p",
        INFERENCE_BASE_URL="https://r2p.test/v1",
        INFERENCE_MODEL="qwen",
        INFERENCE_LOAD_ON_DEMAND="true",
        INFERENCE_SERVICE_TOKEN=service_token,
    )
    seen = []

    def client(base_url, token, ca_file):
        seen.append((base_url, token))
        return fake.client(token)

    monkeypatch.setattr(registry, "service_client", client)
    fake.built_with = seen
    yield fake
    get_settings.cache_clear()


def settings(monkeypatch, **env):
    for name, value in env.items():
        monkeypatch.setenv(f"FITNESS_{name}", value)
    get_settings.cache_clear()


def request_from(gateway, username, mark=True, via="app-token"):
    """A request to fitness as R2P forwards it: the person's identity headers, and the
    mark R2P puts on a request the person made."""
    person = gateway.person(username)
    headers = {
        "x-r2p-user-id": person.id,
        "x-r2p-user": username,
        "x-r2p-via": via,
    }
    if mark:
        headers["x-r2p-request-mark"] = gateway.request_mark("fitness", username)
    raw = [(k.encode(), v.encode()) for k, v in headers.items()]
    return Request({"type": "http", "headers": raw})


def chats(gateway):
    return [h for m, p, h, _ in gateway.requests if p == "/v1/chat/completions"]


def test_a_persons_request_is_their_own_model_call(gateway):
    alice = gateway.person("alice")
    provider = registry.get_inference_provider(request_from(gateway, "alice"))
    gateway.reply("A good week.")

    turn = provider.complete(HELLO, [], conversation_id="conv-1")

    assert isinstance(provider, R2PServiceProvider)
    assert turn.content == "A good week."
    [sent] = chats(gateway)
    assert sent["x-r2p-on-behalf-of"] == alice.id
    assert sent["x-r2p-context"] == "conv-1"
    token = get_settings().inference_service_token.get_secret_value()
    assert gateway.built_with == [("https://r2p.test", token)]


def test_a_persons_request_may_load_their_model(gateway):
    alice = gateway.person("alice")
    registry.get_inference_provider(request_from(gateway, "alice")).complete(HELLO, [])
    [sent] = chats(gateway)
    assert sent["x-r2p-load"] == "on-demand"
    assert "x-r2p-request-mark" in sent
    assert alice.loads == 1


def test_no_mark_means_no_load(gateway):
    """An older Gateway sends no mark: the call still goes, but asks for no load (R2P
    would refuse a service's load without the person's mark)."""
    alice = gateway.person("alice")
    registry.get_inference_provider(request_from(gateway, "alice", mark=False)).complete(HELLO, [])
    [sent] = chats(gateway)
    assert "x-r2p-load" not in sent and "x-r2p-request-mark" not in sent
    assert alice.loads == 0


def test_load_on_demand_stays_off_when_the_setting_is_off(gateway, monkeypatch):
    settings(monkeypatch, INFERENCE_LOAD_ON_DEMAND="false")
    registry.get_inference_provider(request_from(gateway, "alice")).complete(HELLO, [])
    [sent] = chats(gateway)
    assert "x-r2p-load" not in sent


def test_background_work_is_the_persons_but_never_loads(gateway):
    alice = gateway.person("alice")
    user = User(identity_provider="r2p", subject=alice.id)
    registry.get_background_inference_provider(user).complete(HELLO, [])
    [sent] = chats(gateway)
    assert sent["x-r2p-on-behalf-of"] == alice.id
    assert "x-r2p-load" not in sent and "x-r2p-request-mark" not in sent
    assert alice.loads == 0


def test_background_work_goes_without_a_model_that_is_not_loaded(gateway):
    gateway.fail("POST", "/v1/chat/completions", 409, "model_not_loaded")
    user = User(identity_provider="r2p", subject=gateway.person("alice").id)
    with pytest.raises(ProviderUnavailableError, match="background checks never load") as raised:
        registry.get_background_inference_provider(user).complete(HELLO, [])
    assert "LOAD_ON_DEMAND" not in raised.value.message


def test_background_work_skips_someone_r2p_does_not_know(gateway):
    assert registry.get_background_inference_provider(None) is None
    local = User(identity_provider="dev", subject="local-user")
    assert registry.get_background_inference_provider(local) is None


def test_a_person_who_stopped_fitness_is_asked_to_start_it(gateway):
    gateway.stop_app("alice", "fitness")
    provider = registry.get_inference_provider(request_from(gateway, "alice"))
    with pytest.raises(SignInRequiredError) as raised:
        provider.complete(HELLO, [])
    assert raised.value.status == 403 and "Apps page" in raised.value.message


def loads_asked(gateway):
    return [h.get("x-r2p-load") == "on-demand" for h in chats(gateway)]


def test_a_long_run_asks_for_a_load_only_until_it_works(gateway):
    """R2P's mark lasts five minutes and is checked on every call that asks for a load.
    A run whose first step loaded the model must not ask again on later steps."""
    provider = registry.get_inference_provider(request_from(gateway, "alice"))
    provider.complete(HELLO, [])
    gateway._marks.clear()  # the mark has expired: R2P would refuse a load now
    provider.complete(HELLO, [])
    provider.complete(HELLO, [])
    assert loads_asked(gateway) == [True, False, False]


def test_a_refused_load_is_tried_once_without_it(gateway):
    """An expired mark, or a person who may not load: the model may be loaded anyway."""
    gateway.person("alice").may_load = False
    provider = registry.get_inference_provider(request_from(gateway, "alice"))
    gateway.reply("Here you go.")
    assert provider.complete(HELLO, []).content == "Here you go."
    assert loads_asked(gateway) == [True, False]


def test_a_refused_load_of_a_stopped_model_says_so(gateway):
    gateway.fail("POST", "/v1/chat/completions", 403, "permission_denied")
    gateway.fail("POST", "/v1/chat/completions", 409, "model_not_loaded")
    provider = registry.get_inference_provider(request_from(gateway, "alice"))
    with pytest.raises(ProviderUnavailableError, match="would not load it") as raised:
        provider.complete(HELLO, [])
    assert "account may not load" not in raised.value.message
    assert loads_asked(gateway) == [True, False]


def test_a_short_wait_is_retried_once(gateway, monkeypatch):
    waits = []
    monkeypatch.setattr(r2p_service.time, "sleep", waits.append)
    gateway.fail("POST", "/v1/chat/completions", 503, "unavailable", retry_after=2)
    provider = registry.get_inference_provider(request_from(gateway, "alice"))
    assert provider.complete(HELLO, []).content == "ok"
    assert waits == [2] and len(chats(gateway)) == 2


def test_a_long_wait_is_not(gateway, monkeypatch):
    monkeypatch.setattr(r2p_service.time, "sleep", lambda _: pytest.fail("slept"))
    gateway.fail("POST", "/v1/chat/completions", 429, "rate_limited", retry_after=60)
    provider = registry.get_inference_provider(request_from(gateway, "alice"))
    with pytest.raises(ProviderUnavailableError):
        provider.complete(HELLO, [])
    assert len(chats(gateway)) == 1


def test_the_service_token_goes_over_https_only():
    with pytest.raises(ProviderUnavailableError, match="https"):
        service_client("http://r2p-shamu.local", "r2ps_secret", None)


def test_the_service_token_is_kept_out_of_the_settings_repr(gateway):
    token = get_settings().inference_service_token.get_secret_value()
    assert token not in repr(get_settings())


def test_errors_never_carry_the_service_token(gateway):
    token = get_settings().inference_service_token.get_secret_value()
    gateway.fail("POST", "/v1/chat/completions", 503, "unavailable", times=3)
    provider = registry.get_inference_provider(request_from(gateway, "alice"))
    with pytest.raises(ProviderUnavailableError) as raised:
        provider.complete(HELLO, [])
    assert token not in str(raised.value)
    assert len(chats(gateway)) == 1, "a model call is not retried: one answer, not two"


def test_without_a_service_token_the_shared_key_is_used_as_before(gateway, monkeypatch):
    settings(monkeypatch, INFERENCE_SERVICE_TOKEN="")
    assert isinstance(
        registry.get_inference_provider(request_from(gateway, "alice")),
        OpenAICompatibleProvider,
    )
    user = User(identity_provider="r2p", subject=gateway.person("alice").id)
    assert isinstance(registry.get_background_inference_provider(user), OpenAICompatibleProvider)


def test_dev_mode_never_acts_for_anyone(gateway, monkeypatch):
    settings(monkeypatch, AUTH_MODE="dev")
    assert isinstance(
        registry.get_inference_provider(Request({"type": "http", "headers": []})),
        OpenAICompatibleProvider,
    )


def test_the_gateway_base_drops_v1():
    assert gateway_base("https://r2p-shamu.local/v1") == "https://r2p-shamu.local"
    assert gateway_base("https://r2p-shamu.local/v1/") == "https://r2p-shamu.local"


def test_a_chat_run_tells_the_person_to_sign_in(app, client):
    """The agent run records the sign-in error as its failure and the stream still ends
    with run_finished (it is a ProviderUnavailableError, 403 r2p_sign_in_required)."""

    class SignedOut:
        def complete(self, *args, **kwargs):
            raise SignInRequiredError("sign in to the fitness app again")

    app.dependency_overrides[registry.get_inference_provider] = SignedOut
    sid = client.post("/v1/agent/sessions", json={"workflow": "coach"}).json()["id"]
    r = client.post(f"/v1/agent/sessions/{sid}/runs/stream", json={"message": "hi"})
    events = [
        (block.split("\n")[0].removeprefix("event: "), json.loads(block.split("data: ", 1)[1]))
        for block in r.text.strip().split("\n\n")
    ]
    assert [name for name, _ in events] == ["run_started", "run_finished"]
    run = events[-1][1]["run"]
    assert run["status"] == "failed" and "sign in" in run["error"]
    waited = client.post(f"/v1/agent/sessions/{sid}/runs", json={"message": "hi"})
    assert waited.status_code == 200 and "sign in" in waited.json()["error"]
    assert SignInRequiredError.status == 403
    assert SignInRequiredError.code == "r2p_sign_in_required"


def test_a_browser_session_works_as_the_apps_sign_in_does(gateway):
    provider = registry.get_inference_provider(request_from(gateway, "alice", via="session"))
    provider.complete(HELLO, [])
    [sent] = chats(gateway)
    assert sent["x-r2p-on-behalf-of"] == gateway.person("alice").id


def test_two_people_are_never_mixed_up(gateway):
    """Each call is the caller's own; one stopping it changes nothing for the other."""
    gateway.start_app("bob", "fitness")
    for name in ("alice", "bob"):
        registry.get_inference_provider(request_from(gateway, name)).complete(HELLO, [])
    ids = [gateway.person(name).id for name in ("alice", "bob")]
    assert [h["x-r2p-on-behalf-of"] for h in chats(gateway)] == ids
    gateway.stop_app("alice", "fitness")
    with pytest.raises(SignInRequiredError):
        registry.get_inference_provider(request_from(gateway, "alice")).complete(HELLO, [])
    registry.get_inference_provider(request_from(gateway, "bob")).complete(HELLO, [])


def test_the_token_in_a_file_is_used_and_renewed(gateway, monkeypatch, tmp_path):
    path = tmp_path / "fitness.token"
    settings(monkeypatch, INFERENCE_SERVICE_TOKEN="", INFERENCE_SERVICE_TOKEN_FILE=str(path))
    running = registry.get_inference_provider(request_from(gateway, "alice"))
    with pytest.raises(ProviderUnavailableError, match="app-key fitness"):
        running.complete(HELLO, [])  # only here: what needs no model goes on
    path.write_text(gateway.add_service_token("fitness", days=10))  # taken up as it is
    running.complete(HELLO, [])
    registry.get_inference_provider(request_from(gateway, "alice")).complete(HELLO, [])

    keeper = KeyKeeper(interval_seconds=0.01)
    keeper.start()
    deadline = time.monotonic() + 20
    while not registry.service_key().renewed.exists() and time.monotonic() < deadline:
        time.sleep(0.01)
    keeper.stop()
    registry.get_inference_provider(request_from(gateway, "alice")).complete(HELLO, [])
    tokens = [token for _, token in gateway.built_with]
    assert len(set(tokens)) == len(tokens) == 2 and len(chats(gateway)) == 3
    running.complete(HELLO, [])  # a run that began before the renewal follows it
    assert registry.service_key().problem is None
    assert "each person" in registry.describe_route(get_settings())


def test_background_work_for_someone_who_stopped_fitness(gateway):
    """Their next check gets the start-it error, which the checks treat as no model."""
    gateway.stop_app("alice", "fitness")
    user = User(identity_provider="r2p", subject=gateway.person("alice").id)
    with pytest.raises(ProviderUnavailableError):
        registry.get_background_inference_provider(user).complete(HELLO, [])


def test_a_model_unloaded_mid_run_is_loaded_again_once(gateway):
    provider = registry.get_inference_provider(request_from(gateway, "alice"))
    provider.complete(HELLO, [])
    gateway.fail("POST", "/v1/chat/completions", 409, "model_not_loaded")
    gateway.reply("Back again.")
    assert provider.complete(HELLO, []).content == "Back again."
    assert loads_asked(gateway) == [True, False, True]


def test_a_model_unloaded_twice_is_not_chased(gateway):
    provider = registry.get_inference_provider(request_from(gateway, "alice"))
    provider.complete(HELLO, [])
    gateway.fail("POST", "/v1/chat/completions", 409, "model_not_loaded", times=2)
    with pytest.raises(ProviderUnavailableError, match="not loaded"):
        provider.complete(HELLO, [])
    assert loads_asked(gateway) == [True, False, True]


def test_without_a_mark_an_unloaded_model_is_not_reloaded(gateway):
    provider = registry.get_inference_provider(request_from(gateway, "alice", mark=False))
    provider.complete(HELLO, [])
    gateway.fail("POST", "/v1/chat/completions", 409, "model_not_loaded")
    with pytest.raises(ProviderUnavailableError, match="no request mark"):
        provider.complete(HELLO, [])
    assert loads_asked(gateway) == [False, False]


def test_the_server_says_how_model_calls_go_without_the_token(gateway):
    s = get_settings()
    line = registry.describe_route(s)
    assert line.startswith("Model calls: as each person, with fitness's service token")
    assert s.inference_service_token.get_secret_value() not in line
    assert "loads on a person's request" in line
    never = s.model_copy(update={"inference_load_on_demand": False})
    assert "loads never" in registry.describe_route(never)
    # As the registry chooses: the token alone is not enough outside R2P mode.
    dev = s.model_copy(update={"auth_mode": "dev", "inference_api_key": "sk-shared"})
    assert "one shared key" in registry.describe_route(dev)
    assert "sk-shared" not in registry.describe_route(dev)
    shared = s.model_copy(update={"inference_service_token": None})
    assert "no key" in registry.describe_route(shared)
    off = s.model_copy(update={"inference_base_url": None})
    assert registry.describe_route(off).startswith("Model features: off")


def test_the_start_line_survives_an_odd_address(gateway):
    s = get_settings()
    for url, host in [
        ("https://user:pw@r2p.test/v1", "via r2p.test;"),
        ("https://[oops/v1", "via an unreadable address;"),
        ("r2p.test/v1", "via an address with no host;"),
    ]:
        line = registry.describe_route(s.model_copy(update={"inference_base_url": url}))
        assert host in line
        assert "pw" not in line


def test_thinking_is_turned_off_in_the_words_each_model_knows():
    """Qwen's template reads the first name, Inkling's the second."""

    def kwargs(think):
        body = request_body("m", HELLO, [], False, 900, think)
        return body.get("chat_template_kwargs")

    assert kwargs(False) == {"enable_thinking": False, "reasoning_effort": "none"}
    assert kwargs(True) == {"enable_thinking": True}
    assert kwargs(None) is None
