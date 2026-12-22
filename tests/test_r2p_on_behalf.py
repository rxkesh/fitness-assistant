"""Model calls as the person they are for, with fitness's service token (R2P ADR 0016),
against r2p-app's fake Gateway."""

import pytest
from fastapi import Request
from r2p_app.fake import FakeGateway

from fitness.config import get_settings
from fitness.errors import ProviderUnavailableError
from fitness.identity.models import User
from fitness.integrations.inference import registry
from fitness.integrations.inference.openai_compatible import OpenAICompatibleProvider
from fitness.integrations.inference.r2p_service import (
    R2PServiceProvider,
    SignInRequiredError,
    gateway_base,
)

HELLO = [{"role": "user", "content": "How was my week?"}]


@pytest.fixture
def gateway(monkeypatch):
    """R2P with fitness registered to call models and load them for its people, its
    service token in fitness's settings, and alice signed in to the app."""
    fake = FakeGateway()
    fake.register_app("fitness", ["identity"], on_behalf=["inference", "load"])
    service_token = fake.add_service_token("fitness")
    fake.alice_app_token = fake.add_token("alice", app_id="fitness")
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


def request_from(gateway, username, mark=True):
    """A request to fitness as R2P forwards it: the person's identity headers, and the
    mark R2P puts on a request the person made."""
    person = gateway.person(username)
    headers = {
        "x-r2p-user-id": person.id,
        "x-r2p-user": username,
        "x-r2p-via": "app-token",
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
    assert gateway.built_with == [("https://r2p.test", get_settings().inference_service_token)]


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
    with pytest.raises(ProviderUnavailableError, match="not loaded"):
        registry.get_background_inference_provider(user).complete(HELLO, [])


def test_background_work_skips_someone_r2p_does_not_know(gateway):
    assert registry.get_background_inference_provider(None) is None
    local = User(identity_provider="dev", subject="local-user")
    assert registry.get_background_inference_provider(local) is None


def test_a_person_without_a_live_app_token_is_asked_to_sign_in(gateway):
    gateway.revoke(gateway.alice_app_token)
    provider = registry.get_inference_provider(request_from(gateway, "alice"))
    with pytest.raises(SignInRequiredError) as raised:
        provider.complete(HELLO, [])
    assert raised.value.status == 403 and "sign in" in raised.value.message


def test_a_person_who_cannot_load_gets_a_clear_refusal(gateway):
    gateway.person("alice").may_load = False
    provider = registry.get_inference_provider(request_from(gateway, "alice"))
    with pytest.raises(ProviderUnavailableError, match="may not load"):
        provider.complete(HELLO, [])


def test_errors_never_carry_the_service_token(gateway):
    token = get_settings().inference_service_token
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
