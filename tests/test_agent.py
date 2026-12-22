import json
from datetime import UTC, datetime, timedelta

import httpx
import pytest
from sqlalchemy import update

from fitness.agent.models import AgentRun, ProposedAction
from fitness.errors import ProviderUnavailableError
from fitness.infrastructure.database.session import get_sessionmaker
from fitness.integrations.inference.fake import FakeInferenceProvider
from fitness.integrations.inference.openai_compatible import OpenAICompatibleProvider
from fitness.integrations.inference.provider import AssistantTurn, ToolCall
from fitness.integrations.inference.registry import get_inference_provider

A = "/v1/agent"
OATS = {"items": [{"name": "oats", "kcal": 300, "protein_g": 10}]}


def say(text):
    return AssistantTurn(content=text, model="fake-1", input_tokens=10, output_tokens=5)


def call(name, arguments, text=None):
    return AssistantTurn(content=text, tool_calls=[ToolCall("x", name, arguments)])


@pytest.fixture
def model(app):
    """Install a scripted model: `model(turn, turn, ...)` returns the fake provider."""

    def install(*script):
        fake = FakeInferenceProvider(list(script))
        app.dependency_overrides[get_inference_provider] = lambda: fake
        return fake

    return install


def new_session(client, workflow="coach"):
    r = client.post(f"{A}/sessions", json={"workflow": workflow})
    assert r.status_code == 201, r.text
    return r.json()["id"]


def ask(client, sid, text="hi"):
    r = client.post(f"{A}/sessions/{sid}/runs", json={"message": text})
    assert r.status_code == 200, r.text
    return r.json()


def meals(client):
    return client.get("/v1/nutrition/meals").json()


# --- availability ---------------------------------------------------------------------


def test_without_inference_the_agent_is_unavailable_and_the_app_is_not(client):
    sid = new_session(client)
    r = client.post(f"{A}/sessions/{sid}/runs", json={"message": "hi"})
    assert r.status_code == 503 and r.json()["error"]["code"] == "provider_unavailable"
    assert client.post("/v1/nutrition/meals", json=OATS).status_code == 201
    assert client.get("/v1/dashboard").status_code == 200
    assert len(client.get(f"{A}/tools").json()) >= 20


def test_a_model_failure_fails_the_run_and_is_kept_out_of_later_history(client, model):
    fake = model(ProviderUnavailableError("model crashed"), say("second try works"))
    sid = new_session(client)
    failed = ask(client, sid, "first question")
    assert (failed["status"], failed["error"], failed["reply"]) == ("failed", "model crashed", None)

    ok = ask(client, sid, "second question")
    assert ok["status"] == "completed" and ok["reply"] == "second try works"
    sent = [m["content"] for m in fake.calls[-1]["messages"] if m["role"] == "user"]
    assert sent == ["second question"]
    # Both runs remain in the transcript for the user.
    assert len(client.get(f"{A}/sessions/{sid}").json()["runs"]) == 2


# --- context and conversation ---------------------------------------------------------


def test_the_model_is_given_user_context_and_tools(client, model):
    client.patch("/v1/profile", json={"timezone": "America/New_York", "unit_system": "imperial"})
    client.post("/v1/profile/preferences", json={"kind": "allergy", "value": "peanuts"})
    client.post("/v1/goals", json={"category": "strength", "title": "Squat 140 kg"})
    client.post("/v1/nutrition/meals", json=OATS)
    fake = model(say("Hello!"))

    run = ask(client, new_session(client), "hello")
    assert run["reply"] == "Hello!" and run["model"] == "fake-1" and run["input_tokens"] == 10

    sent = fake.calls[0]
    system = sent["messages"][0]
    assert system["role"] == "system" and sent["messages"][1] == {
        "role": "user",
        "content": "hello",
    }
    context = json.loads(system["content"].split("# User context\n", 1)[1])
    assert context["preferences"] == [
        {"kind": "allergy", "value": "peanuts", "source": "user_statement"}
    ]
    assert context["profile"]["unit_system"] == "imperial"
    assert context["active_goals"][0]["title"] == "Squat 140 kg"
    assert context["nutrition"]["today_so_far"]["totals"]["kcal"] == 300
    assert context == client.get(f"{A}/context").json() | {"now": context["now"]}
    names = {t["name"] for t in sent["tools"]}
    assert {"log_meal", "get_training_summary"} <= names
    assert all(t["parameters"]["type"] == "object" for t in sent["tools"])


def test_conversation_history_carries_across_runs(client, model):
    fake = model(say("one"), say("two"))
    sid = new_session(client)
    ask(client, sid, "first")
    ask(client, sid, "second")
    roles = [(m["role"], m["content"]) for m in fake.calls[1]["messages"][1:]]
    assert roles == [("user", "first"), ("assistant", "one"), ("user", "second")]
    detail = client.get(f"{A}/sessions/{sid}").json()
    assert detail["title"] == "first"
    assert [(r["message"], r["reply"]) for r in detail["runs"]] == [
        ("first", "one"),
        ("second", "two"),
    ]


def test_read_tools_run_immediately_and_feed_the_model(client, model):
    client.post("/v1/nutrition/meals", json={**OATS, "occurred_at": "2026-12-01T08:00:00Z"})
    fake = model(
        call("get_nutrition_summary", {"window_days": 3, "end": "2026-12-03"}, "Let me check."),
        say("You averaged 300 kcal on the 1 day you logged."),
    )
    run = ask(client, new_session(client), "how was my week?")
    assert run["reply"].startswith("You averaged")
    step = run["steps"][0]
    assert step["tool"] == "get_nutrition_summary" and step["ok"]
    assert step["result"]["result"]["coverage"]["days_missing"] == 2
    assert run["actions"] == []

    # The second model call saw the assistant's tool call and its result.
    assistant, tool = fake.calls[1]["messages"][-2:]
    assert assistant["tool_calls"][0]["name"] == "get_nutrition_summary"
    assert tool["role"] == "tool" and tool["tool_call_id"] == assistant["tool_calls"][0]["id"]
    assert json.loads(tool["content"])["result"]["nutrients"]["kcal"]["average"] == 300


# --- writes go through approval -------------------------------------------------------


def test_a_write_is_only_proposed_until_the_user_approves_it(client, model):
    fake = model(call("log_meal", OATS), say("I've proposed logging your oats."))
    run = ask(client, new_session(client), "I had oats")
    assert meals(client) == []  # nothing written

    action = run["actions"][0]
    assert (action["status"], action["policy"], action["tool_name"]) == (
        "proposed",
        "approval",
        "log_meal",
    )
    assert action["summary"] == "Log meal with 1 item, 1 estimated by the assistant"
    assert action["preview"]["totals"]["kcal"] == 300  # dry run, not saved
    told = json.loads(fake.calls[1]["messages"][-1]["content"])
    assert told["status"] == "awaiting_user_approval" and told["action_id"] == action["id"]
    assert [a["id"] for a in client.get("/v1/dashboard").json()["pending_actions"]] == [
        action["id"]
    ]

    done = client.post(f"/v1/actions/{action['id']}/approve").json()
    assert done["status"] == "completed" and done["result"]["totals"]["kcal"] == 300
    assert len(meals(client)) == 1

    # Approving twice cannot execute twice.
    assert client.post(f"/v1/actions/{action['id']}/approve").status_code == 409
    assert len(meals(client)) == 1
    assert client.get("/v1/dashboard").json()["pending_actions"] == []


def test_a_rejected_action_changes_nothing(client, model):
    model(call("log_meal", OATS), say("ok"))
    action = ask(client, new_session(client))["actions"][0]
    assert client.post(f"/v1/actions/{action['id']}/reject").json()["status"] == "rejected"
    assert client.post(f"/v1/actions/{action['id']}/approve").status_code == 409
    assert meals(client) == []
    assert [a["status"] for a in client.get("/v1/actions").json()] == ["rejected"]


def test_an_impossible_action_is_refused_at_proposal_time(client, model):
    ghost = "019b0000-0000-7000-8000-000000000000"
    fake = model(call("log_meal", {"items": [{"food_id": ghost, "quantity_g": 100}]}), say("sorry"))
    run = ask(client, new_session(client))
    assert run["actions"] == [] and client.get("/v1/actions").json() == []
    assert run["steps"][0] == {
        "tool": "log_meal", "arguments": {"items": [{"food_id": ghost, "quantity_g": 100}]},
        "ok": False, "result": None, "error": "food not found",
    }  # fmt: skip
    assert json.loads(fake.calls[1]["messages"][-1]["content"])["ok"] is False


def test_repeating_a_tool_call_does_not_duplicate_the_proposal(client, model):
    model(call("log_meal", OATS), call("log_meal", OATS), say("done"))
    sid = new_session(client)
    run = ask(client, sid)
    assert len(run["steps"]) == 2 and len(client.get("/v1/actions").json()) == 1


def test_an_action_that_can_no_longer_succeed_fails_cleanly(client, model):
    food = client.post("/v1/nutrition/foods", json={"name": "rice", "kcal": 130}).json()
    model(call("log_meal", {"items": [{"food_id": food["id"], "quantity_g": 200}]}), say("ok"))
    action = ask(client, new_session(client))["actions"][0]
    assert action["preview"]["totals"]["kcal"] == 260
    client.delete(f"/v1/nutrition/foods/{food['id']}")

    failed = client.post(f"/v1/actions/{action['id']}/approve").json()
    assert (failed["status"], failed["error"]) == ("failed", "food not found")
    assert meals(client) == []


def test_proposals_expire(client, model):
    model(call("log_meal", OATS), say("ok"))
    action = ask(client, new_session(client))["actions"][0]
    with get_sessionmaker()() as db:
        db.execute(update(ProposedAction).values(expires_at=datetime.now(UTC) - timedelta(hours=1)))
        db.commit()
    assert client.post(f"/v1/actions/{action['id']}/approve").status_code == 409
    assert client.get(f"/v1/actions/{action['id']}").json()["status"] == "expired"
    assert meals(client) == []


def test_the_user_can_let_a_configurable_tool_run_without_asking(client, model):
    assert client.put(f"{A}/tools/log_meal/policy", json={"policy": "auto"}).status_code == 204
    assert (
        client.put(f"{A}/tools/set_nutrition_target/policy", json={"policy": "auto"}).status_code
        == 400
    )
    assert client.put(f"{A}/tools/list_meals/policy", json={"policy": "auto"}).status_code == 400
    policies = {t["name"]: t["policy"] for t in client.get(f"{A}/tools").json()}
    assert (policies["log_meal"], policies["log_workout"], policies["list_meals"]) == (
        "auto",
        "approval",
        "read",
    )

    fake = model(call("log_meal", OATS), say("Logged."))
    run = ask(client, new_session(client), "I had oats")
    assert len(meals(client)) == 1
    action = run["actions"][0]  # still recorded, for the audit trail
    assert (action["status"], action["policy"]) == ("completed", "auto")
    assert json.loads(fake.calls[1]["messages"][-1]["content"])["status"] == "completed"

    client.put(f"{A}/tools/log_meal/policy", json={"policy": "approval"})
    model(call("log_meal", OATS), say("Proposed."))
    assert ask(client, new_session(client))["actions"][0]["status"] == "proposed"
    assert len(meals(client)) == 1


def test_what_the_agent_remembers_is_stored_as_unconfirmed(client, model):
    model(call("remember_preference", {"kind": "food_dislike", "value": "cilantro"}), say("Noted."))
    run = ask(client, new_session(client), "ugh, cilantro")
    assert run["actions"][0]["status"] == "completed"
    pref = client.get("/v1/profile/preferences").json()[0]
    assert (pref["value"], pref["source"], pref["last_confirmed_at"]) == (
        "cilantro",
        "inferred",
        None,
    )


def test_multi_step_workout_logging_through_the_agent(client, model):
    client.put(f"{A}/tools/log_workout/policy", json={"policy": "auto"})

    def log_with_found_exercise(messages):
        exercise = json.loads(messages[-1]["content"])["result"]
        return call("log_workout", {"sets": [
            {"exercise_id": exercise["id"], "reps": 5, "weight_kg": 100}] * 3})  # fmt: skip

    model(
        call("list_exercises", {"query": "squat"}),
        call(
            "create_exercise", {"name": "Squat", "modality": "strength", "muscle_groups": ["legs"]}
        ),
        log_with_found_exercise,
        say("Logged 3x5 at 100 kg."),
    )
    run = ask(client, new_session(client, "training"), "squatted 3x5 at 100")
    assert [s["ok"] for s in run["steps"]] == [True, True, True]
    assert [a["tool_name"] for a in run["actions"]] == ["create_exercise", "log_workout"]
    summary = client.get("/v1/training/summary").json()
    assert (summary["sessions"], summary["volume_kg"]) == (1, 1500)


# --- robustness -----------------------------------------------------------------------


def test_bad_tool_calls_are_reported_to_the_model_not_raised(client, model):
    model(
        AssistantTurn(
            content=None,
            tool_calls=[
                ToolCall("a", "drop_database", {}),
                ToolCall("b", "get_nutrition_summary", {"window_days": 9999}),
                ToolCall("c", "list_meals", None, raw_arguments="{not json"),
                ToolCall("d", "list_meals", {"start": "2026-12-05", "end": "2026-12-01"}),
            ],
        ),  # fmt: skip
        say("recovered"),
    )
    run = ask(client, new_session(client))
    assert run["status"] == "completed" and run["reply"] == "recovered"
    assert [s["ok"] for s in run["steps"]] == [False] * 4
    assert run["steps"][0]["error"] == "unknown tool 'drop_database'"
    assert run["steps"][1]["error"]["invalid_arguments"][0]["loc"] == ["window_days"]
    assert run["steps"][3]["error"] == "end must not be before start"


def test_a_workflow_only_exposes_its_own_tools(client, model):
    fake = model(call("log_workout", {"sets": []}), say("can't"))
    run = ask(client, new_session(client, "nutrition"))
    assert run["steps"][0]["error"] == "unknown tool 'log_workout'"
    names = {t["name"] for t in fake.calls[0]["tools"]}
    assert "log_meal" in names and "log_workout" not in names
    assert client.post(f"{A}/sessions", json={"workflow": "nope"}).status_code == 400


def test_a_model_that_never_stops_calling_tools_hits_the_step_limit(client, model):
    model(*[call("list_goals", {})] * 20)
    run = ask(client, new_session(client))
    assert run["status"] == "failed" and "step limit" in run["error"]
    assert len(run["steps"]) == 8


def test_only_one_run_per_session_at_a_time(client, model):
    model(say("hi"))
    sid = new_session(client)
    ask(client, sid)
    with get_sessionmaker()() as db:
        db.execute(update(AgentRun).values(status="running", finished_at=None))
        db.commit()
    assert client.post(f"{A}/sessions/{sid}/runs", json={"message": "again"}).status_code == 409


def test_streaming_reports_progress_as_events(client, model):
    model(call("list_goals", {}, "Checking your goals."), say("You have none."))
    sid = new_session(client)
    r = client.post(f"{A}/sessions/{sid}/runs/stream", json={"message": "goals?"})
    assert r.headers["content-type"].startswith("text/event-stream")
    events = [
        (block.split("\n")[0].removeprefix("event: "), json.loads(block.split("data: ", 1)[1]))
        for block in r.text.strip().split("\n\n")
    ]
    names = [name for name, _ in events]
    assert names == "run_started message tool_call tool_result message run_finished".split()
    final = events[-1][1]["run"]
    assert final["status"] == "completed" and final["reply"] == "You have none."
    assert client.get(f"{A}/sessions/{sid}").json()["runs"][0]["id"] == final["id"]


# --- isolation and audit --------------------------------------------------------------


def test_sessions_and_actions_are_private_and_actions_outlive_sessions(client, bob, model):
    model(call("log_meal", OATS), say("ok"))
    sid = new_session(client)
    action = ask(client, sid)["actions"][0]

    assert bob.get(f"{A}/sessions").json() == [] and bob.get("/v1/actions").json() == []
    assert bob.get(f"{A}/sessions/{sid}").status_code == 404
    assert bob.post(f"{A}/sessions/{sid}/runs", json={"message": "x"}).status_code == 404
    for verb in ("approve", "reject"):
        assert bob.post(f"/v1/actions/{action['id']}/{verb}").status_code == 404
    assert meals(client) == [] and meals(bob) == []

    assert client.delete(f"{A}/sessions/{sid}").status_code == 204
    kept = client.get(f"/v1/actions/{action['id']}").json()
    assert kept["status"] == "proposed" and kept["session_id"] is None


# --- OpenAI-compatible adapter --------------------------------------------------------


def test_openai_compatible_adapter_speaks_the_wire_format():
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["auth"] = request.headers.get("authorization")
        seen["context"] = request.headers.get("x-r2p-context")
        seen["body"] = json.loads(request.content)
        return httpx.Response(200, json={
            "model": "local-model",
            "usage": {"prompt_tokens": 100, "completion_tokens": 20},
            "choices": [{"message": {"role": "assistant", "content": None, "tool_calls": [
                {"id": "c1", "type": "function",
                 "function": {"name": "list_meals", "arguments": '{"start": "2026-12-01"}'}},
                {"id": "c2", "type": "function", "function": {"name": "x", "arguments": "{oops"}},
            ]}}],
        })  # fmt: skip

    provider = OpenAICompatibleProvider(
        "http://llm.test/v1/", "local-model", "secret",
        httpx.Client(transport=httpx.MockTransport(handler)),
    )  # fmt: skip
    turn = provider.complete(
        [
            {"role": "user", "content": "hi"},
            {
                "role": "assistant",
                "content": None,
                "tool_calls": [
                    {"id": "p1", "name": "list_goals", "arguments": {"status": "active"}}
                ],
            },
            {"role": "tool", "tool_call_id": "p1", "content": "[]"},
        ],  # fmt: skip
        [{"name": "list_meals", "description": "d", "parameters": {"type": "object"}}],
        conversation_id="chat-7",
    )
    body = seen["body"]
    assert seen["auth"] == "Bearer secret" and body["model"] == "local-model"
    assert seen["context"] == "chat-7"
    assert body["tools"][0] == {
        "type": "function",
        "function": {"name": "list_meals", "description": "d", "parameters": {"type": "object"}},
    }
    assert body["messages"][1]["tool_calls"][0] == {
        "id": "p1", "type": "function",
        "function": {"name": "list_goals", "arguments": '{"status": "active"}'},
    }  # fmt: skip
    assert (turn.model, turn.input_tokens, turn.output_tokens) == ("local-model", 100, 20)
    assert turn.tool_calls[0].arguments == {"start": "2026-12-01"}
    assert turn.tool_calls[1].arguments is None and turn.tool_calls[1].raw_arguments == "{oops"


def test_openai_compatible_adapter_reports_failures_as_unavailable():
    def boom(request):
        raise httpx.ConnectError("refused")

    for transport in (
        httpx.MockTransport(lambda r: httpx.Response(500, text="oom")),
        httpx.MockTransport(lambda r: httpx.Response(200, json={"choices": []})),
        httpx.MockTransport(boom),
    ):
        provider = OpenAICompatibleProvider(
            "http://llm.test/v1", "m", client=httpx.Client(transport=transport)
        )
        with pytest.raises(ProviderUnavailableError):
            provider.complete([{"role": "user", "content": "hi"}], [])


def test_openai_compatible_adapter_explains_gateway_errors_and_retries_when_told_to():
    def gateway_error(status, code, **headers):
        body = {"error": {"code": code, "message": "m", "type": "t", "param": None}}
        return httpx.Response(status, json=body, headers=headers)

    def provider(handler):
        client = httpx.Client(transport=httpx.MockTransport(handler))
        return OpenAICompatibleProvider("http://llm.test/v1", "qwen", client=client)

    ask = ([{"role": "user", "content": "hi"}], [])
    with pytest.raises(ProviderUnavailableError, match="'qwen' is not loaded"):
        provider(lambda r: gateway_error(409, "model_not_loaded")).complete(*ask)
    with pytest.raises(ProviderUnavailableError, match="rejected the API token"):
        provider(lambda r: gateway_error(401, "authentication_required")).complete(*ask)

    replies = [
        gateway_error(429, "model_overloaded", **{"retry-after": "0"}),
        httpx.Response(200, json={"choices": [{"message": {"content": "ok"}}]}),
    ]
    assert provider(lambda r: replies.pop(0)).complete(*ask).content == "ok"
    assert replies == []
    # Without a Retry-After (or with a long one) it fails straight away.
    with pytest.raises(ProviderUnavailableError, match="503 model_not_ready"):
        provider(lambda r: gateway_error(503, "model_not_ready")).complete(*ask)


def test_load_on_demand_asks_r2p_to_load_a_stopped_model_only_when_switched_on():
    seen = []

    def handler(request):
        seen.append(request.headers.get("x-r2p-load"))
        return httpx.Response(200, json={"choices": [{"message": {"content": "ok"}}]})

    ask = ([{"role": "user", "content": "hi"}], [])
    for on in (True, False):
        client = httpx.Client(transport=httpx.MockTransport(handler))
        OpenAICompatibleProvider(
            "http://llm.test/v1", "m", client=client, load_on_demand=on
        ).complete(*ask)
    assert seen == ["on-demand", None]


def test_on_demand_refusals_are_explained():
    def provider(status, code, on=True, **headers):
        body = {"error": {"code": code, "message": "need 40 GiB, 12 free", "type": "t"}}
        client = httpx.Client(
            transport=httpx.MockTransport(
                lambda r: httpx.Response(status, json=body, headers=headers)
            )
        )
        return OpenAICompatibleProvider(
            "http://llm.test/v1", "qwen", client=client, load_on_demand=on
        )

    ask = ([{"role": "user", "content": "hi"}], [])
    cases = [
        (503, "model_capacity_unavailable", "no room on the GPU.*need 40 GiB"),
        (409, "insufficient_vram", "larger than the GPU"),
        (409, "fit_unknown", "cannot tell whether it fits"),
        (503, "model_load_failed", "failed to load"),
        (504, "model_load_timeout", "took too long to load"),
        (403, "permission_denied", "may not load models"),
    ]
    for status, code, expected in cases:
        with pytest.raises(ProviderUnavailableError, match=expected):
            provider(status, code).complete(*ask)
    # A long Retry-After is not waited for: the person hears straight away.
    with pytest.raises(ProviderUnavailableError, match="no room"):
        provider(503, "model_capacity_unavailable", **{"retry-after": "60"}).complete(*ask)
    # With loading switched off, "not loaded" points at the setting.
    with pytest.raises(ProviderUnavailableError, match="FITNESS_INFERENCE_LOAD_ON_DEMAND"):
        provider(409, "model_not_loaded", on=False).complete(*ask)


def test_background_checks_never_load_a_model(monkeypatch):
    from fastapi import Request

    from fitness.config import get_settings
    from fitness.integrations.inference import registry

    monkeypatch.setenv("FITNESS_INFERENCE_BASE_URL", "http://llm.test/v1")
    monkeypatch.setenv("FITNESS_INFERENCE_MODEL", "qwen")
    monkeypatch.setenv("FITNESS_INFERENCE_LOAD_ON_DEMAND", "true")
    get_settings.cache_clear()
    try:
        request = Request({"type": "http", "headers": []})
        assert registry.get_inference_provider(request)._load_on_demand is True
        assert registry.get_background_inference_provider()._load_on_demand is False
    finally:
        monkeypatch.undo()
        get_settings.cache_clear()


# --- guardrails enforced by the backend, whatever the model says --------------------


def test_the_agents_own_numbers_are_recorded_as_estimates_until_approved(client, model):
    pizza = {"name": "pizza slice", "kcal": 285, "user_confirmed": True}  # model tries to confirm
    stated = {"name": "protein bar", "kcal": 200, "nutrition_source": "nutrition_label"}
    fake = model(call("log_meal", {"items": [pizza, stated]}), say("Proposed."))
    action = ask(client, new_session(client))["actions"][0]
    sources = [(i["nutrition_source"], i["user_confirmed"]) for i in action["preview"]["items"]]
    assert sources == [("ai_estimated", False), ("nutrition_label", False)]
    spec = next(t for t in fake.calls[0]["tools"] if t["name"] == "log_meal")
    assert "user_confirmed" not in json.dumps(spec)  # not something the model is offered

    done = client.post(f"/v1/actions/{action['id']}/approve").json()
    items = done["result"]["items"]
    assert [(i["nutrition_source"], i["user_confirmed"]) for i in items] == [
        ("ai_estimated", True),
        ("nutrition_label", True),
    ]
    summary = client.get("/v1/nutrition/summary?window_days=1&end=2099-01-01").json()
    assert summary["kcal_share_by_source"] == {}  # nothing in that window; shape check only


def test_auto_logged_meals_are_never_marked_user_confirmed(client, model):
    client.put(f"{A}/tools/log_meal/policy", json={"policy": "auto"})
    model(call("log_meal", OATS), say("Logged."))
    ask(client, new_session(client))
    item = meals(client)[0]["items"][0]
    assert (item["nutrition_source"], item["user_confirmed"]) == ("ai_estimated", False)


def test_the_agent_cannot_propose_a_crash_diet(client, model):
    client.post("/v1/observations", json={"kind": "body_weight", "value": 90})
    soon = (datetime.now(UTC) + timedelta(days=21)).date().isoformat()
    crash_goal = {
        "category": "body_composition", "title": "Lose 10 kg", "metric_kind": "body_weight",
        "target_value": 80, "target_date": soon,
    }  # fmt: skip
    model(
        call("set_nutrition_target", {"kcal": 500}),
        call("create_goal", crash_goal),
        call("set_nutrition_target", {"kcal": 1800}),
        call("create_goal", {**crash_goal, "target_date": "2099-01-01"}),
        say("ok"),
    )
    run = ask(client, new_session(client))
    assert [s["ok"] for s in run["steps"]] == [False, False, True, True]
    assert "below 1200" in run["steps"][0]["error"]
    assert "3.3 kg of body-weight change per week" in run["steps"][1]["error"]
    assert [a["arguments"].get("kcal") for a in run["actions"]] == [1800, None]
    # The person can still set their own target directly; the limit is on the agent only.
    assert client.put("/v1/nutrition/targets", json={"kcal": 900}).status_code == 200


def test_a_dated_weight_goal_needs_a_known_starting_weight(client, model):
    goal = {
        "category": "body_composition", "title": "Lose 10 kg", "metric_kind": "body_weight",
        "target_value": 55, "target_date": "2099-01-01",
    }  # fmt: skip
    model(
        call("create_goal", goal),  # nothing on record: the target is a guess
        call("create_goal", {**goal, "baseline_value": 65}),  # the user stated a start
        call("create_goal", {"category": "consistency", "title": "Walk daily"}),  # unaffected
        say("ok"),
    )
    run = ask(client, new_session(client))
    assert [s["ok"] for s in run["steps"]] == [False, True, True]
    assert "no body weight is on record" in run["steps"][0]["error"]


def test_tool_schemas_are_flat_and_put_identity_first(client, model):
    fake = model(say("hi"))
    ask(client, new_session(client))
    specs = {t["name"]: t["parameters"] for t in fake.calls[0]["tools"]}
    text = json.dumps(specs)
    assert "$ref" not in text and "anyOf" not in text and "$defs" not in text
    item = list(specs["log_meal"]["properties"]["items"]["items"]["properties"])
    assert item[:2] == ["name", "food_id"] and item.index("name") < item.index("kcal")
    workout_set = list(specs["log_workout"]["properties"]["sets"]["items"]["properties"])
    assert workout_set[0] == "exercise_id"
