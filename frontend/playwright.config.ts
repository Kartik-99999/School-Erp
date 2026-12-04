import { defineConfig, devices } from "@playwright/test";

// E2E suite (G12/G15). Requires the backend API running locally:
//   cd backend && PYTHONPATH=. ./venv/bin/python -m uvicorn app.main:app --port 8000
// The Next.js dev server is started automatically below. Each spec uses a
// unique subdomain/email so runs never collide; test tenants are prefixed
// `e2e-` and safe to delete.
export default defineConfig({
  testDir: "./e2e",
  fullyParallel: false,
  retries: 0,
  reporter: "list",
  use: {
    baseURL: "http://localhost:3001",
    trace: "retain-on-failure",
  },
  webServer: {
    command: "npm run dev -- -p 3001",
    url: "http://localhost:3001",
    reuseExistingServer: !process.env.CI,
    timeout: 180_000,
    env: {
      NEXT_PUBLIC_API_URL: "http://localhost:8000/api/v1",
      NEXT_PUBLIC_BASE_DOMAIN: "localhost:3001",
      NEXTAUTH_SECRET: "e2e-nextauth-secret-not-for-production",
    },
  },
  projects: [{ name: "chromium", use: { ...devices["Desktop Chrome"] } }],
});
