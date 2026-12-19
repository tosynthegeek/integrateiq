import { defineConfig } from "@playwright/test";

const baseURL = "http://127.0.0.1:4174/integrateiq/";

export default defineConfig({
  testDir: "./e2e",
  testMatch: "showcase.spec.ts",
  use: { baseURL },
  webServer: {
    command:
      "npx vite preview showcase --host 127.0.0.1 --port 4174 --strictPort --bypass-lock --base=/integrateiq/",
    url: baseURL,
  },
});
