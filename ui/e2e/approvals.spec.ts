// Approvals: the call that waits for the user, and the ways to answer it.

import type { Page } from "@playwright/test";
import {
  expect,
  filesButton,
  filesPanel,
  messageBox,
  openApp,
  openSession,
  runEnded,
  send,
  sessionRow,
  startSession,
  stopButton,
  tabTo,
  test,
  thread,
  tool,
} from "./util";

const CLI = "Add a --json flag to the CLI";

const card = (page: Page, title: string) => page.getByRole("region", { name: title });

test.beforeEach(async ({ page, mock }) => {
  await openApp(page, mock);
});

test("a call that waits shows what it would change, survives a reload, and Allow lets the run go on @core", async ({
  page,
}) => {
  await openSession(page, CLI);
  const edit = card(page, "Allow this edit?");
  await expect(edit).toBeVisible();
  await expect(edit).toContainText(
    "Permissions are set to ask, so every change to a file waits for you.",
  );
  await expect(edit).toContainText("src/cli.py");
  await expect(edit).toContainText("+7");
  await expect(edit).toContainText("−1");
  await expect(edit).toContainText('+ parser.add_argument("--json", action="store_true"');
  await expect(edit).toContainText("− print(report.as_text())");
  // A line of the change is drawn as one line, whatever tones its words are in.
  const added = edit.getByText('parser.add_argument("--json", action="store_true"');
  expect((await added.boundingBox())?.height).toBeLessThan(30);

  // The thread, the rail and the composer all say that the run waits.
  await expect(thread(page).getByRole("button", { name: /^Waiting for you step 2/ })).toBeVisible();
  await thread(page).hover();
  await expect(sessionRow(page, CLI)).toHaveAccessibleName(`${CLI} Waiting for you`);
  await expect(page).toHaveTitle(`Needs you · ${CLI}`);
  await expect(stopButton(page)).toBeVisible();

  await page.reload();
  await expect(edit).toBeVisible();
  await edit.getByRole("button", { name: "Allow", exact: true }).click();

  await expect(edit).toHaveCount(0);
  await expect(thread(page).getByText(/^Added --json to src\/cli\.py\./)).toBeVisible();
  await runEnded(page);
  await expect(sessionRow(page, CLI)).toHaveAccessibleName(CLI);
  await expect(page).toHaveTitle(`${CLI} · Singletree`);
  const work = thread(page).getByRole("button", {
    name: /^Read src\/cli\.py, edited src\/cli\.py/,
  });
  await work.click();
  await expect(thread(page).getByRole("button", { name: /^Edited src\/cli\.py \d/ })).toBeVisible();
});

test("Deny leaves the file alone, the call is marked denied and the agent says so", async ({
  page,
}) => {
  await openSession(page, CLI);
  await card(page, "Allow this edit?").getByRole("button", { name: "Deny" }).click();
  await expect(card(page, "Allow this edit?")).toHaveCount(0);

  const log = thread(page);
  await expect(
    log.getByText(/^I did not make the change because the call was denied\./),
  ).toBeVisible();
  await runEnded(page);
  await log.getByRole("button", { name: /^Read src\/cli\.py, tried to edit src\/cli\.py/ }).click();
  const denied = log.getByRole("button", { name: /^Tried to edit src\/cli\.py\s*denied/ });
  await denied.click();
  await expect(log.getByText("You denied this call.")).toBeVisible();
  // Nothing changed, so there are no files to show as changed.
  await expect(log.getByRole("button", { name: /files? changed/ })).toHaveCount(0);
});

test("Allow is for one call; Always allow covers that tool for the session, and other tools still ask", async ({
  page,
}) => {
  await startSession(page, tool("write_file", { path: "a.txt", content: "one\n" }), {
    permission: "Ask first",
  });
  const write = card(page, "Allow writing this file?");
  await expect(write).toContainText("a.txt");
  await expect(write).toContainText("+ one");
  await write.getByRole("button", { name: "Allow", exact: true }).click();
  await expect(thread(page).getByRole("button", { name: /^Wrote a\.txt · / })).toBeVisible();
  await runEnded(page);

  // Once was once: the next write asks again.
  await send(page, tool("write_file", { path: "b.txt", content: "two\n" }));
  await expect(write).toContainText("b.txt");
  await write.getByRole("button", { name: "Always allow writing files in this session" }).click();
  await expect(thread(page).getByRole("button", { name: /^Wrote b\.txt · / })).toBeVisible();
  await runEnded(page);

  // The grant covers later writes.
  await send(page, tool("write_file", { path: "c.txt", content: "three\n" }));
  await expect(thread(page).getByRole("button", { name: /^Wrote c\.txt · / })).toBeVisible();
  await runEnded(page);
  await expect(write).toHaveCount(0);

  // A command is another tool: it asks, in its own words.
  await send(page, tool("run", { command: "echo hi" }));
  const command = card(page, "Allow this command?");
  await expect(command).toContainText(
    "Permissions are set to ask, so every command waits for you.",
  );
  await expect(command).toContainText("echo hi");
  await expect(
    command.getByRole("button", { name: "Always allow commands in this session" }),
  ).toBeVisible();
  await command.getByRole("button", { name: "Allow", exact: true }).click();
  await expect(thread(page).getByRole("button", { name: /^Ran echo hi · / })).toBeVisible();
  await runEnded(page);
});

test("several calls that wait are answered one after another, and the card counts the rest", async ({
  page,
}) => {
  await startSession(
    page,
    [
      tool("write_file", { path: "one.txt", content: "1\n" }),
      `!and run ${JSON.stringify({ command: "echo two" })}`,
      `!and write_file ${JSON.stringify({ path: "three.txt", content: "3\n" })}`,
      "!say all three answered",
    ].join("\n"),
    { permission: "Ask first" },
  );

  const first = card(page, "Allow writing this file?");
  await expect(first).toContainText("one.txt");
  await expect(first).toContainText("2 more waiting");
  await first.getByRole("button", { name: "Allow", exact: true }).click();

  const second = card(page, "Allow this command?");
  await expect(second).toContainText("echo two");
  await expect(second).toContainText("1 more waiting");
  await second.getByRole("button", { name: "Deny" }).click();

  const third = card(page, "Allow writing this file?");
  await expect(third).toContainText("three.txt");
  await expect(third).not.toContainText("more waiting");
  await third.getByRole("button", { name: "Allow", exact: true }).click();

  await runEnded(page);
  await expect(page.getByRole("region", { name: /^Allow / })).toHaveCount(0);
  await thread(page)
    .getByRole("button", { name: /^Wrote one\.txt, tried to run echo two, wrote three\.txt/ })
    .click();
  await expect(
    thread(page).getByRole("button", { name: /^Tried to run echo two\s*denied/ }),
  ).toBeVisible();
});

/**
 * The card for the call that waits, once it takes keys. A card that has only just appeared
 * ignores them for a moment (400 ms), so that a key on its way to something else answers
 * nothing. The wait is on the page's own clock.
 */
async function armedCard(page: Page, title: string) {
  const waiting = card(page, title);
  await expect(waiting).toBeVisible();
  const seen = await page.evaluate(() => performance.now());
  await expect.poll(() => page.evaluate(() => performance.now())).toBeGreaterThan(seen + 500);
  return waiting;
}

test("Enter allows the waiting call from the empty message box", async ({ page }) => {
  await openSession(page, CLI);
  const edit = await armedCard(page, "Allow this edit?");
  await expect(messageBox(page)).toBeFocused();
  await page.keyboard.press("Enter");
  await expect(edit).toHaveCount(0);
  await expect(thread(page).getByText(/^Added --json to src\/cli\.py\./)).toBeVisible();
  await expect(messageBox(page)).toBeFocused();
});

test("Escape denies the waiting call from the empty message box", async ({ page }) => {
  await openSession(page, CLI);
  const edit = await armedCard(page, "Allow this edit?");
  await expect(messageBox(page)).toBeFocused();
  await page.keyboard.press("Escape");
  await expect(edit).toHaveCount(0);
  await expect(
    thread(page).getByText(/^I did not make the change because the call was denied\./),
  ).toBeVisible();
});

test("while a message is being typed, Enter sends it and the call keeps waiting", async ({
  page,
}) => {
  await openSession(page, CLI);
  const edit = await armedCard(page, "Allow this edit?");
  await messageBox(page).fill("Use argparse's own flag for it");
  await expect(page.getByRole("button", { name: "After this turn" })).toBeVisible();
  await messageBox(page).press("Enter");

  await expect(thread(page).getByText("You: Use argparse's own flag for it")).toBeVisible();
  await expect(thread(page).getByText("Queued. Goes to the agent after this turn.")).toBeVisible();
  await expect(edit).toBeVisible();
  await expect(messageBox(page)).toHaveValue("");
});

test("Escape closes a menu and the files panel first, and only then denies the call that waits", async ({
  page,
}) => {
  await openSession(page, CLI);
  const edit = await armedCard(page, "Allow this edit?");

  // A menu that is open takes the key.
  await tabTo(page, page.getByRole("button", { name: "Session menu" }), "Shift+Tab");
  await page.keyboard.press("Enter");
  await expect(page.getByRole("menu", { name: "Session menu" })).toBeVisible();
  await page.keyboard.press("Escape");
  await expect(page.getByRole("menu", { name: "Session menu" })).toHaveCount(0);
  await expect(edit).toBeVisible();

  // So does the files panel while the focus is in it.
  await tabTo(page, filesButton(page), "Shift+Tab");
  await page.keyboard.press("Enter");
  await expect(filesPanel(page).getByRole("tab", { name: /^Changes/ })).toBeFocused();
  await page.keyboard.press("Escape");
  await expect(filesPanel(page)).toHaveCount(0);
  await expect(edit).toBeVisible();

  // On a button the key belongs to the button: nothing is answered from there either.
  await expect(filesButton(page)).toBeFocused();
  await page.keyboard.press("Escape");
  await expect(edit).toBeVisible();

  // Back in the empty message box, Escape is the answer.
  await page.keyboard.press("Shift+Escape");
  await expect(messageBox(page)).toBeFocused();
  await page.keyboard.press("Escape");
  await expect(edit).toHaveCount(0);
  await expect(
    thread(page).getByText(/^I did not make the change because the call was denied\./),
  ).toBeVisible();
});
