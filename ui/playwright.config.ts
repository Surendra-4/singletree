import { defineConfig, devices } from "@playwright/test";

// The flows in e2e/ run against the app, built and served by `vite preview`, with the mock as
// its API. A test resets the mock it uses, so every worker gets a mock of its own and a preview
// server in front of it: worker n uses the ports UI_PORT + n and MOCK_PORT + n (see e2e/util.ts).
// All of them are started here and stopped when the run ends.
//
//   E2E_WORKERS  how many tests run at once (default 4)
//   UI_PORT      the first preview server's port (default 4173)
//   MOCK_PORT    the first mock's port (default 8787)
//   MOCK_SPEED   divides the mock's simulated waits (default 6)
//
// `--project=chromium` runs every flow in Chromium. The tests with @core in their title also run in
// the engines of Firefox and Safari and on a tablet, and those of the phone layout in Safari's.
const workers = Number(process.env.E2E_WORKERS ?? 4);
const uiPort = Number(process.env.UI_PORT ?? 4173);
const apiPort = Number(process.env.MOCK_PORT ?? 8787);
const each = Array.from({ length: workers }, (_, n) => n);
const CORE = /@core/;

export default defineConfig({
  testDir: "e2e",
  snapshotPathTemplate: "{testDir}/{testFilePath}-snapshots/{arg}{ext}",
  // Generous, because the suite also runs on shared machines under load. A passing test never
  // waits for either.
  timeout: 180_000,
  expect: { timeout: 15_000 },
  workers,
  fullyParallel: true,
  forbidOnly: !!process.env.CI,
  reporter: "line",
  use: {
    trace: "retain-on-failure",
    // Nothing waits for a transition to end: the tests see the page as it will be.
    contextOptions: { reducedMotion: "reduce" },
  },
  projects: [
    {
      name: "chromium",
      testIgnore: ["real/**", "pictures.spec.ts"],
      use: { permissions: ["clipboard-read", "clipboard-write"] },
    },
    { name: "firefox", grep: CORE, testIgnore: "real/**", use: devices["Desktop Firefox"] },
    { name: "webkit", grep: CORE, testIgnore: "real/**", use: devices["Desktop Safari"] },
    {
      name: "tablet",
      grep: CORE,
      // These need a mouse, a keyboard that is there from the start, or a wide window.
      grepInvert: /@desk/,
      testIgnore: "real/**",
      use: devices["iPad Pro 11"],
    },
    { name: "phone", testMatch: "phone.spec.ts", use: devices["iPhone 15"] },
    // Apart from the flows, because a machine that draws letters differently fails it: see the file.
    { name: "pictures", testMatch: "pictures.spec.ts" },
  ],
  // Started one after the other, so the build is there before the first preview server.
  webServer: [
    ...each.map((n) => ({
      command: "node mock/server.mjs",
      env: { PORT: String(apiPort + n), MOCK_SPEED: process.env.MOCK_SPEED ?? "6" },
      url: `http://127.0.0.1:${apiPort + n}/v1/meta`,
      reuseExistingServer: false,
    })),
    ...each.map((n) => ({
      // Vite refuses a second preview of one project unless it is told that it is meant.
      command: `${n === 0 ? "npx vite build && " : ""}npx vite preview --port ${uiPort + n} --strictPort --bypass-lock`,
      env: { SINGLETREE_API: `http://127.0.0.1:${apiPort + n}` },
      url: `http://127.0.0.1:${uiPort + n}`,
      reuseExistingServer: false,
      timeout: 180_000,
    })),
  ],
});
