# PostgreSQL Backup & Restore

PrivacyLens stores all durable state in PostgreSQL — the ε-ledger, the audit
log, user accounts, and (soon) the dataset registry. Redis and the Parquet
fixtures are **not** part of the backup set:

- **Redis** is a cache for cross-replica state (sim cache, attack-detector
  window, rate limit). Losing it degrades to in-process state on warm-up; no
  privacy guarantees are lost.
- **Parquet dataset files** are generated fixtures (`python data/generate_demo.py`)
  — regenerate, don't back up.

Everything else that matters — including the audit log used for compliance
— lives in Postgres, so Postgres is what we back up.

## Scripts

Two shell scripts live in `scripts/`:

- `scripts/backup-postgres.sh` — dumps the DB using `pg_dump -Fc` (custom /
  compressed format that `pg_restore` reads selectively).
- `scripts/restore-postgres.sh` — restores a dump with `pg_restore --clean
  --if-exists`.

Both honor `DATABASE_URL` (default: the docker-compose dev DB). The backup
script also respects `BACKUP_DIR` (default: `./backups/`) and `RETAIN_DAYS`
(optional, prunes older dumps at the end of the run).

## Taking a backup

Against a locally-running compose stack:

```bash
# writes to ./backups/privacylens-<utc-timestamp>.dump
scripts/backup-postgres.sh
```

Against a remote / production DB:

```bash
DATABASE_URL="postgresql://USER:PASS@host:5432/privacylens" \
  BACKUP_DIR=/var/backups/privacylens \
  RETAIN_DAYS=14 \
  scripts/backup-postgres.sh
```

The script:

1. Runs `pg_dump --format=custom --no-owner --no-privileges`.
2. Sanity-checks the resulting archive with `pg_restore --list`.
3. Optionally prunes dumps older than `RETAIN_DAYS`.

## Scheduling

For dev / low-stakes production, a single daily cron line is enough. As the
`privacylens` user:

```cron
# Daily at 02:30 UTC; keep 14 days of dumps.
30 2 * * * DATABASE_URL=postgresql://USER:PASS@host:5432/privacylens \
             BACKUP_DIR=/var/backups/privacylens \
             RETAIN_DAYS=14 \
             /opt/privacylens/scripts/backup-postgres.sh \
             >> /var/log/privacylens-backup.log 2>&1
```

Ship dumps off-host (`aws s3 cp`, `rclone`, whatever) before the retention
window expires — keeping them only on the DB host defeats the point.

## Restoring

**Restore is destructive.** It drops and re-creates objects in the target DB
using `pg_restore --clean --if-exists`. Always run against a fresh or
throwaway database first to validate the dump, and take a new backup of the
current state before pointing the script at anything you care about.

```bash
# 1. Stop the backend so nothing writes during the restore.
docker compose stop backend

# 2. (Optional but recommended) back up the current state first.
scripts/backup-postgres.sh

# 3. Restore the chosen dump.
scripts/restore-postgres.sh ./backups/privacylens-20260422T020000Z.dump

# 4. Re-apply any migrations that post-date the dump, then start the backend.
docker compose run --rm backend-migrate alembic upgrade head
docker compose start backend
```

The restore script prompts for 5 seconds before touching the target so you can
Ctrl-C if you aimed it at the wrong DB.

## Verifying a backup

The backup is only as good as the last time you restored it. Once per
release cycle, restore the latest dump into a scratch database and spot-check:

```bash
# spin up an empty scratch DB
createdb privacylens_restore_test

DATABASE_URL="postgresql://USER:PASS@host:5432/privacylens_restore_test" \
  scripts/restore-postgres.sh /var/backups/privacylens/latest.dump

psql "$DATABASE_URL" -c "SELECT count(*) FROM audit_logs;"
psql "$DATABASE_URL" -c "SELECT count(*) FROM budget_ledger;"
```

If the audit log and budget ledger row counts look plausible, the dump is
usable.

## What a clean restore cannot give you back

`pg_dump` captures committed rows only. In-flight state — an uncommitted
epsilon reservation, a sim-cache entry in Redis, a WebSocket progress event
— is lost. That's fine: the reservations time out or get rolled back on
restart, and Redis rebuilds on demand.
