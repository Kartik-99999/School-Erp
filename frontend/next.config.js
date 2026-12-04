/** @type {import('next').NextConfig} */

// NOTE (F5): Content-Security-Policy is NOT set here anymore. The policy
// carries a per-request nonce, so it is built in middleware from
// src/lib/csp.ts (single source of truth) and set on every document
// response there. Setting it here too would emit a second, static CSP
// header — and two policies intersect (both must pass), which would break
// nonced scripts. These static headers stay: they are request-invariant.
const isProd = process.env.NODE_ENV === "production";

const securityHeaders = [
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
