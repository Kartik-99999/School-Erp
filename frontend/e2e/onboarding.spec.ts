import { test, expect } from "@playwright/test";

// Full onboarding loop in a real browser: public signup creates a tenant,
// the new School Admin signs in on their subdomain portal, lands on the
// admin dashboard, then registers a student — proving API wiring,
// subdomain auth, and toast feedback end to end.
test("signup -> subdomain login -> register student (toast feedback)", async ({
  page,
}) => {
  // Four page loads with cold dev-compiles on shared CI runners take ~30s+
  // (passed/failed across runs at the 30s default); budget 120s. Per-step
  // expects keep their own tight timeouts, so a real hang still fails fast.
  test.setTimeout(120_000);
  const tag = `e2e${Date.now().toString(36)}`;
  const email = `admin-${tag}@example.com`;
  const password = "E2e!Passw0rd";

  // 1. Public signup creates the tenant.
  await page.goto("/signup");
  await page.getByPlaceholder("Springfield High School").fill(`E2E School ${tag}`);
  await page.getByPlaceholder("springfield", { exact: true }).fill(tag);
  await page.getByPlaceholder("Jane Doe").fill("E2E Admin");
  await page.getByPlaceholder("admin@springfield.edu").fill(email);
  await page.getByPlaceholder("At least 6 characters").fill(password);
  await page.getByRole("button", { name: /create|sign up/i }).click();
  await expect(page.getByText("You're all set!")).toBeVisible({ timeout: 15000 });

  // 2. Subdomain portal login (*.localhost resolves to 127.0.0.1).
  await page.goto(`http://${tag}.localhost:3001/login`);
  await page.locator("#email").fill(email);
  await page.locator("#password").fill(password);
  await page.locator('form button[type="submit"]').click();
  await page.waitForURL("**/admin/dashboard", { timeout: 15000 });

  const portal = `http://${tag}.localhost:3001`;

  // 3. Create the active academic year the student form requires.
  // Unique name: signup seeds a same-cycle year (e.g. 2026-2027), so a
  // hardcoded name matches two rows and the assertion flaps on refresh
  // timing (strict-mode violation).
  const yearName = `E2E ${tag}`;
  await page.goto(`${portal}/admin/setup/academic-years`);
  await page.getByRole("button", { name: /add academic year/i }).click();
  await page.getByPlaceholder("e.g. 2026-2027").fill(yearName);
  const dates = page.locator('input[type="date"]');
  await dates.nth(0).fill("2026-04-01");
  await dates.nth(1).fill("2027-03-31");
  await page.getByText("Set as Active Session").click();
  await page.getByRole("button", { name: /save session/i }).click();
  await expect(page.getByText(yearName)).toBeVisible({ timeout: 15000 });

  // 4. Create a class + section.
  await page.goto(`${portal}/admin/setup/classes`);
  await page.getByRole("button", { name: /add class/i }).click();
  await page.getByPlaceholder("e.g. Class 10").fill("E2E Class");
  await page.getByPlaceholder("e.g. 10").fill("10");
  await page.getByRole("button", { name: /save class/i }).click();
  await expect(page.getByText("E2E Class")).toBeVisible({ timeout: 15000 });
  await page.getByRole("button", { name: /add section/i }).click();
  await page.getByPlaceholder("e.g. A").fill("E2E-A");
  await page.getByRole("button", { name: /save section/i }).click();
  await expect(page.getByText("E2E-A")).toBeVisible({ timeout: 15000 });

  // 5. Register a student: success toast must render (Toaster mounted).
  await page.goto(`${portal}/admin/students/new`);
  await page.locator("#student-class").selectOption({ label: "E2E Class" });
  await page.locator("#student-section").selectOption({ label: "E2E-A" });
  await page.getByLabel(/first name/i).fill("E2E");
  await page.getByLabel(/last name/i).fill("Student");
  await page.getByLabel(/date of birth/i).fill("2015-01-01");
  await page.locator("#father-name").fill("E2E Father");
  await page.locator("#father-phone").fill("9999999999");
  await page.getByRole("button", { name: /register student/i }).click();
  await expect(page.getByText("Student created.")).toBeVisible({ timeout: 15000 });

  // 6. Destructive actions use the branded confirm dialog (no native confirm).
  await page.goto(`${portal}/admin/setup/classes`);
  await page.getByRole("button", { name: /add class/i }).click();
  await page.getByPlaceholder("e.g. Class 10").fill("E2E Temp");
  await page.getByPlaceholder("e.g. 10").fill("99");
  await page.getByRole("button", { name: /save class/i }).click();
  await expect(page.getByText("E2E Temp")).toBeVisible({ timeout: 15000 });
  const row = page.locator("tr", { hasText: "E2E Temp" });
  await row.getByTitle("Delete Class").click();
  await expect(page.getByText("Delete this class?")).toBeVisible({ timeout: 5000 });
  await page.getByRole("button", { name: /^delete$/i }).click();
  await expect(page.getByText("E2E Temp")).toBeHidden({ timeout: 15000 });
});
