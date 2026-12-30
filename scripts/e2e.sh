#!/usr/bin/env bash
# Browser tests against a real API, worker and PostgreSQL. Uses a temporary database that is dropped afterwards.
# Needs: a Python environment with the backend's dev requirements, Node, and a local PostgreSQL role that may create databases.
set -euo pipefail
root="$(cd "$(dirname "$0")/.." && pwd)"
admin="${TP_TEST_ADMIN_URL:-postgresql://tradepilot:tradepilot@localhost:5432/postgres}"
port="${TP_E2E_PORT:-8099}"; db="tp_e2e_$$"; files="$(mktemp -d)"
export TP_APP_MODE=demo TP_SECRET_KEY="e2e-only-$(head -c 24 /dev/urandom | od -An -tx1 | tr -d ' \n')" TP_DEMO_PASSWORD="e2e-demo-password" TP_LOG_LEVEL=WARNING TP_STORAGE_DIR="$files"
export TP_STATIC_DIR="$root/frontend/dist" TP_PUBLIC_BASE_URL="http://localhost:$port" TP_SCHEDULER_TICK_SECONDS=1 TP_WORKER_POLL_SECONDS=0.2
sa="${admin/postgresql:/postgresql+psycopg:}"; export TP_DATABASE_URL="${sa%/*}/$db"
psql "$admin" -qc "CREATE DATABASE $db"
pids=()
cleanup() { for p in "${pids[@]}"; do kill "$p" 2>/dev/null || true; done; wait 2>/dev/null || true; psql "$admin" -qc "DROP DATABASE IF EXISTS $db WITH (FORCE)"; rm -rf "$files"; }
trap cleanup EXIT
cd "$root/frontend" && npx vite build --logLevel warn
cd "$root/backend" && python -m app.cli init && python -m app.cli seed-demo
python -m uvicorn --factory app.api.main:create_app --port "$port" --no-access-log & pids+=($!)
python -m app.workers.main & pids+=($!)
for _ in $(seq 60); do curl -fs "http://localhost:$port/health/ready" >/dev/null && break; sleep 0.5; done
cd "$root/frontend" && TP_E2E_URL="http://localhost:$port" TP_E2E_PASSWORD="$TP_DEMO_PASSWORD" npx playwright test "$@"
