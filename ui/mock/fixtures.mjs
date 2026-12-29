// The seeded sessions. Each log is recorded by running the real mock tools against a workspace,
// so every edit in a log matches the snapshot taken after it and every diff is real.

import {
  diffWorkspaces,
  E,
  errorInfo,
  MUTATING,
  mergeConfig,
  OUTSIDE_WORKSPACE,
  runTool,
  tokens,
  zeroUsage,
} from "./harness.mjs";
import { MCP_SERVERS, mcpTool, offeredTools } from "./mcp.mjs";
import { webTool } from "./web.mjs";

const MINUTE = 60_000;

class Recorder {
  constructor({ id, title, config, files, minutesAgo, boot }) {
    this.id = id;
    this.title = title;
    this.config = mergeConfig(config);
    this.workspace = new Map(Object.entries(files));
    this.initial = new Map(this.workspace);
    this.boot = boot;
    this.clock = boot - minutesAgo * MINUTE;
    this.events = [];
    this.snapshots = new Map();
    this.lastSnapshot = null;
    this.ids = 0;
    this.context = 412;
    this.lastPrompt = 0;
    this.undelivered = [];
    this.run = null;
    this.parent = null;
    this.push(E.sessionCreated(this.config));
    // The mock gives a session files to start with, which no call made. The log says so, like
    // every other change of the workspace.
    if (this.workspace.size > 0 && this.config.features.snapshots) this.snapshot(null);
  }

  /** A fork of this session at event `seq`, with the files as they were recorded by then. */
  fork(id, seq, minutesAgo) {
    const { title, config, boot } = this;
    const fork = new Recorder({ id, title, config, files: {}, minutesAgo, boot });
    fork.parent = { id: this.id, seq };
    fork.events = [];
    fork.push(E.sessionCreated(this.config, this.id, seq));
    for (const event of this.events.slice(1, seq)) {
      fork.events.push({ ...event, session_id: id });
      if (event.data.type === "model.completed") {
        const { prompt_tokens, completion_tokens } = event.data.usage;
        fork.lastPrompt = prompt_tokens;
        fork.context = prompt_tokens + completion_tokens;
        if (fork.run) fork.run.steps += 1;
      } else if (event.data.type === "run.started") {
        fork.run = { id: event.data.run_id, steps: 0, usage: zeroUsage(), started: fork.clock };
      } else if (event.data.type === "run.completed") {
        fork.run = null;
      } else if (event.data.type === "workspace.snapshotted") {
        fork.lastSnapshot = event.data.snapshot_id;
        fork.snapshots.set(fork.lastSnapshot, this.snapshots.get(fork.lastSnapshot));
      }
    }
    fork.workspace = new Map(fork.snapshots.get(fork.lastSnapshot));
    return fork;
  }

  uid(prefix) {
    this.ids += 1;
    return `${prefix}_${this.id.slice(4)}_${String(this.ids).padStart(2, "0")}`;
  }

  push(data, ms = 0) {
    this.clock += ms;
    const ts = new Date(this.clock).toISOString();
    // What a sub-agent does is tagged with the call that started it: see `delegate`.
    const tagged = this.delegation ? { ...data, delegation: this.delegation } : data;
    this.events.push({ session_id: this.id, seq: this.events.length + 1, ts, data: tagged });
  }

  /**
   * Run a proposed `delegate` call: `work` records what the sub-agent does, on its own step
   * numbers, and its last answer is the call's result.
   */
  delegate(call, work) {
    this.push(E.toolStarted(call.call_id), 5);
    const began = this.clock;
    const { steps } = this.run;
    this.run.steps = 0;
    this.delegation = call.call_id;
    work();
    this.delegation = null;
    this.run.delegated = this.run.steps;
    this.run.steps = steps;
    const output = this.run.finalText;
    const duration_ms = this.clock - began;
    this.push(E.toolCompleted({ call_id: call.call_id, ok: true, output, duration_ms }), 8);
    this.context += tokens(output);
  }

  /** Move the clock, for a later turn in the same session. */
  at(minutesAgo) {
    this.clock = this.boot - minutesAgo * MINUTE;
  }

  user(text, { checks = [], delivery = "after_turn" } = {}) {
    const id = this.uid("msg");
    this.push(E.userMessage(id, text, delivery, checks));
    this.undelivered.push(id);
    this.context += tokens(text);
  }

  startRun() {
    this.run = {
      id: this.uid("run"),
      steps: 0,
      usage: zeroUsage(),
      started: this.clock,
      finalText: "",
    };
    this.push(E.runStarted(this.run.id), 180);
    for (const id of this.undelivered.splice(0)) this.push(E.messageDelivered(id));
  }

  brief() {
    const call = { call_id: this.uid("tc"), name: "list_files", args: { path: ".", depth: 2 } };
    this.push(E.toolRequested({ call, origin: "harness", rule: "harness" }), 4);
    this.exec(call, { ms: 14 });
  }

  /** One model call. Returns the tool calls it proposed, in order. */
  step({ reasoning = "", text = "", calls = [], ms = 2400, queue = 0, ttft = 310 }) {
    const callId = this.uid("mc");
    const prompt = Math.round(this.context);
    this.run.steps += 1;
    this.push(
      E.modelRequested({
        call_id: callId,
        run_id: this.run.id,
        step: this.run.steps,
        endpoint: this.config.model,
        model: "qwen2.5-coder-7b-instruct-q4_k_m",
        est_prompt_tokens: Math.round(prompt * 1.04),
        grounded_params: calls.some((c) => c.name === "read_file" || c.name === "edit_file")
          ? 1
          : 0,
      }),
      40,
    );
    const proposed = calls.map((c) => ({
      call: { call_id: this.uid("tc"), name: c.name, args: c.args },
      repairs: c.repairs ?? [],
      invalid: c.invalid ?? null,
    }));
    const usage = {
      prompt_tokens: prompt,
      completion_tokens: tokens(reasoning + text + JSON.stringify(calls.map((c) => c.args))),
      cached_tokens: this.lastPrompt,
    };
    this.push(
      E.modelCompleted({
        call_id: callId,
        text,
        reasoning,
        calls: proposed,
        usage,
        timing: { queue_ms: queue, ttft_ms: ttft, total_ms: ms },
        slot: 1,
        cache: this.lastPrompt > 0 ? "hit" : "miss",
      }),
      queue + ms,
    );
    this.lastPrompt = prompt;
    this.context += usage.completion_tokens;
    for (const key of Object.keys(usage)) this.run.usage[key] += usage[key];
    this.run.finalText = text;
    for (const [i, p] of proposed.entries()) {
      this.push(
        E.toolRequested({
          ...p,
          model_call_id: callId,
          decision: calls[i].decision ?? (p.invalid ? "deny" : "allow"),
          rule: calls[i].rule ?? (p.invalid ? "invalid" : this.config.permission_mode),
        }),
      );
    }
    return proposed.map((p) => p.call);
  }

  /**
   * Run a proposed call. One given its `output`, as every `run` command is, takes its result
   * from `given`; the rest really run.
   */
  exec(call, { ms = 40, ...given } = {}) {
    this.push(E.toolStarted(call.call_id), 5);
    const result =
      given.output !== undefined
        ? { ok: given.ok, output: given.output, error: given.error ?? null, refs: given.refs ?? [] }
        : runTool(this.workspace, call.name, call.args);
    if (given.ok !== undefined && result.ok !== given.ok) {
      throw new Error(
        `fixture ${this.id}: ${call.name} returned ok=${result.ok}: ${result.output}`,
      );
    }
    this.push(E.toolCompleted({ call_id: call.call_id, ...result, duration_ms: ms }), ms);
    this.context += tokens(result.output);
    const changes = MUTATING.has(call.name) && !OUTSIDE_WORKSPACE.has(call.name);
    if (changes && this.config.features.snapshots) this.snapshot(call.call_id);
  }

  /** Close a call that never ran: invalid after repair, or denied by the permission mode. */
  reject(call, error) {
    this.push(
      E.toolCompleted({ call_id: call.call_id, ok: false, output: error.message, error }),
      2,
    );
    this.context += tokens(error.message);
  }

  snapshot(callId) {
    const id = `snap_${this.id.slice(4)}_${String(this.snapshots.size + 1).padStart(2, "0")}`;
    const frozen = new Map(this.workspace);
    const previous = this.lastSnapshot ? this.snapshots.get(this.lastSnapshot) : null;
    this.snapshots.set(id, frozen);
    this.lastSnapshot = id;
    this.push(E.workspaceSnapshotted(id, callId, diffWorkspaces(previous, frozen).length), 12);
  }

  finish({ status = "completed", verified = null, error = null } = {}) {
    this.push(
      E.runCompleted({
        run_id: this.run.id,
        status,
        final_text: status === "completed" ? this.run.finalText : "",
        verified,
        steps: this.run.steps + (this.run.delegated ?? 0),
        usage: this.run.usage,
        duration_ms: this.clock - this.run.started,
        error,
      }),
      20,
    );
    this.run = null;
  }

  build(resume = null) {
    return {
      id: this.id,
      parent_id: this.parent?.id ?? null,
      forked_at_seq: this.parent?.seq ?? null,
      title: this.title,
      config: this.config,
      events: this.events,
      workspace: this.workspace,
      initial: this.initial,
      snapshots: this.snapshots,
      resume,
    };
  }
}

// ---------------------------------------------------------------------------- 1: date parser

const DATES_PY = `"""Parse dates written by people."""

from __future__ import annotations

from datetime import date


def parse_date(text: str) -> date:
    """Return the date written in \`text\`.

    Accepts ISO dates (2024-03-01) and day-first dates (25/12/2024, 25.12.2024).
    """
    parts = text.split("-")
    if len(parts) == 3:
        year, month, day = parts
        return date(int(year), int(month), int(day))
    day, month, year = text.split("/")
    return date(int(year), int(day), int(month))


def is_weekend(day: date) -> bool:
    return day.weekday() >= 5
`;

const TEST_DATES_PY = `from datetime import date

import pytest

from src.dates import is_weekend, parse_date


def test_iso():
    assert parse_date("2024-03-01") == date(2024, 3, 1)


def test_slashes_are_day_first():
    assert parse_date("25/12/2024") == date(2024, 12, 25)


def test_dots_are_day_first():
    assert parse_date("25.12.2024") == date(2024, 12, 25)


def test_rejects_garbage():
    with pytest.raises(ValueError, match="not a date"):
        parse_date("next tuesday")


def test_weekend():
    assert is_weekend(date(2024, 3, 2))
`;

const DATES_FILES = {
  "README.md": `# dateparse

Small helpers for parsing dates that people type.

## Usage

\`\`\`python
from src.dates import parse_date

parse_date("2024-03-01")
parse_date("25/12/2024")
\`\`\`

Run the tests with \`python -m pytest -q\`.
`,
  "pyproject.toml": `[project]
name = "dateparse"
version = "0.3.1"
requires-python = ">=3.11"

[tool.pytest.ini_options]
testpaths = ["tests"]
`,
  "src/__init__.py": "",
  "src/dates.py": DATES_PY,
  "tests/test_dates.py": TEST_DATES_PY,
};

const PYTEST_TWO_FAILED = `$ python -m pytest -q
..FF.                                                                    [100%]
=================================== FAILURES ===================================
___________________________ test_dots_are_day_first ____________________________

    def test_dots_are_day_first():
>       assert parse_date("25.12.2024") == date(2024, 12, 25)

tests/test_dates.py:17:
_ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _

text = '25.12.2024'

    def parse_date(text: str) -> date:
        parts = text.split("-")
        if len(parts) == 3:
            year, month, day = parts
            return date(int(year), int(month), int(day))
>       day, month, year = text.split("/")
E       ValueError: not enough values to unpack (expected 3, got 1)

src/dates.py:18: ValueError
_____________________________ test_rejects_garbage _____________________________

    def test_rejects_garbage():
        with pytest.raises(ValueError, match="not a date"):
>           parse_date("next tuesday")
E           AssertionError: Regex pattern did not match.
E            Regex: 'not a date'
E            Input: 'not enough values to unpack (expected 3, got 1)'

tests/test_dates.py:22: AssertionError
=========================== short test summary info ============================
FAILED tests/test_dates.py::test_dots_are_day_first - ValueError: not enough ...
FAILED tests/test_dates.py::test_rejects_garbage - AssertionError: Regex patt...
2 failed, 3 passed in 0.09s
`;

const PYTEST_ONE_FAILED = `...F.                                                                    [100%]
=================================== FAILURES ===================================
_____________________________ test_rejects_garbage _____________________________

    def test_rejects_garbage():
        with pytest.raises(ValueError, match="not a date"):
>           parse_date("next tuesday")
E           AssertionError: Regex pattern did not match.
E            Regex: 'not a date'
E            Input: 'not enough values to unpack (expected 3, got 1)'

tests/test_dates.py:22: AssertionError
=========================== short test summary info ============================
FAILED tests/test_dates.py::test_rejects_garbage - AssertionError: Regex patt...
1 failed, 4 passed in 0.08s
`;

const PYTEST_PASSED = `.....                                                                    [100%]
5 passed in 0.07s
`;

function datesSession(boot) {
  const r = new Recorder({
    id: "ses_dates01",
    title: "Fix the failing date parser test",
    files: DATES_FILES,
    minutesAgo: 14,
    boot,
  });
  r.user("The test suite is failing in tests/test_dates.py. Find out why and fix parse_date.", {
    checks: [{ name: "tests", command: "python -m pytest -q" }],
  });
  r.startRun();
  r.brief();

  const [readTests] = r.step({
    reasoning:
      "The failures are in tests/test_dates.py. Reading the tests first tells me what parse_date is supposed to accept.",
    text: "I'll start with the failing tests.",
    calls: [{ name: "read_file", args: { path: "tests/test_dates.py" } }],
    queue: 640,
    ms: 2100,
  });
  r.exec(readTests, { ms: 9, ok: true });

  const [find] = r.step({
    reasoning:
      "Five tests, all against parse_date and is_weekend. I need to find where parse_date is defined.",
    calls: [{ name: "search", args: { pattern: "parse_date", glob: "*.py" } }],
    ms: 1500,
  });
  r.exec(find, { ms: 21, ok: true });

  const [readSource] = r.step({
    reasoning: "It is defined in src/dates.py. Read it.",
    calls: [
      {
        name: "read_file",
        args: { path: "src/dates.py" },
        repairs: ["tool name: Read_File -> read_file", "arguments: removed a trailing comma"],
      },
    ],
    ms: 1300,
  });
  r.exec(readSource, { ms: 8, ok: true });

  const unknown = errorInfo(
    "unknown_reference",
    'path "src/date_utils.py" is not a file the workspace has shown. Nearest: src/dates.py, src/__init__.py, tests/test_dates.py.',
  );
  const [guess] = r.step({
    reasoning: "There may be shared helpers in a utils module that parse_date should be using.",
    calls: [{ name: "read_file", args: { path: "src/date_utils.py" }, invalid: unknown }],
    ms: 1100,
  });
  r.reject(guess, unknown);

  const [swap] = r.step({
    reasoning:
      "No such module, so everything is in src/dates.py. The slash branch unpacks day, month, year but then passes int(day) as the month. That is why 25/12/2024 fails: month 25 is out of range.",
    text: "The day-first branch passes the day where the month belongs. Fixing the argument order.",
    calls: [
      {
        name: "edit_file",
        args: {
          path: "src/dates.py",
          old_text:
            '    day, month, year = text.split("/")\n    return date(int(year), int(day), int(month))',
          new_text:
            '    day, month, year = text.split("/")\n    return date(int(year), int(month), int(day))',
        },
      },
    ],
    ms: 3900,
  });
  r.exec(swap, { ms: 12, ok: true });

  const [pytest] = r.step({
    reasoning: "Run the suite to see what is left.",
    calls: [{ name: "run", args: { command: "python -m pytest -q" } }],
    queue: 380,
    ms: 1200,
  });
  r.exec(pytest, {
    ms: 1840,
    ok: false,
    output: PYTEST_TWO_FAILED,
    error: errorInfo("exit_code", "The command exited with code 1."),
  });

  r.push(
    E.contextCompacted({
      strategy: "elide",
      elided_call_ids: [readTests.call_id, find.call_id],
      tokens_before: 11_840,
      tokens_after: 6_120,
    }),
    6,
  );
  r.context = 6_120;
  r.lastPrompt = 412;

  const [dots] = r.step({
    reasoning:
      "test_dots_are_day_first fails because 25.12.2024 has no slash to split on. Dots can be turned into slashes before parsing.",
    text: "Dotted dates never reach the day-first branch. Normalising the separators first.",
    calls: [
      {
        name: "edit_file",
        args: {
          path: "src/dates.py",
          old_text: '    parts = text.split("-")\n    if len(parts) == 3:',
          new_text:
            '    text = text.strip().replace(".", "/")\n    parts = text.split("-")\n    if len(parts) == 3:',
        },
      },
    ],
    ms: 3300,
  });
  r.exec(dots, { ms: 11, ok: true });

  r.step({
    text: "Both problems in `parse_date` are fixed: the day and month were swapped for slashed dates, and dotted dates such as `25.12.2024` are now accepted.",
    ms: 2600,
  });
  r.push(
    E.checkCompleted({
      name: "tests",
      ok: false,
      exit_code: 1,
      output: PYTEST_ONE_FAILED,
      duration_ms: 1710,
    }),
    1710,
  );
  r.push(
    E.guardIntervened(
      "check_failed",
      "The completion check `tests` failed (exit code 1), so the task is not finished:\n\n" +
        "FAILED tests/test_dates.py::test_rejects_garbage - AssertionError: Regex pattern did not match.\n" +
        " Regex: 'not a date'\n Input: 'not enough values to unpack (expected 3, got 1)'\n1 failed, 4 passed in 0.08s\n\n" +
        "Fix the cause and finish again.",
      { check: "tests", round: 1, max_rounds: 2 },
    ),
    3,
  );

  const [wrap] = r.step({
    reasoning:
      "I answered without running the suite again. test_rejects_garbage wants a ValueError whose message contains 'not a date'. The unpacking error has a different message, so I should catch it and raise my own.",
    text: "One test was still failing: bad input must raise `ValueError` with a message that says it is not a date.",
    calls: [
      {
        name: "edit_file",
        args: {
          path: "src/dates.py",
          old_text:
            '    day, month, year = text.split("/")\n    return date(int(year), int(month), int(day))',
          new_text:
            '    try:\n        day, month, year = text.split("/")\n        return date(int(year), int(month), int(day))\n    except ValueError:\n        raise ValueError(f"not a date: {text!r}") from None',
        },
      },
    ],
    ms: 4400,
  });
  r.exec(wrap, { ms: 13, ok: true });

  r.step({
    text: `## Fixed \`parse_date\`

All five tests in \`tests/test_dates.py\` pass now. There were three separate problems in \`src/dates.py\`:

1. **Day and month swapped.** The day-first branch built \`date(year, day, month)\`, so \`25/12/2024\` raised "month must be in 1..12".
2. **Dotted dates were not handled.** \`25.12.2024\` is now normalised to slashes before parsing, and surrounding spaces are stripped.
3. **Bad input raised the wrong message.** Anything that is not a date now raises:

\`\`\`python
raise ValueError(f"not a date: {text!r}") from None
\`\`\`

I did not touch \`is_weekend\` or the tests.`,
    ms: 5200,
  });
  r.push(
    E.checkCompleted({
      name: "tests",
      ok: true,
      exit_code: 0,
      output: PYTEST_PASSED,
      duration_ms: 1650,
    }),
    1650,
  );
  r.finish({ verified: true });

  r.at(5);
  r.user("Also add a changelog entry for this fix.");
  r.startRun();
  const [changelog] = r.step({
    reasoning:
      "There is no changelog in the workspace listing, so I will create CHANGELOG.md with an entry for 0.3.2.",
    calls: [
      {
        name: "write_file",
        args: {
          path: "CHANGELOG.md",
          content: `# Changelog

## 0.3.2

- Fixed \`parse_date\` swapping day and month for dates written as \`25/12/2024\`.
- \`parse_date\` now accepts dotted dates such as \`25.12.2024\`.
- Input that is not a date raises \`ValueError("not a date: ...")\`.
`,
        },
      },
    ],
    queue: 1120,
    ms: 3600,
  });
  r.exec(changelog, { ms: 10, ok: true });
  r.step({ text: "Added `CHANGELOG.md` with a 0.3.2 entry that lists the three fixes.", ms: 1500 });
  r.finish();
  return r.build();
}

// ---------------------------------------------------------------------------- 2: waiting on approval

const CLI_PY = `"""Command line entry point."""

import argparse

from .report import build_report


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="repostat")
    parser.add_argument("path", nargs="?", default=".")
    args = parser.parse_args(argv)
    report = build_report(args.path)
    print(report.as_text())
    return 0
`;

function cliSession(boot) {
  const r = new Recorder({
    id: "ses_cli02",
    title: "Add a --json flag to the CLI",
    config: { permission_mode: "ask" },
    files: {
      "README.md":
        "# repostat\n\nPrints a short report about a repository.\n\n    repostat [path]\n",
      "src/cli.py": CLI_PY,
      "src/report.py":
        'from dataclasses import asdict, dataclass\n\n\n@dataclass\nclass Report:\n    files: int\n    lines: int\n\n    def as_text(self) -> str:\n        return f"{self.files} files, {self.lines} lines"\n\n    def as_dict(self) -> dict[str, int]:\n        return asdict(self)\n\n\ndef build_report(path: str) -> Report:\n    return Report(files=0, lines=0)\n',
      "tests/test_cli.py":
        "from src.cli import main\n\n\ndef test_runs():\n    assert main([]) == 0\n",
    },
    minutesAgo: 41,
    boot,
  });
  r.user("Add a --json flag to the CLI that prints the report as JSON instead of text.");
  r.startRun();
  r.brief();
  const [read] = r.step({
    reasoning: "The entry point is src/cli.py. Read it to see how arguments are parsed.",
    text: "Looking at the argument parser first.",
    calls: [{ name: "read_file", args: { path: "src/cli.py" }, rule: "not_mutating" }],
    ms: 1900,
  });
  r.exec(read, { ms: 8, ok: true });
  const [edit] = r.step({
    reasoning:
      "Report already has as_dict(). I need a store_true flag and a branch that prints json.dumps(report.as_dict()).",
    text: "I'll add the flag and print `json.dumps(report.as_dict())` when it is set.",
    calls: [
      {
        name: "edit_file",
        args: {
          path: "src/cli.py",
          old_text:
            "    args = parser.parse_args(argv)\n    report = build_report(args.path)\n    print(report.as_text())",
          new_text:
            '    parser.add_argument("--json", action="store_true", help="print the report as JSON")\n    args = parser.parse_args(argv)\n    report = build_report(args.path)\n    if args.json:\n        import json\n\n        print(json.dumps(report.as_dict()))\n    else:\n        print(report.as_text())',
        },
        decision: "ask",
      },
    ],
    ms: 4100,
  });
  r.push(E.approvalRequested(edit.call_id, "edit_file src/cli.py"), 2);
  return r.build({
    pending: [{ call: edit, decision: "ask", asked: true }],
    script: [
      {
        text: "Added `--json` to `src/cli.py`. With the flag the report is printed with `json.dumps(report.as_dict())`; without it the output is unchanged.",
      },
    ],
  });
}

// ---------------------------------------------------------------------------- 3: short answer

function layoutSession(boot) {
  const r = new Recorder({
    id: "ses_layout03",
    title: "Summarise the repo layout",
    files: {
      "README.md": "# tinyqueue\n\nA file-backed job queue.\n",
      "tinyqueue/__init__.py": "",
      "tinyqueue/queue.py": "class Queue:\n    pass\n",
      "tinyqueue/worker.py": "def run() -> None:\n    pass\n",
      "tests/test_queue.py": "def test_placeholder():\n    assert True\n",
      "docs/design.md": "# Design\n\nJobs are JSON files in a spool directory.\n",
    },
    minutesAgo: 190,
    boot,
  });
  r.user("Summarise how this repository is laid out. Don't change anything.");
  r.startRun();
  r.brief();
  r.step({
    reasoning: "The workspace listing already shows the whole tree, so no tool call is needed.",
    text: `The repository is a small Python package:

- \`tinyqueue/\` is the package. \`queue.py\` holds the \`Queue\` class and \`worker.py\` the worker loop.
- \`tests/\` has one test module, \`test_queue.py\`.
- \`docs/design.md\` describes the spool-directory design.
- \`README.md\` is a two-line introduction.

There is no build configuration in the listing (no \`pyproject.toml\` or \`setup.py\`).`,
    queue: 220,
    ms: 4800,
  });
  r.finish();
  return r.build();
}

// ---------------------------------------------------------------------------- 4: stalled

const BUILD_FAILURE = `$ python build.py
Traceback (most recent call last):
  File "/workspace/build.py", line 3, in <module>
    import yaml
ModuleNotFoundError: No module named 'yaml'
`;

function stalledSession(boot) {
  const r = new Recorder({
    id: "ses_build04",
    title: "Port the build script to Python",
    files: {
      "README.md": "# site\n\nStatic site. Build it with `./build.sh`.\n",
      "build.sh":
        '#!/bin/sh\nset -e\nmkdir -p out\nfor page in pages/*.md; do\n  cp "$page" out/\ndone\n',
      "site.yaml": "title: Example\n",
      "pages/index.md": "# Hello\n",
    },
    minutesAgo: 26 * 60,
    boot,
  });
  r.user("Port build.sh to a Python script called build.py and check that it runs.");
  r.startRun();
  r.brief();
  const [read] = r.step({
    reasoning: "Read the shell script to see what it does.",
    calls: [{ name: "read_file", args: { path: "build.sh" } }],
    ms: 1400,
  });
  r.exec(read, { ms: 7, ok: true });
  const [write] = r.step({
    reasoning:
      "It copies pages/*.md into out/. The title lives in site.yaml, so I will load that with yaml.",
    text: "Writing `build.py` with the same steps.",
    calls: [
      {
        name: "write_file",
        args: {
          path: "build.py",
          content:
            'import shutil\nfrom pathlib import Path\n\nimport yaml\n\nconfig = yaml.safe_load(Path("site.yaml").read_text())\nout = Path("out")\nout.mkdir(exist_ok=True)\nfor page in Path("pages").glob("*.md"):\n    shutil.copy(page, out / page.name)\nprint(f"built {config[\'title\']}")\n',
        },
      },
    ],
    ms: 5100,
  });
  r.exec(write, { ms: 11, ok: true });

  const failed = errorInfo("exit_code", "The command exited with code 1.");
  const runOnce = (reasoning) => {
    const [call] = r.step({
      reasoning,
      calls: [{ name: "run", args: { command: "python build.py" } }],
      ms: 1100,
    });
    r.exec(call, { ms: 240, ok: false, output: BUILD_FAILURE, error: failed });
  };
  // The stall guard, as `engine/guards.py` words it: a first note, then one that takes the
  // tools away, then the end of the run when the model still gives no answer.
  const finding =
    'You ran run({"command":"python build.py"}) 3 times in a row with the same result.';
  runOnce("Run it to check.");
  runOnce("It failed. Run it again to confirm.");
  runOnce("Try once more.");
  r.push(
    E.guardIntervened(
      "stall",
      `${finding} That is not making progress. Take a different approach.`,
      { trigger: 1 },
    ),
    3,
  );
  runOnce("The script should work. Running it again.");
  runOnce("Still the same error. Once more.");
  runOnce("Run the build.");
  r.push(
    E.guardIntervened(
      "stall",
      `${finding} You are repeating yourself. No tools are available in your next step. Give your final answer now: say what is done and what is not done.`,
      { trigger: 2, final_only: true },
    ),
    3,
  );
  const noAnswer = errorInfo(
    "stalled",
    "The model kept repeating itself, was asked for its final answer with no tools available, and did not give one.",
  );
  const [again] = r.step({
    reasoning: "Run the build.",
    calls: [{ name: "run", args: { command: "python build.py" } }],
    ms: 1100,
  });
  r.reject(again, noAnswer);
  r.finish({ status: "stalled", error: noAnswer });
  return r.build();
}

// ---------------------------------------------------------------------------- 5: read-only review

const AUTH_PY = `import hashlib
import hmac

SECRET = "change-me"


def sign(user_id: str) -> str:
    return hashlib.md5((SECRET + user_id).encode()).hexdigest()


def verify(user_id: str, token: str) -> bool:
    return sign(user_id) == token
`;

function reviewSession(boot) {
  const r = new Recorder({
    id: "ses_auth05",
    title: "Review the auth module",
    config: { permission_mode: "readonly" },
    files: { "README.md": "# accounts\n\nSigned session tokens.\n", "src/auth.py": AUTH_PY },
    minutesAgo: 3 * 24 * 60,
    boot,
  });
  r.user("Review src/auth.py for security problems and write your findings down.");
  r.startRun();
  r.brief();
  const [read] = r.step({
    reasoning: "Read the module under review.",
    calls: [{ name: "read_file", args: { path: "src/auth.py" }, rule: "not_mutating" }],
    ms: 1600,
  });
  r.exec(read, { ms: 8, ok: true });
  const denied = errorInfo("denied", "write_file is not allowed: this session is read-only.");
  const [write] = r.step({
    reasoning:
      "Three problems stand out. The user asked me to write the findings down, so I will put them in REVIEW.md.",
    calls: [
      {
        name: "write_file",
        args: {
          path: "REVIEW.md",
          content:
            "# Review of src/auth.py\n\n1. MD5 is used to sign tokens.\n2. The secret is hard-coded.\n3. Tokens are compared with ==.\n",
        },
        decision: "deny",
      },
    ],
    ms: 3800,
  });
  r.reject(write, denied);
  r.step({
    reasoning: "Writing is not allowed in this session, so the findings go in the answer instead.",
    text: `This session is read-only, so I could not create \`REVIEW.md\`. Here are the findings instead.

| # | Problem | Where | Fix |
|---|---------|-------|-----|
| 1 | Tokens are signed with plain MD5 over \`SECRET + user_id\` | \`sign\` | Use \`hmac.new(key, msg, hashlib.sha256)\` |
| 2 | The secret is hard-coded as \`"change-me"\` | module level | Read it from configuration and fail if it is missing |
| 3 | Tokens are compared with \`==\`, which leaks timing | \`verify\` | Use \`hmac.compare_digest\` |

\`hmac\` is already imported but never used, which suggests the first and third fixes were intended.`,
    ms: 6200,
  });
  r.finish();
  return r.build();
}

// ---------------------------------------------------------------------------- three attempts

const PARSER_PY = `from datetime import date


def parse_date(text: str) -> date:
    text = text.strip()
    if "/" in text:
        month, day, year = text.split("/")
        return date(int(year), int(month), int(day))
    return date.fromisoformat(text)
`;

const TEST_PARSER_PY = `from datetime import date

from parser import parse_date


def test_iso():
    assert parse_date("2024-12-25") == date(2024, 12, 25)
`;

const DOTTED = `    if "." in text:
        day, month, year = text.split(".")
        return date(int(year), int(month), int(day))
`;

/**
 * A session with three attempts at its third message, each in a session of its own: in the first
 * the check fails, the second is verified, the third was stopped. The second one goes on in a fork,
 * and was forked in the middle of its run too, where nothing has been said yet: as on the server,
 * the run that such a fork was cut from is closed in it as cancelled.
 * The mock serves them on request: see POST /__mock/attempts in server.mjs.
 */
export function attemptSessions(boot) {
  const checks = [{ name: "tests", command: "pytest -q" }];
  const first = new Recorder({
    id: "ses_try06",
    title: "Fix the date parser",
    files: { "parser.py": PARSER_PY, "tests/test_parser.py": TEST_PARSER_PY },
    minutesAgo: 41,
    boot,
  });

  /** One edit of a file. */
  const change = (r, reasoning, path, old_text, new_text) => {
    const [edit] = r.step({
      reasoning,
      calls: [{ name: "edit_file", args: { path, old_text, new_text } }],
      ms: 5200,
    });
    r.exec(edit, { ms: 11, ok: true });
  };
  /** The answer, and the completion check that decides how the run ends. */
  const answer = (r, text, ok) => {
    r.step({ text, ms: 2400 });
    r.push(
      E.checkCompleted({
        name: "tests",
        ok,
        exit_code: ok ? 0 : 1,
        output: ok ? "....                     [100%]\n" : "...F                     [100%]\n",
        duration_ms: 1400,
      }),
      1400,
    );
    r.finish({ verified: ok });
  };

  first.user("The date parser swaps day and month for 03/04/2024. Fix it and run the tests.", {
    checks,
  });
  first.startRun();
  first.brief();
  const [read] = first.step({
    reasoning: "The parser is one file. Read it first.",
    calls: [{ name: "read_file", args: { path: "parser.py" } }],
    ms: 1900,
  });
  first.exec(read, { ms: 8, ok: true });
  change(
    first,
    "The slash branch unpacks the month first.",
    "parser.py",
    "month, day, year",
    "day, month, year",
  );
  answer(
    first,
    "Fixed. `parse_date` read slashed dates month first. It now reads them day first, like the rest of the module.",
    true,
  );

  first.at(36);
  first.user("Also accept dotted dates like 25.12.2024.", { checks });
  first.startRun();
  change(
    first,
    "Dotted dates need a branch of their own.",
    "parser.py",
    "    return date.fromisoformat(text)\n",
    `${DOTTED}    return date.fromisoformat(text)\n`,
  );
  answer(first, "Dotted dates work now. `25.12.2024` parses the same way as `25/12/2024`.", true);

  const ask = "Raise a clear error when the input is not a date.";
  const before = first.events.length;
  const attempt = (r, minutesAgo) => {
    r.at(minutesAgo);
    r.user(ask, { checks });
    r.startRun();
    return r;
  };

  attempt(first, 30);
  change(
    first,
    "fromisoformat raises for anything else, so the last line is the place.",
    "parser.py",
    "    return date.fromisoformat(text)\n",
    "    raise ValueError\n",
  );
  answer(first, "`parse_date` now raises `ValueError` when the text is not a date.", false);

  const second = attempt(first.fork("ses_try07", before, 25), 25);
  change(
    second,
    "Only a failure of fromisoformat means that the text is not a date.",
    "parser.py",
    "    return date.fromisoformat(text)\n",
    `    try:
        return date.fromisoformat(text)
    except ValueError:
        raise ValueError(f"not a date: {text!r}") from None
`,
  );
  const inTheRun = second.events.length;
  change(
    second,
    "A test for the message.",
    "tests/test_parser.py",
    "from datetime import date\n",
    "from datetime import date\n\nimport pytest\n",
  );
  answer(
    second,
    "Bad input now raises `ValueError`, and the message quotes the text that could not be read.",
    true,
  );
  const verified = second.events.length;

  const third = attempt(first.fork("ses_try08", before, 21), 21);
  change(
    third,
    "Return None for bad input, then raise in the caller.",
    "parser.py",
    "-> date:",
    "-> date | None:",
  );
  third.push(E.cancelRequested("user"), 900);
  third.finish({ status: "cancelled" });

  const onwards = second.fork("ses_try09", verified, 12);
  onwards.at(12);
  onwards.user("Write a short changelog entry for these fixes.");
  onwards.startRun();
  const [note] = onwards.step({
    reasoning: "There is no changelog yet.",
    calls: [
      {
        name: "write_file",
        args: {
          path: "CHANGELOG.md",
          content: "# Changelog\n\n- Dates are read day first, with slashes or dots.\n",
        },
      },
    ],
    ms: 3100,
  });
  onwards.exec(note, { ms: 9, ok: true });
  onwards.step({ text: "Added `CHANGELOG.md` with one entry for the fixes.", ms: 1500 });
  onwards.finish();

  const cut = second.fork("ses_try10", inTheRun, 9);
  cut.push(E.cancelRequested("fork"), 4);
  cut.finish({ status: "cancelled" });

  return [first, second, third, onwards, cut].map((r) => r.build());
}

/** A finished session with three MCP servers, one of them away: it reads and opens a ticket. */
export function mcpSession(boot) {
  const r = new Recorder({
    id: "ses_mcp12",
    title: "Why do the slow tests not run?",
    config: { features: { mcp: ["docs", "tickets", "billing"] } },
    files: STARTER_FILES,
    minutesAgo: 9,
    boot,
  });
  r.user("The slow tests never run in CI. Look in our docs, and open a ticket about it.");
  r.startRun();
  r.brief();
  r.push(E.toolsOffered(offeredTools(r.config, MCP_SERVERS)), 3);
  /** One step with one call of a server's tool, answered as the mock's servers answer it. */
  const use = (name, args, ms) => {
    const [call] = r.step({ calls: [{ name, args }], ms: 1700 });
    r.exec(call, { ms, ...mcpTool(name, args) });
  };
  use("docs_search", { query: "slow tests in CI" }, 310);
  use("docs_read_page", { page: "ci" }, 45);
  use("docs_read_page", { page: "testing" }, 52);
  use("tickets_create_ticket", { title: "CI does not pass --runslow" }, 480);
  r.step({
    text: "The slow tests run only with `--runslow`, which the CI job does not pass. I opened ticket T-1 about it.",
    ms: 2300,
  });
  r.finish();
  return r.build();
}

/** A finished session with the web and memory: shown a note, it searches, reads and saves one. */
export function webSession(boot) {
  const r = new Recorder({
    id: "ses_web11",
    title: "Look up how pytest fixtures work",
    config: { features: { web: true, memory: true } },
    files: STARTER_FILES,
    minutesAgo: 12,
    boot,
  });
  r.user("How do pytest fixtures clean up after a test? Look it up and keep a note.");
  r.startRun();
  r.push(
    E.memoryShown([
      { id: "note_000003", text: "Run the tests with python -m pytest -q from the project root." },
      { id: "note_000002", text: "Answer in British English." },
    ]),
    3,
  );
  r.brief();
  /** One step with one call of a web tool, answered as the mock's web answers it. */
  const web = (name, args, ms) => {
    const [call] = r.step({ calls: [{ name, args }], ms: 1800 });
    r.exec(call, { ms, ...webTool(name, args) });
  };
  web("web_search", { query: "pytest fixtures clean up" }, 640);
  web("web_fetch", { url: "https://docs.example.com/pytest/fixtures" }, 420);
  web("web_fetch", { url: "http://wiki.corp.internal/testing" }, 8);
  const [save] = r.step({
    calls: [
      { name: "remember", args: { text: "A fixture that yields cleans up after the test." } },
    ],
    ms: 1500,
  });
  r.exec(save, {
    ms: 5,
    ok: true,
    output: "Saved as note note_000004.",
    refs: [{ kind: "note", value: "note_000004" }],
  });
  r.step({
    text: "A fixture that uses `yield` runs the code after the `yield` once the test is over, so that is where it cleans up. I have kept a note of it.",
    ms: 2600,
  });
  r.finish();
  return r.build();
}

/** The workspace a session created through the API starts with. */
export const STARTER_FILES = {
  "README.md": `# scratch

An empty project for trying the agent out.

- \`src/app.py\` has one function.
- \`tests/test_app.py\` checks it.
`,
  "src/app.py": 'def greet(name: str) -> str:\n    return f"Hello, {name}!"\n',
  "tests/test_app.py":
    'from src.app import greet\n\n\ndef test_greet():\n    assert greet("Ada") == "Hello, Ada!"\n',
};

const WORDCOUNT_PY = `"""Count the words in a text file."""

import sys


def count_words(text: str) -> int:
    # A word is any run of characters between white space.
    return len(text.split())


def main(path: str) -> None:
    with open(path, encoding="utf-8") as file:
        print(f"{count_words(file.read())} words in {path}")


if __name__ == "__main__":
    main(sys.argv[1])
`;

const TEST_WORDCOUNT_PY = `from wordcount import count_words


def test_counts_words():
    assert count_words("one two three") == 3


def test_empty_text_has_no_words():
    assert count_words("") == 0


def test_white_space_of_any_kind_separates_words():
    assert count_words("one\\ttwo\\nthree  four") == 4


def test_punctuation_stays_with_its_word():
    assert count_words("Hello, world!") == 2


def test_counts_a_sample_file(tmp_path):
    sample = tmp_path / "sample.txt"
    sample.write_text("four words\\nin sample\\n")
    assert count_words(sample.read_text()) == 4
`;

const WORDCOUNT_ANSWER = `\`wordcount.py\` counts the words in a file, and its five tests pass.

\`\`\`python
def count_words(text: str) -> int:
    # A word is any run of characters between white space.
    return len(text.split())
\`\`\`

Run it on any text file:

\`\`\`sh
python wordcount.py README.md
\`\`\`

Punctuation stays with its word, so \`Hello, world!\` counts as two.`;

/**
 * Plain messages the scripted model has its steps ready for, by their exact text. They stage a
 * screen the way a person would get to it, where a directive would show in the conversation.
 */
export const SCRIPTS = new Map([
  [
    "Change the greeting to Hi.",
    [
      {
        reasoning: "The greeting is the string in src/app.py. One edit changes it.",
        calls: [
          { name: "edit_file", args: { path: "src/app.py", old_text: "Hello", new_text: "Hi" } },
        ],
      },
      {
        text: "Changed the greeting in `src/app.py` from Hello to Hi. The test still expects Hello, so it fails until it is changed too.",
      },
    ],
  ],
  [
    "Run the whole test suite, the slow tests too.",
    [
      {
        reasoning: "I will look at the tests first, then run all of them.",
        calls: [{ name: "read_file", args: { path: "tests/test_app.py" } }],
      },
      { calls: [{ name: "run", args: { command: "pytest --runslow" } }] },
      { text: "All five tests pass, the slow ones among them." },
    ],
  ],
  [
    "What does greet return for an empty name?",
    [
      {
        text: 'It returns `Hello, !`. `greet` puts whatever it is given between "Hello, " and "!" and does not check it.',
      },
    ],
  ],
  [
    "Clean out the old build output.",
    [
      {
        reasoning: "Build output goes to build/ and dist/. Removing both folders clears it.",
        calls: [{ name: "run", args: { command: "rm -rf build/ dist/" } }],
      },
      { text: "Removed `build/` and `dist/`." },
    ],
  ],
  [
    "Write a script that counts the words in a text file, and test it on a sample.",
    [
      {
        reasoning:
          "A small module with one function is enough, and it can be tested without a file.",
        calls: [{ name: "write_file", args: { path: "wordcount.py", content: WORDCOUNT_PY } }],
      },
      {
        calls: [
          {
            name: "write_file",
            args: { path: "tests/test_wordcount.py", content: TEST_WORDCOUNT_PY },
          },
        ],
      },
      { calls: [{ name: "run", args: { command: "python -m pytest -q" } }] },
      { text: WORDCOUNT_ANSWER },
    ],
  ],
]);

/** Seeded sessions, newest first. `boot` is the server's start time in epoch milliseconds. */
export function seedSessions(boot) {
  return [datesSession, cliSession, layoutSession, stalledSession, reviewSession].map((make) =>
    make(boot),
  );
}

/**
 * A finished session in which the agent handed a part of its task to a sub-agent. The mock
 * serves it on request: see POST /__mock/delegation in server.mjs.
 */
export function delegationSession(boot) {
  const s = new Recorder({
    id: "ses_sub07",
    title: "Which date formats are tested?",
    config: { features: { subagents: true } },
    files: DATES_FILES,
    minutesAgo: 3,
    boot,
  });
  const read = (path) => {
    const [call] = s.step({
      reasoning: `Read ${path}.`,
      calls: [{ name: "read_file", args: { path } }],
      ms: 1700,
    });
    s.exec(call, { ms: 9, ok: true });
  };

  s.user("Which date formats does parse_date accept, and is each of them tested?");
  s.startRun();
  s.brief();
  const task =
    "Read src/dates.py and tests/test_dates.py. Say which date formats parse_date accepts and which test covers each.";
  const [call] = s.step({
    reasoning: "Both files would fill much of my context. A sub-agent can read them and report.",
    calls: [{ name: "delegate", args: { task } }],
    ms: 2100,
  });
  s.delegate(call, () => {
    s.brief();
    read("src/dates.py");
    read("tests/test_dates.py");
    s.step({
      text: "`parse_date` reads ISO dates and slashed dates. Its docstring also promises dotted dates, which it does not read. The tests cover all three.",
      ms: 2600,
    });
  });
  s.step({
    text: "It reads two of the three formats: ISO and slashed dates. Dotted dates are promised and tested, but not implemented. I changed nothing.",
    ms: 2200,
  });
  s.finish();
  return s.build();
}
