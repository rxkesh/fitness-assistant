"""Turn a description and/or photos of a meal into a draft, review it, and log it.

    uv run python scripts/meal.py "two eggs and toast"
    uv run python scripts/meal.py --photo lunch.jpg --photo side.jpg "at the office"

Needs a running API (`make run`). Photos need FITNESS_INFERENCE_VISION_MODEL.
"""

import argparse
from pathlib import Path

import httpx

from fitness.config import client_headers, client_verify, default_api_url


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("text", nargs="?")
    parser.add_argument("--photo", action="append", default=[], type=Path)
    parser.add_argument("--url", default=default_api_url())
    args = parser.parse_args()
    missing = [str(p) for p in args.photo if not p.expanduser().is_file()]
    if missing:
        raise SystemExit(f"no such photo: {', '.join(missing)}")
    if not args.text and not args.photo:
        raise SystemExit("give a description, --photo, or both")
    args.photo = [p.expanduser() for p in args.photo]
    api = httpx.Client(
        base_url=args.url, timeout=660, headers=client_headers(args.url), verify=client_verify()
    )

    files = [("images", (p.name, p.read_bytes(), "application/octet-stream")) for p in args.photo]
    data = {"text": args.text} if args.text else {}
    try:
        r = api.post("/v1/nutrition/meal-drafts", data=data, files=files or None)
    except httpx.ConnectError:
        raise SystemExit(f"cannot reach the API at {args.url}; start it with `make run`") from None
    if r.status_code != 201:
        raise SystemExit(f"{r.status_code}: {r.json().get('error', {}).get('message', r.text)}")
    draft = r.json()
    if draft["status"] != "ready":
        raise SystemExit(f"draft {draft['id']} {draft['status']}: {draft['error']}")

    print(
        f"\n{draft['name'] or 'Meal'} ({draft['meal_type'] or 'no type'}), read by {draft['model']}\n"
    )
    for item in draft["items"]:
        source = "estimate" if item["nutrition_source"] == "ai_estimated" else "your catalog"
        flags = f"  !! {', '.join(item['flags'])}" if item["flags"] else ""
        print(f"  {item['name']:<38} {item['quantity_g'] or 0:>6.0f} g {item['kcal'] or 0:>6.0f} kcal"
              f"  [{source}, portion {item['portion_confidence']}]{flags}")  # fmt: skip
        if item["assumptions"]:
            print(f"      {item['assumptions']}")
    totals = draft["totals"]
    print(f"\n  total: {totals['kcal']} kcal, protein {totals['protein_g']} g, "
          f"carbs {totals['carbs_g']} g, fat {totals['fat_g']} g")  # fmt: skip
    for question in draft["questions"]:
        print(f"  ? {question}")

    if input("\nLog this meal? [y/N] ").strip().lower() == "y":
        meal = api.post(f"/v1/nutrition/meal-drafts/{draft['id']}/confirm").json()
        print(f"logged as meal {meal['id']}")
    else:
        api.delete(f"/v1/nutrition/meal-drafts/{draft['id']}")
        print("discarded (edit instead with PATCH /v1/nutrition/meal-drafts/{id})")


if __name__ == "__main__":
    main()
