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
costs nothing.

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

**Every behaviour is a switch, and the bench measures it.** `singletree bench ablate` runs a
30-task suite with strict hidden graders under paired configurations and writes a profile of
the switches that help a given model. With `profiles_dir` set, the server applies that
profile to new sessions.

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
configuration adds names. For anything else use the default, `auth = "api_key"`, and create
keys:

```sh
uv run singletree tenants create me
uv run singletree keys create --tenant <tenant id>
```

`deploy/docker-compose.yml` runs Singletree with PostgreSQL and a llama.cpp server; its header
lists the steps. `deploy/singletree.example.toml` documents every option.

## The interface

The server serves the interface at its own address: the sessions on the left, the conversation
beside them, a light and a dark theme, and a layout for phones. The work behind an answer is one
line that unfolds into its steps; while a run is in progress a status line says what the agent is
doing, or that its model call waits for a slot. A message can be sent during a run, with a choice
of when it is delivered, and a call that needs approval waits in a card above the message box. The
files panel shows the changes, the diffs and all files, as they are now or as they were after any
recorded step. A new session can be forked from a step or from the end of an answer, and "Edit
message" sends an edited message again in a new session; both start with the files as they were.

## How it is built

```
browser ── REST + SSE ──> api ──┐                       ┌──> model server (llama.cpp)
                                ├── store (log, queue) ─┤
                 worker(s) ─────┘        bus            └──> sandbox (one per session)
```

The engine is two pure functions over the log, `fold` (events to state) and `decide` (state to
the next effect), and a driver that performs one effect and records it. `docs/ARCHITECTURE.md`
is the full specification. `docs/SECURITY.md` says what the sandbox protects and what it does
not.

| Path | What is there |
|---|---|
| `src/singletree/engine`, `state.py` | the loop: decisions, guards, context budget |
| `src/singletree/actions`, `model` | prompts, the JSON action, repair, grounding, model clients |
| `src/singletree/tools`, `sandbox` | six tools, the Docker driver, snapshots |
| `src/singletree/store`, `bus` | SQLite and PostgreSQL logs, live fan-out |
| `src/singletree/scheduler` | slot scheduling and the worker loop |
| `src/singletree/server` | HTTP API and event stream |
| `src/singletree/replay`, `bench` | replay, the task suite runner, statistics, load generator |
| `ui/` | the web UI (React, TypeScript) |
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
  leaves them out of the comparison, and a new run is under way.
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

## What it does not do yet

- No MCP client, no sub-agents, no web tools, no memory across sessions.
- Only llama.cpp has been run against. Other OpenAI-compatible servers (Ollama, vLLM) use the
  same client but are untested.
- The sandbox is a container on a shared kernel. There is no microVM or gVisor driver, no disk
  quota, and no egress proxy: the choice is no network or bridge network.
- Authentication is API keys. No single sign-on, no roles inside a tenant.
- A very small model still goes in circles, and advice rarely stops it: of 35 notes telling the
  0.8B model it was repeating itself, 10 were followed by a different call. The second note now
  takes the tools away and asks for the final answer. In a small test (14 runs with the switch
  on, 14 with it off) 8 of the 9 runs that got that far answered, where all 5 ended as stalled
  without it. This ends the loop; it does not do work the model left undone, and it has not been
  measured on the graded tasks yet.

## Development

Everything is checked with:

```sh
uv run ruff check . && uv run ruff format --check . && uv run mypy && uv run pytest -q
(cd ui && npm run lint && npm run typecheck && npm test && npm run build)
```

Tests marked `postgres` need `TEST_SINGLETREE_POSTGRES_URL`; tests marked `docker` need the
sandbox image.

## License

MITNC-1.1, in [`LICENSE`](LICENSE). It is a source-available license, not an OSI open-source one.
