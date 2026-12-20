"""Two people, every route: nothing of one may reach the other.

Each area's own tests check its privacy case by case. This sweeps the whole API, so a
route added later is covered too, or the sweep fails until it is:

- Alice records something in every area. Her ids fill every path parameter.
- Bob tries every route on each of her ids: each one must answer 404.
- Bob reads every route that lists or sums things: none may show her ids or text.
- Alice's records read the same afterwards: none of Bob's writes landed.
- Dave, with records of his own, writes each one again pointing at one of hers
  (a meal of her food, a session of her template): each is refused.
- Dave's assistant calls every tool that takes an id with one of hers: each is
  refused, whether it reads or writes.
"""

import json
import re
import uuid
from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient

from fitness.config import get_settings
from fitness.infrastructure.database.session import get_sessionmaker
from fitness.integrations.inference.fake import FakeInferenceProvider
from fitness.integrations.inference.provider import AssistantTurn, ToolCall
from fitness.integrations.inference.registry import get_inference_provider
from fitness.proactive.models import Notification

# In every name, title and note Alice writes, so a leak shows even in derived text.
MARK = "alice-private-7f3a"
SOON = (datetime.now(UTC) + timedelta(days=3)).replace(hour=18, minute=0, second=0, microsecond=0)

# Path parameters that name something of the caller's own, not a record: Bob asking
# for his own day or his own tool's policy is no leak. The list sweep covers them.
OWN = {
    "day": "a date on the caller's own calendar",
    "tool_name": "the caller's own policy for a tool",
}


def created(response, status=201):
    assert response.status_code == status, response.text
    return response.json()


def turn(name, args, text=None):
    return AssistantTurn(content=text, tool_calls=[ToolCall("c1", name, args)], model="fake")


@pytest.fixture
def model(app, monkeypatch):
    monkeypatch.setenv("FITNESS_INFERENCE_VISION_MODEL", "see-1")
    get_settings.cache_clear()

    def install(*script):
        fake = FakeInferenceProvider(list(script))
        app.dependency_overrides[get_inference_provider] = lambda: fake
        return fake

    yield install
    monkeypatch.undo()
    get_settings.cache_clear()


def photo() -> bytes:
    import io

    from PIL import Image

    out = io.BytesIO()
    Image.new("RGB", (60, 40), (200, 120, 60)).save(out, format="JPEG")
    return out.getvalue()


def seed(
    client, model, who="alice", mark=MARK
) -> tuple[dict[str, str], dict[tuple[str, str], dict]]:
    """Alice's records in every area: (her id for each path parameter, the bodies
    she used, by route, for Bob to send back)."""
    ids: dict[str, str] = {}
    bodies: dict[tuple[str, str], dict] = {}

    client.patch("/v1/profile", json={"timezone": "UTC"})
    ids["pref_id"] = created(
        client.post("/v1/profile/preferences", json={"kind": "food_dislike", "value": mark})
    )["id"]
    ids["observation_id"] = created(
        client.post("/v1/observations", json={"kind": "body_weight", "value": 81, "note": mark})
    )["id"]
    ids["goal_id"] = created(
        client.post("/v1/goals", json={"category": "strength", "title": mark})
    )["id"]

    food = {"name": mark, "kcal": 165, "protein_g": 31, "carbs_g": 0, "fat_g": 3.6}
    ids["food_id"] = created(client.post("/v1/nutrition/foods", json=food))["id"]
    meal = {"name": mark, "items": [{"food_id": ids["food_id"], "quantity_g": 200}]}
    ids["meal_id"] = created(client.post("/v1/nutrition/meals", json=meal))["id"]
    bodies["PUT", "/v1/nutrition/meals/{meal_id}"] = meal
    client.put("/v1/nutrition/targets", json={"kcal": 2345})

    recipe = {
        "name": mark,
        "servings": 2,
        "ingredients": [{"food_id": ids["food_id"], "quantity_g": 400}],
    }
    ids["recipe_id"] = created(client.post("/v1/recipes", json=recipe))["id"]
    bodies["PUT", "/v1/recipes/{recipe_id}"] = recipe
    entry = {"date": SOON.date().isoformat(), "slot": "dinner", "recipe_id": ids["recipe_id"]}
    plan = created(client.post("/v1/meal-plans", json={"name": mark, "entries": [entry]}))
    ids["plan_id"] = plan["id"]
    ids["entry_id"] = plan["days"][0]["entries"][0]["id"]
    bodies["POST", "/v1/meal-plans/{plan_id}/entries"] = entry
    shopping = created(client.post(f"/v1/meal-plans/{ids['plan_id']}/shopping-list"))
    ids["list_id"] = shopping["id"]
    item = {"name": mark, "quantity_g": 100}
    ids["item_id"] = created(client.post(f"/v1/shopping-lists/{ids['list_id']}/items", json=item))[
        "items"
    ][-1]["id"]
    bodies["POST", "/v1/shopping-lists/{list_id}/items"] = item
    bodies["PATCH", "/v1/shopping-lists/{list_id}/items/{item_id}"] = {"checked": True}

    ex = {"name": mark, "modality": "strength", "muscle_groups": ["chest"]}
    ids["exercise_id"] = created(client.post("/v1/training/exercises", json=ex))["id"]
    template = {
        "name": mark,
        "exercises": [{"exercise_id": ids["exercise_id"], "target_sets": 3}],
    }
    ids["template_id"] = created(client.post("/v1/training/templates", json=template))["id"]
    bodies["PUT", "/v1/training/templates/{template_id}"] = template
    program = {"name": mark, "days": [{"template_id": ids["template_id"]}, {"label": "Rest"}]}
    made = created(client.post("/v1/training/programs", json=program))
    ids["program_id"], ids["program_day_id"] = made["id"], made["days"][0]["id"]
    session = {
        "started_at": "2026-12-01T18:00:00Z",
        "notes": mark,
        "sets": [{"exercise_id": ids["exercise_id"], "reps": 5, "weight_kg": 100}],
    }
    ids["session_id"] = created(client.post("/v1/training/sessions", json=session))["id"]
    bodies["PUT", "/v1/training/sessions/{session_id}"] = session

    event = {"title": mark, "starts_at": SOON.isoformat(), "notes": mark}
    ids["event_id"] = created(client.post("/v1/schedule/events", json=event))["id"]
    created(client.put("/v1/recovery/checkins/2026-12-01", json={"note": mark, "energy": 3}), 200)
    ids["review_id"] = created(client.post("/v1/coaching/reviews"))["id"]

    with get_sessionmaker()() as db:
        from fitness.identity.models import User

        owner = db.query(User.id).filter(User.subject == who).scalar()
        note = Notification(
            user_id=owner,
            kind="morning_briefing",
            dedupe_key=mark,
            title=mark,
            body=mark,
            created_at=datetime.now(UTC),
        )
        db.add(note)
        db.commit()
        ids["notification_id"] = str(note.id)

    report = {"items": [{"name": mark, "quantity_g": 100, "kcal": 200, "search_term": "x"}]}
    model(turn("report_meal", report))
    draft = created(
        client.post(
            "/v1/nutrition/meal-drafts",
            data={"text": mark},
            files=[("images", ("a.jpg", photo(), "image/jpeg"))],
        )
    )
    ids["draft_id"], ids["image_id"] = draft["id"], draft["images"][0]["id"]
    model(
        turn("log_meal", {"items": [{"name": mark, "kcal": 300, "protein_g": 10}]}),
        AssistantTurn(content="proposed", model="fake"),
    )
    ids["session_id_agent"] = created(
        client.post("/v1/agent/sessions", json={"workflow": "coach"})
    )["id"]
    run = created(
        client.post(f"/v1/agent/sessions/{ids['session_id_agent']}/runs", json={"message": mark}),
        200,
    )
    assert run["actions"], run
    ids["action_id"] = run["actions"][0]["id"]
    bodies["POST", "/v1/agent/sessions/{session_id}/runs"] = {"message": mark}
    bodies["POST", "/v1/agent/sessions/{session_id}/runs/stream"] = {"message": mark}
    return ids, bodies


def api_routes(app):
    """Every /v1 operation in the OpenAPI document: what clients are told exists. No
    route is left out of the document (nothing sets include_in_schema=False)."""
    for path, operations in app.openapi()["paths"].items():
        if path.startswith("/v1"):
            for method in sorted(operations):
                yield method.upper(), path, set(re.findall(r"{(\w+)}", path))


def fill(path: str, params: set[str], ids: dict[str, str]) -> str:
    for name in params:
        # Agent sessions and training sessions share the parameter name.
        key = "session_id_agent" if name == "session_id" and "/agent/" in path else name
        path = path.replace("{" + name + "}", ids[key])
    return path


def leaks(text: str, ids: dict[str, str]) -> list[str]:
    return [MARK] * (MARK in text) + [k for k, v in ids.items() if v in text]


UUID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")
MOMENT = re.compile(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(\.\d+)?(Z|[+-]\d\d:\d\d)?")


def plain(text: str) -> str:
    """A reply with its own ids and clock times blanked, to compare across people."""
    return MOMENT.sub("<time>", UUID.sub("<id>", text))


def test_one_person_never_reaches_anothers_data(app, client, bob, model):
    ids, bodies = seed(client, model)
    routes = list(api_routes(app))

    # Every path parameter is either one of Alice's records or the caller's own.
    assert len(routes) > 100, "the sweep found too few routes to mean anything"
    unknown = {p for _, _, params in routes for p in params} - set(ids) - set(OWN)
    assert not unknown, f"new path parameters: seed them in this test: {unknown}"

    targeted = [(m, p, params) for m, p, params in routes if params and not params & set(OWN)]
    readable = [(p, params) for m, p, params in targeted if m == "GET"]
    before = {p: client.get(fill(p, params, ids)).content for p, params in readable}

    refused = {}
    for method, path, params in targeted:
        url = fill(path, params, ids)
        body = bodies.get((method, path))
        answer = bob.request(method, url, json=body if body is not None else {})
        if answer.status_code != 404:
            refused[method, path] = answer.status_code
    assert refused == {}, "Bob got something other than 404 on Alice's records"

    after = {p: client.get(fill(p, params, ids)).content for p, params in readable}
    assert after == before, "a request of Bob's changed Alice's records"

    # Bob has recorded nothing, so every read of his must look exactly like that of
    # Carol, who has never used the app: any total, count or name of Alice's that
    # reached him would make the two differ.
    carol = TestClient(app, headers={"x-test-user": "carol"})
    shown, differ = {}, {}
    for method, path, params in routes:
        if method != "GET" or (params and not params <= set(OWN)) or path in NOT_PERSONAL:
            continue
        url = path.replace("{day}", "2026-12-01").replace("{tool_name}", "log_meal")
        answer = bob.get(url, params=QUERY.get(path, {}))
        # A day Bob recorded nothing on is rightly not found; lists always answer.
        assert answer.status_code in ((200, 404) if params else (200,)), (path, answer.text)
        if found := leaks(answer.text, ids):
            shown[path] = found
        if plain(answer.text) != plain(carol.get(url, params=QUERY.get(path, {})).text):
            differ[path] = answer.text[:300]
    assert shown == {}, "Bob saw Alice's data"
    assert differ == {}, "Bob's reads differ from those of someone with no data"

    # The sweep looked at something: Alice's own lists do show her records.
    mine = json.dumps([client.get(p).json() for p in ("/v1/goals", "/v1/nutrition/meals")])
    assert MARK in mine


# Read routes that hold nobody's data, and why.
NOT_PERSONAL = {
    "/v1/nutrition/foods/external": "searches the outside food database (off in tests)",
}

# Query parameters for read routes that need them, so they answer rather than 422.
WINDOW = {"start": "2026-11-01", "end": (SOON + timedelta(days=7)).date().isoformat()}
QUERY = {
    "/v1/nutrition/summary": {"window_days": 60, "end": "2026-12-31"},
    "/v1/nutrition/days": WINDOW,
    "/v1/calendar": WINDOW,
    "/v1/schedule/events": WINDOW,
    "/v1/schedule/free-slots": {
        "start": SOON.date().isoformat(),
        "end": (SOON + timedelta(days=1)).date().isoformat(),
    },
}


# Every reference to another record that a request body can carry, by route: one or
# more bodies, with each reference as a {placeholder}. The test checks this covers
# every `*_id` field in every request schema, so a new reference must be added here.
DAY = SOON.date().isoformat()
# Clear of the event seed() makes at SOON, and of each other.
LATER = (SOON - timedelta(hours=4)).isoformat()
EARLIER = (SOON - timedelta(hours=6)).isoformat()
REFS = {
    ("POST", "/v1/nutrition/meals"): [
        {"name": "m", "items": [{"food_id": "{food_id}", "quantity_g": 100}]}
    ],
    ("PUT", "/v1/nutrition/meals/{meal_id}"): [
        {"name": "m", "items": [{"food_id": "{food_id}", "quantity_g": 100}]}
    ],
    ("PATCH", "/v1/nutrition/meal-drafts/{draft_id}"): [
        {"items": [{"name": "m", "food_id": "{food_id}", "quantity_g": 100}]}
    ],
    ("POST", "/v1/recipes"): [
        {"name": "r", "servings": 1, "ingredients": [{"food_id": "{food_id}", "quantity_g": 50}]}
    ],
    ("PUT", "/v1/recipes/{recipe_id}"): [
        {"name": "r", "servings": 1, "ingredients": [{"food_id": "{food_id}", "quantity_g": 50}]}
    ],
    ("POST", "/v1/meal-plans"): [
        {"name": "p", "entries": [{"date": DAY, "slot": "lunch", "recipe_id": "{recipe_id}"}]}
    ],
    # The plan's own day: a plan spans at most 14 days.
    ("POST", "/v1/meal-plans/{plan_id}/entries"): [
        {"date": DAY, "slot": "lunch", "recipe_id": "{recipe_id}"}
    ],
    ("PATCH", "/v1/meal-plans/{plan_id}/entries/{entry_id}"): [{"recipe_id": "{recipe_id}"}],
    ("POST", "/v1/training/templates"): [
        {"name": "t", "exercises": [{"exercise_id": "{exercise_id}", "target_sets": 3}]}
    ],
    ("PUT", "/v1/training/templates/{template_id}"): [
        {"name": "t", "exercises": [{"exercise_id": "{exercise_id}", "target_sets": 3}]}
    ],
    ("POST", "/v1/training/programs"): [{"name": "p", "days": [{"template_id": "{template_id}"}]}],
    ("PATCH", "/v1/training/programs/{program_id}"): [{"days": [{"template_id": "{template_id}"}]}],
    ("POST", "/v1/training/sessions"): [
        {
            "started_at": "2026-12-02T18:00:00Z",
            "sets": [{"exercise_id": "{exercise_id}", "reps": 5, "weight_kg": 60}],
        },
        {"started_at": "2026-12-02T18:00:00Z", "template_id": "{template_id}"},
        {"started_at": "2026-12-02T18:00:00Z", "program_day_id": "{program_day_id}"},
    ],  # fmt: skip
    ("PUT", "/v1/training/sessions/{session_id}"): [
        {
            "started_at": "2026-12-02T18:00:00Z",
            "sets": [{"exercise_id": "{exercise_id}", "reps": 5, "weight_kg": 60}],
        }
    ],  # fmt: skip
    ("POST", "/v1/schedule/events"): [
        {"starts_at": LATER, "duration_min": 30, "template_id": "{template_id}"},
        {"starts_at": EARLIER, "duration_min": 30, "program_day_id": "{program_day_id}"},
    ],
}
# `*_id` fields that name something outside the API, not another record.
NOT_REFERENCES = {"external_id": "the id of a food or reading in an outside source"}
PLACEHOLDER = re.compile(r"\{(\w+)\}")


def body_references(app):
    """(method, path) -> the `*_id` fields any of its request bodies may carry."""
    spec = app.openapi()
    schemas = spec["components"]["schemas"]

    def fields(schema, seen=frozenset()):
        if "$ref" in schema:
            name = schema["$ref"].rsplit("/", 1)[-1]
            return set() if name in seen else fields(schemas[name], seen | {name})
        found = set()
        for key, value in schema.get("properties", {}).items():
            if key.endswith("_id") and key not in NOT_REFERENCES:
                found.add(key)
            found |= fields(value, seen)
        for key in ("items", "additionalProperties"):
            if isinstance(schema.get(key), dict):
                found |= fields(schema[key], seen)
        for key in ("anyOf", "allOf", "oneOf"):
            for part in schema.get(key, []):
                found |= fields(part, seen)
        return found

    refs = {}
    for path, operations in spec["paths"].items():
        for method, operation in operations.items():
            content = operation.get("requestBody", {}).get("content", {})
            found = set().union(*(fields(c["schema"]) for c in content.values()))
            if found:
                refs[method.upper(), path] = found
    return refs


def placed(body, values: dict[str, str]):
    """The body with each {placeholder} replaced from `values`."""
    text = json.dumps(body)
    for name in set(PLACEHOLDER.findall(text)):
        text = text.replace('"{' + name + '}"', json.dumps(values[name]))
    return json.loads(text)


class _StoppedClock(datetime):
    """`datetime` whose now() never moves. The assistant's context reports the time
    to the minute; a run that crossed a minute would differ before and after."""

    at = datetime.now(UTC).replace(second=0, microsecond=0)

    @classmethod
    def now(cls, tz=None):
        # Naive now() is local wall time, as with the real one.
        return cls.at.astimezone(tz) if tz is not None else cls.at.astimezone().replace(tzinfo=None)


def test_one_person_never_points_at_anothers_records(app, client, model, monkeypatch):
    """A record of one's own that names someone else's food, recipe, exercise,
    template or program day is refused: it would show their record's name and
    numbers inside one's own meal, plan or session."""
    monkeypatch.setattr("fitness.agent.context.datetime", _StoppedClock)
    alice, _ = seed(client, model)
    dave = TestClient(app, headers={"x-test-user": "dave"})
    own, _ = seed(dave, model, who="dave", mark="dave-own-c41e")

    found = body_references(app)
    covered = {
        route: {name for body in bodies for name in PLACEHOLDER.findall(json.dumps(body))}
        for route, bodies in REFS.items()
    }
    missing = {r: f - covered.get(r, set()) for r, f in found.items() if f - covered.get(r, set())}
    assert not missing, f"bodies that can name another record: add them to REFS: {missing}"
    assert set(REFS) <= set(found), "REFS lists a route that names no record"

    mine = [p for m, p, params in api_routes(app) if m == "GET" and not params]
    before = {p: client.get(p, params=QUERY.get(p, {})).content for p in mine}

    accepted, shown = {}, {}
    for (method, path), bodies in REFS.items():
        url = fill(path, set(re.findall(r"{(\w+)}", path)), own)
        for body in bodies:
            for name in set(PLACEHOLDER.findall(json.dumps(body))):
                # Only this one reference is Alice's; everything else is Dave's own.
                theirs = placed(body, {**own, name: alice[name]})
                answer = dave.request(method, url, json=theirs)
                if answer.status_code not in (404, 422):
                    accepted[method, path, name] = answer.status_code
                if MARK in answer.text:
                    shown[method, path, name] = answer.text[:300]
                # The same body naming Dave's own record is fine, so the refusal
                # above was for the reference and nothing else.
                ok = dave.request(method, url, json=placed(body, own))
                assert ok.status_code < 300, (method, path, name, ok.text)
    assert accepted == {}, "Dave's record was saved pointing at one of Alice's"
    assert shown == {}, "a refusal showed Dave something of Alice's"

    after = {p: client.get(p, params=QUERY.get(p, {})).content for p in mine}
    assert after == before, "a request of Dave's changed Alice's records"


# Every agent tool whose arguments name a record, with arguments as {placeholders},
# as for REFS. Tools run on the person's behalf, so each must refuse someone else's
# record exactly as the HTTP routes do. The test checks this covers every `*_id`
# argument of every tool.
TOOL_REFS = {
    "get_meal_plan": [{"plan_id": "{plan_id}"}],
    "activate_meal_plan": [{"plan_id": "{plan_id}"}],
    "log_planned_meal": [{"plan_id": "{plan_id}", "entry_id": "{entry_id}"}],
    "make_shopping_list": [{"plan_id": "{plan_id}"}],
    "save_recipe": [{"name": "r", "ingredients": [{"food_id": "{food_id}", "quantity_g": 50}]}],
    "log_meal": [{"items": [{"food_id": "{food_id}", "quantity_g": 100}]}],
    "update_goal": [{"goal_id": "{goal_id}", "title": "changed"}],
    "withdraw_proposal": [{"action_id": "{action_id}"}],
    "schedule_event": [
        {"starts_at": LATER, "duration_min": 30, "template_id": "{template_id}"},
        {"starts_at": EARLIER, "duration_min": 30, "program_day_id": "{program_day_id}"},
    ],
    "update_scheduled_event": [{"event_id": "{event_id}", "title": "changed"}],
    "get_exercise_progress": [{"exercise_id": "{exercise_id}"}],
    "get_workout_template": [{"template_id": "{template_id}"}],
    "create_workout_template": [
        {"name": "t", "exercises": [{"exercise_id": "{exercise_id}", "target_sets": 3}]}
    ],
    "create_training_program": [{"name": "p", "days": [{"template_id": "{template_id}"}]}],
    "update_training_program": [
        {"program_id": "{program_id}", "name": "changed"},
        {"program_id": "{program_id}", "days": [{"template_id": "{template_id}"}]},
    ],
    "log_workout": [
        {
            "started_at": "2026-12-02T18:00:00Z",
            "sets": [{"exercise_id": "{exercise_id}", "reps": 5, "weight_kg": 60}],
        },
        {"started_at": "2026-12-02T18:00:00Z", "template_id": "{template_id}"},
        {"started_at": "2026-12-02T18:00:00Z", "program_day_id": "{program_day_id}"},
    ],  # fmt: skip
}


def schema_references(schema) -> set[str]:
    """The `*_id` fields of a JSON schema, through $refs, lists and unions."""
    defs = schema.get("$defs", {})

    def fields(part, seen=frozenset()):
        if "$ref" in part:
            name = part["$ref"].rsplit("/", 1)[-1]
            return set() if name in seen else fields(defs[name], seen | {name})
        found = set()
        for key, value in part.get("properties", {}).items():
            if key.endswith("_id") and key not in NOT_REFERENCES:
                found.add(key)
            found |= fields(value, seen)
        for key in ("items", "additionalProperties"):
            if isinstance(part.get(key), dict):
                found |= fields(part[key], seen)
        for key in ("anyOf", "allOf", "oneOf"):
            for each in part.get(key, []):
                found |= fields(each, seen)
        return found

    return fields(schema)


def test_the_assistant_never_reaches_anothers_records(app, client, model):
    """Each tool's handler is what really runs, for a proposal's dry run and for its
    execution, so it is called directly here, as Dave, approved by him."""
    from pydantic import ValidationError
    from sqlalchemy import select

    import fitness.models  # noqa: F401  every table, for the snapshot
    from fitness.agent.tools import REGISTRY, ToolContext
    from fitness.errors import DomainError
    from fitness.identity.models import User
    from fitness.infrastructure.database.base import Base

    alice, _ = seed(client, model)
    dave = TestClient(app, headers={"x-test-user": "dave"})
    own, _ = seed(dave, model, who="dave", mark="dave-own-c41e")

    found = {
        name: refs
        for name, t in REGISTRY.items()
        if (refs := schema_references(t.args.model_json_schema()))
    }
    covered = {
        name: {p for args in calls for p in PLACEHOLDER.findall(json.dumps(args))}
        for name, calls in TOOL_REFS.items()
    }
    missing = {n: f - covered.get(n, set()) for n, f in found.items() if f - covered.get(n, set())}
    assert not missing, f"tools that take a record's id: add them to TOOL_REFS: {missing}"
    assert set(TOOL_REFS) <= set(found), "TOOL_REFS lists a tool that takes no id"

    def snapshot(db):
        """Every row of every table, as this session sees it."""
        return {
            t.name: sorted(map(repr, db.execute(select(t)).all()))
            for t in Base.metadata.sorted_tables
        }

    def call(db, ctx, name, arguments):
        """Run the tool and undo whatever it did: (what it returned, or why it refused)."""
        tool = REGISTRY[name]
        savepoint = db.begin_nested()
        try:
            return "ok", tool.handler(ctx, tool.args.model_validate(arguments))
        except (DomainError, ValidationError) as refusal:
            return "refused", str(refusal)
        finally:
            savepoint.rollback()

    reached, shown = {}, {}
    with get_sessionmaker()() as db:
        dave_id = db.scalar(select(User.id).where(User.subject == "dave"))
        ctx = ToolContext(
            db=db,
            user_id=dave_id,
            session_id=uuid.UUID(own["session_id_agent"]),
            user_approved=True,
        )
        before = snapshot(db)
        for name, calls in TOOL_REFS.items():
            for arguments in calls:
                for ref in set(PLACEHOLDER.findall(json.dumps(arguments))):
                    # Only this one id is Alice's; everything else is Dave's own.
                    outcome, said = call(db, ctx, name, placed(arguments, {**own, ref: alice[ref]}))
                    if outcome != "refused":
                        reached[name, ref] = str(said)[:200]
                    if MARK in json.dumps(said, default=str):
                        shown[name, ref] = str(said)[:300]
                    # With Dave's own record the same call works, so the refusal was
                    # for the reference and nothing else.
                    outcome, said = call(db, ctx, name, placed(arguments, own))
                    assert outcome == "ok", (name, ref, said)
        # Nothing here is ever committed, so other connections could not tell whether
        # the savepoints rolled back; this session can: every call, refused or not,
        # must have left no trace.
        assert snapshot(db) == before, "a tool call was not rolled back"
        db.rollback()
    assert reached == {}, "Dave's assistant used one of Alice's records"
    assert shown == {}, "a tool showed Dave something of Alice's"
