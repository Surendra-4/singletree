import { defineConfig } from "@playwright/test";

// The flows in e2e/ run against the app, built and served by `vite preview`, with the mock as
// its API. Both are started here and stopped when the run ends. On a machine where the default
// ports are taken, set UI_PORT and MOCK_PORT.
const uiPort = Number(process.env.UI_PORT ?? 4173);
const apiPort = Number(process.env.MOCK_PORT ?? 8787);

export default defineConfig({
  testDir: "e2e",
  testIgnore: "real/**",
  timeout: 45_000,
  expect: { timeout: 10_000 },
  // One mock serves every test and each test resets it, so the tests take turns.
  workers: 1,
  fullyParallel: false,
  forbidOnly: !!process.env.CI,
  reporter: "line",
  use: {
    baseURL: `http://127.0.0.1:${uiPort}`,
    trace: "retain-on-failure",
    // Nothing waits for a transition to end: the tests see the page as it will be.
    contextOptions: { reducedMotion: "reduce" },
    permissions: ["clipboard-read", "clipboard-write"],
  },
  webServer: [
    {
      command: "node mock/server.mjs",
      env: { PORT: String(apiPort), MOCK_SPEED: process.env.MOCK_SPEED ?? "6" },
      url: `http://127.0.0.1:${apiPort}/v1/meta`,
      reuseExistingServer: false,
    },
    {
      command: `npx vite build && npx vite preview --port ${uiPort} --strictPort`,
      env: { SINGLETREE_API: `http://127.0.0.1:${apiPort}` },
      url: `http://127.0.0.1:${uiPort}`,
      reuseExistingServer: false,
      timeout: 180_000,
    },
  ],
});
