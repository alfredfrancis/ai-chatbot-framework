# Common tasks. Run `make help` for the list.
PY ?= .venv/bin/python
PIP ?= .venv/bin/pip

.PHONY: help setup dev api web test test-fast e2e e2e-docker e2e-replicas lint format check check-generated evals evals-real migration version build sandbox-image up up-dev down down-dev

help:
	@grep -E '^[a-z-]+:.*?## ' $(MAKEFILE_LIST) | awk -F':.*?## ' '{printf "  %-12s %s\n", $$1, $$2}'

setup: ## Install backend (venv) and frontend dependencies
	python3 -m venv .venv
	$(PIP) install -e "backend[dev]"
	cd frontend && OPENUI_TELEMETRY_DISABLED=1 npm install

api: ## Run the API on :8000 with reload (sandbox=docker unless ACF_SANDBOX=local)
	cd backend && ../$(PY) -m uvicorn acf.main:app --reload --port 8000

web: ## Run the web app on :5173 (proxies /api to :8000)
	cd frontend && npm run dev

dev: ## Run API and web app together
	$(MAKE) -j2 api web

test: ## Backend tests (Docker tests run when a daemon is available)
	cd backend && ../$(PY) -m pytest -q

test-fast: ## Backend tests without Docker
	cd backend && ../$(PY) -m pytest -q -m "not docker"

e2e: ## Build the web app and run Playwright end-to-end tests (local sandbox)
	cd frontend && npm run build && npm run e2e

e2e-docker: ## End-to-end tests against real Docker sandboxes
	cd frontend && npm run build && E2E_SANDBOX=docker npm run e2e

migration: ## Write a migration for model changes: make migration m="add foo to tasks"
	cd backend && ../.venv/bin/alembic revision --autogenerate -m "$(m)"

e2e-replicas: ## End-to-end tests against two app processes sharing run state (needs redis-server)
	cd frontend && npm run build && E2E_REPLICAS=2 npm run e2e

version: ## Set the release version everywhere: make version v=2.0.0-beta.2
	python3 scripts/set_version.py $(v)

lint: ## Lint and typecheck everything
	cd backend && ../.venv/bin/ruff check . && ../.venv/bin/ruff format --check .
	cd frontend && npm run typecheck

check: lint check-generated test-fast ## Before you push: lint, design rules, generated files, build, backend tests without Docker
	@echo "make check: ok. UI changes also need make e2e; sandbox/MCP changes make e2e-docker (AGENTS.md)."

check-generated: ## Design rules, agent guard, build; fail if a generated file was stale or hand-edited
	python3 scripts/agent/guard.py --self-test
	cd frontend && npm run -s check:design
	scripts/check-generated.sh

evals: ## Evals through the production code path; offline with the fake model (s=<suite> for one)
	cd backend && ../$(PY) -m evals $(if $(s),--suite $(s),)

evals-real: ## Evals against the real model in ACF_LLM_* (needs ACF_LLM_API_KEY), graded by the LLM judge
	cd backend && ../$(PY) -m evals --real --judge $(if $(s),--suite $(s),)

format: ## Auto-format Python
	cd backend && ../.venv/bin/ruff format . && ../.venv/bin/ruff check --fix .

sandbox-image: ## Build the per-user sandbox image
	docker build -t acf-sandbox:latest sandbox

build: sandbox-image ## Build the app image
	docker build -t ai-chatbot-framework:latest .

up: ## Production: Caddy + HTTPS on ACF_DOMAIN (see .env.example); pulls published images
	docker compose up -d

down: ## Stop the production stack
	docker compose down

up-dev: ## Development in Docker: hot reload, real sandboxes, fake model (web on :5173)
	docker compose -f docker-compose.dev.yml up --build

down-dev: ## Stop the development stack
	docker compose -f docker-compose.dev.yml down
