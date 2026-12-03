COMPOSE := docker compose --profile core --profile observability

.PHONY: env up down logs key revoke lint test e2e

env:
	@test ! -e .env || { echo ".env already exists" >&2; exit 1; }
	@while IFS= read -r line; do \
		case "$$line" in \
			*=) echo "$$line$$(openssl rand -base64 32 | tr '+/' '-_')" ;; \
			*) echo "$$line" ;; \
		esac; \
	done < .env.example > .env
	@echo "created .env"

up:
	$(COMPOSE) up -d --build --wait

down:
	$(COMPOSE) down

logs:
	$(COMPOSE) logs -f --tail=100

key:
	@test -n "$(name)" || { echo "usage: make key name=<name> [rate=<per min>] [internal_webhook=1]" >&2; exit 2; }
	@$(COMPOSE) exec -T api python -m conveyor.cli.keys create --name "$(name)" \
		$(if $(rate),--rate "$(rate)") $(if $(internal_webhook),--internal-webhook)

revoke:
	@test -n "$(key)" || { echo "usage: make revoke key=<prefix>" >&2; exit 2; }
	@$(COMPOSE) exec -T api python -m conveyor.cli.keys revoke --prefix "$(key)"

lint:
	uv run ruff check
	uv run ruff format --check
	uv run mypy

test:
	uv run pytest

e2e:
	uv run pytest -m e2e --no-cov
