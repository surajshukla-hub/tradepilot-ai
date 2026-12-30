#!/usr/bin/env bash
# Usage: scripts/setup.sh [demo|research|live]    Creates .env (once), builds, starts, and loads the demo data in demo mode.
set -euo pipefail
cd "$(dirname "$0")/.."
mode="${1:-demo}"
case "$mode" in demo|research|live) ;; *) echo "Choose demo, research or live"; exit 2;; esac
command -v docker >/dev/null || { echo "Docker is not installed"; exit 1; }
docker info >/dev/null 2>&1 || { echo "Docker is not running"; exit 1; }
rnd() { head -c 48 /dev/urandom | base64 | tr -dc 'A-Za-z0-9' | cut -c "1-$1"; }
if [ -f .env ]; then
  have="$(sed -n 's/^TP_APP_MODE=//p' .env)"
  [ "$have" = "$mode" ] || { echo ".env is configured for '$have'. Demo and real data must stay apart: use a second copy of this folder for '$mode'."; exit 1; }
  echo "Keeping the existing .env"
else
  umask 077
  sed -e "s/^COMPOSE_PROJECT_NAME=.*/COMPOSE_PROJECT_NAME=tradepilot-$mode/" -e "s/^POSTGRES_PASSWORD=.*/POSTGRES_PASSWORD=$(rnd 32)/" -e "s/^TP_APP_MODE=.*/TP_APP_MODE=$mode/" -e "s/^TP_SECRET_KEY=.*/TP_SECRET_KEY=$(rnd 48)/" .env.example > .env
  if [ "$mode" = demo ]; then
    sed -i.tmp "s/^TP_DEMO_PASSWORD=.*/TP_DEMO_PASSWORD=$(rnd 16)/" .env && rm -f .env.tmp
  else
    read -rp "Owner email: " mail
    sed -i.tmp -e "s/^TP_BOOTSTRAP_OWNER_EMAIL=.*/TP_BOOTSTRAP_OWNER_EMAIL=$mail/" -e "s/^TP_BOOTSTRAP_OWNER_PASSWORD=.*/TP_BOOTSTRAP_OWNER_PASSWORD=$(rnd 20)/" .env && rm -f .env.tmp
  fi
fi
docker compose up -d --build --wait
[ "$mode" = demo ] && docker compose exec -T api python -m app.cli seed-demo
port="$(sed -n 's/^TP_PORT=//p' .env)"
echo; echo "TradePilot is running at http://localhost:${port:-8080}"
if [ "$mode" = demo ]; then echo "Sign in as owner@demo.example.invalid with password: $(sed -n 's/^TP_DEMO_PASSWORD=//p' .env)"
else echo "Sign in with the TP_BOOTSTRAP_OWNER_* values from .env, change the password, then delete TP_BOOTSTRAP_OWNER_PASSWORD from .env."; fi
