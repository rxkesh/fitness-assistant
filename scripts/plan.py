"""Draft a meal plan, look at it, and optionally activate it and get a shopping list.

    uv run python scripts/plan.py                       # 7 days from tomorrow
    uv run python scripts/plan.py --days 3 "quick dinners, I meal prep on Sunday"

Needs a running API (`make run`) and a loaded model. Drafting takes a minute or two.
"""

import argparse
from datetime import date, timedelta

import httpx

from fitness.config import client_headers, client_verify, default_api_url


def fail(r: httpx.Response) -> None:
    raise SystemExit(f"{r.status_code}: {r.json().get('error', {}).get('message', r.text)}")


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("notes", nargs="?", help="anything to steer it")
    parser.add_argument("--days", type=int, default=7)
    parser.add_argument(
        "--start", type=date.fromisoformat, default=date.today() + timedelta(days=1)
    )
    parser.add_argument("--url", default=default_api_url())
    args = parser.parse_args()
    api = httpx.Client(
        base_url=args.url, timeout=1500, headers=client_headers(args.url), verify=client_verify()
    )

    body = {"start_date": args.start.isoformat(), "days": args.days, "notes": args.notes}
    print("Drafting (this waits for the model)...")
    try:
        r = api.post("/v1/meal-plans/generate", json=body)
    except httpx.ConnectError:
        raise SystemExit(f"cannot reach the API at {args.url}; start it with `make run`") from None
    if r.status_code != 201:
        fail(r)
    plan = r.json()

    print(f"\n{plan['name']} (draft, by {plan['model']})\n")
    for day in plan["days"]:
        totals, target = day["totals"], day["target"]
        against = f" of {target['kcal']:.0f}" if target and target["kcal"] else ""
        print(f"{date.fromisoformat(day['date']):%a %d %b}  {totals['kcal'] or 0:.0f}{against} kcal, "
              f"{totals['protein_g'] or 0:.0f} g protein")  # fmt: skip
        for e in day["entries"]:
            print(
                f"    {e['slot']:<10}{e['recipe_name']} x{e['servings']:g}  ({e['kcal'] or 0:.0f} kcal)"
            )
    for issue in plan["issues"]:
        print(f"  {'STOP' if issue['severity'] == 'blocker' else 'note'}: {issue['message']}")
    for note in plan["generation_notes"]:
        print(f"  note: {note['message']}")

    blocked = any(i["severity"] == "blocker" for i in plan["issues"])
    if blocked:
        print("\nThis draft goes against an allergy or diet, so it was left as a draft.")
        return
    if input("\nActivate this plan and make a shopping list? [y/N] ").strip().lower() != "y":
        if input("Discard the draft? [y/N] ").strip().lower() == "y":
            api.delete(f"/v1/meal-plans/{plan['id']}")
            print("Discarded.")
        return
    r = api.patch(f"/v1/meal-plans/{plan['id']}", json={"status": "active"})
    if r.status_code != 200:
        fail(r)
    r = api.post(f"/v1/meal-plans/{plan['id']}/shopping-list")
    if r.status_code != 201:
        fail(r)
    print("\nActive. Shopping list:")
    for item in r.json()["items"]:
        print(f"  [ ] {item['name']}: {item['quantity_g']:.0f} g")


if __name__ == "__main__":
    main()
