# Singletree web interface

The chat interface of a Singletree server: sessions, the conversation folded from the event log,
approvals, the files as they were at each step, and forks.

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
npx playwright install chromium   # once, for the commands below
npm run e2e         # Playwright: the flows in e2e/ against the mock
npm run e2e:real    # Playwright: the flows in e2e/real/ against real servers
```

### Against the mock

`npm run e2e` builds the app, serves it with `vite preview`, starts the mock as its API and runs
every flow in `e2e/*.spec.ts`: the connection, the new-session screen, the conversation,
approvals, a run in progress, the files panel, forks, the rail, the phone layout at 390 px and
the keyboard. Each test resets the mock and runs alone and in any order. The tests take turns
(one worker), because they share the one mock.

The preview server listens on 4173 and the mock on 8787. Where those are taken, set `UI_PORT`
and `MOCK_PORT`.

### Against real servers

`npm run e2e:real` needs what the server needs: `uv sync` done in the repository root, Docker
running and the sandbox image built (see the repository's README). It builds the interface into
the server package, then starts three servers on 127.0.0.1 with the scripted model, the Docker
sandbox and SQLite, runs `e2e/real/flows.spec.ts` against them, stops them and removes their
containers and files:

- one with `auth = "none"`, for the core path: a session, a file written and its diff, a
  command and its output, approvals, a fork, an edited message, a delete;
- one with `auth = "api_key"`: a missing, a wrong and the right key, and a key revoked while a
  session is open;
- one with `snapshot_max_mb = 0`, where no workspace is recorded and a fork is refused.

The servers take three consecutive ports from `E2E_REAL_PORT` (default 18740) and keep their
files in `E2E_REAL_DIR` (default: a folder in the system's temporary directory). With
`E2E_REAL_KEEP=1` that folder, with the servers' logs, is left behind.

### Screenshots

One PNG for every base screen and state, in both themes, at 1440x900 and 390x844, from the mock.
They are for looking at: nothing is asserted about them.

```sh
SHOTS_DIR=/tmp/singletree-shots npm run e2e:screens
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
| `e2e/` | Playwright flows against the mock, one file per part of the interface, and `screens.spec.ts` for screenshots; `e2e/real/` holds the flows against real servers and what starts them |
| `PRODUCT.md`, `DESIGN.md` | product context and the design system |

## The mock

`npm run mock` serves the API from memory with seeded sessions and a scripted model, so the
interface can be developed and tested with Node alone. Its options, the directives its model
follows and its test routes are described at the top of `mock/server.mjs`.

## Fonts

Host Grotesk (Element Type) and JetBrains Mono (JetBrains), the variable Latin files of the
`@fontsource-variable` packages, served from `public/fonts/` under the SIL Open Font License in
`LICENSE-host-grotesk.txt` and `LICENSE-jetbrains-mono.txt` beside them. Nothing is loaded from
another host at run time.
