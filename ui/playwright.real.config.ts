import { defineConfig } from "@playwright/test";

// The flows in e2e/real run against a real Singletree server that is already up (see
// README.md, "Against a real server"). UI_URL is where the interface is served: the server
// itself when it bundles the build, or a Vite dev server that proxies /v1 to it.
export default defineConfig({
  testDir: "e2e/real",
  timeout: 90_000,
  workers: 1,
  reporter: "line",
  use: {
    baseURL: process.env.UI_URL ?? "http://127.0.0.1:8642",
    trace: "retain-on-failure",
  },
});
