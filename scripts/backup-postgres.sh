#!/usr/bin/env bash
# Back up the PrivacyLens PostgreSQL database using pg_dump.
#
# Usage:
#   scripts/backup-postgres.sh                     # dump to ./backups/privacylens-<ts>.dump
#   BACKUP_DIR=/var/backups scripts/backup-postgres.sh
#   DATABASE_URL=postgresql://... scripts/backup-postgres.sh
#
# Environment:
#   DATABASE_URL  Full Postgres connection URL (default: compose-local dev DB).
#   BACKUP_DIR    Output directory (default: ./backups in the repo root).
#   RETAIN_DAYS   If set to a positive integer, delete dumps older than this
#                 many days from BACKUP_DIR at the end of the run.
#
# The dump uses the custom (-Fc) format, which pg_restore can read selectively
# and compresses by default. Restore with scripts/restore-postgres.sh.
set -euo pipefail

DATABASE_URL="${DATABASE_URL:-postgresql://privacylens:privacylens@localhost:5432/privacylens}"
REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
BACKUP_DIR="${BACKUP_DIR:-${REPO_ROOT}/backups}"
TS="$(date -u +%Y%m%dT%H%M%SZ)"
OUT="${BACKUP_DIR}/privacylens-${TS}.dump"

mkdir -p "${BACKUP_DIR}"

echo "[backup] dumping ${DATABASE_URL%\?*} -> ${OUT}"
pg_dump \
  --format=custom \
  --no-owner \
  --no-privileges \
  --file="${OUT}" \
  "${DATABASE_URL}"

# Sanity check: pg_restore --list must parse the archive.
pg_restore --list "${OUT}" >/dev/null
echo "[backup] ok: $(du -h "${OUT}" | cut -f1) written to ${OUT}"

if [[ -n "${RETAIN_DAYS:-}" && "${RETAIN_DAYS}" =~ ^[0-9]+$ && "${RETAIN_DAYS}" -gt 0 ]]; then
  echo "[backup] pruning dumps older than ${RETAIN_DAYS} days in ${BACKUP_DIR}"
  find "${BACKUP_DIR}" -type f -name 'privacylens-*.dump' -mtime +"${RETAIN_DAYS}" -print -delete
fi
