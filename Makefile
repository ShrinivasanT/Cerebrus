.DEFAULT_GOAL := help
COMPOSE := docker compose
COMPOSE_TEST := docker compose -f docker-compose.yml -f docker-compose.test.yml
# `up --wait` on every service fails once the one-shot init containers exit, so name the
# long-running services instead: control-plane depends on the one-shots (db-roles, migrate,
# minio-init, obs-init) finishing OK, and the brain services and event receiver are waited on directly.
WAIT := up -d --build --wait control-plane brain-worker brain-scheduler event-receiver brain-api channel-gateway agent dashboard

.PHONY: help setup up down logs ps test test-integration test-access test-agent lint fmt migrate smoke \
	demo-ingest brain-status oauth-dev demo-drive search-as link-code chat approve reject \
	dashboard-dev test-dashboard

help: ## List targets
	@grep -E '^[a-zA-Z_-]+:.*?## ' $(MAKEFILE_LIST) | awk 'BEGIN {FS = ":.*?## "}; {printf "  %-18s %s\n", $$1, $$2}'

setup: ## First-time setup: .env, secrets, start, migrate, smoke test
	./scripts/setup.sh

up: ## Start all services and wait until healthy
	$(COMPOSE) $(WAIT)

down: ## Stop all services (keeps volumes)
	$(COMPOSE) down

logs: ## Follow service logs (make logs s=control-plane)
	$(COMPOSE) logs -f $(s)

ps: ## Show service status
	$(COMPOSE) ps

test: ## Unit tests
	uv run pytest

test-integration: ## Integration tests (publishes Postgres/AMQP on loopback via docker-compose.test.yml)
	$(COMPOSE_TEST) $(WAIT)
	@# Pause the scheduler so it does not queue jobs for the tests' short-lived sources. The
	@# migration tests downgrade to base, so re-run ./scripts/setup.sh afterwards for demo data.
	$(COMPOSE) stop brain-scheduler
	eval "$$(scripts/test_env.sh)" && uv run pytest -m integration; \
	  status=$$?; $(COMPOSE) start brain-scheduler; exit $$status

test-access: ## Access-control suite (must pass before any merge; pauses the scheduler like test-integration)
	$(COMPOSE_TEST) $(WAIT)
	$(COMPOSE) stop brain-scheduler
	eval "$$(scripts/test_env.sh)" && uv run pytest tests/access_control -m integration; \
	  status=$$?; $(COMPOSE) start brain-scheduler; exit $$status

test-agent: ## Agent + Telegram end-to-end suite (fake mode; pauses the scheduler like test-access)
	$(COMPOSE_TEST) $(WAIT)
	$(COMPOSE) stop brain-scheduler
	eval "$$(scripts/test_env.sh)" && uv run pytest tests/agent_e2e -m integration -q; \
	  status=$$?; $(COMPOSE) start brain-scheduler; exit $$status

test-dashboard: ## Dashboard typecheck + unit tests (needs Node 24)
	cd apps/dashboard && npm ci && npm run typecheck && npm test

dashboard-dev: ## Dashboard dev server on :3000 (proxies /api to the control plane on :8000)
	cd apps/dashboard && npm run dev

lint: ## ruff + format check + mypy
	uv run ruff check .
	uv run ruff format --check .
	uv run mypy

fmt: ## Auto-fix lint and format
	uv run ruff check --fix .
	uv run ruff format .

migrate: ## Run control + brain migrations
	$(COMPOSE) run --rm migrate

smoke: ## End-to-end smoke test against the running stack
	uv run python scripts/smoke_test.py

demo-ingest: ## Trigger a backfill of the "Demo Drive" source (fake Drive demo mode)
	@id="$$($(COMPOSE) exec -T brain-worker python -m brain.cli status | uv run python -c \
	  'import json,sys; rows=[r for r in json.load(sys.stdin) if r["name"]=="Demo Drive"]; print(rows[0]["source_id"] if rows else "")')"; \
	[ -n "$$id" ] || { echo "no source named 'Demo Drive'; run ./scripts/setup.sh first" >&2; exit 1; }; \
	$(COMPOSE) exec -T brain-worker python -m brain.cli backfill "$$id"

brain-status: ## Per-source ingestion counts (indexed, skipped, failed, ...)
	$(COMPOSE) exec -T brain-worker python -m brain.cli status

oauth-dev: ## Google OAuth (installed-app flow) for your own Drive; opens a browser
	uv run python scripts/google_oauth_dev.py

# The script runs INSIDE the worker container (python reads it from stdin), so it uses the same
# manifest and the same brain_state volume as the worker: nothing to mount or copy.
#   make demo-drive ARGS="list"
#   make demo-drive ARGS="edit doc_robot_arm 'new text about gripper torque'"
#   make demo-drive ARGS="share pdf_press_kit anyone --link-only"
demo-drive: ## Mutate the fake Drive (ARGS="edit|share|unshare|trash|delete|move|list ...")
	$(COMPOSE) exec -T brain-worker python - $(ARGS) < scripts/demo_drive.py

# Runs the same permission-aware search brain-api uses, as the given user (or "anonymous").
#   make search-as WHO=alice@demo.test Q="robot arm"
search-as: ## Search as a user (WHO=email|anonymous Q="query")
	@[ -n "$(WHO)" ] && [ -n "$(Q)" ] || { echo 'usage: make search-as WHO=alice@demo.test Q="robot arm"' >&2; exit 2; }
	$(COMPOSE) exec -T brain-worker python -m brain.cli search-as "$(WHO)" "$(Q)"

# Prints a one-time Telegram link code for a demo persona (never prints the password or tokens).
#   make link-code WHO=alice@demo.test
link-code: ## One-time bot link code for a demo persona (WHO=alice@demo.test)
	@[ -n "$(WHO)" ] || { echo 'usage: make link-code WHO=alice@demo.test' >&2; exit 2; }
	uv run python scripts/demo_link_code.py "$(WHO)"

# Talks to the bot in fake Telegram mode (TELEGRAM_MODE=fake); FROM is the fake Telegram user id.
#   make chat FROM=1001 MSG="/link ABCDE-FGHJK"
#   make chat FROM=1001 MSG="robot arm gripper torque"
# MSG reaches the shell through the environment, so quotes inside it (e.g. /tool JSON) survive.
chat: export MSG := $(MSG)
chat: ## Send a message to the bot in fake mode (FROM=1001 MSG="...")
	@[ -n "$(FROM)" ] && [ -n "$$MSG" ] || { echo 'usage: make chat FROM=1001 MSG="robot arm gripper torque"' >&2; exit 2; }
	$(COMPOSE) exec -T channel-gateway python -m channel_gateway.cli say --from "$(FROM)" "$$MSG"

# Taps the Approve / Reject button on the latest approval message sent to FROM (fake Telegram mode).
#   make chat FROM=1001 MSG='/tool GITHUB_CREATE_AN_ISSUE {"owner":"acme","repo":"demo","title":"Hi"}'
#   make approve FROM=1001
approve: ## Tap Approve on the latest approval request (FROM=1001, fake mode)
	@[ -n "$(FROM)" ] || { echo 'usage: make approve FROM=1001' >&2; exit 2; }
	$(COMPOSE) exec -T channel-gateway python -m channel_gateway.cli press --from "$(FROM)" --approve

reject: ## Tap Reject on the latest approval request (FROM=1001, fake mode)
	@[ -n "$(FROM)" ] || { echo 'usage: make reject FROM=1001' >&2; exit 2; }
	$(COMPOSE) exec -T channel-gateway python -m channel_gateway.cli press --from "$(FROM)" --reject
