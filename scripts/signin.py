"""Sign the bundled scripts in to fitness through R2P (needed once fitness runs behind it).

    uv run python scripts/signin.py [--name NAME]

Needs FITNESS_CLIENT_URL in .env (e.g. https://r2p-shamu.local/apps/fitness), and
FITNESS_CLIENT_CA_FILE when this machine does not trust R2P's browser root. Prints a
code and a link: open it where you are signed in to R2P, check the app is "fitness",
choose how long it stays signed in, and Allow. The token goes to FITNESS_CLIENT_TOKEN_FILE
(.dev/client-token, mode 600) and is never shown. Revoke it on R2P's page, under API
tokens, where it is listed under its name.
"""

import argparse
import sys

import httpx

from fitness.client_signin import SignInError, gateway_origin, save_token, sign_in
from fitness.config import client_verify, get_settings


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--name", help="how the token is listed on R2P's page")
    args = parser.parse_args()
    settings = get_settings()
    if not settings.client_url:
        sys.exit("set FITNESS_CLIENT_URL in .env, e.g. https://r2p-shamu.local/apps/fitness")

    def show(code: str, link: str) -> None:
        print(f"\n  Code: {code}\n  Open: {link}\n")
        print("Approve it there (app: fitness). Waiting...", flush=True)

    try:
        origin = gateway_origin(settings.client_url)
        with httpx.Client(base_url=origin, timeout=30, verify=client_verify()) as gateway:
            token = sign_in(gateway, show, client_name=args.name)
    except SignInError as error:
        sys.exit(str(error))
    except httpx.HTTPError as error:
        sys.exit(f"could not reach R2P at {settings.client_url}: {error}")
    save_token(settings.client_token_file, token)
    print(f"Signed in. The token is in {settings.client_token_file} (only you can read it).")


if __name__ == "__main__":
    main()
