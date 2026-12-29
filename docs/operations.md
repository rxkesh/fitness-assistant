# Running the backend as a service

The backend runs as two systemd **user** services that start at boot:

| Unit | What it runs |
|---|---|
| `fitness-db.service` | The project-local PostgreSQL in `.dev/`, on 127.0.0.1:54329 only |
| `fitness-api.service` | `python -m fitness.serve`, as `make run-lan` does, with settings from `.env`. It needs `fitness-db` |

The units are templates in `deploy/systemd/`. `scripts/service.sh` renders them with
this checkout's path and installs them into `~/.config/systemd/user/`. No root is
needed. They start at boot rather than at login because lingering is on for the
account (`loginctl show-user $USER -p Linger`). If it is off, turning it on takes
`sudo loginctl enable-linger $USER`.

## Commands

```bash
scripts/service.sh install    # once: render, enable, start
scripts/service.sh status     # both units, and whether the API answers
scripts/service.sh logs       # follow the API's log
scripts/service.sh restart    # restart the API
scripts/service.sh uninstall  # stop, disable, remove (the data stays)
```

Before `install`, stop anything started by hand: `make db-stop`, and any `make run`
or `make run-lan`. `install` refuses while either is running.

While the services run, use them rather than `make run-lan`. `make test` and
`make migrate` work as before: they use the same database server.

## Updating

The server never migrates on its own. If the database schema is older than the code,
it refuses to start (exit status 3, not retried), and `scripts/service.sh logs` says
so. To update:

```bash
git pull
systemctl --user stop fitness-api
.dev/pg/bin/pg_dump -h 127.0.0.1 -p 54329 -U fitness -Fc fitness > backup-$(date +%F).dump
make migrate
systemctl --user start fitness-api
```

After a change to the dependencies, run `uv sync` before starting: the service never
installs packages itself (`uv run --no-sync`).

## What restarts and what does not

- **A crash** of either service: restarted after 5 seconds.
- **A refusal**, meaning bad settings in `.env` or an unmigrated schema: not
  restarted, because retrying cannot help. Fix it, then
  `systemctl --user start fitness-api`.
- **Stopping the database** stops the API too.

## Switching to R2P

R2P serves fitness at `https://<r2p host>/apps/fitness/` (R2P plan AF.3b, merged
2026-12-19, HTTP API 0.35.0): its Gateway signs people in, sends the API who they
are, and forwards over this host's unix socket. The service keeps running from this
checkout as your user; only `.env` changes.

**Not before** you have accepted R2P's ADR 0019 (`docs/architecture/decisions/0019-…`
in r2p-engine). R2P's own steps are its `docs/deployment/gpu-apps.md` §7.1.

1. **R2P's side**, from r2p-engine on this host (§7.1 there): `owner = "richu"`
   under `[gpu.services.fitness]` in `deploy/site.toml`, then
   `python -m scripts.site service fitness` and the `sudo` line it prints. Check:
   `stat -c '%a %U:%G' /run/r2p-svc/fitness` shows `2750 richu:www-data`.
2. **Your R2P id.** Sign in to R2P and read `principal.id` from `GET /auth/me`.
3. **Stop and back up:**
   ```bash
   systemctl --user stop fitness-api
   .dev/pg/bin/pg_dump -h 127.0.0.1 -p 54329 -U fitness -Fc fitness > backup-$(date +%F).dump
   ```
4. **Move your data** to your R2P id (dry run first; it lists what moves):
   ```bash
   uv run python -m fitness.identity move dev:local-user r2p:<your id> --dry-run
   uv run python -m fitness.identity move dev:local-user r2p:<your id>
   ```
5. **Settings.** Keep a copy for going back: `cp -p .env .dev/env.before-r2p`
   (`.dev/` is not tracked, and `-p` keeps the file's mode 600). Then in `.env`:
   `FITNESS_AUTH_MODE=r2p`,
   `FITNESS_ROOT_PATH=/apps/fitness`,
   `FITNESS_SOCKET_PATH=/run/r2p-svc/fitness/http.sock`, and remove
   `FITNESS_API_TOKEN`, `FITNESS_TLS_CERT_FILE`, `FITNESS_TLS_KEY_FILE` and
   `FITNESS_CORS_ORIGINS` (R2P mode refuses to start with any of them).
6. **Start and check** the socket:
   ```bash
   systemctl --user start fitness-api
   stat -c '%a %G' /run/r2p-svc/fitness/http.sock    # 660 www-data
   sudo -u nobody curl -s --unix-socket /run/r2p-svc/fitness/http.sock http://x/healthz  # must fail
   ```
7. **R2P's edge and Pi** (§7.1 steps 4–6 there), then from a phone with a token
   from the app's device sign-in: `GET https://<r2p host>/apps/fitness/healthz`
   answers; `/apps/fitness/v1/profile` shows your profile.
8. **Close the old way in:** the firewall rule for port 8000, and the shared token
   in the clients.

**Going back:** stop the service, restore `.env` (`cp -p .dev/env.before-r2p .env`),
move the data back (`uv run python -m fitness.identity move r2p:<your id>
dev:local-user`, dry run first), and start it. If step 8 is done, open port 8000
again and give the clients the shared token. The dump from step 3 is the last
resort: it holds everything as it was before the move.

**The bundled scripts** (`chat.py`, `meal.py`, `plan.py`) then go through R2P like any
other client. In `.env`, set `FITNESS_CLIENT_URL=https://<r2p host>/apps/fitness`, and
`FITNESS_CLIENT_CA_FILE` to R2P's browser root if this machine does not trust it (a
public certificate: the copy you put on your phones). Then sign them in once:

```bash
uv run python scripts/signin.py
```

It prints a code and a link. Open the link where you are signed in to R2P, check the
app is "fitness", choose how long it stays signed in, and Allow. The token, bound to
fitness, goes to `.dev/client-token` (mode 600) and is never shown; it is listed on
R2P's page under API tokens as "fitness scripts on <host>", where you can revoke it.
Run it again when it expires. `scripts/service.sh status` checks the socket itself.

**Model calls as each person** (R2P API 0.41.0, its ADR 0016). **Switched on
2026-12-22**: fitness runs on its service token alone; the shared
`FITNESS_INFERENCE_API_KEY` is removed and its token revoked. At start the journal
says how model calls go (`Model calls: as each person, with fitness's service
token, …`). How it was switched, for another install:

1. **R2P's side:** fitness's `on_behalf` grants in `deploy/site.toml` (`inference`,
   and `load` if people's requests may load a model), deployed; then a service token
   for fitness (`r2p-auth service-token create`). Never paste it into a chat.
2. **In `.env`:** `FITNESS_INFERENCE_SERVICE_TOKEN=<that token>`, and
   `FITNESS_INFERENCE_CA_FILE` set to the root that signs the Gateway's certificate
   (R2P's browser root, the file `FITNESS_CLIENT_CA_FILE` names). Restart
   (`scripts/service.sh restart`).
3. **Check:** an agent turn from the app works, and R2P's usage page shows it as
   yours, through fitness. Someone who has not started Fitness sees
   `403 r2p_sign_in_required` on model features (below).
4. **Then** remove `FITNESS_INFERENCE_API_KEY` from `.env`, and revoke that token on
   R2P's page.

**For every account** (R2P API 0.47.0, its M28.5). Built, not switched on yet. R2P
offers Fitness to everyone: a person taps Start on R2P's Apps page once, or allows the
app's sign-in on their phone, which starts it too. fitness acts for whoever started it,
and for nobody else; Stop on the same page ends that. To move an install:

1. **R2P first:** its new version deployed, with fitness `everyone = true`. From then
   on model features need the Start, also for people who used fitness before: tap it
   once on the Apps page. Records, plans and logs are not affected.
   That page needs R2P 0.44.0 or later on the Gateway Pi too, so do both hosts at once.
2. **This code second**, with its pinned `r2p-app`: stop the service, `git pull`,
   `uv sync`, start it (`scripts/service.sh restart`). There is no migration.
3. **The key:** in R2P's main checkout, `python -m scripts.site app-key fitness`. Then
   in `.env` set `FITNESS_INFERENCE_SERVICE_TOKEN_FILE` to the file it names, remove
   `FITNESS_INFERENCE_SERVICE_TOKEN`, and restart. fitness renews this one itself in
   its last 30 days and keeps the next one beside it (`.renewed`).
4. **Check** a chat from the app, then end the old key with `r2p-auth service-token
   revoke` and its id from `r2p-auth service-token list`.

**Going back:** remove `FITNESS_INFERENCE_SERVICE_TOKEN`, make a new R2P API token
for `FITNESS_INFERENCE_API_KEY` (the old one is revoked), and restart.

**The model:** `Inkling-2-Mini-UD-Q8_K_XL`, R2P's site default, which stays loaded.
A load on someone's behalf never unloads another person's model, so with the GPU
full a model that is not already loaded (qwen3.8-27b, say) is refused for everyone.

**What stays as it is:** the database (still this repository's PostgreSQL).
`GET /v1/calendar.ics` cannot be subscribed to
behind R2P, because calendar apps cannot sign in; writing events to your calendar
through R2P (its M25.6) replaces it.

## Known limits

- **The database accepts any local connection without a password.** It listens on
  loopback only, but anything running on this host can reach it. That is how
  `scripts/dev-db.sh` set it up for development. Moving to the shared host
  PostgreSQL with peer authentication (see `docs/r2p-apps-proposal.md` §3.1) removes
  this.
- **Secrets are read from `.env`** (mode 600), not from systemd credentials. That is
  planned for when the backend runs behind R2P.
- **The API is plain HTTP on the network**, as `make run-lan` was. HTTPS comes with
  the move behind the R2P Gateway (above), where the unit runs R2P mode on a unix
  socket instead.
