# Database Migrations

All schema changes go through **Alembic** (`backend/alembic/`). One command
converges empty and existing databases:

```bash
cd backend && PYTHONPATH=. alembic upgrade head
```

(`backend/db_bringup.sh` — used by the deploy `migrate` job — is a thin
wrapper around the same command.)

## How it works

- **Baseline (`0001_baseline`)**: runs the historical bring-up in canonical
  order — `db/schema.sql`, the `create_*` table scripts, the `migrate_*`
  column scripts, then `enable_rls.py`. Every step is idempotent, so the
  baseline safely re-runs on databases that predate Alembic (no stamp
  procedure needed, though `alembic stamp 0001_baseline` also works).
- **Migrations run as the DB owner** (`async_database_uri`), never the app
  role — DDL plus RLS role/policy management need it.
- **New tables are covered**: `enable_rls.py` runs inside the baseline and
  the production startup gate refuses to boot when any `school_id` table
  lacks a policy (see `app/db/rls_verify.py`). Re-run `enable_rls.py` after
  any migration that adds tables (future revisions should do this in-band
  where practical).

## Writing a new migration

```bash
cd backend && PYTHONPATH=. alembic revision --autogenerate -m "add foo to bars"
```

1. **Inspect the generated diff** — autogenerate is a draft, never gospel.
   Check table/column names, types, nullability, defaults, indexes, and FKs
   against the model change.
2. Keep migrations **idempotent where cheap** (`IF NOT EXISTS`) and
   **transactional** (default: one transaction per revision).
3. Write a **`downgrade()`** whenever one is safe (additive changes); for
   destructive changes, make `downgrade()` raise with an explanation instead
   of silently dropping data.
4. If the revision adds a table with `school_id`, add its RLS policy in the
   same revision (or re-run `enable_rls.py` immediately after).
5. Test on a **disposable database** before pushing:
   ```bash
   createdb erp_migtest
   POSTGRES_DB=erp_migtest alembic upgrade head
   ```
6. Never edit a revision that has already been applied anywhere shared —
   write a new one.

## History & superseded scripts

Before Alembic, schema was managed by `db/schema.sql` plus ad-hoc scripts
(still present under `backend/` and executed by the baseline; do not add new
ones). These historical scripts are **superseded** (their tables already live
in `db/schema.sql`) and intentionally NOT wired into the baseline:

- `create_appointments_tables.py`, `create_galleries_tables.py`,
  `create_notifications_tables.py`, `create_polls_tables.py`,
  `migrate_user_active_year.py`

`generate_*` scripts are data/secret generators, not migrations, and are also
not wired in.
