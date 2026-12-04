import { test, expect, chromium } from "@playwright/test";

// Landing smoke: public page renders with its WebGL hero, under both
// default and reduced-motion preferences (the hero must freeze to a
// static formed wordmark instead of animating — and must not crash).
test("landing renders with hero canvas", async ({ page }) => {
  await page.goto("/");
  await expect(
    page.getByRole("heading", { name: /operating system for your school/i })
  ).toBeAttached();
  await expect(page.locator("canvas").first()).toBeVisible({ timeout: 15000 });
});

test("landing renders under reduced motion", async ({ browser }) => {
  const context = await browser.newContext({ reducedMotion: "reduce" });
  const page = await context.newPage();
  await page.goto("/");
  await expect(
    page.getByRole("heading", { name: /operating system for your school/i })
  ).toBeAttached();
  await expect(page.locator("canvas").first()).toBeVisible({ timeout: 15000 });
  await context.close();
});

// GPU-blocklisted browsers get a static branded still instead of an empty
// hero layer — and the page must still work.
test("landing degrades gracefully without WebGL", async () => {
  const browser = await chromium.launch({
    args: ["--disable-webgl", "--disable-webgl2"],
  });
  try {
    const page = await browser.newPage();
    const webgl = await page.evaluate(() => {
      const cv = document.createElement("canvas");
      return !!(cv.getContext("webgl2") || cv.getContext("webgl"));
    });
    expect(webgl).toBe(false);
    await page.goto("/");
    await expect(
      page.getByRole("heading", { name: /operating system for your school/i })
    ).toBeAttached();
    await expect(page.getByTestId("hero-fallback")).toBeVisible({ timeout: 15000 });
  } finally {
    await browser.close();
  }
});
