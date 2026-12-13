from datetime import date, timedelta

import pytest

from fitness.errors import ProviderUnavailableError
from fitness.integrations.inference.fake import FakeInferenceProvider
from fitness.integrations.inference.provider import AssistantTurn, ToolCall
from fitness.integrations.inference.registry import get_inference_provider

REC, C, T, N = "/v1/recovery", "/v1/coaching", "/v1/training", "/v1/nutrition"


@pytest.fixture
def today(client):
    return date.fromisoformat(client.get("/v1/dashboard").json()["date"])


def ago(today, days):
    return (today - timedelta(days=days)).isoformat()


def checkin(client, day, **fields):
    r = client.put(f"{REC}/checkins/{day}", json=fields)
    assert r.status_code == 200, r.text
    return r.json()


def observe(client, kind, value, day, hour=7):
    r = client.post("/v1/observations", json={"kind": kind, "value": value,
                                              "observed_at": f"{day}T{hour:02d}:00:00Z"})  # fmt: skip
    assert r.status_code == 201, r.text


def lift(client, exercise_id, day, sets=5, weight=100, **kw):
    body = {"started_at": f"{day}T12:00:00Z", **kw,
            "sets": [{"exercise_id": exercise_id, "reps": 5, "weight_kg": weight}] * sets}  # fmt: skip
    r = client.post(f"{T}/sessions", json=body)
    assert r.status_code == 201, r.text
    return r.json()


def squat(client):
    return client.post(f"{T}/exercises", json={"name": "Squat", "modality": "strength",
                                               "muscle_groups": ["legs"]}).json()["id"]  # fmt: skip


def readiness(client, day=None):
    return client.get(f"{REC}/readiness", params={"date": day} if day else {}).json()


def codes(found):
    return {s["code"]: s["severity"] for s in found["signals"]}


# --- check-ins ------------------------------------------------------------------------


def test_a_checkin_keeps_ratings_and_stores_measurements_as_observations(client, today):
    day = today.isoformat()
    got = checkin(client, day, energy=2, soreness=4, note="legs heavy", sleep_hours=6.5,
                  resting_heart_rate=58)  # fmt: skip
    assert (got["energy"], got["soreness"], got["stress"], got["note"]) == (
        2,
        4,
        None,
        "legs heavy",
    )
    assert got["sleep_hours"] == 6.5 and got["resting_heart_rate"] == 58
    sleep = client.get("/v1/observations", params={"kind": "sleep_duration"}).json()
    assert [o["value"] for o in sleep] == [390]  # minutes, the canonical unit
    # Amending changes only what is sent, and does not duplicate the measurement.
    got = checkin(client, day, energy=4, sleep_hours=7)
    assert (got["energy"], got["soreness"], got["sleep_hours"]) == (4, 4, 7)
    sleep = client.get("/v1/observations", params={"kind": "sleep_duration"}).json()
    assert [o["value"] for o in sleep] == [420]
    assert [c["date"] for c in client.get(f"{REC}/checkins").json()] == [day]


def test_checkins_are_validated_and_private(client, bob, today):
    day = today.isoformat()
    assert client.put(f"{REC}/checkins/{day}", json={"energy": 6}).status_code == 422
    assert client.put(f"{REC}/checkins/{day}", json={}).status_code == 400
    tomorrow = (today + timedelta(days=1)).isoformat()
    assert client.put(f"{REC}/checkins/{tomorrow}", json={"energy": 3}).status_code == 400
    checkin(client, day, energy=3, sleep_hours=8)
    assert bob.get(f"{REC}/checkins/{day}").status_code == 404
    assert bob.get(f"{REC}/checkins").json() == []
    assert client.delete(f"{REC}/checkins/{day}").status_code == 204
    assert client.get(f"{REC}/checkins/{day}").status_code == 404
    assert client.get("/v1/observations", params={"kind": "sleep_duration"}).json() == []


# --- readiness ------------------------------------------------------------------------


def test_readiness_says_unknown_rather_than_guessing(client, today):
    got = readiness(client)
    assert got["status"] == "unknown" and got["signals"] == []
    assert "last night's sleep" in got["missing"]
    assert got["sleep_hours"] == {"value": None, "baseline": None, "baseline_readings": 0}
    assert got["load"]["weekly_average_prior_4_weeks"] is None  # no history is not zero load
    assert client.get(f"{REC}/readiness", params={"date": ago(today, -1)}).status_code == 400


def test_readiness_is_ready_when_nothing_is_flagged(client, today):
    checkin(client, today.isoformat(), energy=4, soreness=2, stress=2, sleep_hours=7.5)
    got = readiness(client)
    assert got["status"] == "ready" and got["signals"] == []


def test_readiness_compares_with_the_users_own_normal(client, today):
    for i in range(1, 8):
        observe(client, "resting_heart_rate", 52, ago(today, i))
        observe(client, "heart_rate_variability", 80, ago(today, i))
        observe(client, "sleep_duration", 480, ago(today, i))
    # Three earlier readings are not a baseline: an odd value says nothing yet.
    got = readiness(client, ago(today, 5))
    assert got["resting_heart_rate"]["baseline"] is None and got["status"] != "caution"
    checkin(client, today.isoformat(), sleep_hours=6.5, resting_heart_rate=61,
            heart_rate_variability=66)  # fmt: skip
    got = readiness(client)
    assert got["resting_heart_rate"] == {"value": 61, "baseline": 52, "baseline_readings": 7}
    assert codes(got) == {"short_sleep": "notable", "elevated_resting_heart_rate": "strong",
                          "low_heart_rate_variability": "notable"}  # fmt: skip
    assert got["status"] == "rest_suggested"
    assert "61 bpm" in str(got["signals"]) and "usual 52" in str(got["signals"])


def test_readiness_uses_how_the_user_feels(client, today):
    checkin(client, today.isoformat(), soreness=5, energy=3, sleep_hours=8)
    got = readiness(client)
    assert codes(got) == {"high_soreness": "strong"} and got["status"] == "caution"
    checkin(client, today.isoformat(), energy=1)
    assert readiness(client)["status"] == "rest_suggested"


def test_readiness_notices_a_load_spike_and_no_rest_days(client, today):
    ex = squat(client)
    for week in range(1, 5):  # four steady weeks of 10 sets
        lift(client, ex, ago(today, 7 * week + 3), sets=10)
    for i in range(1, 6):  # then five days in a row, 30 sets
        lift(client, ex, ago(today, i), sets=6)
    got = readiness(client)
    load = got["load"]
    assert load["working_sets_last_7_days"] == 30 and load["weekly_average_prior_4_weeks"] == 10
    assert load["ratio"] == 3 and load["consecutive_training_days"] == 5
    assert codes(got) == {"load_spike": "strong", "consecutive_training_days": "notable"}
    assert got["status"] == "caution"
    # Today's own session is not part of what the user brings into today.
    lift(client, ex, today.isoformat(), sets=20)
    assert readiness(client)["load"]["working_sets_last_7_days"] == 30


def test_readiness_only_flags_low_intake_on_a_fully_logged_day(client, today):
    client.put(f"{N}/targets", json={"effective_from": ago(today, 30), "kcal": 2400})
    meal = {"occurred_at": f"{ago(today, 1)}T12:00:00Z", "items": [{"name": "soup", "kcal": 400}]}
    client.post(f"{N}/meals", json=meal)
    assert "low_intake_yesterday" not in codes(readiness(client))  # one meal: maybe not all logged
    for _ in range(2):
        client.post(f"{N}/meals", json=meal)
    assert codes(readiness(client)) == {"low_intake_yesterday": "notable"}


def test_training_load_by_week_and_muscle_group(client, bob, today):
    ex = squat(client)
    lift(client, ex, ago(today, 20), sets=8, session_rpe=7)
    lift(client, ex, ago(today, 16), sets=8, session_rpe=9)
    got = client.get(f"{REC}/load", params={"weeks": 4}).json()
    assert len(got["weeks"]) == 4 and got["weeks"][-1]["end"] == today.isoformat()
    assert sum(w["working_sets"] for w in got["weeks"]) == 16
    busy = next(w for w in got["weeks"] if w["sessions"])
    assert busy["volume_kg"] == busy["working_sets"] * 500
    assert {w["mean_session_rpe"] for w in got["weeks"] if w["sessions"]} <= {7, 9, 8}
    legs = got["muscle_groups"][0]
    assert legs == {"muscle_group": "legs", "working_sets_last_7_days": 0,
                    "weekly_average_prior_4_weeks": 4, "days_since_trained": 16}  # fmt: skip
    assert [s["code"] for s in got["signals"]] == ["muscle_group_untrained"]
    assert bob.get(f"{REC}/load").json()["muscle_groups"] == []


# --- weekly review --------------------------------------------------------------------


def last_week(today):
    monday = today - timedelta(days=today.weekday() + 7)
    return [monday + timedelta(days=i) for i in range(7)]


def a_week_of_data(client, today):
    days = last_week(today)
    client.put(
        f"{N}/targets", json={"effective_from": ago(today, 60), "kcal": 2000, "protein_g": 150}
    )
    for day in days[:5]:
        client.post(f"{N}/meals", json={"occurred_at": f"{day}T12:00:00Z",
                                        "items": [{"name": "food", "kcal": 2100, "protein_g": 110}]})  # fmt: skip
    ex = squat(client)
    lift(client, ex, days[0] - timedelta(days=7), weight=100)
    lift(client, ex, days[1], weight=105)
    for i, day in enumerate(days[:4]):
        observe(client, "body_weight", 80 - 0.1 * i, day)
        observe(client, "body_weight", 80.6, day - timedelta(days=7))
        observe(client, "sleep_duration", 375, day)
    return days


def test_week_facts_and_findings_come_from_records(client, today):
    days = a_week_of_data(client, today)
    got = client.get(f"{C}/week", params={"week_of": days[3].isoformat()}).json()
    assert got["week_start"] == days[0].isoformat() and got["complete"] is True
    facts = got["facts"]
    assert facts["nutrition"] == {
        "days_logged": 5, "days_elapsed": 7, "kcal_average": 2100, "kcal_target": 2000,
        "kcal_pct_of_target": 105, "protein_average_g": 110, "protein_target_g": 150,
        "protein_pct_of_target": 73, "estimated_kcal_pct": None,
    }  # fmt: skip
    assert facts["training"]["sessions"] == 1 and facts["training"]["sessions_previous_week"] == 1
    assert [r["exercise"] for r in facts["training"]["personal_records"]] == ["Squat", "Squat"]
    assert (
        facts["body_weight"]["average_kg"] == 79.85 and facts["body_weight"]["change_kg"] == -0.75
    )
    assert facts["recovery"]["sleep_average_h"] == 6.2
    found = {f["code"]: f["severity"] for f in got["findings"]}
    assert found["kcal_on_target"] == "good" and found["protein_below_target"] == "attention"
    assert found["personal_records"] == "good" and found["short_sleep"] == "attention"
    assert found["weight_trend"] == "info"


def test_an_empty_week_reports_unknowns_not_zeros(client, today):
    got = client.get(f"{C}/week").json()
    assert got["complete"] is False and got["days_elapsed"] == today.weekday() + 1
    assert got["facts"]["nutrition"]["kcal_average"] is None
    assert got["facts"]["body_weight"]["average_kg"] is None
    assert got["facts"]["recovery"]["sleep_average_h"] is None
    assert {f["severity"] for f in got["findings"]} <= {"info"}
    future = (today + timedelta(days=8)).isoformat()
    assert client.get(f"{C}/week", params={"week_of": future}).status_code == 400


def test_fast_weight_loss_is_called_out(client, today):
    days = last_week(today)
    for day in days[:3]:
        observe(client, "body_weight", 78.5, day)
        observe(client, "body_weight", 80, day - timedelta(days=7))
    got = client.get(f"{C}/week", params={"week_of": days[0].isoformat()}).json()
    found = {f["code"]: f for f in got["findings"]}
    assert found["fast_weight_change"]["severity"] == "attention"
    assert "1.5 kg" in found["fast_weight_change"]["message"]


@pytest.fixture
def model(app):
    def install(*script):
        fake = FakeInferenceProvider(list(script))
        app.dependency_overrides[get_inference_provider] = lambda: fake
        return fake

    return install


def test_a_review_stores_the_week_and_checks_the_models_numbers(client, model, today):
    a_week_of_data(client, today)
    fake = model(AssistantTurn(
        content="Calories averaged 2100, 105% of target. Protein was 110 g, about 40 g short. "
                "You burned 3500 kcal lifting. Aim for 3 protein-rich meals.", model="fake-27b"))  # fmt: skip
    r = client.post(f"{C}/reviews")
    assert r.status_code == 201, r.text
    review = r.json()
    assert review["model"] == "fake-27b" and review["complete"] is True
    # 2100, 105 and 110 are facts; 3 is a small count; 40 and 3500 were made up.
    assert review["unverified_numbers"] == ["40", "3500"]
    sent = fake.calls[0]
    assert sent["tools"] == [] and '"kcal_average": 2100' in sent["messages"][1]["content"]
    # Reviewing the same week again replaces it.
    model(AssistantTurn(content="Solid week."))
    again = client.post(f"{C}/reviews", json={"week_of": review["week_start"]}).json()
    assert again["id"] == review["id"] and again["narrative"] == "Solid week."
    assert again["unverified_numbers"] == []
    assert len(client.get(f"{C}/reviews").json()) == 1


def test_a_review_without_a_model_still_has_the_facts(client, model, bob, today, app):
    a_week_of_data(client, today)
    model(ProviderUnavailableError("model is not loaded"))
    review = client.post(f"{C}/reviews").json()
    assert review["narrative"] is None and "not loaded" in review["error"]
    assert review["facts"]["nutrition"]["kcal_average"] == 2100 and review["findings"]
    app.dependency_overrides[get_inference_provider] = lambda: None
    assert client.post(f"{C}/reviews").json()["error"] == "no inference endpoint is configured"
    assert bob.get(f"{C}/reviews/{review['id']}").status_code == 404
    assert client.delete(f"{C}/reviews/{review['id']}").status_code == 204


# --- agent and dashboard --------------------------------------------------------------


def call(name, arguments):
    return AssistantTurn(content=None, tool_calls=[ToolCall("x", name, arguments)])


def chat(client, text, workflow="coach"):
    sid = client.post("/v1/agent/sessions", json={"workflow": workflow}).json()["id"]
    r = client.post(f"/v1/agent/sessions/{sid}/runs", json={"message": text})
    assert r.status_code == 200, r.text
    return r.json()


def test_agent_checkin_needs_approval_and_readiness_is_in_context(client, model, today):
    checkin(client, today.isoformat(), soreness=5, sleep_hours=4.5)
    fake = model(
        call("log_recovery_checkin", {"energy": 2, "note": "wiped out"}),
        call("get_readiness", {}),
        AssistantTurn(content="Proposed a check-in; your data suggests rest."),
    )
    chat(client, "I'm wiped out today, energy 2 out of 5", workflow="training")
    system = fake.calls[0]["messages"][0]["content"]
    assert '"readiness_today"' in system and "rest_suggested" in system
    assert client.get(f"{REC}/checkins/{today}").json()["energy"] is None  # not yet
    pending = client.get("/v1/actions", params={"status": "proposed"}).json()
    assert [a["tool_name"] for a in pending] == ["log_recovery_checkin"]
    assert "energy 2" in pending[0]["summary"]
    client.post(f"/v1/actions/{pending[0]['id']}/approve")
    got = client.get(f"{REC}/checkins/{today}").json()
    assert (got["energy"], got["soreness"], got["note"]) == (2, 5, "wiped out")
    dash = client.get("/v1/dashboard").json()["readiness"]
    assert dash["status"] == "rest_suggested"


def test_agent_cannot_check_in_for_the_future_or_with_nothing(client, model, today):
    model(
        call(
            "log_recovery_checkin", {"date": (today + timedelta(days=2)).isoformat(), "energy": 5}
        ),
        call("log_recovery_checkin", {}),
        AssistantTurn(content="Could not."),
    )
    chat(client, "log tomorrow's check-in")
    assert client.get("/v1/actions", params={"status": "proposed"}).json() == []


def test_agent_can_withdraw_its_own_mistaken_proposal(client, model, today):
    def withdraw_first(messages):
        first = client.get("/v1/actions", params={"status": "proposed"}).json()[0]["id"]
        return call("withdraw_proposal", {"action_id": first})

    model(
        call("log_recovery_checkin", {"energy": 2, "stress": 3}),  # stress was never said
        withdraw_first,
        call("log_recovery_checkin", {"energy": 2}),
        AssistantTurn(content="Proposed."),
    )
    chat(client, "energy 2 today")
    pending = client.get("/v1/actions", params={"status": "proposed"}).json()
    assert [a["arguments"] for a in pending] == [{"energy": 2}]
    withdrawn = client.get("/v1/actions", params={"status": "withdrawn"}).json()
    assert len(withdrawn) == 1
    assert client.post(f"/v1/actions/{withdrawn[0]['id']}/approve").status_code == 409
    # A proposal from another conversation cannot be withdrawn.
    model(call("withdraw_proposal", {"action_id": pending[0]["id"]}), AssistantTurn(content="No."))
    chat(client, "withdraw that")
    assert len(client.get("/v1/actions", params={"status": "proposed"}).json()) == 1
