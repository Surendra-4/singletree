// The core path against real Singletree servers: the scripted model, a Docker sandbox per
// session and SQLite. Nothing here is a fixture: every file, diff and output comes from a
// sandbox. `servers.ts` starts the three servers these flows use.

import { type APIRequestContext, expect, type Page, test } from "@playwright/test";
import {
  attempts,
  filesButton,
  filesPanel,
  forksButton,
  forkTree,
  heading,
  messageBox,
  rail,
  runEnded,
  send,
  sendButton,
  sessionId,
  sessionRow,
  startSession,
  stopButton,
  thread,
  tool,
  words,
} from "../util";
import { ADMIN, containers, createKey, revokeKey, SERVERS, singletree } from "./servers";

const REFUSED = "The server refused the API key. Check it in Connection.";

const answer = (page: Page, text: string | RegExp) =>
  thread(page).getByText(text, typeof text === "string" ? { exact: true } : undefined);

const changedFile = (page: Page, name: RegExp | string) =>
  filesPanel(page).getByRole("list", { name: "Changed files" }).getByRole("button", { name });

/** Delete every session of a server, so that each test starts from none and leaves none. */
async function deleteSessions(request: APIRequestContext, server: string, key?: string) {
  const headers = key ? { Authorization: `Bearer ${key}` } : undefined;
  const listed = await request.get(`${server}/v1/sessions?limit=200`, { headers });
  if (!listed.ok()) return;
  const { sessions } = (await listed.json()) as { sessions: { id: string }[] };
  for (const { id } of sessions) await request.delete(`${server}/v1/sessions/${id}`, { headers });
}

test.describe("a server without keys", () => {
  test.beforeEach(async ({ page }) => {
    await page.goto("/#/new");
    await expect(
      rail(page).getByRole("button", { name: /^Connection: .*connected/ }),
    ).toBeVisible();
  });
  test.afterEach(async ({ request }) => {
    await deleteSessions(request, SERVERS.open);
    await request.delete(`${SERVERS.open}/v1/memories`);
  });

  test("a session is created and its answer arrives in pieces before the run ends", async ({
    page,
  }) => {
    await expect(rail(page).getByText(/^No sessions yet\./)).toBeVisible();
    await startSession(page, `!say ${words(40)}`, { model: "slow" });
    await expect(heading(page, "!say w1 w2 w3")).toBeVisible();

    await expect(answer(page, /^w1 w2 w3/)).toBeVisible();
    await expect(stopButton(page)).toBeVisible();
    await expect(answer(page, words(40))).toHaveCount(0);
    await expect(rail(page).getByRole("img", { name: "Running" })).toBeVisible();

    await expect(answer(page, words(40))).toBeVisible({ timeout: 30_000 });
    await runEnded(page);
    await expect(thread(page).getByRole("button", { name: "Copy answer" })).toBeVisible();
    await expect(rail(page).getByRole("img", { name: "Running" })).toHaveCount(0);
    await expect(page.getByRole("button", { name: "Model: slow" })).toBeVisible();

    // A real workspace starts empty, and nothing has changed it.
    await expect(filesButton(page)).toHaveAccessibleName("Files");
    await filesButton(page).click();
    const panel = filesPanel(page);
    await expect(
      panel.getByText("No changes yet. The files the agent changes are listed here."),
    ).toBeVisible();
    await panel.getByRole("tab", { name: "All files" }).click();
    await expect(panel.getByText("The workspace is empty.")).toBeVisible();
  });

  test("a file the agent writes is in the answer, in the work and in the files panel with its real diff", async ({
    page,
  }) => {
    await startSession(page, tool("write_file", { path: "notes.txt", content: "v1\nkept\n" }));
    const log = thread(page);
    await expect(answer(page, /^Done\. The tool returned: Wrote notes\.txt/)).toBeVisible();
    await runEnded(page);

    // The work line opens to the call and the lines it wrote.
    await log.getByRole("button", { name: /^Wrote notes\.txt · / }).click();
    await log.getByRole("button", { name: /^Wrote notes\.txt \d/ }).click();
    await expect(log.getByText(/^\+\s*v1$/)).toBeVisible();

    await expect(filesButton(page)).toHaveAccessibleName("Files 1 changed");
    await filesButton(page).click();
    const panel = filesPanel(page);
    await expect(changedFile(page, "notes.txt new +2")).toHaveAttribute("aria-current", "true");
    const diff = panel.getByRole("region", { name: "Changes in notes.txt: 2 added, 0 removed" });
    await expect(diff).toContainText("v1");

    // A second turn changes the file: the panel follows, and the first step still has its own.
    await send(page, tool("edit_file", { path: "notes.txt", old_text: "v1", new_text: "v2" }));
    await expect(answer(page, /^Done\. The tool returned: Edited notes\.txt/)).toBeVisible();
    await runEnded(page);
    await expect(diff).toContainText("v2");
    await expect(diff).not.toContainText("v1");

    await log.getByRole("button", { name: "Files at this step" }).click();
    await expect(
      panel.getByText(/^Files as they were after step 1 of the first run\./),
    ).toBeVisible();
    await expect(diff).toContainText("v1");
    await panel.getByRole("tab", { name: "All files" }).click();
    await panel.getByRole("treeitem", { name: "notes.txt" }).click();
    const contents = panel.getByRole("region", { name: "Contents of notes.txt" });
    await expect(contents).toContainText("v1");
    await panel.getByRole("button", { name: "Back to latest" }).click();
    await expect(contents).toContainText("v2");
    await expect(contents).toContainText("kept");
  });

  test("a command runs in the sandbox: its real output is shown, and a file it made is a change", async ({
    page,
  }) => {
    await startSession(
      page,
      tool("run", { command: "echo $((6 * 7)) > answer.txt && cat answer.txt && uname -s" }),
    );
    const log = thread(page);
    await expect(answer(page, "Done. The tool returned: exit code 0")).toBeVisible();
    await runEnded(page);

    await log.getByRole("button", { name: /^Ran echo .+ uname -s · / }).click();
    await log.getByRole("button", { name: /^Ran echo .+ uname -s \d/ }).click();
    await expect(log.getByText(/42\s+Linux/)).toBeVisible();

    // The log does not name the file the command wrote; the diff of the snapshots does.
    await filesButton(page).click();
    await changedFile(page, /^answer\.txt new/).click();
    await expect(
      filesPanel(page).getByRole("region", { name: "Changes in answer.txt: 1 added, 0 removed" }),
    ).toContainText("42");

    // A command that fails is marked failed, with what it printed and how it exited.
    await send(page, tool("run", { command: "ls /no/such/place" }));
    await expect(answer(page, /^Done\. The tool returned: /)).toHaveCount(2);
    await runEnded(page);
    await log.getByRole("button", { name: /^Ran ls \/no\/such\/place · / }).click();
    await log.getByRole("button", { name: /^Ran ls \/no\/such\/place\s*failed/ }).click();
    await expect(log.getByText(/^The command exited with code [12]\.$/)).toBeVisible();
    await expect(log.getByText(/No such file or directory/)).toBeVisible();
  });

  test("a sub-agent does its part in the same sandbox, and asks before it writes", async ({
    page,
  }) => {
    const write = tool("write_file", { path: "notes.txt", content: "from the helper\n" });
    await startSession(page, tool("delegate", { task: write }), {
      permission: "Ask first",
      subagents: true,
    });
    const card = page.getByRole("region", { name: "Allow writing this file?" });
    await expect(card).toContainText("A sub-agent is asking.");
    await card.getByRole("button", { name: "Allow", exact: true }).click();
    const told = /^Done\. The tool returned: Done\. The tool returned: Wrote notes\.txt/;
    await expect(answer(page, told)).toBeVisible();
    await runEnded(page);

    await expect(filesButton(page)).toHaveAccessibleName("Files 1 changed");
    const log = thread(page);
    await log.getByRole("button", { name: /^Delegated a task/ }).click();
    await log.getByRole("button", { name: /^Delegated “/ }).click();
    await expect(log.getByRole("button", { name: /^Wrote notes\.txt/ })).toBeVisible();
    await expect(log.getByRole("button", { name: "Fork from this step" })).toBeVisible();
  });

  test("in ask mode a write waits for approval: allowed once, allowed for the session, and a command denied", async ({
    page,
  }) => {
    await startSession(page, tool("write_file", { path: "a.txt", content: "one\n" }), {
      permission: "Ask first",
    });
    const write = page.getByRole("region", { name: "Allow writing this file?" });
    await expect(write).toContainText("a.txt");
    await expect(write).toContainText("+ one");
    await expect(rail(page).getByRole("img", { name: "Waiting for you" })).toBeVisible();
    await write.getByRole("button", { name: "Allow", exact: true }).click();
    await expect(answer(page, /^Done\. The tool returned: Wrote a\.txt/)).toBeVisible();
    await runEnded(page);

    // Once was once: the next write asks again, and this time the grant is for the session.
    await send(page, tool("write_file", { path: "b.txt", content: "two\n" }));
    await expect(write).toContainText("b.txt");
    await write.getByRole("button", { name: "Always allow writing files in this session" }).click();
    await expect(answer(page, /^Done\. The tool returned: Wrote b\.txt/)).toBeVisible();
    await runEnded(page);

    await send(page, tool("write_file", { path: "c.txt", content: "three\n" }));
    await expect(answer(page, /^Done\. The tool returned: Wrote c\.txt/)).toBeVisible();
    await runEnded(page);
    await expect(write).toHaveCount(0);

    // Another tool still asks. Denied, it never runs.
    await send(page, tool("run", { command: "touch denied.txt" }));
    const command = page.getByRole("region", { name: "Allow this command?" });
    await expect(command).toContainText("touch denied.txt");
    await command.getByRole("button", { name: "Deny" }).click();
    await expect(command).toHaveCount(0);
    await runEnded(page);
    const log = thread(page);
    await log.getByRole("button", { name: /^Tried to run touch denied\.txt · / }).click();
    await log.getByRole("button", { name: /^Tried to run touch denied\.txt\s*denied/ }).click();
    await expect(log.getByText("You denied this call.")).toBeVisible();

    await filesButton(page).click();
    const panel = filesPanel(page);
    await panel.getByRole("tab", { name: "All files" }).click();
    const tree = panel.getByRole("tree", { name: "All files" });
    await expect(tree.getByRole("treeitem")).toHaveText(["a.txt", "b.txt", "c.txt"]);
  });

  test("Fork from here starts a session whose files really are as they were at that answer", async ({
    page,
  }) => {
    await startSession(page, tool("write_file", { path: "notes.txt", content: "v1\n" }));
    await expect(answer(page, /^Done\. The tool returned: Wrote notes\.txt/)).toBeVisible();
    await runEnded(page);
    await send(page, tool("write_file", { path: "notes.txt", content: "v2 with more\n" }));
    await send(page, tool("write_file", { path: "later.txt", content: "later\n" }));
    await expect(answer(page, /^Done\. The tool returned: Wrote later\.txt/)).toBeVisible();
    await runEnded(page);

    const parent = page.url();
    const log = thread(page);
    await log.getByRole("button", { name: "Fork from here" }).first().click();
    await expect(page).not.toHaveURL(parent);
    await expect(log.getByText(/^Forked from .+ at this point$/)).toBeVisible();
    await expect(log.getByText("v2 with more")).toHaveCount(0);

    // The panel reads the fork's own workspace.
    await filesButton(page).click();
    const panel = filesPanel(page);
    await panel.getByRole("tab", { name: "All files" }).click();
    await expect(panel.getByRole("treeitem")).toHaveText(["notes.txt"]);
    await panel.getByRole("treeitem", { name: "notes.txt" }).click();
    await expect(panel.getByRole("region", { name: "Contents of notes.txt" })).toHaveText(/v1/);

    // And so does the agent: it reads the first version in the fork's sandbox.
    await send(page, tool("run", { command: "cat notes.txt; ls" }));
    await expect(answer(page, "Done. The tool returned: exit code 0")).toBeVisible();
    await runEnded(page);
    await log.getByRole("button", { name: /^Ran cat notes\.txt; ls · / }).click();
    await log.getByRole("button", { name: /^Ran cat notes\.txt; ls \d/ }).click();
    await expect(log.getByText(/v1\s+notes\.txt$/)).toBeVisible();

    // The parent went on from there with a message of its own, and is as it was.
    await expect(attempts(page)).toContainText("Attempt 2 of 2");
    await attempts(page).getByRole("button", { name: "Previous attempt" }).click();
    await expect(page).toHaveURL(parent);
    await expect(answer(page, /^Done\. The tool returned: Wrote later\.txt/)).toBeVisible();
  });

  test("a view rewound to a step shows the files as that step left them, and a message sent from it goes on from them", async ({
    page,
  }) => {
    await startSession(page, tool("write_file", { path: "notes.txt", content: "v1\n" }));
    await expect(answer(page, /^Done\. The tool returned: Wrote notes\.txt/)).toBeVisible();
    await runEnded(page);
    await send(page, tool("write_file", { path: "notes.txt", content: "v2 with more\n" }));
    await expect(answer(page, /^Done\. The tool returned: Wrote notes\.txt/)).toHaveCount(2);
    await runEnded(page);

    // Each run wrote the file in its first step: the first of the two ticks is the first write.
    const parent = page.url();
    const log = thread(page);
    const bar = page.getByRole("region", { name: "Rewind" });
    await log
      .getByRole("button", { name: "Rewind to step 1: wrote notes.txt", exact: true })
      .first()
      .click();
    await expect(bar).toContainText("Rewound to step 1 of the first run");
    await expect(
      log.getByText("You are here. What follows has not happened at this point."),
    ).toBeVisible();

    // The panel opens on the files of that step, read from the snapshot the server took there.
    const panel = filesPanel(page);
    await expect(
      panel.getByText(/^Files as they were after step 1 of the first run\./),
    ).toBeVisible();
    await panel.getByRole("tab", { name: "All files" }).click();
    await panel.getByRole("treeitem", { name: "notes.txt" }).click();
    const contents = panel.getByRole("region", { name: "Contents of notes.txt" });
    await expect(contents).toContainText("v1");
    await expect(contents).not.toContainText("v2 with more");

    // The message goes on from there in a fork: its sandbox has the first version of the file.
    await messageBox(page).fill(tool("run", { command: "cat notes.txt" }));
    await page.getByRole("button", { name: "Continue from here in a new session" }).click();
    await expect(page).not.toHaveURL(parent);
    await expect(log.getByText(/^Forked from .+ at this point$/)).toBeVisible();
    await expect(answer(page, "Done. The tool returned: exit code 0")).toBeVisible();
    await runEnded(page);
    await expect(bar).toHaveCount(0);
    await log.getByRole("button", { name: /^Ran cat notes\.txt · / }).click();
    await log.getByRole("button", { name: /^Ran cat notes\.txt \d/ }).click();
    await expect(log.getByText(/^exit code 0\s+v1$/)).toBeVisible();
    await panel.getByRole("treeitem", { name: "notes.txt" }).click();
    await expect(contents).toContainText("v1");
    await expect(contents).not.toContainText("v2 with more");

    // The first session is as it was, at its own end.
    await log.getByRole("link").first().click();
    await expect(page).toHaveURL(parent);
    await expect(answer(page, /^Done\. The tool returned: Wrote notes\.txt/)).toHaveCount(2);
    await expect(bar).toHaveCount(0);
  });

  test("Edit message sends the new words in a new session, with the files as they were before it", async ({
    page,
  }) => {
    await startSession(page, tool("write_file", { path: "notes.txt", content: "v1\n" }));
    await expect(answer(page, /^Done\. The tool returned: Wrote notes\.txt/)).toBeVisible();
    await runEnded(page);
    await send(page, tool("write_file", { path: "notes.txt", content: "v2\n" }));
    await expect(answer(page, /^Done\. The tool returned: Wrote notes\.txt/)).toHaveCount(2);
    await runEnded(page);

    const parent = page.url();
    const log = thread(page);
    await log.getByRole("button", { name: "Edit message" }).nth(1).click();
    const editor = log.getByRole("textbox", { name: "Edit message" });
    await editor.fill(tool("run", { command: "cat notes.txt" }));
    await log.getByRole("button", { name: "Send", exact: true }).click();

    await expect(page).not.toHaveURL(parent);
    await expect(answer(page, "Done. The tool returned: exit code 0")).toBeVisible();
    await runEnded(page);
    await log.getByRole("button", { name: /^Ran cat notes\.txt · / }).click();
    await log.getByRole("button", { name: /^Ran cat notes\.txt \d/ }).click();
    await expect(log.getByText(/^exit code 0\s+v1$/)).toBeVisible();

    await page.goto(parent);
    await expect(answer(page, /^Done\. The tool returned: Wrote notes\.txt/)).toHaveCount(2);
    await expect(log.getByText("You: !tool run")).toHaveCount(0);
  });

  test("Try again starts the message over in a session with the files as they were, and the tree has both", async ({
    page,
    request,
  }) => {
    await startSession(page, tool("write_file", { path: "notes.txt", content: "v1\n" }));
    await expect(answer(page, /^Done\. The tool returned: Wrote notes\.txt/)).toBeVisible();
    await runEnded(page);
    // A command that can tell whether it has run on these files before.
    const command = "test ! -e seen.txt && touch seen.txt && echo first time here";
    await send(page, tool("run", { command }));
    const work = thread(page).getByRole("button", { name: /^Ran test ! -e seen\.txt/ });
    await expect(answer(page, "Done. The tool returned: exit code 0")).toBeVisible();
    await runEnded(page);
    await expect(attempts(page)).toHaveCount(0);
    await expect(forksButton(page)).toHaveCount(0);

    const first = page.url();
    await thread(page).getByRole("button", { name: "Try again" }).last().click();
    await expect(page).not.toHaveURL(first);
    await expect(attempts(page)).toContainText("Attempt 2 of 2");
    await expect(answer(page, "Done. The tool returned: exit code 0")).toBeVisible();
    await runEnded(page);
    // It went through again, so the file of the first attempt was not there.
    await work.first().click();
    await work.nth(1).click();
    await expect(thread(page).getByText(/^exit code 0\s+first time here$/)).toBeVisible();

    const second = page.url();
    const names = async (listed: string[]) => {
      for (const name of listed) {
        await expect(attempts(page).getByRole("img", { name })).toBeVisible();
      }
    };
    await names(["Attempt 1: completed", "Attempt 2: completed"]);
    await attempts(page).getByRole("button", { name: "Previous attempt" }).click();
    await expect(attempts(page)).toContainText("Attempt 1 of 2");
    await expect(page).toHaveURL(first);
    await names(["Attempt 1: completed", "Attempt 2: completed"]);

    await expect(forksButton(page)).toHaveAccessibleName("Forks 1");
    await forksButton(page).click();
    const rows = forkTree(page).getByRole("treeitem");
    await expect(rows).toHaveCount(2);
    await expect(rows.first()).toHaveAccessibleName(/^!tool write_file .+ completed$/);
    await expect(rows.first()).toHaveAttribute("aria-current", "page");
    await expect(rows.last()).toHaveAccessibleName(/^!tool run .+ attempt 2, completed$/);
    await rows.last().click();
    await expect(page).toHaveURL(second);
    await expect(attempts(page)).toContainText("Attempt 2 of 2");

    // The two are one row of the list, and are deleted as one.
    await expect(rail(page).getByRole("listitem")).toHaveCount(1);
    await page.reload();
    await expect(rail(page).getByRole("listitem")).toHaveCount(1);
    await page.getByRole("button", { name: "Session menu" }).click();
    await page.getByRole("menuitem", { name: "Delete" }).click();
    await page
      .getByRole("dialog", { name: "Delete both sessions?" })
      .getByRole("button", { name: "Delete 2 sessions" })
      .click();
    await expect(rail(page).getByText(/^No sessions yet\./)).toBeVisible();
    await expect
      .poll(async () => {
        const listed = await request.get("/v1/sessions");
        return ((await listed.json()) as { sessions: unknown[] }).sessions.length;
      })
      .toBe(0);
  });

  test("a fork from a step has no result in the tree until it has a run of its own", async ({
    page,
  }) => {
    const task = tool("write_file", { path: "notes.txt", content: "v1\n" });
    await startSession(page, task);
    await expect(answer(page, /^Done\. The tool returned: Wrote notes\.txt/)).toBeVisible();
    await runEnded(page);
    const parent = page.url();
    const log = thread(page);
    await log.getByRole("button", { name: /^Wrote notes\.txt · / }).click();
    await log.getByRole("button", { name: /^Wrote notes\.txt \d/ }).click();
    await log.getByRole("button", { name: "Fork from this step" }).click();
    await expect(page).not.toHaveURL(parent);
    await expect(log.getByText(/^Forked from .+ at this point$/)).toBeVisible();
    await runEnded(page);

    // The server has closed the run that the fork was cut from, as cancelled.
    const rows = forkTree(page).getByRole("treeitem");
    await forksButton(page).click();
    await expect(rows.last()).toHaveAccessibleName("No message yet");
    await expect(rows.last()).toHaveAttribute("aria-current", "page");
    await rows.first().click();
    await expect(page).toHaveURL(parent);
    await expect(attempts(page)).toHaveCount(0);
    await forksButton(page).click();
    await expect(rows.first()).toHaveAccessibleName(/ completed$/);
    await expect(rows.last()).toHaveAccessibleName("No message yet");

    await rows.last().click();
    await expect(log.getByText(/^Forked from .+ at this point$/)).toBeVisible();
    await send(page, "!say gone on");
    await expect(answer(page, "gone on")).toBeVisible();
    await runEnded(page);
    await forksButton(page).click();
    await expect(rows.last()).toHaveAccessibleName("!say gone on completed");
  });

  test("a note a session saves is shown to the next one, until it is deleted on the Memory page", async ({
    page,
  }) => {
    const fact = "The tests are run with make check.";
    const shown = () => thread(page).getByRole("button", { name: /^The agent was shown/ });
    /** A new session with memory on, which is given `task`. */
    const withMemory = async (task: string) => {
      await page.goto("/#/new");
      await page.getByRole("button", { name: "Session settings" }).click();
      await page.getByRole("switch", { name: /^Memory/ }).check();
      await page.keyboard.press("Escape");
      await messageBox(page).fill(task);
      await sendButton(page).click();
      await expect(page).toHaveURL(/#\/s\//);
    };

    await withMemory(tool("remember", { text: fact }));
    await expect(answer(page, /^Done\. The tool returned: Saved as note note_/)).toBeVisible();
    await runEnded(page);
    await expect(
      thread(page).getByRole("button", { name: /^Saved the note “The tests are run/ }),
    ).toBeVisible();
    // There was no note yet when this one started.
    await expect(shown()).toHaveCount(0);
    const first = sessionId(page);

    await withMemory("!say one");
    await expect(answer(page, "one")).toBeVisible();
    await runEnded(page);
    await expect(shown()).toHaveText("The agent was shown 1 note from earlier sessions");
    await shown().click();
    await expect(thread(page).getByRole("listitem")).toHaveText([fact]);

    await rail(page).getByRole("button", { name: "Memory", exact: true }).click();
    const notes = page.getByRole("list", { name: "Notes" }).getByRole("listitem");
    await expect(notes).toHaveCount(1);
    await expect(notes).toContainText(fact);
    await expect(notes).toContainText("Saved by the agent");
    await expect(notes.getByRole("link")).toHaveAttribute("href", `#/s/${first}`);
    await notes.getByRole("button", { name: /^Delete the note/ }).click();
    await expect(page.getByText(/^No notes yet\./)).toBeVisible();

    await withMemory("!say two");
    await expect(answer(page, "two")).toBeVisible();
    await runEnded(page);
    await expect(shown()).toHaveCount(0);
  });

  test("a deleted session is gone from the list, from the server, and so is its sandbox", async ({
    page,
    request,
  }) => {
    await startSession(page, tool("run", { command: "echo here" }));
    await expect(answer(page, "Done. The tool returned: exit code 0")).toBeVisible();
    await runEnded(page);
    const id = sessionId(page);
    expect(containers("open")).toContain(`st-${id}`);

    await page.getByRole("button", { name: "Session menu" }).click();
    await page.getByRole("menuitem", { name: "Delete" }).click();
    await page
      .getByRole("dialog", { name: "Delete this session?" })
      .getByRole("button", { name: "Delete", exact: true })
      .click();

    await expect(heading(page, "New session")).toBeVisible();
    await expect(rail(page).getByText(/^No sessions yet\./)).toBeVisible();
    // The row goes as soon as it is confirmed, and the server has some cleaning up to do.
    await expect.poll(async () => (await request.get(`/v1/sessions/${id}`)).status()).toBe(404);
    await expect.poll(() => containers("open")).not.toContain(`st-${id}`);
  });

  test("Stop ends a run while the answer is still arriving, and what had arrived stays", async ({
    page,
  }) => {
    await startSession(page, `!say ${words(300)}`, { model: "slow" });
    await expect(answer(page, /^w1 w2 w3 w4/)).toBeVisible();
    await stopButton(page).click();
    await expect(thread(page).getByText("The run was stopped.")).toBeVisible();
    await runEnded(page);
    await expect(answer(page, /^w1 w2 w3 w4/)).toBeVisible();
    await expect(answer(page, words(300))).toHaveCount(0);
  });

  test("a model call that waits for the one slot of its model server says so until it gets it", async ({
    page,
    request,
  }) => {
    // The first session has the slot for as long as the test needs it to.
    await startSession(page, `!say ${words(1000)}`, { model: "single" });
    await expect(answer(page, /^w1 w2 w3/)).toBeVisible({ timeout: 30_000 });
    const first = sessionId(page);

    const log = thread(page);
    await startSession(page, "!say second in line", { model: "single" });
    await expect(
      log.getByRole("button", { name: /^Waiting for a model slot step 1 · / }),
    ).toBeVisible({ timeout: 30_000 });
    await startSession(page, "!say third in line", { model: "single" });
    const waiting = log.getByRole("button", {
      name: /^Waiting for a model slot, 1 ahead when it joined step 1 · /,
    });
    await expect(waiting).toBeVisible({ timeout: 30_000 });
    const row = sessionRow(page, "!say third in line");
    await expect(row).toHaveAccessibleName("!say third in line Queued");
    // The server says it again to a page that opens the session now.
    await page.reload();
    await expect(waiting).toBeVisible();

    expect((await request.post(`/v1/sessions/${first}/cancel`)).status()).toBe(202);
    await expect(answer(page, "third in line")).toBeVisible({ timeout: 30_000 });
    await runEnded(page);
    await expect(log.getByText(/^Waiting for a model slot/)).toHaveCount(0);
    await expect(row).toHaveAccessibleName("!say third in line");
  });

  test("a message sent during a run is delivered after the turn, or cuts in when it interrupts", async ({
    page,
  }) => {
    // The run waits for approval, so it is open for as long as the test needs it to be.
    await startSession(page, tool("write_file", { path: "gate.txt", content: "open\n" }), {
      permission: "Ask first",
      model: "slow",
    });
    const card = page.getByRole("region", { name: "Allow writing this file?" });
    await expect(card).toBeVisible();
    await send(page, "!say second answer");
    const log = thread(page);
    await expect(log.getByText("Queued. Goes to the agent after this turn.")).toBeVisible();

    await card.getByRole("button", { name: "Allow", exact: true }).click();
    await expect(answer(page, /^Done\. The tool returned: Wrote gate\.txt/)).toBeVisible({
      timeout: 30_000,
    });
    await expect(answer(page, "second answer")).toBeVisible({ timeout: 30_000 });
    await runEnded(page);
    await expect(log.getByText(/^Queued\./)).toHaveCount(0);
    await expect(log.getByRole("button", { name: "Fork from here" })).toHaveCount(2);

    // A long answer on the slow model, cut off by a message that interrupts.
    await send(page, `!say ${words(400)}`);
    await expect(answer(page, /^w1 w2 w3/)).toBeVisible({ timeout: 30_000 });
    await send(page, "!say that is enough", "Interrupt now");

    // The model call is stopped where it was, the message goes in at once, and the run goes on.
    await expect(log.getByText("You: !say that is enough")).toBeVisible();
    await expect(log.getByText(/^Queued\./)).toHaveCount(0);
    // The turn before has a line like this one too: the new one is there once the call has stopped.
    const thoughts = log.getByRole("button", { name: /^Thought · / });
    await expect(thoughts).toHaveCount(2);
    await thoughts.last().click();
    await log.getByRole("button", { name: /^Model call stopped by your message/ }).click();
    await expect(log.getByText("A message you sent stopped this model call.")).toBeVisible();
    await expect(stopButton(page)).toBeVisible();

    // The scripted model reads its script again from the top, so the run is ended by hand.
    await stopButton(page).click();
    await expect(log.getByText("The run was stopped.")).toBeVisible();
    await runEnded(page);
    await expect(answer(page, words(400))).toHaveCount(0);
    // The interruption did not end the run: the third run holds both messages.
    await expect(log.getByRole("button", { name: "Fork from here" })).toHaveCount(3);
  });

  test("a page reloaded in the middle of a run picks the answer up without a gap", async ({
    page,
  }) => {
    await startSession(page, `!say ${words(60)}`, { model: "slow" });
    await expect(answer(page, /^w1 w2 w3 w4 w5 w6 w7 w8/)).toBeVisible();
    await page.reload();

    const partial = answer(page, /^w1 w2 w3 w4 w5 w6 w7 w8 w9 w10/);
    await expect(partial).toBeVisible();
    const seen = ((await partial.textContent()) ?? "").trim().split(/\s+/);
    expect(seen).toEqual(words(seen.length).split(" "));
    await expect(answer(page, words(60))).toHaveCount(1, { timeout: 30_000 });
    await runEnded(page);
  });

  test("the bundled page runs under the server's content security policy, with its own fonts", async ({
    page,
  }) => {
    const violations: string[] = [];
    page.on("console", (message) => {
      if (/Content Security Policy|Refused to/i.test(message.text()))
        violations.push(message.text());
    });
    const response = await page.reload();
    expect(response?.headers()["content-security-policy"]).toContain("default-src 'self'");
    await expect(heading(page, "New session")).toBeVisible();
    await page.evaluate(() => document.fonts.ready);
    expect(await page.evaluate(() => document.fonts.check('14px "Host Grotesk"'))).toBe(true);
    await startSession(page, "!say `code` in **Markdown**");
    await expect(thread(page).getByText("code", { exact: true })).toBeVisible();
    await runEnded(page);
    await page.evaluate(() => document.fonts.ready);
    expect(await page.evaluate(() => document.fonts.check('13px "JetBrains Mono"'))).toBe(true);
    expect(violations).toEqual([]);
  });
});

test.describe("a server with API keys", () => {
  test.use({ baseURL: SERVERS.keyed });
  let key: { id: string; secret: string };

  test.beforeEach(() => {
    key = createKey();
  });
  test.afterEach(async ({ request }) => {
    await deleteSessions(request, SERVERS.keyed, key.secret);
    try {
      revokeKey(key.id);
    } catch {
      // The test revoked it itself.
    }
  });

  test("a missing key opens the connection dialog, a wrong key is refused, and the right key works", async ({
    page,
  }) => {
    await page.goto("/#/new");
    // Nothing works without a key, so the place to enter one opens by itself and says why.
    const dialog = page.getByRole("dialog", { name: "Connection" });
    await expect(dialog.getByRole("status")).toHaveText("The server asks for an API key.");

    await dialog.getByLabel("API key").fill("st_this_is_not_a_key");
    await dialog.getByRole("button", { name: "Test connection" }).click();
    await expect(dialog.getByRole("status")).toHaveText(REFUSED);
    await dialog.getByRole("button", { name: "Save" }).click();
    await expect(dialog.getByRole("status")).toHaveText("The server refused this API key.");

    await dialog.getByRole("button", { name: "Cancel" }).click();
    const refused = page.getByRole("main").getByRole("alert").filter({ hasText: REFUSED });
    await expect(refused).toBeVisible();
    await expect(
      rail(page).getByRole("button", { name: /^Connection: API key refused, / }),
    ).toBeVisible();
    await messageBox(page).fill("!say never sent");
    await expect(sendButton(page)).toBeDisabled();

    await refused.getByRole("button", { name: "Connection" }).click();
    await dialog.getByLabel("API key").fill(key.secret);
    await dialog.getByRole("button", { name: "Test connection" }).click();
    await expect(dialog.getByRole("status")).toHaveText(
      /^Connected to Singletree .+ key accepted\.$/,
    );
    await dialog.getByRole("button", { name: "Save" }).click();
    await expect(dialog).toBeHidden();
    await expect(refused).toHaveCount(0);
    await expect(
      rail(page).getByRole("button", { name: /^Connection: .*connected/ }),
    ).toBeVisible();

    // The key rides on every call, the stream and the files included.
    await messageBox(page).fill(tool("write_file", { path: "keyed.txt", content: "with a key\n" }));
    await sendButton(page).click();
    await expect(answer(page, /^Done\. The tool returned: Wrote keyed\.txt/)).toBeVisible();
    await runEnded(page);
    await filesButton(page).click();
    await expect(
      filesPanel(page).getByRole("region", { name: "Changes in keyed.txt: 1 added, 0 removed" }),
    ).toContainText("with a key");
  });

  test("a key revoked while a session is open stops its stream and opens the connection dialog", async ({
    page,
  }) => {
    await page.addInitScript((apiKey) => {
      localStorage.setItem("singletree.connection", JSON.stringify({ baseUrl: "", apiKey }));
    }, key.secret);
    await page.goto("/#/new");
    await startSession(page, "!say before the key was revoked");
    await expect(answer(page, "before the key was revoked")).toBeVisible();
    await runEnded(page);

    revokeKey(key.id);
    // The server ends the stream at its next keepalive, 15 s apart at most.
    const dialog = page.getByRole("dialog", { name: "Connection" });
    await expect(dialog).toBeVisible({ timeout: 45_000 });
    await expect(dialog.getByRole("status")).toHaveText("The server refused this API key.");
    await expect(dialog.getByLabel("API key")).toHaveValue(key.secret);
    await dialog.getByRole("button", { name: "Test connection" }).click();
    await expect(dialog.getByRole("status")).toHaveText(REFUSED);

    // Behind the dialog the conversation is still there, with the reason it stopped.
    await dialog.getByRole("button", { name: "Cancel" }).click();
    await expect(
      page.getByRole("main").getByRole("alert").filter({ hasText: REFUSED }),
    ).toBeVisible();
    await expect(answer(page, "before the key was revoked")).toBeVisible();
  });
});

test.describe("a server that records no workspace (snapshot_max_mb = 0)", () => {
  test.use({ baseURL: SERVERS.unrecorded });
  test.afterEach(async ({ request }) => {
    await deleteSessions(request, SERVERS.unrecorded);
  });

  test("the panel and the step say that nothing was recorded, All files still lists, and a fork is refused", async ({
    page,
    request,
  }) => {
    await page.goto("/#/new");
    await startSession(page, tool("write_file", { path: "notes.txt", content: "v1\n" }));
    await expect(answer(page, /^Done\. The tool returned: Wrote notes\.txt/)).toBeVisible();
    await runEnded(page);

    // Nothing is counted as changed, because nothing can be compared.
    await expect(filesButton(page)).toHaveAccessibleName("Files");
    await expect(thread(page).getByRole("button", { name: /^\d+ files? changed/ })).toBeVisible();
    await filesButton(page).click();
    const panel = filesPanel(page);
    await expect(
      panel.getByText(
        "The workspace is too large to record, so its changes cannot be listed. All files shows the files as they are now.",
      ),
    ).toBeVisible();
    await panel.getByRole("tabpanel").getByRole("button", { name: "All files" }).click();
    await panel.getByRole("treeitem", { name: "notes.txt" }).click();
    await expect(panel.getByRole("region", { name: "Contents of notes.txt" })).toContainText("v1");

    const log = thread(page);
    await log.getByRole("button", { name: /^Wrote notes\.txt · / }).click();
    await log.getByRole("button", { name: /^Wrote notes\.txt \d/ }).click();
    await expect(
      log.getByText(
        "The files were not recorded after this step: it is over the snapshot size limit. So they cannot be shown as they were here, and a fork cannot start here.",
      ),
    ).toBeVisible();
    await expect(log.getByRole("button", { name: "Files at this step" })).toHaveCount(0);
    await expect(log.getByRole("button", { name: "Fork from this step" })).toHaveCount(0);

    // The server refuses the fork, and the page says why in its own words.
    const here = page.url();
    await log.getByRole("button", { name: "Fork from here" }).click();
    await expect(
      page.getByRole("alert").filter({
        hasText:
          "The workspace was not recorded at that point, so a fork cannot start there. Fork from another step.",
      }),
    ).toBeVisible();
    await expect(page).toHaveURL(here);
    const { sessions } = (await (await request.get("/v1/sessions")).json()) as {
      sessions: unknown[];
    };
    expect(sessions).toHaveLength(1);
  });
});

test.describe("the admin page of a server", () => {
  test.use({ baseURL: SERVERS.keyed });

  test("opens by a link made on the command line, and shows a user and what they did", async ({
    page,
    request,
  }) => {
    // A user with an email, who starts a session and has the agent answer in one run.
    const user = singletree("keyed", "tenants", "create", "ada", "--email", "ada@example.com");
    const secret = singletree("keyed", "keys", "create", "--tenant", user.stdout).stdout;
    const headers = { Authorization: `Bearer ${secret}` };
    const sessions = `${SERVERS.keyed}/v1/sessions`;
    const created = await request.post(sessions, { headers, data: { title: "Say hello" } });
    const { id } = (await created.json()) as { id: string };
    const sent = await request.post(`${sessions}/${id}/messages`, {
      headers,
      data: { text: "!say hello", message_id: "admin-flow-1", delivery: "after_turn" },
    });
    expect(sent.ok()).toBe(true);

    const link = singletree("keyed", "admin", "link", ADMIN).stdout;
    expect(link).toContain(`${SERVERS.keyed}/admin#code=`);
    await page.goto(link);
    await expect(page).toHaveURL(`${SERVERS.keyed}/admin`);
    await expect(page.getByText(ADMIN)).toBeVisible();

    const users = page.getByRole("region", { name: "Users" });
    const row = users.getByRole("row").filter({ hasText: "ada@example.com" });
    const cell = (n: number) => row.getByRole("cell").nth(n);
    // The list is read once a minute, so the page is loaded again until the run is in it.
    await expect(async () => {
      await page.reload();
      await expect(cell(3)).toHaveText("Today", { timeout: 2000 });
      await expect(cell(6)).toHaveText("1", { timeout: 2000 });
      await expect(cell(7)).not.toHaveText("0", { timeout: 2000 });
    }).toPass({ timeout: 30_000 });
    // One session and one key.
    await expect(cell(4)).toHaveText("1");
    await expect(cell(5)).toHaveText("1");

    // The server has two users, its first one and this one, and only this one has an email.
    const tile = (label: string) =>
      page
        .locator(".tile")
        .filter({ has: page.getByText(label, { exact: true }) })
        .locator(".value");
    await expect(tile("Users")).toHaveText("2");
    const server = page.getByRole("region", { name: "Server", exact: true });
    await expect(server.getByText(/^sqlite, schema \d+$/)).toBeVisible();
    await expect(server.getByText("API keys", { exact: true })).toBeVisible();

    await users.getByRole("button", { name: "Open ada" }).click();
    const panel = page.getByRole("dialog", { name: "ada" });
    await expect(panel.getByText("ada@example.com")).toBeVisible();
    // A key is told apart by how its secret begins.
    await expect(panel.getByText(secret.slice(0, 10))).toBeVisible();
    await panel.getByRole("button", { name: "Close" }).click();

    await page.getByRole("button", { name: "Sign out" }).click();
    await expect(page.getByRole("heading", { name: "You are signed out" })).toBeVisible();
    // The link has been used.
    await page.goto(link);
    await expect(
      page.getByRole("heading", { name: "That sign-in link does not work" }),
    ).toBeVisible();
    await deleteSessions(request, SERVERS.keyed, secret);
  });
});
