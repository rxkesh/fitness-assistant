"""R2P mode: people come signed in through the R2P Gateway, over a unix socket.

docs/r2p-apps-proposal.md §3.2 and §4, as built in R2P (ADR 0019, API guide §4.3.1).
The Gateway names the person in its identity headers, X-R2P-User-Id first; the API
trusts them only because nothing but the R2P edge can open its socket.
"""

import io
import socket
import uuid
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from PIL import Image
from pydantic import SecretStr, ValidationError
from sqlalchemy import select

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


def gateway(user_id: str, **override) -> dict[str, str]:
    """The identity headers R2P's Gateway sets on every request to a service app."""
    headers = {
        "X-R2P-User-Id": user_id,
        "X-R2P-User": "ann",
        "X-R2P-Display-Name": "Ann%20M%C3%BCller",  # percent-encoded UTF-8
        "X-R2P-Roles": "user",
        "X-R2P-Via": "app-token",
    }
    headers.update(override)
    return {k: v for k, v in headers.items() if v is not None}


@pytest.fixture
def served(tmp_path, monkeypatch):
    """What `python -m fitness.serve --uds` sets up before the app starts."""
    from fitness import serve

    path = str(tmp_path / "fitness.sock")
    listener = serve.bind_socket(path)
    monkeypatch.setattr(serve, "listening", path)
    yield path
    listener.close()


@pytest.fixture
def r2p(app, served, monkeypatch):
    """The API in R2P mode, and a client for a person as the Gateway would name them.
    `client=None` is how a request over the unix socket looks: no peer address."""
    monkeypatch.setenv("FITNESS_AUTH_MODE", "r2p")
    monkeypatch.setenv("FITNESS_ROOT_PATH", "/apps/fitness")
    monkeypatch.setenv("FITNESS_API_TOKEN", "a" * 40)  # set, but not used in this mode
    get_settings.cache_clear()
    api = create_app()

    def person(user_id: str | None, **kw) -> TestClient:
        headers = gateway(user_id) if user_id is not None else {}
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


def test_r2p_mode_never_answers_cross_origin(app, served, monkeypatch):
    """Behind R2P every page is same-origin; an origin left in the settings must not
    let another site's page read anyone's data."""
    monkeypatch.setenv("FITNESS_AUTH_MODE", "r2p")
    monkeypatch.setenv("FITNESS_CORS_ORIGINS", "http://evil.test")
    get_settings.cache_clear()
    try:
        ann = TestClient(create_app(), headers=gateway(ANN), client=None)
        sent = {"Origin": "http://evil.test"}
        assert "access-control-allow-origin" not in ann.get("/v1/goals", headers=sent).headers
        preflight = ann.options(
            "/v1/goals", headers={**sent, "Access-Control-Request-Method": "POST"}
        )
        assert "access-control-allow-origin" not in preflight.headers
    finally:
        get_settings.cache_clear()


@pytest.mark.parametrize("sent", [None, "", "richu", "1234", "01a2-not-a-uuid"])
def test_without_an_r2p_id_nobody_is_signed_in(r2p, sent):
    answer = r2p(sent).get("/v1/goals")
    assert answer.status_code == 401
    assert answer.json()["error"]["code"] == "unauthorized"


@pytest.mark.parametrize(
    "change",
    [
        {"X-R2P-User": None},  # every header the Gateway always sets must be there
        {"X-R2P-Via": None},
        {"X-R2P-Via": "cookie"},
        {"X-R2P-User": "Not A Username"},
        {"X-R2P-Display-Name": "%FF"},  # not UTF-8 once decoded
    ],
)
def test_an_incomplete_or_malformed_header_set_is_nobody(r2p, change):
    nobody = r2p(None)
    assert nobody.get("/v1/goals", headers=gateway(ANN, **change)).status_code == 401


def test_a_header_sent_twice_is_nobody(r2p):
    """Two copies mean one is not the Gateway's: neither is believed."""
    headers = [*gateway(ANN).items(), ("X-R2P-User-Id", BEN)]
    assert r2p(None).get("/v1/goals", headers=headers).status_code == 401


def test_the_person_is_their_id_not_their_name(r2p):
    """A username can be changed or reused; records follow X-R2P-User-Id alone."""
    r2p(ANN).post("/v1/goals", json={"category": "strength", "title": "Ann's"})
    renamed = r2p(None).get("/v1/goals", headers=gateway(ANN, **{"X-R2P-User": "ann2"}))
    assert [g["title"] for g in renamed.json()] == ["Ann's"]
    other = r2p(None).get("/v1/goals", headers=gateway(BEN, **{"X-R2P-User": "ann"}))
    assert other.json() == []


def test_the_shared_access_token_is_not_used(r2p):
    # The Gateway never forwards Authorization, so the person is enough.
    assert r2p(ANN).get("/v1/profile").status_code == 200


def test_the_api_never_redirects(r2p):
    """R2P passes a Location only when it points inside /apps/fitness/, and a
    trailing-slash redirect would carry an absolute URL: a stray slash is a 404."""
    ann = r2p(ANN, follow_redirects=False, root_path="/apps/fitness")
    for path in ("/apps/fitness/v1/goals/", "/apps/fitness/v1/profile/"):
        answer = ann.get(path)
        assert answer.status_code == 404 and "location" not in answer.headers
    assert ann.get("/apps/fitness/v1/goals").status_code == 200


def test_requests_over_tcp_are_refused(r2p):
    """Over TCP, anyone could send the header: only the socket is trusted."""
    over_tcp = TestClient(r2p.api, headers=gateway(ANN))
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


def r2p_settings(token=None, cert=None, cors=""):
    return SimpleNamespace(
        auth_mode="r2p", api_token=token, tls_cert_file=cert, tls_key_file=None, cors_origins=cors
    )


def test_r2p_mode_listens_only_on_a_socket(tmp_path):
    sock = str(tmp_path / "fitness.sock")
    assert check(r2p_settings(), sock) == []
    assert "--uds" in check(r2p_settings())[0]
    assert "folder does not exist" in check(r2p_settings(), str(tmp_path / "no" / "x.sock"))[0]
    assert "FITNESS_API_TOKEN" in check(r2p_settings(token="t" * 40), sock)[0]
    assert "R2P serves HTTPS" in check(r2p_settings(cert="c.pem"), sock)[0]
    assert "FITNESS_CORS_ORIGINS" in check(r2p_settings(cors="http://localhost:5173"), sock)[0]

    (tmp_path / "file").write_text("")
    assert "not a socket" in check(r2p_settings(), str(tmp_path / "file"))[0]
    with socket.socket(socket.AF_UNIX) as live:
        live.bind(sock)
        live.listen()
        assert "already listening" in check(r2p_settings(), sock)[0]
    assert check(r2p_settings(), sock) == []  # a socket nobody answers on is replaced


def test_r2p_mode_refuses_to_start_with_the_service_token_over_http(tmp_path):
    sock = str(tmp_path / "fitness.sock")
    plain = r2p_settings()
    plain.inference_service_token = "r2ps_x"
    plain.inference_base_url = "http://r2p-shamu.local/v1"
    assert "https" in check(plain, sock)[0]
    plain.inference_base_url = "https://r2p-shamu.local/v1"
    assert check(plain, sock) == []
    real = get_settings().model_copy(
        update={"auth_mode": "r2p", "inference_base_url": "http://x/v1",
                "inference_service_token": SecretStr("")}
    )  # fmt: skip
    assert not any("https" in p for p in check(real, sock)), "an empty token is no token"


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
    assert planned.moved["goals"] == 1 and planned.moved["observations"] == 1
    assert planned.replaced == {}  # Ann has never signed in
    assert r2p(ANN).get("/v1/goals").json() == []  # a dry run changes nothing

    # Ann signed in once before the move: her empty account gives way, and both the
    # dry run and the move say that her settings are replaced.
    assert r2p(ANN).get("/v1/profile").status_code == 200
    capsys.readouterr()
    assert main(["move", "test:alice", f"r2p:{ANN}", "--dry-run"]) == 0
    out = capsys.readouterr().out
    assert "Would replace" in out and "user_profiles: 1" in out
    assert main(["move", "test:alice", f"r2p:{ANN}"]) == 0
    out = capsys.readouterr().out
    assert "Moved" in out and "Replaced" in out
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


def test_r2p_mode_starts_only_on_a_closed_socket(app, tmp_path, monkeypatch):
    """Started any other way, e.g. `uvicorn --uds`, which makes the socket 0666, any
    process on the host could name any person. The app refuses to start instead."""
    import os

    from fitness import serve

    monkeypatch.setenv("FITNESS_AUTH_MODE", "r2p")
    get_settings.cache_clear()
    try:
        monkeypatch.setattr(serve, "listening", None)
        with pytest.raises(RuntimeError, match="python -m fitness.serve"):
            create_app()

        path = str(tmp_path / "open.sock")
        listener = serve.bind_socket(path)
        os.chmod(path, 0o666)
        monkeypatch.setattr(serve, "listening", path)
        with pytest.raises(RuntimeError, match="open to every user"):
            create_app()
        listener.close()
    finally:
        monkeypatch.undo()
        get_settings.cache_clear()


def test_a_record_saved_during_a_move_is_never_deleted(client):
    """The target is checked for data, then its empty account deleted. A goal saved
    in between must stop the move, not vanish with that account."""
    import threading
    import time

    from fitness.goals.models import Goal
    from fitness.identity.models import User

    client.post("/v1/goals", json={"category": "strength", "title": "Alice's"})
    target = Identity("r2p", ANN)
    with get_sessionmaker()() as db:
        ann = User(id=uuid.uuid7(), identity_provider="r2p", subject=ANN)
        db.add(ann)
        db.commit()
        ann_id = ann.id

    saving = get_sessionmaker()()  # Ann saving a goal, not yet committed
    saving.add(Goal(user_id=ann_id, category="strength", title="Saved mid-move"))
    saving.flush()

    outcome = {}

    def run_move():
        with get_sessionmaker()() as db:
            try:
                outcome["moved"] = move(db, parse_identity("test:alice"), target, dry_run=False)
            except MoveError as e:
                outcome["refused"] = str(e)

    mover = threading.Thread(target=run_move)
    mover.start()
    time.sleep(0.5)  # the move is now waiting on Ann's account
    saving.commit()
    saving.close()
    mover.join(timeout=10)

    assert "already has data" in outcome.get("refused", ""), outcome
    with get_sessionmaker()() as db:
        titles = db.scalars(select(Goal.title).where(Goal.user_id == ann_id)).all()
    assert titles == ["Saved mid-move"]


@pytest.mark.parametrize("stop,given", [("SIGTERM", "setting"), ("SIGINT", "flag")])
def test_stopping_the_server_removes_its_socket(tmp_path, stop, given):
    """systemd stops a service with SIGTERM, after which uvicorn raises the signal
    again. The server must still exit cleanly and leave no socket behind. The socket
    comes from FITNESS_SOCKET_PATH (as the boot service sets it) or from --uds."""
    import os
    import signal
    import subprocess
    import sys
    import time

    path = tmp_path / "fitness.sock"
    env = {
        **os.environ,
        "FITNESS_AUTH_MODE": "r2p",
        "FITNESS_API_TOKEN": "",
        "FITNESS_TLS_CERT_FILE": "",
        "FITNESS_TLS_KEY_FILE": "",
        "FITNESS_PROACTIVE_INTERVAL_SECONDS": "0",
        "FITNESS_SOCKET_PATH": str(path) if given == "setting" else "",
    }
    flag = ["--uds", str(path)] if given == "flag" else []
    server = subprocess.Popen(
        [sys.executable, "-m", "fitness.serve", *flag],
        env=env,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.PIPE,
    )
    try:
        deadline = time.monotonic() + 15
        while not path.exists() and time.monotonic() < deadline:
            time.sleep(0.1)
        assert path.exists(), server.stderr.read1().decode() if server.poll() else "no socket"
        with socket.socket(socket.AF_UNIX) as probe:  # answering, not just bound
            for _ in range(50):
                try:
                    probe.connect(str(path))
                    break
                except OSError:
                    time.sleep(0.1)
        server.send_signal(getattr(signal, stop))
        assert server.wait(timeout=15) == 0
        assert not path.exists()
    finally:
        if server.poll() is None:
            server.kill()
