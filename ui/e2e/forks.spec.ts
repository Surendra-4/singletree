// Forks: from the end of a run, from a step, from a message that is sent again in other words,
// and what the page says when the server refuses one.

import { expect, type Page, test } from "@playwright/test";
import {
  filesButton,
  filesPanel,
  heading,
  messageBox,
  openApp,
  openSession,
  runEnded,
  send,
  sessionRow,
  startSession,
  thread,
  tool,
} from "./util";

const LAYOUT = "Summarise the repo layout";
const REFUSED =
  "The workspace was not recorded at that point, so a fork cannot start there. Fork from another step.";

test.beforeEach(async ({ page, request }) => {
  await openApp(page, request);
});

const forkMark = (page: Page) => thread(page).getByText(/^Forked from .+ at this point$/);

/** A session with two turns: the first writes a.txt, the second changes it and writes b.txt. */
async function twoTurns(page: Page) {
  await startSession(
    page,
    `${tool("write_file", { path: "a.txt", content: "as first written\n" })}\n!say Turn one.`,
  );
  await expect(thread(page).getByText("Turn one.")).toBeVisible();
  await runEnded(page);
  await send(
    page,
    [
      tool("edit_file", { path: "a.txt", old_text: "as first written", new_text: "as changed" }),
      tool("write_file", { path: "b.txt", content: "b\n" }),
      "!say Turn two.",
    ].join("\n"),
  );
  await expect(thread(page).getByText("Turn two.")).toBeVisible();
  await runEnded(page);
}

test("Fork from here opens a new session with the conversation so far and a mark that leads back", async ({
  page,
}) => {
  await openSession(page, LAYOUT);
  const parent = page.url();
  await thread(page).getByRole("button", { name: "Fork from here" }).click();

  await expect(page).not.toHaveURL(parent);
  await expect(page).toHaveURL(/#\/s\//);
  await expect(heading(page, LAYOUT)).toBeVisible();
  const log = thread(page);
  await expect(log.getByText("The repository is a small Python package:")).toBeVisible();
  await expect(forkMark(page)).toBeVisible();
  // Both sessions are in the list, and the fork is the open one.
  await expect(sessionRow(page, LAYOUT)).toHaveCount(2);
  await expect(sessionRow(page, LAYOUT).first()).toHaveAttribute("aria-current", "page");

  // The fork goes its own way.
  await send(page, "!say said in the fork");
  await expect(log.getByText("said in the fork", { exact: true })).toBeVisible();
  await runEnded(page);

  await forkMark(page).getByRole("link", { name: LAYOUT }).click();
  await expect(page).toHaveURL(parent);
  await expect(log.getByText("The repository is a small Python package:")).toBeVisible();
  await expect(log.getByText("said in the fork")).toHaveCount(0);
  await expect(forkMark(page)).toHaveCount(0);
});

test("Fork from here at an earlier answer leaves out what came after it, files included", async ({
  page,
}) => {
  await twoTurns(page);
  const parent = page.url();
  await thread(page).getByRole("button", { name: "Fork from here" }).first().click();
  await expect(page).not.toHaveURL(parent);

  const log = thread(page);
  await expect(log.getByText("Turn one.")).toBeVisible();
  await expect(forkMark(page)).toBeVisible();
  await expect(log.getByText("Turn two.")).toHaveCount(0);

  await filesButton(page).click();
  const panel = filesPanel(page);
  await panel.getByRole("tab", { name: "All files" }).click();
  await expect(panel.getByRole("treeitem", { name: "b.txt" })).toHaveCount(0);
  await panel.getByRole("treeitem", { name: "a.txt" }).click();
  await expect(panel.getByRole("region", { name: "Contents of a.txt" })).toContainText(
    "as first written",
  );
});

test("Fork from this step starts from the files as that step left them", async ({ page }) => {
  await twoTurns(page);
  const parent = page.url();
  const log = thread(page);
  await log.getByRole("button", { name: /^Edited a\.txt, wrote b\.txt · / }).click();
  await log.getByRole("button", { name: /^Edited a\.txt \d/ }).click();
  await log.getByRole("button", { name: "Fork from this step" }).click();

  await expect(page).not.toHaveURL(parent);
  await expect(forkMark(page)).toBeVisible();
  await expect(log.getByText("Turn one.")).toBeVisible();
  await expect(log.getByText("Turn two.")).toHaveCount(0);

  // a.txt has the edit, and b.txt was not written yet.
  await filesButton(page).click();
  const panel = filesPanel(page);
  await panel.getByRole("tab", { name: "All files" }).click();
  await expect(panel.getByRole("treeitem", { name: "b.txt" })).toHaveCount(0);
  await panel.getByRole("treeitem", { name: "a.txt" }).click();
  const contents = panel.getByRole("region", { name: "Contents of a.txt" });
  await expect(contents).toContainText("as changed");

  // What the fork changes from here on is counted against the fork point.
  await send(
    page,
    `${tool("edit_file", { path: "a.txt", old_text: "as changed", new_text: "changed in the fork" })}\n!say Forked on.`,
  );
  await expect(log.getByText("Forked on.")).toBeVisible();
  await runEnded(page);
  await panel.getByRole("tab", { name: /^Changes/ }).click();
  await expect(
    panel.getByRole("list", { name: "Changed files" }).getByRole("button"),
  ).toHaveAccessibleName("a.txt +1 −1");
  await expect(
    panel.getByRole("region", { name: "Changes in a.txt: 1 added, 1 removed" }),
  ).toContainText("changed in the fork");
});

test("a fork the server refuses leaves the session open and says why, until dismissed", async ({
  page,
}) => {
  await startSession(
    page,
    `${tool("write_file", { path: "big.txt", content: "x".repeat(55_000) })}\n!say Written.`,
  );
  await expect(thread(page).getByText("Written.")).toBeVisible();
  await runEnded(page);
  const here = page.url();
  await thread(page).getByRole("button", { name: "Fork from here" }).click();

  const notice = page.getByRole("alert").filter({ hasText: REFUSED });
  await expect(notice).toBeVisible();
  await expect(page).toHaveURL(here);
  await expect(thread(page).getByRole("button", { name: "Fork from here" })).toBeEnabled();
  await notice.getByRole("button", { name: "Dismiss" }).click();
  await expect(notice).toHaveCount(0);
});

test("Edit message sends the new words in a new session and leaves this one as it is", async ({
  page,
}) => {
  await twoTurns(page);
  const parent = page.url();
  const log = thread(page);
  await log.getByRole("button", { name: "Edit message" }).nth(1).click();

  const editor = log.getByRole("textbox", { name: "Edit message" });
  await expect(editor).toBeFocused();
  await expect(editor).toHaveValue(/^!tool edit_file /);
  await expect(
    log.getByText(
      "Sending continues in a new session, with the files as they were before this message. This session stays as it is.",
    ),
  ).toBeVisible();

  // Cancel puts the message back as it was.
  await log.getByRole("button", { name: "Cancel" }).click();
  await expect(editor).toHaveCount(0);
  await expect(log.getByText("Turn two.")).toBeVisible();

  await log.getByRole("button", { name: "Edit message" }).nth(1).click();
  await editor.fill("!say Turn two, said differently.");
  await log.getByRole("button", { name: "Send", exact: true }).click();

  await expect(page).not.toHaveURL(parent);
  await expect(log.getByText("Turn two, said differently.", { exact: true })).toBeVisible();
  await runEnded(page);
  await expect(log.getByText("Turn one.")).toBeVisible();
  await expect(log.getByText("Turn two.", { exact: true })).toHaveCount(0);
  await expect(forkMark(page)).toBeVisible();

  // The files are those of the first turn: the second turn's changes never happened here.
  await filesButton(page).click();
  const panel = filesPanel(page);
  await panel.getByRole("tab", { name: "All files" }).click();
  await expect(panel.getByRole("treeitem", { name: "b.txt" })).toHaveCount(0);
  await panel.getByRole("treeitem", { name: "a.txt" }).click();
  await expect(panel.getByRole("region", { name: "Contents of a.txt" })).toContainText(
    "as first written",
  );

  // The first session still ends with its own second turn.
  await page.goto(parent);
  await expect(log.getByText("Turn two.", { exact: true })).toBeVisible();
  await expect(log.getByText("Turn two, said differently.")).toHaveCount(0);
});

test("an edited message that cannot be forked keeps the editor open and says why", async ({
  page,
}) => {
  await startSession(
    page,
    `${tool("write_file", { path: "big.txt", content: "x".repeat(55_000) })}\n!say Written.`,
  );
  await expect(thread(page).getByText("Written.")).toBeVisible();
  await runEnded(page);
  await send(page, "!say Second.");
  await expect(thread(page).getByText("Second.", { exact: true })).toBeVisible();
  await runEnded(page);
  const here = page.url();

  const log = thread(page);
  await log.getByRole("button", { name: "Edit message" }).nth(1).click();
  const editor = log.getByRole("textbox", { name: "Edit message" });
  await editor.fill("!say Second, again.");
  await editor.press("Enter");

  await expect(log.getByText(REFUSED)).toBeVisible();
  await expect(editor).toHaveValue("!say Second, again.");
  await expect(page).toHaveURL(here);
  await editor.press("Escape");
  await expect(editor).toHaveCount(0);
  await expect(log.getByText("You: !say Second.")).toBeVisible();
  await expect(messageBox(page)).toBeVisible();
});
