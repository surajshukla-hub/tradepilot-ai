#!/usr/bin/env bash
# Usage: scripts/backup.sh [folder]    Writes database.dump, files.tar and manifest.txt to backups/<time>.
# The backup contains confidential data and is not encrypted: store it on an encrypted drive.
set -euo pipefail
cd "$(dirname "$0")/.."
out="${1:-backups}/$(date +%Y%m%d-%H%M%S)"; umask 077; mkdir -p "$out"
trap 'docker compose start worker >/dev/null' EXIT
docker compose stop worker >/dev/null   # no job may write files between the two copies
docker compose exec -T db pg_dump -U tradepilot -d tradepilot -Fc -f /tmp/database.dump
docker compose cp db:/tmp/database.dump "$out/database.dump" >/dev/null
docker compose exec -T db rm -f /tmp/database.dump
docker compose exec -T api sh -c 'mkdir -p /data/transfer && tar -cf /data/transfer/files.tar -C /data/files .'
docker compose cp api:/data/transfer/files.tar "$out/files.tar" >/dev/null
docker compose exec -T api rm -f /data/transfer/files.tar
{ echo "created=$(date -u +%Y-%m-%dT%H:%M:%SZ)"; echo "mode=$(sed -n 's/^TP_APP_MODE=//p' .env)"; echo "schema=$(docker compose exec -T db psql -U tradepilot -d tradepilot -Atc 'select version_num from alembic_version')"; (cd "$out" && sha256sum database.dump files.tar); } > "$out/manifest.txt"
chmod 600 "$out"/*
echo "Backup written to $out"
echo "Keep TP_SECRET_KEY from .env in a separate safe place. The backup cannot be used without it."
