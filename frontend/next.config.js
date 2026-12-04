/** @type {import('next').NextConfig} */

// Backend API origin for connect-src (fetch/XHR from our pages). Baked at
// build time; same default as the app's own API client.
const API_ORIGIN = (() => {
  try {
    return new URL(process.env.NEXT_PUBLIC_API_URL || "http://localhost:8000/api/v1").origin;
  } catch {
    return "http://localhost:8000";
  }
})();

// Content Security Policy (S11). Notes:
// - script-src keeps 'unsafe-inline': Next.js App Router streams flight data
//   through inline <script> tags, so a nonce-free strict policy would break
//   the app. The nonce upgrade (per-request nonce via middleware x-nonce +
//   matching CSP) is the documented follow-up; everything else here is
//   already strict (no wildcards, no object/plugins).
// - 'unsafe-eval' is allowed in development ONLY: Next's dev server evaluates
//   modules through eval() (eval-based sourcemaps); production builds never
//   need it and must not have it.
// - Razorpay checkout.js + its iframe are the only third-party script/frame
//   allowances; images may additionally load from Cloudinary + data: URIs.
const isProd = process.env.NODE_ENV === "production";
const CSP = [
  "default-src 'self'",
  `script-src 'self' 'unsafe-inline'${isProd ? "" : " 'unsafe-eval'"} https://checkout.razorpay.com`,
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

const securityHeaders = [
  { key: "Content-Security-Policy", value: CSP },
  { key: "X-Frame-Options", value: "DENY" },
  { key: "X-Content-Type-Options", value: "nosniff" },
  { key: "Referrer-Policy", value: "strict-origin-when-cross-origin" },
  { key: "Permissions-Policy", value: "camera=(), microphone=(), geolocation=()" },
  // HSTS in production only: localhost is HTTP and browsers ignore HSTS
  // there anyway, but emitting it outside production risks nothing either
  // way — keep the header honest about the deployment boundary.
  ...(isProd
    ? [{ key: "Strict-Transport-Security", value: "max-age=63072000; includeSubDomains" }]
    : []),
];

const nextConfig = {
  // Emit a self-contained server bundle at .next/standalone so the Docker runtime image
  // stays slim (no full node_modules). See frontend/Dockerfile. Behaviour is otherwise
  // unchanged from the previous (config-less) defaults.
  output: "standalone",
  // Drop the X-Powered-By fingerprint header (S11).
  poweredByHeader: false,
  async headers() {
    return [{ source: "/:path*", headers: securityHeaders }];
  },
};

module.exports = nextConfig;
