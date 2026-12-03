#!/usr/bin/env bash
# DB bring-up entry point: delegates to Alembic (single source of truth).
#
#   backend/db_bringup.sh            (run from backend/; used by the deploy
#                                    `migrate` job and local onboarding)
#
# Runs every migration from the baseline through head: schema + all create/
# migrate scripts + RLS, all idempotent, converging both empty and existing
# databases. Reads the OWNER connection from the environment/app settings.
# See docs/MIGRATIONS.md.
set -euo pipefail
cd "$(dirname "$0")"
alembic upgrade head
