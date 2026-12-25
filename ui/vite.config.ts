import react from "@vitejs/plugin-react";
import { defineConfig } from "vitest/config";

// The dev server forwards the API to a Singletree server (or the mock) so the browser talks to
// one origin. Point SINGLETREE_API at the real server to switch.
const api = process.env.SINGLETREE_API ?? "http://127.0.0.1:8787";

export default defineConfig({
  plugins: [react()],
  server: {
    host: "127.0.0.1",
    proxy: { "/v1": { target: api, changeOrigin: true } },
  },
  preview: {
    host: "127.0.0.1",
    proxy: { "/v1": { target: api, changeOrigin: true } },
  },
  build: { target: "es2022", sourcemap: false },
  test: { environment: "node", include: ["src/**/*.test.ts"] },
});
