// S11: the security-header set must never silently shrink. Asserts the live
// next.config.js emits the full baseline on every route. (HSTS is
// production-only, so it is verified against a production build by curl,
// not here — see the S11 tracker entry.)
import { describe, expect, it } from "vitest";

// eslint-disable-next-line @typescript-eslint/no-require-imports
const config = require("../../../next.config.js");

describe("security headers", () => {
  it("disables the framework fingerprint header", () => {
    expect(config.poweredByHeader).toBe(false);
  });

  it("covers every route with the full baseline", async () => {
    const rules = await config.headers();
    expect(rules).toHaveLength(1);
    expect(rules[0].source).toBe("/:path*");
    const headers = Object.fromEntries(rules[0].headers.map((h: any) => [h.key, h.value]));

    expect(headers["X-Frame-Options"]).toBe("DENY");
    expect(headers["X-Content-Type-Options"]).toBe("nosniff");
    expect(headers["Referrer-Policy"]).toBe("strict-origin-when-cross-origin");
    expect(headers["Permissions-Policy"]).toContain("camera=()");

    const csp = headers["Content-Security-Policy"] as string;
    expect(csp).toContain("default-src 'self'");
    expect(csp).toContain("frame-ancestors 'none'");
    expect(csp).toContain("object-src 'none'");
    expect(csp).toContain("https://checkout.razorpay.com");
    expect(csp).toContain("https://res.cloudinary.com");
    // This suite runs as NODE_ENV=test: dev builds allow unsafe-eval (Next
    // dev-server sourcemaps); the production assertion below forbids it.
    expect(csp).toContain("unsafe-eval");
  });

  it("forbids unsafe-eval and emits HSTS in production", async () => {
    // NODE_ENV is typed readonly on process.env; route through a mutable view.
    const env = process.env as Record<string, string | undefined>;
    const prev = env.NODE_ENV;
    env.NODE_ENV = "production";
    try {
      // @ts-expect-error: vitest-only cache-busting query (?prod forces a fresh
      // module evaluation under the stubbed env); tsc cannot resolve query paths.
      const fresh = await import("../../../next.config.js?prod");
      const rules = await fresh.default.headers();
      const headers = Object.fromEntries(rules[0].headers.map((h: any) => [h.key, h.value]));
      expect(headers["Content-Security-Policy"]).not.toContain("unsafe-eval");
      expect(headers["Strict-Transport-Security"]).toContain("max-age=63072000");
    } finally {
      env.NODE_ENV = prev;
    }
  });

  it("never allows wildcard script or frame sources", async () => {
    const rules = await config.headers();
    const csp = rules[0].headers.find((h: any) => h.key === "Content-Security-Policy").value;
    for (const directive of ["script-src", "frame-src", "frame-ancestors"]) {
      const body = csp.split(";").find((d: string) => d.trim().startsWith(directive));
      expect(body).not.toMatch(/(^|\s)\*(;|$)/);
    }
  });
});
