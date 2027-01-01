// A stand-in for the Singletree server, for developing and testing the web interface.
// It serves the REST routes and the SSE stream of docs/ARCHITECTURE.md from in-memory sessions and
// drives them with a scripted "model" that follows the engine's decision order.
//
//   PORT        port to listen on (127.0.0.1 only), default 8787
//   MOCK_SPEED  divides every simulated wait, default 1
//
// Directives in a user message, one per line: `!tool <name> <json>` (one model step that proposes
// the call), `!and <name> <json>` (one more call in the step of the `!tool` line before it),
// `!say <text>` (the final answer), `!cut <text>` (a final answer that the output limit cuts off
// after that text), `!forced <text>` (a final answer that the stall guard asked for, having taken
// the tools away), `!forced-cut <text>` (such an answer, recorded as cut off after that text),
// `!slow` (a final answer that streams for about 25 s), `!fail <text>` (the
// model call fails with that message and the run ends as failed), `!queue <ahead>` (the first
// model call waits for a slot behind that many others until POST /__mock/free-slots), `!away` (the
// first model call finds no model server, and the run waits until POST /__mock/model-back). A few
// plain messages have steps of their own: `SCRIPTS` in fixtures.mjs. To any other message the
// model reads README.md and answers in Markdown.
// A session starts with a few files, and its log records them as its first snapshot.
// A workspace over 50,000 characters is not snapshotted ("too_large"), as an oversized one is
// not on the server, and a file over 20,000 characters is not served (413 "file_too_large"), as
// one over 1 MB is not there. A fork follows the server's rule: see `forkPoint`.
// Test helpers: POST /__mock/reset, with {now} as if it were that time, in ms; POST
// /__mock/drop-streams (with
// `?retry=<ms>` the streams end with an SSE retry field); POST /__mock/overload with
// {count, retry_after, path} makes the next `count` requests whose path ends in `path` answer
// 503 "overloaded"; POST /__mock/revoke-key ends every stream with the `error` frame of a
// revoked key and answers 401 from then on to every request that does not carry
// `Authorization: Bearer mock-key`, until the next reset; POST /__mock/long-session with
// {turns, title} adds a finished session of that many short turns and answers with its record;
// POST /__mock/hold-streams with {paragraphs} makes every streamed text wait once it has sent
// that many paragraphs, until POST /__mock/release-streams or the next reset, so that a test
// can act while an answer is still arriving however slow the machine is;
// POST /__mock/free-slots gives every model call that `!queue` holds its slot;
// POST /__mock/model-back ends the wait of every run that `!away` holds;
// POST /__mock/attempts adds a session with three attempts at one message that ended in different
// ways, one of them forked twice more, and answers with their records.
// The server offers the web tools and memory; POST /__mock/offers with {web: {fetch, search},
// memory} changes that until the next reset. What `web_fetch` and `web_search` answer is in
// web.mjs, and the notes, with `/v1/memories`, are in notes.mjs. POST /__mock/notes with {count,
// limit} adds that many notes, or sets how many are kept; POST /__mock/web-session adds a session
// that searched, read and saved a note, with fixed times; POST /__mock/hold-tools makes every web
// and note call wait while it runs, until POST /__mock/release-tools or the next reset.
// It also has the MCP servers of mcp.mjs, which /__mock/offers changes with {mcp: [{name, tools,
// problem}]}; POST /__mock/mcp-session adds a session that used them and did without one.
// POST /__mock/delegation adds a finished session in which a sub-agent did a part of the work, and
// answers with its record.
// In a session with `features.subagents`, `!tool delegate {"task": "..."}` starts a sub-agent,
// which follows the directives in its task.
// The admin page's routes under /v1/admin/, its sign-in code and its switches are in admin.mjs.
// The sign-in through an identity provider, the routes under /v1/auth/, is in signin.mjs: POST
// /__mock/oidc turns it on, and from then on every other route wants its cookie or
// `Bearer mock-key`. POST /__mock/end-sign-ins ends every sign-in and, unless {quietly}, ends the
// streams with the `error` frame.

import http from "node:http";
import { createAdmin } from "./admin.mjs";
import {
  attemptSessions,
  delegationSession,
  mcpSession,
  SCRIPTS,
  STARTER_FILES,
  seedSessions,
  webSession,
} from "./fixtures.mjs";
import {
  diffWorkspaces,
  dirEntries,
  E,
  errorInfo,
  MUTATING,
  mergeConfig,
  OUTSIDE_WORKSPACE,
  planCommand,
  runTool,
  tokens,
  validateCall,
  zeroUsage,
} from "./harness.mjs";
import { isMcpTool, MCP_SERVERS, mcpChanges, mcpTool, offeredTools } from "./mcp.mjs";
import { createNotes, MAX_NOTE_CHARS } from "./notes.mjs";
import { createSignIn } from "./signin.mjs";
import { webTool } from "./web.mjs";

const PORT = Number(process.env.PORT ?? 8787);
const SPEED = Math.max(0.05, Number(process.env.MOCK_SPEED ?? 1));
const TENANT = "tenant_local";
const MAX_MESSAGE_CHARS = 64_000;
const MAX_CHECKS = 8;
const CHUNK_MS = 25;
const SNAPSHOT_MAX_CHARS = 50_000;
const FILE_MAX_CHARS = 20_000;

const MODELS = [
  {
    name: "default",
    model: "qwen2.5-coder-7b-instruct-q4_k_m",
    backend: "llamacpp",
    context_window: 16_384,
    slots: 4,
  },
  {
    name: "fast",
    model: "qwen2.5-coder-1.5b-instruct-q8_0",
    backend: "llamacpp",
    context_window: 8192,
    slots: 8,
  },
];

const META = {
  version: "0.1.0-mock",
  models: MODELS,
  auth: "none",
  default_config: mergeConfig(),
  limits: {
    max_sessions_per_tenant: 500,
    max_streams_per_tenant: 64,
    max_active_sessions_per_tenant: 8,
    max_queue_per_endpoint: 256,
    requests_per_minute: 300,
    max_message_chars: MAX_MESSAGE_CHARS,
    max_session_events: 20_000,
    max_steps: 400,
    max_run_seconds: 18_000,
    max_tool_timeout_s: 1200,
    max_tool_output_chars: 120_000,
    max_check_timeout_s: 1200,
    max_checks_per_message: MAX_CHECKS,
    max_subagent_steps: 150,
    max_note_chars: MAX_NOTE_CHARS,
  },
};

/** The tools a session may ask for: see /__mock/offers. */
const OFFERS = { web: { fetch: true, search: true }, memory: true, mcp: MCP_SERVERS };
let offers = OFFERS;
/** Set by /__mock/hold-tools: web and note calls wait while they run. */
let toolsHeld = false;

/** Whether a call changes files, which is then recorded and limits where a fork can start. */
const changesFiles = (name) => MUTATING.has(name) && !OUTSIDE_WORKSPACE.has(name);

/** @type {Map<string, any>} */
let sessions = new Map();
let counter = 0;
/** Set by /__mock/revoke-key: from then on the mock asks for a key, like a server with keys. */
let keyRevoked = false;
const MOCK_KEY = "Bearer mock-key";
/** Set by /__mock/hold-streams: a streamed text waits once it has sent this many paragraphs. */
let holdAfter = null;
const nextId = (prefix) => `${prefix}_${(++counter).toString(36).padStart(5, "0")}`;

// ---------------------------------------------------------------------------- sessions and the log

function newSession({ id, title, config, workspace, parent_id = null, forked_at_seq = null }) {
  const now = new Date().toISOString();
  return {
    id,
    title,
    config,
    parent_id,
    forked_at_seq,
    created_at: now,
    updated_at: now,
    events: [],
    workspace,
    initial: new Map(workspace),
    snapshots: new Map(),
    lastSnapshot: null,
    streams: new Set(),
    inflight: new Map(),
    queue: [],
    messageSeqs: new Map(),
    grants: new Set(),
    wakers: new Set(),
    run: null,
    driving: false,
    waiting: false,
    slotHeld: false,
    serverAway: false,
    /** The id of a model call that the stream has named and the log has not. */
    comingCall: null,
    cancelRequested: false,
    briefed: false,
    dead: false,
    context: 412,
    lastPrompt: 0,
    modelCalls: 0,
  };
}

/** Rebuild the worker's view of a session from its log, the way a stateless worker folds it. */
function fold(session, pending = [], script = []) {
  const delivered = new Set();
  const toolNames = new Map();
  const started = new Set();
  let open = null;
  for (const { seq, data } of session.events) {
    switch (data.type) {
      case "user.message":
        session.messageSeqs.set(data.message_id, seq);
        break;
      case "message.delivered":
        delivered.add(data.message_id);
        break;
      case "run.started":
        open = { id: data.run_id, steps: 0, usage: zeroUsage(), checks: [] };
        break;
      case "run.completed":
        open = null;
        break;
      case "model.requested":
        session.briefed = true;
        break;
      case "model.completed":
        session.lastPrompt = data.usage.prompt_tokens;
        session.context = data.usage.prompt_tokens + data.usage.completion_tokens;
        if (open) {
          open.steps += 1;
          for (const key of Object.keys(open.usage)) open.usage[key] += data.usage[key];
        }
        break;
      case "tool.requested":
        toolNames.set(data.call.call_id, data.call.name);
        if (data.origin === "harness") session.briefed = true;
        break;
      case "tool.started":
        started.add(data.call_id);
        break;
      case "tool.completed":
        started.delete(data.call_id);
        break;
      case "approval.resolved":
        if (data.decision === "allow" && data.scope === "session")
          session.grants.add(toolNames.get(data.call_id));
        break;
      case "workspace.snapshotted":
        if (data.snapshot_id !== null) session.lastSnapshot = data.snapshot_id;
        break;
    }
  }
  session.queue = session.events
    .map((event) => event.data)
    .filter((data) => data.type === "user.message" && !delivered.has(data.message_id));
  if (open) {
    session.run = {
      ...open,
      started: Date.now(),
      rounds: 0,
      answered: false,
      finalText: "",
      pending: pending.map((p) => ({ repairs: [], invalid: null, resolution: null, ...p })),
      script: [...script],
      sub: null,
      delegated: 0,
    };
  }
  return [...started];
}

function load(fixture) {
  const session = newSession({ ...fixture, workspace: new Map(fixture.workspace) });
  session.initial = new Map(fixture.initial);
  session.snapshots = new Map([...fixture.snapshots].map(([id, files]) => [id, new Map(files)]));
  session.events = fixture.events.map((event) => ({ ...event }));
  session.created_at = session.events[0].ts;
  session.updated_at = session.events.at(-1).ts;
  fold(session, fixture.resume?.pending, fixture.resume?.script);
  sessions.set(session.id, session);
  if (session.run) drive(session);
  return session;
}

/** The time the seeded sessions count back from. */
let seededAt = 0;

function seed(now = Date.now()) {
  for (const session of sessions.values()) retire(session);
  sessions = new Map();
  counter = 0;
  seededAt = now;
  for (const fixture of seedSessions(now)) load(fixture);
}

function retire(session) {
  session.dead = true;
  signal(session);
  for (const res of session.streams) res.end();
  session.streams.clear();
}

const statusOf = (session) => {
  if (session.waiting) return "waiting";
  if (session.driving) return "running";
  return session.queue.length > 0 ? "queued" : "idle";
};

const record = (session) => ({
  id: session.id,
  tenant_id: TENANT,
  title: session.title,
  status: statusOf(session),
  config: session.config,
  head_seq: session.events.length,
  created_at: session.created_at,
  updated_at: session.updated_at,
  parent_id: session.parent_id,
  forked_at_seq: session.forked_at_seq,
});

const frame = (event) => `id: ${event.seq}\nevent: event\ndata: ${JSON.stringify(event)}\n\n`;
const deltaFrame = (delta) => `event: delta\ndata: ${JSON.stringify(delta)}\n\n`;

function append(session, datas) {
  const stored = [];
  for (const data of datas) {
    const event = {
      session_id: session.id,
      seq: session.events.length + 1,
      ts: new Date().toISOString(),
      data,
    };
    session.events.push(event);
    session.updated_at = event.ts;
    stored.push(event);
    for (const res of session.streams) res.write(frame(event));
  }
  return stored;
}

/**
 * Send live output to the open streams and keep it for readers that join mid-call: the text
 * merged, and of the statuses only that the call waits, for as long as it does. `ahead` goes with
 * the one for a slot.
 */
function publish(session, kind, call_id, text, ahead) {
  const delta = { type: "delta", kind, call_id, text, ahead };
  const key = `${call_id}:${kind}`;
  if (kind !== "status") {
    const merged = session.inflight.get(key);
    if (merged) merged.text += text;
    else session.inflight.set(key, { ...delta });
  } else if (text === "queued" || text === "retrying") session.inflight.set(key, delta);
  else session.inflight.delete(key);
  for (const res of session.streams) res.write(deltaFrame(delta));
}

function settle(session, call_id) {
  for (const key of [...session.inflight.keys()]) {
    if (key.startsWith(`${call_id}:`)) session.inflight.delete(key);
  }
}

// ---------------------------------------------------------------------------- waiting

/** Wait `ms` of simulated time, or less when the session is signalled (cancel, interrupt, approval). */
function pause(session, ms) {
  return new Promise((resolve) => {
    const done = () => {
      clearTimeout(timer);
      session.wakers.delete(done);
      resolve();
    };
    const timer = Number.isFinite(ms) ? setTimeout(done, ms / SPEED) : undefined;
    session.wakers.add(done);
  });
}

function signal(session) {
  for (const wake of [...session.wakers]) wake();
}

const elapsed = (since) => Math.round((Date.now() - since) * SPEED);
const interrupted = (session) => session.queue.some((message) => message.delivery === "interrupt");

// ---------------------------------------------------------------------------- the scripted model

const DEFAULT_ANSWER = `## What I found

The workspace is a small Python project. \`README.md\` describes it as **a scratch project**, and the code lives in \`src/app.py\` with one test beside it. The [pytest documentation](https://docs.pytest.org/) covers how the test is collected.

- \`src/app.py\` defines \`greet(name)\`.
- \`tests/test_app.py\` checks the greeting for one name.
- Nothing else is in the listing, so there is no build step.

\`\`\`python
def greet(name: str) -> str:
    return f"Hello, {name}!"
\`\`\`

| File | Lines | Purpose |
|------|-------|---------|
| \`src/app.py\` | 2 | the function |
| \`tests/test_app.py\` | 5 | its test |

Tell me what you want changed and I will start with a failing test.`;

const SLOW_ANSWER = Array.from(
  { length: 37 },
  (_, i) =>
    `${i + 1}. This is paragraph ${i + 1} of a deliberately long answer. It exists so that stopping a run can be tried while text is still arriving.`,
).join("\n\n");

/** What the model will do for a user message: a list of steps, each one model call. */
function plan(text) {
  const scripted = SCRIPTS.get(text.trim());
  if (scripted) return [...scripted];
  const steps = [];
  let final = null;
  let ahead;
  let away = false;
  for (const line of text.split("\n")) {
    const tool = /^\s*!(tool|and)\s+(\S+)\s*(.*)$/.exec(line);
    if (tool) {
      let args = tool[3];
      try {
        args = tool[3].trim() === "" ? {} : JSON.parse(tool[3]);
      } catch {
        // Kept as text: validation reports it the way a model's broken JSON would be reported.
      }
      const call = { name: tool[2], args };
      const before = steps.at(-1);
      if (tool[1] === "and" && before?.calls) before.calls.push(call);
      else steps.push({ reasoning: `The next action is a call to ${tool[2]}.`, calls: [call] });
      continue;
    }
    const fail = /^\s*!fail\s+(.*)$/.exec(line);
    if (fail) {
      steps.push({ fail: fail[1] });
      continue;
    }
    const say = /^\s*!(say|cut|forced|forced-cut)\s+(.*)$/.exec(line);
    const queue = /^\s*!queue\s+(\d+)\s*$/.exec(line);
    if (say) {
      const [, directive, text] = say;
      final = { text, cut: directive.endsWith("cut"), forced: directive.startsWith("forced") };
    } else if (queue) ahead = Number(queue[1]);
    else if (/^\s*!away\s*$/.test(line)) away = true;
    else if (/^\s*!slow\b/.test(line)) final = { text: SLOW_ANSWER };
  }
  if (steps.length === 0 && final === null) {
    return [
      {
        reasoning:
          "The request is about this workspace. The README is the quickest way to see what the project is, so I will read it before answering.",
        text: "I'll read the README to get my bearings.",
        calls: [{ name: "read_file", args: { path: "README.md" } }],
      },
      { reasoning: "The README and the listing are enough to answer.", text: DEFAULT_ANSWER },
    ];
  }
  const [first, ...rest] = [...steps, final ?? { text: "Done." }];
  return [{ ...first, ahead, away }, ...rest];
}

/** The decision and the rule name, in the order of the server's `engine/permissions.py`. */
function decide(session, { call, invalid }) {
  if (invalid) return { decision: "deny", rule: "invalid" };
  const mutating = MUTATING.has(call.name) || mcpChanges(call.name);
  const path = typeof call.args.path === "string" ? call.args.path.replace(/^\.\//, "") : "";
  if (mutating && path.startsWith(".singletree/")) return { decision: "deny", rule: "harness_dir" };
  const mode = session.config.permission_mode;
  if (mode === "auto") return { decision: "allow", rule: "auto" };
  if (!mutating) return { decision: "allow", rule: "not_mutating" };
  if (mode === "readonly") return { decision: "deny", rule: "readonly" };
  if (session.grants.has(call.name)) return { decision: "allow", rule: "session_grant" };
  return { decision: "ask", rule: "ask" };
}

const summarize = ({ name, args }) => `${name} ${args.path ?? args.command ?? ""}`.trim();

// ---------------------------------------------------------------------------- the worker

async function drive(session) {
  if (session.driving) return;
  session.driving = true;
  try {
    while (!session.dead) {
      const run = session.run;
      if (!run) {
        session.cancelRequested = false;
        if (session.queue.length === 0) break;
        startRun(session);
      } else if (session.cancelRequested) {
        completeRun(session, "cancelled");
      } else if (overBudget(session)) {
        const error = errorInfo(
          "budget_exhausted",
          "The run used up its step, token or time budget.",
        );
        completeRun(session, "budget_exhausted", { error });
      } else if (run.sub) {
        await delegationStep(session);
      } else if (run.pending.length > 0) {
        await handleCall(session, run.pending[0]);
      } else if (run.answered) {
        await finish(session);
      } else {
        await modelStep(session);
      }
    }
  } catch (err) {
    console.error(`mock worker failed on ${session.id}:`, err);
  } finally {
    session.driving = false;
    session.waiting = false;
  }
}

/** The conversation that has the next move: an open delegation's, else the run's own. */
const talking = (run) => run.sub ?? run;
/** What the events of that conversation carry. */
const tagOf = (run) => (run.sub ? { delegation: run.sub.id } : {});
const tagged = (run, datas) => datas.map((data) => ({ ...data, ...tagOf(run) }));

/** One move of a sub-agent: its pending call, its next model step, or the end of it. */
async function delegationStep(session) {
  const { sub } = session.run;
  const cap = session.config.budgets.max_subagent_steps;
  if (sub.pending.length > 0) return handleCall(session, sub.pending[0]);
  if (sub.answered) return endDelegation(session);
  if (sub.steps >= cap) {
    const message = `The sub-agent used all ${cap} of its steps without giving an answer.`;
    return endDelegation(session, errorInfo("step_cap", message));
  }
  if (interrupted(session)) {
    const message = "The sub-agent was stopped because the user sent a message.";
    return endDelegation(session, errorInfo("interrupted", message));
  }
  return modelStep(session);
}

/** The result of the `delegate` call: the sub-agent's answer, or how it ended without one. */
function endDelegation(session, error = null) {
  const { sub } = session.run;
  session.run.sub = null;
  const output = error ? error.message : sub.finalText;
  session.context += tokens(output);
  const duration_ms = elapsed(sub.began);
  append(session, [E.toolCompleted({ call_id: sub.id, ok: !error, output, error, duration_ms })]);
}

function overBudget(session) {
  const { run, config } = session;
  const used = run.usage.prompt_tokens + run.usage.completion_tokens;
  return (
    run.steps + run.delegated >= config.budgets.max_steps ||
    used >= config.budgets.max_tokens ||
    elapsed(run.started) >= config.budgets.max_seconds * 1000
  );
}

function deliver(session, messages) {
  const run = session.run;
  for (const message of messages) {
    session.context += tokens(message.text);
    for (const check of message.checks) {
      if (!run.checks.some((known) => known.name === check.name)) run.checks.push(check);
    }
  }
  run.script = plan(messages.at(-1).text);
  run.answered = false;
  return messages.map((message) => E.messageDelivered(message.message_id));
}

function startRun(session) {
  session.run = {
    id: nextId("run"),
    steps: 0,
    usage: zeroUsage(),
    started: Date.now(),
    checks: [],
    rounds: 0,
    answered: false,
    finalText: "",
    pending: [],
    script: [],
    sub: null,
    delegated: 0,
  };
  const run = session.run;
  append(session, [E.runStarted(run.id), ...deliver(session, session.queue.splice(0))]);
}

function completeRun(session, status, { verified = null, error = null } = {}) {
  const run = session.run;
  if (run.sub) {
    const reason = error ?? errorInfo(status, `The run ended first (${status}).`);
    append(
      session,
      tagged(
        run,
        run.sub.pending.map((p) =>
          E.toolCompleted({
            call_id: p.call.call_id,
            ok: false,
            output: reason.message,
            error: reason,
          }),
        ),
      ),
    );
    endDelegation(session, reason);
  }
  append(session, [
    E.runCompleted({
      run_id: run.id,
      status,
      final_text: status === "completed" ? run.finalText : "",
      verified,
      steps: run.steps + run.delegated,
      usage: run.usage,
      duration_ms: elapsed(run.started),
      error,
    }),
  ]);
  session.run = null;
  session.cancelRequested = false;
}

/** Stream `text` as deltas. Returns why it stopped early, or null when all of it was sent. */
async function stream(session, call_id, kind, text) {
  let sent = "";
  for (const chunk of text.match(/[\s\S]{1,5}/g) ?? []) {
    publish(session, kind, call_id, chunk);
    sent += chunk;
    await pause(session, CHUNK_MS);
    while (holdAfter !== null && sent.split("\n\n").length > holdAfter) {
      if (session.dead || session.cancelRequested || interrupted(session)) break;
      await pause(session, Number.POSITIVE_INFINITY);
    }
    if (session.dead || session.cancelRequested) return "cancelled";
    if (interrupted(session)) return "interrupted";
  }
  return null;
}

function releaseStreams() {
  holdAfter = null;
  for (const session of sessions.values()) signal(session);
}

function releaseTools() {
  toolsHeld = false;
  for (const session of sessions.values()) signal(session);
}

/**
 * The model call's wait for a slot, in ms. Every third call waits for a moment, and one that
 * `!queue` holds until POST /__mock/free-slots, or until it is stopped.
 */
async function waitForSlot(session, call_id, ahead) {
  if (ahead === undefined && session.modelCalls % 3 !== 1) return 0;
  publish(session, "status", call_id, "queued", ahead ?? 0);
  if (ahead === undefined) {
    await pause(session, 700);
    return 700;
  }
  const began = Date.now();
  session.slotHeld = true;
  while (session.slotHeld && !session.dead && !session.cancelRequested && !interrupted(session)) {
    await pause(session, Number.POSITIVE_INFINITY);
  }
  session.slotHeld = false;
  return elapsed(began);
}

/** The pause before the next model call, which lasts until POST /__mock/model-back or a stop. */
async function waitForServer(session) {
  session.comingCall = nextId("mc");
  publish(session, "status", session.comingCall, "retrying");
  session.serverAway = true;
  while (session.serverAway && !session.dead && !session.cancelRequested) {
    await pause(session, Number.POSITIVE_INFINITY);
  }
  session.serverAway = false;
  publish(session, "status", session.comingCall, session.cancelRequested ? "done" : "started");
}

/** Records what the session is offered beyond the built-in tools, when that has changed. */
function recordOffer(session) {
  const offer = offeredTools(session.config, offers.mcp);
  const last = session.events.findLast(({ data }) => data.type === "tools.offered")?.data;
  if (!offer && !last) return;
  const next = E.toolsOffered(offer ?? { tools: [], unavailable: {} });
  if (JSON.stringify(next) !== JSON.stringify(last)) append(session, [next]);
}

async function modelStep(session) {
  const run = session.run;
  const talk = talking(run);
  // Before the first answer of a session with memory on: the notes of earlier sessions. A
  // sub-agent comes after that answer, so it is shown none.
  const due =
    session.config.features.memory &&
    !session.events.some(({ data }) => ["memory.shown", "model.completed"].includes(data.type));
  const shown = due ? notes.shown() : [];
  if (shown.length > 0) append(session, [E.memoryShown(shown)]);
  // The session is briefed once, and every sub-agent once.
  const briefed = run.sub ?? session;
  if (!briefed.briefed) {
    briefed.briefed = true;
    if (session.config.features.env_brief) {
      const call = { call_id: nextId("tc"), name: "list_files", args: { path: ".", depth: 2 } };
      append(session, tagged(run, [E.toolRequested({ call, origin: "harness", rule: "harness" })]));
      await execute(session, call);
      if (session.cancelRequested) return;
    }
  }
  const midRun = session.queue.filter((message) => message.delivery !== "after_turn");
  if (midRun.length > 0 && !run.sub) {
    session.queue = session.queue.filter((message) => message.delivery === "after_turn");
    append(session, deliver(session, midRun));
  }

  // As the server: before a run's first model call, when it differs from the record before.
  if (!run.sub && run.steps === 0) recordOffer(session);

  const step = talk.script.shift() ?? { text: "Done." };
  const call_id = session.comingCall ?? nextId("mc");
  session.comingCall = null;
  const model = MODELS.find((m) => m.name === session.config.model) ?? MODELS[0];
  const prompt = Math.round(session.context);
  const enforced = session.config.features.protocol !== "native";
  if (step.forced) {
    const note =
      "You are repeating yourself. No tools are available in your next step. Give your final answer now.";
    const stalled = E.guardIntervened("stall", note, { trigger: 2, final_only: true });
    append(session, tagged(run, [stalled]));
  }
  append(
    session,
    tagged(run, [
      E.modelRequested({
        call_id,
        run_id: run.id,
        step: talk.steps + 1,
        endpoint: model.name,
        model: model.model,
        protocol: enforced ? "json" : "native",
        enforced,
        est_prompt_tokens: Math.round(prompt * 1.04),
        grounded_params: enforced && session.config.features.grounding === "constrain" ? 2 : 0,
      }),
    ]),
  );

  if (step.away) {
    const reason = `The model server ${model.name} is unreachable: connection refused.`;
    append(session, tagged(run, [E.modelFailed(call_id, errorInfo("connection", reason, true))]));
    talk.script.unshift({ ...step, away: false });
    await waitForServer(session);
    return;
  }

  const began = Date.now();
  session.modelCalls += 1;
  const queue_ms = await waitForSlot(session, call_id, step.ahead);
  let stopped = session.cancelRequested ? "cancelled" : interrupted(session) ? "interrupted" : null;
  if (queue_ms > 0 && !stopped) publish(session, "status", call_id, "started");
  const ttft_ms = 260;
  if (!stopped) await pause(session, ttft_ms);
  stopped ??= await stream(session, call_id, "reasoning", step.reasoning ?? "");
  stopped ??= await stream(session, call_id, "text", step.text ?? "");
  settle(session, call_id);
  if (session.dead) return;
  if (stopped) {
    const error =
      stopped === "interrupted"
        ? errorInfo("interrupted", "A new message interrupted this model call.")
        : errorInfo("cancelled", "The run was cancelled during this model call.");
    append(session, tagged(run, [E.modelFailed(call_id, error)]));
    if (stopped === "interrupted") talk.script.unshift(step);
    return;
  }
  if (step.fail) {
    const error = errorInfo("model_unavailable", step.fail);
    append(session, tagged(run, [E.modelFailed(call_id, error)]));
    if (run.sub) {
      endDelegation(session, errorInfo(error.kind, `The sub-agent failed: ${error.message}`));
    } else completeRun(session, "failed", { error });
    return;
  }
  publish(session, "status", call_id, "done");

  const calls = (step.calls ?? []).map((raw) => {
    // The mock's harness knows nothing of `delegate`, which only a session with sub-agents has,
    // nor of the tools of the MCP servers.
    const unchecked =
      (raw.name === "delegate" && session.config.features.subagents) ||
      isMcpTool(session.config, raw.name);
    const checked = unchecked
      ? { name: raw.name, args: raw.args, repairs: [], invalid: null }
      : validateCall(session.workspace, raw.name, raw.args, session.config.features);
    const call = { call_id: nextId("tc"), name: checked.name, args: checked.args };
    return { call, repairs: checked.repairs, invalid: checked.invalid };
  });
  const reasoning = step.reasoning ?? "";
  const text = step.text ?? "";
  const usage = {
    prompt_tokens: prompt,
    completion_tokens: tokens(reasoning + text + JSON.stringify(calls.map((c) => c.call.args))),
    cached_tokens: session.lastPrompt,
  };
  const cache = session.lastPrompt === 0 ? "miss" : "hit";
  const pending = calls.map((proposed) => ({
    ...proposed,
    ...decide(session, proposed),
    resolution: null,
    asked: false,
  }));
  append(
    session,
    tagged(run, [
      E.modelCompleted({
        call_id,
        text,
        reasoning,
        calls,
        finish_reason: step.cut ? "length" : undefined,
        usage,
        timing: { queue_ms, ttft_ms, total_ms: elapsed(began) },
        slot: [...session.id].reduce((sum, ch) => sum + ch.charCodeAt(0), 0) % (model.slots ?? 1),
        cache,
      }),
      ...pending.map((p) =>
        E.toolRequested({
          call: p.call,
          model_call_id: call_id,
          repairs: p.repairs,
          invalid: p.invalid,
          decision: p.decision,
          rule: p.rule,
        }),
      ),
    ]),
  );
  session.lastPrompt = prompt;
  session.context += usage.completion_tokens;
  talk.steps += 1;
  if (run.sub) run.delegated += 1;
  for (const key of Object.keys(usage)) run.usage[key] += usage[key];
  talk.pending.push(...pending);
  talk.answered = calls.length === 0;
  talk.finalText = text;
}

async function handleCall(session, pending) {
  const run = session.run;
  const talk = talking(run);
  const { call } = pending;
  const close = (error) => {
    talk.pending.shift();
    session.context += tokens(error.message);
    append(
      session,
      tagged(run, [
        E.toolCompleted({ call_id: call.call_id, ok: false, output: error.message, error }),
      ]),
    );
  };
  if (pending.invalid) return close(pending.invalid);
  if (pending.decision === "deny") {
    const why =
      pending.rule === "protected_path"
        ? "writes under .singletree/ are never allowed"
        : "this session is read-only";
    return close(errorInfo("denied", `${call.name} is not allowed: ${why}.`));
  }
  if (pending.decision === "ask" && !pending.resolution) {
    const fresh = talk.pending.filter((p) => p.decision === "ask" && !p.resolution && !p.asked);
    append(
      session,
      tagged(
        run,
        fresh.map((p) => {
          p.asked = true;
          return E.approvalRequested(p.call.call_id, summarize(p.call));
        }),
      ),
    );
    session.waiting = true;
    const since = Date.now();
    await pause(session, Number.POSITIVE_INFINITY);
    session.waiting = false;
    run.started += Date.now() - since; // time spent waiting for a person is not the run's time
    return;
  }
  if (pending.resolution?.decision === "deny") {
    const note = pending.resolution.note ? ` Note: ${pending.resolution.note}` : "";
    close(errorInfo("denied", `The user denied this ${call.name} call.${note}`));
    talk.script = [
      {
        text: "I did not make the change because the call was denied. Tell me if you want a different approach.",
      },
    ];
    return;
  }
  talk.pending.shift();
  if (call.name !== "delegate") return execute(session, call);
  if (run.sub) {
    const message = "A sub-agent cannot delegate. Do the task yourself with the other tools.";
    const error = errorInfo("no_nesting", message);
    append(session, tagged(run, [E.toolCompleted({ call_id: call.call_id, ok: false, error })]));
    return;
  }
  append(session, [E.toolStarted(call.call_id, 1)]);
  run.sub = {
    id: call.call_id,
    began: Date.now(),
    script: plan(String(call.args.task ?? "")),
    pending: [],
    steps: 0,
    answered: false,
    finalText: "",
    briefed: false,
  };
}

/** tool.started, the tool itself, tool.completed, and a snapshot after a mutating tool. */
async function execute(session, call) {
  // The tag is the call's: a stop can end the delegation while the tool runs.
  const tag = tagOf(session.run);
  const record = (data) => append(session, [{ ...data, ...tag }]);
  record(E.toolStarted(call.call_id, 1));
  const began = Date.now();
  let result;
  if (call.name === "run") {
    result = await shell(session, call);
  } else if (isMcpTool(session.config, call.name)) {
    await pause(session, 60);
    result = session.cancelRequested ? null : mcpTool(call.name, call.args);
  } else if (["web_search", "web_fetch", "remember", "recall", "forget"].includes(call.name)) {
    await pause(session, 60);
    while (toolsHeld && !session.dead && !session.cancelRequested) {
      await pause(session, Number.POSITIVE_INFINITY);
    }
    if (session.cancelRequested) result = null;
    else if (call.name.startsWith("web_")) result = webTool(call.name, call.args);
    else result = notes.tool(call.name, call.args, session.id);
  } else {
    await pause(session, 60);
    result = session.cancelRequested ? null : runTool(session.workspace, call.name, call.args);
  }
  settle(session, call.call_id);
  if (session.dead) return;
  if (session.cancelRequested) {
    const error = errorInfo("cancelled", "The run was cancelled while this tool was running.");
    record(
      E.toolCompleted({
        call_id: call.call_id,
        ok: false,
        output: result?.output ?? "",
        error,
        duration_ms: elapsed(began),
      }),
    );
    return;
  }
  const clipped = clip(session, call.call_id, result.output);
  session.context += tokens(clipped.output);
  record(
    E.toolCompleted({ call_id: call.call_id, ...result, ...clipped, duration_ms: elapsed(began) }),
  );
  if (changesFiles(call.name) && session.config.features.snapshots) {
    snapshot(session, call.call_id, tag);
  }
}

async function shell(session, call) {
  const { chunks, exit_code } = planCommand(call.args.command);
  const limit = (call.args.timeout_s ?? session.config.budgets.tool_timeout_s) * 1000;
  let output = "";
  let spent = 0;
  for (const chunk of chunks) {
    output += chunk.text;
    await pause(session, chunk.ms);
    spent += chunk.ms;
    if (session.dead || session.cancelRequested)
      return { ok: false, output, error: null, refs: [] };
    if (spent >= limit) {
      const error = errorInfo("timeout", `The command was stopped after ${limit / 1000} s.`);
      return { ok: false, output, error, refs: [] };
    }
  }
  if (exit_code === 0) return { ok: true, output, error: null, refs: [] };
  return {
    ok: false,
    output,
    error: errorInfo("exit_code", `The command exited with code ${exit_code}.`),
    refs: [],
  };
}

/** Long outputs keep their head and tail; the full text goes to a workspace file. */
function clip(session, call_id, output) {
  const max = session.config.budgets.max_tool_output_chars;
  if (output.length <= max) return { output, truncated: false, full_output_path: null };
  const full_output_path = `.singletree/outputs/${call_id}.txt`;
  session.workspace.set(full_output_path, output);
  const half = Math.floor(max / 2);
  const cut = output.length - 2 * half;
  const note = `\n[... ${cut} characters cut; the full output is in ${full_output_path} ...]\n`;
  return {
    output: output.slice(0, half) + note + output.slice(-half),
    truncated: true,
    full_output_path,
  };
}

function snapshot(session, call_id, tag = {}) {
  let size = 0;
  for (const content of session.workspace.values()) size += content.length;
  if (size > SNAPSHOT_MAX_CHARS) {
    append(session, [{ ...E.workspaceSnapshotted(null, call_id, 0, "too_large"), ...tag }]);
    return;
  }
  const id = `snap_${session.id.slice(4)}_${String(session.snapshots.size + 1).padStart(2, "0")}`;
  const frozen = new Map(session.workspace);
  const previous = session.lastSnapshot ? session.snapshots.get(session.lastSnapshot) : null;
  session.snapshots.set(id, frozen);
  session.lastSnapshot = id;
  const changed = diffWorkspaces(previous, frozen).length;
  append(session, [{ ...E.workspaceSnapshotted(id, call_id, changed), ...tag }]);
}

/** Rule 5: the model asked for nothing, so run the completion checks or accept the answer. */
async function finish(session) {
  const run = session.run;
  if (run.checks.length === 0 || !session.config.features.verify_completion) {
    return completeRun(session, "completed");
  }
  const failures = [];
  for (const check of run.checks) {
    await pause(session, 500);
    if (session.dead || session.cancelRequested) return;
    const ok = !/\bfail/i.test(check.command);
    const output = ok
      ? `$ ${check.command}\nok\n`
      : `$ ${check.command}\nFAILED: the check exited with code 1\n`;
    append(session, [
      E.checkCompleted({ name: check.name, ok, exit_code: ok ? 0 : 1, output, duration_ms: 500 }),
    ]);
    if (!ok) failures.push({ check, output });
  }
  if (failures.length === 0) return completeRun(session, "completed", { verified: true });
  if (run.rounds >= session.config.budgets.max_check_rounds) {
    return completeRun(session, "completed", { verified: false });
  }
  run.rounds += 1;
  const [{ check, output }] = failures;
  const note = `The completion check \`${check.name}\` failed (exit code 1), so the task is not finished:\n\n${output}\nFix the cause and finish again.`;
  append(session, [
    E.guardIntervened("check_failed", note, {
      check: check.name,
      round: run.rounds,
      max_rounds: session.config.budgets.max_check_rounds,
    }),
  ]);
  session.context += tokens(note);
  run.script = [
    {
      reasoning: `The check ${check.name} failed, so my answer was wrong. Looking again.`,
      text: `I looked at the failing check \`${check.name}\` again and I believe the cause is addressed now.`,
    },
  ];
  run.answered = false;
}

// ---------------------------------------------------------------------------- HTTP

const CORS = {
  "access-control-allow-origin": "*",
  "access-control-allow-headers": "Authorization, Content-Type, Last-Event-ID",
  "access-control-allow-methods": "GET, POST, PATCH, DELETE, OPTIONS",
  "access-control-expose-headers": "Retry-After",
  "access-control-max-age": "600",
};

class HttpError extends Error {
  constructor(status, kind, message, headers = {}) {
    super(message);
    this.status = status;
    this.kind = kind;
    this.headers = headers;
  }
}

const admin = createAdmin(HttpError);
const notes = createNotes(HttpError);
const signIn = createSignIn(HttpError);

/** Set by POST /__mock/overload: how many more requests to which path are turned away. */
let overload = { count: 0, retry_after: 1, path: "" };

const invalid = (message) => new HttpError(422, "invalid_request", message);
const unauthorized = () =>
  new HttpError(401, "unauthorized", "send a valid API key as 'Authorization: Bearer <key>'", {
    "WWW-Authenticate": "Bearer",
  });

/** Ends every stream with the frame of a request that shows nobody, and counts them. */
function refuseStreams() {
  const { kind, message } = unauthorized();
  const body = JSON.stringify({ error: { kind, message } });
  let ended = 0;
  for (const session of sessions.values()) {
    for (const stream of session.streams) {
      stream.end(`event: error\ndata: ${body}\n\n`);
      ended += 1;
    }
  }
  return ended;
}

function send(res, status, body, headers = {}) {
  if (body === undefined) {
    res.writeHead(status, { ...CORS, ...headers });
    res.end();
    return;
  }
  const text = typeof body === "string" ? body : JSON.stringify(body);
  const type = typeof body === "string" ? "text/plain; charset=utf-8" : "application/json";
  res.writeHead(status, { "content-type": type, "cache-control": "no-store", ...CORS, ...headers });
  res.end(text);
}

async function readJson(req) {
  const chunks = [];
  let size = 0;
  for await (const chunk of req) {
    size += chunk.length;
    if (size > 2_000_000)
      throw new HttpError(413, "body_too_large", "The request body is too large.");
    chunks.push(chunk);
  }
  if (size === 0) return {};
  try {
    const body = JSON.parse(Buffer.concat(chunks).toString("utf8"));
    if (typeof body !== "object" || body === null || Array.isArray(body))
      throw new Error("not an object");
    return body;
  } catch {
    throw invalid("The request body must be a JSON object.");
  }
}

function find(id) {
  const session = sessions.get(id);
  if (!session) throw new HttpError(404, "not_found", `There is no session ${id}.`);
  return session;
}

function filesAt(session, snapshotId) {
  if (!snapshotId) return session.workspace;
  const files = session.snapshots.get(snapshotId);
  if (!files)
    throw new HttpError(404, "not_found", `There is no snapshot ${snapshotId} in this session.`);
  return files;
}

function listSessions(query) {
  const limit = Math.min(Math.max(Number(query.get("limit") ?? 50) || 50, 1), 200);
  const all = [...sessions.values()].sort(
    (a, b) => b.created_at.localeCompare(a.created_at) || b.id.localeCompare(a.id),
  );
  const before = query.get("before");
  const from = before ? all.findIndex((session) => session.id === before) + 1 : 0;
  const page = all.slice(from, from + limit);
  const more = from + limit < all.length;
  return { sessions: page.map(record), next_before: more ? page.at(-1).id : null };
}

async function createSession(req) {
  const body = await readJson(req);
  const config = mergeConfig(body.config ?? {});
  if (!MODELS.some((model) => model.name === config.model))
    throw invalid(`There is no model named ${config.model}.`);
  if (config.features.web && !offers.web.fetch && !offers.web.search) {
    throw invalid(
      "config.features.web: this server has no web tools; its operator turns them on with web.fetch or web.search_url",
    );
  }
  if (config.features.memory && !offers.memory)
    throw invalid("config.features.memory: memory is off on this server");
  const servers = offers.mcp.map(({ name }) => name);
  const missing = (config.features.mcp ?? []).filter((name) => !servers.includes(name));
  if (missing.length > 0) {
    const named = missing.map((name) => `'${name}'`).join(", ");
    throw invalid(
      `config.features.mcp: no MCP server is named ${named}; configured servers: ${servers.join(", ") || "none"}`,
    );
  }
  const session = newSession({
    id: nextId("ses"),
    title: typeof body.title === "string" ? body.title : "",
    config,
    workspace: new Map(Object.entries(STARTER_FILES)),
  });
  append(session, [E.sessionCreated(config)]);
  // The starter files are in the workspace before any call: the log records them, as it does
  // every later change.
  if (config.features.snapshots) snapshot(session, null);
  sessions.set(session.id, session);
  return record(session);
}

async function postMessage(session, req) {
  const body = await readJson(req);
  if (typeof body.text !== "string" || body.text.trim() === "")
    throw invalid("text must be a non-empty string.");
  if (body.text.length > MAX_MESSAGE_CHARS) {
    throw new HttpError(
      413,
      "message_too_large",
      `A message can be at most ${MAX_MESSAGE_CHARS} characters.`,
    );
  }
  const delivery = body.delivery ?? "after_turn";
  if (!["after_turn", "next_step", "interrupt"].includes(delivery))
    throw invalid("delivery is not a known mode.");
  const checks = body.checks ?? [];
  if (
    !Array.isArray(checks) ||
    checks.some((c) => typeof c?.name !== "string" || typeof c?.command !== "string")
  ) {
    throw invalid("checks must be a list of {name, command}.");
  }
  if (checks.length > MAX_CHECKS) {
    throw invalid(
      `body.checks: ${checks.length} checks are over this server's limit of ${MAX_CHECKS}`,
    );
  }
  const message_id =
    typeof body.message_id === "string" && body.message_id ? body.message_id : nextId("msg");
  const known = session.messageSeqs.get(message_id);
  if (known !== undefined) return { message_id, seq: known };
  const [event] = append(session, [E.userMessage(message_id, body.text, delivery, checks)]);
  session.messageSeqs.set(message_id, event.seq);
  session.queue.push(event.data);
  if (session.driving) signal(session);
  else setTimeout(() => drive(session), 150 / SPEED);
  return { message_id, seq: event.seq };
}

async function postApproval(session, req) {
  const body = await readJson(req);
  if (body.decision !== "allow" && body.decision !== "deny")
    throw invalid("decision must be allow or deny.");
  const scope = body.scope ?? "once";
  if (scope !== "once" && scope !== "session") throw invalid("scope must be once or session.");
  // A call of the agent or of its sub-agent.
  const waiting = [...(session.run?.pending ?? []), ...(session.run?.sub?.pending ?? [])];
  const pending = waiting.find((p) => p.call.call_id === body.call_id && p.asked && !p.resolution);
  if (!pending)
    throw new HttpError(409, "not_pending", `No approval is pending for call ${body.call_id}.`);
  const note = typeof body.note === "string" ? body.note : "";
  pending.resolution = { decision: body.decision, note };
  const [event] = append(session, [E.approvalResolved(body.call_id, body.decision, scope, note)]);
  if (body.decision === "allow" && scope === "session") {
    session.grants.add(pending.call.name);
    for (const other of waiting) {
      if (other.call.name === pending.call.name && other.decision === "ask" && !other.resolution) {
        other.resolution = { decision: "allow", note: "" };
      }
    }
  }
  signal(session);
  return { seq: event.seq };
}

/** Like the server, a cancel with nothing in progress leaves no event behind. */
function postCancel(session) {
  if (!session.run && session.queue.length === 0) return { seq: session.events.length };
  const [event] = append(session, [E.cancelRequested("user")]);
  if (session.run) {
    session.cancelRequested = true;
    signal(session);
  }
  return { seq: event.seq };
}

/**
 * The server's fork rule: where a fork at `at_seq` ends and the record of the workspace it starts
 * from (null when nothing had changed the workspace yet), or null when the log has no record of
 * the files as they were at that point. A mutating call changes the workspace from its
 * `tool.started` on, and its `workspace.snapshotted` follows its `tool.completed`. So a fork that
 * names the result of such a call is one event longer and starts from that record, and one that
 * ends while the call is running, or after a call that left no record, has nothing to start from.
 */
function forkPoint(events, at_seq) {
  const names = new Map();
  let recorded = null;
  let changing = null;
  let completed = false;
  for (const { data } of events.slice(0, at_seq)) {
    switch (data.type) {
      case "tool.requested":
        names.set(data.call.call_id, data.call.name);
        break;
      case "tool.started":
        if (changesFiles(names.get(data.call_id))) {
          changing = data.call_id;
          completed = false;
        }
        break;
      case "tool.completed":
        if (data.call_id === changing) completed = true;
        break;
      case "workspace.snapshotted":
        recorded = data;
        changing = null;
        break;
    }
  }
  if (changing === null) return { seq: at_seq, recorded };
  const following = events[at_seq]?.data;
  if (completed && following?.type === "workspace.snapshotted" && following.call_id === changing)
    return { seq: at_seq + 1, recorded: following };
  return null;
}

const notRecorded = (whatHappened) =>
  new HttpError(
    409,
    "workspace_not_recorded",
    `${whatHappened}, so a fork from it could not have its files; fork from a point where the workspace was recorded`,
  );

async function postFork(parent, req) {
  const { at_seq } = await readJson(req);
  if (!Number.isInteger(at_seq) || at_seq < 1 || at_seq > parent.events.length) {
    throw invalid(`at_seq must be between 1 and ${parent.events.length}.`);
  }
  const point = forkPoint(parent.events, at_seq);
  if (point === null) {
    throw notRecorded(
      "a command had changed, or was changing, the workspace at that point and it was not recorded there",
    );
  }
  const { recorded } = point;
  if (recorded && recorded.snapshot_id === null) {
    const why = recorded.reason === "too_large" ? "was too large to record" : "failed to record";
    throw notRecorded(`the workspace ${why} at that point`);
  }
  const copied = parent.events.slice(1, point.seq);
  const snapshots = copied
    .filter((event) => event.data.type === "workspace.snapshotted")
    .map((event) => event.data.snapshot_id)
    .filter((id) => id !== null);
  const base = recorded ? parent.snapshots.get(recorded.snapshot_id) : parent.initial;
  const session = newSession({
    id: nextId("ses"),
    title: parent.title,
    config: parent.config,
    workspace: new Map(base),
    parent_id: parent.id,
    forked_at_seq: point.seq,
  });
  // Snapshot ids in the copied log keep working in the fork, so its files at an earlier point
  // can still be read.
  for (const id of snapshots) session.snapshots.set(id, new Map(parent.snapshots.get(id)));
  append(session, [E.sessionCreated(parent.config, parent.id, point.seq)]);
  for (const event of copied) session.events.push({ ...event, session_id: session.id });
  const startedCalls = fold(session);
  if (session.run) {
    const error = errorInfo("cancelled", "The session was forked while this tool was running.");
    append(session, [
      E.cancelRequested("fork"),
      ...startedCalls.map((call_id) => E.toolCompleted({ call_id, ok: false, error })),
    ]);
    session.cancelRequested = true;
  }
  sessions.set(session.id, session);
  drive(session);
  return record(session);
}

const MAX_FAMILY = 200;
const FIRST_MESSAGE_CHARS = 200;

/**
 * The first message sent after event `seq`, and how the run ended that answered it: the first one
 * to end after the message was delivered.
 */
function saidAfter(events, seq) {
  const later = events.filter((event) => event.seq > seq);
  const message = later.find(({ data }) => data.type === "user.message");
  const delivered = later.findIndex(
    ({ data }) => data.type === "message.delivered" && data.message_id === message?.data.message_id,
  );
  const run =
    delivered === -1
      ? undefined
      : later.slice(delivered).find(({ data }) => data.type === "run.completed");
  return { message, run: run ? { status: run.data.status, verified: run.data.verified } : null };
}

/** One session of a family: what was said in it is of its own part of the log. */
function member(session) {
  const { tenant_id: _tenant, config: _config, ...kept } = record(session);
  const { message, run } = saidAfter(session.events, session.forked_at_seq ?? 0);
  const parent = sessions.get(session.parent_id);
  return {
    ...kept,
    first_message: message?.data.text.slice(0, FIRST_MESSAGE_CHARS) ?? null,
    first_message_seq: message?.seq ?? null,
    first_run: run,
    left_run: parent ? saidAfter(parent.events, session.forked_at_seq).run : null,
  };
}

/**
 * The first session a session goes back to and every one forked from it, the fewest forks away
 * first. A session whose parent was deleted is a first one itself.
 */
function family(session) {
  let root = session;
  while (sessions.has(root.parent_id)) root = sessions.get(root.parent_id);
  const found = [];
  let generation = [root];
  while (generation.length > 0) {
    found.push(...generation);
    const parents = new Set(generation.map((one) => one.id));
    generation = [...sessions.values()]
      .filter((one) => parents.has(one.parent_id))
      .sort(
        (a, b) => a.forked_at_seq - b.forked_at_seq || a.created_at.localeCompare(b.created_at),
      );
  }
  const listed = found.slice(0, MAX_FAMILY).map(member);
  listed[0].parent_id = null;
  return { root_id: root.id, truncated: found.length > MAX_FAMILY, sessions: listed };
}

/** A finished session of `turns` short turns, for opening a long log. */
function longSession(turns, title) {
  const config = mergeConfig();
  const session = newSession({
    id: nextId("ses"),
    title,
    config,
    workspace: new Map(Object.entries(STARTER_FILES)),
  });
  append(session, [E.sessionCreated(config)]);
  snapshot(session, null);
  for (let turn = 1; turn <= turns; turn += 1) {
    const [message_id, run_id, call_id] = [nextId("msg"), nextId("run"), nextId("mc")];
    const text = `Answer ${turn} of ${turns}.`;
    const usage = {
      prompt_tokens: 400 + turn,
      completion_tokens: tokens(text),
      cached_tokens: 400,
    };
    const timing = { queue_ms: 0, ttft_ms: 200, total_ms: 600 };
    append(session, [
      E.userMessage(message_id, `Question ${turn} of ${turns}`),
      E.runStarted(run_id),
      E.messageDelivered(message_id),
      E.modelRequested({
        call_id,
        run_id,
        step: 1,
        model: MODELS[0].model,
        est_prompt_tokens: usage.prompt_tokens,
      }),
      E.modelCompleted({ call_id, text, usage, timing }),
      E.runCompleted({ run_id, status: "completed", final_text: text, steps: 1, usage }),
    ]);
  }
  fold(session);
  sessions.set(session.id, session);
  return session;
}

function openStream(session, req, res, query) {
  const cursor = Number(req.headers["last-event-id"] ?? query.get("after") ?? 0) || 0;
  res.writeHead(200, {
    "content-type": "text/event-stream",
    "cache-control": "no-cache, no-transform",
    connection: "keep-alive",
    "x-accel-buffering": "no",
    ...CORS,
  });
  for (const event of session.events) {
    if (event.seq > cursor) res.write(frame(event));
  }
  for (const delta of session.inflight.values()) res.write(deltaFrame(delta));
  session.streams.add(res);
  const ping = setInterval(() => res.write(": ping\n\n"), 15_000);
  res.on("close", () => {
    clearInterval(ping);
    session.streams.delete(res);
  });
}

const SESSION_ROUTE = /^\/v1\/sessions\/([^/]+)(?:\/(.+))?$/;

async function route(req, res) {
  const url = new URL(req.url, "http://mock");
  const { pathname: path, searchParams: query } = url;
  const method = req.method;
  if (method === "OPTIONS") return send(res, 204);
  if (method === "POST" && path === "/__mock/drop-streams") {
    let dropped = 0;
    for (const session of sessions.values()) {
      for (const stream of session.streams) {
        if (query.get("retry")) stream.end(`retry: ${query.get("retry")}\n\n`);
        else stream.destroy();
        dropped += 1;
      }
    }
    return send(res, 200, { dropped });
  }
  if (method === "POST" && path === "/__mock/hold-streams") {
    const { paragraphs } = await readJson(req);
    if (!Number.isInteger(paragraphs) || paragraphs < 1)
      throw invalid("paragraphs must be a whole number from 1.");
    holdAfter = paragraphs;
    return send(res, 200, { paragraphs });
  }
  if (method === "POST" && path === "/__mock/release-streams") {
    releaseStreams();
    return send(res, 200, {});
  }
  if (method === "POST" && path === "/__mock/offers") {
    offers = { ...offers, ...(await readJson(req)) };
    return send(res, 200, offers);
  }
  if (method === "POST" && path === "/__mock/notes") {
    return send(res, 200, notes.set(await readJson(req)));
  }
  if (method === "POST" && path === "/__mock/mcp-session") {
    return send(res, 201, record(load(mcpSession(seededAt))));
  }
  if (method === "POST" && path === "/__mock/web-session") {
    const session = load(webSession(seededAt));
    notes.add("A fixture that yields cleans up after the test.", "model", session.id);
    return send(res, 201, record(session));
  }
  if (method === "POST" && path === "/__mock/hold-tools") {
    toolsHeld = true;
    return send(res, 200, {});
  }
  if (method === "POST" && path === "/__mock/release-tools") {
    releaseTools();
    return send(res, 200, {});
  }
  if (method === "POST" && path === "/__mock/reset") {
    const { now } = await readJson(req);
    releaseStreams();
    releaseTools();
    offers = OFFERS;
    notes.reset(now);
    seed(now);
    admin.reset(now);
    signIn.reset();
    overload.count = 0;
    keyRevoked = false;
    return send(res, 200, { sessions: sessions.size });
  }
  if (method === "POST" && path === "/__mock/long-session") {
    const { turns = 500, title = "" } = await readJson(req);
    if (!Number.isInteger(turns) || turns < 1 || turns > 2000)
      throw invalid("turns must be a whole number from 1 to 2000.");
    return send(res, 201, record(longSession(turns, title || `A session of ${turns} turns`)));
  }
  if (method === "POST" && path === "/__mock/attempts") {
    return send(res, 201, { sessions: attemptSessions(seededAt).map(load).map(record) });
  }
  if (method === "POST" && path === "/__mock/delegation") {
    return send(res, 201, record(load(delegationSession(seededAt))));
  }
  if (method === "POST" && path === "/__mock/free-slots") {
    const held = [...sessions.values()].filter((session) => session.slotHeld);
    for (const session of held) {
      session.slotHeld = false;
      signal(session);
    }
    return send(res, 200, { freed: held.length });
  }
  if (method === "POST" && path === "/__mock/model-back") {
    for (const session of sessions.values()) {
      session.serverAway = false;
      signal(session);
    }
    return send(res, 200, {});
  }
  if (method === "POST" && path === "/__mock/revoke-key") {
    keyRevoked = true;
    return send(res, 200, { ended: refuseStreams() });
  }
  if (method === "POST" && path === "/__mock/oidc") {
    signIn.set(await readJson(req));
    return send(res, 200, {});
  }
  if (method === "POST" && path === "/__mock/end-sign-ins") {
    const { quietly } = await readJson(req);
    signIn.end();
    return send(res, 200, { ended: quietly ? 0 : refuseStreams() });
  }
  if (method === "POST" && path === "/__mock/overload") {
    overload = { count: 0, retry_after: 1, path: "", ...(await readJson(req)) };
    return send(res, 200, overload);
  }
  if (method === "POST" && path === "/__mock/admin") {
    return send(res, 200, admin.set(await readJson(req)));
  }
  if (!path.startsWith("/v1/"))
    throw new HttpError(404, "not_found", `No route ${method} ${path}.`);
  const provider = signIn.provider();
  const auth = provider ? "oidc" : keyRevoked ? "api_key" : "none";
  if (method === "GET" && path === "/v1/auth/config") return send(res, 200, { auth, provider });
  if (path.startsWith("/v1/auth/")) return send(res, ...signIn.answer(method, path, query, req));
  // Admin sign-ins have nothing to do with the API keys of the chat.
  if (path.startsWith("/v1/admin/")) {
    const body = method === "POST" ? await readJson(req) : null;
    const browser = provider ? { person: signIn.who(req) } : null;
    const asked = req.headers.authorization;
    const [status, answer] = admin.answer(method, path, query, asked, body, browser);
    return send(res, status, answer);
  }
  const keyed = req.headers.authorization === MOCK_KEY;
  const wrong = req.headers.authorization !== undefined && !keyed;
  if (keyRevoked && !keyed) throw unauthorized();
  // As the server: a wrong key is refused even with a good cookie.
  if (provider && !keyed && (wrong || !signIn.who(req))) throw unauthorized();
  if (overload.count > 0 && path.endsWith(overload.path)) {
    overload.count -= 1;
    throw new HttpError(503, "overloaded", "the server is overloaded", {
      "Retry-After": String(overload.retry_after),
    });
  }
  if (method === "GET" && path === "/v1/meta") {
    // What the mock keeps of why a server has no tools is not the server's to say.
    const mcp = offers.mcp.map(({ name, tools }) => ({ name, tools }));
    return send(res, 200, { ...META, ...offers, mcp, auth });
  }
  if (path === "/v1/memories" || path.startsWith("/v1/memories/")) {
    const body = method === "POST" ? await readJson(req) : null;
    const [status, answer] = notes.answer(method, path, query, body, offers.memory);
    return send(res, status, answer);
  }
  if (method === "GET" && path === "/v1/sessions") return send(res, 200, listSessions(query));
  if (method === "POST" && path === "/v1/sessions") return send(res, 201, await createSession(req));

  const match = SESSION_ROUTE.exec(path);
  if (!match) throw new HttpError(404, "not_found", `No route ${method} ${path}.`);
  const session = find(decodeURIComponent(match[1]));
  const action = `${method} ${match[2] ?? ""}`;
  switch (action) {
    case "GET ":
      return send(res, 200, record(session));
    case "PATCH ": {
      const { title } = await readJson(req);
      if (typeof title !== "string") throw invalid("title must be a string.");
      session.title = title;
      session.updated_at = new Date().toISOString();
      return send(res, 200, record(session));
    }
    case "DELETE ":
      retire(session);
      sessions.delete(session.id);
      return send(res, 204);
    case "POST messages":
      return send(res, 202, await postMessage(session, req));
    case "GET stream":
      return openStream(session, req, res, query);
    case "POST approvals":
      return send(res, 202, await postApproval(session, req));
    case "POST cancel":
      return send(res, 202, postCancel(session));
    case "POST fork":
      return send(res, 201, await postFork(session, req));
    case "GET family":
      return send(res, 200, family(session));
    case "GET files":
      return send(res, 200, { entries: dirEntries(filesAt(session, query.get("snapshot"))) });
    case "GET files/content": {
      const content = filesAt(session, query.get("snapshot")).get(query.get("path") ?? "");
      if (content === undefined)
        throw new HttpError(404, "not_found", `There is no file ${query.get("path")}.`);
      if (content.length > FILE_MAX_CHARS) {
        throw new HttpError(
          413,
          "file_too_large",
          `${query.get("path")} has ${content.length} characters; the limit is ${FILE_MAX_CHARS}`,
        );
      }
      return send(res, 200, content, { "content-type": "application/octet-stream" });
    }
    case "GET diff": {
      if (!query.get("to")) throw invalid("to is required.");
      const from = query.get("from") ? filesAt(session, query.get("from")) : null;
      return send(res, 200, { changes: diffWorkspaces(from, filesAt(session, query.get("to"))) });
    }
    default:
      throw new HttpError(404, "not_found", `No route ${method} ${path}.`);
  }
}

const server = http.createServer((req, res) => {
  route(req, res).catch((err) => {
    const known = err instanceof HttpError;
    if (!known) console.error(err);
    if (res.headersSent) return res.end();
    const kind = known ? err.kind : "internal";
    const headers = known ? err.headers : {};
    send(res, known ? err.status : 500, { error: { kind, message: err.message } }, headers);
  });
});

notes.reset();
seed();
admin.reset();
server.listen(PORT, "127.0.0.1", () => {
  console.log(`singletree mock on http://127.0.0.1:${PORT} (speed ${SPEED})`);
});
