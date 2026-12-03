"""Baseline: full bring-up (schema.sql + create/migrate scripts + RLS).

Revision ID: 0001_baseline
Revises:
Create Date: 2026-12-04

This is the Alembic baseline for a brownfield database: upgrading an EMPTY
database runs the entire historical bring-up in the canonical order (the same
steps as backend/db_bringup.sh). Every step is idempotent (apply_schema skips
when `schools` exists; scripts use IF NOT EXISTS / guarded DDL), so running
it against an EXISTING database converges it instead of failing — no separate
stamp procedure needed, though `alembic stamp 0001_baseline` also works to
adopt Alembic on a database you know is current.

Superseded (NOT wired here, tables live in db/schema.sql):
  create_appointments_tables, create_galleries_tables,
  create_notifications_tables, create_polls_tables, migrate_user_active_year.

All future schema changes MUST be new Alembic revisions (see docs/MIGRATIONS.md),
not new ad-hoc scripts.
"""

import os
import subprocess
import sys

from alembic import op

revision = "0001_baseline"
down_revision = None
branch_labels = None
depends_on = None

BACKEND_DIR = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

# Canonical bring-up order (mirrors backend/db_bringup.sh + CI).
STEP_MODULES = [
    "create_academics_tables",
    "create_student_portal_tables",
    "create_messaging_tables",
    "create_activities_tables",
    "create_feature_tables",
    "migrate_student_fields",
    "migrate_db_hardening",
    "migrate_class",
    "migrate_fee_schedule",
    "migrate_admissions_enquiry",
    "migrate_razorpay_per_tenant",
    "migrate_whatsapp_optional",
    "migrate_fee_options",
    "migrate_resources",
    "migrate_token_version",
    "migrate_storage_keys",
    "migrate_audit_request_id",
    "migrate_payment_intents",
    "migrate_pii_encryption",
]


def _run(*args: str) -> None:
    # Steps run as subprocesses (Alembic invokes upgrade() synchronously while
    # the steps are async scripts with their own engines). Same interpreter,
    # backend/ cwd, inherited env (DB settings flow through).
    subprocess.run([sys.executable, *args], cwd=BACKEND_DIR, check=True)


def upgrade() -> None:
    schema_path = os.path.abspath(os.path.join(BACKEND_DIR, "..", "db", "schema.sql"))
    _run("apply_schema.py", schema_path)
    for name in STEP_MODULES:
        _run(f"{name}.py")
    _run("enable_rls.py")


def downgrade() -> None:
    # Dev-only escape hatch: the baseline has no meaningful partial rollback
    # (it builds the whole schema), so downgrade wipes the schema. Refused
    # outside development to make "alembic downgrade" safe to typo in prod.
    from app.core.config import settings

    if settings.ENVIRONMENT.strip().lower() != "development":
        raise RuntimeError(
            "Baseline downgrade drops the whole schema — allowed in development only."
        )
    op.execute("DROP SCHEMA public CASCADE; CREATE SCHEMA public;")
