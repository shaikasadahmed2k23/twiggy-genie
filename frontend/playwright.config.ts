import { defineConfig, devices } from "@playwright/test";

/** Smoke tests against the built app; every /api call is mocked in the browser (no backend needed). */
export default defineConfig({
  testDir: "./e2e",
  timeout: 30_000,
  retries: 0,
  use: { baseURL: "http://localhost:3100", trace: "retain-on-failure" },
  projects: [
    { name: "desktop", use: { ...devices["Desktop Chrome"] } },
    { name: "mobile", use: { ...devices["Pixel 7"] } },
  ],
  webServer: {
    command: "npx next start -p 3100",
    url: "http://localhost:3100",
    reuseExistingServer: !process.env.CI,
    env: { BACKEND_URL: "http://127.0.0.1:9" },
  },
});
