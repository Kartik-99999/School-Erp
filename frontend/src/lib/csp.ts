// Content Security Policy construction (S11 baseline, F5 nonce upgrade).
//
// The policy is built PER REQUEST in middleware (the nonce must be fresh
// and unpredictable per response), so it cannot live in next.config.js.
// This module is the single source of truth, imported by both the
// middleware (Edge runtime — no Node APIs) and the regression tests.
//
// Nonce mechanics (Next.js App Router): middleware mints a nonce, sets it
// as the `x-nonce` REQUEST header (Next forwards it to every inline
// <script> it emits, including flight data), and sends the matching
// `Content-Security-Policy` RESPONSE header. The app ships zero
// first-party inline scripts, so nothing else needs a nonce.
//
// script-src carries NO 'unsafe-inline' anymore: with a nonce present,
// browsers ignore 'unsafe-inline' anyway, and every supported browser
// honors nonces. style-src keeps 'unsafe-inline' (React style={{}}
// attributes are governed by style-src and used across the app).
// 'unsafe-eval' stays development-only (Next dev-server sourcemaps).

const API_ORIGIN = (() => {
  try {
    return new URL(process.env.NEXT_PUBLIC_API_URL || "http://localhost:8000/api/v1")
      .origin;
  } catch {
    return "http://localhost:8000";
  }
})();

export function generateNonce(): string {
  // uuid v4: 122 random bits, [0-9a-f-] charset is nonce-safe as-is.
  return crypto.randomUUID();
}

export function buildCsp(nonce: string, isProd = process.env.NODE_ENV === "production"): string {
  if (!nonce || /[^A-Za-z0-9\-_=+/]/.test(nonce)) {
    throw new Error("buildCsp requires a nonce token");
  }
  return [
    "default-src 'self'",
    `script-src 'self' 'nonce-${nonce}'${isProd ? "" : " 'unsafe-eval'"} https://checkout.razorpay.com`,
    "style-src 'self' 'unsafe-inline'",
    "img-src 'self' data: https://res.cloudinary.com",
    "font-src 'self' data:",
    `connect-src 'self' ${API_ORIGIN} https://checkout.razorpay.com https://api.razorpay.com`,
    "frame-src https://checkout.razorpay.com",
    "object-src 'none'",
    "base-uri 'self'",
    "form-action 'self'",
    "frame-ancestors 'none'",
  ].join("; ");
}
