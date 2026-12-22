"""Talk to the agent from a terminal, against a running API (`make run`).

    uv run python scripts/chat.py [coach|nutrition|training] [--url URL]

Each turn shows the tools the agent used, its reply, and any change it proposes; you
approve or reject each proposal. Nothing is written without your yes.
"""

import argparse
import json

import httpx

from fitness.config import client_headers, client_verify, default_api_url


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("workflow", nargs="?", default="coach")
    parser.add_argument("--url", default=default_api_url())
    args = parser.parse_args()
    api = httpx.Client(
        base_url=args.url, timeout=660, headers=client_headers(args.url), verify=client_verify()
    )

    session = api.post("/v1/agent/sessions", json={"workflow": args.workflow})
    session.raise_for_status()
    sid = session.json()["id"]
    print(f"{args.workflow} session {sid}. Empty line or Ctrl-D to quit.\n")

    while True:
        try:
            message = input("you> ").strip()
        except EOFError:
            break
        if not message:
            break
        r = api.post(f"/v1/agent/sessions/{sid}/runs", json={"message": message})
        if r.status_code != 200:
            print(f"  ! {r.status_code}: {r.json().get('error', {}).get('message', r.text)}\n")
            continue
        run = r.json()
        for step in run["steps"]:
            mark = "ok" if step["ok"] else f"refused: {json.dumps(step['error'])[:200]}"
            print(f"  · {step['tool']}  [{mark}]")
        if run["status"] != "completed":
            print(f"  ! run {run['status']}: {run['error']}")
        print(f"\nagent> {run['reply']}\n")
        for action in run["actions"]:
            if action["status"] != "proposed":
                continue
            print(f"  PROPOSED: {action['summary']}")
            print(f"    {json.dumps(action['arguments'])[:600]}")
            answer = input("  approve? [y/N] ").strip().lower()
            verb = "approve" if answer == "y" else "reject"
            done = api.post(f"/v1/actions/{action['id']}/{verb}").json()
            print(f"    -> {done.get('status')} {done.get('error') or ''}\n")


if __name__ == "__main__":
    main()
