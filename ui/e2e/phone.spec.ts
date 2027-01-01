// The phone layout, at 390 px: the session list as a drawer, the composer, an approval, and the
// files as a sheet over the conversation.

import type { Locator, Page } from "@playwright/test";
import {
  expect,
  expectNoSidewaysScroll,
  expectOutOfReach,
  expectRailAway,
  filesButton,
  filesPanel,
  heading,
  messageBox,
  openSignedOut,
  rail,
  runEnded,
  send,
  sendButton,
  sessionRow,
  signInButton,
  test,
  thread,
  tool,
} from "./util";

const LAYOUT = "Summarise the repo layout";
const DATES = "Fix the failing date parser test";

test.use({ viewport: { width: 390, height: 844 }, hasTouch: true, isMobile: true });

test.beforeEach(async ({ page, request, mock }) => {
  await request.post(`${mock}/__mock/reset`);
  await page.goto("/#/new");
  await expect(heading(page, "New session")).toBeVisible();
});

const openDrawer = (page: Page) => page.getByRole("button", { name: "Open the sidebar" });

async function openFromDrawer(page: Page, title: string) {
  await openDrawer(page).click();
  await sessionRow(page, title).click();
  await expect(heading(page, title)).toBeVisible();
}

/** Every part of `target` is inside the window. */
async function expectWithinWindow(name: string, target: Locator) {
  const box = await target.boundingBox();
  expect(box, `${name} is on the page`).not.toBeNull();
  if (!box) return;
  expect(box.x, `${name} starts inside the window`).toBeGreaterThanOrEqual(0);
  expect(box.x + box.width, `${name} ends inside the window`).toBeLessThanOrEqual(390);
  expect(box.y + box.height, `${name} is above the bottom edge`).toBeLessThanOrEqual(844);
}

test("the session list is a drawer that opens over the page and closes on a choice", async ({
  page,
}) => {
  // The list is out of the way until it is asked for.
  await expectRailAway(page);
  await expectNoSidewaysScroll(page);
  await expect(openDrawer(page)).toBeVisible();

  await openDrawer(page).click();
  await expect(sessionRow(page, DATES)).toBeInViewport();
  await expect(rail(page).getByRole("button", { name: /^Connection: / })).toBeInViewport();
  // The page behind it cannot be used meanwhile.
  await expectOutOfReach(messageBox(page));

  await sessionRow(page, LAYOUT).click();
  await expectRailAway(page);
  await expect(heading(page, LAYOUT)).toBeInViewport();
  await expect(thread(page).getByText("The repository is a small Python package:")).toBeVisible();
  await expectNoSidewaysScroll(page);
});

test("the memory page is reached from the drawer and fits the screen", async ({ page }) => {
  await openDrawer(page).click();
  await rail(page).getByRole("button", { name: "Memory", exact: true }).click();
  await expectRailAway(page);
  await expect(heading(page, "Memory")).toBeInViewport();
  const notes = page.getByRole("list", { name: "Notes" }).getByRole("listitem");
  await expect(notes).toHaveCount(3);
  await expectNoSidewaysScroll(page);

  await page.getByRole("textbox", { name: "New note" }).fill("w".repeat(120));
  await page.getByRole("button", { name: "Add", exact: true }).click();
  await expect(notes).toHaveCount(4);
  // A word that is longer than the screen is broken rather than pushing the page sideways.
  await expectNoSidewaysScroll(page);
  const bin = notes.first().getByRole("button", { name: /^Delete the note/ });
  await expectWithinWindow("the button that deletes a note", bin);
  await bin.click();
  await expect(notes).toHaveCount(3);
});

test("the drawer closes from its own button, from the page behind it and with Escape", async ({
  page,
}) => {
  await openDrawer(page).click();
  await rail(page).getByRole("button", { name: "Close the sidebar" }).click();
  await expectRailAway(page);
  await expect(openDrawer(page)).toBeFocused();

  await openDrawer(page).click();
  await expect(sessionRow(page, DATES)).toBeInViewport();
  // What is left of the page beside the drawer closes it.
  await page.mouse.click(380, 400);
  await expectRailAway(page);

  await openDrawer(page).click();
  await expect(sessionRow(page, DATES)).toBeInViewport();
  await page.keyboard.press("Escape");
  await expectRailAway(page);
  await expect(messageBox(page)).toBeVisible();
});

test("the new-session screen fits, and a task sent from it opens the conversation", async ({
  page,
}) => {
  await expectWithinWindow("the message box", messageBox(page));
  await expectWithinWindow("the send button", sendButton(page));
  await expectWithinWindow(
    "the permissions chip",
    page.getByRole("button", { name: /^Permissions: / }),
  );
  // A touch screen is not given the focus: its keyboard would cover half of the screen.
  await expect(messageBox(page)).not.toBeFocused();

  await messageBox(page).fill("Tell me about this project");
  await sendButton(page).tap();
  await expect(thread(page).getByRole("heading", { name: "What I found" })).toBeVisible();
  await runEnded(page);
  await expectNoSidewaysScroll(page);
  await expectWithinWindow("the message box", messageBox(page));
  await expectWithinWindow("the send button", sendButton(page));
  // The table of the answer scrolls inside itself instead of widening the page.
  await expect(thread(page).getByRole("button", { name: "Copy answer" })).toBeInViewport();
});

test("the composer stays at the bottom of a long conversation and sends", async ({ page }) => {
  await openFromDrawer(page, DATES);
  await expect(thread(page).getByRole("button", { name: "Copy answer" }).last()).toBeInViewport();
  await expectWithinWindow("the message box", messageBox(page));
  await expectNoSidewaysScroll(page);

  await send(page, "!say short answer");
  await expect(thread(page).getByText("short answer", { exact: true })).toBeInViewport();
  await runEnded(page);
  await expectWithinWindow("the message box", messageBox(page));
  await expectNoSidewaysScroll(page);
});

test("a call that waits for approval fits the screen with its buttons in reach", async ({
  page,
}) => {
  await openFromDrawer(page, "Add a --json flag to the CLI");
  const card = page.getByRole("region", { name: "Allow this edit?" });
  await expect(card).toBeVisible();
  await expectWithinWindow("the approval", card);
  await expectWithinWindow("Allow", card.getByRole("button", { name: "Allow", exact: true }));
  await expectWithinWindow("Deny", card.getByRole("button", { name: "Deny" }));
  await expectWithinWindow("the message box", messageBox(page));
  await expectNoSidewaysScroll(page);

  await card.getByRole("button", { name: "Allow", exact: true }).tap();
  await expect(card).toHaveCount(0);
  await expect(thread(page).getByText(/^Added --json to src\/cli\.py\./)).toBeVisible();
});

test("a call that did not go through says so on its line, however long its command is", async ({
  page,
}) => {
  // The mock's shell exits as the command says, and its check fails when the command says "fail".
  const command = "python3 -m unittest discover --start-directory tests --verbose; exit 1";
  const check = "python3 -m unittest discover --start-directory tests --failfast --verbose";
  await page.getByRole("button", { name: "Add a completion check" }).tap();
  await page.getByRole("textbox", { name: "Check 1 command" }).fill(check);
  await page.getByRole("button", { name: "Done" }).tap();
  await messageBox(page).fill(tool("run", { command }));
  await sendButton(page).tap();

  const log = thread(page);
  await expect(log.getByText("Completed, but a completion check still fails.")).toBeVisible();
  await runEnded(page);
  await log.getByRole("button", { name: /^Ran python3 .* · \d/ }).tap();
  for (const name of [/^Ran python3 .* failed/, /^Check python3 .* failed/]) {
    const line = log.getByRole("button", { name }).first();
    await line.scrollIntoViewIfNeeded();
    // The command does not fit and is cut short. The mark after it is all there.
    await expect(line.locator("code")).not.toBeInViewport({ ratio: 1 });
    const mark = line.getByText("failed", { exact: true });
    await expect(mark).toBeInViewport({ ratio: 0.99 });
    await expectWithinWindow("the mark", mark);
  }
  await expectNoSidewaysScroll(page);
});

test("the files open as a sheet over the conversation, and close back to it", async ({ page }) => {
  await openFromDrawer(page, DATES);
  await filesButton(page).tap();
  const panel = filesPanel(page);
  await expect(panel).toBeInViewport();
  const box = await panel.boundingBox();
  expect(box?.width).toBe(390);
  // The conversation under the sheet is out of reach while it is open.
  await expectOutOfReach(messageBox(page));

  await panel
    .getByRole("list", { name: "Changed files" })
    .getByRole("button", { name: /^CHANGELOG\.md/ })
    .tap();
  const diff = panel.getByRole("region", { name: /^Changes in CHANGELOG\.md: / });
  await expect(diff).toBeInViewport();
  await expectWithinWindow("the diff", diff);
  await panel.getByRole("tab", { name: "All files" }).tap();
  await expect(panel.getByRole("tree", { name: "All files" })).toBeInViewport();
  await expectNoSidewaysScroll(page);

  await panel.getByRole("button", { name: "Close files" }).tap();
  await expect(panel).toHaveCount(0);
  await expect(messageBox(page)).toBeVisible();
  await expect(thread(page).getByRole("button", { name: "Copy answer" }).last()).toBeInViewport();
});

test("a dialog opened from the drawer takes its place and fits the screen", async ({ page }) => {
  await openDrawer(page).click();
  await rail(page)
    .getByRole("button", { name: /^Connection: / })
    .click();
  const dialog = page.getByRole("dialog", { name: "Connection" });
  await expect(dialog).toBeVisible();
  await expectWithinWindow("the dialog", dialog);
  await expectWithinWindow("Save", dialog.getByRole("button", { name: "Save" }));
  await dialog.getByRole("button", { name: "Cancel" }).click();
  await expect(dialog).toBeHidden();
  // The drawer does not come back under it.
  await expectRailAway(page);
  await expect(messageBox(page)).toBeVisible();
});

test("the admin page stacks, lists the users and opens one as a sheet", async ({ page }) => {
  await page.goto("/admin#code=mock-code");
  const users = page.getByRole("region", { name: "Users" });
  await expect(users).toBeVisible();
  await expectNoSidewaysScroll(page);
  await expect(page.getByRole("button", { name: "Sign out" })).toBeInViewport();
  await expect(page.getByText("owner@example.com")).toBeInViewport();
  // Two headline numbers to a row.
  const tiles = page.locator(".tile");
  const [first, second, third] = await Promise.all(
    [0, 1, 2].map((n) => tiles.nth(n).boundingBox()),
  );
  expect(second?.y).toBe(first?.y);
  expect(third?.y).toBeGreaterThan(first?.y ?? 0);

  // A list in place of the table, sorted from a menu.
  await expect(users.getByRole("table")).toHaveCount(0);
  await users.getByRole("combobox", { name: "Sort users by" }).selectOption("name");
  await expect(users.getByRole("listitem").first()).toContainText("Aisha Varma");
  await users.getByRole("button", { name: /^Aisha Varma/ }).tap();
  const sheet = page.getByRole("dialog", { name: "Aisha Varma" });
  await expect(sheet).toBeVisible();
  await expect
    .poll(async () => {
      const box = await sheet.boundingBox();
      return box && [box.x, box.width, box.y + box.height];
    })
    .toEqual([0, 390, 844]);
  await sheet.getByRole("button", { name: "Close" }).tap();
  await expect(sheet).toHaveCount(0);
  await expectNoSidewaysScroll(page);
});

test("the sign-in screen and the account in the drawer fit the phone", async ({ page, mock }) => {
  await openSignedOut(page, mock);
  await expectNoSidewaysScroll(page);
  await expectWithinWindow("the sign-in button", signInButton(page));
  const withKey = page.getByRole("button", { name: "Use an API key" });
  await expectWithinWindow("the way with a key", withKey);

  await signInButton(page).tap();
  await openDrawer(page).click();
  const account = rail(page).getByRole("button", { name: /^Account: / });
  await expectWithinWindow("the account", account);
  await account.tap();
  const out = page.getByRole("menuitem", { name: "Sign out" });
  await expectWithinWindow("sign out", out);
  await out.tap();
  await expect(signInButton(page)).toBeVisible();
  await expectNoSidewaysScroll(page);
});

test("at 360 px a long web address is cut, and its lines stay short and on the screen", async ({
  page,
  request,
  mock,
}) => {
  await page.setViewportSize({ width: 360, height: 780 });
  const read = "https://docs.example.com/en/stable/how-to/fixtures.html#teardown-cleanup";
  const refused = "http://wiki.corp.internal/spaces/ENG/pages/testing/how-we-write-fixtures";
  const log = thread(page);
  const expectInside = async (part: Locator) => {
    const box = await part.boundingBox();
    expect(box && box.x + box.width).toBeLessThanOrEqual(360);
  };
  /** `line` is at most `height` high and ends inside the window. */
  const expectShort = async (line: Locator, height: number) => {
    await expect(line).toBeVisible();
    expect((await line.boundingBox())?.height).toBeLessThanOrEqual(height);
    await expectInside(line);
  };

  await request.post(`${mock}/__mock/hold-tools`);
  await page.getByRole("button", { name: /^Session settings/ }).click();
  await page.getByRole("switch", { name: /^Web/ }).check();
  await page.keyboard.press("Escape");
  await messageBox(page).fill(`${tool("web_fetch", { url: read })}\n!say Done.`);
  await sendButton(page).click();

  // At work, two lines, with the number of the step beside them.
  const status = log.getByRole("button", { name: /^Reading https.* step 1/ });
  await expectShort(status, 48);
  await expectInside(status.locator("code"));
  await expect(status.getByText(/step 1/)).toBeInViewport({ ratio: 1 });
  await request.post(`${mock}/__mock/release-tools`);
  await runEnded(page);

  const work = log.getByRole("button", { name: /^Read https/ });
  await expectShort(work, 48);
  await expectInside(work.locator("code"));
  await work.click();
  // The work line is worded the same way, and comes first. The step under it is one line.
  const step = log.getByRole("button", { name: /^Read https/ }).last();
  await expectShort(step, 30);
  await step.click();
  await expect(log.getByRole("link", { name: read })).toBeVisible();

  // A step that failed has a mark and a time beside it: the address goes under the words.
  await send(page, `${tool("web_fetch", { url: refused })}\n!say Done.`);
  await runEnded(page);
  const tried = log.getByRole("button", { name: /^Tried to read http/ });
  await expectShort(tried, 48);
  await tried.click();
  const failed = log.getByRole("button", { name: /^Tried to read http.*failed/ });
  await expectShort(failed, 54);
  await expectInside(failed.locator("code"));
  // Wide enough to name the host.
  expect((await failed.locator("code").boundingBox())?.width).toBeGreaterThan(190);
});
