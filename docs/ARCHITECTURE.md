# Singletree architecture

Singletree is an agent harness server: the loop, tools, context management, sandbox, sessions
and streaming around a language model. It is built for small open models served locally
(llama.cpp first, any OpenAI-compatible server second) and for many users on one deployment.

Design commitments, each one backed by published evidence (see `docs/RESEARCH.md`):

1. **The log is the truth.** A session is an append-only event log outside the worker and the
   sandbox. Workers are stateless: any worker can resume any session from its log.
2. **The model cannot name what does not exist.** Tool calls are repaired, validated and, where
   the server supports it, constrained while decoding to values the environment has shown.
3. **Every behaviour is a switch.** All harness features are typed fields of `Features`, so the
   built-in bench can measure them per model and write a profile.
4. **Local inference is a scarce, shared resource.** Model calls go through a scheduler that
   knows the server's slots and real context window and is fair across tenants.
5. **Small prompt, few tools.** Six tools and a base prompt under 300 tokens (203 with the
   Qwen3.5 tokenizer). With the six tool descriptions the system prompt of the `json` protocol
   is about 1,100 tokens.

## Processes and data flow

```
browser ── REST + SSE ──> api ──┐                       ┌──> model server (llama.cpp ...)
                                ├── store (log, queue) ─┤
                 worker(s) ─────┘        bus            └──> sandbox (one per session)
```

- `api` is stateless HTTP. It appends external input (user messages, approvals, cancels) to the
  log with `wake=True` and serves streams by reading the log and following the bus.
- `worker` claims sessions that have unprocessed input, drives them with the engine, heartbeats
  the lease and releases it. A crashed worker's lease expires and another worker resumes.
- `role = "all"` runs both in one process. SQLite and memory stores are single-process, so a
  configuration with one of them and another role is refused when it is loaded; PostgreSQL
  allows any number of api and worker processes.

## The session log

`events.py` is the schema. Rules:

- `seq` is 1-based and gapless per session. `session.created` is always seq 1.
- Workers append with `expected_seq` (their view of the head) and `writer` (their id). A
  `SeqConflict` means external input arrived: reload, fold, decide again. A `LeaseLost` means
  stop at once.
- **Record before acting.** `model.requested` is appended before the model call, `tool.started`
  before a tool runs. Resume never repeats an effect whose result is in the log.
- Live output (`Delta`) goes only to the bus. A reader that missed deltas still gets the final
  event. When a model call ends the engine publishes `Delta(kind="status", text="done")`.

## The engine (`state.py`, `engine/`)

`fold(events) -> SessionState` is pure. `decide(state) -> Effect` is pure. The driver performs
one effect, appends its events, applies them to the state and loops. Tests drive the engine with
`testing.ScriptedStepRunner`, a fake sandbox and `MemoryStore`.

`fold` makes one pass over the events. Each event costs the same small amount of work whatever
the log held before it: the fold fills mutable builders and freezes them into the state once,
at the end. `advance(state, events)` does the same from an existing state; the driver uses it
for the events it reads and for the ones it appends. A drive reads the log it starts from 500
events at a time and folds each page as it arrives, so it never holds the log whole.

Work that grows with a log or a transcript and cannot be done in pages runs on a worker thread
(`offloop.off_loop`): rendering the request for a transcript of more than 256 entries, folding
a log that a fork or an import copies, and writing such a log out for the store. At 20,000
events no request and no engine step keeps the event loop for more than a few tens of
milliseconds, apart from a full garbage collection, which can take about 100 ms then.

State holds: the session config, the model-visible transcript (`TranscriptItem`s), undelivered
user messages, the open run (id, step count, usage, start time, checks, pending tool calls with
their decision and progress, guard counters), the reference table, session-scoped approval
grants, `cancel_requested`, and the last snapshot id.

Decision order, first match wins:

1. **No open run.** Undelivered messages exist: append `run.started` and one
   `message.delivered` per queued message. Otherwise the outcome is `idle`.
2. **Cancel requested.** Close an open model call with `model.failed` and every pending tool
   call with `tool.completed(ok=false, error.kind="cancelled")`, then
   `run.completed(status="cancelled")`.
3. **Budget used up** (steps, tokens, seconds from `Budgets`):
   `run.completed(status="budget_exhausted")`. A usable final answer that arrived on the last
   allowed step is not cut off: rule 5 decides it first.
4. **A tool call is pending** (handled one at a time, in the model's order):
   - `invalid` is set: `tool.completed(ok=false, error=invalid)`.
   - decision `deny`: `tool.completed(ok=false, error.kind="denied")`.
   - decision `ask`, not yet resolved: append `approval.requested` for every unresolved `ask`
     call, then return `waiting`. `approval.resolved(deny)` closes the call as denied;
     `allow` makes it runnable; scope `session` also grants later calls of that tool.
   - runnable: `tool.started`, run the tool, `tool.completed`. If the tool is mutating and
     `features.snapshots` is on, take a snapshot and append `workspace.snapshotted`. When the
     snapshot cannot be taken (the workspace is over `snapshot_max_mb`, or the sandbox fails)
     the event is still appended, with `snapshot_id` null and `reason` `too_large` or `failed`:
     the files at that point were not recorded, so nothing can restore them later.
   - **Crash rule:** a call with `tool.started` and no `tool.completed` on resume is re-run with
     `attempt + 1` if the tool is idempotent (every tool but `edit_file` and `run`) and this is
     not yet its third attempt, else closed with `error.kind="interrupted"` and the
     message "The harness restarted while this ran. Its effect is unknown; inspect the workspace
     before retrying."
5. **The last model step asked for nothing** (no calls):
   - text is empty or `parse_error` is set: `guard.intervened(kind="empty_output")` and call the
     model again; after 3 in a row `run.completed(status="failed", error.kind="unusable_output")`.
   - the run has checks and `features.verify_completion`: run each check in the sandbox
     (`check.completed`). All pass: `run.completed(status="completed", verified=true)`. Any fail
     and fewer than `max_check_rounds` rounds so far: `guard.intervened(kind="check_failed")`
     whose note quotes each failed check's command and output, then call the model again. Otherwise
     `run.completed(status="completed", verified=false)`.
   - no checks: `run.completed(status="completed", verified=null)`.
6. **Otherwise call the model**, after these pre-steps in order:
   - first step of a session's first run and `features.env_brief`: run `list_files` as a harness
     call (`tool.requested(origin="harness")` ... `tool.completed`) so the model starts with the
     workspace layout and the reference table starts with its files.
   - deliver queued `next_step` and `interrupt` messages (`message.delivered`).
   - stall guard (below).
   - `prepared = steps.prepare(...)`; if `prepared.est_prompt_tokens` exceeds 75% of the context
     budget, compact (below) and prepare again.
   - append `model.requested`, take a scheduler lease, `steps.execute(...)`, append
     `model.completed` plus one `tool.requested` per proposed call with the permission decision.
   - a model fault raises: append `model.failed`. Retryable faults are retried up to 3 times with
     backoff; then `run.completed(status="failed")`. Model faults are `ModelError` and
     `QueueFull`, which is retryable. Any other exception is a bug in the harness: it is not
     recorded as a fault, it ends the drive (see the worker's poison rule).

**External input while working.** The driver subscribes to the bus. On `Appended` beyond its head
it reloads. The bus may lose items, so while a model call, a tool or a check is in flight the
driver also re-reads the log every 2 seconds, and logs a warning when its subscription ends.
`cancel.requested` cancels the in-flight model call or tool and takes rule 2. A queued
`interrupt` message cancels an in-flight model call (`model.failed(error.kind="interrupted")`,
not counted as a failure) and is delivered before the next call. `after_turn` messages wait for
`run.completed` and start the next run.

**Permissions.** `auto`: every call is allowed (the sandbox is the boundary). `ask`: mutating
tools need approval unless granted for the session. `readonly`: mutating tools are denied.
`write_file` and `edit_file` calls on a path under `.singletree/` are always denied; the command
of a `run` call is not inspected.

**Stall guard** (`features.stall_guard`). A step's signature is its tool name plus canonical
arguments plus a hash of the result. Trigger on: the same signature 3 times in a row; an A-B-A-B
pattern over the last 6 steps; 4 failed tool calls in a row. First and second trigger append
`guard.intervened(kind="stall")` with a note that names the repeated action and asks for a
different approach. A third trigger ends the run with `status="stalled"`.

**Invalid-call guard.** 3 consecutive model steps whose calls were all invalid append
`guard.intervened(kind="repair_limit")`; 6 end the run with `status="failed"`.

**Context budget.** The budget is `capabilities.context_window - endpoint.max_output_tokens - 64`.
The engine keeps `chars_per_token`, starting at 3.5 and corrected from each call's real
`usage.prompt_tokens`. Unless `features.compaction` is `off`, compaction starts when the estimate
passes 75% of the budget and aims for under 50%, so it is rare and the prefix cache survives
between compactions:

1. `elide`: replace the outputs of the oldest tool calls with a one-line stub, keeping the 4 most
   recent outputs. Appends `context.compacted(strategy="elide")`.
2. `summarize` (only with `elide_then_summarize`, and only if eliding was not enough): one model
   call that summarises the oldest assistant steps and tool outcomes into a `Summary` item.
3. Still over the whole budget (four full-size outputs do not fit an 8K window): `elide` again,
   keeping the 3 most recent outputs, then 2, then 1.
4. Still over: `run.completed(status="failed", error.kind="context_overflow")`.

User messages are never elided or summarised: constraints the user stated survive compaction.

## The step runner (`actions/`, `model/`)

`prepare` builds the request; `execute` calls the model and returns a `Step` whose calls are
already repaired and validated. The engine never sees raw model output.

- **Protocols.** `native`: OpenAI `tools` / `tool_calls`. `json`: the model answers with one JSON
  object, `{"thought": "...", "tool": "<name>", "args": {...}}` or
  `{"thought": "...", "final": "..."}`, described by a JSON Schema that is a `oneOf` over the
  tools plus the final answer. With `capabilities.json_schema` the schema is sent as
  `response_format` so the server enforces it (`enforced=true`); without it the shape is only
  requested in the prompt. `thought` comes first so the model reasons before it commits, and
  the schema caps it at 600 characters so a model that cannot stop thinking still acts.
  `auto` picks `json` when the server enforces schemas, else `native`. One call per step in
  `json`.
- **History rendering.** `native` uses assistant `tool_calls` and `tool` messages. `json` renders
  earlier steps as assistant JSON and tool outcomes as user messages starting `Tool result`.
  Harness notes are user messages starting `[harness]`.
- **Stable bytes.** Tool-call arguments are written with sorted keys in both protocols (the
  JSON action keeps `thought`, `tool`, `args` in that order). A store may return them in
  another key order (PostgreSQL JSONB does), and the rendered history must not change with it:
  the prefix cache and `messages_digest` depend on the bytes.
- **Recovery and repair** (`features.repair`), applied in order, each fix recorded in
  `ProposedCall.repairs`:
  1. tool calls written as text (`<tool_call>{...}</tool_call>`, `<function=name>{...}</function>`,
     a fenced JSON object with `name`/`arguments`) are parsed into calls;
  2. JSON fix-ups: code fences, trailing commas, single quotes, unescaped newlines, cut-off
     closing brackets;
  3. tool name: exact, then case-insensitive, then edit distance 1-2 when unambiguous;
  4. arguments against the tool's schema: string to number/boolean, scalar to one-item array,
     unknown keys dropped, defaults filled, a number outside its bounds replaced by the
     parameter's declared default; anything left is `invalid` with
     `kind="invalid_arguments"` and a message that names the field and what was expected.
- **Grounding** (`features.grounding`). `ToolSpec.ref_params` names parameters that must name
  something that exists, e.g. `read_file.path` must be a `file`. The reference table holds what
  tool results have shown (`tool.completed.refs`); it is a memory of the environment, not the
  environment, so a file made by a shell command or lying below the listing depth is missing
  from it.
  - `constrain`: in an enforced `json` request, each such parameter's schema gets an `enum` of the
    live values when there are between 1 and 150 of them. `PreparedStep.grounded_params` counts
    them. Outside those bounds, and in `native`, it behaves as `validate`.
  - `validate`: after parsing, each such value is checked in this order. In the reference
    table: accepted. Else the step runner asks the environment through the `exists(kind, value)`
    check the engine passes to `execute`, which answers for `file` and `dir` with
    `sandbox.stat` (false on a sandbox error and for every other kind): if it exists it is
    accepted as written, with no repair note. Else, with `features.repair`, exactly one known
    value within edit distance 2 replaces it (recorded as a repair). Else the call is `invalid`
    with `kind="unknown_reference"` and up to 5 nearest known values in the message. `prepare`
    stays pure: only `execute` asks.
- **Digests.** `system_digest`, `tools_digest` and `messages_digest` are SHA-256 over canonical
  JSON. Replay compares them to find where a changed harness first diverges.
- **Model client.** `OpenAICompatClient` streams `/chat/completions` and probes each endpoint
  once. It relies on these facts about llama.cpp: `/props` gives the context size
  (`default_generation_settings.n_ctx`) and the slot count (`total_slots`); a `response_format`
  of type `json_schema` makes the server enforce the schema, and cannot be combined with
  `tools`, so a `json` request sends none; `id_slot` pins a request to a slot and
  `cache_prompt` reuses that slot's prompt cache; `timings.cache_n` and `timings.prompt_n`
  count the prompt tokens taken from the cache and processed anew, which is where
  `Usage.cached_tokens` comes from. An endpoint configured as `llamacpp` whose `/props` cannot
  be read is a retryable fault. With `backend = "auto"` such a server is treated as a generic
  OpenAI-compatible one, with a logged warning.
- **Scripted backend.** `backend="scripted"` is a deterministic fake model for demos, end-to-end
  tests and load tests: it follows directives in the last user message (`!tool <name> <json>`,
  `!say <text>`), otherwise streams a short canned answer, at a rate given in the model id
  (`scripted:200tps`).

## Tools and sandbox (`tools/`, `sandbox/`)

Six tools, in this fixed order:

| name | arguments | notes |
|---|---|---|
| `list_files` | `path="."`, `depth=2` | tree listing; returns `file` and `dir` refs |
| `read_file` | `path`, `start_line=1`, `max_lines=200` | numbered lines; `path` is a `file` ref |
| `search` | `pattern`, `path="."`, `glob=null`, `max_results=50` | regex search; returns `file` refs |
| `write_file` | `path`, `content` | mutating; creates parents; returns a `file` ref |
| `edit_file` | `path`, `old_text`, `new_text`, `replace_all=false` | mutating, not idempotent (a second run could apply the edit twice); exact match; says how many matches it found when it is not exactly one; `path` is a `file` ref |
| `run` | `command`, `timeout_s=null` | mutating, not idempotent; shell in the sandbox; the timeout is `budgets.tool_timeout_s` unless `timeout_s` is shorter |

Outputs longer than `budgets.max_tool_output_chars` keep their head and tail; the full text goes
to `.singletree/outputs/<call_id>.txt` in the workspace and the result says so.

Sandbox drivers implement `SandboxProvider`:

- `docker` (default): one container per session, started on first use and stopped when idle.
  `--network none` unless configured, `--cap-drop ALL`, `--security-opt no-new-privileges`,
  `--read-only` root with a tmpfs `/tmp`, memory, CPU and pid limits, the harness's own uid, and
  only the session workspace mounted at `/workspace`. File operations run inside the container,
  so a symlink planted by a command cannot reach a host path.
- `unsafe-process`: commands run as the server's user in the workspace directory with a timeout.
  For development and tests only; its name is the warning.
- `selftest()` runs a command through the driver at startup. If the driver cannot isolate, the
  server does not start. There is no fallback to unsandboxed execution.

Snapshots are content-addressed: each snapshot is a manifest (path to blob hash, mode, or symlink
target) plus blobs under `<root>/.snapshots/<session>/`. Unchanged files are not re-hashed
(same size, mtime and ctime). Symlinks are recorded, never followed. `clone` materialises a
snapshot into a new session's workspace, which is how fork restores files.

## Scheduling (`scheduler/`)

`SlotScheduler.lease(endpoint, session_id, tenant_id)`:

- each endpoint has `slots` (configured, else asked from the server, else 4);
- waiters queue per tenant; when a slot frees, the tenant with the fewest running calls goes
  next (ties: the one served longest ago), then its oldest waiter;
- the waiter gets the free slot that last served its session if there is one (prefix-cache
  affinity), else the free slot whose last session was used longest ago;
- more than `max_queue` waiters on an endpoint raises `QueueFull` with a retry hint. The engine
  records it as a retryable model fault and calls the model again after its backoff.

`Worker.run(stop)`: claim up to its free capacity, drive each session in a task, heartbeat every
`lease_s / 3`, release with the driver's `seen_seq`. On `stop`: claim nothing new, give running
drives a grace period, then cancel them and release with `seen_seq=0` so another worker resumes.
A drive that raises is logged and its session queued again. Five failed drives of one session in
a row park it as waiting at its head, so it runs again only when new input arrives.

`claim` is where a tenant is held to `limits.max_active_sessions_per_tenant`. Whatever woke a
session (a message, an approval, a cancel, a fork), a worker gets its lease only while the
tenant has fewer leased, unexpired sessions than that. A session over the cap stays `queued`
until one of the tenant's other sessions is released, and sessions of other tenants are claimed
past it. The stores are opened with the cap. In PostgreSQL a claim takes an advisory lock for
its transaction, so claims of different workers run one after the other and the cap is exact;
appends, heartbeats and releases do not take that lock. A lease that ran out does not count, so
a worker that was cut off for longer than `lease_s` and then extends its lease again can put a
tenant over the cap until that drive ends. `POST /messages` still answers 429 early when the
tenant is at its cap.

## Server (`server/`)

Base path `/v1`. Auth is `Authorization: Bearer <key>`; a key maps to one tenant and every query
is scoped to it. `auth = "none"` serves a single built-in tenant for local use.

| method and path | body / query | result |
|---|---|---|
| `GET /v1/meta` | | version, models (name, model id, backend, context window, slots), auth mode, default `SessionConfig`, limits |
| `POST /v1/sessions` | `{title?, config?}` (partial `SessionConfig`) | 201 `SessionRecord` |
| `GET /v1/sessions` | `limit`, `before` | `{sessions, next_before}` |
| `GET /v1/sessions/{id}` | | `SessionRecord` |
| `PATCH /v1/sessions/{id}` | `{title}` | `SessionRecord` |
| `DELETE /v1/sessions/{id}` | | 204; destroys the sandbox |
| `POST /v1/sessions/{id}/messages` | `{text, message_id?, delivery?, checks?}` | 202 `{message_id, seq}`; `message_id` is the idempotency key |
| `GET /v1/sessions/{id}/events` | `after=0`, `limit=500` | `{events, head_seq}` |
| `GET /v1/sessions/{id}/stream` | `after` or `Last-Event-ID` | SSE, see below |
| `POST /v1/sessions/{id}/approvals` | `{call_id, decision, scope?, note?}` | 202 |
| `POST /v1/sessions/{id}/cancel` | | 202 |
| `POST /v1/sessions/{id}/fork` | `{at_seq}` | 201 `SessionRecord` of the new session |
| `GET /v1/sessions/{id}/files` | `snapshot?` | `{entries: DirEntry[]}` |
| `GET /v1/sessions/{id}/files/content` | `path`, `snapshot?` | file bytes |
| `GET /v1/sessions/{id}/diff` | `from?`, `to` | `{changes: FileChange[]}` |
| `GET /v1/sessions/{id}/export` | | the log as JSON lines |
| `POST /v1/sessions/import` | JSON lines | 201 `SessionRecord` |
| `GET /healthz`, `/readyz`, `/metrics` | | liveness, readiness, Prometheus text; no key |
| `GET /` | | the bundled UI, or a JSON pointer to the API when no UI is built; no key |
| `GET /docs`, `/redoc`, `/openapi.json` | | the API reference FastAPI generates; no key |

SSE frames: durable events are `id: <seq>` / `event: event` / `data: <Event JSON>`; live output is
`event: delta` / `data: <Delta JSON>` with no id; a `: ping` comment every 15 seconds. On connect
the server replays the log after the cursor, then sends the in-flight deltas, then follows the
bus. Reconnecting with `Last-Event-ID` never loses or repeats a durable event.

Errors are `{"error": {"kind", "message"}}`. 401 without a valid key, 404 for a session of
another tenant, 409 for an approval that is not pending, 413 for an oversized message, 422 for
a request that does not validate, 429 with `Retry-After` when a tenant has too many active
sessions or the request rate is exceeded, and 503 with kind `overloaded` and `Retry-After` when
the store cannot serve the request in time (an event stream then ends with an SSE `retry:`
field and the client resumes from its last event id). A full inference queue is not an API error: the message is accepted and the engine retries
the call.

No request reads a log in one piece. Routes read 500 events at a time, and from the end of the
log where the answer is there: an approval and a cancel read back to the `run.started` of the
open run, and a snapshot id is looked for newest first. A cancel with no run open reads the
whole log, to find a message that no run has picked up.

A session's log is bounded. Once it holds `limits.max_session_events` events (20,000 unless
configured) `POST /messages` answers 409 with kind `session_full`, in every delivery mode: start
a new session. The run in progress may finish, so approvals and cancel still work; the run's own
budgets bound what it adds. Import refuses a log with more events than that with 413 and kind
`too_many_events`, before it parses any of them. A fork is never longer than its parent.

Fork copies the parent's events up to `at_seq` into a new session, appends `cancel.requested` if
that leaves a run open, and clones the workspace from the newest `workspace.snapshotted` in
those events, provided no mutating tool call has `tool.started` after it. If one has, the fork
goes on only when the last such call has completed and the event right after `at_seq` is its
`workspace.snapshotted`: it then copies that event too, clones from it, and reports its seq as
`forked_at_seq`. Otherwise (the call was still running, `features.snapshots` is off, or the
engine stopped before recording), and wherever the record it would use holds no snapshot (the
workspace was over the size limit, or recording failed), the fork is refused with 409 and kind
`workspace_not_recorded`, so a fork never starts from files older than the point it claims.
A fork that had to append `cancel.requested` is woken, so that the engine closes the run; it
waits its turn under the tenant's cap like any other session.

Import never starts work. The session is created with the imported events, plus
`cancel.requested` if they stop inside a run, and no worker is woken, whatever the log holds:
a message that no run picked up stays undelivered and its completion checks do not run. The
next message the owner posts wakes the session, and the engine goes on from the log as it is.

A session's `status` says where it stands in the work queue, not what its log would suggest:
`running` (a worker holds its lease), `queued` (woken, waiting for a worker or for its tenant
to get under its cap), `waiting` (stopped at an approval) or `idle` (nothing will happen until
new input arrives). An imported session is `idle` until its owner posts a message. A cancel
with no run open is recorded when a message is still undelivered, and wakes nobody: a cancel
never starts work.

## Replay and bench (`replay/`, `bench/`)

- `singletree export SESSION_ID` writes a session's log to stdout as JSON lines.
  `singletree replay FILE.jsonl` re-runs the engine on such a file against the recorded model
  steps and tool results, with no model and no sandbox. It prints that the engine reproduced
  every event, or the first event that differs and how: the request digests that changed, the
  event type the engine produced instead, the fields that differ, or that the engine had
  nothing more to do. It exits with 0 when the replay is identical, 1 when it diverged and 2
  when the file is not a session log. A recorded session is a zero-token regression test.
- `singletree bench run --config FILE` runs a task suite (each task: a prompt, workspace files,
  and a grader command) against a model with several repeats.
  `singletree bench ablate --config FILE` runs paired configurations that differ in one
  `Features` field, reports the paired difference with a bootstrap confidence interval over
  tasks, and writes `profiles/<model>.toml` with the fields that helped. When `profiles_dir`
  is set, the server applies the profile of a session's model at creation: fields the request
  sets win, then the profile, then the defaults.
  `singletree bench load --url URL --users N ...` holds that many virtual users on a running
  server whose model is the scripted backend, and reports throughput and latency per level.

## Engineering rules

- Python 3.12+, `from __future__ import annotations`, full type hints. `uv run ruff check .`,
  `uv run ruff format --check .` and `uv run mypy` must be clean. No `Any`, and no
  `# type: ignore` without the reason on the same line.
- No dead code, no speculative options, no TODOs, no commented-out code, no grab-bag `utils`.
  A module has one job. Docstrings state the contract and the reason, not what the code says.
- Never block the event loop: file and process work goes through `asyncio` subprocesses or
  `asyncio.to_thread`. Every external wait has a timeout. Cleanup lives in `finally`.
- Errors: raise the typed errors in `protocols.py`. Never swallow an exception silently. A
  failure the model can act on is a result (`ToolOutput(ok=False)`), not an exception.
- Logging: `logging.getLogger(__name__)`, fields in `extra`, no `print`, never a secret.
- Tests: pytest, deterministic (inject the clock and ids), no network, no sleeps over 50 ms.
  Every behaviour stated in this document has a test. Property tests where there is an invariant.
- Security: validate external input at the boundary with pydantic, refuse path escapes, never
  build a shell command from untrusted text outside the sandbox.
