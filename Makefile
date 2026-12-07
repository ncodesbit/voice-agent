.DEFAULT_GOAL := help
.PHONY: help install dev api agent console token lint format typecheck test check

WORKER := packages/agent/src/receptionist/worker.py

help: ## List targets
	@grep -E '^[a-z-]+:.*## ' $(MAKEFILE_LIST) | awk 'BEGIN {FS = ":.*## "} {printf "  %-10s %s\n", $$1, $$2}'

install: ## Install both packages and the dev tools into .venv
	uv sync --all-packages

dev: ## Run the API and the agent worker together
	$(MAKE) -j2 api agent

api: ## Run the scheduling API on 127.0.0.1:8000 (seeds a SQLite file on first run)
	uv run python -m scheduling_api

agent: ## Run the agent worker against LIVEKIT_URL (debug logging)
	uv run python -m livekit.agents start --dev --log-format colored $(WORKER)

console: ## Talk to the agent through this machine's mic and speakers (no LiveKit server)
	uv run python -m receptionist.worker console

token: ## Print a LiveKit access token for joining a test room
	uv run scripts/dev_token.py

lint: ## Lint and check formatting
	uv run ruff check .
	uv run ruff format --check .

format: ## Apply lint fixes and formatting
	uv run ruff check --fix .
	uv run ruff format .

typecheck: ## Type-check sources, tests and scripts (mypy --strict)
	uv run mypy

test: ## Run the offline test suite
	uv run pytest

check: lint typecheck test ## Everything CI runs
