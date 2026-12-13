.PHONY: setup db db-stop migrate run test lint openapi eval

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

test: db
	uv run pytest

lint:
	uv run ruff check . && uv run ruff format --check .

openapi:
	uv run python -m fitness.openapi > docs/openapi.json

# Agent scenarios against the real model in .env. Slow and model-dependent; not part of `test`.
eval: db
	uv run python -m evals.run
