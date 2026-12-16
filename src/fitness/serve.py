"""Run the API for other devices on the network: `python -m fitness.serve`.

Listens on every interface (port 8000 unless --port). Refuses to start without an
access token, because in dev auth mode whoever reaches the API is the user. Serves
HTTPS when FITNESS_TLS_CERT_FILE and FITNESS_TLS_KEY_FILE are set, and warns when it
falls back to plain HTTP.
"""

import argparse
import ssl
import sys

import uvicorn

from fitness.config import get_settings

MIN_TOKEN_CHARS = 32


def check(settings) -> list[str]:
    """What stops the server from starting, as messages for the person running it."""
    problems = []
    if not settings.api_token or len(settings.api_token) < MIN_TOKEN_CHARS:
        problems.append(f"Set FITNESS_API_TOKEN in .env (at least {MIN_TOKEN_CHARS} characters).")
    cert, key = settings.tls_cert_file, settings.tls_key_file
    if bool(cert) != bool(key):
        problems.append("Set both FITNESS_TLS_CERT_FILE and FITNESS_TLS_KEY_FILE, or neither.")
    elif cert:
        try:
            ssl.create_default_context(ssl.Purpose.CLIENT_AUTH).load_cert_chain(cert, key)
        except (OSError, ssl.SSLError) as e:
            problems.append(f"The TLS certificate or key cannot be used: {e}")
    return problems


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--host", default="0.0.0.0")
    parser.add_argument("--port", type=int, default=8000)
    args = parser.parse_args()

    settings = get_settings()
    problems = check(settings)
    if problems:
        for p in problems:
            print(p, file=sys.stderr)
        sys.exit(1)
    if not settings.tls_cert_file:
        print(
            "Warning: plain HTTP. The access token and your data cross the network "
            "unencrypted. Set FITNESS_TLS_CERT_FILE and FITNESS_TLS_KEY_FILE for HTTPS.",
            file=sys.stderr,
        )
    uvicorn.run(
        "fitness.app:create_app",
        factory=True,
        host=args.host,
        port=args.port,
        ssl_certfile=settings.tls_cert_file,
        ssl_keyfile=settings.tls_key_file,
        proxy_headers=False,
    )


if __name__ == "__main__":
    main()
