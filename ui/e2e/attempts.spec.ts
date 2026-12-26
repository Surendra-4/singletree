// The attempts at a message and the tree of a session's forks: trying a message again, stepping
// between the attempts without losing one's place, what the marks say, the tree and its keyboard,
// the one row that a session and its forks have in the rail, deleting them, and the same on a phone.

import type { Locator, Page } from "@playwright/test";
import type { SessionFamily } from "../src/api/types";
import {
  ATTEMPTS,
  attempts,
  commandBar,
  commandField,
  expect,
  expectNoSidewaysScroll,
  filesButton,
  forksButton,
  forkTree,
  heading,
  messageBox,
  openApp,
  openAttempt,
  openSession,
  option,
  rail,
  runEnded,
  said,
  send,
  sendButton,
  sessionRow,
  startSession,
  stopButton,
  tabTo,
  test,
  thread,
  tool,
} from "./util";

const LAYOUT = "Summarise the repo layout";

test.beforeEach(async ({ page, mock }) => {
  await openApp(page, mock);
});

const again = (page: Page) => thread(page).getByRole("button", { name: "Try again" });
const previous = (page: Page) => attempts(page).getByRole("button", { name: "Previous attempt" });
const next = (page: Page) => attempts(page).getByRole("button", { name: "Next attempt" });
const pips = (page: Page) => attempts(page).getByRole("img");

async function expectPips(page: Page, names: string[], current: number) {
  await expect(pips(page)).toHaveCount(names.length);
  for (const [at, name] of names.entries()) {
    await expect(pips(page).nth(at)).toHaveAccessibleName(`Attempt ${at + 1}: ${name}`);
  }
  await expect(attempts(page)).toContainText(`Attempt ${current} of ${names.length}`);
  await expect(attempts(page).getByRole("img", { name: `Attempt ${current}:` })).toHaveAttribute(
    "aria-current",
    "true",
  );
}

const topOf = async (target: Locator) => (await target.boundingBox())?.y ?? Number.NaN;

test("Try again sends the message once more from the same files, and the first attempt stays @core", async ({
  page,
}) => {
  await startSession(
    page,
    `${tool("write_file", { path: "a.txt", content: "as first written\n" })}\n!say Turn one.`,
  );
  await expect(said(page, "Turn one.")).toBeVisible();
  await runEnded(page);
  // The edit goes through only where the file is as it was before the message.
  await send(
    page,
    `${tool("edit_file", { path: "a.txt", old_text: "as first written", new_text: "as changed" })}\n!say Turn two.`,
  );
  await expect(said(page, "Turn two.")).toBeVisible();
  await runEnded(page);
  await expect(attempts(page)).toHaveCount(0);
  await expect(forksButton(page)).toHaveCount(0);

  const first = page.url();
  await expect(again(page).last()).toHaveAttribute(
    "title",
    "Try again. Sends the same message in a new session, with the files as they were before it. This attempt stays as it is.",
  );
  await again(page).last().click();
  await expect(page).not.toHaveURL(first);
  await expect(thread(page).getByRole("button", { name: /^Edited a\.txt · / })).toBeVisible();
  await expect(said(page, "Turn two.")).toBeVisible();
  await runEnded(page);
  await expectPips(page, ["completed", "completed"], 2);
  await expect(forksButton(page)).toHaveAccessibleName("Forks 1");

  // Once more from there is a third attempt at the same message.
  await again(page).last().click();
  await expect(attempts(page)).toContainText("Attempt 3 of 3");
  await runEnded(page);

  await previous(page).click();
  await expect(attempts(page)).toContainText("Attempt 2 of 3");
  await previous(page).click();
  await expectPips(page, ["completed", "completed", "completed"], 1);
  await expect(page).toHaveURL(first);
  await expect(said(page, "Turn two.")).toBeVisible();
});

test("Try again keeps the completion checks of the message, and is there after a run that failed", async ({
  page,
}) => {
  await page.getByRole("button", { name: "Add a completion check" }).click();
  await page.getByRole("textbox", { name: "Check 1 command" }).fill("make it-fail");
  await page.getByRole("button", { name: "Done" }).click();
  await messageBox(page).fill("!say All done.");
  await sendButton(page).click();
  const failed = thread(page).getByRole("button", { name: "Check failed make it-fail" });
  await expect(failed).toBeVisible();
  await runEnded(page);
  await again(page).click();
  await expect(attempts(page)).toContainText("Attempt 2 of 2");
  await expect(failed).toBeVisible();
  await expectPips(page, ["check failed", "check failed"], 2);

  await startSession(page, "!fail The model server did not answer in time");
  await expect(thread(page).getByText(/^The run failed\./)).toBeVisible();
  await again(page).click();
  await expectPips(page, ["failed", "failed"], 2);
});

test("an attempt that is still at work says so from the other one", async ({ page }) => {
  await startSession(page, tool("run", { command: "sleep 600" }));
  await expect(thread(page).getByRole("button", { name: /^Running sleep 600/ })).toBeVisible();
  // A run that is open can be stopped, not tried again.
  await expect(again(page)).toHaveCount(0);
  await stopButton(page).click();
  await runEnded(page);
  await again(page).click();
  await expect(thread(page).getByRole("button", { name: /^Running sleep 600/ })).toBeVisible();
  await expectPips(page, ["stopped", "running"], 2);
  await previous(page).click();
  await expect(thread(page).getByText("The run was stopped.")).toBeVisible();
  await expectPips(page, ["stopped", "running"], 1);
  // The words of the control say how the attempt it goes to stands.
  await expect(next(page)).toHaveAttribute("title", "Attempt 2: running");
  await next(page).click();
  await stopButton(page).click();
  await expectPips(page, ["stopped", "stopped"], 2);
});

test("stepping between attempts keeps the message in its place and the conversation on screen @core", async ({
  page,
  mock,
}) => {
  await openAttempt(page, mock, "first");
  await expectPips(page, ["check failed", "verified", "stopped"], 1);
  const bubble = thread(page).getByText(ATTEMPTS.message);
  const place = await topOf(bubble);

  // Count the frames that do not have the message on screen.
  await page.evaluate((message) => {
    const look = () => {
      const shown = document.querySelector('[role="log"]')?.textContent?.includes(message);
      if (!shown) document.title = "gone";
      requestAnimationFrame(look);
    };
    look();
  }, ATTEMPTS.message);

  await next(page).click();
  await expectPips(page, ["check failed", "verified", "stopped"], 2);
  await expect(page).toHaveURL(ATTEMPTS.second);
  await expect(thread(page).getByText(/^Bad input now raises/)).toBeVisible();
  expect(Math.abs((await topOf(bubble)) - place)).toBeLessThanOrEqual(1);
  // The way on and the way back are under the same finger.
  await expect(next(page)).toBeFocused();
  await page.keyboard.press("Enter");
  await expect(attempts(page)).toContainText("Attempt 3 of 3");
  expect(Math.abs((await topOf(bubble)) - place)).toBeLessThanOrEqual(1);
  // At the last one it stops, and keeps the focus.
  await expect(next(page)).toBeFocused();
  await expect(next(page)).toHaveAttribute("aria-disabled", "true");
  await page.keyboard.press("Enter");
  await expect(page).toHaveURL(ATTEMPTS.third);

  await previous(page).click();
  await previous(page).click();
  await expect(attempts(page)).toContainText("Attempt 1 of 3");
  await expect(page).toHaveURL(ATTEMPTS.first);
  // Firefox scrolls by whole pixels, so each of the four steps may have been off by half of one.
  expect(Math.abs((await topOf(bubble)) - place)).toBeLessThanOrEqual(2);
  await expect(page).toHaveTitle(`${ATTEMPTS.title} · Singletree`);
  await expect(previous(page)).toBeFocused();

  // Whoever goes on from there sees what comes of it.
  await send(page, "!slow");
  await expect(thread(page).getByText(/This is paragraph 20 of/)).toBeInViewport();
  await stopButton(page).click();
  await runEnded(page);
});

test("stepping into the middle of a long session lands on the message, and its end is one press away", async ({
  page,
  request,
  mock,
}) => {
  const added = await request.post(`${mock}/__mock/long-session`, { data: { turns: 120 } });
  const { id } = (await added.json()) as { id: string };
  await page.goto(`/#/s/${id}`);
  const log = thread(page);
  await expect(log.getByText("Answer 120 of 120.")).toBeInViewport();

  // Go on from before an early message in other words.
  const node = log.getByRole("button", {
    name: "Rewind to before this message: Question 20 of 120",
    exact: true,
  });
  await node.scrollIntoViewIfNeeded();
  await node.click();
  await messageBox(page).fill("!say Said differently.");
  await messageBox(page).press("Enter");
  await expect(said(page, "Said differently.")).toBeVisible();
  await runEnded(page);
  await expectPips(page, ["completed", "completed"], 2);
  const place = await topOf(previous(page));

  await previous(page).click();
  await expect(page).toHaveURL(`/#/s/${id}`);
  await expect(log.getByText("Question 20 of 120")).toBeInViewport();
  await expect(log.getByText("Answer 20 of 120.")).toBeInViewport();
  expect(Math.abs((await topOf(previous(page))) - place)).toBeLessThanOrEqual(1);
  // The older messages are drawn above it meanwhile, and it stays.
  await expect(log.getByText("You: Question 1 of 120", { exact: true })).toBeAttached();
  expect(Math.abs((await topOf(previous(page))) - place)).toBeLessThanOrEqual(1);

  await page.getByRole("button", { name: "Jump to latest" }).click();
  await expect(log.getByText("Answer 120 of 120.")).toBeInViewport();
});

test("an attempt keeps its mark when its session goes on: it is how that message was answered", async ({
  page,
  mock,
}) => {
  await openAttempt(page, mock, "first");
  const marks = ["check failed", "verified", "stopped"];
  await expectPips(page, marks, 1);
  await send(page, "!say Never mind.");
  await expect(said(page, "Never mind.")).toBeVisible();
  await runEnded(page);
  await expectPips(page, marks, 1);
  await next(page).click();
  await expectPips(page, marks, 2);
});

test("while the other attempt loads, everything stays and the switcher says what is on its way", async ({
  page,
  mock,
}) => {
  await openAttempt(page, mock, "first");
  const answer = thread(page).getByText(/^parse_date now raises ValueError/);
  await expect(answer).toBeVisible();
  const place = await topOf(next(page));
  const back = await previous(page).boundingBox();
  let arrive = (): void => undefined;
  const held = new Promise<void>((resolve) => {
    arrive = resolve;
  });
  await page.route("**/ses_try07/stream**", async (route) => {
    await held;
    await route.continue();
  });
  await next(page).click();
  await expect(attempts(page).getByText("Opening 2 of 3")).toBeVisible();
  await expect(attempts(page).getByText("Attempt 1 of 3")).toBeHidden();
  await expect(attempts(page)).toHaveAttribute("aria-busy", "true");
  await expect(pips(page)).toHaveCount(3);
  await expect(next(page)).toBeFocused();
  await expect(answer).toBeVisible();
  expect(Math.abs((await topOf(next(page))) - place)).toBeLessThanOrEqual(1);
  expect(await previous(page).boundingBox()).toEqual(back);

  arrive();
  await expect(attempts(page)).toContainText("Attempt 2 of 3");
  await expect(attempts(page)).toHaveAttribute("aria-busy", "false");
  await expect(answer).toHaveCount(0);
  await expect(next(page)).toBeFocused();
  expect(Math.abs((await topOf(next(page))) - place)).toBeLessThanOrEqual(1);
});

/** The family of the three attempts with `count` more like the third. */
const withMore = (page: Page, count: number) =>
  page.route("**/family", async (route) => {
    const family = (await (await route.fetch()).json()) as SessionFamily;
    const third = family.sessions.find(({ id }) => id === "ses_try08");
    if (!third) throw new Error("the fixture changed");
    const more = Array.from({ length: count }, (_, n) => ({ ...third, id: `ses_more${n}` }));
    await route.fulfill({ json: { ...family, sessions: [...family.sessions, ...more] } });
  });

test("past eight attempts the switcher has the words and the steps alone", async ({
  page,
  mock,
}) => {
  await withMore(page, 6);
  await openAttempt(page, mock, "second");
  await expect(attempts(page)).toContainText("Attempt 2 of 9");
  await expect(pips(page)).toHaveCount(0);
  await previous(page).click();
  await expect(attempts(page)).toContainText("Attempt 1 of 9");
});

test("a message sent in other words is another attempt, and a fork with nothing said is none", async ({
  page,
  mock,
}) => {
  await openAttempt(page, mock, "second");
  await thread(page).getByRole("button", { name: "Edit message" }).last().click();
  const editor = thread(page).getByRole("textbox", { name: "Edit message" });
  await editor.fill("!say In other words.");
  await editor.press("Enter");
  await expect(said(page, "In other words.")).toBeVisible();
  await runEnded(page);
  // It was sent with the checks of the message it stands for.
  await expectPips(page, ["check failed", "verified", "stopped", "verified"], 4);
  await expect(forksButton(page)).toHaveAccessibleName("Forks 5");

  // A fork is an attempt once something is said in it.
  await thread(page).getByRole("button", { name: "Fork from here" }).first().click();
  await expect(thread(page).getByText(/^Forked from /)).toBeVisible();
  await expect(forksButton(page)).toHaveAccessibleName("Forks 6");
  await expect(attempts(page)).toHaveCount(0);
});

test("a session that was not forked has neither a switcher nor a tree", async ({ page }) => {
  await openSession(page, LAYOUT);
  await expect(thread(page).getByRole("button", { name: "Copy answer" })).toBeVisible();
  await expect(filesButton(page)).toBeVisible();
  await expect(forksButton(page)).toHaveCount(0);
  await expect(attempts(page)).toHaveCount(0);
});

test("the tree has a row for every session with its message and how it ended, and opens them", async ({
  page,
  mock,
}) => {
  await openAttempt(page, mock, "second");
  await expect(forksButton(page)).toHaveAccessibleName("Forks 4");
  await forksButton(page).click();
  const rows = forkTree(page).getByRole("treeitem");
  await expect(rows).toHaveCount(5);
  const wanted = [
    // How the message was answered that names the row: the session's last run failed its check.
    ["The date parser swaps day and month for 03/04/2024. Fix it and run the tests. verified", 1],
    [`${ATTEMPTS.message} attempt 2, verified`, 2],
    ["No message yet", 3],
    ["Write a short changelog entry for these fixes. completed", 3],
    [`${ATTEMPTS.message} attempt 3, stopped`, 2],
  ] as const;
  for (const [at, [name, level]] of wanted.entries()) {
    await expect(rows.nth(at)).toHaveAccessibleName(name);
    await expect(rows.nth(at)).toHaveAttribute("aria-level", String(level));
  }
  await expect(rows.nth(1)).toHaveAttribute("aria-current", "page");

  await rows.nth(3).click();
  await expect(forkTree(page)).toHaveCount(0);
  await expect(page).toHaveURL(ATTEMPTS.onwards);
  await expect(thread(page).getByText(/^Added CHANGELOG\.md/)).toBeVisible();
});

test("the tree with the keyboard alone @core @desk", async ({ page, mock }) => {
  await openAttempt(page, mock, "second");
  await tabTo(page, forksButton(page), "Shift+Tab");
  await page.keyboard.press("Enter");
  const rows = forkTree(page).getByRole("treeitem");
  // It opens on the session one is in.
  await expect(rows.nth(1)).toBeFocused();
  await page.keyboard.press("ArrowRight");
  await expect(rows.nth(2)).toBeFocused();
  await page.keyboard.press("ArrowRight");
  await expect(rows.nth(2)).toBeFocused();
  await page.keyboard.press("ArrowLeft");
  await expect(rows.nth(1)).toBeFocused();
  await page.keyboard.press("End");
  await expect(rows.nth(4)).toBeFocused();
  await page.keyboard.press("ArrowLeft");
  await expect(rows.nth(0)).toBeFocused();
  await page.keyboard.press("Escape");
  await expect(forkTree(page)).toHaveCount(0);
  await expect(forksButton(page)).toBeFocused();
  await expect(page).toHaveURL(ATTEMPTS.second);

  await page.keyboard.press("Enter");
  await page.keyboard.press("Home");
  await page.keyboard.press("Enter");
  await expect(page).toHaveURL(ATTEMPTS.first);
  await expect(messageBox(page)).toBeFocused();
});

test("a tree that cannot be read again stays and says so, until it can", async ({ page, mock }) => {
  await openAttempt(page, mock, "second");
  await expect(forksButton(page)).toBeVisible();
  await page.route("**/family", (route) => route.abort());
  await forksButton(page).click();
  const forks = page.getByRole("dialog", { name: "Forks" });
  await expect(forks.getByRole("status")).toHaveText(/^This list may be out of date\. Could not/);
  await expect(forkTree(page).getByRole("treeitem")).toHaveCount(5);
  await page.keyboard.press("Escape");
  await page.unroute("**/family");
  await forksButton(page).click();
  await expect(forkTree(page).getByRole("treeitem")).toHaveCount(5);
  await expect(forks.getByRole("status")).toHaveCount(0);
});

test("a family that is too long for the server's list says how much of it is there", async ({
  page,
  mock,
}) => {
  await page.route("**/family", async (route) => {
    const response = await route.fetch();
    const family = (await response.json()) as { sessions: unknown[] };
    await route.fulfill({
      json: { ...family, truncated: true, sessions: family.sessions.slice(0, 3) },
    });
  });
  await openAttempt(page, mock, "second");
  await expect(forksButton(page)).toHaveAccessibleName("Forks 2+");
  await forksButton(page).click();
  const forks = page.getByRole("dialog", { name: "Forks" });
  await expect(forks).toContainText("Only the first 3 sessions are listed here.");
  await expect(forks).not.toContainText("This one is not among them.");
  await page.keyboard.press("Escape");

  // The open session can be one of those that are left out.
  await page.goto(ATTEMPTS.onwards);
  await expect(thread(page).getByText(/^Added CHANGELOG\.md/)).toBeVisible();
  await expect(attempts(page)).toHaveCount(0);
  await expect(thread(page).getByText(/^Forked from /)).toBeVisible();
  await expect(forksButton(page)).toHaveAccessibleName("Forks 2+");
  await forksButton(page).click();
  await expect(forks).toContainText("This one is not among them.");
  const rows = forkTree(page).getByRole("treeitem");
  await expect(rows).toHaveCount(3);
  await expect(rows.first()).toBeFocused();
  await page.keyboard.press("ArrowDown");
  await page.keyboard.press("Enter");
  await expect(page).toHaveURL(ATTEMPTS.second);
  await expect(attempts(page)).toContainText("Attempt 2 of 3");
});

test("a fork from the middle of a run has no result until something is said in it", async ({
  page,
  mock,
}) => {
  await openAttempt(page, mock, "cut");
  const rows = forkTree(page).getByRole("treeitem");
  await expect(thread(page).getByText(/^Forked from /)).toBeVisible();
  // It is not an attempt itself. The message it came with is at the attempt it was cut from.
  await expectPips(page, ["check failed", "verified", "stopped"], 2);
  await forksButton(page).click();
  await expect(rows.nth(2)).toHaveAccessibleName("No message yet");
  await expect(rows.nth(2)).toHaveAttribute("aria-current", "page");
  await page.keyboard.press("Escape");

  await send(page, "!say Gone on.");
  await expect(said(page, "Gone on.")).toBeVisible();
  await runEnded(page);
  await expect(attempts(page)).toHaveCount(1);
  await forksButton(page).click();
  await expect(rows.nth(2)).toHaveAccessibleName("!say Gone on. completed");
  // From another session of the family it is the same.
  await rows.first().click();
  await expect(page).toHaveURL(ATTEMPTS.first);
  await forksButton(page).click();
  await expect(rows.nth(2)).toHaveAccessibleName("!say Gone on. completed");
});

/** The one row that a session and its forks have in the rail. */
const row = (page: Page) => sessionRow(page, ATTEMPTS.title);

test("a session and its forks are one row, which opens the one that was open last", async ({
  page,
  mock,
}) => {
  await openAttempt(page, mock, "first");
  await expect(row(page)).toHaveCount(1);
  await expect(row(page)).toHaveAccessibleName(ATTEMPTS.title);
  await expect(row(page)).toHaveAttribute("aria-current", "page");

  // It is the open session's row whichever of them is open, and a new attempt adds none.
  await next(page).click();
  await expect(page).toHaveURL(ATTEMPTS.second);
  await expect(row(page)).toHaveAttribute("aria-current", "page");
  await again(page).last().click();
  await expect(attempts(page)).toContainText("Attempt 4 of 4");
  await runEnded(page);
  await expect(row(page)).toHaveCount(1);
  await expect(row(page)).toHaveAttribute("aria-current", "page");
  await previous(page).click();
  await expect(page).toHaveURL(ATTEMPTS.third);

  await openSession(page, LAYOUT);
  await expect(row(page)).not.toHaveAttribute("aria-current");
  await row(page).click();
  await expect(page).toHaveURL(ATTEMPTS.third);
});

test("a row nobody has opened yet opens the session of it that was active last", async ({
  page,
  request,
  mock,
}) => {
  await request.post(`${mock}/__mock/attempts`);
  await page.reload();
  await row(page).click();
  await expect(page).toHaveURL(ATTEMPTS.cut);
});

test("the row says that one of its sessions is at work, whichever is open", async ({
  page,
  mock,
}) => {
  await openAttempt(page, mock, "third");
  await send(page, tool("run", { command: "sleep 600" }));
  await expect(thread(page).getByRole("button", { name: /^Running sleep 600/ })).toBeVisible();
  await previous(page).click();
  await expect(page).toHaveURL(ATTEMPTS.second);
  await expect(row(page)).toHaveAccessibleName(`${ATTEMPTS.title} Running`);
  await openSession(page, LAYOUT);
  await expect(row(page)).toHaveAccessibleName(`${ATTEMPTS.title} Running`);
});

test("a new title is the open attempt's alone, and finds it from the others", async ({
  page,
  mock,
}) => {
  await openAttempt(page, mock, "first");
  await rail(page)
    .getByRole("button", { name: `Actions for ${ATTEMPTS.title}` })
    .click();
  await page.getByRole("menuitem", { name: "Rename" }).click();
  await page.keyboard.type("Bare ValueError");
  await page.keyboard.press("Enter");
  await expect(heading(page, "Bare ValueError")).toBeVisible();
  await expect(sessionRow(page, "Bare ValueError")).toHaveAttribute("aria-current", "page");
  await next(page).click();
  await expect(heading(page, ATTEMPTS.title)).toBeVisible();
  await expect(row(page)).toHaveAttribute("aria-current", "page");
  await expect(sessionRow(page, "Bare ValueError")).toHaveCount(0);

  await page.keyboard.press("Control+k");
  await commandField(page).fill("date parser");
  await expect(commandBar(page).getByRole("option")).toHaveCount(2);
  await commandField(page).fill("valueerror");
  await expect(commandBar(page).getByRole("option")).toHaveCount(1);
  await page.keyboard.press("Enter");
  await expect(page).toHaveURL(ATTEMPTS.first);
});

test("deleting says how many sessions go, the first one too, and takes each before the one it came from", async ({
  page,
  mock,
}) => {
  await openAttempt(page, mock, "second");
  const deleted: string[] = [];
  page.on("request", (request) => {
    if (request.method() === "DELETE") deleted.push(request.url().split("/").at(-1) ?? "");
  });
  const dialog = page.getByRole("dialog", { name: "Delete all 5 sessions?" });
  await rail(page)
    .getByRole("button", { name: `Actions for ${ATTEMPTS.title}` })
    .click();
  await page.getByRole("menuitem", { name: "Delete" }).click();
  await expect(
    dialog.getByText(
      "The first session and its 4 forks are removed, with their logs and sandboxes. This cannot be undone. The session you have open is one of the forks.",
      { exact: true },
    ),
  ).toBeVisible();
  await expect(dialog.getByRole("button", { name: "Keep" })).toBeFocused();
  await dialog.getByRole("button", { name: "Keep" }).click();
  await expect(row(page)).toHaveCount(1);
  expect(deleted).toEqual([]);

  await page.getByRole("button", { name: "Session menu" }).click();
  await page.getByRole("menuitem", { name: "Delete" }).click();
  await dialog.getByRole("button", { name: "Delete 5 sessions" }).click();
  await expect(heading(page, "New session")).toBeVisible();
  await expect(messageBox(page)).toBeFocused();
  await expect(row(page)).toHaveCount(0);
  await expect
    .poll(() => deleted)
    .toEqual(["ses_try09", "ses_try10", "ses_try08", "ses_try07", "ses_try06"]);
  await page.reload();
  await expect(sessionRow(page, LAYOUT)).toBeVisible();
  await expect(row(page)).toHaveCount(0);
});

test("a deletion that stops half-way says so and leaves the rest as one row", async ({
  page,
  mock,
}) => {
  await openAttempt(page, mock, "second");
  await page.route("**/v1/sessions/ses_try07", (route) =>
    route.request().method() === "DELETE"
      ? route.fulfill({
          status: 500,
          json: { error: { kind: "internal", message: "the sandbox did not stop" } },
        })
      : route.fallback(),
  );
  await page.getByRole("button", { name: "Session menu" }).click();
  await page.getByRole("menuitem", { name: "Delete" }).click();
  await page
    .getByRole("dialog", { name: "Delete all 5 sessions?" })
    .getByRole("button", { name: "Delete 5 sessions" })
    .click();
  await expect(page.getByRole("main").getByRole("alert")).toContainText(
    "Only 3 of 5 sessions could be deleted. The sandbox did not stop.",
  );
  await expect(row(page)).toHaveCount(1);
  await row(page).click();
  await expect(page).toHaveURL(ATTEMPTS.second);
  await expect(forksButton(page)).toHaveAccessibleName("Forks 1");
});

test("nothing is deleted while the forks of a session cannot be read", async ({ page, mock }) => {
  await openAttempt(page, mock, "second");
  await page.route("**/family", (route) => route.abort());
  await page.getByRole("button", { name: "Session menu" }).click();
  await page.getByRole("menuitem", { name: "Delete" }).click();
  const dialog = page.getByRole("dialog", { name: "Delete all 5 sessions?" });
  await expect(dialog.getByRole("alert")).toHaveText(
    /^Its forks could not be read, so nothing can be deleted now\. Could not reach the server\./,
  );
  await expect(dialog.getByRole("button", { name: "Delete 5 sessions" })).toBeDisabled();
});

test("the words of a deletion go by what is open: the first session, or another one", async ({
  page,
  mock,
}) => {
  await openAttempt(page, mock, "first");
  const dialog = page.getByRole("dialog", { name: "Delete all 5 sessions?" });
  const words =
    "The first session and its 4 forks are removed, with their logs and sandboxes. This cannot be undone.";
  await page.getByRole("button", { name: "Session menu" }).click();
  await page.getByRole("menuitem", { name: "Delete" }).click();
  await expect(dialog.getByText(words, { exact: true })).toBeVisible();
  await dialog.getByRole("button", { name: "Keep" }).click();

  await openSession(page, LAYOUT);
  await rail(page)
    .getByRole("button", { name: `Actions for ${ATTEMPTS.title}` })
    .click();
  await page.getByRole("menuitem", { name: "Delete" }).click();
  await expect(
    dialog.getByText(`${words} They are listed as “${ATTEMPTS.title}”.`, { exact: true }),
  ).toBeVisible();
  await dialog.getByRole("button", { name: "Keep" }).click();

  // The command bar says it for the session that is open.
  await page.keyboard.press("Control+k");
  await expect(option(page, "Delete this session")).toBeVisible();
  await page.keyboard.press("Escape");
  await row(page).click();
  await page.keyboard.press("Control+k");
  await expect(option(page, "Delete all 5 sessions")).toBeVisible();
});

test("a tree that is longer than its panel is cut in the middle of a row", async ({
  page,
  mock,
}) => {
  await withMore(page, 20);
  await openAttempt(page, mock, "second");
  await forksButton(page).click();
  const panel = await page.getByRole("dialog", { name: "Forks" }).boundingBox();
  if (!panel) throw new Error("the panel is not on the page");
  const fold = panel.y + panel.height;
  const boxes = await forkTree(page)
    .getByRole("treeitem")
    .evaluateAll((rows) =>
      rows.map((one) => one.getBoundingClientRect()).map(({ y, height }) => ({ y, height })),
    );
  const cut = boxes.find(({ y, height }) => y < fold && y + height > fold);
  expect(((fold - (cut?.y ?? 0)) / (cut?.height ?? 1)).toFixed(1)).toBe("0.5");
});

test.describe("on a phone", () => {
  test.use({ viewport: { width: 390, height: 844 }, hasTouch: true, isMobile: true });

  for (const [count, marks] of [
    [6, 6],
    [8, 0],
  ] as const) {
    test(`${count} attempts keep the steps inside the column`, async ({ page, request, mock }) => {
      await withMore(page, count - 3);
      await request.post(`${mock}/__mock/attempts`);
      await page.goto(ATTEMPTS.second);
      await page.reload();
      await expect(attempts(page)).toContainText(`Attempt 2 of ${count}`);
      await expect(pips(page)).toHaveCount(marks);
      const [left, right] = [await previous(page).boundingBox(), await next(page).boundingBox()];
      const actions = await thread(page)
        .getByRole("button", { name: "Rewind to here" })
        .last()
        .boundingBox();
      expect(left?.x).toBeGreaterThanOrEqual((actions?.x ?? 390) + (actions?.width ?? 0));
      expect((right?.x ?? 390) + (right?.width ?? 0)).toBeLessThanOrEqual(375);
    });
  }

  test("the switcher fits under its message, and the tree is a sheet at the foot of the screen", async ({
    page,
    request,
    mock,
  }) => {
    await request.post(`${mock}/__mock/attempts`);
    await page.goto(ATTEMPTS.second);
    await page.reload();
    await expect(heading(page, ATTEMPTS.title)).toBeVisible();
    await expect(attempts(page)).toBeInViewport();
    await expectNoSidewaysScroll(page);
    await previous(page).tap();
    await expect(attempts(page)).toContainText("Attempt 1 of 3");
    await next(page).tap();
    await expect(attempts(page)).toContainText("Attempt 2 of 3");

    await forksButton(page).tap();
    const sheet = page.getByRole("dialog", { name: "Forks" });
    await expect(sheet).toBeInViewport();
    const box = await sheet.boundingBox();
    expect(box?.x).toBe(0);
    expect(box?.width).toBe(390);
    expect((box?.y ?? 0) + (box?.height ?? 0)).toBe(844);
    await expect(sheet.getByText("Forks", { exact: true })).toBeVisible();
    await expectNoSidewaysScroll(page);
    // A tap on the page beside it closes it, and does not press what is there.
    const under = await previous(page).boundingBox();
    if (!under) throw new Error("the switcher is not on the page");
    const [x, y] = [under.x + under.width / 2, under.y + under.height / 2];
    expect(y).toBeLessThan(box?.y ?? 0);
    await page.touchscreen.tap(x, y);
    await expect(sheet).toHaveCount(0);
    await expect(forksButton(page)).toBeFocused();
    await expect(page).toHaveURL(ATTEMPTS.second);
    await expect(attempts(page)).toContainText("Attempt 2 of 3");
    // The step hears a finger that lands beside it.
    await page.touchscreen.tap(x, y + 19);
    await expect(attempts(page)).toContainText("Attempt 1 of 3");
    await next(page).tap();
    await expect(attempts(page)).toContainText("Attempt 2 of 3");
    await forksButton(page).tap();
    await forkTree(page).getByRole("treeitem").last().tap();
    await expect(page).toHaveURL(ATTEMPTS.third);
    await expect(attempts(page)).toContainText("Attempt 3 of 3");
  });
});
