#!/usr/bin/env bash
# Restore a PrivacyLens PostgreSQL dump produced by scripts/backup-postgres.sh.
#
# Usage:
#   scripts/restore-postgres.sh path/to/privacylens-<ts>.dump
#   DATABASE_URL=postgresql://... scripts/restore-postgres.sh <dump>
#
# WARNING: this is destructive. It drops and recreates the target schema before
# restoring. Always run against an empty / throwaway database first — do NOT
# aim it at a live prod DB without a maintenance window and a fresh backup of
# the current state.
#
# The script uses pg_restore --clean --if-exists so objects are dropped before
# they are re-created, making the restore idempotent on a pre-existing schema.
set -euo pipefail

if [[ $# -lt 1 ]]; then
  echo "usage: $0 <dump-file>" >&2
  exit 2
fi

DUMP="$1"
if [[ ! -f "${DUMP}" ]]; then
  echo "dump not found: ${DUMP}" >&2
  exit 2
fi

DATABASE_URL="${DATABASE_URL:-postgresql://privacylens:privacylens@localhost:5432/privacylens}"

echo "[restore] target:  ${DATABASE_URL%\?*}"
echo "[restore] source:  ${DUMP} ($(du -h "${DUMP}" | cut -f1))"
echo "[restore] WARNING: this will overwrite objects in the target DB."
echo "[restore] press Ctrl-C within 5s to abort..."
sleep 5

pg_restore \
  --clean \
  --if-exists \
  --no-owner \
  --no-privileges \
  --exit-on-error \
  --dbname="${DATABASE_URL}" \
  "${DUMP}"

echo "[restore] ok"
echo "[restore] REMINDER: run 'alembic upgrade head' if the backup predates recent migrations."
