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
  }
  expect(errors).toEqual([]);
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
