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
5. **Small prompt, few tools.** Six tools and a base prompt under 300 tokens (about 205 with the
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
- An event of a sub-agent's work (a model call, a tool call, an approval that is asked for, a
  snapshot, a compaction, a harness note) has `delegation`, the id of the `delegate` call it
  belongs to. Every other event is written without the field (see "Sub-agents").
- A session's config is stored as JSON with every switch written out (`mcp` only when it names
  servers). Stored JSON (a `session.created` event, the sessions table's `config`, an export)
  that has no value for `repeat_guard`, `stall_hint`, `full_listing`, `named_files` or
  `match_context` was written before that switch existed, and reads it as off
  (`Features._as_recorded`): the session
  goes on, and replays, as it was recorded. A config built in code or from a request's parsed
  body gets the defaults, which are on.
- Live output (`Delta`) goes only to the bus. A reader that missed deltas still gets the final
  event. When a model call ends the engine publishes `Delta(kind="status", text="done")`.
- A model call that has to wait for an inference slot publishes
  `Delta(kind="status", text="queued", ahead=N)` when it joins the queue and
  `Delta(kind="status", text="started")` when it gets its slot. `ahead` is the number of calls
  that were already waiting for the endpoint; the queue is fair across tenants, so it is not a
  place in a line, and it is not updated. A call that finds a slot free publishes neither. The
  bus keeps the `queued` status of a call for as long as it waits, so a reader that opens the
  stream later is sent it with the in-flight output; a reader that is sent no status for an
  open model call can take it that the call has its slot.
- A model call that is held back because the model server failed the one before it publishes
  `Delta(kind="status", text="retrying")` when the pause begins and `text="started"` when it is
  over (`done` if the run was cancelled meanwhile). It has the `call_id` that the call's
  `model.requested` then gets (another, if a message arrives during the pause), and the bus
  keeps it for a late reader like `queued`. The log says the same: an open run whose last event
  is a `model.failed` with `error.retryable` set is waiting for the model server.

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
grants, `cancel_requested`, the last snapshot id, and the tools last offered beyond the built-in
ones (`tools.offered`).

Decision order, first match wins:

1. **No open run.** Undelivered messages exist: append `run.started` and one
   `message.delivered` per queued message. Otherwise the outcome is `idle`.

   While a delegation is open, only rule 2 and the run's budgets of rule 3 are applied to the
   run. The rest is applied to the sub-agent's conversation (see "Sub-agents").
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
   - runnable: `tool.started`, run the tool, `tool.completed`. If the tool is a mutating
     built-in one and `features.snapshots` is on, take a snapshot and append `workspace.snapshotted`. When the
     snapshot cannot be taken (the workspace is over `snapshot_max_mb`, or the sandbox fails)
     the event is still appended, with `snapshot_id` null and `reason` `too_large` or `failed`:
     the files at that point were not recorded, so nothing can restore them later.
     The event's `refs` name the files the call made or changed that no tool result had
     named (at most 50, and none under `.singletree/`), such as the file a shell command wrote.
     They join the reference table, so that a later step can name them where reference arguments
     are limited to the known files.
   - **Crash rule:** a call with `tool.started` and no `tool.completed` on resume is re-run with
     `attempt + 1` if the tool is idempotent (every tool but `edit_file` and `run`) and this is
     not yet its third attempt, else closed with `error.kind="interrupted"` and the
     message "The harness restarted while this ran. Its effect is unknown; inspect the workspace
     before retrying."
5. **The last model step asked for nothing** (no calls):
   - text is empty or `parse_error` is set: `guard.intervened(kind="empty_output")` and call the
     model again; after 3 in a row `run.completed(status="failed", error.kind="unusable_output")`.
   - the user's messages in this run name files and `features.named_files` is on (the default),
     once per run, before the checks and only while the run has budget left (a note would
     otherwise end it at the next step): a name is a backticked path inside the workspace that
     ends in a common file extension (`answer.txt`, not `cache.get` or `v1.2`) or follows a verb
     that makes a file ("write `SHA256SUMS`"), at most 5 (`filenames.py`). Those the reference
     table does not hold as a file or directory are looked up in the sandbox (`stat`, and a
     `walk` for up to 2 files of the same name elsewhere) and recorded as `files.probed`
     (`names`, `missing`, `found`), which a replay reads instead of a workspace. A path the
     sandbox will not inspect, or a sandbox that cannot be reached, counts as there. When one is
     missing: `guard.intervened(kind="missing_file")` with a line
     per file ("The request names `answer.txt`, and no file exists at that path in the
     workspace. If the request asks for that file, create it now.", and where a file of that
     name is), then call the model again. It is given once: the next answer goes on below
     whether the file is there or not. A sub-agent's answer is not held: its task is no user's
     message.
   - the run has checks and `features.verify_completion`: run each check in the sandbox
     (`check.completed`). All pass: `run.completed(status="completed", verified=true)`. Any fail
     and fewer than `max_check_rounds` rounds so far: `guard.intervened(kind="check_failed")`
     whose note quotes each failed check's command and output, then call the model again. Otherwise
     `run.completed(status="completed", verified=false)`.
   - no checks: `run.completed(status="completed", verified=null)`.
6. **Otherwise call the model**, after these pre-steps in order:
   - before the first model call of a session with `features.memory`: record the notes of
     earlier sessions as `memory.shown`, when there are any (see "Memory").
   - first step of a session's first run and `features.env_brief`: run `list_files` as a harness
     call (`tool.requested(origin="harness")` ... `tool.completed`) so the model starts with the
     workspace layout and the reference table starts with its files. It is the same tool, so
     `features.full_listing` shapes this listing as it does the model's.
   - deliver queued `next_step` and `interrupt` messages (`message.delivered`).
   - stall guard (below).
   - `prepared = steps.prepare(...)`; if `prepared.est_prompt_tokens` exceeds 75% of the context
     budget, compact (below) and prepare again.
   - append `model.requested`, take a scheduler lease, `steps.execute(...)`, append
     `model.completed` plus one `tool.requested` per proposed call with the permission decision.
   - a model fault raises: append `model.failed`. After a retryable fault the model is called
     again (below); after any other, `run.completed(status="failed")`. Model faults are
     `ModelError` and `QueueFull`, which is retryable. Any other exception is a bug in the
     harness: it is not recorded as a fault, it ends the drive (see the worker's poison rule).

**When the model server is away.** After a retryable fault the next call waits 0.5, 1, 2, 4, 8
and then 10 seconds, counted from the fault. The endpoint is given up when its faults in a row
have lasted for its `retry_window_s` (default 60, longer than a restart takes) and at least 3
retries were made, or as soon as the next pause would outlast the run's time budget. A cancel
ends a pause at once.

A server that hangs takes the call and never answers, so each call lasts until its time is up:
`first_token_timeout_s` where that is set, else `request_timeout_s` (600). A first call and three
retries of that length are more than a run's `max_seconds` (1800). So after a fault of kind
`timeout` one retry is enough. And where there is a fallback, the retry is left out when the
time left to the run is no more than two such calls, so that the fallback can still do the work.
With the defaults a hang from the start of a run is given up for the fallback after 600 seconds,
and without one the run fails with the timeout after 1200. With `first_token_timeout_s = 120`
both take 240. It is unset by default: a small machine reads a long prompt for minutes, longer
when all its slots do, and a limit below that would fail calls that were going to be answered.

Calls that wait for a slot of a hung server learn of it with the call that finds out: the
scheduler fails them with the same `timeout`, so their runs go by the same times as one that
got a slot at once. A server counts as hung (`ModelError.hung`) when a call ran out of time and
no call of this process was given any part of an answer since it began, this one included. A
long answer that is cut off, or one that times out while others are being answered, fails
nobody else.

When an endpoint is given up:

- With no `fallback` the run ends with `status="failed"` and the last fault as its error, whose
  message names the server: "The model server default is unreachable: ...".
- With one, the model is called at that endpoint, which has a retry window, and may have a
  fallback, of its own. The run stays there until it ends, so its prompt cache is of use. The
  next run starts at the session's own endpoint again; while the session's last answer is from
  a fallback, one fault there is enough to return to it. `load_config` refuses a fallback that
  is not configured and fallbacks that go in a circle.

`model.requested.endpoint` and `.model` say which endpoint a call went to, and so which one
answered. A call to a fallback that failed before it could be requested has the name in
`model.failed.endpoint`. The key is left out of every other `model.failed`: a build from before
it refuses a log that has it, and after a rollback only a session with such a call is out of
its reach. The fold keeps the run's endpoint and its faults from these events, so
a resume and a fork go on where the log stops. A log holds neither the window nor the fallback:
a replay reads both off what the run did next.

The scheduler sees a call to a fallback as any other call to that endpoint: it takes one of its
slots, waits in its queue and is fair to its other tenants. The request is made for the
fallback's context window (the transcript is compacted when it is smaller) and, with
`protocol = "auto"`, in the protocol it can enforce. The session keeps the `features` it was
created with, which came from the profile of its own endpoint's model. The fallback's own
profile is not applied. So a fallback should serve the same model, or one that works with the
same profile. `bench` ignores fallbacks: a result must be of the model that is measured.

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
pattern over the last 6 steps; 4 failed tool calls in a row; with `features.repeat_guard`, 6
calls in a row whose signatures each came earlier in the run (a cycle of reads of several files
passes the first three for ever). For that the fold hashes every call as it finishes and keeps
the run's signatures in `OpenRun.seen`; without the switch it hashes only the last 6. The
calls compared are those since the last stall note, so after a note each rule needs as many new
calls as the first time; `seen` holds the calls from before the note too. The first trigger
appends `guard.intervened(kind="stall")` with a note that names the repeated action and asks
for a different approach. With `features.stall_hint` the note ends instead with the tools the
model has not called in the run (`OpenRun.called`: any call it proposed, run or not), in the
order they are offered, leaving out those the session cannot use (mutating tools in a
`readonly` session, `delegate` in a sub-agent's conversation): "You have not used `write_file`,
`edit_file` or `run` in this run yet." When it has used them all, the note asks for a different
approach as before. The second trigger, with `features.final_on_stall`, appends a stall event
whose note says that the model is repeating itself, that no tools are available in its next
step, and that it must give its final answer now and say what is done and what is not. The
event's `detail` carries `"final_only": true`, and the next model step may use no tool. Where
the `json` schema is enforced, the schema keeps only the final-answer shape and the prompt stays
as it was, tool descriptions included: the request begins with the whole request of the step
before and ends with the note, so the server's prefix cache holds. The `final` text of this step,
and of no other, is also bounded there, to 1,000 characters (`maxLength`), since a model that has
been repeating itself tends to go on in it. An answer that fills the bound exactly is recorded
with `finish_reason: "length"`, as one cut at the output limit is. The grammar refuses a token
that would cross the bound, so it can also end an answer a few characters short of it: that one
is recorded as `stop` and cannot be told from one that ended on its own. The interface says under
every answer to this step that it was asked for, and that it was cut off only when the log does.
Where nothing enforces the shape, the tools leave the
request: `native` sends none, and a `json` prompt whose schema is only asked for lists none. That
step loses the cached prefix, and nothing bounds its answer. (`tool_choice: "none"` would keep
the tools in a `native` request, but llama.cpp then lets the text of a tool call through as
content.) In every case the step's `tools_digest` is that of no tools, and a call the model
still writes is `invalid`. The fold reads the mark from the event, so a call retried after a fault, a
resume by another worker and a replay all make the same request. A usable answer to that step
is concluded by rule 5 like any other: completion checks still run, and a failed check gives
the model its tools back. An empty or unreadable reply, or one with tool calls, ends the run
with `status="stalled"`; such calls are closed, not run. With `final_on_stall` off the second
trigger gets the same note as the first. Either way a further trigger in the same run ends it
with `status="stalled"`.

A user message delivered into the run (`next_step` or `interrupt`) is a new instruction, and the
guard starts afresh for it: no triggers are counted, and no earlier calls are compared or count
as seen. If the final answer was due, it no longer is, and the next step is offered the tools
again. The note that asked for the answer stays in the transcript, before the user's message.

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

### Sub-agents

With `features.subagents` the session is offered one more tool, `delegate {task}`, listed after
the six. A sub-agent is not a session of its own. It is a conversation inside the session's log,
driven by the same worker in the same sandbox and workspace, so resume, replay, the event
stream, export, deletion and the lease work for it as they are.

- **Start.** `tool.started` of a `delegate` call opens it. `fold` keeps the sub-agent's
  transcript, calls, model call and guard counters in the run (`Delegation`) until the call's
  `tool.completed`. It starts with the task as its user's message (a line that starts with
  `[harness]` quoted) and, with `features.env_brief`, with a workspace listing of its own.
  Nothing else of the session is in it, and nothing else that opens a session fires for it:
  it is not shown the notes of earlier sessions. A call with a blank task fails without
  starting anything.
- **The same rules.** `state.conversation` shows the delegation as a session, and `decide` runs
  its own rules on that: tool calls, approvals, repair, grounding, the stall and invalid-call
  guards, compaction, model faults. The permission mode, session-wide grants, the reference
  table and the run's clock are the session's. Completion checks are run on the agent's answer
  only.
- **One level.** A sub-agent's request has the same system text and the same tools as the
  agent's, so it begins with what the model server has cached. Where the `json` schema is
  enforced the schema leaves `delegate` out; where a call is made all the same, it is closed
  with a short failure. Tools of MCP servers are among them, called through the session's own
  connections; `tools.offered` is the session's and is never written for a delegation.
- **End.** A usable answer is the call's result, cut to `budgets.max_tool_output_chars` and
  saved in full like any tool's output. The delegation fails, with one sentence that says how,
  when the sub-agent reaches `budgets.max_subagent_steps` (15), stalls, gives no usable output,
  or its model call fails for good. The sentence ends with "Files it changed stay changed."
  when a call of it that can change files had started. The run goes on. An answer on the last
  allowed step counts.
- **Budgets and time.** A sub-agent's model steps and tokens count against the run's, and
  `run.completed.steps` includes them. A run that is out of budget, or cancelled, closes the
  sub-agent's open calls, then the delegation, then itself. `budgets.tool_timeout_s` bounds
  each call of a sub-agent and not the delegation as a whole: the step cap and the run's
  budgets bound that.
- **Messages.** `after_turn` and `next_step` wait as ever; a `next_step` message is delivered
  before the agent's next model call, so after the delegation. An `interrupt` ends the
  delegation where it would act on the agent, in place of the next model call, and is delivered
  to the agent: a tool call that is running or waits for approval finishes first.
- **A model server that is away** is retried from inside the delegation as from outside it, and
  the run keeps the fallback a sub-agent turned to. Once it is given up, the delegation fails
  and the run does not wait for the server a second time. A fault of the sub-agent's own
  request (its prompt does not fit) fails the delegation alone.
- **Forks** cannot start between a delegation's `tool.started` and its `tool.completed`
  (409 `inside_delegation`). The finished call is a point like any other.
- **Cost.** A delegation spares the agent's context the sub-agent's work, not the model
  server's: with one slot, the sub-agent's calls take over the slot's prompt cache, and the
  agent's next call is read again from the end of the system text on.

## The step runner (`actions/`, `model/`)

`prepare` builds the request; `execute` calls the model and returns a `Step` whose calls are
already repaired and validated. The engine never sees raw model output.

- **Protocols.** `native`: OpenAI `tools` / `tool_calls`. `json`: the model answers with one JSON
  object, `{"thought": "...", "tool": "<name>", "args": {...}}` or
  `{"thought": "...", "final": "..."}`, described by a JSON Schema that is a `oneOf` over the
  tools plus the final answer. With `capabilities.json_schema` the schema is sent as
  `response_format` so the server enforces it (`enforced=true`); without it the shape is only
  requested in the prompt. `thought` comes first so the model reasons before it commits, and
  the schema caps it at 600 characters so a model that cannot stop thinking still acts. The
  schema also lets `thought` close only after `.`, `!` or `?`, and hold a double quote only
  escaped (a `pattern` over the JSON text of the string, which carries the 600 as well, because
  llama.cpp ignores `maxLength` on a string that has a pattern). A small model writes a quote inside the thought
  as plain text whenever it names a string; under the schema that quote closed the thought in
  the middle of a sentence and the model had to pick a tool at once.
  `auto` picks `json` when the server enforces schemas, else `native`. One call per step in
  `json`.
- **History rendering.** `native` uses assistant `tool_calls` and `tool` messages. `json` renders
  earlier steps as assistant JSON and tool outcomes as user messages starting `Tool result`.
  Harness notes are user messages starting `[harness]`.
- **Only the harness writes `[harness]`.** The system prompt tells the model to obey the user
  and lines that start with that mark. So where a tool result, the text of a note (it can quote
  what a check printed), a summary or earlier text of the model has a line that starts with it,
  the line is rendered as `[quoted] [harness] ...`, in both protocols. Letter case, wide forms,
  colour codes and characters that do not show make no difference. The rest of the line and
  every other mention of the word stay as they are, and the log keeps the original. A numbered
  line of `read_file` and a search hit start with something else and need no mark. In the
  request for a summary, the further lines of each entry are set in, so that a line of an
  output cannot pass for an entry.
- **What the user says during a run.** User-role messages that follow each other are merged,
  because chat templates of small models break without that. In `json` a message delivered after
  a tool result is merged into that result, and in both protocols one delivered after a note is
  merged into the note. There it comes after the line `[harness] The user says:`, so a tool
  result cannot go on with words that pass for the user's: it cannot forge the line. The first
  message of a fork or of a run is introduced in the same way when the log ends in a tool
  result or a note. A message that opens a user-role message, or follows another one of the
  user's, stands as it was written.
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

  A reply that the output limit cut off is not completed, with one exception: a JSON action
  cut inside the text of its `final`, or right after it. What arrived of that text is the
  answer, without an escape or a character that stopped halfway. The step keeps
  `finish_reason="length"`, which is how a reader of the log knows that the answer was cut,
  and `raw` keeps the reply as it came. A tool call cut short is never run: it is a
  `parse_error` or an `invalid` call, as before.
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
  A parameter of kind `url`, a web address, is held as a security rule and not as a help to the
  model. It is checked with grounding `off` too, the value must be in the table in the compared
  spelling (`urls.normalize`), no near value replaces it, and the environment is not asked. The
  table takes addresses from tool results and, in a session with `features.web`, from the
  user's messages as they are delivered. Under `constrain` the schema has them as an `enum`
  like any reference.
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
  OpenAI-compatible one, with a logged warning. `check()` is for readiness: it asks the server
  each time, llama.cpp for `/props` and any other for `/models`, and takes every answer below
  500 for a sign of life. `open_models` wraps each client in a `MeteredClient`, which counts and
  times every completion, whoever asks for it.
- **Scripted backend.** `backend="scripted"` is a deterministic fake model for demos, end-to-end
  tests and load tests: it follows directives in the last user message (`!tool <name> <json>`,
  `!say <text>`), otherwise streams a short canned answer, at a rate given in the model id
  (`scripted:200tps`).

## Tools and sandbox (`tools/`, `sandbox/`)

Six tools, in this fixed order:

| name | arguments | notes |
|---|---|---|
| `list_files` | `path="."`, `depth=2` | tree listing; returns `file` and `dir` refs; with `features.full_listing` a tree of at most 100 entries that fits the output budget is listed whole, whatever `depth`, and a listing cut by depth ends with the number of entries left out and up to 5 of the listed directories that hold them |
| `read_file` | `path`, `start_line=1`, `max_lines=200` | numbered lines; `path` is a `file` ref |
| `search` | `pattern`, `path="."`, `glob=null`, `max_results=50` | regex search; returns `file` refs |
| `write_file` | `path`, `content` | mutating; creates parents; returns a `file` ref |
| `edit_file` | `path`, `old_text`, `new_text`, `replace_all=false` | mutating, not idempotent (a second run could apply the edit twice); exact match; says how many matches it found when it is not exactly one, and with `features.match_context` where the first 5 of several are, each by the nearest line above it that is not blank; when `old_text` matches only without the line numbers `read_file` prints, they are left out of both texts and the edit is made; `path` is a `file` ref |
| `run` | `command`, `timeout_s=null` | mutating, not idempotent; shell in the sandbox; the timeout is `budgets.tool_timeout_s` unless `timeout_s` is shorter |

`delegate` comes after these for a session with `features.subagents`: see "Sub-agents".

A tool sees the session's switches in `ToolContext.features`, which the driver fills in for every
call, the harness's own included. A context built without them has the defaults.

**What a session is offered beyond the six is in its log.** The other tools (`delegate`, the web
tools, the memory tools and those of MCP servers) depend on the server: what it has on and which
of its MCP servers answer. So before the first model call of a run their specs are appended as
`tools.offered`, when they differ from the last such event, with the MCP servers that have none
and why (`unreachable`, `pin_mismatch`, `not_configured`). The run takes them from the log: a
process with other tools goes by it, and a sub-agent is offered what its parent's run was. A
session that was never offered any has no such event.

**Only the six built-in tools touch the workspace** (`ToolRegistry.writes_workspace`). No added
tool does, whether it is recorded or not: no snapshot follows one, and `fork_point` does not wait
for one. A tool nobody knows, as an imported log can name one, is taken to have.

Outputs longer than `budgets.max_tool_output_chars` keep their head and tail; the full text goes
to `.singletree/outputs/<call_id>.txt` in the workspace and the result says so.

**Web tools** (`tools/web.py`, `web/`, `urls.py`). Two more tools, for the sessions that ask
with `features.web`, when the server's `[web]` section has them on. The server process carries
them out; the sandbox has no network either way. Both only read and are safe to run again.

| name | on with | arguments | notes |
|---|---|---|---|
| `web_fetch` | `web.fetch` | `url` | a `url` reference; returns the page as text, its final address and title, and `url` refs for that address and for up to 40 links |
| `web_search` | `web.search_url` | `query`, `max_results=5` (at most 10) | asks a SearXNG instance for JSON; title, address and a line of text each; returns `url` refs |

The compared spelling of an address has the scheme and host in lower case, an international
host name in its `xn--` form, no dot after the host, no default port, `/` for an empty path and
no fragment; path and query stay as written. A request is made for that spelling, never for the
model's. `web/fetch.py` refuses a host unless every address its name resolves to is public,
connects to the checked IP address with the name as `Host` and TLS server name, and checks each
redirect the same way (NAT64 addresses are refused too, so a server without IPv4 cannot reach
IPv4-only sites). It takes no proxy, cookie or credential, reads text types only, unpacks
gzip and deflate itself so that `web.max_bytes` bounds the unpacked body, and holds a call to
`web.timeout_s`. `web/page.py` turns HTML into lines of text without scripts and styles, with
the links listed after it, those of menus, headers and footers last.

Sandbox drivers implement `SandboxProvider`:

- `docker` (default): one container per session, started on first use and stopped when idle.
  `--network none` unless configured, `--cap-drop ALL`, `--security-opt no-new-privileges`,
  `--read-only` root with a tmpfs `/tmp`, memory, CPU and pid limits, the harness's own uid, and
  only the session workspace mounted at `/workspace`. File operations run inside the container,
  so a symlink planted by a command cannot reach a host path.
- `unsafe-process`: commands run as the server's user in the workspace directory with a timeout.
  For development and tests only; its name is the warning.
- Both drivers run commands with `PYTHONDONTWRITEBYTECODE=1` and
  `PYTEST_ADDOPTS=-p no:cacheprovider`, so running Python or pytest leaves no cache in the
  workspace. A cache there would be recorded by every snapshot, shown as changed files and
  carried into forks.
- At most `sandbox.max_running` sandboxes (default 64) run at once, over all sessions and
  tenants. When the `docker` driver needs one more container, to create it or to start a
  stopped one, it first stops the running container that was unused longest and in which no
  command runs; the files of that session stay, and what was in its `/tmp` or still running in
  it is lost, as on an idle stop. The running containers are counted from the Docker daemon's
  list, so the limit holds for every server process on the host together. When a command runs
  in every one of them, the operation raises `SandboxBusy`, a `SandboxUnavailable`: a file
  route answers 503 `sandbox_busy` with `Retry-After`, and the engine waits (below). With
  `unsafe-process` a sandbox runs only while one of its commands or file
  operations does, so none can be stopped for another and the limit is on the sessions that
  have one in progress.
- **A busy sandbox is waited for** (`engine/busy.py`). A sandbox operation of a tool call or of
  a completion check that raises `SandboxBusy` is tried again after 1, 2, 4, 8, 15 and 30
  seconds: a minute in all for one call or check, over all its operations. A provider refuses
  before it starts anything, so only the refused operation is repeated and no command runs
  twice. The pauses do not count against the tool's timeout, and a cancel ends a pause at once.
  If the sandbox is still busy after the last pause, the call fails the way it does for any
  other sandbox outage, with `error.kind="sandbox_unavailable"`, and the engine does not run
  it again; a check counts as failed. Nothing of the wait is in the log: the model is not
  told, and a replay has nothing to repeat. `tool.started` is appended before the call first
  asks for the sandbox, so a worker that takes over from one that died during a wait applies
  the crash rule: it runs an idempotent call again and closes any other as `interrupted`,
  without running it. The worker heartbeats the session's lease through a wait as it does
  through any other work.
- `selftest()` runs a command through the driver at startup. If the driver cannot isolate, the
  server does not start. There is no fallback to unsandboxed execution.

Snapshots are content-addressed: each snapshot is a manifest (path to blob hash, mode, or symlink
target) plus blobs under `<root>/.snapshots/<session>/`. Unchanged files are not re-hashed
(same size, mtime and ctime). Symlinks are recorded, never followed. `clone` materialises a
snapshot into a new session's workspace, which is how fork restores files. Taking a snapshot,
copying one and deleting a workspace go from one open directory to the next. So directories that a
command nested deeper than a path can say (4,096 bytes) are recorded, forked and deleted like
others. A snapshot leaves out what is more than 128 levels deep, the workspace being the first, and
the log has a warning with their number. A deletion has no such limit.

### Tools of MCP servers (`mcpclient/`)

A session whose `features.mcp` names configured servers (`[[mcp]]`) is offered their tools after
the registry's, as `<server>_<tool>`. Only tools are used, through the `mcp` SDK; the client
declares no capability.

- **Fit for a small model** (`listing.py`): an allow-list and at most `max_tools` tools a server,
  descriptions of at most 160 characters, and each argument schema rewritten to what llama.cpp
  turns into a grammar (local references resolved, depth, size and number of nodes bounded,
  free-form arguments where that fails). A call is checked against the server's own schema.
- **Recorded, so a run and a replay need no server,** like every tool beyond the six (above).
- **Connections** (`manager.py`): the list is fetched at start through a short connection and
  again after `list_changed`, a failed call or a failed readiness check (below), with growing
  pauses while the server is away; a server that is down never stops a start. A session gets its
  own connection (a stdio process) at its first call, unless the server is `shared`;
  `max_running` of them are open at once, one at rest is closed for another or after
  `idle_stop_s`, and a connection at rest is pinged before it is used again. They are held by the
  process that drives the session, so what a server keeps for a session ends with an idle stop, a
  restart or a move to another worker.

## Memory (`notes.py`, `tools/memory.py`)

Notes that outlive a session, kept per tenant in the table `notes`: id, tenant, text, time, who
wrote it (`model` or `user`) and the session it was saved in. The operator turns memory on with
`[memory] enabled`; a session asks for it with `features.memory`, and is refused when it is made
while the server has memory off. A note is one line: whatever is written is joined into one with
single spaces. A tenant keeps at most `memory.max_notes_per_tenant` notes (200) of at most
`memory.max_note_chars` characters (400), and no text twice.

- **Tools.** `remember {text}`, `recall {query}` and `forget {id}`, offered besides the six to the
  sessions that ask. `recall` returns at most 5 notes, those that share most words with the query
  first and, among equals, the newest; letter case does not count, and no model is asked, so
  every store ranks alike. `id` is a reference parameter of the kind `note`: with grounding on,
  a session can forget only a note it has been shown, by its start, `remember` or `recall`.
- **Changes, but not of the workspace.** `remember` and `forget` are mutating, so permission mode
  `ask` holds them for approval and `readonly` denies them. Like every added tool they leave the
  workspace alone, so no snapshot follows them and a fork does not wait for one.
- **What a new session is shown.** Before its first model call the engine records `memory.shown`
  with the newest notes that fit, as lines, in `memory.max_shown_chars` characters (1200). The
  model reads them among its messages, after a `[harness]` line that says they are data, and
  their ids become references. They are not in the system text, whose prefix the sessions of a
  model server share in its cache. Without a note nothing is recorded. Notes saved later by
  other sessions are not pushed into a running one; `recall` finds them. A log holds all the
  model was shown, so a replay needs no store of notes.
- **A fork or a rewind does not undo a note.** A note saved or deleted after the fork point stays
  saved or deleted, in the fork as everywhere. A fork carries what its parent was shown, and is
  not shown the notes again.
- **Deleting.** A note stays when its session is deleted; the session id on it stays as text. It
  goes when the tenant deletes it, or with the tenant. A backup holds the notes.
- **What deleting a note leaves.** Its text is also in session logs: `memory.shown` copies the
  notes a session was shown, a `remember` call holds the text in its arguments, and a `recall`
  result repeats it. Deleting the note, or all notes, leaves those copies until the sessions
  themselves are deleted, by their owner or after `retention_days`.

## Scheduling (`scheduler/`)

`SlotScheduler.lease(endpoint, session_id, tenant_id)`:

- each endpoint has `slots` (configured, else asked from the server, else 4);
- waiters queue per tenant; when a slot frees, the tenant with the fewest running calls goes
  next (ties: the one served longest ago), then its oldest waiter;
- the waiter gets the free slot that last served its session if there is one (prefix-cache
  affinity), else the free slot whose last session was used longest ago;
- more than `max_queue` waiters on an endpoint raises `QueueFull` with a retry hint. The engine
  records it as a retryable model fault and calls the model again after its backoff;
- when a call ends with a `ModelError` that says the server is hung, every call that waits for
  the endpoint fails with the same fault. A failed call is out of the queue at once, was never
  served as far as fairness goes, and joins the queue anew if its run calls again;
- a call that has to queue tells its caller once, through `on_queued`, how many calls were
  waiting before it. That is where the engine's `queued` status comes from.

`stats()` is what `/metrics` serves as `singletree_scheduler_stat`. Per endpoint it gives the
slots, the running and waiting calls, the totals since start, and four numbers about tenants:
how many have a running call (`tenants_running`), how many have one waiting
(`tenants_waiting`), and the most calls one tenant has running and waiting
(`max_running_per_tenant`, `max_waiting_per_tenant`). No metric names a tenant or a session:
the route needs no key.

`Worker.run(stop)`: claim up to its free capacity, drive each session in a task, heartbeat every
`lease_s / 3`, release with the driver's `seen_seq`. On `stop`: claim nothing new, give running
drives a grace period, then cancel them and release with `seen_seq=0` so another worker resumes.
A drive that raises is logged and its session queued again. Five failed drives of one session in
a row park it as waiting at its head, so it runs again only when new input arrives. A session
that is deleted while it is driven just ends its drive, and what the drive had made for it since,
a workspace or a container, is removed: that is a line at `info`, not a failure.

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
is scoped to it. `auth = "none"` serves a single built-in tenant for local use. With
`auth = "oidc"` keys work the same, and a browser is signed in by a cookie instead, see "Sign-in
through an identity provider". The routes of the admin page take a session of their own kind, see
"Admin page".

**Hosts and origins.** A request addressed to a host that is not in `allowed_hosts` is answered
421 `host_not_allowed`; the port in the Host header and its letter case are ignored. Left
unset, `allowed_hosts` is `localhost`, `127.0.0.1` and `::1` when `auth = "none"`, plus `host`
when that names one address and not every address, and it is empty when `auth = "api_key"`. An
empty list allows any host. With `auth = "none"` a request that carries an `Origin` header is
answered 403 `cross_origin` unless the origin's host and port are those of the Host header (a
port left out on both sides is equal) or the origin is one of `cors_origins`. That goes for
reads as well as writes: with no key to ask for, a page of another site must not get an answer
either. `/healthz` and `/readyz` are answered whatever the Host and Origin. Without the two
checks, a page of any site could drive a keyless server on its visitor's machine, by DNS
rebinding or by a plain cross-site request.

| method and path | body / query | result |
|---|---|---|
| `GET /v1/meta` | | version, models (name, model id, backend, context window, slots), auth mode, default `SessionConfig`, limits (`[limits]`, and `max_note_chars` from `[memory]`), `web: {fetch, search}`, whether it has memory, `mcp` (each server's name and the tools a session would be offered now) |
| `POST /v1/sessions` | `{title?, config?}` (partial `SessionConfig`) | 201 `SessionRecord` |
| `GET /v1/sessions` | `limit`, `before` | `{sessions, next_before}` |
| `GET /v1/sessions/{id}` | | `SessionRecord` |
| `PATCH /v1/sessions/{id}` | `{title}` | `SessionRecord` |
| `DELETE /v1/sessions/{id}` | | 204; the session is gone, and its files and container with it, see "Tenants, usage and retention" |
| `POST /v1/sessions/{id}/messages` | `{text, message_id?, delivery?, checks?}` | 202 `{message_id, seq}`; `message_id` is the idempotency key |
| `GET /v1/sessions/{id}/events` | `after=0`, `limit=500` | `{events, head_seq}` |
| `GET /v1/sessions/{id}/stream` | `after` or `Last-Event-ID` | SSE, see below |
| `POST /v1/sessions/{id}/approvals` | `{call_id, decision, scope?, note?}` | 202 |
| `POST /v1/sessions/{id}/cancel` | | 202 |
| `POST /v1/sessions/{id}/fork` | `{at_seq}` | 201 `SessionRecord` of the new session |
| `GET /v1/sessions/{id}/family` | | `{root_id, truncated, sessions}`: the sessions forked from one another, see below |
| `GET /v1/sessions/{id}/files` | `snapshot?` | `{entries: DirEntry[]}` |
| `GET /v1/sessions/{id}/files/content` | `path`, `snapshot?` | file bytes |
| `GET /v1/sessions/{id}/diff` | `from?`, `to` | `{changes: FileChange[]}` |
| `GET /v1/sessions/{id}/export` | | the log as JSON lines |
| `POST /v1/sessions/import` | JSON lines | 201 `SessionRecord` |
| `GET /v1/memories` | `limit=50` (1 to 200), `before` | `{memories: Note[], next_before}`, newest first |
| `POST /v1/memories` | `{text}` | 201 `Note`, or 200 with the note that has this text; 409 `memory_off`, 413 `note_too_large`, 429 `too_many_notes` |
| `DELETE /v1/memories/{id}`, `/v1/memories` | | 204; one note (404 when the tenant has none of this id) or all. These and the list work also with memory off |
| `/v1/admin/...` | | the admin page's API, see "Admin page" |
| `/v1/auth/...` | | how to sign in, and with `auth = "oidc"` doing so, see "Sign-in through an identity provider" |
| `GET /healthz`, `/readyz`, `/metrics` | | liveness, readiness, Prometheus text; no key. The first two answer `HEAD` as well |
| `GET /`, `/admin`, and the files of the UI's build | | the bundled UI, or at `/` a JSON pointer to the API when no UI is built; no key |
| `GET /robots.txt` | | text that asks every search engine to stay away; no key |
| `GET /docs`, `/redoc`, `/openapi.json` | | the API reference FastAPI generates, only when `api_docs = true`; no key |

**The UI's files and caches.** The UI keeps its own routes after the `#` of the address, so it
has one page, served at `/` (and as `/index.html`) and, for the admin view, at `/admin`; every
other path that names no file of the build is a 404. A file goes out with an `ETag` made from its content, and a request whose `If-None-Match` holds it
gets 304. Files under `/assets/` have the hash of their content in their name and are cached for
good (`immutable`); the page and all others are asked about on every load (`no-cache`). The page
also carries the content security policy and `X-Robots-Tag: noindex`. Every answer under `/v1` is
`Cache-Control: no-store`, errors and event streams included.

SSE frames: durable events are `id: <seq>` / `event: event` / `data: <Event JSON>`; live output is
`event: delta` / `data: <Delta JSON>` with no id; a `: ping` comment every 15 seconds. On connect
the server replays the log after the cursor, then sends the in-flight deltas, then follows the
bus. Reconnecting with `Last-Event-ID` never loses or repeats a durable event.

A delta is `{"type": "delta", "kind": "text" | "reasoning" | "status", "call_id", "text"}`. A
status delta's `text` is `queued`, `retrying`, `started` or `done`, and a `queued` one also has
`ahead`, a number. The in-flight deltas are, per model call, its `queued` or `retrying` status
if it is still waiting, and the text and reasoning it has streamed so far, each as one delta.
A `retrying` call has no `model.requested` in the log yet.

A stream outlives the request that opened it, so its key is looked up again at every ping, and
every 15 seconds while output leaves no pause for a ping. When the key has been revoked the
stream ends after one frame `event: error` / `data: {"error": {"kind": "unauthorized",
"message"}}`, the body of the 401 that the client's next request gets; the frame has no id.

Errors are `{"error": {"kind", "message"}}`. 401 without a valid key, 404 for a session of
another tenant, 409 for an approval that is not pending, 413 for an oversized message, 422 for
a request that does not validate, 429 with `Retry-After` when a tenant has too many active
sessions or the request rate is exceeded, and 503 with kind `overloaded` and `Retry-After` when
the store cannot serve the request in time (an event stream then ends with an SSE `retry:`
field and the client resumes from its last event id). A full inference queue is not an API error: the message is accepted and the engine retries
the call.

The limits at the edge answer with these kinds. Every 429 and 503 here carries `Retry-After`. A 429
`too_many_notes` or `too_many_sessions` carries none: only deleting a note or a session makes room
(with `retention_days` set, the hourly sweep can also free a session's place, days later).

| status and kind | when |
|---|---|
| 403 `cross_origin` | `auth = "none"` and the request's `Origin` is another site's |
| 403 `signin_cross_origin` | a request signed in by cookie would change something and does not come from the deployment's own pages |
| 403 `not_admin` | a person signed in through the identity provider asks for an admin session and is not an admin |
| 409 `session_full` | a message for a session whose log holds `limits.max_session_events` events |
| 413 `file_too_large` | a file of the workspace or of a snapshot is over 1 MB |
| 413 `too_many_events` | an import of more events than `limits.max_session_events` |
| 415 `unsupported_media_type` | an import whose `Content-Type` is neither `application/x-ndjson` nor `application/json` |
| 421 `host_not_allowed` | the Host header names a host outside `allowed_hosts` |
| 422 `invalid_request` | a number that is infinite or not a number; a session config whose `budgets` ask for more than `limits.max_steps`, `max_tokens`, `max_run_seconds`, `max_tool_timeout_s`, `max_tool_output_chars` or `max_subagent_steps`; a check whose `timeout_s` is over `limits.max_check_timeout_s`; a message with more checks than `limits.max_checks_per_message`; an import with any of these. The message names each field and its limit |
| 429 `too_many_sessions` | create, fork or import when the tenant keeps `limits.max_sessions_per_tenant` sessions |
| 429 `daily_quota_used` | a message of a tenant that has used its tokens or its runs of the day, see "Tenants, usage and retention" |
| 429 `too_many_streams` | opening an event stream when the tenant has `limits.max_streams_per_tenant` open in this process |
| 429 `auth_rate_limited` | a request without a valid key from an address that sent more than 30 of them in a minute |
| 503 `sandbox_busy` | a file route needs a sandbox and `sandbox.max_running` are in use |

Budgets a request leaves out are the defaults of `Budgets`, lowered to the deployment's limit
where the operator set that below the default; only a value the client wrote is refused.
`max_check_rounds` has no limit of its own, since every check round costs a model step. A
request without a valid key is refused, never one with a valid key, whatever else its address
sent.

Configuration options behind the above, with their defaults:

| option | default | meaning |
|---|---|---|
| `allowed_hosts` | unset | hosts a request may be addressed to; unset and empty as described above |
| `api_docs` | `false` | serve `/docs`, `/redoc` and `/openapi.json` |
| `endpoints.first_token_timeout_s` | unset | seconds a call may take to its first token; unset it is `request_timeout_s` |
| `endpoints.retry_window_s` | 60 | seconds that failed calls to an endpoint are tried again before a run gives it up |
| `endpoints.fallback` | unset | the endpoint a run then turns to |
| `sandbox.max_running` | 64 | sandboxes running at once |
| `limits.max_sessions_per_tenant` | 500 | sessions a tenant keeps, in any state |
| `limits.max_streams_per_tenant` | 64 | event streams a tenant has open, per server process |
| `limits.max_daily_tokens_per_tenant` | unset | tokens a tenant may use per day, prompt and completion |
| `limits.max_daily_runs_per_tenant` | unset | runs a tenant may start per day |
| `limits.max_session_events` | 20000 | events one session's log may hold |
| `limits.max_steps` | 400 | the most `budgets.max_steps` may be (default budget 40) |
| `limits.max_tokens` | 4000000 | the most `budgets.max_tokens` may be (default budget 400000) |
| `limits.max_run_seconds` | 18000 | the most `budgets.max_seconds` may be (default budget 1800) |
| `limits.max_tool_timeout_s` | 1200 | the most `budgets.tool_timeout_s` may be (default budget 120) |
| `limits.max_tool_output_chars` | 120000 | the most `budgets.max_tool_output_chars` may be (default budget 12000) |
| `limits.max_check_timeout_s` | 1200 | the most a check's `timeout_s` may be (default 120) |
| `limits.max_subagent_steps` | 150 | the most `budgets.max_subagent_steps` may be (default budget 15) |
| `limits.max_checks_per_message` | 8 | completion checks one message may bring |
| `retention_days` | unset | days without a new event after which a session is deleted |
| `admin.emails` | `[]` | who may sign in to the admin page; empty, there is none |
| `admin.session_hours` | 12 | how long a sign-in to it lasts, 1 to 720 |

No request reads a log in one piece. Routes read 500 events at a time, and from the end of the
log where the answer is there: an approval and a cancel read back to the `run.started` of the
open run, and a snapshot id is looked for newest first. A cancel with no run open reads the
whole log, to find a message that no run has picked up.

A session's log is bounded. Once it holds `limits.max_session_events` events (20,000 unless
configured) `POST /messages` answers 409 with kind `session_full`, in every delivery mode: start
a new session. The run in progress may finish, so approvals and cancel still work; the run's own
budgets bound what it adds. Import refuses a log with more events than that with 413 and kind
`too_many_events`, before it parses any of them. A fork is never longer than its parent.

A request is refused for the cheapest reason first, and for what is wrong with the request
itself before what passes with time. A message: its size (413), its checks (422), the session's
event limit (409), what the tenant may use in a day (429), its cap on working sessions (429). An import: its content type
(415), its number of events (413), its form and its settings (422), the tenant's limit on
sessions (429). A fork: `at_seq` (422), the tenant's limit on sessions (429), then whether the
workspace was recorded there (409). The `message_id` stays an idempotency key on a full
session and after the day is used up: a message that is already in the log gets its first
answer again, not 409 or 429.

A fork whose `at_seq` lies inside a sub-agent's work is refused with 409 and kind
`inside_delegation`, before anything else is looked at but `at_seq` itself and the tenant's
limit on sessions.

Fork copies the parent's events up to `at_seq` into a new session, appends `cancel.requested` if
that leaves a run open, and clones the workspace from the newest `workspace.snapshotted` in
those events, provided no call of a mutating built-in tool has `tool.started` after it. If one has, the fork
goes on only when the last such call has completed and the event right after `at_seq` is its
`workspace.snapshotted`: it then copies that event too, clones from it, and reports its seq as
`forked_at_seq`. Otherwise (the call was still running, `features.snapshots` is off, or the
engine stopped before recording), and wherever the record it would use holds no snapshot (the
workspace was over the size limit, or recording failed), the fork is refused with 409 and kind
`workspace_not_recorded`, so a fork never starts from files older than the point it claims.
A fork that had to append `cancel.requested` is woken, so that the engine closes the run; it
waits its turn under the tenant's cap like any other session.

A session's family is its root, found by going from parent to parent, and every session forked
from that root, directly or through other forks. `GET /family` gives the same answer for each of
them. Of a session it has `id`, `parent_id`, `forked_at_seq`, `title`, `created_at`,
`updated_at`, `status` and `head_seq` as the session record does. A fork starts with the title
and the log of its parent, so four more fields say what sets it apart:

- `first_message`: the first 200 characters of the first user message after `forked_at_seq`, or
  null when there is none yet. For a session that is not a fork it is the first message.
- `first_message_seq`: the seq of that message in the session's own log, or null without one.
  When it is `forked_at_seq` + 1 the fork went on with a message of its own right where it left
  its parent. In a fork from the middle of a run `cancel.requested` always comes in between.
- `first_run`: `{status, verified}`, how the run ended that answered `first_message`.
- `left_run`: `{status, verified}`, the same for the session the fork left: how the run ended
  that answered the first user message after `forked_at_seq` in the log of the parent. It is
  null for a session that is not a fork, and for one whose parent was deleted. The parent is
  looked up among the tenant's own sessions, whatever a record names.

`first_run` and `left_run` are what lets a reader compare the attempts at one message: what the
parent made of it, and what each fork from just before it made of the message sent there
instead. How a session's last run ended would not do, since the session may have gone on to
other things. The run that answered a message is the one that ended in the first
`run.completed` after the message was delivered (its own `message.delivered`). The first
`run.completed` after the message itself can belong to a run that was still open when the
message came: the copied run that a fork from the middle of a run has closed as `cancelled`
(above), or one that the message had to wait for. While the message has not been delivered, or
its run has not ended, the field is null.

`sessions` is ordered by the number of forks between a session and the root, then by
`forked_at_seq`, `created_at` and id. So a parent comes before its forks, and the forks of one
parent are in the order of the points they were forked at. One answer holds at most 200
sessions, the first 200 in that order; `truncated` says that there are more, and then the
session that was asked about may not be in the list.

Deleting a session leaves its forks, which have their own copy of the log. Each of them is from
then on the root of a family of its own, no longer related to the others. In the family the
root's `parent_id` is null, so every other `parent_id` names a session of the list; its
`forked_at_seq` stays, and `first_message` and `first_run` still count from there. The session
record goes on naming the deleted parent.

No log is read for this, however long it is. The stores keep an index of the sessions by parent
and one each of the user messages, the deliveries and the `run.completed` events of a log. So
the answer takes at most six events for each session listed: a message, its delivery and the
end of its run, in the session's own log and in its parent's.

Import never starts work. The session is created with the imported events, plus
`cancel.requested` if they stop inside a run, and no worker is woken, whatever the log holds:
a message that no run picked up stays undelivered and its completion checks do not run. The
next message the owner posts wakes the session, and the engine goes on from the log as it is.
So does an approval or a cancel for a run the log left open.

A session's `status` says where it stands in the work queue, not what its log would suggest:
`running` (a worker holds its lease), `queued` (woken, waiting for a worker or for its tenant
to get under its cap), `waiting` (stopped at an approval) or `idle` (nothing will happen until
new input arrives). An imported session is `idle` until its owner acts on it. A cancel with no
run open is recorded when a message is still undelivered, and wakes nobody: with no run to
stop, a cancel must not be what starts one.

## Tenants, usage and retention (`cli.py`, `deletion.py`, `server/quota.py`)

An operator manages tenants from the command line, on the machine and with the configuration of
the server, which may be running: `singletree tenants create|list|email|delete`,
`singletree keys create|list|revoke|rotate`, `singletree signins list|end` and `singletree usage`.

- A tenant may have an email (`tenants create NAME --email EMAIL`, or `tenants email ID [EMAIL]`,
  which clears it when none is given). `tenants list` and the admin page show it; nothing is sent
  to it.

- `keys rotate ID` creates a key with the same tenant and label, prints its secret, and only
  then revokes the old one. `keys list` shows the last day (UTC) each key was used on. The
  first request of a day writes it, and no other.
- `tenants delete ID` revokes the tenant's keys and ends its sign-ins first, so that nothing new
  comes in, then deletes each session as below, then the tenant with its usage and its notes. It
  asks first unless `--yes` is given. If it fails half way, the same command goes on from there.
  A request that had passed its key check before that (an import that is still being uploaded,
  say) cannot leave a session
  behind: the store creates none for a tenant that does not exist, and deletes no tenant that
  still has one.

**Deleting a session.** Its row and its log go first, in one step of the store that also notes
the session in the table `deleted_sessions`. Then its container, workspace and snapshots are
removed, and the note with them. The order matters, because others may be making files for the
session at that moment: a fork that is being copied, a run, a request for a file. Each of them
looks for the session once more when it is done. If it is gone, they remove what they made; the
request is answered with 404. A fork gets its files and the recorded snapshots of its parent, or it
fails and nothing is left of it: both are made under other names and renamed at the end, and the
snapshots of a deleted session lose their name in one step before the first of them is removed.

`DELETE /v1/sessions/{id}` answers 204 also when the files could not be removed, because the
Docker daemon does not answer, say. That is logged, and the note stays. Every process that has a
worker works off such notes at its start and then once an hour.

**Usage.** The stores keep one row per tenant and day (UTC) in `tenant_usage`: sessions created,
runs started, runs ended by outcome, prompt and completion tokens. `append` adds to it in the
transaction that stores the events, so it is exact, it costs nothing to read however long the
logs are, and a deleted session leaves its part. It is not worked out from the logs, because
they hold copies: the events a fork or an import starts with were not used again and are not
counted. The run that a fork cuts short counts as `cancelled` in the fork without having been
started there. Counting starts with the version that has the table: what was used before is not
in it. `singletree usage [--tenant ID] [--since DAY] [--until DAY]` prints it, tab-separated under
a heading.

Tokens are those of `model.completed`, and the `usage` of a `model.failed`. A model server tells
its numbers with the end of an answer. So for a call that was cancelled, interrupted or broken
off, the driver records an estimate: the prompt as it was estimated when the call was requested,
and the text and reasoning that had been streamed, at the characters per token of the session. Not
counted are the model call that summarises a long context, which is not in the log; a call that
failed before the first piece of an answer, because nothing says that the prompt was read; and a
call that was open when its worker died, because nobody knows how far it got.

**The daily quota.** With `limits.max_daily_tokens_per_tenant` or
`limits.max_daily_runs_per_tenant` set, `POST /messages` reads the tenant's row of today. Once
the tokens or the runs are used up, it answers every message, in every delivery mode, with 429
`daily_quota_used`, says when the next day begins and gives the seconds until then in
`Retry-After`. Runs in progress go on, and what is already queued is still run.

**Retention.** With `retention_days` set, the same hourly sweep deletes the sessions whose log has
not grown for that many days, the same way as above. One that is queued or running is never idle;
one that waits for an approval is. Reading a session or renaming it is not use. Whether a session
is idle is asked again in the step that deletes it: a message that arrives during the sweep either
keeps its session or is answered with 404. Sessions are deleted one at a time with a pause after
each, and several processes can sweep at once.

## Sign-in through an identity provider (`server/signin.py`, `server/oidc.py`)

With `auth = "oidc"` people sign in to the UI through an OpenID Connect provider (Google,
Microsoft, Okta, Keycloak and others); programs go on using API keys. The deployment is
registered with the provider as a web client whose redirect address is
`<public_url>/v1/auth/callback`, and asks for the scopes `openid email profile`.

| `[oidc]` option | default | meaning |
|---|---|---|
| `issuer` | required | the provider, exactly as its discovery document names itself; https, or http on this machine |
| `client_id` | required | |
| `client_secret_env` | unset | the environment variable that holds the client secret; unset, a public client that PKCE alone proves |
| `provider_name` | `single sign-on` | what the UI calls the provider |
| `public_url` | required | where browsers reach the deployment: scheme, host and port. It gives the redirect address, says whether cookies are `Secure`, and is the origin that changing requests must come from |
| `allowed_domains`, `allowed_emails` | `[]` | who may sign in: an address listed, or one whose part after the `@` is. Both empty, anyone the provider vouches for, and the server warns at start |
| `require_verified_email` | `true` | the provider must say the address is verified |
| `session_hours` | 12 | how long a sign-in lasts, 1 to 720 |

**Flow.** Authorization code with PKCE (S256), `state` and `nonce`. A browser that came to
`GET /v1/auth/login` under another host name than that of `public_url` is first sent to the same
address there, with `moved=1` so that it happens once: the sign-in's cookie must be set where the
callback reads it. The route keeps the nonce, the verifier and the path to return to under the
hash of a new `state`, for 10 minutes, tied to the browser by a cookie of its own, and sends the
browser to the provider. With `choose=1` it asks the provider, by `prompt=select_account`, to let
the person pick an account; a provider may ignore that.
`GET /v1/auth/callback` takes that row (it works once), exchanges the code, and checks the ID
token: its signature against the provider's published keys (RSA, ECDSA or EdDSA only), issuer,
audience and `azp`, expiry with 60 seconds for clock difference, and nonce. When the token has no
`email` or no `email_verified`, the userinfo endpoint is asked. Discovery and keys are kept for an
hour; a key id that is not among them has them fetched once more.

**One person is one tenant**: the oldest tenant with that email, compared without regard to case,
or a new one with the person's name and email. The store keeps each email also in that compared
form (`tenants.email_compared`, written by Python, whose case folding no SQL function matches),
so this is one indexed query. So a tenant made on the command line with
`--email` belongs to whoever the provider says has that address. There are no roles within a
tenant.

**The session** is a random token in a cookie, `HttpOnly`, `SameSite=Lax`, and over https `Secure`
and named `__Host-singletree_session` (otherwise `singletree_session`). The store keeps its hash,
the tenant, the address and the name. Every request reads it, so signing out, `singletree
signins end`, deleting the tenant and a change of the lists all take effect at once; an open
event stream ends at its next keepalive. A request that changes something and is signed in by
cookie must have `Sec-Fetch-Site: same-origin` or, from a browser that does not say, the
`Origin` of `public_url`. One that brings an `Authorization: Bearer` key is judged by the key
alone. Cross-origin requests with credentials are never allowed, whatever `cors_origins` says.

| method and path | answer |
|---|---|
| `GET /v1/auth/config` | open, in every mode: `{auth, provider}` |
| `GET /v1/auth/login?return_to=&choose=` | 303 to the provider. `return_to` is a path of this deployment, anything else is read as `/` |
| `GET /v1/auth/callback` | 303 to `return_to` with the session cookie |
| `GET /v1/auth/me` | `{email, name, tenant_id, expires_at}`; 401 without a sign-in |
| `POST /v1/auth/logout` | 204, the session ends and the cookie is taken back; 401 without a sign-in |

A sign-in that fails sends the browser back to `return_to` with `signin_error=<reason>` in its
query, or to `/?signin_error=<reason>` when the server cannot tell where it began.

The reasons: `cancelled` (the person said no at the provider), `invalid_state` (the sign-in is
unknown, used, older than 10 minutes or begun in another browser), `invalid_token`, `no_email`,
`email_not_verified`, `not_allowed`, `provider_error`, `provider_unavailable`, `server_busy` and
`rate_limited`. Failures count with the requests without a valid key of the same client address,
30 a minute, and one address begins at most 30 sign-ins a minute. They are counted in
`singletree_signins_total`, and each writes a log line.

`singletree signins list` shows who is signed in, `singletree signins end EMAIL` signs an address
out of every browser.

**In the UI.** At its own origin and without a key, it asks `/v1/auth/config` and `/v1/auth/me`
before anything else, and shows a sign-in screen in place of the chat to somebody who is not
signed in. It asks for `choose` after a sign-out, and after `not_allowed`, `email_not_verified`
and `no_email`, until a sign-in works or the provider answers with an error; not when a sign-in
merely ended. A sign-in begun on the
admin page that fails is said there. A refused request or stream brings that screen back, and what was typed and not sent
waits in the tab's session storage until the person has signed in again. Signing out ends the
browser's admin session too. The admin page asks `POST /v1/admin/login` with `{}` by itself when
it is opened by a person who is signed in, and after its own sign-out only when asked to.

## Admin page (`server/admin.py`, `server/adminoverview.py`)

Numbers about a deployment's users, for the people who run it: the UI's page at `/admin`, which
reads the routes below. The page calls a tenant a **user**. It is off unless `admin.emails` names
someone: every route under `/v1/admin/` then answers 404.

**Signing in.** The server sends no mail and knows no passwords, so it cannot tell by itself who
owns an address. `singletree admin link EMAIL [--minutes N] [--url BASE]` prints
`BASE/admin#code=<code>` for an address of `admin.emails`, to whoever can run it on the server.
The code works once, for N minutes (15 unless told, at most 1440). What follows the `#` never
reaches the server: the page reads it and exchanges it at `POST /v1/admin/login` for a session
token, which lasts `admin.session_hours`. Codes and tokens are secrets like API keys (256 random
bits, of which only the SHA-256 is stored) with prefixes of their own, `stlink_` and `stadmin_`.
With `auth = "oidc"` a person who is signed in to the browser with a verified address of
`admin.emails` needs no link: `POST /v1/admin/login` with `{}` starts the same kind of session
for them. `singletree admin sessions` lists who is signed in, and `singletree admin signout EMAIL`
ends an address's sessions, unused codes and sign-ins through the provider. An address taken off
the list is out at its next request, and a server that starts ends what addresses outside its
list still hold.

| method and path | body / query | result |
|---|---|---|
| `POST /v1/admin/login` | `{code}`, or with `auth = "oidc"` `{}` and the sign-in cookie | `{token, email, expires_at}`; 401 `invalid_code` for a code that is wrong, used or expired; 401 `unauthorized` for `{}` without a sign-in; 403 `not_admin`; 422 for a code over 200 characters; 429 `auth_rate_limited` |
| `GET /v1/admin/me` | | `{email, expires_at}` |
| `POST /v1/admin/logout` | | 204; the token stops working |
| `GET /v1/admin/overview` | | `{generated_at, users, sessions, today, live, models, sandboxes, server, since_start}`, possibly a copy up to 2 seconds old |
| `GET /v1/admin/series` | `days=30`, 1 to 365 | `{days}`: one entry per UTC day, oldest first, ending with today, zeros for an empty day |
| `GET /v1/admin/users` | `q`, `sort`, `order`, `limit=50` (1 to 200), `cursor` | `{total, matching, users, next_cursor}` |
| `GET /v1/admin/users/{id}` | | `{user, keys, days, today}`; 404 for an id that names no user |

Every route but `login` takes `Authorization: Bearer <session token>` and answers 401
`unauthorized` without a good one. An API key is not accepted there, and a session token is
accepted nowhere else. Apart from signing in and out, the routes only read.

- `overview.users`: `total`, `with_email`, `new_today`, `new_7d`, `new_30d`, `active_now`,
  `active_today`, `active_7d`, `active_30d`.
- `overview.sessions`: `total` (kept now), `queued`, `running`.
- `overview.today`, and each day of `series` and of one user: `sessions`, `runs`, `completed`,
  `failed`, `cancelled`, `stalled`, `budget_exhausted`, `prompt_tokens`, `completion_tokens`. A day
  has `day`, and one of `series` also `active_users` and `new_users`.
- `overview.live`: at most 50 sessions queued or running, `{session_id, user_id, user_name,
  status, since}`, the one that has gone longest without a change first.
- `overview.models`, one per endpoint: `{name, model, backend, ready, slots, busy, waiting}`.
  `overview.sandboxes`: `{running, max}`.
- `overview.server`: `{version, started_at, store, schema_version, role, auth, retention_days,
  daily_limits: {tokens_per_user, runs_per_user}}`.
- `overview.since_start`, counted by this process since it started, from the metrics below:
  `requests`, `server_errors` (answers with a 5xx status), `rate_limited` (answers with 429, for
  whatever limit), `quota_refused`, `model_calls`, `model_failures`, `model_timeouts`,
  `first_token_ms_avg`, `model_call_ms_avg`.
- A user: `{id, name, email, created_at, last_active_day, active_now, sessions, keys, runs_30d,
  tokens_30d}`; `sessions` are those kept now, `keys` those that work, `tokens_30d` prompt and
  completion. `q` finds a part of a name or email in any case. `sort` is `last_active` (the
  default), `name`, `created`, `runs` or `tokens`; `order` is `desc` unless given, and `asc` for
  `name`. A cursor belongs to the sorting it came from. The store sorts, searches and pages the
  list: names casefolded and compared by code point in every store (`tenants.name_folded`), a
  user never active before every day, the id between equals. A page reads only its users, but
  to sort by last activity, runs or tokens it still works that number out for every user.
- One user's answer has their keys as `{label, prefix, created_at, last_used_on}`, the last 30
  days, and `today: {tokens, runs}`, to set against the daily limits.

`busy`, `waiting` and the model numbers are those of the process that answers: one with role `api`
makes no model calls, and they are null there. An average is null until a call was timed,
`sandboxes.running` while the sandbox driver does not answer, `schema_version` with the memory
store.

**Active.** A user is active on a day (UTC) when a session of theirs was created, a fork or an
import included, or a run of theirs started that day. *Active today* means on the current UTC day,
*in 7 days* on it or one of the 6 before, *in 30 days* on it or one of the 29 before. *Active now*
means having a session queued or running at this moment. Days are UTC because `tenant_usage` is
kept by UTC day. `tenants delete` removes a user's usage with them, so their part also leaves the
past days of `series`; deleting a session takes nothing off.

**No content.** No answer holds a message, a session's title, a file's name or content, or a
tool's output: counts, times, ids, and of a user the name, the email and the labels and first
characters of their keys.

**Cost.** No route runs a statement per user. The overview makes a few grouped reads: one pass over
the tenants, the usage rows of the last 30 days (by the index on the day), the sessions queued or
running (by their partial index) and a count of all sessions. The list of users reads every user
with what they keep and use in one statement, then searches, sorts and pages them in the server, so
that case means the same with every store.

## Logs, metrics and readiness (`logs.py`, `metrics.py`, `server/middleware.py`, `server/readiness.py`)

**Request ids.** Every request has an id: the `X-Request-ID` it came with when that is 1 to 128
of the characters `A-Z a-z 0-9 . _ -`, else a new `req_...`. Every answer of the app carries it
in `X-Request-ID`, errors and CORS preflights included, and every log line written while the
request is handled has it as `request_id`. Only what never reaches the app has none: uvicorn's
own 400 to bytes that are not HTTP.

**Logs** go to stderr: `log_level` (`info`) and `log_format` (`text`, or `json` for one object
per line with `time`, `level`, `logger`, `message`, the fields a call site passed in `extra`,
`request_id` and `exception`). The level is for Singletree and uvicorn; other libraries only log
warnings. One line per request comes from `singletree.access`, when the answer is complete:
method, route template, status, `duration_ms`, request id. A stream's line comes when it ends.
Successful requests for `/healthz`, `/readyz` and `/metrics` are at `debug`. uvicorn's own access
log is off, and so is its WebSocket support, which nothing here uses and which logs addresses
and query strings of its own.

**Bugs.** An exception no handler knows is logged once as `unhandled error` with its traceback
and request id, counted in `singletree_unhandled_errors_total`, and answered with 500 `internal`,
whose message names the request id. When the answer had already begun, the connection is closed
in the middle of it. A client that leaves in the middle of its request body is no bug: that is a
400 in the log.

**Metrics.** `Metrics` is made once per process and handed to the store, the model clients, the
engine (`EngineDeps.metrics`) and the worker. A metric is one line in its constructor and one
line where the thing happens. `/metrics` serves, each with the prefix `singletree_`:

| metric | labels | what |
|---|---|---|
| `http_requests_total` | method, route, status | requests answered |
| `http_request_seconds` | method, route, status_class | histogram: until the answer began, so a stream counts as fast as it opens |
| `unhandled_errors_total` | | requests that met a bug |
| `stream_connections`, `sessions_created_total`, `messages_posted_total` | | |
| `quota_refusals_total` | quota | messages sent after their tenant had used up its day: `tokens` or `runs` |
| `admin_signins_total` | outcome | sign-ins to the admin page: `ok`, `refused` or `limited` |
| `signins_total` | outcome | sign-ins through the identity provider: `ok`, or the reason it was refused |
| `model_calls_total` | endpoint, outcome | `ok`, `cancelled`, `crashed` (a bug) or the kind of the `ModelError` |
| `model_call_seconds`, `model_first_token_seconds` | endpoint | histograms of completed calls, without the wait for a slot |
| `model_tokens_total` | endpoint, direction | `in` (cached ones included) and `out` |
| `tool_call_seconds` | tool | histogram |
| `tool_failures_total` | tool, kind | the `error.kind` of the result |
| `mcp_calls_total` | server, outcome | calls of MCP tools: `ok`, `tool_error`, `invalid_arguments`, `timeout`, `busy`, `unavailable` or `cancelled` |
| `mcp_connection_failures_total` | server | connections that could not be made or did not last |
| `mcp_pin_mismatch` | server | 1 while the server's tools differ from its pin |
| `delegations_total` | outcome | sub-agents ended: `completed`, `step_cap`, `stalled`, `failed`, `interrupted`, `cancelled` or `budget_exhausted` |
| `runs_total` | status, verified | runs ended; `verified` is `true`, `false` or `none` |
| `worker_failures_total` | kind | `drive`, `loop`, `heartbeat`, `settle`, `crash` |
| `sessions_poisoned_total` | | sessions parked after five failed drives |
| `sandboxes_running`, `sandboxes_max` | | the first is the driver's count: with Docker, the daemon's |
| `store_overloaded_total` | | store operations given up for want of a connection |
| `ready` | check | 1 or 0 for each part `/readyz` checks, a model server with a fallback too |
| `scheduler_stat` | stat | the scheduler's `stats()` |

`process_cpu_seconds_total`, `process_resident_memory_bytes`, `process_open_fds` and their
relatives come with them on Linux. A label takes its values from a fixed set or from the
configuration, never from a caller, with one exception: the `tool` label of an MCP tool is made
from a name in the server's own list, and gets its series when the tool is first called. With a
`tools` list there can be no other names than the listed ones. Without one, `max_tools` bounds
how many are offered at a time and not how many over time: a `pin` stops new names, and a server
without a pin that keeps renaming its tools adds series until the process restarts.
`deploy/prometheus/alerts.yml` has alert rules on these names, and a test runs a session and
fails when a rule asks for a metric, a label or a scheduler number that `/metrics` does not have.

**Readiness.** `/readyz` is 200 when every check passes: `store`, `sandbox` (with the `docker`
driver, whether the daemon lists its containers) and `model:<endpoint>`. A model server that is
down does not count while a fallback of its endpoint, followed along the chain, answers: its
runs go there, and a proxy must not take the instance out of service. `checks` in the answer and
the metric `ready` still say that it is down. Otherwise the answer is 503. Each part is asked at
most once every five seconds, however many monitors ask, and counts as down when it has not
answered in two. So a store, sandbox driver or model server that dies shows within seconds, and
so does its return. Nothing but `/readyz` and `/metrics` waits for a check. The log has a line
when a part stops answering and one when it answers again. `/healthz` is about the process alone:
it is 503 only when its worker loop has died.

Each configured MCP server is a check too, `mcp:<name>`, which never makes the answer 503. It is
false while the last fetch of the server's tool list got no list or one that differs from the
pin. Otherwise it pings the server: through the `shared` connection when that is at rest, else,
for a server at an address, through a short connection made for the ping. A command is not
started just to be pinged: with no process of it at rest, the last fetch stands. A ping that
fails or is not answered in time makes the check false, closes the shared connection that did
not answer, and has the list fetched, as a failed call does; only a failed fetch takes the tools
away. A failed check is counted in no `mcp_*` metric. A list is also fetched at start, when an
open connection says that it has changed, and after a connection for a call breaks, cannot be
made or is slow to be made. A server that gave no list is not pinged: its list is asked for again
after pauses that grow to a minute, so its return shows by itself. A call that only runs out of
time does not make the list be fetched. A connection at rest is pinged before its session calls
through it again, and a dead one is replaced. A list that differs from the pin is not fetched
again by itself: the check stays false until a restart, or until a connection that is still open
says that the list changed.

## Backup and restore (`backup/`)

A deployment's state is in two places: the database, and `sandbox.root` with the workspaces and
their snapshots. `singletree backup DIR` copies both into a new directory while the server runs,
and `singletree restore DIR` puts them back while it does not.

```
DIR/backup.json    time, version, kind of store, schema version, rows per table, files; written
                   last, so a directory without it is not a finished backup
DIR/database/      SQLite: singletree.db. PostgreSQL: <table>.copy for each table
DIR/files/         laid out like sandbox.root: <session>/ and .snapshots/<session>/
```

- **The database first, then the files.** The database is copied as it is at one moment. A
  snapshot is on disk before the log names it and is deleted only with its session, so every
  snapshot the copied log names is still there when the files are copied. The live files of a
  session that is at work may be a few steps newer than its log, as after a crash, and one that
  is being written may be caught half-written; its snapshots are whole. Two kinds of session
  can miss files. One that is deleted while the backup is made is named in `deleted_meanwhile`,
  and a restore leaves it out. A deletion takes the files before the row, so a session whose
  snapshots vanish under the copy counts as deleted too. A fork made in the instant before the
  database was copied can lack snapshots it was still being given.
- **SQLite** is copied with `VACUUM INTO`, one read transaction on a connection of its own: the
  server goes on writing, and pages freed by a deletion stay out of the backup. `secure_delete`
  is on for it and for the restore, so neither leaves text in its file that a deletion misses.
- **PostgreSQL** is copied table by table with `COPY` in one `REPEATABLE READ` transaction, over
  the connection library the server already has. `pg_dump` would have to be installed wherever
  Singletree runs, in a version no older than the database server. The list of tables is read
  from the migrations, so a new table needs no change here. Sequences are not copied: a
  migration that adds one must add that, and a test fails until it does.
- **Files** are copied from directory descriptor to directory descriptor, never through a link.
  What cannot be copied (special files, unreadable ones, more than 128 levels) is counted per
  session in `left_out`; it never fails the backup, or one tenant could keep every other from
  being backed up. Holes in files stay holes. Snapshot files that forks share stay hard links.
- **A restore changes nothing until it can finish.** It refuses a backup of the other kind of
  store or of a newer schema, a target that holds data unless `--replace` is given, and any
  database that a server has open, an empty one too: its workers would take up the restored runs
  before the files are in place. It copies the files into
  `sandbox.root` beside those that are there, loads the database in one step (a new file moved
  into place, or one transaction), and then moves the files in. An older schema is loaded as it
  was and then goes through the migrations. With the `docker` driver it first stops the
  containers of this `sandbox.root`: one that outlived a crashed server would go on working in
  the deleted directory.
- **What was going on goes on.** Leases, queued sessions and open runs are in the backup. When
  the server starts, a run that was open is resumed by the crash rule.
- **Sign-ins are not in it,** to the admin page or through an identity provider, so after a
  restore nobody is signed in and no unused link works. SQLite's copy is emptied of them;
  PostgreSQL's four tables of them are UNLOGGED, which a backup leaves out.
- **A restored copy needs a Docker host of its own.** Containers are named after their session,
  so a copy that runs beside the original on one host would take its containers away.

Migrations only go forward, and run when a process opens the store. A build that finds a schema
version it does not know refuses to start (`SchemaTooNew`), so a rollback cannot write to a
database it does not understand. The migration `tenants_folded` is finished in
Python in the same transaction: it fills the two folded columns for the tenants already there.

**A change to a stored shape ships with a migration**, in both stores, even when the tables stay
as they are: then the file holds a comment that names the change and `SELECT 1;`. A session's
config and the events are stored as JSON, and their models refuse a field they do not know. An
older build would start on a database with a newer shape in it and answer 500 for the sessions
that have it; with the migration it refuses to start and says why. A field that is written only
when it is set changes the shape as well. `tests/store/stored_shapes.json` records the shapes
next to the latest migrations, and a test fails when the first change without the second.

The way back is the backup made before the upgrade: on SQLite
with `restore --replace`, on PostgreSQL into a new, empty database, because the older build
cannot tell the tables the newer one added from someone else's (`--replace` is then for the
files, when `sandbox.root` stays the same).

The schema version says nothing about the JSON in the rows. A build refuses an event or a session
config with a field it does not know: the log of such a session cannot be read, and with an unknown
setting neither can its tenant's list of sessions. So a new field stays out of the JSON while it is
unset, as `model.failed.endpoint` does, or it takes the way back from every session that has it.

## Replay and bench (`replay/`, `bench/`)

- `singletree export SESSION_ID` writes a session's log to stdout as JSON lines.
  `singletree replay FILE.jsonl` re-runs the engine on such a file against the recorded model
  steps and tool results, with no model and no sandbox. It prints that the engine reproduced
  every event, or the first event that differs and how: the request digests that changed, the
  event type the engine produced instead, the fields that differ, or that the engine had
  nothing more to do. It exits with 0 when the replay is identical, 1 when it diverged and 2
  when the file is not a session log. A recorded session is a zero-token regression test.
  Three of them are kept in `tests/replay/golden/` and replayed by the test suite. In a replay the
  six built-in tools' specs are those of the code under test, and every other tool is as the log
  has it.
- `singletree bench run --config FILE` runs a task suite (each task: a prompt, workspace files,
  and a grader command) against a model with several repeats.
  `singletree bench ablate --config FILE` runs paired configurations that differ in one
  `Features` field, reports the paired difference with a bootstrap confidence interval over
  tasks, and writes `profiles/<model>.toml` with the fields that helped. A switch that asks for
  something a server offers (`web`, `memory`) is left out unless it is named; `mcp` takes server
  names and cannot be swept. When `profiles_dir`
  is set, the server applies the profile of a session's model at creation: fields the request
  sets win, then the profile, then the defaults.
  `singletree bench load --url URL --users N ...` holds that many virtual users on a running
  server whose model is the scripted backend, and reports throughput and latency per level.

`bench run` and `bench ablate` are built for a machine that other people use too:

- **Inconclusive attempts.** An attempt whose end was decided by the machine and not by the
  model is neither a pass nor a failure. That is so when no model call completed, when the run
  failed on the model server after the engine's retries, when a tool call, a check or the
  grading found no sandbox, and when the run ended at `max_seconds`. `inconclusive_reason` in
  `bench/runner.py` is the one definition. It goes by the session's log and not by the grader.
  The verdict is a field of each line in `attempts.jsonl`; a line without it is judged when it
  is read. Steps, tokens and the output limit of a call bound the work. The wall clock is only
  there for a hang.
- **Retries.** An inconclusive attempt is made again after all the others have been through, at
  most `--retries` times (default 2), after a pause of ten minutes each time. Every try is
  recorded and the last one counts. `--resume` makes the attempts that are missing and those
  whose last try was inconclusive.
- **Order.** `schedule` puts the work in blocks: for each repeat and task, every configuration
  once, back to back, in an order shuffled per block from `--seed`. Slow changes in the load of
  the machine then fall on all configurations alike.
- **Pairs.** A comparison uses the tasks and repeats that are conclusive under both
  configurations. When they are less than `--min-pairs` (default 0.8) of the planned ones, the
  report says "not enough conclusive pairs" in place of a verdict.
- **Report.** `report.md` and `report.json` are rewritten after every block, each replaced whole
  by a rename. A run that is stopped first writes those of the blocks it has finished.
- **Profile.** It is written when the ablation ends. A switch is set only when its comparison
  had enough pairs and its interval lies above zero. For every variant a comment line gives the
  verdict, the pairs used and what became of the switch; further comments give the date, the
  version, the commit when git knows it, and the size of the run. The loader ignores comments.
- **Speed.** The report gives each configuration's median tokens per second and median time to
  the first token, so that a reader can see whether the conditions were comparable. They
  decide nothing.

## Deploying and releasing (`deploy/`, `.github/`)

- **Compose.** `deploy/docker-compose.yml` runs the server, PostgreSQL and a llama.cpp server.
  `deploy/.env.example` lists what a deployment sets: the image tag, the port, the names it
  answers to, the workspace directory and the model. A second instance on the same host is
  another env file with another `COMPOSE_PROJECT_NAME`, `HTTP_PORT` and `WORKSPACES_DIR`.
  `deploy/docker-compose.scripted.yml` on top runs the stack without a model server.
- **Reverse proxy.** `deploy/Caddyfile.example` and `deploy/nginx.example.conf` end TLS, keep
  `/metrics` inside, take an import of 32 MiB, and neither buffer nor compress event streams.
- **Smoke check.** `singletree smoke --url URL [--key KEY] [--timeout-s N]` sends one message
  through a running deployment as a client would: health, readiness, create a session, post a
  message, follow the event stream to `run.completed`, read the log back, delete the session. It
  prints a line for each step, stops at the first that fails, deletes the session all the same,
  and exits with 1. The key can come from the environment variable `SMOKE_KEY`. Any model will
  do: it asks for a run that completes and not for an answer.
- **Version.** `src/singletree/__init__.py` holds the version, and nothing else does.
- **Release.** Change the version, push to `main`, wait for CI, then push the tag `v<version>`.
  `.github/workflows/release.yml` refuses a tag that is not the version, a commit that is not on
  `main`, and one that CI has not passed on `main`. It pushes
  `ghcr.io/<owner>/singletree:<version>` and `ghcr.io/<owner>/singletree-sandbox:<version>`
  (linux/amd64) and makes a GitHub release.
- **Checks.** `ci.yml` runs on every push that changes more than text: the Python and UI suites,
  the built image under the compose file with a smoke check, actionlint on the workflows, and on
  `main` the browser suites.
  `audit.yml` looks for known vulnerabilities in the locked dependencies and for secrets in the
  whole history, on every push to `main` and once a week. The Dockerfiles pin their base images
  by digest, and Dependabot (`dependabot.yml`) moves those and the other dependencies once a
  week.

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
- Logging: `logging.getLogger(__name__)`, fields in `extra`, no `print`, never a secret. No metric
  label takes a value from a caller.
- Tests: pytest, deterministic (inject the clock and ids), no network, no sleeps over 50 ms.
  Every behaviour stated in this document has a test. Property tests where there is an invariant.
- Security: validate external input at the boundary with pydantic, refuse path escapes, never
  build a shell command from untrusted text outside the sandbox.
