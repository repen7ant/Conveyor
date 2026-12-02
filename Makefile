COMPOSE := docker compose --profile core --profile observability

.PHONY: up down logs lint test

up:
	$(COMPOSE) up -d --wait

down:
	$(COMPOSE) down

logs:
	$(COMPOSE) logs -f --tail=100

lint:
	uv run ruff check
	uv run ruff format --check
	uv run mypy

test:
	uv run pytest
