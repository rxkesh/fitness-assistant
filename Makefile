.PHONY: setup db db-stop migrate run run-lan run-r2p test lint openapi eval

setup:
	uv sync
	scripts/dev-db.sh install

db:
	scripts/dev-db.sh start

db-stop:
	scripts/dev-db.sh stop

migrate: db
	uv run alembic upgrade head

run: migrate
	uv run uvicorn fitness.app:create_app --factory --host 127.0.0.1 --port 8000 --reload

# Reachable from other devices on the network. Refuses to start without an access
# token; serves HTTPS when FITNESS_TLS_CERT_FILE and FITNESS_TLS_KEY_FILE are set.
run-lan: migrate
	uv run python -m fitness.serve

# Behind R2P (docs/r2p-apps-proposal.md): R2P sign-in, served only on a unix socket for
# the R2P edge to forward to. The shared token is for the other modes, so it is blanked.
run-r2p: migrate
	FITNESS_AUTH_MODE=r2p FITNESS_ROOT_PATH=/apps/fitness FITNESS_API_TOKEN= \
		uv run python -m fitness.serve --uds .dev/fitness.sock

test: db
	uv run pytest

lint:
	uv run ruff check . && uv run ruff format --check .

openapi:
	uv run python -m fitness.openapi > docs/openapi.json

# Agent scenarios against the real model in .env. Slow and model-dependent; not part of `test`.
eval: db
	uv run python -m evals.run
