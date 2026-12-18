"""Two people, every route: nothing of one may reach the other.

Each area's own tests check its privacy case by case. This sweeps the whole API, so a
route added later is covered too, or the sweep fails until it is:

- Alice records something in every area. Her ids fill every path parameter.
- Bob tries every route on each of her ids: each one must answer 404.
- Bob reads every route that lists or sums things: none may show her ids or text.
- Alice's records read the same afterwards: none of Bob's writes landed.
"""

import json
import re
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


def seed(client, model) -> tuple[dict[str, str], dict[tuple[str, str], dict]]:
    """Alice's records in every area: (her id for each path parameter, the bodies
    she used, by route, for Bob to send back)."""
    ids: dict[str, str] = {}
    bodies: dict[tuple[str, str], dict] = {}

    client.patch("/v1/profile", json={"timezone": "UTC"})
    ids["pref_id"] = created(
        client.post("/v1/profile/preferences", json={"kind": "food_dislike", "value": MARK})
    )["id"]
    ids["observation_id"] = created(
        client.post("/v1/observations", json={"kind": "body_weight", "value": 81, "note": MARK})
    )["id"]
    ids["goal_id"] = created(
        client.post("/v1/goals", json={"category": "strength", "title": MARK})
    )["id"]

    food = {"name": MARK, "kcal": 165, "protein_g": 31, "carbs_g": 0, "fat_g": 3.6}
    ids["food_id"] = created(client.post("/v1/nutrition/foods", json=food))["id"]
    meal = {"name": MARK, "items": [{"food_id": ids["food_id"], "quantity_g": 200}]}
    ids["meal_id"] = created(client.post("/v1/nutrition/meals", json=meal))["id"]
    bodies["PUT", "/v1/nutrition/meals/{meal_id}"] = meal
    client.put("/v1/nutrition/targets", json={"kcal": 2345})

    recipe = {
        "name": MARK,
        "servings": 2,
        "ingredients": [{"food_id": ids["food_id"], "quantity_g": 400}],
    }
    ids["recipe_id"] = created(client.post("/v1/recipes", json=recipe))["id"]
    bodies["PUT", "/v1/recipes/{recipe_id}"] = recipe
    entry = {"date": SOON.date().isoformat(), "slot": "dinner", "recipe_id": ids["recipe_id"]}
    plan = created(client.post("/v1/meal-plans", json={"name": MARK, "entries": [entry]}))
    ids["plan_id"] = plan["id"]
    ids["entry_id"] = plan["days"][0]["entries"][0]["id"]
    bodies["POST", "/v1/meal-plans/{plan_id}/entries"] = entry
    shopping = created(client.post(f"/v1/meal-plans/{ids['plan_id']}/shopping-list"))
    ids["list_id"] = shopping["id"]
    item = {"name": MARK, "quantity_g": 100}
    ids["item_id"] = created(client.post(f"/v1/shopping-lists/{ids['list_id']}/items", json=item))[
        "items"
    ][-1]["id"]
    bodies["POST", "/v1/shopping-lists/{list_id}/items"] = item
    bodies["PATCH", "/v1/shopping-lists/{list_id}/items/{item_id}"] = {"checked": True}

    ex = {"name": MARK, "modality": "strength", "muscle_groups": ["chest"]}
    ids["exercise_id"] = created(client.post("/v1/training/exercises", json=ex))["id"]
    template = {
        "name": MARK,
        "exercises": [{"exercise_id": ids["exercise_id"], "target_sets": 3}],
    }
    ids["template_id"] = created(client.post("/v1/training/templates", json=template))["id"]
    bodies["PUT", "/v1/training/templates/{template_id}"] = template
    program = {"name": MARK, "days": [{"template_id": ids["template_id"]}, {"label": "Rest"}]}
    ids["program_id"] = created(client.post("/v1/training/programs", json=program))["id"]
    session = {
        "started_at": "2026-12-01T18:00:00Z",
        "notes": MARK,
        "sets": [{"exercise_id": ids["exercise_id"], "reps": 5, "weight_kg": 100}],
    }
    ids["session_id"] = created(client.post("/v1/training/sessions", json=session))["id"]
    bodies["PUT", "/v1/training/sessions/{session_id}"] = session

    event = {"title": MARK, "starts_at": SOON.isoformat(), "notes": MARK}
    ids["event_id"] = created(client.post("/v1/schedule/events", json=event))["id"]
    created(client.put("/v1/recovery/checkins/2026-12-01", json={"note": MARK, "energy": 3}), 200)
    ids["review_id"] = created(client.post("/v1/coaching/reviews"))["id"]

    with get_sessionmaker()() as db:
        from fitness.identity.models import User

        alice = db.query(User.id).filter(User.subject == "alice").scalar()
        note = Notification(
            user_id=alice,
            kind="morning_briefing",
            dedupe_key=MARK,
            title=MARK,
            body=MARK,
            created_at=datetime.now(UTC),
        )
        db.add(note)
        db.commit()
        ids["notification_id"] = str(note.id)

    report = {"items": [{"name": MARK, "quantity_g": 100, "kcal": 200, "search_term": "x"}]}
    model(turn("report_meal", report))
    draft = created(
        client.post(
            "/v1/nutrition/meal-drafts",
            data={"text": MARK},
            files=[("images", ("a.jpg", photo(), "image/jpeg"))],
        )
    )
    ids["draft_id"], ids["image_id"] = draft["id"], draft["images"][0]["id"]
    model(
        turn("log_meal", {"items": [{"name": MARK, "kcal": 300, "protein_g": 10}]}),
        AssistantTurn(content="proposed", model="fake"),
    )
    ids["session_id_agent"] = created(
        client.post("/v1/agent/sessions", json={"workflow": "coach"})
    )["id"]
    run = created(
        client.post(f"/v1/agent/sessions/{ids['session_id_agent']}/runs", json={"message": MARK}),
        200,
    )
    assert run["actions"], run
    ids["action_id"] = run["actions"][0]["id"]
    bodies["POST", "/v1/agent/sessions/{session_id}/runs"] = {"message": MARK}
    bodies["POST", "/v1/agent/sessions/{session_id}/runs/stream"] = {"message": MARK}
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
