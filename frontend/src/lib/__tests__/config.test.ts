// Value: protects=only <school>.<BASE_DOMAIN> (or <school>.localhost) hosts open a school portal;
// fails_when=any 3-label host (e.g. a *.vercel.app deploy URL) is treated as a school again;
// why_new=no frontend tests existed; seam=none; no_claim=production DNS and wildcard routing.
import { describe, expect, it } from "vitest";
import { getTenantSubdomain, tenantMatchesHost } from "@/lib/config";

// Hosts assume NEXT_PUBLIC_BASE_DOMAIN is unset, so BASE_DOMAIN is the default erpcore.tech.
describe("getTenantSubdomain", () => {
  it.each([
    ["dps.erpcore.tech", "dps"],
    ["DPS.erpcore.tech:443", "dps"],
    ["dps.localhost:3001", "dps"],
    ["erpcore.tech", null],
    ["www.erpcore.tech", null],
    ["localhost:3001", null],
    ["127.0.0.1:3001", null],
    ["school-erp-black-ten.vercel.app", null],
    ["erpcore.tech.evil.com", null],
  ])("%s -> %s", (host, expected) => {
    expect(getTenantSubdomain(host)).toBe(expected);
  });
});

// S11: the shared session cookie must not serve across tenants.
describe("tenantMatchesHost", () => {
  it.each([
    ["dps.erpcore.tech", "dps", true],
    ["dps.erpcore.tech:443", "dps", true],
    ["dps.localhost:3001", "dps", true],
    ["kvs.erpcore.tech", "dps", false], // carried cookie, wrong school
    ["erpcore.tech", "dps", false], // tenant claim on the platform host
    ["school-erp-black-ten.vercel.app", "dps", false], // unknown host
    ["127.0.0.1:3001", "dps", false],
    ["kvs.erpcore.tech", null, true], // platform sessions roam
    ["kvs.erpcore.tech", undefined, true],
    ["erpcore.tech", null, true],
  ])("%s + %s -> %s", (host, sub, expected) => {
    expect(tenantMatchesHost(host, sub)).toBe(expected);
  });
});
