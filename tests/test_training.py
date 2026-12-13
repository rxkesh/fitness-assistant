import pytest

T = "/v1/training"


def exercise(client, name, modality="strength", **kw):
    r = client.post(f"{T}/exercises", json={"name": name, "modality": modality, **kw})
    assert r.status_code == 201, r.text
    return r.json()["id"]


def lift(ex, reps, kg, **kw):
    return {"exercise_id": ex, "reps": reps, "weight_kg": kg, **kw}


def session(client, day, sets, **kw):
    r = client.post(f"{T}/sessions", json={"started_at": f"{day}T18:00:00Z", "sets": sets, **kw})
    assert r.status_code == 201, r.text
    return r.json()


@pytest.fixture
def ppl(client):
    """Push / Pull / Legs / Rest, with one exercise per template."""
    ids = {}
    days = []
    for name, lift_name, group in (
        ("Push", "Bench Press", "chest"),
        ("Pull", "Barbell Row", "back"),
        ("Legs", "Squat", "legs"),
    ):
        ex = exercise(client, lift_name, muscle_groups=[group])
        template = client.post(
            f"{T}/templates",
            json={
                "name": name,
                "exercises": [
                    {
                        "exercise_id": ex,
                        "target_sets": 3,
                        "target_reps_min": 8,
                        "target_reps_max": 10,
                    }
                ],
            },
        ).json()
        ids[name] = {"exercise": ex, "template": template["id"]}
        days.append({"template_id": template["id"]})
    days.append({"label": "Rest"})
    program = client.post(f"{T}/programs", json={"name": "PPL", "days": days}).json()
    ids["program"] = program
    return ids


# --- exercises ------------------------------------------------------------------------


def test_default_library_import_is_idempotent(client):
    first = client.post(f"{T}/exercises/import-defaults").json()["added"]
    assert first > 20
    assert client.post(f"{T}/exercises/import-defaults").json()["added"] == 0
    found = client.get(f"{T}/exercises?q=bench%20incline").json()
    assert [e["name"] for e in found] == ["Incline Bench Press"]
    plural = client.get(f"{T}/exercises?q=squats").json()  # plurals still match
    assert {e["name"] for e in plural} == {"Barbell Back Squat", "Front Squat"}
    assert all(
        e["modality"] == "cardio" for e in client.get(f"{T}/exercises?modality=cardio").json()
    )


def test_exercise_names_are_unique_per_user(client, bob):
    exercise(client, "Squat")
    assert (
        client.post(f"{T}/exercises", json={"name": "Squat", "modality": "strength"}).status_code
        == 409
    )
    exercise(bob, "Squat")  # another user's catalog is separate


def test_deleting_an_exercise_with_history_archives_it(client):
    unused, used = exercise(client, "Unused"), exercise(client, "Used")
    s = session(client, "2026-12-01", [lift(used, 5, 100)])
    assert client.delete(f"{T}/exercises/{unused}").json() == {"outcome": "deleted"}
    assert client.delete(f"{T}/exercises/{used}").json() == {"outcome": "archived"}
    assert client.get(f"{T}/exercises").json() == []
    assert len(client.get(f"{T}/exercises?include_archived=true").json()) == 1
    assert client.get(f"{T}/sessions/{s['id']}").json()["sets"][0]["exercise_name"] == "Used"


# --- sessions -------------------------------------------------------------------------


def test_sets_are_validated_against_the_exercise_modality(client):
    squat, run = exercise(client, "Squat"), exercise(client, "Run", "cardio")
    pullup, hoops = (
        exercise(client, "Pull-Up", "bodyweight"),
        exercise(client, "Basketball", "sport"),
    )
    bad = [
        {"exercise_id": squat, "reps": 5},
        {"exercise_id": run, "reps": 5},
        {"exercise_id": pullup, "weight_kg": 10},
        {"exercise_id": hoops, "reps": 3},
    ]
    for s in bad:
        assert client.post(f"{T}/sessions", json={"sets": [s]}).status_code == 400
    ok = session(
        client,
        "2026-12-01",
        [
            lift(squat, 5, 100, set_type="warmup"),
            lift(squat, 5, 140),
            lift(squat, 5, 140, rpe=8.5),
            {"exercise_id": run, "distance_m": 5000, "duration_s": 1500},
            {"exercise_id": pullup, "reps": 12},
            {"exercise_id": hoops, "duration_s": 3600},
        ],
    )
    assert [s["set_number"] for s in ok["sets"]] == [1, 2, 3, 1, 1, 1]
    assert ok["plan"] is None and ok["adherence"] is None


def test_session_idempotency_times_and_local_date(client):
    squat = exercise(client, "Squat")
    client.patch("/v1/profile", json={"timezone": "America/Los_Angeles"})
    body = {
        "started_at": "2026-12-02T03:00:00Z",
        "ended_at": "2026-12-02T04:10:00Z",
        "sets": [lift(squat, 5, 100)],
    }
    first = client.post(f"{T}/sessions", json=body, headers={"Idempotency-Key": "w1"})
    again = client.post(f"{T}/sessions", json=body, headers={"Idempotency-Key": "w1"})
    assert (first.status_code, again.status_code) == (201, 200)
    assert first.json()["id"] == again.json()["id"]
    assert first.json()["local_date"] == "2026-12-01"
    backwards = {**body, "ended_at": "2026-12-02T02:00:00Z"}
    assert client.post(f"{T}/sessions", json=backwards).status_code == 422


def test_session_can_be_opened_empty_then_filled_and_deleted(client):
    squat = exercise(client, "Squat")
    opened = client.post(f"{T}/sessions", json={"started_at": "2026-12-01T18:00:00Z"}).json()
    assert opened["sets"] == []
    filled = client.put(
        f"{T}/sessions/{opened['id']}",
        json={
            "ended_at": "2026-12-01T19:00:00Z",
            "sets": [lift(squat, 5, 100), lift(squat, 5, 105)],
        },
    ).json()
    assert len(filled["sets"]) == 2 and filled["started_at"] == opened["started_at"]
    assert client.delete(f"{T}/sessions/{opened['id']}").status_code == 204
    assert client.get(f"{T}/sessions/{opened['id']}").status_code == 404


# --- planned vs actual ----------------------------------------------------------------


def test_adherence_compares_logged_sets_with_the_plan(client, ppl):
    bench, extra = ppl["Push"]["exercise"], exercise(client, "Lateral Raise")
    s = session(
        client,
        "2026-12-01",
        [
            lift(bench, 5, 40, set_type="warmup"),
            lift(bench, 8, 80),
            lift(bench, 8, 80),
            lift(extra, 12, 10),
        ],
        template_id=ppl["Push"]["template"],
    )
    assert s["name"] == "Push" and s["plan"][0]["target_sets"] == 3
    a = s["adherence"]
    # 2 of 3 planned working sets; the warm-up and the unplanned exercise do not count.
    assert (a["planned_sets"], a["completed_sets"], a["fraction"]) == (3, 2, pytest.approx(0.6667))
    assert a["added_exercises"] == ["Lateral Raise"]


def test_plan_snapshot_survives_template_edits(client, ppl):
    bench = ppl["Push"]["exercise"]
    s = session(client, "2026-12-01", [lift(bench, 8, 80)] * 3, template_id=ppl["Push"]["template"])
    client.put(
        f"{T}/templates/{ppl['Push']['template']}",
        json={"name": "Push v2", "exercises": [{"exercise_id": bench, "target_sets": 5}]},
    )
    again = client.get(f"{T}/sessions/{s['id']}").json()
    assert again["plan"][0]["target_sets"] == 3 and again["adherence"]["fraction"] == 1


# --- programs -------------------------------------------------------------------------


def test_program_sequence_follows_what_was_done_not_the_calendar(client, ppl):
    pid = ppl["program"]["id"]
    nxt = client.get(f"{T}/programs/{pid}/next").json()
    assert nxt["day"]["template_name"] == "Push" and nxt["last_session_date"] is None

    session(client, "2026-12-01", [], program_day_id=nxt["day"]["id"])
    nxt = client.get(f"{T}/programs/{pid}/next").json()
    assert nxt["day"]["template_name"] == "Pull"

    # A week passes with nothing logged: Pull is still next, not skipped.
    session(client, "2026-12-09", [], program_day_id=nxt["day"]["id"])
    legs = client.get(f"{T}/programs/{pid}/next").json()
    assert legs["day"]["template_name"] == "Legs" and legs["last_session_date"] == "2026-12-09"

    # After Legs comes the rest slot, then the cycle wraps to Push.
    session(client, "2026-12-10", [], program_day_id=legs["day"]["id"])
    wrapped = client.get(f"{T}/programs/{pid}/next").json()
    assert wrapped["day"]["template_name"] == "Push" and wrapped["rest_days_before"] == 1


def test_changing_a_program_creates_a_new_version_and_keeps_history(client, ppl):
    pid = ppl["program"]["id"]
    old_day = ppl["program"]["days"][0]["id"]
    s = session(client, "2026-12-01", [], program_day_id=old_day)

    updated = client.patch(
        f"{T}/programs/{pid}",
        json={
            "days": [
                {"template_id": ppl["Legs"]["template"]},
                {"template_id": ppl["Push"]["template"]},
            ]
        },
    ).json()
    assert updated["version"] == 2 and len(updated["days"]) == 2
    # The old session still points at the day it was done under; the sequence restarts.
    assert client.get(f"{T}/sessions/{s['id']}").json()["program_day_id"] == old_day
    assert client.get(f"{T}/programs/{pid}/next").json()["day"]["template_name"] == "Legs"


def test_program_rules(client, ppl):
    rest_day = ppl["program"]["days"][3]["id"]
    assert client.post(f"{T}/sessions", json={"program_day_id": rest_day}).status_code == 400
    assert client.post(f"{T}/programs", json={"name": "Nap", "days": [{}]}).status_code == 400

    other = client.post(
        f"{T}/programs", json={"name": "Other", "days": [{"template_id": ppl["Pull"]["template"]}]}
    ).json()
    statuses = {p["name"]: p["status"] for p in client.get(f"{T}/programs").json()}
    assert statuses == {"PPL": "inactive", "Other": "active"}  # one active program at a time
    assert client.delete(f"{T}/programs/{other['id']}").status_code == 204


# --- analytics ------------------------------------------------------------------------


def test_exercise_progress_and_records(client):
    squat = exercise(client, "Squat")
    session(client, "2026-12-01", [lift(squat, 8, 100), lift(squat, 8, 100)])
    s2 = session(client, "2026-12-04", [lift(squat, 5, 120), lift(squat, 20, 60)])
    p = client.get(f"{T}/exercises/{squat}/progress").json()
    assert [s["volume_kg"] for s in p["sessions"]] == [1600, 1800]
    assert p["sessions"][0]["best_estimated_1rm_kg"] == pytest.approx(126.67)
    # 120x5 -> 140; the 20-rep set is too long for a 1RM estimate and is ignored for it.
    assert p["records"]["estimated_1rm_kg"] == {
        "value": 140,
        "date": "2026-12-04",
        "session_id": s2["id"],
    }
    assert p["records"]["max_weight_kg"]["value"] == 120 and p["records"]["max_reps"]["value"] == 20
    assert "longest_distance_m" not in p["records"]


def test_cardio_progress(client):
    run = exercise(client, "Run", "cardio")
    session(client, "2026-12-01", [{"exercise_id": run, "distance_m": 5000, "duration_s": 1500}])
    session(client, "2026-12-03", [{"exercise_id": run, "distance_m": 8000, "duration_s": 2600}])
    session(client, "2026-12-05", [{"exercise_id": run, "duration_s": 1200}])  # no distance
    p = client.get(f"{T}/exercises/{run}/progress").json()
    assert p["records"]["longest_distance_m"]["value"] == 8000
    assert p["records"]["best_pace_s_per_km"] == {
        "value": 300,
        "date": "2026-12-01",
        "session_id": p["sessions"][0]["session_id"],
    }
    assert p["sessions"][2]["distance_m"] is None and p["sessions"][2]["volume_kg"] is None


def test_personal_records_are_reported_on_the_session_that_set_them(client):
    squat = exercise(client, "Squat")
    first = session(client, "2026-12-01", [lift(squat, 5, 100)])
    assert first["personal_records"] == []  # nothing to beat yet
    same = session(client, "2026-12-03", [lift(squat, 5, 100)])
    assert same["personal_records"] == []
    better = session(client, "2026-12-05", [lift(squat, 6, 100), lift(squat, 3, 105)])
    kinds = {r["kind"]: (r["value"], r["previous"]) for r in better["personal_records"]}
    assert kinds == {"max_weight": (105, 100), "estimated_1rm": (120, pytest.approx(116.67))}
    # A back-dated session is judged only against what came before it.
    old = session(client, "2026-11-20", [lift(squat, 5, 110)])
    assert old["personal_records"] == []
    listed = client.get(f"{T}/sessions?start=2026-11-01&end=2026-12-31").json()
    assert len(listed) == 4 and listed[0]["personal_records"] is None


def test_training_summary(client, ppl):
    bench, squat = ppl["Push"]["exercise"], ppl["Legs"]["exercise"]
    run = exercise(client, "Run", "cardio")
    session(
        client,
        "2026-12-01",
        [lift(bench, 8, 80)] * 3,
        template_id=ppl["Push"]["template"],
        ended_at="2026-12-01T19:00:00Z",
    )
    session(
        client,
        "2026-12-03",
        [lift(squat, 5, 100, set_type="warmup"), lift(squat, 8, 100)],
        template_id=ppl["Legs"]["template"],
    )
    session(client, "2026-12-03", [{"exercise_id": run, "distance_m": 3000, "duration_s": 900}])
    s = client.get(f"{T}/summary?window_days=7&end=2026-12-07").json()
    assert (s["sessions"], s["days_trained"], s["sessions_per_week"]) == (3, 2, 3)
    assert (s["working_sets"], s["volume_kg"], s["distance_m"]) == (5, 2720, 3000)
    assert (s["session_duration_s"], s["sessions_with_duration"]) == (3600, 1)
    assert s["working_sets_by_muscle_group"] == {"chest": 3, "legs": 1}
    a = s["plan_adherence"]
    assert (a["planned_sets"], a["completed_sets"]) == (6, 4)  # the unplanned run is excluded

    empty = client.get(f"{T}/summary?window_days=7&end=2026-11-01").json()
    assert empty["sessions"] == 0 and empty["plan_adherence"] is None


def test_training_is_isolated_between_users(client, bob, ppl):
    bench = ppl["Push"]["exercise"]
    s = session(client, "2026-12-01", [lift(bench, 8, 80)])
    pid, template = ppl["program"]["id"], ppl["Push"]["template"]
    assert bob.get(f"{T}/exercises").json() == [] and bob.get(f"{T}/programs").json() == []
    for path in (
        f"sessions/{s['id']}",
        f"templates/{template}",
        f"programs/{pid}",
        f"programs/{pid}/next",
        f"exercises/{bench}/progress",
    ):
        assert bob.get(f"{T}/{path}").status_code == 404, path
    # Bob cannot build on Alice's exercises, templates or program days.
    assert bob.post(f"{T}/sessions", json={"sets": [lift(bench, 5, 50)]}).status_code == 404
    assert bob.post(f"{T}/sessions", json={"template_id": template}).status_code == 404
    day = ppl["program"]["days"][0]["id"]
    assert bob.post(f"{T}/sessions", json={"program_day_id": day}).status_code == 404
    assert (
        bob.post(
            f"{T}/programs", json={"name": "x", "days": [{"template_id": template}]}
        ).status_code
        == 404
    )


def test_dashboard_includes_training(client, ppl):
    d = client.get("/v1/dashboard").json()["training"]
    assert d["next_workout"]["day"]["template_name"] == "Push"
    assert d["last_7_days"]["sessions"] == 0
