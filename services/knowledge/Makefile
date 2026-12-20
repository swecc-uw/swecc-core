.PHONY: help sync check lint format typecheck test infra run migrate migration check-migrations admin evals

help:
	@echo "make sync                       install dependencies"
	@echo "make check                      lint, type check, migration check and tests"
	@echo "make lint | format | typecheck  ruff and ty"
	@echo "make test                       pytest (needs Postgres and RabbitMQ, see make infra)"
	@echo "make infra                      start Postgres and RabbitMQ from the root compose file"
	@echo "make run                        migrate, then serve on port 8012"
	@echo "make migrate                    apply migrations"
	@echo "make migration m='add column'   generate a migration from model changes"
	@echo "make check-migrations           fail if models and migrations disagree"
	@echo "make admin a='stats'            inspect or remove stored messages"
	@echo "make evals a='report'           model evals, see evals/README.md"

sync:
	uv sync

check: lint typecheck check-migrations test

lint:
	uv run ruff check .
	uv run ruff format --check .

format:
	uv run ruff check --fix .
	uv run ruff format .

typecheck:
	uv run ty check

test:
	uv run pytest

infra:
	docker compose -f ../../docker-compose.yml up -d db rabbitmq

run: migrate
	uv run uvicorn app.main:build --factory --port 8012

migrate:
	uv run alembic upgrade head

migration:
	@test -n "$(m)" || (echo "usage: make migration m='what changed'" && exit 1)
	uv run alembic revision --autogenerate --rev-id $$(printf '%04d' $$(( $$(ls migrations/versions/*.py | wc -l) + 1 ))) -m "$(m)"

check-migrations:
	uv run alembic check

admin:
	uv run python -m app.admin $(a)

evals:
	uv run python -m evals $(a)
