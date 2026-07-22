.DEFAULT_GOAL := help
.PHONY: help install run test lint format typecheck check migrate revision up down

help: ## Show this help
	@grep -E '^[a-zA-Z_-]+:.*?## .*$$' $(MAKEFILE_LIST) \
		| awk 'BEGIN {FS = ":.*?## "}; {printf "  \033[36m%-12s\033[0m %s\n", $$1, $$2}'

install: ## Install all dependencies (incl. dev) into the uv-managed venv
	uv sync

run: ## Run the API locally with autoreload
	uv run uvicorn src.app.main:app --reload

test: ## Run the test suite
	uv run pytest

lint: ## Lint the codebase with ruff
	uv run ruff check .

format: ## Autoformat and apply ruff autofixes
	uv run ruff format .
	uv run ruff check --fix .

typecheck: ## Static type check with mypy
	uv run mypy

check: lint typecheck test ## Run lint, typecheck and tests

migrate: ## Apply all pending Alembic migrations
	uv run alembic upgrade head

revision: ## Autogenerate a new migration: make revision m="message"
	uv run alembic revision --autogenerate -m "$(m)"

up: ## Start the Docker Compose stack
	docker compose up -d --build

down: ## Stop the Docker Compose stack
	docker compose down
