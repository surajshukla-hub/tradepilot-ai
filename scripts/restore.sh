#!/usr/bin/env bash
# Usage: scripts/restore.sh <backup folder> --yes    REPLACES all data of this installation with the backup.
set -euo pipefail
src="$(cd "${1:?Name the backup folder}" && pwd)"; cd "$(dirname "$0")/.."
[ "${2:-}" = "--yes" ] || { echo "This deletes the current database and files of this installation. Add --yes to continue."; exit 2; }
grep -q "^mode=$(sed -n 's/^TP_APP_MODE=//p' .env)$" "$src/manifest.txt" || { echo "The backup was made in a different mode"; exit 1; }
(cd "$src" && grep -E '^[0-9a-f]{64} ' manifest.txt | sha256sum -c --quiet) || { echo "The backup files are damaged"; exit 1; }
docker compose up -d --wait db
docker compose stop api worker >/dev/null
docker compose cp "$src/database.dump" db:/tmp/database.dump >/dev/null
docker compose exec -T db sh -ec 'dropdb -U tradepilot --force --if-exists tradepilot; createdb -U tradepilot tradepilot; pg_restore -U tradepilot -d tradepilot --exit-on-error --no-owner /tmp/database.dump; rm -f /tmp/database.dump'
docker compose up -d --wait api   # the worker starts after the files are back
docker compose exec -T api mkdir -p /data/transfer
docker compose cp "$src/files.tar" api:/data/transfer/files.tar >/dev/null
docker compose exec -T -u root api chmod 644 /data/transfer/files.tar   # the copy keeps the owner and mode of this computer
docker compose exec -T api sh -ec 'tar -tf /data/transfer/files.tar > /dev/null && rm -rf /data/files/* && tar -xf /data/transfer/files.tar -C /data/files && rm -f /data/transfer/files.tar'
docker compose up -d --wait
echo "Restored. Schedules and campaigns that were due in the meantime are skipped or paused, not sent."
