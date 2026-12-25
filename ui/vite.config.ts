import react from "@vitejs/plugin-react";
import type { ProxyOptions } from "vite";
import { defineConfig } from "vitest/config";

// The dev server forwards the API to a Singletree server (or the mock) so the browser talks to
// one origin. Point SINGLETREE_API at the real server to switch.
const api = process.env.SINGLETREE_API ?? "http://127.0.0.1:8787";

// A server without keys takes a request that names an Origin only when that origin is its own.
// The page is served from here and the API from there, so the page's own origin is forwarded
// as the server's. Any other origin goes through as it came, and the server refuses it.
const proxy: Record<string, ProxyOptions> = {
  "/v1": {
    target: api,
    changeOrigin: true,
    configure: (server) => {
      server.on("proxyReq", (forwarded, request) => {
        const { origin, host } = request.headers;
        if (origin !== undefined && URL.canParse(origin) && new URL(origin).host === host) {
          forwarded.setHeader("origin", new URL(api).origin);
        }
      });
    },
  },
};

export default defineConfig({
  plugins: [react()],
  server: { host: "127.0.0.1", proxy },
  preview: { host: "127.0.0.1", proxy },
  build: { target: "es2022" },
  test: { environment: "node", include: ["src/**/*.test.ts"] },
});
