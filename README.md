# Singletree

An agent harness server for small open models.

A harness is everything around the model: the loop, the tools, what goes into the prompt, the
sandbox, the session history and the stream to the user. Singletree is that part, built for
models of a few billion parameters served by llama.cpp, and for many people sharing one
deployment. It comes with a web chat UI.

A singletree is the bar that hitches one horse to its load.

## Why

Small models can call one tool correctly. What they cannot do is keep it up. On the Berkeley
function-calling benchmark (v4), Qwen3 models from 0.6B to 8B get 72 to 88% of single calls
right. On multi-turn tasks the 4B model gets 22% and the 0.6B model 3.6%. The distance between
those numbers is the harness's job: what the model is shown, what it is allowed to say, and
what happens when it gets something wrong.

Existing harnesses are written for large hosted models. People who run them on small local
models report tool calls that come out as text and are never run, prompts that take most of
the context window, and invented file names. `docs/RESEARCH.md` has the survey with sources.

## What it does

**The model cannot name what does not exist.** Tool calls are one JSON object that the model
server enforces while decoding. A tool argument that must be an existing file is restricted to
the files the session has seen, so a made-up path cannot be written at all. Where the server
cannot enforce a schema, calls written as text are recovered, malformed JSON is repaired, and a
path is checked against the workspace before it is refused or corrected.

**A session is a log.** Every message, model call, tool call and decision is appended to a log
that lives outside the worker and the sandbox. A worker that dies is replaced by any other
worker reading the same log. A browser that reconnects gets exactly what it missed. A recorded
session can be replayed with no model and no sandbox, which makes it a regression test that
costs nothing. Six tools are built in (list, read, search, write, edit and run). What a session is
offered beyond them is in its log too, so a replay needs no web, no saved notes and no MCP server.

**Fork from any step, files included.** The workspace is snapshotted after every tool call
that can change it. Start a new session from a step of the agent's work or from the end of an
answer, with the conversation and the files as they were. A workspace over the snapshot size
limit is not recorded, and a fork from such a point is refused.

**Local inference is shared fairly.** A llama.cpp server has a handful of slots. Model calls
wait in a queue per tenant, the tenant with the fewest running calls goes next, and a session
gets back the slot that still holds its prompt in cache.

**Commands run in a locked-down container.** One container per session: no network, no
capabilities, read-only root, a non-root user, memory, CPU and process limits. If the sandbox
cannot be set up the server refuses to start.

**A part of a task can go to a sub-agent.** With sub-agents on, the model has one more tool,
`delegate`, which hands a part of the task to a helper that starts with a fresh context and gives
back only its answer. The helper is a nested conversation in the same session log, one level
deep, in the same sandbox and under the same permission mode. A fork cannot start in the middle
of its work.

**Notes outlive a session.** With memory on, the model has `remember`, `recall` and `forget`, and
a new session is shown its tenant's newest notes, marked as data, before its first step. The
tenant reads, adds and deletes its notes in the UI or through the API.

**The model cannot make up a web address to fetch.** With the web tools on, `web_fetch` reads a
page and `web_search` asks a SearXNG instance that you run. The server makes the requests, and
the sandbox stays without a network. A page is fetched only from an address that the user wrote,
or that a search or a fetched page showed. So a page cannot have the model write a file's
contents into an address and send it out. A hostile page can still get some things out, by which
of its links the model follows and by what it searches for; `docs/SECURITY.md` says how.

**Tools from MCP servers.** The operator lists the servers, and a session names the ones it
wants. A server's list is cut down for a small model: a few tools, short descriptions, simpler
argument schemas. The list can be pinned by a hash, so that a server whose list changes has no
tools until you have looked. A server started as a command runs on the host with Singletree's
rights, outside the sandbox.

**People can sign in through an identity provider.** With `auth = "oidc"` they sign in to the UI
with OpenID Connect, each person into a tenant of their own, and programs go on using API keys.

All five are off until turned on. Web tools, memory and MCP need the operator's configuration,
and then the session has to ask. Sub-agents need only the session to ask. Sign-in is the
operator's choice. The tools are off because each one shown to a small model costs context. The
five came with 0.2.0: the 0.1.0 images do not have them.

**Every behaviour is a switch, and the bench measures it.** `singletree bench ablate` runs a
30-task suite with strict hidden graders under paired configurations and writes a profile of
the switches that help a given model. With `profiles_dir` set, the server applies that
profile to new sessions. The switches for web tools and memory are measured only when you name
them, and the choice of MCP servers cannot be swept.

**A chat UI that shows what the agent did.** The work behind an answer is one line above it.
The line unfolds into the steps, and each step opens to its command, output or change. The call
that waits for approval sits above the message box. A message sent while a run is in progress
is delivered in one of three modes. A files panel lists what the session changed and shows the
files as they are now or as they were after any recorded step.

## Quick start

You need Python 3.12 or newer with [uv](https://docs.astral.sh/uv/), Docker, and Node 22 to
build the UI.

```sh
git clone <this repository> singletree && cd singletree
uv sync
docker build -t singletree-sandbox:latest -f deploy/sandbox.Dockerfile deploy
(cd ui && npm ci && npm run build:server)
```

Try it without a model first. The scripted backend follows simple directives, which is enough
to see the whole system work:

```sh
cat > singletree.toml <<'EOF'
auth = "none"

[[endpoints]]
name = "default"
base_url = "http://unused"
model = "scripted:40tps"
backend = "scripted"
EOF
uv run singletree serve --config singletree.toml
```

Open http://127.0.0.1:8642, start a session and send:

```
!tool write_file {"path": "hello.txt", "content": "hello"}
```

With a real model, start llama.cpp and point the endpoint at it:

```sh
llama-server -hf unsloth/Qwen3.5-4B-GGUF:Q4_K_M --host 127.0.0.1 --port 8080 -c 16384 --parallel 2
```

```toml
[[endpoints]]
name = "default"
base_url = "http://127.0.0.1:8080/v1"
model = "default"
backend = "llamacpp"
```

`auth = "none"` is for a server only you can reach. It answers requests addressed to
`localhost`, `127.0.0.1` or `::1` and refuses the pages of other sites; `allowed_hosts` in the
configuration adds names. For anything else use the default, `auth = "api_key"`, or
`auth = "oidc"` to have people
[sign in through an identity provider](docs/OPERATIONS.md#sign-in-through-an-identity-provider).
With either, programs use keys:

```sh
uv run singletree tenants create me
uv run singletree keys create --tenant <tenant id>
```

`deploy/docker-compose.yml` runs Singletree with PostgreSQL and a llama.cpp server.
`deploy/singletree.example.toml` documents every option.

[`docs/OPERATIONS.md`](docs/OPERATIONS.md) is the page for whoever runs a deployment: the first
start, the smoke check after a deploy, uptime, logs and alerts, backup and a rehearsed restore,
upgrade and rollback, a staging copy, a domain with TLS, tenants and keys, sign-in through a
provider, usage and daily limits, the web tools, memory, MCP servers and sub-agents.
[`docs/DATA.md`](docs/DATA.md) lists what is stored about the people who use it, where, for how
long, what leaves the machine, and how it is deleted.

## The interface

The server serves the interface at its own address, with a light and a dark theme and a layout for
phones. The pictures of the conversation, the files panel, the rewound view and the first of the two
phone screens are from a real model's session: Qwen3.5-0.8B (Q4_K_M), llama.cpp build b13368, CPU
only, 2 threads, 27 December 2026, the second of two attempts
([`docs/RESULTS.md`](docs/RESULTS.md) has the details). The model's work has faults that they show:
commands that failed, a reply that ran into the output limit, a test file with its own copy of the
function instead of an import, and an answer that speaks of two tests where there are four. The
forks, the command bar and the approval on a phone are scripted sessions from the interface's test
fixtures, not a model's output.

![A session with the work behind its first answer unfolded: two failed commands, wordcount.py written, a reply the harness could not use, the test file written, a test run, then the answer and the completion check that verified it](docs/img/conversation.png)

The work behind an answer is one line that unfolds into its steps. While a run is in progress a
status line says what the agent is doing, or that its call waits for a slot or for the model server.
A message can be sent during a run, with a choice of when it is delivered, and a call that needs
approval waits in a card above the message box. The files panel shows the changes, the diffs and all
files, as they are now or as they were after any recorded step.

The line beside the conversation marks every message and every tool call. A click on a mark rewinds
the view to that point, files included. The session stays as it is, and a message sent from there
goes on in a new one. "Try again" and "Edit message" do the same for a message that was already
sent: a switcher under it steps between the attempts, and a tree in the bar shows every session that
was forked. In the list on the left, a session and its forks are one row. Ctrl-K or Cmd-K opens a
command bar that finds a session or an action.

A server with `auth = "oidc"` shows a sign-in screen first, and then the account at the foot of the
list, with **Connection** and **Sign out**. A new session's settings have a **Tools** group: **Web**,
**Memory** and **Sub-agents**, as far as the server has them, and a checkbox for each MCP server.
The new tools are steps of the work like the others, and a sub-agent's task is one step,
"Delegated", that opens to what the sub-agent did. A session that was shown notes says so at its
start, and a run says so when it went without the tools of an MCP server the session asked for.
Notes are read, added and deleted on the **Memory** page, in the list on the left.

| | |
|---|---|
| ![The files panel beside the conversation, with the two new files and the diff of test_wordcount.py, which holds its own copy of count_words and four tests](docs/img/files.png) | ![A view rewound to a failed test run: the later steps are dimmed, and test_wordcount.py is as it was then, still with count_words([])](docs/img/rewind.png) |
| The files panel | Rewound to a step |
| ![A message with three attempts, and the tree of the sessions that were forked](docs/img/forks.png) | ![The command bar with the actions for the open session](docs/img/command-bar.png) |
| Attempts at a message, and the tree of forks | The command bar |

<img src="docs/img/phone.png" width="260" alt="On a phone: the second message, the work behind the answer unfolded into its steps, one of them a test run marked failed, the answer, and the completion check that verified it">
<img src="docs/img/phone-approval.png" width="260" alt="On a phone: an edit that waits for approval, with its diff and the buttons Deny and Allow">

A request that gets no answer within 30 seconds, an address that names nothing and a page that fails
each have a message that says what happened and what to do next.

### Admin page

`/admin` shows how a deployment is used: the users by name and email, how many are active now, today
and in the last 7 and 30 days, new users, runs and tokens per day, what runs at this moment and the
server's own counts, kept up to date while the page is open. It is off until `admin.emails` names who
may open it. They sign in with a link made on the server or, with `auth = "oidc"`, with their own
sign-in: see [The admin page](docs/OPERATIONS.md#the-admin-page).

![The admin page: eight headline numbers for users, activity, runs and tokens, over charts of active users, new users, runs by how they ended and tokens for each day](docs/img/admin.png)

The users and numbers in this picture are made up, by the interface's mock server.

## How it is built

```
browser ── REST + SSE ──> api ──┐                       ┌──> model server (llama.cpp)
                                ├── store (log, queue) ─┤
                 worker(s) ─────┘        bus            └──> sandbox (one per session)
```

The engine is two pure functions over the log, `fold` (events to state) and `decide` (state to
the next effect), and a driver that performs one effect and records it. `docs/ARCHITECTURE.md`
is the full specification. `docs/SECURITY.md` says what the sandbox protects and what it does
not. The diagram leaves out what the optional features reach: the worker makes the requests to
web sites, the search instance and MCP servers, and the api talks to the identity provider.

| Path | What is there |
|---|---|
| `src/singletree/engine`, `state.py` | the loop: decisions, guards, context budget |
| `src/singletree/actions`, `model` | prompts, the JSON action, repair, grounding, model clients |
| `src/singletree/tools`, `sandbox` | the built-in and optional tools, the Docker driver, snapshots |
| `src/singletree/web`, `mcpclient`, `notes.py` | fetching pages, the MCP client, memory notes |
| `src/singletree/store`, `bus` | SQLite and PostgreSQL logs, live fan-out |
| `src/singletree/scheduler` | slot scheduling and the worker loop |
| `src/singletree/server` | HTTP API, event stream and sign-in |
| `src/singletree/replay`, `bench` | replay, the task suite runner, statistics, load generator |
| `src/singletree/backup`, `smoke.py` | backup and restore, the check of a running deployment |
| `ui/` | the web UI (React, TypeScript) |
| `deploy/` | the images, compose files, examples for Caddy and nginx, Prometheus alert rules |
| `bench/` | the 30 tasks and their graders |

## Measured

All on one shared 16-core server with no GPU; `docs/RESULTS.md` has the conditions.

- Qwen3.5-4B on CPU passed 10 of 12 suite tasks in a first single-attempt run. The 0.8B model
  passed 3 of 30.
- In a later run over all 30 tasks, on older code, the 4B model with the default switches passed
  22 of the 28 attempts that an overloaded machine let finish (78.6%, interval 60.5% to 89.8%).
- A paired ablation of the 0.8B model (30 tasks, 2 repeats) showed no difference for any of four
  switches: every interval includes zero. The defaults passed 6 of 60 attempts, and the profile
  it wrote changes nothing. The sample is small.
- For three of the four switches (native tool calls, repair off, no workspace listing) that
  ablation was not a fair test: more than half of their attempts were stopped by the time limit
  on an overloaded box. The bench now marks such attempts as inconclusive, tries them again and
  leaves them out of the comparison. A new run has not been made yet: it waits for a machine that
  is not short of CPU.
- All of this was measured before a small change to the wording of the system prompt.
- 81 to 87% of prompt tokens came from the model server's cache.
- With the JSON action enforced by the server, none of 437 tool calls needed repair. 13 of
  them, all from the 0.8B model, were well formed but invalid (`timeout_s: 0`); such a value
  now falls back to the default.
- One SQLite process held 2,000 connected users with no errors, completing 25 runs a second
  (47 at 300 users). Beyond that, run PostgreSQL and add processes: three API and three worker
  processes completed 89 runs a second for 2,000 users with no errors.
- A server killed with SIGKILL in the middle of a model call, and in the middle of a shell
  command, resumed and finished the run without running the command twice.
- With a tenant flooding four slots with 40 calls, other tenants waited 1 to 3 seconds where
  first-come-first-served made them wait 19 to 21 (simulation).

Not measured, of what 0.2.0 added:

- None of the five (sign-in, web tools, memory, sub-agents, MCP) has been run on the graded tasks,
  and no run with a real model is on record for any of them. Whether a small model uses
  `delegate`, memory or the web tools sensibly is not known.
- Sign-in has been run in a real browser against a stand-in identity provider, never against a
  real one.
- The web tools have been run against a faked web, and once against one real page with the
  stand-in model. No real SearXNG has been tried.
- No third-party MCP server has been tried.

## What it does not do yet

- Only llama.cpp has been run against. Other OpenAI-compatible servers (Ollama, vLLM) use the
  same client but are untested.
- The sandbox is a container on a shared kernel. There is no microVM or gVisor driver, no disk
  quota, and no egress proxy: the choice is no network or bridge network.
- No roles inside a tenant. With sign-in, one person is one tenant.
- There are no per-tenant lists. When the web tools or memory are on, every tenant's sessions can
  ask for them, and every tenant can use every configured MCP server with the operator's
  credentials. The operator has no switch for sub-agents.
- From MCP servers only tools are used, not resources or prompts. A remote server gets fixed
  headers, with no OAuth. An image or audio in an answer is left out.
- Web search needs a SearXNG instance that you run. `web_fetch` reads text, not PDFs, and runs no
  JavaScript.
- Sub-agents go one level deep.
- Memory finds notes by the words they share with the query. There are no embeddings.
- A very small model still goes in circles, and advice rarely stops it: of 35 notes telling the
  0.8B model it was repeating itself, 10 were followed by a different call. The second note now
  takes the tools away and asks for the final answer. In a test of 24 runs with that and 24
  without it, 14 of each got that far: all 14 answered with it and all 14 ended as stalled without
  it, but 6 of the answers repeated themselves up to the output limit. That answer is now bounded
  to 1,000 characters: run again, none reached the output limit, and 7 of 14 were cut off at the
  bound, still repeating themselves. This ends the loop; it does not do work the model left undone,
  and it has not been measured on the graded tasks yet.

## Development

```sh
uv run ruff check . && uv run ruff format --check . && uv run mypy && uv run pytest -q
(cd ui && npm run lint && npm run typecheck && npm test && npm run build)
(cd ui && npx playwright install chromium && npm run e2e -- --project=chromium)
(cd ui && npm run e2e:real)
```

Tests marked `postgres` need `TEST_SINGLETREE_POSTGRES_URL`; tests marked `docker` and the last line
need the sandbox image. The third line runs the interface against a mock server: every flow, pages
that fail, a slow network, and the main screens against the accessibility rules that axe can check.
The last one runs it against real servers with the scripted model, and signs in there through a
stand-in identity provider. `ui/README.md` has the other browsers (Firefox, WebKit, a tablet, a
phone) and the compared screenshots with how to record them again. Not tested: real phones, Safari
itself, and screen readers.

On GitHub:

- `ci.yml` runs on every push to `main` and on pull requests, unless only Markdown changed: the
  Python suite; the PostgreSQL and Docker tests, and the server's image started under the compose
  file with a smoke check; the UI's checks; the browser suites and the compared screenshots.
- `audit.yml` looks for known vulnerabilities in the dependencies and for secrets in the history.
- `browsers.yml` runs the interface in every browser, once a week and by hand.
- `release.yml` publishes the images for a version tag. It has run for versions 0.1.0, 0.2.0, 0.2.1 and 0.2.2.

## License

MITNC-1.1, in [`LICENSE`](LICENSE). It is a source-available license, not an OSI open-source one.
