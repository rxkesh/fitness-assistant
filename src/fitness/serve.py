"""Run the API as a server: `python -m fitness.serve`.

Two ways, chosen by FITNESS_AUTH_MODE:

- dev: for other devices on the network. Listens on every interface (port 8000
  unless --port) and refuses to start without an access token, because whoever
  reaches the API is the user. Serves HTTPS when FITNESS_TLS_CERT_FILE and
  FITNESS_TLS_KEY_FILE are set, and warns when it falls back to plain HTTP.
- r2p: behind the R2P Gateway. Listens only on the unix socket given by
  FITNESS_SOCKET_PATH (or --uds), which only its owner and group may open; the R2P
  edge forwards people to it. Behind R2P: /run/r2p-svc/fitness/http.sock.
"""

import argparse
import os
import signal
import socket
import ssl
import stat
import sys
from pathlib import Path

import uvicorn

from fitness.config import get_settings

MIN_TOKEN_CHARS = 32
# Exit status when the server refuses to start because of its settings or schema: a
# person has to fix something, so the systemd unit does not retry (RestartPreventExitStatus).
REFUSED = 3
# The socket is created 0660: its owner and group (the R2P edge) may connect.
SOCKET_UMASK = 0o117
# The socket this process serves R2P mode on, once bound. The app checks it at start,
# so R2P mode cannot be run some other way (e.g. `uvicorn --uds`, which makes 0666).
listening: str | None = None


def socket_problem() -> str | None:
    """Why the app must not start in R2P mode, or None when it is safe to."""
    if listening is None:
        return (
            "R2P mode trusts the identity header only on a socket that the R2P edge "
            "alone may open: start it with `python -m fitness.serve --uds PATH`."
        )
    try:
        mode = os.stat(listening).st_mode
    except OSError as e:
        return f"The socket {listening} cannot be checked: {e}"
    if not stat.S_ISSOCK(mode) or mode & 0o007:
        return f"The socket {listening} is open to every user on this machine."
    return None


def check(settings, uds: str | None = None) -> list[str]:
    """What stops the server from starting, as messages for the person running it."""
    if settings.auth_mode == "r2p":
        return _check_r2p(settings, uds)
    problems = []
    if uds:
        problems.append(
            "A unix socket (--uds, FITNESS_SOCKET_PATH) is for R2P mode (FITNESS_AUTH_MODE=r2p)."
        )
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


def _check_r2p(settings, uds: str | None) -> list[str]:
    problems = []
    if not uds:
        problems.append(
            "R2P mode listens only on a unix socket that the R2P edge may open: set "
            "FITNESS_SOCKET_PATH or pass --uds PATH."
        )
    elif not os.path.isdir(os.path.dirname(os.path.abspath(uds))):
        problems.append(f"The socket's folder does not exist: {os.path.dirname(uds) or '.'}")
    elif os.path.exists(uds):
        if not stat.S_ISSOCK(os.stat(uds).st_mode):
            problems.append(f"Something that is not a socket is already at {uds}.")
        elif _answers(uds):
            problems.append(f"Another server is already listening on {uds}.")
    # Both would silently do nothing behind the Gateway, which signs people in and
    # serves HTTPS itself; say so rather than let someone believe they protect anything.
    if settings.api_token:
        problems.append("Unset FITNESS_API_TOKEN: in R2P mode the Gateway signs people in.")
    if settings.tls_cert_file or settings.tls_key_file:
        problems.append("Unset FITNESS_TLS_CERT_FILE and FITNESS_TLS_KEY_FILE: R2P serves HTTPS.")
    # Every page reaches the API through R2P's own name, so no origin needs letting in,
    # and the Gateway decides what a browser may do.
    if settings.cors_origins.strip():
        problems.append("Unset FITNESS_CORS_ORIGINS: behind R2P, pages are same-origin.")
    # The service token is the app's whole credential: refuse to start rather than
    # fail every model call (and every check run) at the first one.
    base = getattr(settings, "inference_base_url", None) or ""
    token = getattr(settings, "inference_service_token", None)
    if hasattr(token, "get_secret_value"):
        token = token.get_secret_value()
    token = token or getattr(settings, "inference_service_token_file", None)
    if token and not base.startswith("https://"):
        problems.append(
            "FITNESS_INFERENCE_SERVICE_TOKEN (or its _FILE) is sent only over https: set "
            "FITNESS_INFERENCE_BASE_URL to the Gateway's https address."
        )
    return problems


def _answers(path: str) -> bool:
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
        try:
            s.connect(path)
        except OSError:
            return False
    return True


ALEMBIC_INI = Path(__file__).resolve().parents[2] / "alembic.ini"


def schema_problem() -> str | None:
    """Why the database is not ready for this code, or None.

    The server never migrates on its own: a migration is an explicit step, taken with
    the server stopped and a backup made. So a start against an older schema stops
    here, with what to do, instead of failing on the first request that needs it.
    """
    from alembic.config import Config
    from alembic.runtime.migration import MigrationContext
    from alembic.script import ScriptDirectory
    from sqlalchemy import create_engine
    from sqlalchemy.exc import SQLAlchemyError

    head = ScriptDirectory.from_config(Config(str(ALEMBIC_INI))).get_current_head()
    # Its own engine, not the app's cached one, so closing it here closes only this.
    engine = create_engine(get_settings().database_url)
    try:
        with engine.connect() as conn:
            current = MigrationContext.configure(conn).get_current_revision()
    except SQLAlchemyError as e:
        return f"The database cannot be reached: {e.__class__.__name__}: {str(e).splitlines()[0]}"
    finally:
        engine.dispose()
    if current != head:
        return (
            f"The database schema is at {current or 'nothing'}, but this code needs {head}. "
            "Stop the server, back up the database, then run `make migrate`."
        )
    return None


def bind_socket(path: str) -> socket.socket:
    """The unix socket, readable and writable by its owner and group only (0660).

    The identity header is trusted because of who may open this socket, so its mode
    is set here, at creation, with no moment when anyone else could connect.
    """
    listener = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    previous = os.umask(SOCKET_UMASK)
    try:
        listener.bind(path)
    finally:
        os.umask(previous)
    os.chmod(path, 0o660)
    return listener


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--host", default="0.0.0.0")
    parser.add_argument("--port", type=int, default=8000)
    parser.add_argument("--uds", help="unix socket path (R2P mode only)")
    args = parser.parse_args()

    settings = get_settings()
    uds = args.uds or settings.socket_path
    problems = check(settings, uds)
    if not problems and (schema := schema_problem()):
        problems.append(schema)
    if problems:
        for p in problems:
            print(p, file=sys.stderr)
        sys.exit(REFUSED)
    from fitness.integrations.inference.registry import describe_route

    print(describe_route(settings), file=sys.stderr)  # the journal records it

    if settings.auth_mode == "r2p":
        # A socket left by a server that stopped uncleanly (check() made sure nothing
        # answers on it) would block the bind.
        if os.path.exists(uds):
            os.unlink(uds)
        listener = bind_socket(uds)
        # Recorded on the imported module: run with `python -m`, this file is
        # `__main__`, a separate copy from the `fitness.serve` the app reads.
        import fitness.serve

        fitness.serve.listening = uds
        # Uvicorn stops on SIGTERM, then raises it again, which would end the process
        # before the `finally` below removes the socket. Exit normally instead.
        signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
        try:
            # Handed over as a descriptor: given a path, uvicorn would make it 0666.
            uvicorn.run(
                "fitness.app:create_app",
                factory=True,
                fd=listener.fileno(),
                root_path=settings.root_path,
                proxy_headers=False,
            )
        finally:
            listener.close()
            if os.path.exists(uds):
                os.unlink(uds)
        return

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
        root_path=settings.root_path,
        proxy_headers=False,
    )


if __name__ == "__main__":
    main()
