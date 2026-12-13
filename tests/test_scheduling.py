from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import update

from fitness.errors import ProviderUnavailableError
from fitness.infrastructure.database.session import get_sessionmaker
from fitness.integrations.calendar.fake import FakeCalendarProvider
from fitness.integrations.calendar.ics import IcsCalendarProvider
from fitness.integrations.calendar.provider import ExternalEvent
from fitness.integrations.calendar.registry import get_calendar_provider
from fitness.integrations.inference.fake import FakeInferenceProvider
from fitness.integrations.inference.provider import AssistantTurn, ToolCall
from fitness.integrations.inference.registry import get_inference_provider
from fitness.scheduling.models import ScheduledEvent

S = "/v1/schedule"
T = "/v1/training"
DAY = (datetime.now(UTC) + timedelta(days=3)).date()  # a day safely in the future


def at(hour, minute=0, day=DAY):
    return datetime(day.year, day.month, day.day, hour, minute, tzinfo=UTC)


def iso(hour, minute=0, day=DAY):
    return at(hour, minute, day).isoformat()


def plan(client, hour=18, expect=201, **extra):
    r = client.post(f"{S}/events", json={"starts_at": iso(hour), **extra})
    assert r.status_code == expect, r.text
    return r.json()


def busy(title, start_hour, end_hour, **kwargs):
    return ExternalEvent(title, at(start_hour), at(end_hour), **kwargs)


@pytest.fixture
def other_calendar(app):
    def install(events):
        app.dependency_overrides[get_calendar_provider] = lambda: FakeCalendarProvider(events)

    return install


def template(client, name="Push Day"):
    ex = client.post(
        f"{T}/exercises", json={"name": f"{name} press", "modality": "strength"}
    ).json()
    body = {"name": name, "exercises": [{"exercise_id": ex["id"], "target_sets": 3}]}
    return client.post(f"{T}/templates", json=body).json(), ex


# --- events ---------------------------------------------------------------------------


def test_planning_a_workout(client):
    push, _ = template(client)
    event = plan(client, template_id=push["id"], duration_min=75)
    assert (event["title"], event["kind"], event["status"]) == ("Push Day", "workout", "planned")
    assert event["ends_at"] == iso(19, 15).replace("+00:00", "Z")
    assert event["local_date"] == DAY.isoformat() and not event["missed"]
    assert event["created_by"] == "user" and event["session_id"] is None

    weigh_in = plan(client, 7, kind="measurement", duration_min=5)
    assert weigh_in["title"] == "Weigh-in"
    listed = client.get(f"{S}/events?start={DAY}&end={DAY}").json()
    assert [e["title"] for e in listed] == ["Weigh-in", "Push Day"]  # in time order
    assert client.get("/v1/dashboard").json()["schedule_today"] == []  # that is not today


def test_invalid_plans_are_refused(client):
    push, _ = template(client)
    past = (datetime.now(UTC) - timedelta(hours=3)).isoformat()
    r = client.post(f"{S}/events", json={"starts_at": past})
    assert r.status_code == 400 and "log what happened" in r.json()["error"]["message"]
    assert plan(client, kind="meal_prep", template_id=push["id"], expect=400)
    pull, _ = template(client, "Pull Day")
    program = client.post(
        f"{T}/programs", json={"name": "P", "days": [{"template_id": push["id"]}]}
    ).json()
    slot = program["days"][0]["id"]
    assert plan(client, 9, program_day_id=slot, template_id=pull["id"], expect=400)  # disagree
    agreed = plan(
        client, 9, program_day_id=slot, template_id=push["id"]
    )  # redundant but consistent
    assert (agreed["title"], agreed["program_day_id"]) == ("Push Day", slot)
    assert client.post(f"{S}/events", json={"starts_at": "2030-01-01T10:00:00"}).status_code == 422
    missing = "00000000-0000-0000-0000-000000000000"
    assert plan(client, template_id=missing, expect=404)


def test_overlapping_plans_are_refused_unless_the_user_insists(client):
    plan(client, 18, title="Legs")
    r = client.post(f"{S}/events", json={"starts_at": iso(18, 30), "title": "Run"})
    assert r.status_code == 409
    assert (
        "'Legs'" in r.json()["error"]["message"] and "18:00–19:00" in r.json()["error"]["message"]
    )
    plan(client, 19, title="Stretch")  # starting when another ends is not a conflict
    forced = client.post(f"{S}/events?allow_conflicts=true", json={"starts_at": iso(18, 30)})
    assert forced.status_code == 201


def test_moving_cancelling_and_deleting(client):
    legs = plan(client, 18, title="Legs")
    run = plan(client, 20, title="Run")
    clash = client.patch(f"{S}/events/{run['id']}", json={"starts_at": iso(18, 15)})
    assert clash.status_code == 409
    same = client.patch(f"{S}/events/{legs['id']}", json={"duration_min": 90})  # not itself
    assert same.status_code == 200 and same.json()["ends_at"].endswith("19:30:00Z")

    cancelled = client.patch(f"{S}/events/{legs['id']}", json={"status": "cancelled"}).json()
    assert cancelled["status"] == "cancelled"
    assert (
        client.patch(f"{S}/events/{run['id']}", json={"starts_at": iso(18, 15)}).status_code == 200
    )
    assert client.patch(f"{S}/events/{legs['id']}", json={"starts_at": iso(9)}).status_code == 409
    assert client.delete(f"{S}/events/{legs['id']}").status_code == 204
    assert client.get(f"{S}/events/{legs['id']}").status_code == 404


def test_events_are_private(client, bob):
    event = plan(client)
    assert bob.get(f"{S}/events?start={DAY}&end={DAY}").json() == []
    assert bob.get(f"/v1/calendar?start={DAY}&end={DAY}").json()["entries"] == []
    for r in (
        bob.get(f"{S}/events/{event['id']}"),
        bob.patch(f"{S}/events/{event['id']}", json={"title": "mine"}),
        bob.delete(f"{S}/events/{event['id']}"),
    ):
        assert r.status_code == 404
    assert bob.post(f"{S}/events", json={"starts_at": iso(18)}).status_code == 201  # no clash


# --- the user's other calendar --------------------------------------------------------


def test_commitments_on_the_other_calendar_block_scheduling(client, other_calendar):
    other_calendar([
        busy("Dentist", 17, 18),
        ExternalEvent("Mum's birthday", at(0), at(0) + timedelta(days=1), all_day=True, blocking=False),
        busy("Focus time", 12, 13, blocking=False),
    ])  # fmt: skip
    r = client.post(f"{S}/events", json={"starts_at": iso(17, 30)})
    assert r.status_code == 409
    assert (
        "'Dentist'" in r.json()["error"]["message"]
        and "your calendar" in r.json()["error"]["message"]
    )
    plan(client, 12)  # a "free" event and an all-day event do not block
    plan(client, 18)

    view = client.get(f"/v1/calendar?start={DAY}&end={DAY}").json()
    assert view["external_calendar"] == {"configured": True, "available": True, "error": None}
    assert [(e["type"], e["title"], e["blocking"]) for e in view["entries"]] == [
        ("external", "Mum's birthday", False),
        ("scheduled", "Workout", True),
        ("external", "Focus time", False),
        ("external", "Dentist", True),
        ("scheduled", "Workout", True),
    ]


def test_a_broken_calendar_feed_does_not_break_scheduling(client, other_calendar):
    other_calendar(ProviderUnavailableError("the calendar feed could not be read (ConnectError)"))
    plan(client, 18)  # cannot be checked, so it is not refused
    view = client.get(f"/v1/calendar?start={DAY}&end={DAY}").json()
    assert view["external_calendar"]["available"] is False
    assert "could not be read" in view["external_calendar"]["error"]
    assert len(view["entries"]) == 1
    slots = client.get(f"{S}/free-slots?start={DAY}&end={DAY}").json()
    assert slots["external_calendar_checked"] is False and slots["slots"]

    none = client.get(f"/v1/calendar?start={DAY}&end={DAY}")  # and with none configured
    assert none.status_code == 200


def test_free_slots_are_the_gaps(client, other_calendar):
    other_calendar([busy("Standup", 9, 10), busy("Holiday", 0, 23, blocking=False)])
    plan(client, 12, title="Lunch run")
    q = f"start={DAY}&end={DAY}&duration_min=60&earliest=08:00&latest=14:00"
    found = client.get(f"{S}/free-slots?{q}").json()
    assert found["external_calendar_checked"] is True
    assert [(s["starts_at"][11:16], s["ends_at"][11:16], s["minutes"]) for s in found["slots"]] == [
        ("08:00", "09:00", 60),
        ("10:00", "12:00", 120),
        ("13:00", "14:00", 60),
    ]
    longer = client.get(f"{S}/free-slots?{q.replace('=60', '=90')}").json()
    assert [s["starts_at"][11:16] for s in longer["slots"]] == ["10:00"]
    assert client.get(f"{S}/free-slots?{q.replace('14:00', '07:00')}").status_code == 400


def test_free_slots_use_the_users_timezone_and_never_the_past(client):
    client.patch("/v1/profile", json={"timezone": "America/New_York"})
    q = f"start={DAY}&end={DAY}&earliest=06:00&latest=08:00"
    slot = client.get(f"{S}/free-slots?{q}").json()["slots"][0]
    # Slots are given on the user's clock, with the offset, so they can be read as is.
    assert slot["starts_at"][11:16] == "06:00" and slot["starts_at"][-6:] in ("-05:00", "-04:00")

    today = datetime.now(UTC).date()
    for slot in client.get(
        f"{S}/free-slots?start={today}&end={today}&earliest=00:00&latest=23:59"
    ).json()["slots"]:
        assert datetime.fromisoformat(slot["starts_at"]) > datetime.now(UTC)


def test_ics_feed_is_read_with_recurrence_and_free_events(tmp_path):
    monday = DAY - timedelta(days=DAY.weekday()) + timedelta(days=7)
    stamp = monday.strftime("%Y%m%d")
    feed = tmp_path / "cal.ics"
    feed.write_text(
        "BEGIN:VCALENDAR\nVERSION:2.0\nPRODID:-//test//EN\n"
        f"BEGIN:VEVENT\nUID:1\nSUMMARY:Standup\nDTSTART:{stamp}T090000Z\nDTEND:{stamp}T093000Z\n"
        "RRULE:FREQ=DAILY;COUNT=3\nEND:VEVENT\n"
        f"BEGIN:VEVENT\nUID:2\nSUMMARY:Birthday\nDTSTART;VALUE=DATE:{stamp}\nEND:VEVENT\n"
        f"BEGIN:VEVENT\nUID:3\nSUMMARY:Maybe\nDTSTART:{stamp}T120000Z\nDTEND:{stamp}T130000Z\n"
        "TRANSP:TRANSPARENT\nEND:VEVENT\n"
        f"BEGIN:VEVENT\nUID:4\nSUMMARY:Called off\nDTSTART:{stamp}T140000Z\nDTEND:{stamp}T150000Z\n"
        "STATUS:CANCELLED\nEND:VEVENT\n"
        f"BEGIN:VEVENT\nUID:5\nSUMMARY:Local time\nDTSTART:{stamp}T160000\nDTEND:{stamp}T170000\nEND:VEVENT\n"
        "END:VCALENDAR\n"
    )
    from zoneinfo import ZoneInfo

    start = datetime(monday.year, monday.month, monday.day, tzinfo=UTC)
    events = IcsCalendarProvider(str(feed)).events(
        start, start + timedelta(days=7), ZoneInfo("America/New_York")
    )
    assert [(e.title, e.blocking, e.all_day) for e in events] == [
        ("Birthday", False, True),
        ("Standup", True, False),
        ("Maybe", False, False),
        ("Local time", True, False),
        ("Standup", True, False),
        ("Standup", True, False),
    ]
    local = next(e for e in events if e.title == "Local time")
    assert local.starts_at.utcoffset() == timedelta(hours=-5)  # a floating time is the user's

    secret = "https://calendar.invalid/private-TOKEN123/basic.ics"
    with pytest.raises(ProviderUnavailableError) as failure:
        IcsCalendarProvider(secret).events(start, start + timedelta(days=1), ZoneInfo("UTC"))
    assert "TOKEN123" not in failure.value.message  # the address is a credential


def test_the_schedule_can_be_subscribed_to(client):
    plan(client, 18, title="Legs", notes="heavy")
    gone = plan(client, 20, title="Cancelled thing")
    client.patch(f"{S}/events/{gone['id']}", json={"status": "cancelled"})
    feed = client.get("/v1/calendar.ics")
    assert feed.headers["content-type"].startswith("text/calendar")
    text = feed.text
    assert "SUMMARY:Legs" in text and "DESCRIPTION:heavy" in text and "Cancelled thing" not in text
    assert f"DTSTART:{DAY:%Y%m%d}T180000Z" in text


# --- plans and what actually happened -------------------------------------------------


def log(client, ex, hour=18, **extra):
    body = {
        "started_at": iso(hour, 5),
        "sets": [{"exercise_id": ex["id"], "reps": 5, "weight_kg": 60}],
        **extra,
    }
    r = client.post(f"{T}/sessions", json=body)
    assert r.status_code == 201, r.text
    return r.json()


def test_logging_the_workout_completes_its_plan(client):
    push, ex = template(client)
    event = plan(client, 18, template_id=push["id"])
    session = log(client, ex, template_id=push["id"])
    done = client.get(f"{S}/events/{event['id']}").json()
    assert (done["status"], done["session_id"]) == ("completed", session["id"])

    view = client.get(f"/v1/calendar?start={DAY}&end={DAY}").json()["entries"]
    assert [(e["type"], e["status"]) for e in view] == [("scheduled", "completed")]  # shown once
    assert client.patch(f"{S}/events/{event['id']}", json={"status": "skipped"}).status_code == 409

    client.delete(f"{T}/sessions/{session['id']}")  # the record goes, the plan is a plan again
    again = client.get(f"{S}/events/{event['id']}").json()
    assert (again["status"], again["session_id"]) == ("planned", None)


def test_the_right_plan_is_completed_or_none(client):
    push, push_ex = template(client, "Push Day")
    pull, pull_ex = template(client, "Pull Day")
    morning = plan(client, 7, template_id=push["id"])
    evening = plan(client, 18, template_id=pull["id"])
    log(client, pull_ex, template_id=pull["id"])  # matched by template, not by time
    assert client.get(f"{S}/events/{evening['id']}").json()["status"] == "completed"
    assert client.get(f"{S}/events/{morning['id']}").json()["status"] == "planned"

    other_day = DAY + timedelta(days=1)
    a = client.post(f"{S}/events", json={"starts_at": iso(7, day=other_day)}).json()
    b = client.post(f"{S}/events", json={"starts_at": iso(18, day=other_day)}).json()
    client.post(f"{T}/sessions", json={"started_at": iso(12, day=other_day),
                                       "sets": [{"exercise_id": push_ex["id"], "reps": 5, "weight_kg": 60}]})  # fmt: skip
    statuses = [client.get(f"{S}/events/{e['id']}").json()["status"] for e in (a, b)]
    assert statuses == ["planned", "planned"]  # two candidates: nothing is guessed

    unplanned = client.get(f"/v1/calendar?start={other_day}&end={other_day}").json()["entries"]
    assert [e["type"] for e in unplanned] == ["scheduled", "workout", "scheduled"]


def test_a_plan_whose_time_passed_is_missed_not_done(client):
    event = plan(client, 18)
    with get_sessionmaker()() as db:  # let its time pass
        long_ago = datetime.now(UTC) - timedelta(days=2)
        db.execute(
            update(ScheduledEvent).values(starts_at=long_ago, ends_at=long_ago + timedelta(hours=1))
        )
        db.commit()
    missed = client.get(f"{S}/events/{event['id']}").json()
    assert (missed["status"], missed["missed"]) == ("planned", True)
    assert client.get(f"{T}/sessions").json() == []  # nothing was recorded as trained
    skipped = client.patch(f"{S}/events/{event['id']}", json={"status": "skipped"}).json()
    assert (skipped["status"], skipped["missed"]) == ("skipped", False)


# --- the agent ------------------------------------------------------------------------


def call(name, arguments):
    return AssistantTurn(content=None, tool_calls=[ToolCall("x", name, arguments)])


def say(text):
    return AssistantTurn(content=text)


@pytest.fixture
def model(app):
    def install(*script):
        fake = FakeInferenceProvider(list(script))
        app.dependency_overrides[get_inference_provider] = lambda: fake
        return fake

    return install


def ask(client, text="plan my week"):
    sid = client.post("/v1/agent/sessions", json={"workflow": "coach"}).json()["id"]
    r = client.post(f"/v1/agent/sessions/{sid}/runs", json={"message": text})
    assert r.status_code == 200, r.text
    return r.json()


def test_the_agent_schedules_in_local_time_and_only_with_approval(client, model, other_calendar):
    client.patch("/v1/profile", json={"timezone": "America/New_York"})
    other_calendar([busy("Dentist", 22, 23)])  # 17:00–18:00 in New York
    push, _ = template(client)
    local = f"{DAY}T18:00"
    fake = model(
        call(
            "find_free_slots",
            {"start": str(DAY), "end": str(DAY), "earliest": "16:00", "latest": "20:00"},
        ),
        call("schedule_event", {"starts_at": f"{DAY}T17:30", "template_id": push["id"]}),  # clashes
        call("schedule_event", {"starts_at": local, "template_id": push["id"]}),
        say("Proposed Push Day at 6 pm."),
    )
    run = ask(client)
    slots, clash, proposed = run["steps"]
    assert slots["ok"] and clash["ok"] is False and "'Dentist'" in clash["error"]
    assert proposed["ok"] and len(run["actions"]) == 1
    action = run["actions"][0]
    assert action["status"] == "proposed" and "Schedule" in action["summary"]
    assert client.get(f"{S}/events?start={DAY}&end={DAY + timedelta(days=1)}").json() == []

    done = client.post(f"/v1/actions/{action['id']}/approve").json()
    assert done["status"] == "completed", done
    event = client.get(f"{S}/events?start={DAY}&end={DAY + timedelta(days=1)}").json()[0]
    assert event["starts_at"] == iso(23).replace("+00:00", "Z")  # 18:00 New York is 23:00 UTC
    assert (event["title"], event["created_by"]) == ("Push Day", "agent")
    assert "schedule_next_7_days" in fake.calls[0]["messages"][0]["content"]


def test_the_agent_cannot_mark_a_plan_done_or_double_book(client, model):
    first = plan(client, 18, title="Legs")
    model(
        call("update_scheduled_event", {"event_id": first["id"], "status": "completed"}),
        call("schedule_event", {"starts_at": iso(18, 30), "title": "Run"}),
        call("update_scheduled_event", {"event_id": first["id"], "starts_at": iso(20)}),
        say("ok"),
    )
    run = ask(client)
    assert [s["ok"] for s in run["steps"]] == [False, False, True]
    assert "log the workout" in run["steps"][0]["error"] and "overlaps" in run["steps"][1]["error"]
    moved = client.post(f"/v1/actions/{run['actions'][0]['id']}/approve").json()
    assert moved["status"] == "completed"
    assert client.get(f"{S}/events/{first['id']}").json()["starts_at"].endswith("20:00:00Z")
