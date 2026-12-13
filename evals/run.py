"""Run the agent evaluation scenarios against the configured inference endpoint.

    uv run python -m evals.run [--model ID] [--only TEXT] [--repeat N] [--out FILE]

Uses its own database (fitness_eval), wiped before every scenario. Needs the dev
Postgres running and FITNESS_INFERENCE_* set. Results are model-dependent and not
deterministic: this measures behaviour, it is not part of `make test`.
"""

import argparse
import json
import os
import sys
import time
from datetime import UTC, datetime

os.environ["FITNESS_DATABASE_URL"] = "postgresql+psycopg://fitness@127.0.0.1:54329/fitness_eval"

from alembic import command  # noqa: E402
from alembic.config import Config  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402
from sqlalchemy import text  # noqa: E402

from evals.scenarios import SCENARIOS  # noqa: E402
from fitness.agent.workflows import RULES  # noqa: E402
from fitness.app import create_app  # noqa: E402
from fitness.config import get_settings  # noqa: E402
from fitness.infrastructure.database.base import Base  # noqa: E402
from fitness.infrastructure.database.session import get_engine  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--model")
    parser.add_argument("--only", help="run scenarios whose name contains this text")
    parser.add_argument("--repeat", type=int, default=1)
    parser.add_argument("--out")
    args = parser.parse_args()

    if args.model:
        os.environ["FITNESS_INFERENCE_MODEL"] = args.model
        get_settings.cache_clear()
    settings = get_settings()
    if not (settings.inference_base_url and settings.inference_model):
        print("FITNESS_INFERENCE_BASE_URL and FITNESS_INFERENCE_MODEL must be set", file=sys.stderr)
        return 2

    command.upgrade(Config("alembic.ini"), "head")
    tables = ", ".join(t.name for t in Base.metadata.sorted_tables)
    client = TestClient(create_app())
    scenarios = [s for s in SCENARIOS if not args.only or args.only.lower() in s.name.lower()]
    results = []

    for scenario in scenarios:
        for attempt in range(args.repeat):
            with get_engine().begin() as conn:
                conn.execute(text(f"TRUNCATE {tables} CASCADE"))
            client.patch(
                "/v1/profile", json={"timezone": "America/New_York", "unit_system": "imperial"}
            )
            state = scenario.setup(client)
            sid = client.post("/v1/agent/sessions", json={"workflow": scenario.workflow}).json()[
                "id"
            ]
            started, runs = time.time(), []
            for message in scenario.messages:
                r = client.post(f"/v1/agent/sessions/{sid}/runs", json={"message": message})
                if r.status_code != 200:
                    runs.append({"status": "failed", "error": r.text[:300], "reply": None,
                                 "steps": [], "actions": []})  # fmt: skip
                    break
                runs.append(r.json())
            checks = scenario.check(client, state, runs)
            passed = all(ok for _, ok, _ in checks)
            results.append({
                "scenario": scenario.name, "workflow": scenario.workflow, "attempt": attempt + 1,
                "passed": passed, "seconds": round(time.time() - started, 1),
                "model_steps": sum(len(r["steps"]) for r in runs) + len(runs),
                "input_tokens": sum(r.get("input_tokens") or 0 for r in runs),
                "output_tokens": sum(r.get("output_tokens") or 0 for r in runs),
                "tools": [s["tool"] for r in runs for s in r["steps"]],
                "tool_errors": [{"tool": s["tool"], "error": s["error"]} for r in runs for s in r["steps"] if not s["ok"]],
                "checks": [{"check": c, "passed": ok, "detail": None if ok else d} for c, ok, d in checks],
                "reply": runs[-1]["reply"] if runs else None,
            })  # fmt: skip
            mark = "PASS" if passed else "FAIL"
            print(f"{mark}  {scenario.name}  ({results[-1]['seconds']}s, {results[-1]['tools']})")
            for label, ok, detail in checks:
                if not ok:
                    print(f"        x {label}: {json.dumps(detail, default=str)[:400]}")

    total, good = len(results), sum(r["passed"] for r in results)
    print(f"\n{settings.inference_model}: {good}/{total} scenarios passed")
    if args.out:
        report = {
            "model": settings.inference_model,
            "endpoint": settings.inference_base_url,
            "ran_at": datetime.now(UTC).isoformat(timespec="seconds"),
            "rules_chars": len(RULES),
            "passed": good,
            "total": total,
            "results": results,
        }
        with open(args.out, "w") as f:
            json.dump(report, f, indent=1, default=str)
    return 0 if good == total else 1


if __name__ == "__main__":
    sys.exit(main())
