"""Run the proactive checks once for every user: `python -m fitness.proactive`.

For a cron job or systemd timer when the API's own scheduler is switched off.
"""

from fitness.infrastructure.database.session import get_sessionmaker
from fitness.integrations.inference.registry import get_background_inference_provider
from fitness.proactive import service


def main() -> None:
    with get_sessionmaker()() as db:
        created = service.run_all(db, get_background_inference_provider())
    print(f"{created} new notice(s)")


if __name__ == "__main__":
    main()
