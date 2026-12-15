.DEFAULT_GOAL := help
.PHONY: demo-up demo-down demo-reset demo-ssh owner-role assistant-role help install run test test-shell lint format typecheck openapi openapi-check check migrate revision up down secrets analyze purge prune prune-pulls prune-activity notify

SECRETS_DIR := secrets
SECRET_FILES := postgres_superuser_password postgres_password postgres_app_password redis_password jwt_secret_key smtp_password signing_key mfa_key provider_key postgres_assistant_password redis_assistant_password assistant_key
# Issued by GitHub and Google, never generated: created empty, which leaves that sign-in off.
PROVIDER_SECRET_FILES := github_client_secret google_client_secret generation_api_key web_search_api_key

help: ## Show this help
	@grep -E '^[a-zA-Z_-]+:.*?## .*$$' $(MAKEFILE_LIST) \
		| awk 'BEGIN {FS = ":.*?## "}; {printf "  \033[36m%-12s\033[0m %s\n", $$1, $$2}'

install: ## Install all dependencies (incl. dev) into the uv-managed venv
	uv sync

run: ## Run the API locally with autoreload
	uv run uvicorn src.app.main:app --reload

test: ## Run the test suite, minus the slow shell layer
	uv run pytest -m "not shell" -n auto

test-shell: ## Run compiled scripts on real Ubuntu, Debian and Alpine images
	uv run pytest -m shell

lint: ## Lint the codebase with ruff and check the layer contracts
	uv run ruff check .
	uv run lint-imports

format: ## Autoformat and apply ruff autofixes
	uv run ruff format .
	uv run ruff check --fix .

typecheck: ## Static type check with mypy
	uv run mypy

openapi: ## Regenerate the committed OpenAPI schema
	JWT_SECRET_KEY=$${JWT_SECRET_KEY:-schema-generation-only-not-a-real-secret} \
		uv run python -m src.app.openapi_schema

openapi-check: ## Fail if the committed schema has drifted from the code
	JWT_SECRET_KEY=$${JWT_SECRET_KEY:-schema-generation-only-not-a-real-secret} \
		uv run python -m src.app.openapi_schema --check

check: lint typecheck openapi-check test ## Run lint, typecheck, schema drift and tests

migrate: ## Apply all pending Alembic migrations
	uv run alembic upgrade head

revision: ## Autogenerate a new migration: make revision m="message"
	uv run alembic revision --autogenerate -m "$(m)"

secrets: ## Generate any missing Compose secret files under ./secrets (never overwrites)
	@mkdir -p $(SECRETS_DIR)
	@chmod 700 $(SECRETS_DIR)
	@for name in $(SECRET_FILES); do \
		if [ -s "$(SECRETS_DIR)/$$name" ]; then \
			echo "  keep     $(SECRETS_DIR)/$$name"; \
		else \
			openssl rand -hex 32 | tr -d '\n' > "$(SECRETS_DIR)/$$name"; \
			echo "  generate $(SECRETS_DIR)/$$name"; \
		fi; \
		chmod 644 "$(SECRETS_DIR)/$$name"; \
	done
	@for name in $(PROVIDER_SECRET_FILES); do \
		if [ -e "$(SECRETS_DIR)/$$name" ]; then \
			echo "  keep     $(SECRETS_DIR)/$$name"; \
		else \
			: > "$(SECRETS_DIR)/$$name"; \
			echo "  empty    $(SECRETS_DIR)/$$name (docs/OAUTH_SETUP.md, docs/GENERATION_SETUP.md)"; \
		fi; \
		chmod 644 "$(SECRETS_DIR)/$$name"; \
	done
	@echo "  files are 0644 so non-root containers can read the bind mount;"
	@echo "  the 0700 directory is what keeps other host users out."

owner-role: ## Create the non-superuser schema owner and move an older database to it (idempotent)
	docker compose exec -T db sh /docker-entrypoint-initdb.d/05-owner-role.sh

assistant-role: ## Create the assistant's database role and apply its grants (idempotent)
	docker compose exec -T db sh /docker-entrypoint-initdb.d/20-assistant-role.sh

analyze: ## Review recently published versions whose analysis was dropped or is pending
	docker compose run --rm jobs analyze-pending

purge: ## Delete accounts whose grace period has expired
	docker compose run --rm jobs purge-accounts

prune: ## Remove refresh tokens that expired long ago
	docker compose run --rm jobs prune-tokens

prune-pulls: ## Remove pull audit events older than 90 days
	docker compose run --rm jobs prune-pulls

prune-activity: ## Remove workspace activity older than a year, notifications after 30 days
	docker compose run --rm jobs prune-activity

notify: ## Deliver due notifications (webhooks and email)
	docker compose run --rm jobs deliver-notifications

demo-up: ## Start the demo fleet (needs MACHINE_TOKEN the first time)
	./demo/up.sh

demo-down: ## Stop the demo fleet, keeping its enrolment
	docker compose --env-file demo/.env -f demo/compose.yml down

demo-reset: ## Stop the demo fleet and forget its machines
	docker compose --env-file demo/.env -f demo/compose.yml down -v

demo-ssh: ## SSH into a demo machine: make demo-ssh m=web-1
	@port=$$(case "$(m)" in web-1) echo 2201;; web-2) echo 2202;; db-1) echo 2203;; app-1) echo 2204;; app-2) echo 2205;; app-3) echo 2206;; app-4) echo 2207;; app-5) echo 2208;; *) echo "m= web-1|web-2|db-1|app-1..app-5" >&2; exit 1;; esac); \
	ssh -o StrictHostKeyChecking=no -o UserKnownHostsFile=/dev/null -i demo/id_ed25519 -p $$port demo@127.0.0.1

demo-up: ## Start the demo fleet (MACHINE_TOKEN=ssmt_... the first time)
	./demo/up.sh

demo-down: ## Stop the demo fleet, keeping its enrolment
	docker compose --env-file demo/.env -f demo/compose.yml down

demo-reset: ## Stop the demo fleet and forget its machines
	docker compose --env-file demo/.env -f demo/compose.yml down -v

demo-ssh: ## SSH into a demo machine: make demo-ssh m=web-1
	@port=$$(case "$(m)" in web-1) echo 2201;; web-2) echo 2202;; db-1) echo 2203;; app-1) echo 2204;; app-2) echo 2205;; app-3) echo 2206;; app-4) echo 2207;; app-5) echo 2208;; *) echo "m= web-1|web-2|db-1|app-1..app-5" >&2; exit 1;; esac); \
	ssh -o StrictHostKeyChecking=no -o UserKnownHostsFile=/dev/null -i demo/id_ed25519 -p $$port demo@127.0.0.1

up: secrets ## Start the Docker Compose stack
	docker compose up -d --wait db
	docker compose exec -T db sh /docker-entrypoint-initdb.d/05-owner-role.sh
	docker compose up -d --build

down: ## Stop the Docker Compose stack
	docker compose down
