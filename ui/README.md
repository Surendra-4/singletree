# Singletree web interface

The chat interface of a Singletree server: the sessions in a sidebar, one conversation folded
from the session's event log, the approval that waits above the message box, and beside the
conversation the files as they are now or as they were after any step. A message can be edited
and any answer forked, which continues in a new session.

Vite, React 19 and TypeScript in strict mode. State is one zustand store. The thread draws
every block and leaves the ones off screen to the browser (`content-visibility`); long files
and diffs are virtualised with `@tanstack/react-virtual`. Markdown and line diffs are small
modules in this repository. There is no component kit: the styles are plain CSS on the tokens
in `src/styles/tokens.css`.

## Run it

Against the mock, which needs nothing but Node:

```sh
npm install
npm run mock      # the mock server on 127.0.0.1:8787
npm run dev       # the interface on 127.0.0.1:5173, with /v1 proxied to the mock
```

Against a real server, point the proxy at it:

```sh
SINGLETREE_API=http://127.0.0.1:8642 npm run dev
```

The page then comes from the dev server and the API from the Singletree server, through the
proxy in `vite.config.ts` (`npm run preview` has the same one). Two things follow from that:

- A server with `auth = "none"` takes a request that names an `Origin` only when the origin is
  its own, and the browser names the dev server's. The proxy therefore forwards the origin of
  its own page as the server's origin. A request that names any other origin is forwarded as
  it came, so the server still refuses a page of another site that reaches for it through the
  dev server. Nothing has to be added to the server's `cors_origins`.
- A server with `auth = "api_key"` asks for a key on every request. The interface opens
  **Connection** by itself when the key is missing or refused; the key is kept in the
  browser's localStorage.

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
| `src/state/thread.ts` | the thread's view model: bubbles and agent blocks from the transcript |
| `src/state/points.ts`, `workspace.ts`, `loader.ts` | the files at a point of the log, what is loaded for them, and the cache that loads each thing once |
| `src/state/app.ts` | the store: connection, session list, the open session and its stream |
| `src/state/settings.ts` | what the browser keeps: connection, theme, completion checks |
| `src/App.tsx` | the shell: sidebar, main pane, the slot of the files panel, the keyboard |
| `src/components/` | the sidebar, the bar, the composer, the approval card, dialogs and popups |
| `src/components/thread/` | the conversation and how it words what the log says |
| `src/components/files/` | the files panel: changes, all files, a file or a diff |
| `src/styles/` | the tokens, the base and the shell's layout; a component's own styles are beside it |
| `src/markdown/`, `src/diff/` | the Markdown renderer for model output and the line diff |
| `mock/` | the mock server, its fixtures and scripted model |
| `e2e/` | Playwright flows against the mock; `e2e/real/` holds the flows and the screenshot run against a real server |
| `PRODUCT.md`, `DESIGN.md` | product context and the design system |

## The mock

`npm run mock` serves the API from memory with seeded sessions and a scripted model, so the
interface can be developed and tested with Node alone. Its options, the directives its model
follows and its three test routes are described at the top of `mock/server.mjs`.

A session in the mock starts with three files, which its log records as a first snapshot. A
session on a real server starts with an empty workspace.

## Fonts

Host Grotesk (Element Type) and JetBrains Mono (JetBrains), the variable Latin files of the
`@fontsource-variable` packages, served from `public/fonts/` under the SIL Open Font License in
`LICENSE-host-grotesk.txt` and `LICENSE-jetbrains-mono.txt` beside them. Nothing is loaded from
another host at run time.
