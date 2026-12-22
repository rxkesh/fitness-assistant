"""R2P's device sign-in for the bundled scripts (R2P API guide §4.1, with §4.3's app_id).

The scripts reach fitness through the R2P Gateway with a token bound to the fitness
app. This asks R2P for a code, the person approves it in a browser where they are
signed in to R2P, and the token is saved to a file only they can read. The token and
the device code are never printed or logged.
"""

import os
import socket
import time
from collections.abc import Callable
from urllib.parse import urlsplit

import httpx


class SignInError(Exception):
    pass


def gateway_origin(client_url: str) -> str:
    """R2P's own routes (/auth/...) live at the origin, not under /apps/fitness."""
    parts = urlsplit(client_url)
    if parts.scheme != "https" or not parts.netloc:
        raise SignInError(f"FITNESS_CLIENT_URL must be an https address: {client_url!r}")
    return f"{parts.scheme}://{parts.netloc}"


def sign_in(
    gateway: httpx.Client,
    show: Callable[[str, str], None],
    client_name: str | None = None,
    sleep: Callable[[float], None] = time.sleep,
) -> str:
    """Run the device flow against `gateway` (based at R2P's origin); return the token.

    `show(user_code, link)` tells the person what to approve."""
    start = gateway.post(
        "/auth/device",
        json={
            "client_name": (client_name or f"fitness scripts on {socket.gethostname()}")[:64],
            "platform": "other",
            "app": "fitness-scripts",
            "app_id": "fitness",
        },
    )
    if start.status_code != 200:
        raise SignInError(f"R2P refused to start sign-in: {_reason(start)}")
    grant = start.json()
    show(grant["user_code"], grant["verification_uri_complete"])

    interval = float(grant.get("interval", 5))
    deadline = time.monotonic() + float(grant.get("expires_in", 600))
    while time.monotonic() < deadline:
        sleep(interval)
        answer = gateway.post("/auth/device/token", json={"device_code": grant["device_code"]})
        if answer.status_code == 200:
            return answer.json()["token"]
        code = _code(answer)
        if code in ("authorization_pending", "auth_unavailable"):
            continue
        if code in ("slow_down", "rate_limited"):
            interval += 5
            continue
        if code == "access_denied":
            raise SignInError("sign-in was denied on R2P's page")
        if code == "expired_token":
            raise SignInError("the code expired before it was approved: run this again")
        raise SignInError(f"R2P refused the sign-in: {_reason(answer)}")
    raise SignInError("the code expired before it was approved: run this again")


def save_token(path: str, token: str) -> None:
    """Write the token readable by this user only, replacing any earlier one."""
    folder = os.path.dirname(path) or "."
    os.makedirs(folder, mode=0o700, exist_ok=True)
    temporary = f"{path}.{os.getpid()}.tmp"
    fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        with os.fdopen(fd, "w") as f:
            f.write(token + "\n")
        os.replace(temporary, path)
    except BaseException:
        if os.path.exists(temporary):
            os.unlink(temporary)
        raise


def _code(response: httpx.Response) -> str | None:
    try:
        return response.json()["error"]["code"]
    except ValueError, KeyError, TypeError:
        return None


def _reason(response: httpx.Response) -> str:
    return f"{response.status_code} {_code(response) or response.reason_phrase}"
