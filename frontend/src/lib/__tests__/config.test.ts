// Value: protects=only <school>.<BASE_DOMAIN> (or <school>.localhost) hosts open a school portal;
// fails_when=any 3-label host (e.g. a *.vercel.app deploy URL) is treated as a school again;
// why_new=no frontend tests existed; seam=none; no_claim=production DNS and wildcard routing.
import { describe, expect, it } from "vitest";
import { getTenantSubdomain } from "@/lib/config";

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
