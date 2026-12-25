// The line and rewind: going back to an earlier point from a message's node or a step's tick,
// what the view shows there, moving between the points, playing the session again, the keys,
// continuing from a point in a fork, the same on a phone, and the mark on the new-session
// screen and in the browser's tab.

import type { Locator, Page } from "@playwright/test";
import { favicon } from "../src/favicon";
import {
  expect,
  expectNoSidewaysScroll,
  filesButton,
  filesPanel,
  heading,
  holdAnswers,
  messageBox,
  openApp,
  openSession,
  runEnded,
  said,
  send,
  sendButton,
  startSession,
  stopButton,
  tabTo,
  test,
  thread,
  tool,
} from "./util";

const CLI = "Add a --json flag to the CLI";
const NOTE = "You are here. What follows has not happened at this point.";
const CONTINUE = "Continue from here. This starts a new branch and leaves the rest as it is.";

const bar = (page: Page) => page.getByRole("region", { name: "Rewind" });
const continueButton = (page: Page) =>
  page.getByRole("button", { name: "Continue from here in a new branch" });
const node = (page: Page, firstWords: string) =>
  thread(page).getByRole("button", { name: `Rewind to before this message: ${firstWords}` });
const tick = (page: Page, step: string) =>
  thread(page).getByRole("button", { name: `Rewind to ${step}`, exact: true });

/**
 * Whether what `target` shows is dimmed. Dimming is a look and has no role or name, so it is
 * read from the styles of the element and of what it stands in.
 */
const dimmed = (target: Locator) =>
  target.evaluate((element) => {
    for (let at: Element | null = element; at; at = at.parentElement) {
      if (getComputedStyle(at).filter !== "none") return true;
    }
    return false;
  });

/** Whether `first` comes before `second` in the page, which is the order they are read in. */
const comesBefore = async (first: Locator, second: Locator) => {
  const other = await second.elementHandle();
  return first.evaluate(
    (element, next) =>
      next !== null &&
      (element.compareDocumentPosition(next) & Node.DOCUMENT_POSITION_FOLLOWING) !== 0,
    other,
  );
};

/** A session with two turns: the first writes a.txt, the second changes it and writes b.txt. */
async function twoTurns(page: Page) {
  await startSession(
    page,
    `${tool("write_file", { path: "a.txt", content: "as first written\n" })}\n!say Turn one.`,
  );
  await expect(said(page, "Turn one.")).toBeVisible();
  await runEnded(page);
  await send(
    page,
    [
      tool("edit_file", { path: "a.txt", old_text: "as first written", new_text: "as changed" }),
      tool("write_file", { path: "b.txt", content: "b\n" }),
      "!say Turn two.",
    ].join("\n"),
  );
  await expect(said(page, "Turn two.")).toBeVisible();
  await runEnded(page);
}

/** Open a.txt in the panel's list of all files, and give back where its contents are shown. */
async function openA(page: Page) {
  const panel = filesPanel(page);
  await panel.getByRole("tab", { name: "All files" }).click();
  await panel.getByRole("treeitem", { name: "a.txt" }).click();
  return panel.getByRole("region", { name: "Contents of a.txt" });
}

test.describe("beside the conversation", () => {
  test.beforeEach(async ({ page, mock }) => {
    await openApp(page, mock);
  });

  test("a message's node rewinds the view to before it: the rest is dimmed, the files are those of the point, and Back to now returns", async ({
    page,
  }) => {
    await twoTurns(page);
    await expect(bar(page)).toHaveCount(0);
    await node(page, "!tool edit_file").click();

    await expect(bar(page)).toContainText("Rewound to the end of the first run");
    await expect(thread(page).getByText(NOTE)).toBeVisible();
    expect(await dimmed(said(page, "Turn two."))).toBe(true);
    expect(await dimmed(said(page, "Turn one."))).toBe(false);
    // The bar is the one way back to the end.
    await expect(page.getByRole("button", { name: "Jump to latest" })).toHaveCount(0);

    // The files open at the point: the first turn's file, and not the second's.
    const panel = filesPanel(page);
    await expect(panel.getByText("Files as they were at the end of the first run.")).toBeVisible();
    const changed = panel.getByRole("list", { name: "Changed files" });
    await expect(changed.getByRole("button", { name: /^a\.txt new/ })).toBeVisible();
    await expect(changed.getByRole("button", { name: /^b\.txt/ })).toHaveCount(0);

    // The composer goes on from here, in a fork, once there is something to send.
    await expect(messageBox(page)).toHaveAttribute("placeholder", CONTINUE);
    await expect(sendButton(page)).toHaveCount(0);
    await expect(continueButton(page)).toBeDisabled();

    await bar(page).getByRole("button", { name: "Back to now" }).click();
    await expect(bar(page)).toHaveCount(0);
    await expect(thread(page).getByText(NOTE)).toHaveCount(0);
    expect(await dimmed(said(page, "Turn two."))).toBe(false);
    // The panel was opened by the rewind, and goes with it.
    await expect(panel).toHaveCount(0);
    await expect(messageBox(page)).toHaveAttribute("placeholder", "Message the agent");
    await expect(sendButton(page)).toBeVisible();
    await expect(messageBox(page)).toBeFocused();
  });

  test("a step's tick rewinds into its block, and the steps move between the points with the files following", async ({
    page,
  }) => {
    await twoTurns(page);
    // Only the calls the workspace was recorded after are points: the three that wrote a file.
    const ticks = thread(page).getByRole("button", { name: /^Rewind to step \d/ });
    await expect(ticks).toHaveCount(3);
    // With a block's work unfolded its ticks stand beside their own steps: still one for each.
    await thread(page)
      .getByRole("button", { name: /^Edited a\.txt, wrote b\.txt · / })
      .click();
    await expect(thread(page).getByRole("button", { name: /^Edited a\.txt \d/ })).toBeVisible();
    await expect(ticks).toHaveCount(3);
    await tick(page, "step 1: edited a.txt").click();

    await expect(bar(page)).toContainText("Rewound to step 1 of the second run");
    await expect(tick(page, "step 1: edited a.txt")).toHaveAttribute("aria-current", "true");
    // Among the steps the view stands right after the one it is rewound to.
    const note = thread(page).getByText(NOTE);
    const wroteB = thread(page).getByRole("button", { name: /^Wrote b\.txt \d/ });
    await expect(note).toBeVisible();
    expect(await comesBefore(tick(page, "step 1: edited a.txt"), note)).toBe(true);
    expect(await comesBefore(note, wroteB)).toBe(true);
    expect(await dimmed(wroteB)).toBe(true);
    expect(await dimmed(tick(page, "step 1: edited a.txt"))).toBe(false);
    expect(await dimmed(said(page, "Turn two."))).toBe(true);
    expect(await dimmed(said(page, "Turn one."))).toBe(false);

    const panel = filesPanel(page);
    await expect(
      panel.getByText("Files as they were after step 1 of the second run."),
    ).toBeVisible();
    const contents = await openA(page);
    await expect(contents).toContainText("as changed");
    const tree = panel.getByRole("tree", { name: "All files" });
    await expect(tree.getByRole("treeitem", { name: "b.txt" })).toHaveCount(0);

    // A step forward is the next write. The open file stays open and the list follows.
    const back = bar(page).getByRole("button", { name: "One step back" });
    const forward = bar(page).getByRole("button", { name: "One step forward" });
    await forward.click();
    await expect(bar(page)).toContainText("Rewound to step 2 of the second run");
    await expect(tree.getByRole("treeitem", { name: "b.txt" })).toBeVisible();
    await expect(contents).toContainText("as changed");

    // Steps back go to the end of the first run, into it, and to before anything was said.
    await back.click();
    await back.click();
    await expect(bar(page)).toContainText("Rewound to the end of the first run");
    await expect(contents).toContainText("as first written");
    expect(await dimmed(said(page, "Turn one."))).toBe(false);
    await back.click();
    await expect(bar(page)).toContainText("Rewound to step 1 of the first run");
    expect(await dimmed(said(page, "Turn one."))).toBe(true);
    await back.click();
    await expect(bar(page)).toContainText("Rewound to before your first message");
    await expect(tree.getByRole("treeitem", { name: "a.txt" })).toHaveCount(0);
    await expect(back).toBeDisabled();

    // Forward from the newest point is now.
    for (let steps = 0; steps < 4; steps += 1) await forward.click();
    await expect(bar(page)).toContainText("Rewound to step 2 of the second run");
    await forward.click();
    await expect(bar(page)).toHaveCount(0);
    await expect(panel.getByText(/^Files as they were/)).toHaveCount(0);
    expect(await dimmed(said(page, "Turn two."))).toBe(false);
  });

  test("Replay walks forward from the point to now, and stops at a key", async ({ page }) => {
    await twoTurns(page);
    // The replay goes by the page's clock. The test stops it and moves it on by hand, so each
    // point stays for as long as it is looked at, however slow the machine is.
    await page.clock.install();
    await page.clock.pauseAt((await page.evaluate(() => Date.now())) + 1000);
    const paceMs = 1200;
    const replay = bar(page).getByRole("button", { name: "Replay from here" });

    await node(page, "!tool write_file").click();
    await expect(bar(page)).toContainText("Rewound to before your first message");
    await replay.click();
    await expect(bar(page).getByRole("button", { name: "Stop the replay" })).toBeVisible();
    await page.clock.runFor(paceMs - 1);
    await expect(bar(page)).toContainText("Rewound to before your first message");
    await page.clock.runFor(1);
    await expect(bar(page)).toContainText("Rewound to step 1 of the first run");
    await expect(
      filesPanel(page).getByText("Files as they were after step 1 of the first run."),
    ).toBeVisible();
    for (const where of [
      "the end of the first run",
      "step 1 of the second run",
      "step 2 of the second run",
    ]) {
      await page.clock.runFor(paceMs);
      await expect(bar(page)).toContainText(`Rewound to ${where}`);
    }
    await page.clock.runFor(paceMs);
    await expect(bar(page)).toHaveCount(0);
    expect(await dimmed(said(page, "Turn two."))).toBe(false);

    // Played again and stopped: the view stays on the point it had reached.
    await node(page, "!tool write_file").click();
    await replay.click();
    await page.clock.runFor(paceMs);
    await expect(bar(page)).toContainText("Rewound to step 1 of the first run");
    await page.keyboard.press("Shift");
    await expect(replay).toBeVisible();
    await page.clock.runFor(3 * paceMs);
    await expect(bar(page)).toContainText("Rewound to step 1 of the first run");
  });

  test("Escape closes the files panel first and then returns to now, and the bracket keys step", async ({
    page,
  }) => {
    await twoTurns(page);
    await node(page, "!tool edit_file").click();
    const panel = filesPanel(page);
    await panel.getByRole("tab", { name: "All files" }).click();
    await page.keyboard.press("Escape");
    await expect(panel).toHaveCount(0);
    await expect(bar(page)).toBeVisible();
    await page.keyboard.press("Escape");
    await expect(bar(page)).toHaveCount(0);

    // Opened again by the user, the panel is theirs and stays when the view goes back to now.
    await node(page, "!tool edit_file").click();
    await panel.getByRole("button", { name: "Close files" }).click();
    await expect(panel).toHaveCount(0);
    await filesButton(page).click();
    await expect(panel.getByText("Files as they were at the end of the first run.")).toBeVisible();
    await bar(page).getByRole("button", { name: "Back to now" }).click();
    await expect(bar(page)).toHaveCount(0);
    await expect(panel).toBeVisible();
    await expect(panel.getByText(/^Files as they were/)).toHaveCount(0);
    await panel.getByRole("button", { name: "Close files" }).click();

    // From the keyboard the focus stays on the line, though the files open beside it.
    await tabTo(page, tick(page, "step 1: edited a.txt"));
    await page.keyboard.press("Enter");
    await expect(panel).toBeVisible();
    await expect(tick(page, "step 1: edited a.txt")).toBeFocused();
    await page.keyboard.press("Escape");
    await expect(bar(page)).toHaveCount(0);
    await expect(panel).toHaveCount(0);

    // "[" goes back from now to the newest point, "]" forward, and from the newest to now.
    await messageBox(page).press("Escape");
    await expect(messageBox(page)).not.toBeFocused();
    await page.keyboard.press("[");
    await expect(bar(page)).toContainText("Rewound to step 2 of the second run");
    await page.keyboard.press("[");
    await expect(bar(page)).toContainText("Rewound to step 1 of the second run");
    await page.keyboard.press("]");
    await expect(bar(page)).toContainText("Rewound to step 2 of the second run");
    await page.keyboard.press("]");
    await expect(bar(page)).toHaveCount(0);

    // In the message box the keys are what they type, and Escape leaves a message alone.
    await messageBox(page).pressSequentially("[x]");
    await expect(messageBox(page)).toHaveValue("[x]");
    await expect(bar(page)).toHaveCount(0);
    await node(page, "!tool edit_file").click();
    await messageBox(page).press("Escape");
    await expect(bar(page)).toBeVisible();
    await expect(messageBox(page)).toHaveValue("[x]");
  });

  test("while the view is rewound, Escape returns to now before it denies the call that waits", async ({
    page,
  }) => {
    await openSession(page, CLI);
    const card = page.getByRole("region", { name: "Allow this edit?" });
    await expect(card).toBeVisible();
    await thread(page)
      .getByRole("button", { name: /^Rewind to before this message: / })
      .first()
      .click();
    await expect(bar(page)).toContainText("Rewound to before your first message");

    // From the empty message box Escape is the card's key, except that the view is rewound.
    await messageBox(page).click();
    await page.keyboard.press("Escape");
    await expect(bar(page)).toHaveCount(0);
    await expect(card).toBeVisible();
    await messageBox(page).click();
    await page.keyboard.press("Escape");
    await expect(card).toHaveCount(0);
  });

  test("a message sent from a rewound view continues in a new session with the files as they were there", async ({
    page,
  }) => {
    await twoTurns(page);
    const parent = page.url();
    await tick(page, "step 1: wrote a.txt").click();
    await expect(bar(page)).toContainText("Rewound to step 1 of the first run");
    await messageBox(page).fill("!say Went another way.");
    await continueButton(page).click();

    await expect(page).not.toHaveURL(parent);
    await expect(said(page, "Went another way.")).toBeVisible();
    await runEnded(page);
    await expect(thread(page).getByText(/^Forked from .+ at this point$/)).toBeVisible();
    await expect(said(page, "Turn two.")).toHaveCount(0);
    // The new session is at its own end, and its files are the ones of the point.
    await expect(bar(page)).toHaveCount(0);
    const contents = await openA(page);
    await expect(contents).toContainText("as first written");
    await expect(filesPanel(page).getByRole("treeitem", { name: "b.txt" })).toHaveCount(0);
    await expect(filesPanel(page).getByText(/^Files as they were/)).toHaveCount(0);

    // The first session is as it was, and at now.
    await page.goto(parent);
    await expect(said(page, "Turn two.")).toBeVisible();
    await expect(said(page, "Went another way.")).toHaveCount(0);
    await expect(bar(page)).toHaveCount(0);
  });

  test("the ring is on the line while an answer is written with no work before it", async ({
    page,
    mock,
  }) => {
    await holdAnswers(page, mock, 3);
    await startSession(page, "!slow");
    await expect(thread(page).getByText(/This is paragraph 3 of/)).toBeVisible();
    // The ring is decoration beside words that say the same. Here there are none but the answer.
    const ring = thread(page).locator(".ring");
    await expect(ring).toHaveCount(1);
    await expect(ring).toBeVisible();
    await expect(ring).toHaveAttribute("data-state", "live");
    await stopButton(page).click();
    await runEnded(page);
  });

  test("the mark on the new-session screen turns blue as soon as there is something to send", async ({
    page,
  }) => {
    await expect(heading(page, "New session")).toBeVisible();
    // The mark is decoration and has no role: it is found by its class and read by its colour.
    const mark = page.locator(".origin .ring");
    const colour = () => mark.evaluate((element) => getComputedStyle(element).color);
    await expect(mark).toBeVisible();
    const atRest = await colour();
    const blue = await page.evaluate(() => {
      const probe = document.body.appendChild(document.createElement("span"));
      probe.style.color = "var(--accent-mark)";
      const { color } = getComputedStyle(probe);
      probe.remove();
      return color;
    });
    expect(atRest).not.toBe(blue);

    await messageBox(page).fill("Count the words in README.md");
    await expect.poll(colour).toBe(blue);
    await messageBox(page).fill("");
    await expect.poll(colour).toBe(atRest);
  });

  test("the tab's icon is the mark in ink, in blue while the session works and in amber while it waits", async ({
    page,
  }) => {
    const icon = page.locator('link[rel="icon"]');
    await expect(icon).toHaveAttribute("href", favicon("idle"));

    await startSession(page, tool("run", { command: "sleep 600" }));
    await expect(thread(page).getByRole("button", { name: /^Running sleep 600/ })).toBeVisible();
    await expect(icon).toHaveAttribute("href", favicon("working"));
    await stopButton(page).click();
    await runEnded(page);
    await expect(icon).toHaveAttribute("href", favicon("idle"));

    await openSession(page, CLI);
    await expect(page.getByRole("region", { name: "Allow this edit?" })).toBeVisible();
    await expect(icon).toHaveAttribute("href", favicon("waiting"));
  });
});

test.describe("on a phone", () => {
  test.use({ viewport: { width: 390, height: 844 }, hasTouch: true, isMobile: true });

  test.beforeEach(async ({ page, request, mock }) => {
    await request.post(`${mock}/__mock/reset`);
    await page.goto("/#/new");
    await expect(heading(page, "New session")).toBeVisible();
  });

  test("there is no line: a message and a step rewind from their own actions, and the view continues in a fork", async ({
    page,
  }) => {
    await twoTurns(page);
    const log = thread(page);
    await expect(log.getByRole("button", { name: /^Rewind to before this message/ })).toHaveCount(
      0,
    );
    await expect(log.getByRole("button", { name: /^Rewind to step/ })).toHaveCount(0);

    // From a message: its actions are always there where nothing hovers.
    await log.getByRole("button", { name: "Rewind to here" }).nth(1).tap();
    await expect(bar(page)).toContainText("Rewound to the end of the first run");
    await expect(log.getByText(NOTE)).toBeVisible();
    expect(await dimmed(said(page, "Turn two."))).toBe(true);
    // So is the message itself, though the tap left the focus on its button.
    expect(await dimmed(log.getByText(/!say Turn two\./))).toBe(true);
    await expectNoSidewaysScroll(page);
    // The files are a sheet over the conversation here, so they wait until they are asked for.
    await expect(filesPanel(page)).toHaveCount(0);
    await filesButton(page).tap();
    await expect(
      filesPanel(page).getByText("Files as they were at the end of the first run."),
    ).toBeVisible();
    await filesPanel(page).getByRole("button", { name: "Close files" }).tap();
    await expect(bar(page)).toBeVisible();
    await bar(page).getByRole("button", { name: "Back to now" }).tap();
    await expect(bar(page)).toHaveCount(0);

    // From a step: in what it opens to.
    await log.getByRole("button", { name: /^Edited a\.txt, wrote b\.txt · / }).tap();
    await log.getByRole("button", { name: /^Edited a\.txt \d/ }).tap();
    await log.getByRole("button", { name: "Rewind to here" }).nth(2).tap();
    await expect(bar(page)).toContainText("Rewound to step 1 of the second run");
    await expectNoSidewaysScroll(page);

    const parent = page.url();
    await messageBox(page).fill("!say Went another way.");
    await continueButton(page).tap();
    await expect(page).not.toHaveURL(parent);
    await expect(said(page, "Went another way.")).toBeVisible();
    await expect(bar(page)).toHaveCount(0);
    await expect(said(page, "Turn two.")).toHaveCount(0);
  });
});
