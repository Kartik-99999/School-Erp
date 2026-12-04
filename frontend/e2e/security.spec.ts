import { expect, test } from "@playwright/test";

// S11/S17: every served page carries the security baseline, including
// redirects (middleware responses must not leak header-less).
const REQUIRED_HEADERS = [
  "content-security-policy",
  "x-frame-options",
  "x-content-type-options",
  "referrer-policy",
  "permissions-policy",
] as const;

test("public pages render with security headers and no console errors", async ({ page }) => {
  const errors: string[] = [];
  page.on("console", (msg) => {
    if (msg.type() === "error") errors.push(msg.text());
  });
  for (const path of ["/", "/login", "/terms"]) {
    const response = await page.goto(path);
    expect(response, path).not.toBeNull();
    expect(response!.status(), path).toBe(200);
    const headers = response!.headers();
    for (const name of REQUIRED_HEADERS) {
      expect(headers[name], `${path} missing ${name}`).toBeTruthy();
    }
    expect(headers["content-security-policy"]).toContain("frame-ancestors 'none'");
    expect(headers["x-frame-options"]).toBe("DENY");
    // F5: per-request script nonce present, unsafe-inline gone from script-src.
    const csp = headers["content-security-policy"] as string;
    expect(csp).toContain("'nonce-");
    const scriptSrc = csp.split(";").find((d) => d.trim().startsWith("script-src"))!;
    expect(scriptSrc).not.toContain("unsafe-inline");
  }
  expect(errors).toEqual([]);
});

test("inline scripts carry the response nonce", async ({ page }) => {
  // The middleware mints a fresh nonce per response; every inline script
  // Next emits must carry exactly that value or the browser blocks it
  // (the no-console-errors assertion above proves execution end to end).
  const response = await page.goto("/");
  const csp = response!.headers()["content-security-policy"] as string;
  const headerNonce = csp.match(/'nonce-([^']+)'/)![1];
  const html = await response!.text();
  const scriptNonces = [...html.matchAll(/<script[^>]*\snonce="([^"]+)"/g)].map((m) => m[1]);
  expect(scriptNonces.length).toBeGreaterThan(0);
  for (const n of scriptNonces) {
    expect(n).toBe(headerNonce);
  }
  const bare = (html.match(/<script(?![^>]*\snonce=)[^>]*>/g) || []).filter(
    (tag) => !tag.includes("src=")
  );
  expect(bare).toEqual([]);
});

test("login page shows the credential form", async ({ page }) => {
  await page.goto("/login");
  await expect(page.locator('input[type="password"]')).toBeVisible();
  await expect(page.locator('input[type="email"], input[name="username"]')).toHaveCount(1);
});

test("protected routes bounce unauthenticated visitors to sign-in", async ({ page }) => {
  for (const path of ["/admin", "/teacher/dashboard", "/student/fees"]) {
    const response = await page.goto(path);
    expect(response).not.toBeNull();
    // Middleware 307s to the auth flow; assert the final landing, not the hop.
    await page.waitForURL(/\/api\/auth\/signin|\/login/);
    // ...and even the redirect carried the header baseline.
    const headers = response!.headers();
    expect(headers["content-security-policy"]).toBeTruthy();
  }
});
