.PHONY: setup db db-stop migrate run run-lan test lint openapi eval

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
# token, because the API has no sign-in of its own.
run-lan: migrate
	@grep -Eq '^FITNESS_API_TOKEN=.{32,}' .env || { echo "Set FITNESS_API_TOKEN in .env first (at least 32 characters)"; exit 1; }
	uv run uvicorn fitness.app:create_app --factory --host 0.0.0.0 --port 8000

test: db
	uv run pytest

lint:
	uv run ruff check . && uv run ruff format --check .

openapi:
	uv run python -m fitness.openapi > docs/openapi.json

# Agent scenarios against the real model in .env. Slow and model-dependent; not part of `test`.
eval: db
	uv run python -m evals.run
