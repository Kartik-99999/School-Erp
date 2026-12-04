// S11/F5: the security-header set must never silently shrink. Static
// headers come from next.config.js; the CSP (per-request nonce) comes from
// src/lib/csp.ts via middleware. (HSTS is production-only, verified against
// a production build by curl too — see the S11 tracker entry.)
import { describe, expect, it } from "vitest";
import { buildCsp, generateNonce } from "../csp";

// eslint-disable-next-line @typescript-eslint/no-require-imports
const config = require("../../../next.config.js");

describe("security headers", () => {
  it("disables the framework fingerprint header", () => {
    expect(config.poweredByHeader).toBe(false);
  });

  it("covers every route with the static baseline (no static CSP)", async () => {
    const rules = await config.headers();
    expect(rules).toHaveLength(1);
    expect(rules[0].source).toBe("/:path*");
    const headers = Object.fromEntries(rules[0].headers.map((h: any) => [h.key, h.value]));

    expect(headers["X-Frame-Options"]).toBe("DENY");
    expect(headers["X-Content-Type-Options"]).toBe("nosniff");
    expect(headers["Referrer-Policy"]).toBe("strict-origin-when-cross-origin");
    expect(headers["Permissions-Policy"]).toContain("camera=()");
    // F5: a static CSP here would INTERSECT with the middleware nonce
    // policy (both must pass) and break nonced scripts — it must be absent.
    expect(headers["Content-Security-Policy"]).toBeUndefined();
  });

  it("emits HSTS in production only", async () => {
    // This suite runs as NODE_ENV=test: no HSTS here; the production
    // assertion below requires it.
    const rules = await config.headers();
    const headers = Object.fromEntries(rules[0].headers.map((h: any) => [h.key, h.value]));
    expect(headers["Strict-Transport-Security"]).toBeUndefined();

    const env = process.env as Record<string, string | undefined>;
    const prev = env.NODE_ENV;
    env.NODE_ENV = "production";
    try {
      // @ts-expect-error: vitest-only cache-busting query (?prod forces a fresh
      // module evaluation under the stubbed env); tsc cannot resolve query paths.
      const fresh = await import("../../../next.config.js?prod");
      const prules = await fresh.default.headers();
      const pheaders = Object.fromEntries(prules[0].headers.map((h: any) => [h.key, h.value]));
      expect(pheaders["Strict-Transport-Security"]).toContain("max-age=63072000");
      expect(pheaders["Content-Security-Policy"]).toBeUndefined();
    } finally {
      env.NODE_ENV = prev;
    }
  });

  it("builds the CSP baseline around a per-request nonce", () => {
    const csp = buildCsp("test-nonce-abc123", true);
    expect(csp).toContain("default-src 'self'");
    expect(csp).toContain("frame-ancestors 'none'");
    expect(csp).toContain("object-src 'none'");
    expect(csp).toContain("https://checkout.razorpay.com");
    expect(csp).toContain("https://res.cloudinary.com");
    expect(csp).toContain("'nonce-test-nonce-abc123'");
    // script-src must not allow unsafe-inline anymore (nonce governs);
    // style-src keeps it (React style={{}} attributes need it).
    const script = csp.split(";").find((d) => d.trim().startsWith("script-src"))!;
    expect(script).not.toContain("unsafe-inline");
    expect(script).not.toContain("unsafe-eval");
    expect(csp).toContain("style-src 'self' 'unsafe-inline'");
  });

  it("allows unsafe-eval in development builds only", () => {
    const dev = buildCsp("n", false);
    expect(dev.split(";").find((d) => d.trim().startsWith("script-src"))).toContain(
      "unsafe-eval"
    );
    const prod = buildCsp("n", true);
    expect(prod).not.toContain("unsafe-eval");
  });

  it("mints fresh unpredictable nonces", () => {
    const a = generateNonce();
    const b = generateNonce();
    expect(a).toMatch(/^[0-9a-f-]{36}$/);
    expect(a).not.toBe(b);
  });

  it("rejects empty or malformed nonces fail-closed", () => {
    expect(() => buildCsp("")).toThrow();
    expect(() => buildCsp("'; drop--")).toThrow();
  });

  it("never allows wildcard script or frame sources", () => {
    const csp = buildCsp("n", true);
    for (const directive of ["script-src", "frame-src", "frame-ancestors"]) {
      const body = csp.split(";").find((d: string) => d.trim().startsWith(directive));
      expect(body).not.toMatch(/(^|\s)\*(;|$)/);
    }
  });
});
