#!/usr/bin/env bash
set -euo pipefail

DATA_DIR="${VAULT_DATA:-/data}"
mkdir -p "$DATA_DIR"
if [[ "$(id -u)" == "0" ]]; then
  chmod 0700 "$DATA_DIR"
  [[ -d /mnt ]] && chmod 0700 /mnt || true
fi
if [[ -n "${VAULT_STORAGE:-}" ]]; then
  mkdir -p "$VAULT_STORAGE"
fi

PORT="${PORT:-5080}"
CMD="gunicorn --bind 0.0.0.0:${PORT} --workers 1 --threads 4 --timeout 300 app:app"

# Optional Litestream continuous SQLite replication (e.g. Google Cloud Run + GCS bucket)
if [[ -n "${VAULT_LITESTREAM_BUCKET:-}" ]]; then
  REPLICA="gcs://${VAULT_LITESTREAM_BUCKET}/vault.db"
  DB_PATH="${DATA_DIR}/vault.db"
  litestream restore -if-db-not-exists -if-replica-exists -o "$DB_PATH" "$REPLICA"
  exec litestream replicate -exec "$CMD" "$DB_PATH" "$REPLICA"
fi

exec $CMD
