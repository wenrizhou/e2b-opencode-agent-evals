ENV_FILE ?= .env

.PHONY: dev dev-local build up down logs restart

# ── 本地开发（默认读取 .env，带热重载）──────────────────────
dev:
	set -a; . ./$(ENV_FILE); set +a; uvicorn arena_plugin.api:app --reload --host 0.0.0.0 --port 8000

dev-local:
	ARENA_PLUGIN_DB_TYPE=sqlite ARENA_PLUGIN_DB=arena_plugin_local.sqlite uvicorn arena_plugin.api:app --reload --host 0.0.0.0 --port 8000

# ── Docker ───────────────────────────────────────────────
build:
	docker compose build

up:
	docker compose up -d

down:
	docker compose down

logs:
	docker compose logs -f arena-plugin

restart:
	docker compose restart arena-plugin
