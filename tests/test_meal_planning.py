import pytest

from fitness.integrations.inference.fake import FakeInferenceProvider
from fitness.integrations.inference.provider import AssistantTurn, ToolCall
from fitness.integrations.inference.registry import get_inference_provider

R, P, S, N = "/v1/recipes", "/v1/meal-plans", "/v1/shopping-lists", "/v1/nutrition"


def food(client, name="Chicken breast", kcal=165, protein=31, carbs=0, fat=3.6):
    r = client.post(f"{N}/foods", json={"name": name, "kcal": kcal, "protein_g": protein,
                                        "carbs_g": carbs, "fat_g": fat})  # fmt: skip
    assert r.status_code == 201, r.text
    return r.json()["id"]


def recipe(client, name="Chicken and rice", servings=2, ingredients=None, **extra):
    if ingredients is None:
        ingredients = [
            {"food_id": food(client), "quantity_g": 400},
            {"name": "White rice, cooked", "quantity_g": 300, "kcal": 390, "protein_g": 8,
             "carbs_g": 84, "fat_g": 1},
            {"name": "Olive oil", "quantity_g": 10, "kcal": 88, "protein_g": 0, "carbs_g": 0,
             "fat_g": 10},
        ]  # fmt: skip
    r = client.post(R, json={"name": name, "servings": servings, "ingredients": ingredients,
                             **extra})  # fmt: skip
    assert r.status_code == 201, r.text
    return r.json()


def plan(client, entries, **extra):
    r = client.post(P, json={"entries": entries, **extra})
    assert r.status_code == 201, r.text
    return r.json()


def prefer(client, kind, value):
    assert (
        client.post("/v1/profile/preferences", json={"kind": kind, "value": value}).status_code
        == 201
    )


# --- recipes --------------------------------------------------------------------------


def test_recipe_nutrition_is_computed_from_ingredients(client):
    made = recipe(client, instructions=["Cook rice", " ", "Fry chicken"], tags=["Dinner", "dinner"])
    # 400 g chicken at 165 kcal/100 g = 660, plus 390 and 88.
    assert made["totals"]["kcal"] == 1138
    assert made["per_serving"]["kcal"] == 569
    assert made["per_serving"]["protein_g"] == 66
    assert made["totals"]["incomplete"] == ["fiber_g"]  # unknown, not zero
    assert [i["nutrition_source"] for i in made["ingredients"]] == ["catalog", "entered", "entered"]
    assert made["instructions"] == ["Cook rice", "Fry chicken"] and made["tags"] == ["dinner"]
    assert made["estimated_kcal_share"] == 0 and made["source"] == "user"


def test_changing_a_catalog_food_changes_the_recipe(client):
    chicken = food(client)
    made = recipe(client, ingredients=[{"food_id": chicken, "quantity_g": 200}], servings=1)
    assert made["totals"]["kcal"] == 330
    other = food(client, "Chicken thigh", kcal=209)
    r = client.put(f"{R}/{made['id']}", json={"name": "Thighs", "servings": 1,
                                             "ingredients": [{"food_id": other, "quantity_g": 200}]})  # fmt: skip
    assert r.json()["totals"]["kcal"] == 418 and r.json()["name"] == "Thighs"


def test_invalid_recipes_are_refused(client, bob):
    assert client.post(R, json={"name": "x", "ingredients": []}).status_code == 422
    # A free ingredient needs calories; a catalog one must not carry numbers.
    bad = [{"name": "Rice", "quantity_g": 100}]
    assert client.post(R, json={"name": "x", "ingredients": bad}).status_code == 422
    bad = [{"food_id": food(client), "quantity_g": 100, "kcal": 5}]
    assert client.post(R, json={"name": "x", "ingredients": bad}).status_code == 422
    # Someone else's food cannot be used.
    theirs = [{"food_id": food(bob), "quantity_g": 100}]
    assert client.post(R, json={"name": "x", "ingredients": theirs}).status_code == 404


def test_recipes_are_private_and_searchable(client, bob):
    made = recipe(client)
    recipe(client, "Oatmeal", ingredients=[{"name": "Oats", "quantity_g": 80, "kcal": 300}])
    assert bob.get(R).json() == []
    assert bob.get(f"{R}/{made['id']}").status_code == 404
    assert bob.delete(f"{R}/{made['id']}").status_code == 404
    assert [r["name"] for r in client.get(R, params={"q": "oat"}).json()] == ["Oatmeal"]


def test_logging_a_recipe_records_a_meal_with_provenance(client):
    made = recipe(client)
    r = client.post(f"{R}/{made['id']}/log", json={"servings": 1, "meal_type": "dinner"},
                    headers={"Idempotency-Key": "k1"})  # fmt: skip
    assert r.status_code == 201, r.text
    meal = r.json()
    assert meal["name"] == "Chicken and rice" and meal["totals"]["kcal"] == 569
    by_name = {i["name"]: i for i in meal["items"]}
    assert by_name["Chicken breast"]["quantity_g"] == 200
    assert (
        by_name["Chicken breast"]["nutrition_source"] == "user_entered"
    )  # the user's catalog food
    assert by_name["Olive oil"]["kcal"] == 44
    assert {i["identification_method"] for i in meal["items"]} == {"saved_meal"}
    # Retrying does not log it twice.
    client.post(f"{R}/{made['id']}/log", json={"servings": 1}, headers={"Idempotency-Key": "k1"})
    assert len(client.get(f"{N}/meals").json()) == 1


def test_allergy_and_diet_conflicts_are_flagged(client):
    prefer(client, "allergy", "peanuts")
    prefer(client, "dietary_restriction", "vegetarian")
    prefer(client, "food_dislike", "rice")  # a dislike is not a conflict
    made = recipe(client, ingredients=[
        {"food_id": food(client), "quantity_g": 100},
        {"name": "Peanut butter", "quantity_g": 30, "kcal": 180},
        {"name": "Rice", "quantity_g": 100, "kcal": 130},
        {"name": "Coconut milk", "quantity_g": 100, "kcal": 200},
    ])  # fmt: skip
    found = {(c["kind"], c["ingredient"]) for c in made["conflicts"]}
    assert found == {("allergy", "Peanut butter"), ("dietary_restriction", "Chicken breast")}


# --- plans ----------------------------------------------------------------------------


def test_a_plan_computes_days_against_targets(client):
    client.put(
        f"{N}/targets", json={"effective_from": "2026-12-01", "kcal": 2000, "protein_g": 150}
    )
    made = recipe(client)
    oats = recipe(
        client, "Oatmeal", 1, [{"name": "Oats", "quantity_g": 80, "kcal": 300, "protein_g": 10}]
    )
    got = plan(client, [
        {"date": "2026-12-14", "slot": "breakfast", "recipe_id": oats["id"]},
        {"date": "2026-12-14", "slot": "dinner", "recipe_id": made["id"], "servings": 1.5},
        {"date": "2026-12-16", "slot": "dinner", "recipe_id": made["id"], "servings": 3},
    ])  # fmt: skip
    assert got["status"] == "active" and got["start_date"] == "2026-12-14"
    assert [d["date"] for d in got["days"]] == ["2026-12-14", "2026-12-15", "2026-12-16"]
    monday, tuesday, wednesday = got["days"]
    assert monday["totals"]["kcal"] == 300 + 853.5
    assert monday["kcal_fraction_of_target"] == 0.577
    assert tuesday["entries"] == [] and tuesday["kcal_fraction_of_target"] is None
    assert wednesday["totals"]["kcal"] == 1707 and wednesday["totals"]["protein_g"] == 198
    codes = [(i["code"], i["date"]) for i in got["issues"]]
    # Monday is short on calories and protein; Wednesday is 15% under on calories only.
    assert ("kcal_off_target", "2026-12-14") in codes and (
        "protein_below_target",
        "2026-12-14",
    ) in codes
    assert ("kcal_off_target", "2026-12-16") in codes
    assert ("protein_below_target", "2026-12-16") not in codes
    # An empty day is not an issue, and planning records nothing as eaten.
    assert all(i["date"] != "2026-12-15" for i in got["issues"])
    assert client.get(f"{N}/meals").json() == []


def test_fitting_scales_portions_to_the_target(client):
    client.put(f"{N}/targets", json={"effective_from": "2026-12-01", "kcal": 2000})
    made = recipe(client)
    got = plan(client, [
        {"date": "2026-12-14", "slot": "lunch", "recipe_id": made["id"]},
        {"date": "2026-12-14", "slot": "dinner", "recipe_id": made["id"]},
    ])  # fmt: skip
    assert got["days"][0]["totals"]["kcal"] == 1138
    fitted = client.post(f"{P}/{got['id']}/fit").json()
    day = fitted["days"][0]
    assert [e["servings"] for e in day["entries"]] == [1.75, 1.75]
    assert abs(day["kcal_fraction_of_target"] - 1) <= 0.1
    assert not [i for i in fitted["issues"] if i["code"] == "kcal_off_target"]


def test_plans_are_limited_and_private(client, bob):
    made = recipe(client)
    entry = {"slot": "dinner", "recipe_id": made["id"]}
    r = client.post(
        P, json={"entries": [{**entry, "date": "2026-12-01"}, {**entry, "date": "2026-12-15"}]}
    )
    assert r.status_code == 400 and "14 days" in r.json()["error"]["message"]
    got = plan(client, [{**entry, "date": "2026-12-14"}])
    assert bob.get(f"{P}/{got['id']}").status_code == 404
    assert bob.get(P).json() == []
    # Another user's recipe cannot be planned.
    assert bob.post(P, json={"entries": [{**entry, "date": "2026-12-14"}]}).status_code == 404


def test_a_conflicting_plan_cannot_be_activated_unnoticed(client):
    made = recipe(
        client, "Satay", ingredients=[{"name": "Peanut sauce", "quantity_g": 50, "kcal": 150}]
    )
    prefer(client, "allergy", "peanut")
    got = plan(
        client, [{"date": "2026-12-14", "slot": "dinner", "recipe_id": made["id"]}], status="draft"
    )
    assert [i["severity"] for i in got["issues"] if i["code"] == "allergen_conflict"] == ["blocker"]
    r = client.patch(f"{P}/{got['id']}", json={"status": "active"})
    assert r.status_code == 409 and "Peanut sauce" in r.json()["error"]["message"]
    r = client.patch(
        f"{P}/{got['id']}", params={"acknowledge_conflicts": True}, json={"status": "active"}
    )
    assert r.status_code == 200 and r.json()["status"] == "active"


def test_editing_entries(client):
    made = recipe(client)
    oats = recipe(client, "Oatmeal", 1, [{"name": "Oats", "quantity_g": 80, "kcal": 300}])
    got = plan(client, [{"date": "2026-12-14", "slot": "dinner", "recipe_id": made["id"]}])
    got = client.post(f"{P}/{got['id']}/entries", json={"date": "2026-12-16", "slot": "breakfast",
                                                       "recipe_id": oats["id"]}).json()  # fmt: skip
    assert got["end_date"] == "2026-12-16"
    entry = got["days"][0]["entries"][0]["id"]
    got = client.patch(
        f"{P}/{got['id']}/entries/{entry}", json={"recipe_id": oats["id"], "servings": 2}
    ).json()
    assert got["days"][0]["entries"][0]["recipe_name"] == "Oatmeal"
    assert got["days"][0]["totals"]["kcal"] == 600
    last = got["days"][2]["entries"][0]["id"]
    got = client.delete(f"{P}/{got['id']}/entries/{last}").json()
    assert got["end_date"] == "2026-12-14" and len(got["days"]) == 1


def test_eating_a_planned_meal_logs_it_once(client):
    made = recipe(client)
    got = plan(
        client, [{"date": "2026-12-14", "slot": "dinner", "recipe_id": made["id"], "servings": 1.5}]
    )
    entry = got["days"][0]["entries"][0]["id"]
    first = client.post(f"{P}/{got['id']}/entries/{entry}/log")
    assert first.status_code == 201, first.text
    assert first.json()["totals"]["kcal"] == 853.5 and first.json()["meal_type"] == "dinner"
    again = client.post(f"{P}/{got['id']}/entries/{entry}/log")
    assert again.json()["id"] == first.json()["id"]
    assert len(client.get(f"{N}/meals").json()) == 1
    got = client.get(f"{P}/{got['id']}").json()
    assert got["days"][0]["entries"][0]["meal_id"] == first.json()["id"]
    # What was eaten is a record; the plan entry can no longer be rewritten.
    assert client.patch(f"{P}/{got['id']}/entries/{entry}", json={"servings": 3}).status_code == 409


def test_a_recipe_in_a_plan_is_archived_not_deleted(client):
    made = recipe(client)
    got = plan(client, [{"date": "2026-12-14", "slot": "dinner", "recipe_id": made["id"]}])
    assert client.delete(f"{R}/{made['id']}").json() == {"result": "archived"}
    assert client.get(R).json() == []
    assert (
        client.get(f"{P}/{got['id']}").json()["days"][0]["entries"][0]["recipe_name"]
        == made["name"]
    )
    r = client.post(f"{P}/{got['id']}/entries", json={"date": "2026-12-15", "slot": "dinner",
                                                     "recipe_id": made["id"]})  # fmt: skip
    assert r.status_code == 400
    client.delete(f"{P}/{got['id']}")
    assert client.delete(f"{R}/{made['id']}").json() == {"result": "deleted"}


# --- shopping -------------------------------------------------------------------------


def test_shopping_list_adds_up_what_is_left_to_eat(client, bob):
    made = recipe(client)  # 2 servings: 400 g chicken, 300 g rice, 10 g oil
    got = plan(client, [
        {"date": "2026-12-14", "slot": "lunch", "recipe_id": made["id"], "servings": 1},
        {"date": "2026-12-14", "slot": "dinner", "recipe_id": made["id"], "servings": 2},
        {"date": "2026-12-15", "slot": "dinner", "recipe_id": made["id"], "servings": 1},
    ])  # fmt: skip
    eaten = got["days"][1]["entries"][0]["id"]
    client.post(f"{P}/{got['id']}/entries/{eaten}/log")
    r = client.post(f"{P}/{got['id']}/shopping-list")
    assert r.status_code == 201, r.text
    items = {i["name"]: i for i in r.json()["items"]}
    assert items["Chicken breast"]["quantity_g"] == 600  # three servings left
    assert items["White rice, cooked"]["quantity_g"] == 450
    assert items["Olive oil"]["used_in"] == ["Chicken and rice"]
    list_id, oil = r.json()["id"], items["Olive oil"]["id"]
    got = client.patch(f"{S}/{list_id}/items/{oil}", json={"checked": True}).json()
    assert [i["checked"] for i in got["items"] if i["name"] == "Olive oil"] == [True]
    got = client.post(f"{S}/{list_id}/items", json={"name": "Paper towels"}).json()
    assert got["items"][-1]["quantity_g"] is None
    assert bob.get(f"{S}/{list_id}").status_code == 404
    assert client.delete(f"{S}/{list_id}").status_code == 204


# --- generation -----------------------------------------------------------------------

CURRY = {
    "name": "Chickpea curry", "servings": 4, "minutes": 30,
    "ingredients": [
        {"name": "Chickpeas, canned", "quantity_g": 800, "kcal": 1100, "protein_g": 60, "carbs_g": 180, "fat_g": 20},
        {"name": "Coconut milk", "quantity_g": 400, "kcal": 760, "protein_g": 8, "carbs_g": 12, "fat_g": 80},
    ],
    "steps": ["Simmer everything"],
}  # fmt: skip
OATS = {
    "name": "Overnight oats", "servings": 1,
    "ingredients": [{"name": "Oats", "quantity_g": 80, "kcal": 300, "protein_g": 10, "carbs_g": 54, "fat_g": 5}],
}  # fmt: skip


def reply(recipes, meals, tokens=800):
    call = ToolCall("c1", "report_meal_plan", {"recipes": recipes, "meals": meals})
    return AssistantTurn(content=None, tool_calls=[call], model="fake-27b", output_tokens=tokens)


def meals_for(days, **slots):
    return [
        {"day": d, "slot": s, "recipe": r} for d in range(1, days + 1) for s, r in slots.items()
    ]


@pytest.fixture
def model(app):
    def install(*script):
        fake = FakeInferenceProvider(list(script))
        app.dependency_overrides[get_inference_provider] = lambda: fake
        return fake

    return install


def generate(client, **body):
    return client.post(f"{P}/generate", json={"start_date": "2026-12-14", "days": 2,
                                             "slots": ["breakfast", "dinner"], **body})  # fmt: skip


def test_generation_makes_a_draft_from_stored_facts(client, model):
    client.put(
        f"{N}/targets", json={"effective_from": "2026-12-01", "kcal": 2000, "protein_g": 120}
    )
    prefer(client, "allergy", "peanuts")
    prefer(client, "food_context", "shops at Trader Joe's")
    recipe(client)  # a saved recipe the model may reuse by name
    fake = model(reply([CURRY, OATS], [
        *meals_for(2, breakfast="Overnight oats", dinner="Chickpea curry"),
        {"day": 2, "slot": "dinner", "recipe": "chicken and rice"},
    ]))  # fmt: skip
    r = generate(client, notes="quick dinners please")
    assert r.status_code == 201, r.text
    got = r.json()
    assert (
        got["status"] == "draft" and got["source"] == "ai_generated" and got["model"] == "fake-27b"
    )
    assert [len(d["entries"]) for d in got["days"]] == [2, 3]
    # Day 1 was 765 kcal as proposed; portions were scaled toward 2000 (capped at double).
    assert got["days"][0]["entries"][0]["servings"] == 2
    codes = {n["code"] for n in got["generation_notes"]}
    assert {"portions_scaled", "estimated_nutrition"} <= codes
    # The model was told the stored facts, and asked for a tool call.
    sent = fake.calls[0]["messages"][1]["content"]
    assert "peanuts" in sent and "Trader Joe's" in sent and '"kcal": 2000' in sent
    assert "Chicken and rice" in sent and "quick dinners please" in sent
    assert fake.calls[0]["require_tool"] is True
    # New recipes are marked as estimates; nothing is eaten or active.
    made = {x["name"]: x for x in client.get(R).json()}
    assert made["Chickpea curry"]["source"] == "ai_generated"
    assert made["Chickpea curry"]["estimated_kcal_share"] == 1
    assert client.get(f"{N}/meals").json() == []
    assert client.get(P, params={"status": "active"}).json() == []


def test_generation_sends_allergens_back_to_be_fixed(client, model):
    prefer(client, "allergy", "tree nuts")
    nutty = {**OATS, "ingredients": [*OATS["ingredients"],
             {"name": "Chopped walnuts", "quantity_g": 20, "kcal": 130, "protein_g": 3, "carbs_g": 3, "fat_g": 13}]}  # fmt: skip
    meals = meals_for(2, breakfast="Overnight oats", dinner="Chickpea curry")
    fake = model(reply([CURRY, nutty], meals), reply([CURRY, OATS], meals))
    got = generate(client).json()
    assert len(fake.calls) == 2
    told = fake.calls[1]["messages"][-1]["content"]
    assert "Chopped walnuts" in told and "tree nuts" in told
    assert not [i for i in got["issues"] if i["severity"] == "blocker"]
    assert "Chopped walnuts" not in str(client.get(R).json())


def test_generation_that_never_fixes_a_conflict_stays_blocked(client, model):
    prefer(client, "dietary_restriction", "vegan")
    eggs = {**OATS, "name": "Scramble", "ingredients": [
        {"name": "Eggs", "quantity_g": 150, "kcal": 215, "protein_g": 19, "carbs_g": 1, "fat_g": 15}]}  # fmt: skip
    bad = reply([eggs], meals_for(2, breakfast="Scramble", dinner="Scramble"))
    model(bad, bad, bad)
    got = generate(client).json()
    assert got["status"] == "draft"
    assert {i["code"] for i in got["issues"] if i["severity"] == "blocker"} == {"diet_conflict"}
    assert "constraint_conflicts" in {n["code"] for n in got["generation_notes"]}
    assert client.patch(f"{P}/{got['id']}", json={"status": "active"}).status_code == 409


def test_generation_drops_meals_it_cannot_use_and_says_so(client, model):
    model(*[reply([OATS], [
        {"day": 1, "slot": "breakfast", "recipe": "Overnight oats"},
        {"day": 1, "slot": "dinner", "recipe": "Mystery stew"},
    ])] * 3)  # fmt: skip
    got = generate(client).json()
    assert [len(d["entries"]) for d in got["days"]] == [1]
    notes = {n["code"]: n["message"] for n in got["generation_notes"]}
    assert notes["slots_unfilled"].startswith("3 ") and "meals_dropped" in notes
    assert "no_target" in notes


def test_generation_uses_catalog_numbers_for_exact_matches(client, model):
    food(client, "Oats", kcal=380, protein=13, carbs=67, fat=7)
    model(reply([OATS], meals_for(1, breakfast="Overnight oats")))
    generate(client, days=1, slots=["breakfast"])
    made = client.get(R).json()[0]
    assert made["ingredients"][0]["nutrition_source"] == "catalog"
    assert made["totals"]["kcal"] == 304 and made["estimated_kcal_share"] == 0


def test_generation_failures_leave_nothing_behind(client, model, app):
    model(AssistantTurn(content="I cannot do that."), AssistantTurn(content="Sorry."),
          reply([], [], tokens=9000))  # fmt: skip
    r = generate(client)
    assert r.status_code == 400
    assert client.get(P).json() == [] and client.get(R).json() == []
    app.dependency_overrides[get_inference_provider] = lambda: None
    assert generate(client).status_code == 503


def test_discarding_a_generated_draft_removes_its_untouched_recipes(client, model):
    model(reply([CURRY, OATS], meals_for(1, breakfast="Overnight oats", dinner="Chickpea curry")))
    got = generate(client, days=1).json()
    oats = next(x for x in client.get(R).json() if x["name"] == "Overnight oats")
    # Editing a recipe makes it the user's own, so it survives.
    client.put(f"{R}/{oats['id']}", json={"name": "My oats", "servings": 1,
                                         "ingredients": [{"name": "Oats", "quantity_g": 90, "kcal": 340}]})  # fmt: skip
    assert client.delete(f"{P}/{got['id']}").status_code == 204
    assert [x["name"] for x in client.get(R).json()] == ["My oats"]


# --- agent ----------------------------------------------------------------------------

A = "/v1/agent"


def call(name, arguments):
    return AssistantTurn(content=None, tool_calls=[ToolCall("x", name, arguments)])


def chat(client, text="plan my meals"):
    sid = client.post(f"{A}/sessions", json={"workflow": "nutrition"}).json()["id"]
    r = client.post(f"{A}/sessions/{sid}/runs", json={"message": text})
    assert r.status_code == 200, r.text
    return r.json()


def test_agent_drafts_a_plan_but_activating_needs_approval(client, model):
    fake = model(
        call("draft_meal_plan", {"start_date": "2026-12-14", "days": 1, "slots": ["breakfast"]}),
        reply([OATS], meals_for(1, breakfast="Overnight oats")),  # the nested drafting call
        lambda messages: call("activate_meal_plan", {"plan_id": client.get(P).json()[0]["id"]}),
        AssistantTurn(content="Drafted; activation is waiting for you."),
    )
    chat(client)
    assert len(fake.calls) == 4
    draft = client.get(P).json()[0]
    assert draft["status"] == "draft"  # proposed, not done
    pending = client.get("/v1/actions", params={"status": "proposed"}).json()
    assert [a["tool_name"] for a in pending] == ["activate_meal_plan"]
    assert client.post(f"/v1/actions/{pending[0]['id']}/approve").status_code == 200
    assert client.get(P).json()[0]["status"] == "active"
    # Today's dashboard only shows meals from active plans, and none are eaten.
    assert client.get("/v1/dashboard").json()["meals_planned_today"] == []


def test_agent_cannot_activate_past_an_allergy(client, model):
    prefer(client, "allergy", "peanut")
    made = recipe(
        client, "Satay", ingredients=[{"name": "Peanut sauce", "quantity_g": 50, "kcal": 150}]
    )
    got = plan(
        client, [{"date": "2026-12-14", "slot": "dinner", "recipe_id": made["id"]}], status="draft"
    )
    model(
        call("activate_meal_plan", {"plan_id": got["id"]}), AssistantTurn(content="It was refused.")
    )
    chat(client)
    assert client.get("/v1/actions", params={"status": "proposed"}).json() == []
    assert client.get(f"{P}/{got['id']}").json()["status"] == "draft"


def test_agent_recipe_numbers_are_estimates_unless_the_user_gave_them(client, model):
    model(
        call(
            "save_recipe",
            {
                "name": "Shake",
                "servings": 1,
                "ingredients": [
                    {
                        "name": "Whey",
                        "quantity_g": 30,
                        "kcal": 120,
                        "protein_g": 24,
                        "numbers_from_user": True,
                    },
                    {"name": "Banana", "quantity_g": 120, "kcal": 105},
                ],
            },
        ),  # fmt: skip
        AssistantTurn(content="Proposed."),
    )
    chat(client, "save my shake")
    assert client.get(R).json() == []
    pending = client.get("/v1/actions", params={"status": "proposed"}).json()
    client.post(f"/v1/actions/{pending[0]['id']}/approve")
    made = client.get(R).json()[0]
    assert [i["nutrition_source"] for i in made["ingredients"]] == ["entered", "estimated"]
    assert made["estimated_kcal_share"] == round(105 / 225, 3)
