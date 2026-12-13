import httpx
import pytest

from fitness.integrations.food_data.registry import get_food_data_providers
from fitness.integrations.food_data.usda import UsdaFoodDataProvider

SALMON = {
    "name": "Salmon, Atlantic, raw",
    "kcal": 208,
    "protein_g": 20.4,
    "carbs_g": 0,
    "fat_g": 13.4,
    "servings": [{"label": "fillet", "grams": 198}],
}


def log(client, day, items, **kw):
    r = client.post(
        "/v1/nutrition/meals", json={"occurred_at": f"{day}T12:00:00Z", "items": items, **kw}
    )
    assert r.status_code == 201, r.text
    return r.json()


def test_catalog_food_nutrients_are_computed_by_the_backend(client):
    food = client.post("/v1/nutrition/foods", json=SALMON).json()
    meal = log(client, "2026-12-01", [{"food_id": food["id"], "quantity_g": 226.8}])
    item = meal["items"][0]
    assert item["kcal"] == pytest.approx(471.74) and item["protein_g"] == pytest.approx(46.27)
    assert item["nutrition_source"] == "user_entered" and item["user_confirmed"] is True
    # fiber is unknown for this food: null, flagged, and not counted as zero
    assert item["fiber_g"] is None
    assert meal["totals"]["fiber_g"] is None and meal["totals"]["incomplete"] == ["fiber_g"]


def test_named_servings_resolve_to_grams(client):
    food = client.post("/v1/nutrition/foods", json=SALMON).json()
    meal = log(
        client,
        "2026-12-01",
        [{"food_id": food["id"], "serving_label": "fillet", "serving_count": 0.5}],
    )
    assert meal["items"][0]["quantity_g"] == 99
    r = client.post(
        "/v1/nutrition/meals", json={"items": [{"food_id": food["id"], "serving_label": "bucket"}]}
    )
    assert r.status_code == 400


def test_item_input_modes_are_validated(client):
    food = client.post("/v1/nutrition/foods", json=SALMON).json()
    bad = [
        {"food_id": food["id"]},  # no quantity
        {"food_id": food["id"], "quantity_g": 100, "kcal": 5},  # client-supplied nutrients
        {"name": "mystery"},  # direct entry without kcal
    ]
    for item in bad:
        assert client.post("/v1/nutrition/meals", json={"items": [item]}).status_code == 422


def test_logged_meals_keep_their_snapshot_when_the_food_is_deleted(client):
    food = client.post("/v1/nutrition/foods", json=SALMON).json()
    meal = log(client, "2026-12-01", [{"food_id": food["id"], "quantity_g": 100}])
    assert client.delete(f"/v1/nutrition/foods/{food['id']}").status_code == 204
    item = client.get(f"/v1/nutrition/meals/{meal['id']}").json()["items"][0]
    assert item["food_id"] is None and item["kcal"] == 208 and item["name"] == SALMON["name"]


def test_idempotency_key_prevents_duplicate_meals(client):
    body = {"items": [{"name": "oats", "kcal": 300}]}
    headers = {"Idempotency-Key": "abc-1"}
    first = client.post("/v1/nutrition/meals", json=body, headers=headers)
    second = client.post("/v1/nutrition/meals", json=body, headers=headers)
    assert (first.status_code, second.status_code) == (201, 200)
    assert first.json()["id"] == second.json()["id"]
    assert len(client.get("/v1/nutrition/meals").json()) == 1


def test_local_date_follows_the_users_timezone_at_log_time(client):
    client.patch("/v1/profile", json={"timezone": "America/Los_Angeles"})
    # 03:00 UTC on the 2nd is still the evening of the 1st in Los Angeles.
    r = client.post(
        "/v1/nutrition/meals",
        json={"occurred_at": "2026-12-02T03:00:00Z", "items": [{"name": "dinner", "kcal": 700}]},
    )
    assert r.json()["local_date"] == "2026-12-01"
    # Moving timezone later does not reshuffle history.
    client.patch("/v1/profile", json={"timezone": "Asia/Tokyo"})
    assert len(client.get("/v1/nutrition/meals?start=2026-12-01").json()) == 1


def test_replace_and_delete_meal(client):
    meal = log(client, "2026-12-01", [{"name": "a", "kcal": 100}, {"name": "b", "kcal": 200}])
    r = client.put(
        f"/v1/nutrition/meals/{meal['id']}",
        json={"meal_type": "lunch", "items": [{"name": "c", "kcal": 50}]},
    )
    assert r.json()["totals"]["kcal"] == 50 and r.json()["local_date"] == "2026-12-01"
    assert client.delete(f"/v1/nutrition/meals/{meal['id']}").status_code == 204
    assert client.get(f"/v1/nutrition/meals/{meal['id']}").status_code == 404


def test_summary_never_treats_missing_days_as_zero(client):
    log(client, "2026-12-01", [{"name": "x", "kcal": 2000, "protein_g": 150}])
    log(client, "2026-12-03", [{"name": "x", "kcal": 2400, "protein_g": 170}])
    s = client.get("/v1/nutrition/summary?window_days=7&end=2026-12-07").json()
    assert s["start"] == "2026-12-01"
    assert s["coverage"] == {
        "days_in_window": 7,
        "days_with_meals": 2,
        "days_marked_complete": 0,
        "days_marked_partial": 0,
        "days_missing": 5,
        "days_counted": 2,
    }
    assert s["nutrients"]["kcal"] == {"average": 2200, "days_used": 2, "adherence": None}


def test_partial_days_are_excluded_and_marked_fasts_count_as_zero(client):
    log(client, "2026-12-01", [{"name": "x", "kcal": 2000}])
    log(client, "2026-12-02", [{"name": "only breakfast", "kcal": 400}])
    client.put("/v1/nutrition/days/2026-12-02", json={"completeness": "partial"})
    s = client.get("/v1/nutrition/summary?window_days=3&end=2026-12-03").json()
    assert s["nutrients"]["kcal"]["average"] == 2000

    client.put("/v1/nutrition/days/2026-12-03", json={"completeness": "complete"})  # a fast
    s = client.get("/v1/nutrition/summary?window_days=3&end=2026-12-03").json()
    assert s["nutrients"]["kcal"] == {"average": 1000, "days_used": 2, "adherence": None}
    assert s["coverage"]["days_missing"] == 0

    client.delete("/v1/nutrition/days/2026-12-03")
    days = client.get("/v1/nutrition/days?start=2026-12-01&end=2026-12-03").json()
    assert [d["status"] for d in days] == ["unmarked", "partial", "missing"]
    assert days[2]["totals"] is None


def test_a_nutrient_with_unknown_items_is_left_out_of_that_days_average(client):
    log(client, "2026-12-01", [{"name": "x", "kcal": 2000, "protein_g": 100}])
    log(
        client,
        "2026-12-02",
        [{"name": "x", "kcal": 2000, "protein_g": 120}, {"name": "unknown protein", "kcal": 300}],
    )
    s = client.get("/v1/nutrition/summary?window_days=2&end=2026-12-02").json()
    assert s["nutrients"]["kcal"]["days_used"] == 2
    assert s["nutrients"]["protein_g"] == {"average": 100, "days_used": 1, "adherence": None}


def test_adherence_uses_the_target_in_force_on_each_day(client):
    client.put("/v1/nutrition/targets", json={"effective_from": "2026-12-01", "kcal": 2000})
    client.put("/v1/nutrition/targets", json={"effective_from": "2026-12-03", "kcal": 2500})
    for day in ("2026-12-01", "2026-12-02", "2026-12-03"):
        log(client, day, [{"name": "x", "kcal": 2000}])
    s = client.get("/v1/nutrition/summary?window_days=4&end=2026-12-03").json()
    adherence = s["nutrients"]["kcal"]["adherence"]
    # 2000/2000, 2000/2000, 2000/2500; Nov 30 has no target and no data.
    assert adherence == {
        "days_evaluated": 3,
        "mean_fraction_of_target": pytest.approx(0.9333, abs=1e-4),
        "days_within_10_percent": 2,
    }
    assert s["nutrients"]["protein_g"]["adherence"] is None

    # Amending a version in place does not create a second one.
    client.put("/v1/nutrition/targets", json={"effective_from": "2026-12-03", "kcal": 2000})
    targets = client.get("/v1/nutrition/targets").json()
    assert [(t["effective_from"], t["kcal"]) for t in targets] == [
        ("2026-12-01", 2000),
        ("2026-12-03", 2000),
    ]


def test_summary_reports_calorie_share_by_provenance(client):
    log(
        client,
        "2026-12-01",
        [
            {"name": "weighed", "kcal": 600},
            {
                "name": "photo guess",
                "kcal": 200,
                "nutrition_source": "ai_estimated",
                "identification_method": "image_estimation",
                "portion_confidence": "low",
                "user_confirmed": False,
            },
        ],
    )
    s = client.get("/v1/nutrition/summary?window_days=1&end=2026-12-01").json()
    assert s["kcal_share_by_source"] == {"ai_estimated": 0.25, "user_entered": 0.75}


def test_dashboard(client):
    client.put("/v1/nutrition/targets", json={"kcal": 2200})
    client.post("/v1/nutrition/meals", json={"items": [{"name": "x", "kcal": 500}]})
    client.post("/v1/observations", json={"kind": "body_weight", "value": 81})
    client.post("/v1/goals", json={"category": "consistency", "title": "4x/week"})
    d = client.get("/v1/dashboard").json()
    assert d["nutrition"]["totals"]["kcal"] == 500 and d["nutrition"]["target"]["kcal"] == 2200
    assert d["latest_body_weight"]["value"] == 81 and len(d["active_goals"]) == 1


# --- external food data -----------------------------------------------------------------

SEARCH = {
    "foods": [
        {
            "fdcId": 175167,
            "description": "Fish, salmon, Atlantic, farmed, raw",
            "dataType": "SR Legacy",
            "foodNutrients": [
                {"nutrientId": 1008, "value": 208},
                {"nutrientId": 1003, "value": 20.4},
                {"nutrientId": 1004, "value": 13.4},
                {"nutrientId": 1005, "value": 0.0},
            ],
        },
        {
            "fdcId": 2684441,
            "description": "Fish, salmon, Atlantic, farm raised, raw",
            "dataType": "Foundation",  # no 1008: falls back to Atwater energy
            "foodNutrients": [
                {"nutrientId": 2047, "value": 197},
                {"nutrientId": 2048, "value": 203},
            ],
        },
        {
            "fdcId": 999,
            "description": "Salmon smoothie",
            "dataType": "Branded",
            "servingSize": 240,
            "servingSizeUnit": "ml",
            "foodNutrients": [],
        },  # per 100 ml: skipped
    ]
}
DETAIL = {
    "fdcId": 175167,
    "description": "Fish, salmon, Atlantic, farmed, raw",
    "dataType": "SR Legacy",
    "foodNutrients": [
        {"nutrient": {"id": 1008}, "amount": 208.0},
        {"nutrient": {"id": 1003}, "amount": 20.42},
    ],
    "foodPortions": [{"gramWeight": 85.0, "amount": 3.0, "modifier": "oz"}],
}


@pytest.fixture
def usda(app):
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.params["api_key"] == "test-key"
        if request.url.path.endswith("/foods/search"):
            return httpx.Response(200, json=SEARCH)
        if request.url.path.endswith("/food/175167"):
            return httpx.Response(200, json=DETAIL)
        if request.url.path.endswith("/food/500"):
            return httpx.Response(500)
        return httpx.Response(404)

    provider = UsdaFoodDataProvider(
        "test-key", "https://fdc.test/v1", httpx.Client(transport=httpx.MockTransport(handler))
    )
    app.dependency_overrides[get_food_data_providers] = lambda: {provider.name: provider}


def test_external_search_normalises_provider_foods(client, usda):
    found = client.get("/v1/nutrition/foods/external?q=salmon").json()
    assert [(f["external_id"], f["kcal"]) for f in found] == [("175167", 208), ("2684441", 203)]
    assert client.get("/v1/nutrition/foods").json() == []  # searching saves nothing


def test_import_is_idempotent_and_logs_as_database_sourced(client, usda):
    body = {"provider": "usda_fdc", "external_id": "175167"}
    food = client.post("/v1/nutrition/foods/import", json=body).json()
    again = client.post("/v1/nutrition/foods/import", json=body).json()
    assert food["id"] == again["id"] and food["source"] == "usda_fdc"
    assert food["servings"] == [{"label": "3 oz", "grams": 85}]
    assert food["fat_g"] is None  # absent at the provider stays unknown

    meal = log(client, "2026-12-01", [{"food_id": food["id"], "serving_label": "3 oz"}])
    assert meal["items"][0]["nutrition_source"] == "food_database"
    assert meal["items"][0]["kcal"] == 176.8


def test_provider_failures_are_recoverable_errors(client, usda):
    missing = client.post(
        "/v1/nutrition/foods/import", json={"provider": "usda_fdc", "external_id": "1"}
    )
    assert missing.status_code == 404
    down = client.post(
        "/v1/nutrition/foods/import", json={"provider": "usda_fdc", "external_id": "500"}
    )
    assert down.status_code == 503 and down.json()["error"]["code"] == "provider_unavailable"


def test_unconfigured_provider_does_not_break_the_app(client):
    r = client.get("/v1/nutrition/foods/external?q=salmon")
    assert r.status_code == 503
    assert client.get("/v1/nutrition/foods/external?q=salmon&provider=nope").status_code == 400
    assert client.post("/v1/nutrition/foods", json={"name": "rice", "kcal": 130}).status_code == 201
