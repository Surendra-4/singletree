// Pure pieces shared by the mock server and its fixtures: event constructors that always emit
// every field of `events.py` with its default, the six tools on an in-memory workspace, and the
// call validation a real step runner does (repair, then grounding against live paths). What the
// web and note tools answer is in web.mjs and notes.mjs.

import { createHash } from "node:crypto";

const DEFAULT_CONFIG = Object.freeze({
  model: "default",
  system_prompt: "",
  permission_mode: "auto",
  tools: null,
  features: Object.freeze({
    protocol: "auto",
    grounding: "constrain",
    repair: true,
    stall_guard: true,
    final_on_stall: true,
    repeat_guard: true,
    stall_hint: true,
    env_brief: true,
    full_listing: true,
    compaction: "elide_then_summarize",
    verify_completion: true,
    named_files: true,
    match_context: true,
    snapshots: true,
    web: false,
    memory: false,
    subagents: false,
  }),
  budgets: Object.freeze({
    max_steps: 40,
    max_tokens: 400_000,
    max_seconds: 1800,
    tool_timeout_s: 120,
    max_tool_output_chars: 12_000,
    max_check_rounds: 2,
    max_subagent_steps: 15,
  }),
  temperature: 0.2,
  seed: null,
});

export function mergeConfig(partial = {}) {
  return {
    ...DEFAULT_CONFIG,
    ...partial,
    features: { ...DEFAULT_CONFIG.features, ...partial.features },
    budgets: { ...DEFAULT_CONFIG.budgets, ...partial.budgets },
  };
}

const digest = (...parts) => createHash("sha256").update(parts.join("\u0000")).digest("hex");
export const tokens = (text) => Math.ceil(text.length / 3.5);
export const errorInfo = (kind, message, retryable = false) => ({ kind, message, retryable });
export const zeroUsage = () => ({ prompt_tokens: 0, completion_tokens: 0, cached_tokens: 0 });

// ---------------------------------------------------------------------------- events

const check = ({ name, command, timeout_s = 120 }) => ({ name, command, timeout_s });

export const E = {
  sessionCreated: (config, parent_id = null, forked_at_seq = null) => ({
    type: "session.created",
    config,
    parent_id,
    forked_at_seq,
  }),
  userMessage: (message_id, text, delivery = "after_turn", checks = []) => ({
    type: "user.message",
    message_id,
    text,
    delivery,
    checks: checks.map(check),
  }),
  messageDelivered: (message_id) => ({ type: "message.delivered", message_id }),
  memoryShown: (notes) => ({ type: "memory.shown", notes }),
  toolsOffered: ({ tools, unavailable }) => ({ type: "tools.offered", tools, unavailable }),
  runStarted: (run_id) => ({ type: "run.started", run_id }),
  modelRequested: ({
    call_id,
    run_id,
    step,
    endpoint = "default",
    model,
    protocol = "json",
    enforced = true,
    est_prompt_tokens,
    grounded_params = 0,
  }) => ({
    type: "model.requested",
    call_id,
    run_id,
    step,
    endpoint,
    model,
    protocol,
    enforced,
    system_digest: digest("system", endpoint),
    tools_digest: digest("tools", protocol),
    messages_digest: digest("messages", call_id, String(est_prompt_tokens)),
    est_prompt_tokens,
    grounded_params,
  }),
  modelCompleted: ({
    call_id,
    text = "",
    reasoning = "",
    calls = [],
    finish_reason = calls.length > 0 ? "tool_calls" : "stop",
    usage = zeroUsage(),
    timing = { queue_ms: 0, ttft_ms: null, total_ms: 0 },
    slot = null,
    cache = "n/a",
    raw = null,
    parse_error = null,
  }) => ({
    type: "model.completed",
    call_id,
    text,
    reasoning,
    calls,
    finish_reason,
    usage,
    timing,
    slot,
    cache,
    raw,
    parse_error,
  }),
  modelFailed: (call_id, error) => ({ type: "model.failed", call_id, error }),
  toolRequested: ({
    call,
    origin = "model",
    model_call_id = null,
    repairs = [],
    invalid = null,
    decision = "allow",
    rule = "",
  }) => ({ type: "tool.requested", call, origin, model_call_id, repairs, invalid, decision, rule }),
  approvalRequested: (call_id, summary) => ({ type: "approval.requested", call_id, summary }),
  approvalResolved: (call_id, decision, scope = "once", note = "") => ({
    type: "approval.resolved",
    call_id,
    decision,
    scope,
    note,
  }),
  toolStarted: (call_id, attempt = 1) => ({ type: "tool.started", call_id, attempt }),
  toolCompleted: ({
    call_id,
    ok,
    output = "",
    error = null,
    refs = [],
    duration_ms = 0,
    truncated = false,
    full_output_path = null,
  }) => ({
    type: "tool.completed",
    call_id,
    ok,
    output,
    error,
    refs,
    duration_ms,
    truncated,
    full_output_path,
  }),
  workspaceSnapshotted: (snapshot_id, call_id = null, files_changed = 0, reason = "") => ({
    type: "workspace.snapshotted",
    snapshot_id,
    call_id,
    files_changed,
    reason,
  }),
  contextCompacted: ({
    strategy,
    elided_call_ids = [],
    summary = null,
    summarized_upto_seq = null,
    tokens_before,
    tokens_after,
  }) => ({
    type: "context.compacted",
    strategy,
    elided_call_ids,
    summary,
    summarized_upto_seq,
    tokens_before,
    tokens_after,
  }),
  guardIntervened: (kind, note, detail = {}) => ({ type: "guard.intervened", kind, note, detail }),
  checkCompleted: ({ name, ok, exit_code = null, output = "", duration_ms = 0 }) => ({
    type: "check.completed",
    name,
    ok,
    exit_code,
    output,
    duration_ms,
  }),
  cancelRequested: (reason = "user") => ({ type: "cancel.requested", reason }),
  runCompleted: ({
    run_id,
    status,
    final_text = "",
    verified = null,
    steps = 0,
    usage = zeroUsage(),
    duration_ms = 0,
    error = null,
  }) => ({
    type: "run.completed",
    run_id,
    status,
    final_text,
    verified,
    steps,
    usage,
    duration_ms,
    error,
  }),
};

// ---------------------------------------------------------------------------- tools

const SPECS = {
  list_files: { required: [], fields: { path: "string", depth: "number" } },
  read_file: {
    required: ["path"],
    ref: "path",
    fields: { path: "string", start_line: "number", max_lines: "number" },
  },
  search: {
    required: ["pattern"],
    fields: { pattern: "string", path: "string", glob: "string", max_results: "number" },
  },
  write_file: { required: ["path", "content"], fields: { path: "string", content: "string" } },
  edit_file: {
    required: ["path", "old_text", "new_text"],
    ref: "path",
    fields: { path: "string", old_text: "string", new_text: "string", replace_all: "boolean" },
  },
  run: { required: ["command"], fields: { command: "string", timeout_s: "number" } },
};

/** The tools a session is offered only when its features ask for them. */
const ASKED_FOR = {
  web: {
    web_fetch: { required: ["url"], fields: { url: "string" } },
    web_search: { required: ["query"], fields: { query: "string", max_results: "number" } },
  },
  memory: {
    remember: { required: ["text"], fields: { text: "string" } },
    recall: { required: ["query"], fields: { query: "string" } },
    forget: { required: ["id"], fields: { id: "string" } },
  },
};

export const MUTATING = new Set(["write_file", "edit_file", "run", "remember", "forget"]);
/** They change the notes and no file, so no record of the files follows them. */
export const OUTSIDE_WORKSPACE = new Set(["remember", "forget"]);

const fail = (kind, message) => ({
  ok: false,
  output: message,
  error: errorInfo(kind, message),
  refs: [],
});

/** Workspace-relative POSIX path, "" for the root, null when it would leave the workspace. */
function cleanPath(path) {
  if (typeof path !== "string" || path.startsWith("/")) return null;
  const parts = [];
  for (const part of path.split("/")) {
    if (part === "" || part === ".") continue;
    if (part === "..") return null;
    parts.push(part);
  }
  return parts.join("/");
}

const escapes = (path) =>
  fail("path_escape", `The path ${JSON.stringify(path)} leaves the workspace.`);
const lineCount = (text) => (text === "" ? 0 : text.replace(/\n$/, "").split("\n").length);

function listFiles(ws, { path = ".", depth = 2 }) {
  const root = cleanPath(path);
  if (root === null) return escapes(path);
  const prefix = root === "" ? "" : `${root}/`;
  const seen = new Map();
  for (const file of ws.keys()) {
    if (!file.startsWith(prefix)) continue;
    const rel = file.slice(prefix.length).split("/");
    for (let i = 1; i <= Math.min(rel.length, depth); i++) {
      seen.set(prefix + rel.slice(0, i).join("/"), i < rel.length);
    }
  }
  if (seen.size === 0 && root !== "") return fail("not_found", `No such directory: ${root}`);
  const paths = [...seen.keys()].sort();
  return {
    ok: true,
    output: paths.map((p) => (seen.get(p) ? `${p}/` : p)).join("\n") || "(empty workspace)",
    error: null,
    refs: paths.map((p) => ({ kind: seen.get(p) ? "dir" : "file", value: p })),
  };
}

function readFile(ws, { path, start_line = 1, max_lines = 200 }) {
  const file = cleanPath(path);
  if (file === null) return escapes(path);
  const content = ws.get(file);
  if (content === undefined) return fail("not_found", `No such file: ${file}`);
  const lines = content.replace(/\n$/, "").split("\n");
  const first = Math.max(1, start_line);
  const shown = lines.slice(first - 1, first - 1 + max_lines);
  const numbered = shown.map((line, i) => `${String(first + i).padStart(4)}  ${line}`);
  const last = first + shown.length - 1;
  if (last < lines.length) numbered.push(`(lines ${first}-${last} of ${lines.length})`);
  return {
    ok: true,
    output: numbered.join("\n"),
    error: null,
    refs: [{ kind: "file", value: file }],
  };
}

function globToRegExp(glob) {
  const body = glob
    .replace(/[.+^${}()|[\]\\]/g, "\\$&")
    .replace(/\*\*\//g, "\u0001")
    .replace(/\*/g, "[^/]*")
    .replace(/\?/g, "[^/]")
    .replaceAll("\u0001", "(?:.*/)?");
  return new RegExp(glob.includes("/") ? `^${body}$` : `(?:^|/)${body}$`);
}

function search(ws, { pattern, path = ".", glob = null, max_results = 50 }) {
  const root = cleanPath(path);
  if (root === null) return escapes(path);
  let regex;
  try {
    regex = new RegExp(pattern);
  } catch (err) {
    return fail("invalid_arguments", `pattern is not a valid regular expression: ${err.message}`);
  }
  const prefix = root === "" ? "" : `${root}/`;
  const wanted = glob ? globToRegExp(glob) : null;
  const hits = [];
  const files = new Set();
  for (const file of [...ws.keys()].sort()) {
    if (file !== root && !file.startsWith(prefix)) continue;
    if (wanted && !wanted.test(file)) continue;
    for (const [i, line] of ws.get(file).split("\n").entries()) {
      if (hits.length >= max_results) break;
      if (!regex.test(line)) continue;
      hits.push(`${file}:${i + 1}: ${line.trim()}`);
      files.add(file);
    }
  }
  return {
    ok: true,
    output: hits.join("\n") || "No matches.",
    error: null,
    refs: [...files].map((value) => ({ kind: "file", value })),
  };
}

function writeFile(ws, { path, content }) {
  const file = cleanPath(path);
  if (file === null || file === "") return escapes(path);
  if (file.startsWith(".singletree/"))
    return fail("denied", "Writes under .singletree/ are not allowed.");
  const verb = ws.has(file) ? "Overwrote" : "Created";
  ws.set(file, content);
  return {
    ok: true,
    output: `${verb} ${file} (${lineCount(content)} lines).`,
    error: null,
    refs: [{ kind: "file", value: file }],
  };
}

function editFile(ws, { path, old_text, new_text, replace_all = false }) {
  const file = cleanPath(path);
  if (file === null) return escapes(path);
  if (file.startsWith(".singletree/"))
    return fail("denied", "Writes under .singletree/ are not allowed.");
  const content = ws.get(file);
  if (content === undefined) return fail("not_found", `No such file: ${file}`);
  const matches = old_text === "" ? 0 : content.split(old_text).length - 1;
  if (matches === 0) return fail("no_match", `old_text was not found in ${file} (0 matches).`);
  if (matches > 1 && !replace_all) {
    return fail(
      "ambiguous_match",
      `old_text matches ${matches} places in ${file}. Add surrounding lines so it matches once, or set replace_all.`,
    );
  }
  ws.set(
    file,
    replace_all
      ? content.replaceAll(old_text, new_text)
      : content.replace(old_text, () => new_text),
  );
  const noun = matches === 1 ? "occurrence" : "occurrences";
  return {
    ok: true,
    output: `Edited ${file}: replaced ${matches} ${noun}.`,
    error: null,
    refs: [{ kind: "file", value: file }],
  };
}

const SYNC_TOOLS = {
  list_files: listFiles,
  read_file: readFile,
  search,
  write_file: writeFile,
  edit_file: editFile,
};

/** Run one of the five instant tools. `run` is paced by the server from `planCommand`. */
export function runTool(workspace, name, args) {
  return SYNC_TOOLS[name](workspace, args);
}

/** What the canned shell prints for a command, as paced chunks, and how it exits. */
export function planCommand(command) {
  const head = { text: `$ ${command}\n`, ms: 30 };
  const sleep = /^\s*sleep\s+(\d+(?:\.\d+)?)\s*$/.exec(command);
  if (sleep) {
    const ticks = Math.ceil(Number(sleep[1]) * 10);
    return {
      chunks: [head, ...Array.from({ length: ticks }, () => ({ text: "", ms: 100 }))],
      exit_code: 0,
    };
  }
  if (/pytest/.test(command)) {
    // With the slow tests the run takes two minutes: time to look at an agent at work.
    const slow = /--runslow\b/.test(command) ? 1200 : 0;
    return {
      chunks: [
        head,
        ...Array.from({ length: slow }, () => ({ text: "", ms: 100 })),
        { text: ".....", ms: 420 },
        { text: `${" ".repeat(68)}[100%]\n`, ms: 120 },
        { text: "5 passed in 0.08s\n", ms: 40 },
      ],
      exit_code: 0,
    };
  }
  const exit = /\bexit\s+([1-9]\d*)\b/.exec(command);
  if (exit) return { chunks: [head, { text: "", ms: 150 }], exit_code: Number(exit[1]) };
  const echo = /^\s*echo\s+(.*)$/.exec(command);
  const line = echo ? echo[1].replace(/^(["'])(.*)\1$/, "$2") : "ok";
  return { chunks: [head, { text: `${line}\n`, ms: 180 }], exit_code: 0 };
}

// ---------------------------------------------------------------------------- call validation

function distance(a, b) {
  let row = Array.from({ length: b.length + 1 }, (_, j) => j);
  for (let i = 1; i <= a.length; i++) {
    const next = [i];
    for (let j = 1; j <= b.length; j++) {
      next[j] = Math.min(row[j] + 1, next[j - 1] + 1, row[j - 1] + (a[i - 1] === b[j - 1] ? 0 : 1));
    }
    row = next;
  }
  return row[b.length];
}

const nearest = (value, candidates) =>
  candidates
    .map((c) => ({ c, d: distance(value, c) }))
    .sort((x, y) => x.d - y.d || x.c.localeCompare(y.c));

function coerce(value, type) {
  if (typeof value === type) return value;
  if (
    type === "number" &&
    typeof value === "string" &&
    value.trim() !== "" &&
    !Number.isNaN(Number(value))
  ) {
    return Number(value);
  }
  if (type === "boolean" && (value === "true" || value === "false")) return value === "true";
  return undefined;
}

/**
 * Turn what the model wrote into a `ProposedCall` body: `{name, args, repairs, invalid}`.
 * `rawArgs` is an object, or a string when the model's JSON could not be parsed.
 */
export function validateCall(workspace, rawName, rawArgs, features = {}) {
  const repairs = [];
  let name = rawName;
  const specs = {
    ...SPECS,
    ...(features.web && ASKED_FOR.web),
    ...(features.memory && ASKED_FOR.memory),
  };
  const names = Object.keys(specs);
  if (!specs[name]) {
    const sameCase = names.find((t) => t.toLowerCase() === rawName.toLowerCase());
    const close = nearest(rawName.toLowerCase(), names).filter((n) => n.d <= 2);
    const fixed = sameCase ?? (close.length === 1 ? close[0].c : null);
    if (!fixed) {
      const invalid = errorInfo(
        "unknown_tool",
        `There is no tool named ${JSON.stringify(rawName)}. Tools: ${names.join(", ")}.`,
      );
      return {
        name: rawName,
        args: typeof rawArgs === "object" && rawArgs ? rawArgs : {},
        repairs,
        invalid,
      };
    }
    repairs.push(`tool name: ${rawName} -> ${fixed}`);
    name = fixed;
  }
  if (typeof rawArgs !== "object" || rawArgs === null || Array.isArray(rawArgs)) {
    const invalid = errorInfo("invalid_arguments", "The arguments are not a JSON object.");
    return { name, args: {}, repairs, invalid };
  }
  const spec = specs[name];
  const args = {};
  for (const [key, value] of Object.entries(rawArgs)) {
    const type = spec.fields[key];
    if (!type) {
      repairs.push(`arguments: dropped unknown key ${JSON.stringify(key)}`);
      continue;
    }
    if (value === null) continue;
    const fixed = coerce(value, type);
    if (fixed === undefined) {
      const invalid = errorInfo(
        "invalid_arguments",
        `${key} must be a ${type}, got ${JSON.stringify(value)}.`,
      );
      return { name, args: rawArgs, repairs, invalid };
    }
    if (fixed !== value)
      repairs.push(`arguments: ${key} ${JSON.stringify(value)} -> ${JSON.stringify(fixed)}`);
    args[key] = fixed;
  }
  for (const key of spec.required) {
    if (args[key] === undefined) {
      const invalid = errorInfo(
        "invalid_arguments",
        `${key} is required and must be a ${spec.fields[key]}.`,
      );
      return { name, args, repairs, invalid };
    }
  }
  if (spec.ref) {
    const given = cleanPath(args[spec.ref]) ?? args[spec.ref];
    if (!workspace.has(given)) {
      const ranked = nearest(given, [...workspace.keys()]);
      const within = ranked.filter((n) => n.d <= 2);
      if (within.length !== 1) {
        const shown = ranked
          .slice(0, 5)
          .map((n) => n.c)
          .join(", ");
        const invalid = errorInfo(
          "unknown_reference",
          `${spec.ref} ${JSON.stringify(given)} is not a file the workspace has shown. Nearest: ${shown}.`,
        );
        return { name, args, repairs, invalid };
      }
      repairs.push(
        `${spec.ref}: ${JSON.stringify(given)} -> ${JSON.stringify(within[0].c)} (closest live reference)`,
      );
      args[spec.ref] = within[0].c;
    }
  }
  return { name, args, repairs, invalid: null };
}

// ---------------------------------------------------------------------------- workspace views

export function dirEntries(workspace) {
  const entries = new Map();
  for (const [file, content] of workspace) {
    const parts = file.split("/");
    for (let i = 1; i < parts.length; i++) {
      const dir = parts.slice(0, i).join("/");
      entries.set(dir, { path: dir, is_dir: true, size: 0 });
    }
    entries.set(file, { path: file, is_dir: false, size: Buffer.byteLength(content) });
  }
  return [...entries.values()].sort((a, b) => (a.path < b.path ? -1 : 1));
}

/** `older` may be null, which means an empty workspace. */
export function diffWorkspaces(older, newer) {
  const before = older ?? new Map();
  const changes = [];
  for (const [path, content] of newer) {
    if (!before.has(path)) changes.push({ path, change: "added" });
    else if (before.get(path) !== content) changes.push({ path, change: "modified" });
  }
  for (const path of before.keys()) {
    if (!newer.has(path)) changes.push({ path, change: "deleted" });
  }
  return changes.sort((a, b) => (a.path < b.path ? -1 : 1));
}
