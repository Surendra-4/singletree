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

- **From source:** `npm run build:server` type-checks and builds straight into
  `../src/singletree/server/static/`. That directory is build output and is ignored by git.
  Start the server after the build: it decides at start-up whether a UI is bundled.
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
npx playwright install chromium   # once, for the two commands below
npm run e2e         # Playwright: builds the app, starts the mock, runs e2e/flows.spec.ts
npm run e2e:real    # Playwright against a real server that is already running (see below)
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
# in ui/: build the interface into the server package
npm run build:server
# in the repository root: start the server (it bundles the interface it finds at start-up)
uv run singletree serve --config that-file.toml
# in ui/, in another terminal
UI_URL=http://127.0.0.1:8642 npm run e2e:real
```

`UI_URL` is where the interface is served: the server itself, or a `npm run dev` server that
proxies to it. To cover API keys as well, run a second server with `auth = "api_key"`, create a
key (`singletree tenants create NAME`, then `singletree keys create --tenant ID`) and pass
`KEY_UI_URL` and `SINGLETREE_KEY`. To cover a workspace that is too large to snapshot, run
one more server with `snapshot_max_mb = 0` under `[sandbox]` and pass its address as
`TINY_UI_URL`.

Screenshots of the main states, at 1440 and 390 px in both themes, come from a server with an
empty database and land in `test-results/shots/`:

```sh
SHOTS=1 UI_URL=http://127.0.0.1:8642 npm run e2e:real -- screens.spec.ts
```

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
| `e2e/` | Playwright flows against the mock; `e2e/real/` holds the flows and the screenshot run against a real server |
| `PRODUCT.md`, `DESIGN.md` | product context and the design system |

## The mock

`npm run mock` serves the API from memory with seeded sessions and a scripted model, so the
interface can be developed and tested with Node alone. Its options, the directives its model
follows and its three test routes are described at the top of `mock/server.mjs`.

## Fonts

Host Grotesk (Element Type) and JetBrains Mono (JetBrains), the variable Latin files of the
`@fontsource-variable` packages, served from `public/fonts/` under the SIL Open Font License in
`LICENSE-host-grotesk.txt` and `LICENSE-jetbrains-mono.txt` beside them. Nothing is loaded from
another host at run time.
