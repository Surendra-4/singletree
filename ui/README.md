# Singletree web interface

The chat interface of a Singletree server: the sessions in a sidebar, one conversation folded
from the session's event log, the approval that waits above the message box, and beside the
conversation the files as they are now or as they were after any recorded step. A message can
be tried again or edited and sent again, and a new session can be forked from a recorded step or
from the end of an answer. All of these leave the session they start from as it is: a switcher
under the message steps between its attempts, and a tree in the bar shows every session that was
forked. In the sidebar a session and its forks are one row, and are deleted together. A command bar (Ctrl-K or Cmd-K) finds a session or an action.

A new session can be given tools by switches in its settings: sub-agents, and where the server
offers them the web tools and memory, and by a checkbox for each MCP server the operator
configured. The Memory page (`#/memory`, a row in the sidebar) lists
the notes that sessions keep, adds one and deletes one or all of them; with memory off on the
server it is there as long as old notes are. A session that was shown notes says so at the start
of its thread.

Vite, React 19 and TypeScript in strict mode. State is one zustand store. The thread draws its
newest blocks first and the older ones a few at a time, and leaves the ones off screen to the
browser (`content-visibility`); long files and diffs are virtualised with
`@tanstack/react-virtual`. Markdown, line diffs and syntax highlighting are small modules in
this repository. There is no component kit: the styles are plain CSS on the tokens in
`src/styles/tokens.css`.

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
- A server with `auth = "oidc"` shows a sign-in screen. The sign-in comes back to the address in
  `oidc.public_url`, so to try it through the dev server set that to the dev server's own.

### Signing in

With `auth = "oidc"` the interface asks `/v1/auth/config` and `/v1/auth/me` before anything else,
and only when it talks to the server its page came from and holds no API key: a key is used
instead of a sign-in, and a browser sends the sign-in's cookie nowhere else. Signing in is a link
that leaves the page. What was typed and not sent when a sign-in ended waits in the tab's session
storage until signing in has brought the page back.

Against the mock, `POST /__mock/oidc` turns it on, and `POST /__mock/end-sign-ins` ends every
sign-in: see the top of `mock/server.mjs`.

### The admin page

`/admin` shows how a server is used. It is a chunk of its own, loaded only there, and it always
talks to the server its page came from, whatever server the chat is pointed at. Against the mock,
open <http://127.0.0.1:5173/admin#code=mock-code>. The code works once, like a real one: restart
the mock to use it again. The mock's users, their 90 days and the switches for its states are in
`mock/admin.mjs`.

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
npm test            # vitest: the state, the API client, Markdown, diffs, the files panel, wording
npm run build       # typecheck, then dist/
npx playwright install chromium firefox webkit   # once, for the commands below
npm run e2e         # Playwright: the flows in e2e/ against the mock
npm run e2e:real    # Playwright: the flows in e2e/real/ against real servers
```

### Against the mock

`npm run e2e` builds the app and runs every flow in `e2e/*.spec.ts`: the connection, signing in,
the new-session screen, the conversation, approvals, a run in progress, the files panel, forks, the
attempts at a message and the tree of forks, the command bar, the sidebar, the phone layout at
390 px, the keyboard, a page that fails, a slow network and a server that never answers, the
Memory page, the web and memory tools, MCP servers, the admin page, and the main screens against
the WCAG 2.2 AA rules that axe can check. Each test resets the mock and runs
alone and in any order.

Playwright calls the browsers projects, and `npm run e2e -- --project=<name>` runs one:

| project | what runs |
|---|---|
| `chromium` | every flow |
| `firefox`, `webkit` | the tests with `@core` in their title, in the engines of Firefox and Safari |
| `tablet` | the same tests in WebKit at the size of an iPad, with touch, but for those with `@desk`, which need a mouse, a keyboard or a wide window |
| `phone` | the phone layout in WebKit as on an iPhone, with touch |
| `pictures` | a few screens against the pictures of them in `e2e/pictures.spec.ts-snapshots/` |

They are not a real phone, a real Safari or a screen reader: those have to be tried by hand. CI
runs `chromium` and `pictures` on every change of the interface. The `Browsers` workflow, started
by hand and once a week, runs all of them.

Four tests run at once. A test resets the mock it uses, so every worker has a mock of its own
and a `vite preview` server in front of it: worker n listens on 4173 + n, and its mock on
8787 + n. `E2E_WORKERS` sets how many there are; `UI_PORT` and `MOCK_PORT` move the two ranges
where those ports are taken. A test marked `fixme` waits for a fix in the interface, which its
annotation names.

### Against real servers

`npm run e2e:real` needs what the server needs: `uv sync` done in the repository root, Docker
running and the sandbox image built (see the repository's README). It builds the interface into
the server package, then starts four servers on 127.0.0.1 with the scripted model, the Docker
sandbox and SQLite, runs the flows in `e2e/real/` against them, stops them and removes their
containers and files:

- one with `auth = "none"` and memory on, for the core path: a session, a file written and its
  diff, a command and its output, approvals, a sub-agent, a fork, an edited message, a message
  tried again, a delete, a wait for the one slot of a model server, and a note that one session
  saves, the next is shown, and a third is not once it is deleted;
- one with `auth = "api_key"`: a missing, a wrong and the right key, and a key revoked while a
  session is open;
- one with `snapshot_max_mb = 0`, where no workspace is recorded and a fork is refused;
- one with `auth = "oidc"`, against the stand-in identity provider of `e2e/real/idp.ts`: signing
  in and out, a refused address, a sign-in ended from the command line and the admin page.

The web tools and MCP servers are covered against the mock only: a real server fetches nothing
but public addresses, so a test has no page of its own for it to read, and these servers have no
MCP server configured.

The servers and the provider take five consecutive ports from `E2E_REAL_PORT` (default 18740), and
the servers keep their files in `E2E_REAL_DIR` (default: a folder in the system's temporary directory). With
`E2E_REAL_KEEP=1` that folder, with the servers' logs, is left behind.

### Screenshots

One PNG for every screen and state, in both themes, at 1440x900 and 390x844, from the mock.
They are for looking at: nothing is asserted about them.

```sh
SHOTS_DIR=/tmp/singletree-shots npm run e2e:screens
```

The `pictures` project compares: thirteen screens at 1440x900 and five at 390x844, in both themes (the
admin page on a phone in the light one), with fixed data and a fixed clock, against the PNGs in
`e2e/pictures.spec.ts-snapshots/`. They are
recorded where they are compared, on GitHub's runner. After a change that is meant, record them
again, look at them and commit them:

```sh
gh workflow run browsers.yml --ref <branch> -f args=--project=pictures -f update_snapshots=true
gh run download <run-id> -n snapshots -D /tmp/snapshots && cp -R /tmp/snapshots/. .
```

The page brings its own fonts, but the edges of the letters are smoothed by the machine: another
system, another version of Playwright's Chromium or another font configuration can differ by a
shade and fail the comparison with nothing wrong. That is why they are a project of their own.
The same run draws the PNGs in `public/` again, with `scripts/images.mjs`.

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
| `src/state/rewind.ts` | the view rewound to an earlier point: the points of a log, their names, and the store that steps and replays between them |
| `src/state/family.ts` | the sessions forked from one another: the attempts at a message, the tree, and how each session stands |
| `src/state/groups.ts` | the rows of the session list: a session together with its forks, which of them a row opens and what it is doing |
| `src/state/commands.ts` | what the command bar offers for the open session as it stands, and what matches the typed words |
| `src/state/notes.ts` | the notes that sessions keep, read a page at a time, added and deleted |
| `src/state/settings.ts` | what the browser keeps: connection, theme, completion checks, whether the sidebar is shown, single-key shortcuts |
| `src/state/signin.ts`, `src/api/auth.ts` | signing in through an identity provider: its sentences, what is kept over the way to the provider, and the calls |
| `src/App.tsx` | the shell: sidebar, main pane, the slot of the files panel, the keyboard |
| `src/components/` | the sidebar, the bar with the tree of forks, the new-session screen, the composer, the approval card, the command bar, dialogs and popups |
| `src/components/MemoryPage.tsx`, `tools.ts` | the Memory page, and the tools and MCP servers a session can be given, in the words of their switches and boxes and of its chip |
| `src/components/thread/` | the conversation and how it words what the log says; `Line.tsx` and `line.css` are the line beside it, with its nodes, ticks and ring, `MarkLabel.tsx` the label a mark shows, and `AttemptSwitch.tsx` the switcher under a message that has more than one attempt |
| `src/layout.ts` | the widths the shell is laid out by, for what is decided in code |
| `src/state/route.ts` | what an address names |
| `src/favicon.ts` | the browser tab: its title, and its icon, drawn for the state of the open session |
| `scripts/images.mjs` | draws the icons and the link preview in `public/` that are PNGs, from `public/favicon.svg` |
| `src/components/files/` | the files panel: changes, all files, a file or a diff |
| `src/admin/` | the admin page: the sign-in (`gate.ts`), the polling (`feed.ts`), its own calls, the charts (`DayChart.tsx`) and the dashboard's parts |
| `src/styles/` | the tokens, the base and the shell's layout; a component's own styles are beside it |
| `src/markdown/`, `src/diff/`, `src/code/` | the Markdown renderer for model output, the line diff, and syntax highlighting |
| `mock/` | the mock server, its fixtures and scripted model |
| `e2e/` | Playwright flows against the mock, one file per part of the interface, and `screens.spec.ts` for screenshots; `e2e/real/` holds the flows against real servers and what starts them |
| `PRODUCT.md`, `DESIGN.md` | product context and the design system |

## The mock

`npm run mock` serves the API from memory with seeded sessions, a few notes and a scripted
model, so the interface can be developed and tested with Node alone. It offers the web tools,
with a few pages of its own for a web, memory, and three MCP servers, one of them away. Its
options, the directives its model follows and its test routes are described at the top of
`mock/server.mjs`.

A session in the mock starts with three files, which its log records as a first snapshot. A
session on a real server starts with an empty workspace.

## Fonts

Host Grotesk (Element Type) and JetBrains Mono (JetBrains), the variable Latin files of the
`@fontsource-variable` packages, served from `public/fonts/` under the SIL Open Font License in
`LICENSE-host-grotesk.txt` and `LICENSE-jetbrains-mono.txt` beside them. Nothing is loaded from
another host at run time.
