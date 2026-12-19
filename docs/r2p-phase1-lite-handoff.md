# Handoff: "phase 1 lite" in r2p-engine (plan AF.3b)

**Status:** a request from fitness to r2p-engine, written 2026-12-19 against
r2p-engine `origin/main` at d98c51d. Nothing here is built in r2p-engine. It
is the input for the engine's own AF.3b plan and its ADR (D43): the engine
decides, and may change any of it.

**Sources:** [the fitness proposal](r2p-apps-proposal.md) §3.2;
the shared foundation (fantasy-manager `docs/r2p-app-foundation.md`, and
r2p-engine `docs/app-foundation-plan.md`) §5 step 3b and §7.1 AF.3b.

## 1. Goal

A long-running service that R2P does not start or stop sits behind the
Gateway at `/apps/<id>/`. It is reached by a browser session or by a token
bound to that app, and it learns who is calling from headers only the
Gateway sets. Fitness is the first such service; Dynasty GM can follow.

**Done when** fitness, running on the GPU host in R2P mode
(`scripts/service.sh`, `FITNESS_AUTH_MODE=r2p`), does all of this through
`https://<r2p-host>/apps/fitness/`:

- a phone app signed in by device code reads and writes its owner's data;
- an agent reply streams as SSE, event by event;
- a meal with four 12 MiB photos is accepted;
- a second person sees none of the first person's data;
- Weight Lab works exactly as before.

**Not in this step:** supervision, a store, a service user, a platform
socket, a service account, egress, on-behalf-of, or migrations run by R2P.
Those are AF.4 and AF.5. Fitness keeps calling inference with the operator's
token, as it does today, until the D4 ADR (0016) is decided.

## 2. What exists today

All paths are in r2p-engine.

| Piece | Today | File |
|---|---|---|
| App kinds | `gpu` (a page, supervised) and `worker` (never routed) | `src/inference_platform/contracts/apps.py` |
| Upstream | A loopback TCP port, 8070–8099 | `AppRoute.port` |
| Methods | `GET HEAD POST PATCH DELETE`; no `PUT` | `ALLOWED_METHODS` |
| Request body | At most 1 MiB, read whole into memory | `AppRoute.max_request_bytes`, `gateway/apps.py` `forward` |
| Response | Read whole, then sent; capped at `max_response_bytes` | `forward` |
| Response headers | `content-type`, `cache-control`, `last-modified`, `etag` | `_FORWARDED_RESPONSE` |
| Request headers | `content-type`, `accept`; the Gateway adds `X-R2P-User` (username) | `_FORWARDED_REQUEST`, `USER_HEADER` |
| App-bound tokens | Open only their groups' exact routes (`identity`, `notify`, `inbox`); never `/apps/` | `gateway/auth.py` `APP_GROUP_ROUTES`, `app_allowed` |
| Pi nginx | A page: no credential → `302 /`; buffered | `deploy/pi/nginx/r2p-app.conf.in` |
| GPU edge nginx | `proxy_pass http://127.0.0.1:<port>/`; buffered | `deploy/gpu-host/nginx/r2p-edge-app.conf.in` |
| Apps view | Lists every `gpu` entry as a page | `gateway/apps.py` `listing`, `AppView.kind` |
| Device sign-in | `POST /auth/device`; tokens bound to a `CLIENT_APPS` entry | `contracts/auth.py` |
| `r2p_app` package | Parses the identity headers and serves on a 0660 socket; both marked "not yet served" | `clients/python/r2p_app/identity.py`, `serve.py` |

Two properties already hold, and this step must keep them:

- **A client's copies never pass.** `forward` builds the upstream request
  from an allowlist, so an `X-R2P-*` header a client sends never reaches an
  app.
- **Deny by default.** An app-bound token opens nothing it is not given.

## 3. The changes

Each item is one requirement, numbered so the engine plan and its tests can
cite it.

### L1. A `service` kind: routed, not supervised

Add `kind = "service"` to the apps contract:

- **No `gpu` block.** The fit check, the Control Plane's start and stop, and
  idle-stop all ignore it.
- **A socket, not a port.** The upstream is
  `/run/r2p-svc/<id>/http.sock` on the GPU host. The path is derived from
  the id and never written in the entry, so an entry cannot point the edge at
  another socket. `port` is absent for this kind.
- **State.** The Apps view and `GET /app-control` read it from the app's
  `status_path` only (`running` or `not_running`), with `control = false`.
- **Rendering.** `render_apps` and `render_nginx` handle it, and the table
  hash covers it. `AppTable._consistent` checks ports only among the entries
  that have one.

### L2. Exposure

Add `exposure: "page" | "api" | "page+api"`. Every existing entry is `page`,
and `page` behaves exactly as today. `api` is new:

- **The Pi** answers a request with no credential with a JSON 401, not
  `302 /`.
- **The Apps view** lists only entries whose exposure includes `page`.
- **Who may call** is in L3.

Fitness is `api`: it has no page.

### L3. An app-bound token opens its own app, and nothing more

- **The gate.** `app_allowed` also allows any of the entry's methods on
  `/apps/<token's app_id>/…`. It does so only when that id is a served entry
  whose exposure includes `api`. A token bound to `fitness` gets 403 at
  `/apps/dynasty/…`, at every other R2P route, and at `/apps/fitness/…` when
  fitness is not `api`. It still reaches the routes of its own groups
  (`GET /auth/me` and `DELETE /auth/me/token` for `identity`), as today.
- **A second check.** After routing, `forward` checks again that the served
  app's id equals `app_id`, so a path trick that passes the prefix test
  still fails. `AuthContext` carries only `kind` (`api` or `session`) today,
  so it gains the token's `app_id`; L4's `X-R2P-Via` needs it too.
- **Other credentials.** A browser session reaches entries whose exposure
  includes `page` (`page`, `page+api`), as today, and gets 403 at an
  `api`-only entry. A general API token (bound to no app) keeps reaching
  `gpu` entries as today, and is refused at every `service` entry. The
  reason: every caller of a service is then `session` or `app-token` (L4).
  The alternative is a third `X-R2P-Via` value, which the `r2p_app` package
  would also have to accept.
- **The registry.** `CLIENT_APPS` gains `fitness` with groups `["identity"]`.
  The `CLIENT_APPS` key must equal the apps entry's id. The engine checks
  that, or the operator's install does.

### L4. Identity headers

For a `service` entry, the Gateway sets these headers on every forwarded
request. It sets them from the `AuthContext`, never from the client:

| Header | From |
|---|---|
| `X-R2P-User-Id` | `principal.id` (UUID, lowercase) |
| `X-R2P-User` | `principal.username` |
| `X-R2P-Display-Name` | `principal.display_name`, only when set |
| `X-R2P-Roles` | `principal.roles`, joined by commas |
| `X-R2P-Via` | `session` for a cookie, `app-token` for an app-bound token |

These are the names and formats `r2p_app.identity` already parses. Its
docstring says AF.4; this step moves the headers into AF.3b. Requirements:

- **Exactly one copy of each**, all at the last hop. The GPU edge nginx
  passes the Gateway's copies through and adds none: it is reached only by
  the Gateway, over mutual TLS. The Pi nginx clears each of the five
  identity headers a client sends, by name (nginx has no wildcard), as a
  second guard beside `forward`'s allowlist. The package
  refuses a header that arrives twice.
- **No `"local"` fallback.** `forward` sets `X-R2P-User` to `"local"` when
  there is no auth context. A `service` entry must answer 401 instead,
  because a service keys data by `X-R2P-User-Id`.
- **`gpu` entries keep receiving only `X-R2P-User`.** Their upstream is a
  loopback port that any local process can reach, so they must not be told
  to trust anything more.

### L5. Streaming responses

Add `stream: bool` (default false) to the route. When it is true:

- **The Gateway** sends the upstream answer chunk by chunk, not after
  reading it whole. `max_response_bytes` still caps the total: past it, the
  connection is cut. `read_timeout_seconds` bounds the wait between chunks
  (httpx's read timeout already does this).
- **Both nginx hops** set `proxy_buffering off` for the location. The Pi
  also sets `proxy_cache off`.
- **Status and headers** are sent before the body. A 4xx or 5xx from the app
  passes through with its own body, as today.

A streamed answer may end early when the app stops. The client sees a cut
stream, never a made-up error body after a 200.

### L6. Request bodies above 1 MiB

- **The contract ceiling** for `max_request_bytes` rises to 64 MiB for
  `service` entries. `gpu` entries keep 1 MiB.
- **The Gateway streams the body to the upstream**, counting as it goes, and
  answers 413 past the limit. It does not read the body whole: 64 MiB per
  request held in a Pi's memory is too much.
- **Both nginx hops** render `client_max_body_size` from the entry, as they
  do now. The Pi keeps `proxy_request_buffering` on, so a slow phone upload
  never holds a Gateway worker.

Fitness needs 64 MiB: four photos of at most 12 MiB each, plus form fields
(`src/fitness/nutrition/images.py`).

### L7. `PUT`, and three more response headers

- **`PUT`** joins `ALLOWED_METHODS`. An entry still lists the methods it
  wants. Fitness uses `PUT` for meals, targets, days, recipes, templates,
  tool policies and proactive settings.
- **`_FORWARDED_RESPONSE`** gains `location`, `retry-after` and
  `content-disposition`, for every kind.
  - A `Location` must be an absolute path (no scheme or host) that starts
    with `/apps/<id>/` and whose segments pass `forward`'s own path check:
    no `//`, no backslash, no `.` or `..` segment, no encoded slash or
    control byte. Anything else is dropped, so an app cannot redirect a
    person off-site, or to another app, through R2P's name.
  - `Content-Range` is left out until an app needs it.

### L8. The edge forwards to the app's socket

- **The edge location** for a `service` entry is
  `proxy_pass http://unix:/run/r2p-svc/<id>/http.sock:/;`. It keeps today's
  prefix strip, method check, refused paths and header include.
- **The socket's folder.** It is created at boot by a tmpfiles.d line that
  `provision-apps.sh` installs:

  ```
  d /run/r2p-svc         0755 root     root     -
  d /run/r2p-svc/fitness 2750 <owner>  www-data -
  ```

  - The owner is the account the service runs as. For now that is the
    operator's login (the fitness user service); AF.5 replaces it with a
    service user.
  - Setgid on the folder gives the socket the group `www-data`, which the
    edge's nginx workers run as.
  - Fitness creates its socket 0660 (`fitness.serve.bind_socket`). So the
    edge can connect, and no other account can, other than root and the
    owner.
- **Local deployments** (no edge) reach the socket through httpx's UDS
  transport, so the Gateway's tests can run a fake service on a temporary
  socket.

### L9. The fitness entry

The fitness entry, in the contract's terms:

```python
App(
    id="fitness",
    name="Fitness",
    category="assistants",
    summary="Meals, training and check-ins, with an assistant that plans around them.",
    kind="service",
    exposure="api",
    route=AppRoute(
        methods=("GET", "HEAD", "POST", "PUT", "PATCH", "DELETE"),
        refused=(),                      # docs, redoc and openapi.json always are
        max_request_bytes=64 * 1024 * 1024,
        max_response_bytes=16 * 1024 * 1024,
        stream=True,                     # agent replies are SSE
        connect_timeout_seconds=5,
        read_timeout_seconds=600,        # a meal draft waits for a model, which may load first
        rate_per_second=20,
        burst=60,
        status_path="healthz",
    ),
)
```

`stream` is per entry, not per path, so every fitness response passes
unbuffered. That is acceptable: fitness's ordinary JSON answers are small,
and its photo responses are under 16 MiB.

## 4. Trust, for the ADR

This step moves a trust boundary (D43). The ADR should record:

1. **Header trust rests on file permissions.**
   - A service trusts `X-R2P-*` because only the edge (`www-data`), the
     socket's owner and root can open its socket. Any other process
     running as `www-data` on the GPU host could too, so nothing else there
     may run as `www-data`. The edge's templates do not set nginx's `user`:
     it is the distribution's default (`www-data` on Debian and Ubuntu),
     and the install should check it.
   - Until AF.5, the owner is the operator's own login. So any process
     running as the operator can forge any person to fitness. This is
     accepted for a home deployment whose only people are the operator's
     household, and removed by AF.5's service user.
2. **Any Gateway may reach any app.**
   - The edge accepts a Gateway's certificate as enough to reach an app.
     That is ADR 0006's accepted risk, unchanged.
   - Now it also means a compromised Gateway can name any person to a
     service. The Gateway is already trusted to the same degree for chats.
3. **App tokens reach their app.**
   - An app-bound token now reaches a service that holds the person's
     health data.
   - That is the point of the change. It stays limited to one app, and it
     is revocable as any token is (`DELETE /auth/me/token`).
4. **Nothing new leaves the host.** There is no egress and no new route to
   the internet. A service gets no credential from R2P.

## 5. Tests the engine plan should include

- **Contract.**
  - A `service` entry without `exposure` or with a `gpu` block is refused.
  - A `port` on a `service` entry is refused.
  - A `gpu` entry above 1 MiB is still refused.
  - The table hash changes when `stream` changes.
- **Gate.**
  - A `fitness` token reaches `/apps/fitness/x`.
  - It gets 403 at `/apps/weightlab/x`, `/v1/models`, `/chats` and
    `/apps/fitness/../weightlab/x`.
  - A general API token gets 403 at `/apps/fitness/x`.
  - A session reaches `page` and `page+api` entries, and gets 403 at an
    `api`-only one (L3).
- **Headers.**
  - A client's `X-R2P-User-Id` never arrives.
  - Each identity header arrives exactly once, through both nginx
    templates, which the renderer tests read.
  - `X-R2P-Via` is right for each credential.
  - A `gpu` entry receives only `X-R2P-User`.
- **Streaming.**
  - A fake service that sends one SSE event, waits two seconds, then sends
    another: the client receives the first before the second is sent.
  - The total cap cuts the stream.
- **Body.**
  - 64 MiB passes.
  - 64 MiB plus one byte gets 413 at every hop.
  - A 64 MiB upload raises the Gateway's memory by far less than 64 MiB.
- **Headers out.** `Location: /apps/fitness/v1/meals/1` passes;
  `https://elsewhere/`, `//elsewhere/`, `/\elsewhere/` and
  `/apps/fitness/../weightlab/` do not.
- **Edge.**
  - The rendered location points at the derived socket path.
  - The tmpfiles.d line produces a 2750 folder in group `www-data`.
- **Weight Lab.** Its rendered nginx and the Gateway's behaviour toward it
  are byte-identical to today's, apart from `PUT` being an allowed value in
  the contract.

## 6. What fitness does when this lands

All in this repository:

1. **Socket path.** Set `FITNESS_AUTH_MODE=r2p` and
   `FITNESS_ROOT_PATH=/apps/fitness` in `.env`. Add
   `--uds /run/r2p-svc/fitness/http.sock` to the service's `ExecStart`
   (`deploy/systemd/fitness-api.service`), which passes none today.
2. **Identity.** Switch identity parsing to `r2p_app.identity` (plan AF.3),
   which refuses a header sent twice. Today
   `fitness.identity.provider.R2PIdentityProvider` reads the first copy.
3. **Move the data.** Run
   `python -m fitness.identity move dev:local-user r2p:<operator's id>`.
   Take a backup first, as the operations guide says.
4. **Clients.** Switch to the base URL `https://<r2p-host>/apps/fitness` and
   device sign-in (`docs/frontend-guide.md`).
5. **Close the old ways in.** Remove the `ufw` rule for port 8000 and the
   shared access token.

## 7. Open questions

1. **The calendar feed.**
   - `GET /v1/calendar.ics` is subscribed to by calendar apps, which can
     neither sign in by device code nor send a bearer token. Behind R2P it
     stops working.
   - Options:
     - a per-person feed secret in the path, checked by fitness, on a route
       R2P passes without a credential (a new exposure rule);
     - pushing the schedule to the person's calendar through
       r2p-connections once its Google source lands (M25.4).
   - The second needs no hole in the Gateway.
2. **Sessions on an `api` entry.** Fitness has no page today, but a web
   client later would want the session cookie, which `page+api` allows. Is
   `page+api` the right name for "a page that also has a phone client"?
3. **One `stream` flag per entry** (L9), or a list of streamed paths. Per
   entry is simpler, and fitness can live with it.
