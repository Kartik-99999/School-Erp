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
    expect(csp).not.toContain("unsafe-eval");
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
