import { defineConfig } from "@playwright/test";

// The flows run against the app, built and served by `vite preview`, with the mock as its API.
const uiPort = Number(process.env.UI_PORT ?? 4173);
const apiPort = Number(process.env.MOCK_PORT ?? 8787);

export default defineConfig({
  testDir: "e2e",
  testIgnore: "real/**",
  timeout: 60_000,
  workers: 1,
  reporter: "line",
  use: { baseURL: `http://127.0.0.1:${uiPort}`, trace: "retain-on-failure" },
  webServer: [
    {
      command: `node mock/server.mjs`,
      env: { PORT: String(apiPort), MOCK_SPEED: process.env.MOCK_SPEED ?? "6" },
      url: `http://127.0.0.1:${apiPort}/v1/meta`,
      reuseExistingServer: false,
    },
    {
      command: `npx vite build && npx vite preview --port ${uiPort} --strictPort`,
      env: { SINGLETREE_API: `http://127.0.0.1:${apiPort}` },
      url: `http://127.0.0.1:${uiPort}`,
      reuseExistingServer: false,
    },
  ],
});
