"""R2P mode: people come signed in through the R2P Gateway, over a unix socket.

docs/r2p-apps-proposal.md §3.2 and §4. The Gateway names the person in X-R2P-User-Id;
the API trusts that only because nothing but the R2P edge can open its socket.
"""

import io
import socket
import uuid
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from PIL import Image
from pydantic import ValidationError

from fitness.app import create_app
from fitness.config import Settings, get_settings
from fitness.identity.__main__ import MoveError, main, move, parse_identity
from fitness.identity.provider import Identity
from fitness.infrastructure.database.session import get_sessionmaker
from fitness.integrations.inference.fake import FakeInferenceProvider
from fitness.integrations.inference.provider import AssistantTurn, ToolCall
from fitness.integrations.inference.registry import get_inference_provider
from fitness.serve import check

ANN, BEN = str(uuid.uuid4()), str(uuid.uuid4())
ITEM = {"name": "Grilled salmon", "quantity_g": 180, "kcal": 370, "protein_g": 39,
        "carbs_g": 0, "fat_g": 23, "portion_confidence": "medium",
        "search_term": "salmon"}  # fmt: skip


@pytest.fixture
def r2p(app, monkeypatch):
    """The API in R2P mode, and a client for a person as the Gateway would name them.
    `client=None` is how a request over the unix socket looks: no peer address."""
    monkeypatch.setenv("FITNESS_AUTH_MODE", "r2p")
    monkeypatch.setenv("FITNESS_ROOT_PATH", "/apps/fitness")
    monkeypatch.setenv("FITNESS_API_TOKEN", "a" * 40)  # set, but not used in this mode
    get_settings.cache_clear()
    api = create_app()

    def person(user_id: str | None, **kw) -> TestClient:
        headers = {"X-R2P-User-Id": user_id} if user_id else {}
        return TestClient(api, headers=headers, client=None, **kw)

    person.api = api
    yield person
    monkeypatch.undo()
    get_settings.cache_clear()


def test_the_gateway_names_the_person(r2p):
    ann, ben = r2p(ANN), r2p(BEN)
    assert ann.post("/v1/goals", json={"category": "strength", "title": "Ann's"}).status_code == 201
    assert [g["title"] for g in ann.get("/v1/goals").json()] == ["Ann's"]
    assert ben.get("/v1/goals").json() == []
    # The same id, written another way, is the same person.
    assert r2p(ANN.upper()).get("/v1/goals").json()[0]["title"] == "Ann's"


@pytest.mark.parametrize("sent", [None, "", "richu", "1234", "01a2-not-a-uuid"])
def test_without_an_r2p_id_nobody_is_signed_in(r2p, sent):
    answer = r2p(sent).get("/v1/goals")
    assert answer.status_code == 401
    assert answer.json()["error"]["code"] == "unauthorized"


def test_the_shared_access_token_is_not_used(r2p):
    # The Gateway never forwards Authorization, so the person is enough.
    assert r2p(ANN).get("/v1/profile").status_code == 200


def test_requests_over_tcp_are_refused(r2p):
    """Over TCP, anyone could send the header: only the socket is trusted."""
    over_tcp = TestClient(r2p.api, headers={"X-R2P-User-Id": ANN})
    for path in ("/v1/profile", "/healthz"):
        answer = over_tcp.get(path)
        assert answer.status_code == 403
        assert answer.json()["error"]["code"] == "forbidden"
    assert r2p(None).get("/healthz").status_code == 200  # health needs no person


def test_links_the_api_returns_include_its_path_behind_the_gateway(r2p, monkeypatch):
    fake = FakeInferenceProvider(
        [
            AssistantTurn(
                content=None,
                tool_calls=[ToolCall("c1", "report_meal", {"items": [ITEM]})],
            )
        ]
    )
    monkeypatch.setenv("FITNESS_INFERENCE_VISION_MODEL", "see-1")
    get_settings.cache_clear()
    r2p.api.dependency_overrides[get_inference_provider] = lambda: fake
    out = io.BytesIO()
    Image.new("RGB", (60, 40)).save(out, format="JPEG")
    ann = r2p(ANN)
    draft = ann.post(
        "/v1/nutrition/meal-drafts",
        data={"occurred_at": "2026-12-10T18:30:00Z"},
        files=[("images", ("a.jpg", out.getvalue(), "image/jpeg"))],
    )
    assert draft.status_code == 201, draft.text
    draft = draft.json()
    confirmed = ann.post(f"/v1/nutrition/meal-drafts/{draft['id']}/confirm")
    assert confirmed.status_code in (200, 201), confirmed.text
    photos = ann.get("/v1/nutrition/days/2026-12-10").json()["meals"][0]["photos"]
    image = draft["images"][0]["id"]
    assert photos == [f"/apps/fitness/v1/nutrition/meal-drafts/{draft['id']}/images/{image}"]
    # The Gateway strips /apps/fitness before forwarding, so that is what arrives.
    assert ann.get(photos[0].removeprefix("/apps/fitness")).status_code == 200


@pytest.mark.parametrize("bad", ["apps/fitness", "/apps/fitness/", "/apps//x", "/a b"])
def test_the_root_path_is_checked(bad):
    with pytest.raises(ValidationError):
        Settings(root_path=bad)


# --- the server -----------------------------------------------------------------------


def r2p_settings(token=None, cert=None):
    return SimpleNamespace(auth_mode="r2p", api_token=token, tls_cert_file=cert, tls_key_file=None)


def test_r2p_mode_listens_only_on_a_socket(tmp_path):
    sock = str(tmp_path / "fitness.sock")
    assert check(r2p_settings(), sock) == []
    assert "--uds" in check(r2p_settings())[0]
    assert "folder does not exist" in check(r2p_settings(), str(tmp_path / "no" / "x.sock"))[0]
    assert "FITNESS_API_TOKEN" in check(r2p_settings(token="t" * 40), sock)[0]
    assert "R2P serves HTTPS" in check(r2p_settings(cert="c.pem"), sock)[0]

    (tmp_path / "file").write_text("")
    assert "not a socket" in check(r2p_settings(), str(tmp_path / "file"))[0]
    with socket.socket(socket.AF_UNIX) as live:
        live.bind(sock)
        live.listen()
        assert "already listening" in check(r2p_settings(), sock)[0]
    assert check(r2p_settings(), sock) == []  # a socket nobody answers on is replaced


def test_dev_mode_does_not_take_a_socket(tmp_path):
    dev = SimpleNamespace(
        auth_mode="dev", api_token="t" * 40, tls_cert_file=None, tls_key_file=None
    )
    assert "R2P mode" in check(dev, str(tmp_path / "x.sock"))[0]


# --- moving data to an R2P sign-in ----------------------------------------------------


def test_moving_an_account_to_an_r2p_sign_in(client, r2p, capsys):
    client.post("/v1/goals", json={"category": "strength", "title": "From dev mode"})
    client.post("/v1/observations", json={"kind": "body_weight", "value": 80})
    alice, target = parse_identity("test:alice"), parse_identity(f"r2p:{ANN}")

    with get_sessionmaker()() as db:
        planned = move(db, alice, target, dry_run=True)
    assert planned["goals"] == 1 and planned["observations"] == 1
    assert r2p(ANN).get("/v1/goals").json() == []  # a dry run changes nothing

    # Ann signed in once before the move: her empty account gives way.
    assert r2p(ANN).get("/v1/profile").status_code == 200
    assert main(["move", "test:alice", f"r2p:{ANN}"]) == 0
    assert "Moved" in capsys.readouterr().out
    assert [g["title"] for g in r2p(ANN).get("/v1/goals").json()] == ["From dev mode"]

    # Moving onto someone who has data is refused, and changes nothing.
    r2p(BEN).post("/v1/goals", json={"category": "strength", "title": "Ben's"})
    with get_sessionmaker()() as db, pytest.raises(MoveError, match="already has data"):
        move(db, target, Identity("r2p", BEN), dry_run=False)
    assert len(r2p(ANN).get("/v1/goals").json()) == 1

    # And it can be undone.
    assert main(["move", f"r2p:{ANN}", "test:alice"]) == 0
    assert r2p(ANN).get("/v1/goals").json() == []


@pytest.mark.parametrize(
    "source,target,why",
    [
        ("local-user", "r2p:" + ANN, "PROVIDER:SUBJECT"),
        ("dev:local-user", "r2p:richu", "a UUID"),
        ("dev:local-user", "dev:local-user", "the same"),
        ("dev:nobody", "r2p:" + ANN, "no account"),
    ],
)
def test_move_refuses_mistakes(app, source, target, why, capsys):
    assert main(["move", source, target]) == 1
    assert why in capsys.readouterr().err


def test_the_socket_is_for_its_owner_and_group_only(tmp_path):
    """Uvicorn would make a socket it creates 0666: anyone on the host could connect and
    name any person. The server makes its own, closed to others from the start."""
    import stat

    from fitness.serve import bind_socket

    path = tmp_path / "fitness.sock"
    listener = bind_socket(str(path))
    try:
        assert stat.S_IMODE(path.stat().st_mode) == 0o660
    finally:
        listener.close()
