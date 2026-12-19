import { defineConfig } from "@playwright/test";

if (!process.env.TEST_API_PORT)
  throw new Error("Run through tests/integration/test_dashboard.py for a disposable API.");
export default defineConfig({
  testDir: "./e2e",
  testIgnore: "showcase.spec.ts",
  workers: 1,
  use: { baseURL: "http://127.0.0.1:15173" },
  webServer: {
    command: "npm run dev -- --mode e2e --port 15173",
    url: "http://127.0.0.1:15173",
  },
  expect: { timeout: 10000 },
});
