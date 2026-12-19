# Proposal: one foundation for apps and services on R2P

**Status:** Proposal, 2026-12-18. Phase 0 (§4 items 1–4, the fitness side) is built
and merged; nothing on the R2P side is. The R2P side's first step, "phase 1 lite"
(r2p-engine plan AF.3b), is specified in [r2p-phase1-lite-handoff.md](r2p-phase1-lite-handoff.md). The R2P parts are for
the r2p-engine repository to accept, change or turn down; this repository only
proposes them. The fitness platform is the first service it would carry.

**Read with:** in r2p-engine, `docs/deployment/gpu-apps.md`,
`src/inference_platform/contracts/apps.py`, `src/inference_platform/gateway/apps.py`,
`src/inference_platform/gateway/auth.py` (`APP_GROUP_ROUTES`),
`docs/deployment/connections.md`, `docs/mobile-client-api-plan.md`.

## 1. What R2P has today

R2P already has four separate ideas of "something beside the engine". Each one
was built for one case and works well for it.

| Idea | Built for | Where it is defined | What it gives |
|---|---|---|---|
| **GPU app** (`kind: gpu`, M20) | Weight Lab | `apps/registry.py` → `gateway/apps.json` | A sandboxed unit `r2p-app@<id>` that the Control Plane starts and stops, a GPU budget in the fit check, idle stop, and a browser page at `/apps/<id>/` behind R2P sign-in |
| **Worker** (`kind: worker`, M23.4) | Media worker | Same registry | The same unit and budget, never routed to a browser; only the Control Plane calls it |
| **Client app** (`CLIENT_APPS`, M25.1) | Fitness, iMessage | Control Plane env | Device-code sign-in; a token bound to the app that opens only its route groups (`identity`, `notify`) |
| **Platform service** (M25.2) | `r2p-connections` | Its own units and provisioning script | A system user, a unix socket only the Control Plane can open, a store on the encrypted volume, no network but an egress proxy with a host-name allowlist |

The good parts, which the foundation should keep:

- **One reviewed registry drives every hop.** The Gateway, the Pi's nginx and
  the edge's nginx all read the same generated file, and `make check` fails
  while it is stale. No hop has per-app code.
- **Apps never see R2P credentials.** The Gateway checks the session or token,
  strips the cookie and `Authorization`, and forwards only what the entry
  allows.
- **Tight sandboxes.** The app runs in its own network, file system and user.
  The M20 security review found and fixed the loopback reach (H2).
- **Deny by default for app tokens.** A token bound to an app opens only the
  route groups listed for it.
- **Install by dry run, then one `sudo` line.** The commit is recorded in
  `/etc/r2p/provisioned/`.

## 2. Where a service like fitness falls through

The fitness platform is a long-running service with its own database, its own
native and web clients, outbound calls (USDA food data, calendar feeds) and
inference on people's behalf. None of the four ideas fits it:

| Need | Today | Where it is |
|---|---|---|
| Always on, keeps data, starts at boot | GPU apps are started by hand, stopped when idle and "each start begins empty" | `gpu-apps.md` §3 |
| No GPU budget | `gpu` is required on every entry | `App.gpu` in `contracts/apps.py` |
| A database that survives restarts | The app's only writable place is `/var/cache/r2p-app-<id>` | `gpu-apps.md` §1 |
| Native clients that sign in by device code | A token bound to an app cannot reach `/apps/` at all; only a person's full-power token or session can | `app_allowed`, `APP_GROUP_ROUTES` |
| A stable person key | Only `X-R2P-User` (the username, "for display") is forwarded | `gateway/apps.py` |
| Streaming answers (the agent's SSE) | The proxy reads the whole answer into memory, then sends it | `forward()` |
| Meal photos (up to 12 MiB each) | Request bodies are capped at 1 MiB by the contract | `AppRoute.max_request_bytes` |
| `PUT` (8 fitness routes) | Not an allowed method | `ALLOWED_METHODS` |
| `Location`, `Retry-After`, `Content-Disposition` | Only four response headers pass | `_FORWARDED_RESPONSE` |
| Calling inference, with on-demand loading | App tokens open no inference routes | `APP_GROUP_ROUTES` |
| Reaching outside hosts | GPU apps have no egress at all; only `r2p-connections` has a proxy | `connections.md` |

The R2P docs also say an app has "no authentication of its own". That is right
for a page like Weight Lab, but a service with a mobile client still has to
know which person is calling.

## 3. The proposal: one manifest with three choices

Make every app one entry with the same shape. An entry picks one value on
each of three axes instead of one fixed `kind`:

```text
runtime   where and how it runs      gpu | service | external
exposure  who may reach it           page | api | page+api | none
grants    what it may ask of R2P     identity, notify, inference, load, ...
```

| | runtime | exposure | grants |
|---|---|---|---|
| Weight Lab | `gpu` (as today) | `page` | none |
| Media worker | `gpu` | `none` (Control Plane only) | none |
| Fitness | `service` | `page+api` | identity, notify, inference, load |
| iMessage relay | `external` (on the Mac) | `none` | its existing account |

Weight Lab and the media worker move over unchanged: this is a reshaping of
`contracts/apps.py`, not a rewrite. `CLIENT_APPS` folds into the same entries,
so one id is both the app people sign in to and the service the Gateway routes
to.

A sketch of the fitness entry:

```toml
[apps.fitness]
name = "Fitness"
category = "assistants"
runtime = "service"
exposure = "page+api"
grants = ["identity", "notify", "inference", "load"]

[apps.fitness.route]
methods = ["GET", "HEAD", "POST", "PUT", "PATCH", "DELETE"]
max_request_bytes = 50_331_648   # four 12 MiB photos
stream = true                    # pass text/event-stream through unbuffered
read_timeout_seconds = 300
status_path = "healthz"

[apps.fitness.service]
database = "postgres"            # the platform makes a role and a database
egress = ["api.nal.usda.gov"]    # calendar hosts: see §6
```

### 3.1 Runtime `service`

`service` is the `r2p-connections` pattern, made general:

- **Unit and user.** A unit `r2p-svc@<id>` running as a system user, so its
  data has a stable owner. It is enabled at boot and never idle-stopped. It
  holds no GPU budget, so it does not take part in the fit check.
- **Data.** Its data lives in `/srv/r2p-secure/<id>`, on the encrypted volume,
  and the platform's backup covers it.
- **Database.** `database = "postgres"` gets a role and a database in one host
  PostgreSQL, reached over its unix socket with peer authentication. No
  password exists to leak.
- **No network of its own.** `PrivateNetwork=yes`, as today. It has three
  sockets and nothing else:
  - **Its own listening socket**, `/run/r2p-svc/<id>/http.sock`. Only the edge
    may connect, so nothing else on the host can talk to it, and so nothing
    else can fake the identity headers (§3.2).
  - **A platform socket**, `/run/r2p-svc/<id>/r2p.sock`, for calling R2P
    (§3.3).
  - **The egress proxy**, allowing only the entry's `egress` host names, as
    for `r2p-connections`.
- **Install.** Same as today: `python -m scripts.site app fitness` dry-runs,
  then prints one `sudo` line. Migrations run before start
  (`ExecStartPre=`), so a failed migration leaves the old version serving.

### 3.2 Exposure and identity

- **`page`.** As today: the browser uses R2P's session cookie, and the Gateway
  checks CSRF and `Origin` on writes.
- **`api`.** New. A token bound to the app (from device-code sign-in) also
  opens `/apps/<id>/*`. The Gateway grows one route group, the app's own
  routes, which is still deny by default for everything else. A token bound to
  fitness can reach fitness and nothing more.
- **Identity headers.** The Gateway replaces `X-R2P-User` with headers that it
  always sets and always strips from the client's request:

  | Header | Holds |
  |---|---|
  | `X-R2P-User-Id` | `principal.id`: the stable key the app stores |
  | `X-R2P-User` | Username, for display (as today) |
  | `X-R2P-Display-Name` | Display name, if set |
  | `X-R2P-Roles` | The account's roles |
  | `X-R2P-Via` | `session` or `app-token` |

  The app trusts these headers only because only the edge can open its
  socket. That is the same trust Weight Lab places in `X-R2P-User` today, made
  explicit and enforced by file permissions instead of a port number. A
  signed assertion could replace this later if an app ever runs off the GPU
  host.
- **The proxy.** Per entry, it allows:
  - streaming responses (`stream = true`) with a time limit and no
    whole-answer buffer;
  - request bodies up to 64 MiB (the contract caps them at 1 MiB today);
  - `PUT`;
  - a few more response headers: `Location`, `Retry-After`,
    `Content-Disposition`, `Content-Range`.

### 3.3 Grants: how an app calls R2P

A person's app token stays narrow: it identifies them and nothing more. The
service itself gets an account:

- **A service account.** Each `service` app gets an R2P account bound to its id,
  whose token opens only its `grants`:
  - **`inference`:** `GET /v1/models` and `POST /v1/chat/completions`.
  - **`load`:** additionally lets those requests carry `X-R2P-Load: on-demand`.
    This replaces needing the model-control role.
  - **`notify`:** as today.
- **The platform socket.** The service reaches R2P through `r2p.sock`. The edge
  forwards it over the existing mutual-TLS link to the Gateway, so the service
  needs no LAN access and no CA file. The token is a file only the service's
  user can read, rotated with the provisioning script.
- **On whose behalf.** A request may carry `X-R2P-On-Behalf-Of: <user id>`.
  R2P records usage against that person and the app, and limits it by that
  person's rights. The Gateway accepts it only from a service account, and
  only for a person who has signed in to that app at least once.

This is the piece that makes "the backend loads models as richu" go away.

## 4. What changes in the fitness backend

The backend already has the right seam: `identity/provider.py` resolves a
`(provider, subject)` pair, and every service filters on the resolved
`user_id`. The changes are:

1. **Identity.** `auth_mode = "r2p"` reads `X-R2P-User-Id` as subject (provider
   `r2p`). The first request from a new person creates their profile.
2. **Adopting existing data.** A one-time command moves the existing
   `dev/local-user` data to your R2P id.
3. **Two-person isolation tests.** A suite with two people across every route,
   each of whom must never see the other's data.
4. **Listening.** In R2P mode the backend listens on a unix socket, with
   `root_path = /apps/fitness`. The shared access token, CORS and its own TLS
   stay for standalone use only.
5. **Calling R2P.** Inference goes through the platform socket with the
   service token. On-demand loading stays on for requests people start and
   off for background checks, as now.
6. **Database.** The data moves to the host PostgreSQL database.
7. **Clients.** Use one base URL, `https://<r2p-host>/apps/fitness`, and sign
   in by device code. The front-end guide changes accordingly.

Items 1–4 need nothing from R2P and can be built and tested now with a fake
header.

## 5. Order

| Phase | Where | What | Done when |
|---|---|---|---|
| 0 | fitness | §4 items 1–4 | Two-person tests pass; the backend runs on a socket with a fake identity header |
| 1 | r2p-engine | Manifest v2 (§3) with Weight Lab and media moved over unchanged; proxy streaming, body size, `PUT`, headers; identity headers; app tokens open their own app | Weight Lab works as before; a test service streams SSE through `/apps/<id>/` with an app token |
| 2 | r2p-engine | `service` runtime: unit, user, store, host Postgres, platform socket, egress, backup | A hello-world service survives a reboot and calls inference through its socket |
| 3 | both | Fitness installed as the first service; clients switch to device sign-in | A meal photo logged from the phone on the home network ends in a stored meal |
| 4 | r2p-engine | WireGuard turned on (already planned: MA.5 step 6) | The same, from mobile data over WireGuard |

Phase 4 needs nothing app-specific. Because every app sits under the Gateway's
own name, turning WireGuard on brings them all along.

## 6. Open questions

- **Calendar feeds.** People paste feed URLs from any host, which an egress
  allowlist does not suit. The options are an allowlist of the big providers
  (Google, iCloud, Outlook), or moving calendars onto `r2p-connections` once
  its Google source lands (M25.4).
- **One Postgres or one per app.** Decided 2026-12-18: one shared host
  instance, with a role and a database per app and peer authentication over
  its unix socket.
- **Apps from other repositories.** The registry is reviewed code in
  r2p-engine today. A service built elsewhere (like this one) should still be
  admitted there, by an entry an operator adds, so that no app can grant
  itself anything.
- **An SDK.** The identity headers, the platform-socket client and the health
  conventions could be a small Python package. Build it into fitness first,
  and pull it out when a second service needs it.
