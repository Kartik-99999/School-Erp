# Disaster Recovery

## Backups

Nightly logical backups run from cron on the VM
(`deploy/backup/pg_backup.sh`): `pg_dump` (custom format) → AES-256-CBC
encryption (PBKDF2, `BACKUP_ENCRYPTION_PASSPHRASE`) → rclone to S3
(`BACKUP_RCLONE_REMOTE`, same region as the VM). Self-hosted Postgres has no
point-in-time recovery: these dumps ARE the DR plan. Keep the passphrase in
the password manager — a backup without it is unrecoverable.

## Restore (verified drill 2026-12-04)

Restored an encrypted dump of a fully-migrated database into a fresh database
and verified it: 85/85 tables, 85/85 RLS policies, Alembic head
`0001_baseline`, `python -m app.db.rls_verify` → enforced, and 8/8 RLS
isolation tests green against the restored copy.

```bash
# 1. Fetch the backup and decrypt it (passphrase from the password manager).
rclone copy "$BACKUP_RCLONE_REMOTE/<file>.enc" /tmp/
openssl enc -d -aes-256-cbc -pbkdf2 -in /tmp/<file>.enc \
  -pass "pass:$BACKUP_ENCRYPTION_PASSPHRASE" -out /tmp/restore.dump

# 2. Restore into a FRESH database first (never --clean into live on step 1).
psql -U "$POSTGRES_USER" -c "CREATE DATABASE erp_restore_check;"
pg_restore -U "$POSTGRES_USER" -d erp_restore_check /tmp/restore.dump

# 3. Verify before cutover.
psql -U "$POSTGRES_USER" -d erp_restore_check -c \
  "SELECT count(*) FROM pg_tables WHERE schemaname='public';"
POSTGRES_DB=erp_restore_check python -m app.db.rls_verify   # must print "RLS enforced."
POSTGRES_DB=erp_restore_check alembic current                # must print the head revision

# 4. Cut over: stop the app, restore into the live database, restart.
docker compose stop backend
pg_restore -U "$POSTGRES_USER" -d "$POSTGRES_DB" --clean /tmp/restore.dump
alembic upgrade head        # converges any schema drift since the backup
docker compose up -d backend
curl -fsS http://127.0.0.1:8000/readyz   # must report ready:true
```

RPO = 24h (nightly dumps); RTO ≈ 30 min (download + restore + verify).
Re-run this drill after any backup-pipeline change.

## Readiness

- `GET /health` — process alive (used by humans).
- `GET /readyz` — serving traffic is safe: database reachable AND schema at
  the Alembic head. The backend Docker HEALTHCHECK and the deploy
  verification gate use it; point load-balancer health checks here too.
- Every response carries `X-Request-ID`, also stamped on audit rows — join
  app logs to audit rows on it.
