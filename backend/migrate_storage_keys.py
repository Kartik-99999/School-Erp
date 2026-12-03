"""Add nullable `storage_key` columns for private Cloudinary assets (idempotent).

Run: cd backend && PYTHONPATH=. ./venv/bin/python migrate_storage_keys.py

New document/resource uploads store the private-asset key
(`<public_id>.<ext>`); downloads are served as short-lived signed URLs after
ownership checks. Existing rows keep NULL (legacy public/external URLs keep
working as before).
"""

import asyncio

from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from app.core.config import settings

STATEMENTS = [
    "ALTER TABLE student_documents ADD COLUMN IF NOT EXISTS storage_key TEXT",
    "ALTER TABLE staff_documents ADD COLUMN IF NOT EXISTS storage_key TEXT",
    "ALTER TABLE resources ADD COLUMN IF NOT EXISTS storage_key TEXT",
]


async def main():
    engine = create_async_engine(settings.async_database_uri)  # owner connection
    async with engine.begin() as conn:
        for stmt in STATEMENTS:
            await conn.execute(text(stmt))
    await engine.dispose()
    print("storage_key columns ensured on student_documents, staff_documents, resources.")


if __name__ == "__main__":
    asyncio.run(main())
