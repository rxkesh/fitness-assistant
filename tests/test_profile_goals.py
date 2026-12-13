def test_profile_is_created_on_first_read_and_updatable(client):
    assert client.get("/v1/profile").json()["timezone"] == "UTC"
    r = client.patch("/v1/profile", json={"timezone": "America/New_York", "height_cm": 180})
    assert r.status_code == 200
    assert client.get("/v1/profile").json()["height_cm"] == 180


def test_profile_rejects_unknown_timezone(client):
    assert client.patch("/v1/profile", json={"timezone": "Mars/Olympus"}).status_code == 422


def test_preferences_track_source_and_can_be_confirmed_or_retired(client):
    inferred = client.post(
        "/v1/profile/preferences",
        json={"kind": "food_dislike", "value": "cilantro", "source": "inferred"},
    ).json()
    assert inferred["last_confirmed_at"] is None

    confirmed = client.patch(
        f"/v1/profile/preferences/{inferred['id']}", json={"confirm": True}
    ).json()
    assert confirmed["source"] == "user_statement" and confirmed["last_confirmed_at"]

    client.patch(f"/v1/profile/preferences/{inferred['id']}", json={"status": "retired"})
    assert client.get("/v1/profile/preferences").json() == []
    assert len(client.get("/v1/profile/preferences?status=retired").json()) == 1


def test_observation_validation_and_units(client):
    r = client.post("/v1/observations", json={"kind": "body_weight", "value": 82.5})
    assert r.status_code == 201 and r.json()["unit"] == "kg"
    assert (
        client.post("/v1/observations", json={"kind": "body_weight", "value": 5}).status_code == 400
    )
    assert client.post("/v1/observations", json={"kind": "aura", "value": 5}).status_code == 400


def test_observation_import_is_idempotent_on_external_id(client):
    body = {"kind": "steps", "value": 9000, "source": "wearable", "external_id": "hk-123"}
    first = client.post("/v1/observations", json=body).json()
    second = client.post("/v1/observations", json=body).json()
    assert first["id"] == second["id"]
    assert len(client.get("/v1/observations?kind=steps").json()) == 1


def test_naive_timestamps_are_rejected(client):
    r = client.post(
        "/v1/observations",
        json={"kind": "body_weight", "value": 80, "observed_at": "2026-12-01T08:00:00"},
    )
    assert r.status_code == 422


def test_goal_progress_is_derived_from_observations(client):
    client.post(
        "/v1/observations",
        json={"kind": "body_weight", "value": 90, "observed_at": "2026-11-01T08:00:00Z"},
    )
    goal = client.post(
        "/v1/goals",
        json={
            "category": "body_composition",
            "title": "Cut to 80 kg",
            "metric_kind": "body_weight",
            "target_value": 80,
        },
    ).json()
    assert goal["baseline_value"] == 90  # taken from the latest observation
    assert goal["progress"]["fraction_complete"] == 0

    client.post(
        "/v1/observations",
        json={"kind": "body_weight", "value": 87.5, "observed_at": "2026-12-01T08:00:00Z"},
    )
    progress = client.get(f"/v1/goals/{goal['id']}").json()["progress"]
    assert progress["current_value"] == 87.5 and progress["fraction_complete"] == 0.25


def test_goal_without_data_reports_null_progress_not_zero(client):
    goal = client.post(
        "/v1/goals",
        json={"category": "strength", "title": "Squat 100 kg x5"},
    ).json()
    assert goal["progress"] is None
    measured = client.post(
        "/v1/goals",
        json={
            "category": "recovery",
            "title": "RHR",
            "metric_kind": "resting_heart_rate",
            "target_value": 55,
        },
    ).json()
    assert measured["progress"]["current_value"] is None
    assert measured["progress"]["fraction_complete"] is None


def test_users_cannot_see_or_touch_each_others_records(client, bob):
    goal = client.post("/v1/goals", json={"category": "strength", "title": "mine"}).json()
    obs = client.post("/v1/observations", json={"kind": "body_weight", "value": 80}).json()
    meal = client.post(
        "/v1/nutrition/meals", json={"items": [{"name": "toast", "kcal": 100}]}
    ).json()
    food = client.post("/v1/nutrition/foods", json={"name": "rice", "kcal": 130}).json()

    assert bob.get("/v1/goals").json() == []
    assert bob.get(f"/v1/goals/{goal['id']}").status_code == 404
    assert bob.patch(f"/v1/goals/{goal['id']}", json={"title": "x"}).status_code == 404
    assert bob.delete(f"/v1/observations/{obs['id']}").status_code == 404
    assert bob.get(f"/v1/nutrition/meals/{meal['id']}").status_code == 404
    assert bob.delete(f"/v1/nutrition/meals/{meal['id']}").status_code == 404
    assert bob.get("/v1/nutrition/foods").json() == []
    # Bob cannot log Alice's catalog food into his own meal either.
    r = bob.post(
        "/v1/nutrition/meals", json={"items": [{"food_id": food["id"], "quantity_g": 100}]}
    )
    assert r.status_code == 404
    assert client.get(f"/v1/goals/{goal['id']}").status_code == 200
