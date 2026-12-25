import { defineConfig } from "@playwright/test";
import { SERVERS } from "./e2e/real/servers";

// The flows in e2e/real run against real Singletree servers with the scripted model, the Docker
// sandbox and SQLite. The suite starts the servers itself and stops them: see
// e2e/real/servers.ts for what it needs and the two variables that move it elsewhere.
export default defineConfig({
  testDir: "e2e/real",
  globalSetup: "./e2e/real/servers.ts",
  timeout: 90_000,
  expect: { timeout: 15_000 },
  workers: 1,
  fullyParallel: false,
  forbidOnly: !!process.env.CI,
  reporter: "line",
  use: {
    // The page is loaded from the server itself, so it is the server's own origin.
    baseURL: SERVERS.open,
    trace: "retain-on-failure",
    contextOptions: { reducedMotion: "reduce" },
  },
});
