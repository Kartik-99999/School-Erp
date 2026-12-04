"""Re-encrypt legacy/plaintext PII + secret columns with the current key.

Usage:
    cd backend && PYTHONPATH=. ./venv/bin/python reencrypt_pii.py            # dry run
    cd backend && PYTHONPATH=. ./venv/bin/python reencrypt_pii.py --apply    # rewrite

Covered columns (all ``EncryptedString``): students(aadhaar_no, apaar_id,
pen_number), parents(father/mother/guardian_aadhaar), schools
(razorpay_key_secret, razorpay_webhook_secret), two_factor_secrets(secret).

Rewrites every value that is not already ``<current-kid>$<token>``: legacy
plaintext, pre-versioning bare Fernet tokens, and previous-kid ciphertext
(after a rotation, with PII_ENCRYPTION_KEY_PREVIOUS set so old values still
decrypt). Values that decrypt with no configured key are REPORTED and left
untouched (never destroyed).

Run as the DB owner. The app keeps serving during the pass: reads accept old
and new formats as long as both keys are configured.
"""

import asyncio
import sys

from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from app.core.config import settings
from app.core.crypto import EncryptedString, parse_key_setting

TARGETS = [
    ("students", "aadhaar_no"),
    ("students", "apaar_id"),
    ("students", "pen_number"),
    ("parents", "father_aadhaar"),
    ("parents", "mother_aadhaar"),
    ("parents", "guardian_aadhaar"),
    ("schools", "razorpay_key_secret"),
    ("schools", "razorpay_webhook_secret"),
    ("two_factor_secrets", "secret"),
]

_codec = EncryptedString()


async def main() -> int:
    apply = "--apply" in sys.argv
    if not settings.PII_ENCRYPTION_KEY:
        print("PII_ENCRYPTION_KEY is not set — nothing to re-encrypt to. Aborting.")
        return 2
    kid, _ = parse_key_setting(settings.PII_ENCRYPTION_KEY, "PII_ENCRYPTION_KEY")
    prefix = f"{kid}$"

    engine = create_async_engine(settings.async_database_uri)  # owner connection
    total_pending = total_failed = total_current = 0
    async with engine.connect() as conn:
        for table, column in TARGETS:
            rows = (
                await conn.execute(
                    text(
                        f'SELECT id, "{column}" FROM public."{table}" WHERE "{column}" IS NOT NULL'
                    )
                )
            ).all()
            pending, failed, current = [], [], 0
            for row_id, raw in rows:
                if raw.startswith(prefix):
                    current += 1
                    continue
                if "$" in raw or raw.startswith("gAAAAA"):  # ciphertext: must decrypt
                    try:
                        plain = _codec.process_result_value(raw, None)
                    except Exception as e:  # noqa: BLE001 — reported, row untouched
                        failed.append((row_id, f"{type(e).__name__}: {e}"))
                        continue
                else:  # legacy plaintext: exactly what this script converts
                    plain = raw
                pending.append((row_id, _codec.process_bind_param(plain, None)))
            print(
                f"{table}.{column}: {len(rows)} non-null, {current} current, "
                f"{len(pending)} to rewrite, {len(failed)} undecryptable"
            )
            for row_id, reason in failed:
                print(f"  UNDECRYPTABLE {row_id}: {reason}")
            total_pending += len(pending)
            total_failed += len(failed)
            total_current += current
            if apply and pending:
                for row_id, cipher in pending:
                    await conn.execute(
                        text(f'UPDATE public."{table}" SET "{column}" = :v WHERE id = :i'),
                        {"v": cipher, "i": row_id},
                    )
        if apply:
            await conn.commit()
        else:
            await conn.rollback()
    await engine.dispose()
    print(
        f"TOTAL: {total_current} current, {total_pending} "
        f"{'rewritten' if apply else 'would rewrite'}, {total_failed} undecryptable."
    )
    if not apply:
        print("Dry run — no writes. Re-run with --apply to rewrite.")
    return 0 if not total_failed else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
