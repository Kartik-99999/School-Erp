"""Re-encrypt legacy/plaintext PII + secret columns with the current key.

Usage:
    cd backend && PYTHONPATH=. ./venv/bin/python reencrypt_pii.py            # dry run
    cd backend && PYTHONPATH=. ./venv/bin/python reencrypt_pii.py --apply    # rewrite

Covered columns (all ``EncryptedString``): students(aadhaar_no, apaar_id,
pen_number), parents(father/mother/guardian_aadhaar), schools
(razorpay_key_secret, razorpay_webhook_secret, bank_account_number,
bank_ifsc, bank_account_holder, bank_upi_id), two_factor_secrets(secret).

Rewrites every value that is not already ``<current-kid>$<token>`` bound to
its own column: legacy plaintext, pre-versioning bare Fernet tokens,
previous-kid ciphertext (after a rotation, with PII_ENCRYPTION_KEY_PREVIOUS
set so old values still decrypt), and pre-binding (context-less) rows,
which gain their S08-L1 column binding. Values that decrypt with no
configured key — or are bound to ANOTHER column (transplant) — are
REPORTED and left untouched (never destroyed or auto-rebound).

Run as the DB owner. The app keeps serving during the pass: reads accept old
and new formats as long as both keys are configured.
"""

import asyncio
import sys

from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from app.core.config import settings
from app.core.crypto import BoundEncryptedString, EncryptedString, parse_key_setting

TARGETS = [
    ("students", "aadhaar_no"),
    ("students", "apaar_id"),
    ("students", "pen_number"),
    ("parents", "father_aadhaar"),
    ("parents", "mother_aadhaar"),
    ("parents", "guardian_aadhaar"),
    ("schools", "razorpay_key_secret"),
    ("schools", "razorpay_webhook_secret"),
    ("schools", "bank_account_number"),
    ("schools", "bank_ifsc"),
    ("schools", "bank_account_holder"),
    ("schools", "bank_upi_id"),
    ("two_factor_secrets", "secret"),
]

_plain = EncryptedString()


def _bound(table: str, column: str) -> BoundEncryptedString:
    return BoundEncryptedString(f"{table}.{column}")


def classify_value(raw: str, prefix: str, context: str = ""):
    """Classify one stored value for column ``context`` ("table.column"):

    - ("current", None): current kid AND decrypts AND carries THIS column's
      binding. Prefix alone proves nothing (S01-L3); an unbound current-kid
      row still needs the S08-L1 upgrade.
    - ("pending", cipher): legacy plaintext, previous-kid, or unbound
      current-kid ciphertext that rewrites cleanly under this column.
    - ("failed", reason): undecryptable, or bound to ANOTHER column (a
      transplant is never auto-rebound — it needs human review).
    """
    if "$" in raw or raw.startswith("gAAAAA"):  # ciphertext: must decrypt
        try:
            payload = _plain.raw_plaintext(raw)
        except Exception as e:  # noqa: BLE001 — reported, row untouched
            return "failed", f"{type(e).__name__}: {e}"
        if payload.startswith("CTX1:"):
            bound_ctx = payload[len("CTX1:") :].split("\x00", 1)[0]
            if context and bound_ctx != context:
                return "failed", f"transplanted from {bound_ctx or '?'} — manual review"
            val = payload.split("\x00", 1)[1]
            if raw.startswith(prefix) and (not context or bound_ctx == context):
                return "current", None
        else:
            val = payload  # pre-binding legacy ciphertext: upgrade it
            if raw.startswith(prefix) and not context:
                return "current", None  # unscoped use keeps the S01-L3 contract
        codec = _bound(*context.split(".")) if context else _plain
        return "pending", codec.process_bind_param(val, None)
    # Legacy plaintext: exactly what this script converts.
    codec = _bound(*context.split(".")) if context else _plain
    return "pending", codec.process_bind_param(raw, None)


async def run_pass(db, apply: bool, prefix: str, targets=None) -> int:
    """One classify-then-apply pass over target columns on an open
    connection/session. Separated from engine setup so tests can drive it
    against temp rows (S01-M2); ``targets`` scopes the pass (default: all).
    Returns the process exit code."""
    total_pending = total_failed = total_current = 0
    plan = []
    # Phase 1 (read-only): classify EVERYTHING first. A single bad row
    # aborts the run before any write, so --apply is all-or-nothing
    # instead of committing partial rewrites and then reporting
    # failure (S01-M2).
    for table, column in targets or TARGETS:
        rows = (
            await db.execute(
                text(f'SELECT id, "{column}" FROM public."{table}" WHERE "{column}" IS NOT NULL')
            )
        ).all()
        pending, failed, current = [], [], 0
        for row_id, raw in rows:
            kind, payload = classify_value(raw, prefix, f"{table}.{column}")
            if kind == "current":
                current += 1
            elif kind == "pending":
                pending.append((table, column, row_id, payload))
            else:
                failed.append((row_id, payload))
        print(
            f"{table}.{column}: {len(rows)} non-null, {current} current, "
            f"{len(pending)} to rewrite, {len(failed)} undecryptable"
        )
        for row_id, reason in failed:
            print(f"  UNDECRYPTABLE {row_id}: {reason}")
        plan.extend(pending)
        total_pending += len(pending)
        total_failed += len(failed)
        total_current += current
    # Phase 2 (apply only, and only when clean): write the whole plan.
    if apply and plan and not total_failed:
        for table, column, row_id, cipher in plan:
            await db.execute(
                text(f'UPDATE public."{table}" SET "{column}" = :v WHERE id = :i'),
                {"v": cipher, "i": row_id},
            )
    if apply and total_failed:
        print(
            f"TOTAL: {total_current} current, {total_pending} convertible, "
            f"{total_failed} undecryptable. ABORTED with zero writes — resolve "
            "the rows above, then re-run."
        )
        return 1
    print(
        f"TOTAL: {total_current} current, {total_pending} "
        f"{'rewritten' if apply else 'would rewrite'}, {total_failed} undecryptable."
    )
    if not apply:
        print("Dry run — no writes. Re-run with --apply to rewrite.")
    return 0


async def main() -> int:
    apply = "--apply" in sys.argv
    if not settings.PII_ENCRYPTION_KEY:
        print("PII_ENCRYPTION_KEY is not set — nothing to re-encrypt to. Aborting.")
        return 2
    kid, _ = parse_key_setting(settings.PII_ENCRYPTION_KEY, "PII_ENCRYPTION_KEY")
    prefix = f"{kid}$"

    engine = create_async_engine(settings.async_database_uri)  # owner connection
    async with engine.begin() as conn:
        code = await run_pass(conn, apply, prefix)
    await engine.dispose()
    return code


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
