"""Per-tenant Razorpay helpers.

There is NO global client: each school collects fees into its OWN Razorpay account, so
every call uses a client built from that school's stored credentials. The platform never
holds funds. Secrets live (encrypted) on the School row; see app/models/school.py.

Money discipline: amounts cross this boundary as INTEGER paise or Decimal INR —
never float. The SDK calls are blocking ``requests`` I/O, so the network helpers
are async and run in a worker thread (never on the event loop).
"""

from decimal import Decimal

import anyio
import razorpay
from fastapi import HTTPException, status


def get_client(key_id: str, key_secret: str) -> razorpay.Client:
    """Build a Razorpay client from a school's own credentials. 409 if the school hasn't
    configured them (so callers surface a clean 'not configured' error)."""
    if not key_id or not key_secret:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Online payments are not configured for this school.",
        )
    return razorpay.Client(auth=(key_id, key_secret))


def inr_to_paise(amount) -> int:
    """Exact INR -> paise conversion. Accepts Decimal/int/str; rejects float input
    outright (floats cannot represent money exactly), and rejects sub-paise
    precision (>2dp) instead of silently rounding it."""
    if isinstance(amount, float):
        raise ValueError("Monetary amounts must not pass through float.")
    dec = Decimal(str(amount))
    if dec.as_tuple().exponent < -2:
        raise ValueError(f"Monetary amounts carry at most 2 decimal places: {amount!r}.")
    return int(dec * 100)


def paise_to_inr(paise: int) -> Decimal:
    """Exact paise -> INR conversion."""
    return Decimal(int(paise)) / 100


async def create_order(
    client: razorpay.Client, amount_in_inr, receipt_id: str, notes: dict = None
) -> dict:
    """Create a Razorpay order on the school's account. ``notes`` (flat str->str, <=15 keys)
    carries the full payment intent so the browser callback and the webhook record from one
    source of truth."""
    try:
        data = {
            "amount": inr_to_paise(amount_in_inr),
            "currency": "INR",
            "receipt": receipt_id,
            "payment_capture": 1,
        }
        if notes:
            data["notes"] = notes
        return await anyio.to_thread.run_sync(lambda: client.order.create(data=data))
    except HTTPException:
        raise
    except Exception as e:
        print(f"Razorpay order creation failed: {e}")
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail="Payment gateway error. Verify the school's Razorpay credentials.",
        )


async def fetch_order(client: razorpay.Client, order_id: str) -> dict:
    """Fetch an order to read its ``notes`` payment intent. Fail-closed: 502 if it can't be
    retrieved (the webhook treats 5xx as transient and is retried)."""
    try:
        return await anyio.to_thread.run_sync(lambda: client.order.fetch(order_id))
    except HTTPException:
        raise
    except Exception as e:
        print(f"Razorpay order fetch failed: {e}")
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail="Could not fetch the Razorpay order.",
        )


async def fetch_order_payments(client: razorpay.Client, order_id: str) -> list:
    """List a Razorpay order's payment attempts (for reconciliation)."""
    try:
        res = await anyio.to_thread.run_sync(lambda: client.order.payments(order_id))
        return res.get("items", []) if isinstance(res, dict) else []
    except Exception as e:
        print(f"Razorpay order-payments fetch failed: {e}")
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail="Could not fetch the Razorpay order payments.",
        )


def verify_payment(
    client: razorpay.Client,
    razorpay_order_id: str,
    razorpay_payment_id: str,
    razorpay_signature: str,
) -> bool:
    """Verify a browser checkout's payment signature against the school's key_secret.
    Pure local HMAC — safe on the event loop."""
    try:
        client.utility.verify_payment_signature(
            {
                "razorpay_order_id": razorpay_order_id,
                "razorpay_payment_id": razorpay_payment_id,
                "razorpay_signature": razorpay_signature,
            }
        )
        return True
    except Exception as e:
        print(f"Razorpay verification failed: {e}")
        return False


def verify_webhook_signature(client: razorpay.Client, body, signature: str, secret: str) -> bool:
    """Verify a webhook payload against the SCHOOL's own webhook ``secret``. ``body`` is the
    RAW request bytes/str — verify BEFORE parsing. Returns False on any mismatch or if the
    secret/signature is missing (fail-closed). Pure local HMAC."""
    if not secret or not signature:
        return False
    try:
        if isinstance(body, (bytes, bytearray)):
            body = body.decode("utf-8")
        client.utility.verify_webhook_signature(body, signature, secret)
        return True
    except Exception as e:
        print(f"Razorpay webhook signature verification failed: {e}")
        return False


async def get_captured_paise(
    client: razorpay.Client, payment_id: str, expected_order_id: str | None = None
) -> int:
    """Return the integer paise actually CAPTURED for a payment on the school's account.

    Strict: only ``status == 'captured'`` settles dues — an ``authorized`` (but not
    captured) payment is NOT money collected and raises. Fail-closed 502 if the
    payment can't be confirmed (webhook treats 5xx as transient and is retried).
    When ``expected_order_id`` is given, the payment must belong to that order
    (400 otherwise — a permanent mismatch, never retried). The payment
    currency must be INR (400 on explicit mismatch, 502 when missing).
    """
    try:
        payment = await anyio.to_thread.run_sync(lambda: client.payment.fetch(payment_id))
    except Exception as e:
        print(f"Razorpay payment fetch failed: {e}")
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail="Could not verify the captured payment amount with Razorpay.",
        )
    if payment.get("status") != "captured":
        print(f"Razorpay payment not captured (status={payment.get('status')})")
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail="Could not verify the captured payment amount with Razorpay.",
        )
    if expected_order_id is not None and payment.get("order_id") != expected_order_id:
        raise HTTPException(status_code=400, detail="Payment does not belong to this order.")
    # Currency consistency (S01-PAY-F10): dues are booked in INR paise, so a
    # captured payment in any other currency must never settle. Explicit
    # non-INR is a permanent mismatch (400, never retried); a missing
    # currency field is unverifiable (502, retried like any gateway wobble).
    currency = payment.get("currency")
    if currency is not None and currency != "INR":
        raise HTTPException(status_code=400, detail=f"Payment currency {currency} is not INR.")
    if currency is None:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail="Could not verify the captured payment amount with Razorpay.",
        )
    try:
        return int(payment.get("amount", 0))
    except (TypeError, ValueError):
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail="Could not verify the captured payment amount with Razorpay.",
        )
