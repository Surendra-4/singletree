# Singletree web interface

The chat workspace for a Singletree server: sessions, the transcript folded from the event log,
approvals, the timeline scrubber with the workspace at each snapshot, and forks.

Vite, React 19 and TypeScript in strict mode. State is one zustand store; the transcript is
virtualised with `@tanstack/react-virtual`; Markdown and line diffs are small modules in this
repository. There is no component kit.

## Run it

```sh
npm install
npm run mock      # the mock server on 127.0.0.1:8787 (no dependencies)
npm run dev       # the interface, with /v1 proxied to the mock
```

To develop against a real server, point the proxy at it:

```sh
SINGLETREE_API=http://127.0.0.1:8642 npm run dev
```

## How the interface gets into the server

The server serves the built interface at `/` when `src/singletree/server/static/index.html`
exists (see `src/singletree/server/static.py`). There are two ways it gets there:

- **From source:** `npm run build:server` builds and copies `dist/` into
  `../src/singletree/server/static/`. That directory is build output and is ignored by git.
  Start the server after the copy: it decides at start-up whether a UI is bundled.
- **Docker:** `deploy/Dockerfile` builds this directory in a Node stage (`npm ci && npm run
  build`) and copies the result into the image. Nothing to do by hand.

The server sends the page with a Content-Security-Policy that allows scripts, fonts and
connections from its own origin only. The interface is built for that: no inline script (the
theme is applied by `public/theme.js`), fonts served from `public/fonts/`.

`dist/` can also be served from another origin. Then set the server URL and API key under
**Connection** in the interface (kept in the browser's localStorage) and list that origin in the
server's `cors_origins`.

## Check it

```sh
npm run lint        # Biome: lint and format
npm run typecheck   # tsc --noEmit
npm test            # vitest: reducer, stream client, Markdown, diff
npm run build       # typecheck, then dist/
npm run e2e         # Playwright against the mock and the built app
npm run e2e:real    # Playwright against a real server (see below)
SHOTS=1 npm run e2e -- e2e/screens.spec.ts   # screenshots from the mock into test-results/shots
```

### Against a real server

`e2e/real/` drives a running Singletree server through its scripted model backend, so it needs
no model. Give the server two endpoints, a fast one and a slow one, and the `unsafe-process`
sandbox (or Docker):

```toml
auth = "none"

[[endpoints]]
name = "default"
base_url = "http://unused"
model = "scripted:40tps"
backend = "scripted"

[[endpoints]]
name = "slow"
base_url = "http://unused"
model = "scripted:5tps"
backend = "scripted"

[sandbox]
driver = "unsafe-process"

[limits]
requests_per_minute = 100000
max_active_sessions_per_tenant = 64
```

```sh
npm run build:server && uv run singletree serve --config that-file.toml   # from the repository root
UI_URL=http://127.0.0.1:8642 npm run e2e:real
```

`UI_URL` is where the interface is served: the server itself, or a `npm run dev` server that
proxies to it. To cover API keys as well, run a second server with `auth = "api_key"`, create a
key (`singletree tenants create NAME`, then `singletree keys create --tenant ID`) and pass
`KEY_UI_URL` and `SINGLETREE_KEY`. `SHOTS=1` with `e2e/real/screens.spec.ts` takes the
screenshots from a server with an empty database.

## Where things are

| path | what it is |
|---|---|
| `src/api/types.ts` | wire types mirrored from `src/singletree/events.py` and `protocols.py` |
| `src/api/client.ts` | every HTTP call, in one module |
| `src/api/sse.ts` | the session stream over fetch, with reconnect from the last seq |
| `src/state/transcript.ts` | the pure reducer: event log and live deltas to transcript |
| `src/state/app.ts` | the store: connection, session list, the open session and its stream |
| `src/components/` | the interface |
| `src/markdown/`, `src/diff/` | the Markdown renderer for model output and the line diff |
| `mock/` | the mock server, its fixtures and scripted model |
| `e2e/` | Playwright flows and the screenshot run against the mock; `e2e/real/` against a real server |
| `PRODUCT.md`, `DESIGN.md` | product context and the design system |

## The mock

`node mock/server.mjs` reads `PORT` (8787), `MOCK_SPEED` (a multiplier for all pacing) and
`MOCK_KEY` (when set, the API needs that bearer key). A message drives its fake model with one
directive per line: `!tool <name> <json>` proposes a tool call, `!say <text>` is the final
answer, `!slow` streams a long answer, `!fail` makes the model call fail. Without a directive it
reads `README.md` and answers in Markdown. `POST /__mock/reset` restores the seeded sessions and
`POST /__mock/drop-streams` cuts every open stream.

## Fonts

Go and Go Mono by Bigelow & Holmes, subset and served from `public/fonts/` under the licence in
`public/fonts/LICENSE-go-fonts.txt`. Nothing is loaded from another host at run time.
