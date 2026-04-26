import { defineConfig, devices } from "@playwright/test";

/**
 * Playwright E2E configuration.
 *
 * Prerequisites:
 *   1. docker compose up -d          (start all services)
 *   2. make seed                     (populate demo data)
 *   3. npx playwright install        (install browsers, first time only)
 *   4. make test-e2e  or  cd packages/frontend && npx playwright test
 *
 * The tests target the Vite dev server at localhost:5173 which proxies
 * API calls to the backend at localhost:8000.
 */
export default defineConfig({
  testDir: "./tests/e2e",
  timeout: 60_000,
  retries: 1,
  workers: 1, // sequential — tests share backend state (budget, audit)

  use: {
    baseURL: "http://localhost:5173",
    // Keep a screenshot on failure for debugging
    screenshot: "only-on-failure",
    video: "retain-on-failure",
    // Don't auto-start a server — docker compose handles that
  },

  // Verify the app is running before the test suite starts
  webServer: {
    command: "", // empty — docker compose up is the user's responsibility
    url: "http://localhost:5173",
    reuseExistingServer: true,
    timeout: 15_000,
  },

  projects: [
    {
      name: "chromium",
      use: { ...devices["Desktop Chrome"] },
    },
  ],

  // Global setup/teardown: none (backend state is shared across test files)
});
