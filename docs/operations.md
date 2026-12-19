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

## Known limits

- **The database accepts any local connection without a password.** It listens on
  loopback only, but anything running on this host can reach it. That is how
  `scripts/dev-db.sh` set it up for development. Moving to the shared host
  PostgreSQL with peer authentication (see `docs/r2p-apps-proposal.md` §3.1) removes
  this.
- **Secrets are read from `.env`** (mode 600), not from systemd credentials. That is
  planned for when the backend runs behind R2P.
- **The API is plain HTTP on the network**, as `make run-lan` was. HTTPS comes with
  the move behind the R2P Gateway. The unit then runs R2P mode on a unix socket
  instead (`--uds`, see the R2P mode section of `docs/decisions.md`).
