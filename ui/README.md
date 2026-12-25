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

To use a real server, point the proxy at it:

```sh
SINGLETREE_API=http://127.0.0.1:8000 npm run dev
```

or serve `dist/` from anywhere and set the server URL and API key under **Connection** in the
interface (kept in the browser's localStorage). A server on another origin must allow CORS for
the `Authorization`, `Content-Type` and `Last-Event-ID` headers.

## Check it

```sh
npm run lint        # Biome: lint and format
npm run typecheck   # tsc --noEmit
npm test            # vitest: reducer, stream client, Markdown, diff
npm run build       # typecheck, then dist/
npm run e2e         # Playwright against the mock and the built app
SHOTS=1 npm run e2e -- e2e/screens.spec.ts   # screenshots into test-results/shots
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
| `e2e/` | Playwright flows and the screenshot run |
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
