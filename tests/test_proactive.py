from datetime import UTC, date, datetime, time, timedelta

import pytest

from fitness.identity.models import User
from fitness.infrastructure.database.session import get_sessionmaker
from fitness.integrations.inference.fake import FakeInferenceProvider
from fitness.integrations.inference.provider import AssistantTurn, ToolCall
from fitness.integrations.inference.registry import get_inference_provider
from fitness.proactive import service

NOTES, P, N, T = "/v1/notifications", "/v1/proactive", "/v1/nutrition", "/v1/training"


@pytest.fixture
def today(client):
    return date.fromisoformat(client.get("/v1/dashboard").json()["date"])


def at(day: date, hour: int, minute: int = 0) -> datetime:
    """A moment on the user's calendar (their timezone in tests is UTC)."""
    return datetime.combine(day, time(hour, minute), UTC)


def run(now: datetime, inference=None, subject="alice") -> list[tuple[str, str]]:
    with get_sessionmaker()() as db:
        user_id = db.query(User.id).filter(User.subject == subject).scalar()
        created = service.run_user(db, user_id, inference, now)
        db.commit()
        return [(n.kind, n.title) for n in created]


def kinds(created):
    return [k for k, _ in created]


def inbox(client, **params):
    return client.get(NOTES, params=params).json()


def schedule(client, start: datetime, title="Push Day", kind="workout", subject="alice"):
    """Written straight to the table: the API rightly refuses to plan in the past, and
    these tests need plans at fixed times of the current day."""
    from fitness.scheduling.models import ScheduledEvent

    client.get("/v1/profile")  # make sure the user exists
    with get_sessionmaker()() as db:
        user_id = db.query(User.id).filter(User.subject == subject).scalar()
        event = ScheduledEvent(user_id=user_id, kind=kind, title=title, starts_at=start,
                               ends_at=start + timedelta(hours=1), local_date=start.date())  # fmt: skip
        db.add(event)
        db.commit()
        return {"id": str(event.id)}


def only(client, *enabled):
    """Leave just these kinds on, so a test reads one check at a time."""
    from fitness.proactive.schemas import KINDS

    off = [k for k in KINDS if k not in enabled]
    assert client.put(f"{P}/settings", json={"disabled_kinds": off}).status_code == 200


def test_timezone_assumption(client):
    assert client.get("/v1/profile").json()["timezone"] == "UTC"


# --- the inbox ------------------------------------------------------------------------


def test_a_quiet_account_gets_no_notices(client, today):
    assert run(at(today, 7, 30)) == []
    assert inbox(client) == [] and client.get("/v1/dashboard").json()["unread_notifications"] == 0


def test_morning_briefing_says_what_is_known_once(client, today):
    only(client, "morning_briefing")
    schedule(client, at(today, 18))
    client.put(
        f"/v1/recovery/checkins/{today}", json={"soreness": 5, "energy": 1, "sleep_hours": 4}
    )
    assert run(at(today, 6, 59)) == []  # not before the chosen time
    assert kinds(run(at(today, 7, 5))) == ["morning_briefing"]
    assert run(at(today, 7, 10)) == [] and run(at(today, 9)) == []  # once a day
    note = inbox(client)[0]
    assert "rest suggested" in note["body"] and "you rated soreness 5 of 5" in note["body"]
    assert "18:00 Push Day" in note["body"] and "going easier or moving it" in note["body"]
    assert note["data"] == {"date": today.isoformat(), "readiness": "rest_suggested"}
    assert client.get("/v1/dashboard").json()["unread_notifications"] == 1


def test_no_briefing_in_the_evening(client, today):
    only(client, "morning_briefing")
    schedule(client, at(today, 22))
    assert run(at(today, 20)) == []


def test_reading_and_deleting(client, bob, today):
    only(client, "morning_briefing")
    schedule(client, at(today, 18))
    run(at(today, 8))
    note = inbox(client)[0]
    assert bob.get(NOTES).json() == []
    assert bob.post(f"{NOTES}/{note['id']}/read").status_code == 404
    assert client.post(f"{NOTES}/{note['id']}/read").json()["read_at"] is not None
    assert inbox(client, unread=True) == []
    assert client.post(f"{NOTES}/read-all").json() == {"marked_read": 0}
    assert client.delete(f"{NOTES}/{note['id']}").status_code == 204
    assert inbox(client) == [] and run(at(today, 8, 30)) == []


# --- reminders and missed workouts ----------------------------------------------------


def test_workout_reminder_within_the_lead_time(client, today):
    only(client, "workout_reminder")
    event = schedule(client, at(today, 18))
    schedule(client, at(today, 18, 0) + timedelta(days=3), "Meal prep", kind="meal_prep")
    assert run(at(today, 16, 30)) == []  # 90 minutes out
    assert run(at(today, 17, 15)) == [("workout_reminder", "Push Day at 18:00")]
    assert run(at(today, 17, 30)) == []  # once
    assert inbox(client)[0]["body"] == "Starts in 45 minutes."
    # Moved: reminded again for the new time.
    from fitness.scheduling.models import ScheduledEvent

    with get_sessionmaker()() as db:
        moved = db.get(ScheduledEvent, event["id"])
        moved.starts_at, moved.ends_at = at(today, 20), at(today, 21)
        db.commit()
    assert run(at(today, 19, 30)) == [("workout_reminder", "Push Day at 20:00")]
    # A wider lead time is the user's choice.
    client.put(f"{P}/settings", json={"reminder_minutes": 5})
    assert client.put(f"{P}/settings", json={"reminder_minutes": 5}).status_code == 422


def test_missed_workout_is_noticed_but_nothing_is_recorded(client, today):
    only(client, "missed_workout")
    event = schedule(client, at(today, 9))
    assert run(at(today, 11)) == []  # ended an hour ago: still time to log it
    assert kinds(run(at(today, 12, 5))) == ["missed_workout"]
    assert run(at(today, 15)) == []
    assert client.get(f"{T}/sessions").json() == []
    assert client.get(f"/v1/schedule/events/{event['id']}").json()["status"] == "planned"


def test_a_logged_workout_is_not_missed(client, today):
    only(client, "missed_workout")
    schedule(client, at(today, 9))
    ex = client.post(f"{T}/exercises", json={"name": "Bench", "modality": "strength"}).json()["id"]
    client.post(f"{T}/sessions", json={"started_at": at(today, 9).isoformat(),
                                       "sets": [{"exercise_id": ex, "reps": 5, "weight_kg": 60}]})  # fmt: skip
    assert run(at(today, 14)) == []


# --- nudges ---------------------------------------------------------------------------


def weigh(client, day, value=80):
    client.post("/v1/observations", json={"kind": "body_weight", "value": value,
                                          "observed_at": at(day, 7).isoformat()})  # fmt: skip


def test_weigh_in_nudge_only_for_people_who_weigh_in(client, today):
    only(client, "weigh_in_nudge")
    assert run(at(today, 12)) == []  # never weighed: not nagged about it
    weigh(client, today - timedelta(days=6))
    assert run(at(today, 12)) == []
    assert kinds(run(at(today + timedelta(days=1), 12))) == ["weigh_in_nudge"]
    assert "7 days ago" in inbox(client)[0]["body"]
    # At most once a week.
    monday = today + timedelta(days=7 - today.weekday())
    assert len([d for d in range(1, 15) if run(at(today + timedelta(days=d), 12))]) <= 2
    assert run(at(monday + timedelta(days=14), 12)) != []


def test_logging_gap_needs_a_target_and_gives_up_eventually(client, today):
    only(client, "logging_gap")
    meal = {"occurred_at": at(today, 12).isoformat(), "items": [{"name": "x", "kcal": 500}]}
    client.post(f"{N}/meals", json=meal)
    assert run(at(today + timedelta(days=4), 12)) == []  # no target: not tracking against one
    client.put(f"{N}/targets", json={"kcal": 2000})
    assert run(at(today + timedelta(days=2), 12)) == []  # one empty day is not a gap
    assert kinds(run(at(today + timedelta(days=3), 12))) == ["logging_gap"]
    assert (
        "2 days" in inbox(client)[0]["body"] and "unknown, not as zero" in inbox(client)[0]["body"]
    )
    assert run(at(today + timedelta(days=30), 12)) == []  # stopped using it: left alone


def test_expiring_proposals_and_ending_meal_plans(client, app, today):
    only(client, "actions_expiring", "meal_plan_ending")
    fake = FakeInferenceProvider([
        AssistantTurn(content=None, tool_calls=[ToolCall("x", "set_nutrition_target", {"kcal": 2100})]),
        AssistantTurn(content="Proposed."),
    ])  # fmt: skip
    app.dependency_overrides[get_inference_provider] = lambda: fake
    sid = client.post("/v1/agent/sessions", json={"workflow": "coach"}).json()["id"]
    client.post(f"/v1/agent/sessions/{sid}/runs", json={"message": "set 2100"})
    action = client.get("/v1/actions", params={"status": "proposed"}).json()[0]
    now = datetime.now(UTC)
    assert run(now) == []  # a week left
    created = run(now + timedelta(days=6, hours=2))
    assert kinds(created) == ["actions_expiring"]
    assert inbox(client)[0]["data"] == {"action_id": action["id"]}

    recipe = client.post("/v1/recipes", json={"name": "Oats", "ingredients": [
        {"name": "Oats", "quantity_g": 80, "kcal": 300}]}).json()  # fmt: skip
    entries = [{"date": (today + timedelta(days=d)).isoformat(), "slot": "breakfast",
                "recipe_id": recipe["id"]} for d in range(3)]  # fmt: skip
    plan = client.post("/v1/meal-plans", json={"entries": entries}).json()
    assert "meal_plan_ending" not in kinds(run(at(today, 12)))  # two days left
    created = run(at(today + timedelta(days=1), 12))
    assert ("meal_plan_ending", "Your meal plan ends tomorrow") in created
    assert run(at(today + timedelta(days=2), 12)) == []  # one notice per plan
    assert plan["status"] == "active"


# --- weekly review --------------------------------------------------------------------


def a_logged_week(client, today):
    monday = today - timedelta(days=today.weekday() + 7)
    client.put(f"{N}/targets", json={"effective_from": str(monday - timedelta(days=30)), "kcal": 2000,
                                     "protein_g": 150})  # fmt: skip
    for i in range(5):
        client.post(f"{N}/meals", json={"occurred_at": at(monday + timedelta(days=i), 12).isoformat(),
                                        "items": [{"name": "food", "kcal": 2050, "protein_g": 100}]})  # fmt: skip
    return monday


def test_weekly_review_arrives_on_monday_with_the_models_words(client, today):
    only(client, "weekly_review")
    last_monday = a_logged_week(client, today)
    this_monday = last_monday + timedelta(days=7)
    fake = FakeInferenceProvider(
        [AssistantTurn(content="Calories were on target at 2050.", model="m")]
    )
    assert run(at(this_monday, 6), fake) == []  # before the morning time
    created = run(at(this_monday, 7, 30), fake)
    assert created == [("weekly_review", f"Your week of {last_monday:%d %B}")]
    note = inbox(client)[0]
    assert note["body"] == "Calories were on target at 2050." and note["data"]["written_by_model"]
    review = client.get(f"/v1/coaching/reviews/{note['data']['review_id']}").json()
    assert review["week_start"] == last_monday.isoformat() and review["complete"] is True
    # Later runs neither repeat the notice nor call the model again.
    assert run(at(this_monday, 12), fake) == [] and len(fake.calls) == 1


def test_weekly_review_without_a_model_lists_the_findings(client, today):
    only(client, "weekly_review")
    this_monday = a_logged_week(client, today) + timedelta(days=7)
    assert kinds(run(at(this_monday + timedelta(days=1), 9))) == [
        "weekly_review"
    ]  # app was off Monday
    body = inbox(client)[0]["body"]
    assert "+ calories averaged 2050 a day, 102% of target" in body
    assert "! protein averaged 100 g a day, 67% of the 150 g target" in body
    assert inbox(client)[0]["data"]["written_by_model"] is False


def test_no_weekly_review_for_an_empty_week_or_too_late(client, today):
    only(client, "weekly_review")
    monday = today - timedelta(days=today.weekday())
    assert run(at(monday, 8)) == []  # nothing was recorded last week
    a_logged_week(client, today)
    assert run(at(monday + timedelta(days=4), 8)) == []  # Friday: the moment has passed
    off = client.get(f"{P}/settings").json()["disabled_kinds"]
    client.put(f"{P}/settings", json={"weekly_review_narrative": False, "disabled_kinds": off})
    fake = FakeInferenceProvider([AssistantTurn(content="should not be asked")])
    assert kinds(run(at(monday, 8), fake)) == ["weekly_review"] and fake.calls == []


# --- settings and running -------------------------------------------------------------


def test_settings_switch_everything_or_single_kinds_off(client, bob, today):
    assert client.get(f"{P}/settings").json()["enabled"] is True
    schedule(client, at(today, 18))
    client.put(f"{P}/settings", json={"enabled": False})
    assert run(at(today, 17, 30)) == []
    client.put(
        f"{P}/settings", json={"disabled_kinds": ["workout_reminder"], "morning_time": "05:30"}
    )
    assert kinds(run(at(today, 5, 45))) == ["morning_briefing"]
    assert run(at(today, 17, 30)) == []
    assert client.put(f"{P}/settings", json={"disabled_kinds": ["nonsense"]}).status_code == 422
    assert bob.get(f"{P}/settings").json()["disabled_kinds"] == []  # settings are per person


def test_running_now_and_for_everyone(client, bob, today):
    weigh(client, today - timedelta(days=10))
    bob.post("/v1/observations", json={"kind": "body_weight", "value": 70,
                                       "observed_at": at(today - timedelta(days=9), 7).isoformat()})  # fmt: skip
    r = client.post(f"{P}/run")
    assert r.status_code == 200 and "weigh_in_nudge" in [n["kind"] for n in r.json()["created"]]
    assert client.post(f"{P}/run").json() == {"created": []}  # nothing twice
    with get_sessionmaker()() as db:
        assert service.run_all(db) >= 1  # bob's, and nothing new for alice
    assert [n["kind"] for n in bob.get(NOTES).json()].count("weigh_in_nudge") == 1
    assert [n["kind"] for n in inbox(client)].count("weigh_in_nudge") == 1


def test_everyones_checks_ask_for_that_persons_own_model(client, bob):
    """Behind R2P each person's model calls are theirs (R2P ADR 0016), so the run asks
    for a provider per person, never one for everybody."""
    client.get("/v1/profile")
    bob.get("/v1/profile")
    asked = []
    with get_sessionmaker()() as db:
        service.run_all(db, lambda user: asked.append(user.subject))
    assert sorted(asked) == ["alice", "bob"]


def test_one_failing_check_does_not_lose_the_others(client, today, monkeypatch):
    from fitness.proactive import checks

    def boom(ctx):
        raise RuntimeError("broken check")

    monkeypatch.setitem(checks.CHECKS, "morning_briefing", boom)
    schedule(client, at(today, 18))
    assert kinds(run(at(today, 17, 30))) == ["workout_reminder"]
