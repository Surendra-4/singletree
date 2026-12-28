// The conversation: an answer as it streams, the work line and what it unfolds to, calls that
// went wrong, harness notes, completion checks, and every way a run ends.

import type { Page } from "@playwright/test";
import {
  expect,
  heading,
  holdAnswers,
  messageBox,
  openApp,
  openSession,
  releaseAnswers,
  runEnded,
  said,
  send,
  sendButton,
  sessionRow,
  slowAnswerEnded,
  startSession,
  stopButton,
  test,
  thread,
  tool,
} from "./util";

const DATES = "Fix the failing date parser test";
const DATES_WORK = /^Read tests\/test_dates\.py, searched for “parse_date”, read src\/dates\.py/;

test.beforeEach(async ({ page, mock }) => {
  await openApp(page, mock);
});

/** Unfold the work line whose sentence matches, and give it back. */
async function openWork(page: Page, name: RegExp) {
  const line = thread(page).getByRole("button", { name }).first();
  await expect(line).toHaveAttribute("aria-expanded", "false");
  await line.click();
  await expect(line).toHaveAttribute("aria-expanded", "true");
  return line;
}

/** Open one entry of an unfolded work line. */
async function openEntry(page: Page, name: RegExp, nth = 0) {
  const entry = thread(page).getByRole("button", { name }).nth(nth);
  await entry.click();
  await expect(entry).toHaveAttribute("aria-expanded", "true");
  return entry;
}

test("a message streams to an answer, and the page says the run is going and when it is over @core", async ({
  page,
  mock,
}) => {
  await holdAnswers(page, mock, 6);
  await startSession(page, "!slow");
  await expect(thread(page).getByText("You: !slow")).toBeVisible();

  // Text is on screen while the model is still writing. It stands where the status line stood:
  // no line above it has to go away, and move the text, when the run ends.
  await expect(thread(page).getByText(/This is paragraph 2 of/)).toBeVisible();
  await expect(thread(page).getByText(/^Writing/)).toHaveCount(0);
  await expect(thread(page).getByText(/This is paragraph 37 of/)).toHaveCount(0);
  await expect(stopButton(page)).toBeVisible();
  await expect(sessionRow(page, "!slow")).toHaveAccessibleName("!slow Running");
  await expect(page).toHaveTitle("Working · !slow");
  await expect(messageBox(page)).toHaveAttribute(
    "placeholder",
    "Tell the agent something while it works",
  );

  await releaseAnswers(page, mock);
  await slowAnswerEnded(page);
  await runEnded(page);
  await expect(thread(page).getByRole("button", { name: "Copy answer" })).toBeVisible();
  await expect(thread(page).getByRole("button", { name: "Fork from here" })).toBeVisible();
  await expect(sessionRow(page, "!slow")).toHaveAccessibleName("!slow");
  await expect(page).toHaveTitle("!slow · Singletree");
  await expect(page.getByRole("status").filter({ hasText: "The run completed." })).toBeAttached();
  await expect(messageBox(page)).toHaveAttribute("placeholder", "Message the agent");
});

test("an answer is shown as Markdown: headings, links that open safely, code and tables @core", async ({
  page,
}) => {
  await startSession(page, "Tell me about this project");
  const log = thread(page);
  await expect(log.getByRole("heading", { name: "What I found" })).toBeVisible();
  await runEnded(page);

  const link = log.getByRole("link", { name: "pytest documentation" });
  await expect(link).toHaveAttribute("href", "https://docs.pytest.org/");
  await expect(link).toHaveAttribute("rel", /noopener/);
  await expect(link).toHaveAttribute("target", "_blank");
  await expect(log.getByRole("figure", { name: /^python/ })).toContainText("def greet(name: str)");
  await expect(log.getByRole("row", { name: "src/app.py 2 the function" })).toBeVisible();
  await expect(log.getByRole("listitem").filter({ hasText: "defines greet(name)." })).toBeVisible();

  // The work that led to it is one line above the answer.
  await expect(log.getByRole("button", { name: /^Read README\.md · / })).toHaveAttribute(
    "aria-expanded",
    "false",
  );
});

test("an answer that the output limit cut off says so under it, and the next one does not", async ({
  page,
}) => {
  await startSession(page, "!cut The parser reads the first of the two");
  const log = thread(page);
  const line = log.getByText("The answer was cut off at the output limit.", { exact: true });
  await expect(said(page, "The parser reads the first of the two")).toBeVisible();
  await expect(line).toBeVisible();
  await runEnded(page);

  await send(page, "!say The parser reads both.");
  await expect(said(page, "The parser reads both.")).toBeVisible();
  await runEnded(page);
  await expect(line).toHaveCount(1);
  // It is in the log, so it is still said when the session is opened again.
  await page.reload();
  await expect(said(page, "The parser reads both.")).toBeVisible();
  await expect(line).toHaveCount(1);
});

test("an answer the harness asked for says under it that work may be left", async ({ page }) => {
  await startSession(page, "!forced I have read the file and changed nothing.");
  const log = thread(page);
  const line = log.getByText(
    "The agent was repeating itself and was asked for its final answer, so some of the work may not be done.",
    { exact: true },
  );
  await expect(said(page, "I have read the file and changed nothing.")).toBeVisible();
  await expect(line).toBeVisible();
  await runEnded(page);

  await send(page, "!say Done now.");
  await expect(said(page, "Done now.")).toBeVisible();
  await runEnded(page);
  await expect(line).toHaveCount(1);
  // It is in the log, so it is still said when the session is opened again.
  await page.reload();
  await expect(said(page, "Done now.")).toBeVisible();
  await expect(line).toHaveCount(1);
});

test("an answer that was asked for and cut off says both under it, and names no limit", async ({
  page,
}) => {
  await startSession(page, "!forced-cut The file was read and then the file was");
  const log = thread(page);
  await expect(said(page, "The file was read and then the file was")).toBeVisible();
  await expect(
    log.getByText(
      "The answer was cut off. The agent was repeating itself and had been asked for its final answer.",
      { exact: true },
    ),
  ).toBeVisible();
  await expect(log.getByText("output limit")).toHaveCount(0);
});

test("the work line unfolds to one entry per step and the facts of the run, and folds again @core", async ({
  page,
}) => {
  await openSession(page, DATES);
  const line = await openWork(page, DATES_WORK);
  await expect(line).toHaveAccessibleName(/ and 5 more steps · 33 s$/);

  const log = thread(page);
  for (const entry of [
    /^Listed the workspace/,
    /^Read tests\/test_dates\.py \d/,
    /^Searched for “parse_date”/,
    /^Read src\/dates\.py \d/,
    /^Tried to read src\/date_utils\.py\s*not valid/,
    /^Ran python -m pytest -q\s*failed/,
    /^Check python -m pytest -q\s*failed/,
  ]) {
    await expect(log.getByRole("button", { name: entry })).toHaveAttribute(
      "aria-expanded",
      "false",
    );
  }
  await expect(log.getByRole("button", { name: /^Edited src\/dates\.py/ })).toHaveCount(3);
  await expect(
    log.getByText(/^10 steps · 31\.5k tokens · 76% of the prompt from cache · first token 310 ms/),
  ).toBeVisible();

  await line.click();
  await expect(line).toHaveAttribute("aria-expanded", "false");
  await expect(log.getByRole("button", { name: /^Listed the workspace/ })).not.toBeInViewport();
  await expect(log.getByText(/^10 steps · /)).not.toBeInViewport();
});

test("an entry is named in words that are apart: the call, how it ended, how long it took", async ({
  page,
}) => {
  await openSession(page, DATES);
  await openWork(page, DATES_WORK);
  const log = thread(page);
  await expect(log.getByRole("button", { name: "Read tests/test_dates.py 9 ms" })).toBeVisible();
  await expect(
    log.getByRole("button", { name: "Ran python -m pytest -q failed 1.8 s" }),
  ).toBeVisible();
  await expect(
    log.getByRole("button", { name: "Tried to read src/date_utils.py not valid" }),
  ).toBeVisible();
  await expect(
    log.getByRole("button", { name: "Check python -m pytest -q failed 1.7 s" }),
  ).toBeVisible();
});

test("an opened read shows what the agent thought and said, and the file it read", async ({
  page,
}) => {
  await openSession(page, DATES);
  await openWork(page, DATES_WORK);
  await openEntry(page, /^Read tests\/test_dates\.py \d/);
  const log = thread(page);
  await expect(
    log.getByText("The failures are in tests/test_dates.py. Reading the tests first tells me"),
  ).toBeVisible();
  await expect(log.getByText("I'll start with the failing tests.")).toBeVisible();
  await expect(log.getByText("def test_slashes_are_day_first():")).toBeVisible();
  await expect(log.getByRole("button", { name: "Files at this step" })).toBeVisible();
  await expect(log.getByRole("button", { name: "Fork from this step" })).toBeVisible();
});

test("an opened listing and an opened search say where they looked and what they found", async ({
  page,
}) => {
  await openSession(page, DATES);
  await openWork(page, DATES_WORK);
  const log = thread(page);

  const listing = await openEntry(page, /^Listed the workspace/);
  await expect(log.getByText("the whole workspace")).toBeVisible();
  await expect(log.getByText(/tests\/test_dates\.py/).first()).toBeVisible();
  await listing.click();
  await expect(log.getByText("the whole workspace")).toHaveCount(0);

  await openEntry(page, /^Searched for “parse_date”/);
  await expect(log.getByText("in *.py")).toBeVisible();
  await expect(log.getByText(/def parse_date\(text: str\) -> date:/)).toBeVisible();
});

test("an opened edit shows the lines it took out and put in", async ({ page }) => {
  await openSession(page, DATES);
  await openWork(page, DATES_WORK);
  await openEntry(page, /^Edited src\/dates\.py/, 0);
  const log = thread(page);
  await expect(
    log.getByText(/^−\s*return date\(int\(year\), int\(day\), int\(month\)\)$/),
  ).toBeVisible();
  await expect(
    log.getByText(/^\+\s*return date\(int\(year\), int\(month\), int\(day\)\)$/),
  ).toBeVisible();
});

test("an opened write shows the file as added lines", async ({ page }) => {
  await openSession(page, DATES);
  await openWork(page, /^Wrote CHANGELOG\.md · /);
  await openEntry(page, /^Wrote CHANGELOG\.md \d/);
  const log = thread(page);
  await expect(log.getByText(/^\+\s*# Changelog$/)).toBeVisible();
  await expect(log.getByText(/^\+\s*## 0\.3\.2$/)).toBeVisible();
  await expect(log.getByText(/^−/)).toHaveCount(0);
});

test("a command that failed is marked failed and opens to its output and how it exited", async ({
  page,
}) => {
  await openSession(page, DATES);
  await openWork(page, DATES_WORK);
  await openEntry(page, /^Ran python -m pytest -q\s*failed/);
  const log = thread(page);
  await expect(log.getByText("$ python -m pytest -q", { exact: true })).toBeVisible();
  await expect(log.getByText("The command exited with code 1.")).toBeVisible();
  await expect(log.getByText(/2 failed, 3 passed in 0\.09s/)).toBeVisible();
});

test("a call the harness repaired says what it repaired, and one it could not use says why", async ({
  page,
}) => {
  await openSession(page, DATES);
  await openWork(page, DATES_WORK);
  const log = thread(page);
  await expect(
    log.getByText(
      "The harness repaired this call: tool name: Read_File -> read_file; arguments: removed a trailing comma.",
    ),
  ).toBeVisible();

  await openEntry(page, /^Tried to read src\/date_utils\.py\s*not valid/);
  await expect(
    log.getByText(/path "src\/date_utils\.py" is not a file the workspace has shown\. Nearest: /),
  ).toBeVisible();
  // A call that never ran has no point after it to look at or fork from.
  await expect(log.getByText("There may be shared helpers in a utils module")).toBeVisible();
});

test("harness notes read as sentences and open to what the harness told the agent", async ({
  page,
}) => {
  await openSession(page, DATES);
  await openWork(page, DATES_WORK);
  const log = thread(page);
  await expect(
    log.getByText(
      "The harness compacted the context: 2 tool outputs shortened, 11.8k to 6.1k tokens.",
    ),
  ).toBeVisible();

  await openEntry(page, /^The harness sent the agent back to work: a completion check failed\./);
  await expect(
    log.getByText(
      /The completion check `tests` failed \(exit code 1\), so the task is not finished/,
    ),
  ).toBeVisible();

  await openSession(page, "Port the build script to Python");
  await openWork(page, /^Read build\.sh, wrote build\.py, ran python build\.py/);
  await openEntry(page, /^The harness stepped in: the agent was repeating itself\./);
  await expect(
    log.getByText(/3 times in a row with the same result\. That is not making/),
  ).toBeVisible();
  await openEntry(
    page,
    /^The harness took the tools away and asked for the final answer: the agent was still repeating itself\./,
  );
  await expect(log.getByText(/No tools are available in your next step\./)).toBeVisible();
});

test("a call that read-only permissions denied is marked denied and says why", async ({ page }) => {
  await openSession(page, "Review the auth module");
  await openWork(page, /^Read src\/auth\.py, tried to write REVIEW\.md/);
  await openEntry(page, /^Tried to write REVIEW\.md\s*denied/);
  await expect(
    thread(page).getByText("write_file is not allowed: this session is read-only."),
  ).toBeVisible();
  await expect(page.getByRole("button", { name: "Permissions: Read only" })).toBeVisible();
});

test("a completion check that failed sent the agent back to work, and the passing one stands under the answer", async ({
  page,
}) => {
  await openSession(page, DATES);
  const log = thread(page);
  await expect(log.getByText("Verified by python -m pytest -q")).toBeVisible();

  await openWork(page, DATES_WORK);
  await openEntry(page, /^Check python -m pytest -q\s*failed/);
  await expect(log.getByText(/1 failed, 4 passed in 0\.08s/)).toBeVisible();
  // What the agent said before the check failed is a step of the work, not the answer.
  await expect(
    log.getByRole("button", { name: /^Said\s*Both problems in `parse_date` are fixed/ }),
  ).toBeVisible();
});

test("a check that keeps failing ends the run as completed with the check still failing", async ({
  page,
}) => {
  await page.getByRole("button", { name: "Add a completion check" }).click();
  await page.getByRole("textbox", { name: "Check 1 command" }).fill("make it-fail");
  await page.getByRole("button", { name: "Done" }).click();
  await messageBox(page).fill("!say all done");
  await sendButton(page).click();

  const log = thread(page);
  await expect(log.getByText("Completed, but a completion check still fails.")).toBeVisible();
  await runEnded(page);
  const failed = log.getByRole("button", { name: "Check failed make it-fail" });
  await expect(failed).toHaveAttribute("aria-expanded", "false");
  await failed.click();
  await expect(log.getByText(/FAILED: the check exited with code 1/).last()).toBeVisible();

  // The rounds before the last one are in the work, with what the harness said each time.
  await openWork(page, /^Thought · /);
  await expect(log.getByRole("button", { name: /^Check make it-fail\s*failed/ })).toHaveCount(2);
  await expect(
    log.getByRole("button", {
      name: "The harness sent the agent back to work: a completion check failed.",
    }),
  ).toHaveCount(2);
});

test("a run that failed says so with the reason", async ({ page }) => {
  await startSession(page, "!fail The model server did not answer in time");
  await expect(
    thread(page).getByText("The run failed. The model server did not answer in time."),
  ).toBeVisible();
  await runEnded(page);
  await expect(thread(page).getByRole("button", { name: "Copy answer" })).toHaveCount(0);

  await openWork(page, /^Details · /);
  await openEntry(page, /^Model call failed/);
  await expect(
    thread(page).getByText("The model server did not answer in time.", { exact: true }),
  ).toBeVisible();
});

test("a run that stalled says so, with what the harness did about it", async ({ page }) => {
  await openSession(page, "Port the build script to Python");
  await expect(
    thread(page).getByText(
      "The run stalled. The model kept repeating itself, was asked for its final answer with no tools available, and did not give one.",
    ),
  ).toBeVisible();
  await expect(thread(page).getByRole("button", { name: "Copy answer" })).toHaveCount(0);
  await expect(sendButton(page)).toBeVisible();
});

test("a run that ran out of steps says that its budget was used up", async ({ page }) => {
  await page.getByRole("button", { name: "Session settings" }).click();
  await page.getByRole("spinbutton", { name: /^Steps/ }).fill("1");
  await page.keyboard.press("Escape");
  await messageBox(page).fill(`${tool("read_file", { path: "README.md" })}\n!say never said`);
  await sendButton(page).click();

  await expect(thread(page).getByText(/^The run used up its (step )?budget\.$/)).toBeVisible();
  await runEnded(page);
  await expect(thread(page).getByText("never said", { exact: true })).toHaveCount(0);
  // Its one step was spent on asking for the file.
  await openWork(page, /^Thought · /);
  await expect(thread(page).getByText(/^1 step · /)).toBeVisible();
});

test("a stopped run says it was stopped and keeps what the agent had written", async ({
  page,
  mock,
}) => {
  await holdAnswers(page, mock, 6);
  await startSession(page, "!slow");
  await expect(thread(page).getByText(/This is paragraph 2 of/)).toBeVisible();
  await stopButton(page).click();

  await expect(thread(page).getByText("The run was stopped.")).toBeVisible();
  await runEnded(page);
  await expect(thread(page).getByText(/This is paragraph 2 of/)).toBeVisible();
  await expect(thread(page).getByText(/This is paragraph 37 of/)).toHaveCount(0);
  await expect(sessionRow(page, "!slow")).toHaveAccessibleName("!slow");

  await openWork(page, /^Details · /);
  await expect(thread(page).getByText("You asked the run to stop.")).toBeVisible();
});

test("a running command shows what runs, at which step and for how long, and can be stopped", async ({
  page,
}) => {
  await startSession(page, tool("run", { command: "sleep 600" }));
  const status = thread(page).getByRole("button", { name: /^Running sleep 600 step 1 · \d+ s$/ });
  await expect(status).toBeVisible();
  // The clock moves while the command runs.
  const first = await status.textContent();
  await expect(status).not.toHaveText(first ?? "");

  await status.click();
  await expect(thread(page).getByRole("button", { name: /^Listed the workspace/ })).toBeVisible();
  await expect(thread(page).getByRole("button", { name: /^Running sleep 600$/ })).toBeVisible();

  await stopButton(page).click();
  await expect(thread(page).getByText("The run was stopped.")).toBeVisible();
  await expect(
    thread(page).getByRole("button", { name: /^Tried to run sleep 600\s*stopped/ }),
  ).toBeVisible();
});

test("Copy answer, Copy message and Copy code put the text on the clipboard and say so", async ({
  page,
}) => {
  await openSession(page, "Summarise the repo layout");
  const log = thread(page);
  const clipboard = () => page.evaluate(() => navigator.clipboard.readText());
  await expect(log.getByRole("button", { name: "Copy answer" })).toBeVisible();

  // "Copied" stands for a moment only. The page's clock is held, so the moment lasts until the
  // test lets it pass.
  await page.clock.install();
  await page.clock.pauseAt(Date.now() + 1000);
  await log.getByRole("button", { name: "Copy message" }).click();
  await expect(log.getByRole("button", { name: "Copied" })).toBeVisible();
  expect(await clipboard()).toBe(
    "Summarise how this repository is laid out. Don't change anything.",
  );
  await page.clock.runFor(2000);
  await expect(log.getByRole("button", { name: "Copied" })).toHaveCount(0);
  await expect(log.getByRole("button", { name: "Copy message" })).toBeVisible();

  await log.getByRole("button", { name: "Copy answer" }).click();
  await expect(log.getByRole("button", { name: "Copied" })).toBeVisible();
  expect(await clipboard()).toMatch(
    /^The repository is a small Python package:\n\n- `tinyqueue\/`/,
  );
  await page.clock.runFor(2000);
  await expect(log.getByRole("button", { name: "Copy answer" })).toBeVisible();
  await page.clock.resume();

  await openSession(page, DATES);
  await log.getByRole("button", { name: "Copy code" }).click();
  await expect.poll(clipboard).toBe('raise ValueError(f"not a date: {text!r}") from None');
});

test("a long message is folded to its first lines until Show all", async ({ page }) => {
  await openSession(page, "Summarise the repo layout");
  const lines = Array.from({ length: 30 }, (_, i) => `line ${i + 1} of a long message`);
  await send(page, `!say read it\n${lines.join("\n")}`);
  const log = thread(page);
  await expect(log.getByText("read it", { exact: true })).toBeVisible();

  const bubble = log.getByText(/line 30 of a long message/);
  const folded = await bubble.evaluate((element) => element.getBoundingClientRect().height);
  await log.getByRole("button", { name: "Show all" }).click();
  await expect(log.getByRole("button", { name: "Show less" })).toBeVisible();
  const whole = await bubble.evaluate((element) => element.getBoundingClientRect().height);
  expect(whole).toBeGreaterThan(folded);
  await log.getByRole("button", { name: "Show less" }).click();
  await expect(log.getByRole("button", { name: "Show all" })).toBeVisible();
  // A short message has nothing to unfold.
  await expect(log.getByRole("button", { name: /^Show (all|less)$/ })).toHaveCount(1);
  await expect(heading(page, "Summarise the repo layout")).toBeVisible();
});
