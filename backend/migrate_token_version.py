"""Add the session-generation column `users.token_version` (idempotent).

Run: cd backend && PYTHONPATH=. ./venv/bin/python migrate_token_version.py

Access tokens mint the user's current generation as `tv`; password
change/reset, role change, and deactivation bump it so outstanding tokens die
immediately instead of lingering until expiry. Existing rows backfill to 0,
matching the `tv` default in previously issued tokens, so there is zero
behaviour change until the first bump.
"""

import asyncio

from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from app.core.config import settings

STATEMENTS = [
    "ALTER TABLE users ADD COLUMN IF NOT EXISTS token_version INTEGER NOT NULL DEFAULT 0",
]


async def main():
    engine = create_async_engine(settings.async_database_uri)  # owner connection
    async with engine.begin() as conn:
        for stmt in STATEMENTS:
            await conn.execute(text(stmt))
    await engine.dispose()
    print("users: token_version column ensured (default 0).")


if __name__ == "__main__":
    asyncio.run(main())
