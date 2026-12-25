// The files panel: what the session changed, every file of the workspace, the files as they
// were at an earlier step, and what it says when there is nothing to show.

import type { Page } from "@playwright/test";
import {
  expect,
  filesButton,
  filesPanel,
  messageBox,
  openApp,
  runEnded,
  said,
  sendButton,
  startSession,
  test,
  thread,
  tool,
} from "./util";

/** One run that writes a file, changes it, and writes two more, one of them in a folder. */
const NOTES = [
  tool("write_file", { path: "notes.txt", content: "first line\nkept line\n" }),
  tool("edit_file", { path: "notes.txt", old_text: "first line", new_text: "second line" }),
  tool("write_file", { path: "todo.md", content: "- one\n- two\n- three\n" }),
  tool("write_file", { path: "docs/guide/intro.md", content: "# Intro\n\nStart here.\n" }),
  "!say Notes written.",
].join("\n");
const NOTES_WORK = /^Wrote notes\.txt, edited notes\.txt, wrote 2 files/;

test.beforeEach(async ({ page, mock }) => {
  await openApp(page, mock);
});

async function writeNotes(page: Page) {
  await startSession(page, NOTES);
  await expect(said(page, "Notes written.")).toBeVisible();
  await runEnded(page);
}

const changedFile = (page: Page, name: RegExp) =>
  filesPanel(page).getByRole("list", { name: "Changed files" }).getByRole("button", { name });

test("Files opens the changes of the session with the diff of a changed file", async ({ page }) => {
  await writeNotes(page);
  const panel = filesPanel(page);
  await expect(panel).toHaveCount(0);
  await expect(filesButton(page)).toHaveAttribute("aria-pressed", "false");
  await expect(filesButton(page)).toHaveAccessibleName("Files 3 changed");
  await filesButton(page).click();

  await expect(panel).toBeVisible();
  await expect(filesButton(page)).toHaveAttribute("aria-pressed", "true");
  await expect(panel.getByRole("tab", { name: "Changes 3" })).toHaveAttribute(
    "aria-selected",
    "true",
  );
  await expect(panel.getByRole("tab", { name: "All files" })).toHaveAttribute(
    "aria-selected",
    "false",
  );
  // Only what the session changed is listed, not the files it began with.
  await expect(panel.getByRole("list", { name: "Changed files" }).getByRole("button")).toHaveCount(
    3,
  );

  // A new file is marked new, with how many lines it has.
  const notes = changedFile(page, /^notes\.txt new \+2$/);
  await notes.click();
  await expect(notes).toHaveAttribute("aria-current", "true");
  const diff = panel.getByRole("region", { name: "Changes in notes.txt: 2 added, 0 removed" });
  await expect(diff).toContainText("second line");
  await expect(diff).toContainText("kept line");
  await expect(diff).not.toContainText("first line");

  const todo = changedFile(page, /^todo\.md new \+3$/);
  await todo.click();
  await expect(todo).toHaveAttribute("aria-current", "true");
  await expect(notes).not.toHaveAttribute("aria-current", "true");
  await expect(
    panel.getByRole("region", { name: "Changes in todo.md: 3 added, 0 removed" }),
  ).toContainText("- two");

  await panel.getByRole("button", { name: "Close files" }).click();
  await expect(panel).toHaveCount(0);
  await expect(filesButton(page)).toHaveAttribute("aria-pressed", "false");
});

test.fixme("a changed file in a folder is named by its path, as it is written", {
  annotation: {
    type: "bug",
    description:
      "The name of a changed file in a folder has a space inside its path: docs/guide/ intro.md new +3.",
  },
}, async ({ page }) => {
  await writeNotes(page);
  await filesButton(page).click();
  const intro = changedFile(page, /intro\.md/);
  await expect(intro).toHaveAccessibleName("docs/guide/intro.md new +3");
  await intro.click();
  await expect(
    filesPanel(page).getByRole("region", {
      name: "Changes in docs/guide/intro.md: 3 added, 0 removed",
    }),
  ).toContainText("Start here.");
});

test("the files changed under an answer open the panel on the first of them", async ({ page }) => {
  await writeNotes(page);
  // The row names the first files the agent touched, with their line counts.
  await thread(page)
    .getByRole("button", { name: "3 files changed notes.txt +2 todo.md +3" })
    .click();
  const panel = filesPanel(page);
  await expect(panel.getByRole("tab", { name: /^Changes/ })).toHaveAttribute(
    "aria-selected",
    "true",
  );
  await expect(changedFile(page, /^notes\.txt/)).toHaveAttribute("aria-current", "true");
  await expect(panel.getByRole("region", { name: /^Changes in notes\.txt: / })).toBeVisible();
});

test("All files lists the workspace as a tree, and a file opens and closes under it", async ({
  page,
}) => {
  await writeNotes(page);
  await filesButton(page).click();
  const panel = filesPanel(page);
  await panel.getByRole("tab", { name: "All files" }).click();
  await expect(panel.getByRole("tab", { name: "All files" })).toHaveAttribute(
    "aria-selected",
    "true",
  );

  const tree = panel.getByRole("tree", { name: "All files" });
  await expect(tree.getByRole("treeitem", { name: "notes.txt" })).toBeVisible();
  const docs = tree.getByRole("treeitem", { name: "docs", exact: true });
  await expect(docs).toHaveAttribute("aria-expanded", "false");
  await expect(tree.getByRole("treeitem", { name: "intro.md" })).toHaveCount(0);
  await docs.click();
  await expect(docs).toHaveAttribute("aria-expanded", "true");
  await tree.getByRole("treeitem", { name: "guide" }).click();
  const intro = tree.getByRole("treeitem", { name: "intro.md" });
  await expect(intro).toHaveAttribute("aria-level", "3");
  await intro.click();
  await expect(intro).toHaveAttribute("aria-selected", "true");

  const contents = panel.getByRole("region", { name: "Contents of docs/guide/intro.md" });
  await expect(contents).toContainText("# Intro");
  await expect(contents).toContainText("Start here.");
  await panel.getByRole("button", { name: "Close file", exact: true }).click();
  await expect(contents).toHaveCount(0);
  await expect(intro).toHaveAttribute("aria-selected", "false");

  // A folder folds again, with what is in it.
  await docs.click();
  await expect(tree.getByRole("treeitem", { name: "guide" })).toHaveCount(0);
});

test("Files at this step shows the files as they were then, and Back to latest returns", async ({
  page,
}) => {
  await writeNotes(page);
  const log = thread(page);
  await log.getByRole("button", { name: NOTES_WORK }).click();
  await log.getByRole("button", { name: /^Wrote notes\.txt \d/ }).click();
  await log.getByRole("button", { name: "Files at this step" }).click();

  const panel = filesPanel(page);
  await expect(panel.getByText("Files as they were after step 1.")).toBeVisible();
  const diff = panel.getByRole("region", { name: "Changes in notes.txt: 2 added, 0 removed" });
  await expect(diff).toContainText("first line");
  await expect(diff).not.toContainText("second line");
  // The later files were not there yet.
  await expect(changedFile(page, /^todo\.md/)).toHaveCount(0);
  await expect(changedFile(page, /intro\.md/)).toHaveCount(0);

  await panel.getByRole("tab", { name: "All files" }).click();
  const tree = panel.getByRole("tree", { name: "All files" });
  await expect(tree.getByRole("treeitem", { name: "docs", exact: true })).toHaveCount(0);
  await tree.getByRole("treeitem", { name: "notes.txt" }).click();
  const contents = panel.getByRole("region", { name: "Contents of notes.txt" });
  await expect(contents).toContainText("first line");

  // The open file stays open across the two points, and shows what each has.
  await panel.getByRole("button", { name: "Back to latest" }).click();
  await expect(panel.getByText(/^Files as they were/)).toHaveCount(0);
  await expect(contents).toContainText("second line");
  await expect(contents).not.toContainText("first line");
  await expect(tree.getByRole("treeitem", { name: "docs", exact: true })).toBeVisible();
});

test("a file too large to show says so in the changes and in the file view", async ({ page }) => {
  await startSession(
    page,
    `${tool("write_file", { path: "big.txt", content: "x".repeat(21_000) })}\n!say Written.`,
  );
  await expect(said(page, "Written.")).toBeVisible();
  await filesButton(page).click();
  const panel = filesPanel(page);
  await changedFile(page, /^big\.txt/).click();
  await expect(
    panel.getByText(
      "This file is too large to show, so there is no line diff. The server serves files up to 1 MB.",
    ),
  ).toBeVisible();

  await panel.getByRole("tab", { name: "All files" }).click();
  await panel.getByRole("treeitem", { name: "big.txt" }).click();
  await expect(
    panel.getByText("This file is too large to show. The server serves files up to 1 MB."),
  ).toBeVisible();
  await expect(panel.getByRole("region", { name: "Contents of big.txt" })).toHaveCount(0);
});

test("a workspace too large to record cannot list its changes, and All files still has the files", async ({
  page,
}) => {
  await startSession(
    page,
    `${tool("write_file", { path: "big.txt", content: "x".repeat(55_000) })}\n!say Written.`,
  );
  await expect(said(page, "Written.")).toBeVisible();
  await runEnded(page);
  await expect(filesButton(page)).toHaveAccessibleName("Files");
  await filesButton(page).click();

  const panel = filesPanel(page);
  await expect(
    panel.getByText(
      "The workspace is too large to record, so its changes cannot be listed. All files shows the files as they are now.",
    ),
  ).toBeVisible();
  await panel.getByRole("tabpanel").getByRole("button", { name: "All files" }).click();
  await expect(panel.getByRole("tab", { name: "All files" })).toHaveAttribute(
    "aria-selected",
    "true",
  );
  await expect(panel.getByRole("treeitem", { name: "big.txt" })).toBeVisible();

  // The step says that there is no record of it, and offers neither its files nor a fork.
  const log = thread(page);
  await log.getByRole("button", { name: /^Wrote big\.txt · / }).click();
  await log.getByRole("button", { name: /^Wrote big\.txt \d/ }).click();
  await expect(
    log.getByText(
      "The files were not recorded after this step: it is over the snapshot size limit. So they cannot be shown as they were here, and a fork cannot start here.",
    ),
  ).toBeVisible();
  await expect(log.getByRole("button", { name: "Files at this step" })).toHaveCount(0);
  await expect(log.getByRole("button", { name: "Fork from this step" })).toHaveCount(0);
});

test("a session that does not record its workspace says so, and All files still has the files", async ({
  page,
}) => {
  await page.getByRole("button", { name: "Session settings" }).click();
  await page.getByRole("switch", { name: /^Snapshots/ }).uncheck();
  await page.keyboard.press("Escape");
  await messageBox(page).fill(`${tool("write_file", { path: "a.txt", content: "a\n" })}\n!say Ok.`);
  await sendButton(page).click();
  await expect(said(page, "Ok.")).toBeVisible();
  await runEnded(page);

  await filesButton(page).click();
  const panel = filesPanel(page);
  await expect(
    panel.getByText(
      "This session does not record the workspace, so its changes cannot be listed. All files shows the files as they are now.",
    ),
  ).toBeVisible();
  await panel.getByRole("tab", { name: "All files" }).click();
  await panel.getByRole("treeitem", { name: "a.txt" }).click();
  await expect(panel.getByRole("region", { name: "Contents of a.txt" })).toBeVisible();
});

test("before the agent has changed a file the panel says that the files are as they began", async ({
  page,
}) => {
  await startSession(page, "!say Nothing to do.");
  await expect(said(page, "Nothing to do.")).toBeVisible();
  await filesButton(page).click();
  const panel = filesPanel(page);
  await expect(
    panel.getByText("No changes. The files are as they were when the session began."),
  ).toBeVisible();
  await expect(panel.getByRole("tab", { name: "Changes", exact: true })).toBeVisible();
});

test("a list that could not be loaded says why, and Try again loads it", async ({ page }) => {
  await writeNotes(page);
  await page.route("**/diff?*", (route) => route.abort());
  await page.reload();
  await expect(said(page, "Notes written.")).toBeVisible();
  await filesButton(page).click();
  const panel = filesPanel(page);
  const failed = panel.getByRole("alert");
  await expect(failed).toContainText("Could not reach the server.");

  await page.unroute("**/diff?*");
  await failed.getByRole("button", { name: "Try again" }).click();
  await expect(failed).toHaveCount(0);
  await expect(changedFile(page, /^notes\.txt/)).toBeVisible();
});

test("the panel follows the run: a file the agent writes while it is open appears in the list", async ({
  page,
}) => {
  await startSession(page, `${tool("write_file", { path: "a.txt", content: "a\n" })}\n!say One.`);
  await expect(said(page, "One.")).toBeVisible();
  await filesButton(page).click();
  await expect(changedFile(page, /^a\.txt new/)).toBeVisible();
  await expect(changedFile(page, /^b\.txt/)).toHaveCount(0);

  await messageBox(page).fill(
    `${tool("write_file", { path: "b.txt", content: "b\n" })}\n!say Two.`,
  );
  await messageBox(page).press("Enter");
  await expect(said(page, "Two.")).toBeVisible();
  await expect(changedFile(page, /^b\.txt new/)).toBeVisible();
  await expect(changedFile(page, /^a\.txt new/)).toBeVisible();
});
