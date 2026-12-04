"""Add the audit correlation column `audit_logs.request_id` (idempotent).

Run: cd backend && PYTHONPATH=. ./venv/bin/python migrate_audit_request_id.py

Stamps the originating HTTP request id (X-Request-ID) on new audit rows so
audit entries join to request logs. Existing rows keep NULL.
"""

import asyncio

from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from app.core.config import settings

STATEMENTS = [
    "ALTER TABLE audit_logs ADD COLUMN IF NOT EXISTS request_id VARCHAR(64)",
    "CREATE INDEX IF NOT EXISTS idx_audit_logs_request ON audit_logs(request_id)",
]


async def main():
    engine = create_async_engine(settings.async_database_uri)  # owner connection
    async with engine.begin() as conn:
        for stmt in STATEMENTS:
            await conn.execute(text(stmt))
    await engine.dispose()
    print("audit_logs: request_id column + index ensured.")


if __name__ == "__main__":
    asyncio.run(main())
