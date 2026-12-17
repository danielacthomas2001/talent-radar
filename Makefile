.PHONY: install lint format test db-up db-down db-migrate

install:
	uv sync

lint:
	uv run ruff check .
	uv run ruff format --check .

format:
	uv run ruff check --fix .
	uv run ruff format .

test:
	uv run pytest

db-up:
	docker compose up -d --wait

db-down:
	docker compose down

db-migrate:
	uv run alembic upgrade head
