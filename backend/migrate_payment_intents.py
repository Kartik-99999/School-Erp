"""Payment-correctness DDL (idempotent): durable payment intents + DB-level
receipt idempotency.

Run: cd backend && PYTHONPATH=. ./venv/bin/python migrate_payment_intents.py

1. `payment_intents` — one row per Razorpay order. The browser callback and the
   async webhook race to settle the same order; both lock the intent row
   (SELECT ... FOR UPDATE) and transition it, so exactly one records the
   receipt. Unique per (school, order) once the order exists.
2. Partial unique index on Razorpay receipts: (school_id,
   transaction_reference) WHERE payment_mode = 'Razorpay'. The
   check-then-insert dedupe has a race window; this closes it at the database
   level (the recorder catches the violation and returns the existing row).
   Offline modes keep free-form references (no constraint change).
"""

import asyncio

from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from app.core.config import settings

STATEMENTS = [
    """CREATE TABLE IF NOT EXISTS payment_intents (
        id UUID PRIMARY KEY DEFAULT uuid_generate_v4(),
        school_id UUID NOT NULL REFERENCES schools(id) ON DELETE CASCADE,
        student_id UUID NOT NULL REFERENCES students(id) ON DELETE CASCADE,
        razorpay_order_id VARCHAR(100),
        amount_paise INTEGER NOT NULL,
        allocations JSONB NOT NULL,
        status VARCHAR(20) NOT NULL DEFAULT 'pending',
        receipt_id UUID REFERENCES fee_receipts(id),
        created_by UUID,
        created_at TIMESTAMP WITH TIME ZONE DEFAULT CURRENT_TIMESTAMP,
        updated_at TIMESTAMP WITH TIME ZONE DEFAULT CURRENT_TIMESTAMP
    )""",
    "CREATE INDEX IF NOT EXISTS idx_payment_intents_school ON payment_intents(school_id)",
    "CREATE UNIQUE INDEX IF NOT EXISTS uq_payment_intent_order "
    "ON payment_intents(school_id, razorpay_order_id) WHERE razorpay_order_id IS NOT NULL",
    "CREATE UNIQUE INDEX IF NOT EXISTS uq_razorpay_receipt_ref "
    "ON fee_receipts(school_id, transaction_reference) WHERE payment_mode = 'Razorpay'",
]


async def main():
    engine = create_async_engine(settings.async_database_uri)  # owner connection
    async with engine.begin() as conn:
        for stmt in STATEMENTS:
            await conn.execute(text(stmt))
    await engine.dispose()
    print("payment_intents table + receipt idempotency index ensured.")


if __name__ == "__main__":
    asyncio.run(main())
