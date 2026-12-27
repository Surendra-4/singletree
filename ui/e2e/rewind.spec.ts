// The line and rewind: going back to an earlier point from a message's node, a step's tick or the
// action that says so in words, what the view shows there, what the marks look like and are
// labelled with, moving between the points, playing the session again, the keys, the room the
// files take, continuing from a point in a new session, the same on a phone, and the mark on the
// new-session screen and in the browser's tab.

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
  words,
} from "./util";

const CLI = "Add a --json flag to the CLI";
/** A finished session whose first run has eight steps, one repaired and two that failed. */
const DATES = "Fix the failing date parser test";
const NOTE = "You are here. What follows has not happened at this point.";
const CONTINUE = "Continue from here in a new session. This one stays as it is.";

const bar = (page: Page) => page.getByRole("region", { name: "Rewind" });
const continueButton = (page: Page) =>
  page.getByRole("button", { name: "Continue from here in a new session" });
const node = (page: Page, firstWords: string) =>
  thread(page).getByRole("button", { name: `Rewind to before this message: ${firstWords}` });
const tick = (page: Page, step: string) =>
  thread(page).getByRole("button", { name: `Rewind to ${step}`, exact: true });
/** The label that is drawn beside the mark the pointer or the keyboard is on. */
const label = (page: Page) => page.getByRole("tooltip");

/**
 * Whether what `target` shows is dimmed. Dimming is a look and has no role or name, so it is read
 * from the number that a part of the conversation mixes its colours by.
 */
const isDim = (target: Locator) =>
  target.evaluate((element) => getComputedStyle(element).getPropertyValue("--later") === "1");

/** The same with the pointer out of the way: what it is on is not dimmed. */
const dimmed = async (target: Locator) => {
  await target.page().mouse.move(0, 0);
  return isDim(target);
};

/**
 * What is dimmed in the conversation and stands out from its ground by too little: text at less
 * than 4.5:1, an icon or a mark at less than 3:1.
 */
const tooFaint = (page: Page) =>
  thread(page).evaluate((log) => {
    const canvas = document.createElement("canvas").getContext("2d", { willReadFrequently: true });
    const channels = (colour: string) => {
      if (!canvas) throw new Error("no canvas to read colours with");
      canvas.clearRect(0, 0, 1, 1);
      canvas.fillStyle = colour;
      canvas.fillRect(0, 0, 1, 1);
      return [...canvas.getImageData(0, 0, 1, 1).data];
    };
    const light = (colour: number[]) =>
      [0.2126, 0.7152, 0.0722].reduce((sum, weight, at) => {
        const part = (colour[at] ?? 0) / 255;
        return sum + weight * (part <= 0.04045 ? part / 12.92 : ((part + 0.055) / 1.055) ** 2.4);
      }, 0);
    const parents = (element: Element) => {
      const all: Element[] = [];
      for (let at: Element | null = element; at; at = at.parentElement) all.push(at);
      return all;
    };
    const contrast = (element: Element, colour: string) => {
      const all = parents(element).map((one) => getComputedStyle(one));
      const ground =
        all.map((style) => channels(style.backgroundColor)).find((one) => one[3]) ?? [];
      const strength = all.reduce((product, style) => product * Number(style.opacity), 1);
      const seen = channels(colour).map(
        (part, at) => part * strength + (ground[at] ?? 0) * (1 - strength),
      );
      const [low = 0, high = 0] = [light(seen), light(ground)].sort((one, other) => one - other);
      return strength === 0 ? null : (high + 0.05) / (low + 0.05);
    };
    const found: { what: string; ratio: number }[] = [];
    let texts = 0;
    for (const element of log.querySelectorAll("*")) {
      const style = getComputedStyle(element);
      if (style.getPropertyValue("--later") !== "1") continue;
      if (!element.checkVisibility({ visibilityProperty: true })) continue;
      const text = [...element.childNodes]
        .filter((node) => node instanceof Text)
        .map((node) => node.textContent?.trim())
        .join("");
      const mark = element.matches(".icon, .ring")
        ? style.color
        : element.matches(".tick")
          ? getComputedStyle(element, "::before").backgroundColor
          : null;
      if (text === "" && mark === null) continue;
      if (text !== "") texts += 1;
      const ratio = contrast(element, mark ?? style.color);
      if (ratio !== null && ratio < (mark === null ? 4.5 : 3)) {
        found.push({ what: text || element.getAttribute("class") || "", ratio });
      }
    }
    return { texts, found };
  });

/** Colours as they are painted: a mixed one is written in another way than one that is not. */
const painted = (page: Page, colours: string[]) =>
  page.evaluate((all) => {
    const canvas = document.createElement("canvas").getContext("2d", { willReadFrequently: true });
    if (!canvas) throw new Error("no canvas to read colours with");
    return all.map((colour) => {
      canvas.clearRect(0, 0, 1, 1);
      canvas.fillStyle = colour;
      canvas.fillRect(0, 0, 1, 1);
      return [...canvas.getImageData(0, 0, 1, 1).data].slice(0, 3);
    });
  }, colours);

/** What a colour token stands for in the theme that is on, as it is painted. */
async function token(page: Page, name: string) {
  const colour = await page.evaluate((variable) => {
    const probe = document.body.appendChild(document.createElement("span"));
    probe.style.color = `var(${variable})`;
    const { color } = getComputedStyle(probe);
    probe.remove();
    return color;
  }, name);
  return (await painted(page, [colour]))[0];
}

/** The colour of the text of `target`, as it is painted. */
const textColour = async (target: Locator) =>
  (
    await painted(target.page(), [
      await target.evaluate((element) => getComputedStyle(element).color),
    ])
  )[0];

/** The box of something that is on the screen. */
async function boxOf(target: Locator) {
  const box = await target.boundingBox();
  if (box === null) throw new Error(`${target} is not on the screen`);
  return { ...box, right: box.x + box.width, bottom: box.y + box.height };
}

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

  test("a message's node rewinds the view to before it: the rest is dimmed, the files are those of the point, and Back to now returns @core @desk", async ({
    page,
  }) => {
    await twoTurns(page);
    await expect(bar(page)).toHaveCount(0);
    await expect(filesButton(page)).toHaveAccessibleName("Files 2 changed");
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
    // The top bar counts what had changed there, as the panel does.
    await expect(panel.getByRole("tab", { name: "Changes 1" })).toBeVisible();
    await expect(filesButton(page)).toHaveAccessibleName("Files 1 changed");

    // The composer goes on from here, in a new session, once there is something to send.
    await expect(messageBox(page)).toHaveAttribute("placeholder", CONTINUE);
    await expect(sendButton(page)).toHaveCount(0);
    await expect(continueButton(page)).toBeDisabled();

    await bar(page).getByRole("button", { name: "Back to now" }).click();
    await expect(bar(page)).toHaveCount(0);
    await expect(thread(page).getByText(NOTE)).toHaveCount(0);
    expect(await dimmed(said(page, "Turn two."))).toBe(false);
    // The panel was opened by the rewind, and goes with it.
    await expect(panel).toHaveCount(0);
    await expect(filesButton(page)).toHaveAccessibleName("Files 2 changed");
    await expect(messageBox(page)).toHaveAttribute("placeholder", "Message the agent");
    await expect(sendButton(page)).toBeVisible();
    await expect(messageBox(page)).toBeFocused();
  });

  test("a step's tick rewinds into its block, and the steps move between the points with the files following @core @desk", async ({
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
    await expect(bar(page)).toContainText("Rewound to the start");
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

  test("with motion on, the ring arrives on the point and its row stays in view while the files open", async ({
    page,
  }) => {
    await page.setViewportSize({ width: 1440, height: 900 });
    // The answer above the point takes more lines in the narrower pane, and they push the row down.
    // It is a long one, which streams for some seconds.
    const long = words(900);
    await startSession(
      page,
      `${tool("write_file", { path: "a.txt", content: "a\n" })}\n!say ${long}`,
    );
    await expect(said(page, long)).toBeVisible({ timeout: 60_000 });
    await runEnded(page);
    await send(page, "!say Turn two.");
    await expect(said(page, "Turn two.")).toBeVisible();
    await runEnded(page);
    await page.emulateMedia({ reducedMotion: "no-preference" });
    await node(page, "!say Turn two.").click();
    await expect(filesPanel(page)).toBeVisible();
    const moving = () =>
      page.evaluate(() =>
        document
          .getAnimations()
          .some((one) => one.effect?.getComputedTiming().iterations !== Number.POSITIVE_INFINITY),
      );
    await expect.poll(moving).toBe(false);

    const log = thread(page);
    const row = await boxOf(log.getByText(NOTE));
    const ring = await boxOf(log.locator(".here > .ring"));
    expect(ring.y + ring.height / 2).toBeCloseTo(row.y + 10, 0);
    expect(row.y).toBeGreaterThan((await boxOf(log)).y);
    expect(row.bottom).toBeLessThan((await boxOf(bar(page))).y);

    // The panel selects a file while it is still coming in. That moves nothing sideways.
    await expect(filesPanel(page).getByRole("button", { name: /^a\.txt new/ })).toBeVisible();
    const sideways = await page.evaluate(() =>
      [...document.querySelectorAll("html, .app, .files")].map((element) => element.scrollLeft),
    );
    expect(sideways).toEqual([0, 0, 0]);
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
    await expect(bar(page)).toContainText("Rewound to the start");
    await replay.click();
    await expect(bar(page).getByRole("button", { name: "Stop the replay" })).toBeVisible();
    await page.clock.runFor(paceMs - 1);
    await expect(bar(page)).toContainText("Rewound to the start");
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
    await expect(bar(page)).toContainText("Rewound to the start");

    // From the empty message box Escape is the card's key, except that the view is rewound.
    await messageBox(page).click();
    await page.keyboard.press("Escape");
    await expect(bar(page)).toHaveCount(0);
    await expect(card).toBeVisible();
    // A card ignores keys for its first 400 ms, and a fast machine gets this far within them.
    const seen = await page.evaluate(() => performance.now());
    await expect.poll(() => page.evaluate(() => performance.now())).toBeGreaterThan(seen + 500);
    await messageBox(page).click();
    await page.keyboard.press("Escape");
    await expect(card).toHaveCount(0);
  });

  test("what the run is doing now comes after the point, and the line above it sums up what had happened by then", async ({
    page,
  }) => {
    await startSession(
      page,
      [
        tool("write_file", { path: "a.txt", content: "a\n" }),
        tool("write_file", { path: "b.txt", content: "b\n" }),
        tool("run", { command: "sleep 600" }),
      ].join("\n"),
    );
    const log = thread(page);
    await expect(log.getByRole("button", { name: /^Running sleep 600/ })).toBeVisible();
    await expect(filesButton(page)).toHaveAccessibleName("Files 2 changed");
    await tick(page, "step 1: wrote a.txt").click();

    await expect(bar(page)).toContainText("Rewound to step 1");
    const note = log.getByText(NOTE);
    const line = log.getByRole("button", { name: "Wrote a.txt", exact: true });
    const running = log.getByText(/^Running sleep 600/);
    expect(await comesBefore(line, note)).toBe(true);
    expect(await comesBefore(note, running)).toBe(true);
    expect(await dimmed(line)).toBe(false);
    expect(await dimmed(running)).toBe(true);
    await expect(filesPanel(page).getByRole("tab", { name: "Changes 1" })).toBeVisible();
    await expect(filesButton(page)).toHaveAccessibleName("Files 1 changed");

    // Unfolded, the point stands among the steps, and what the run is doing after them all.
    await line.click();
    expect(await comesBefore(note, log.getByRole("button", { name: /^Wrote b\.txt/ }))).toBe(true);
    await expect(running.last()).toBeVisible();
    expect(await dimmed(running.last())).toBe(true);

    await bar(page).getByRole("button", { name: "Back to now" }).click();
    await expect(log.getByRole("button", { name: /^Running sleep 600/ }).first()).toBeVisible();
    await stopButton(page).click();
    await runEnded(page);
  });

  test("a message and an opened step offer the way to the point in words", async ({ page }) => {
    await twoTurns(page);
    const log = thread(page);
    const ways = log.getByRole("button", { name: "Rewind to here" });
    await log.getByText(/^You: !tool edit_file/).hover();
    await ways.nth(1).click();
    await expect(bar(page)).toContainText("Rewound to the end of the first run");
    // The view is there now, so that message does not offer to go there, and nor does its node.
    await expect(ways).toHaveCount(1);
    await page.mouse.move(0, 0);
    await node(page, "!tool edit_file").hover();
    await expect(label(page)).toHaveText('!tool edit_file {"path":"a.txt","old_text":"as…');
    await node(page, "!tool write_file").hover();
    await expect(label(page)).toContainText("Rewind to here");
    await bar(page).getByRole("button", { name: "Back to now" }).click();
    await expect(ways).toHaveCount(2);

    await log.getByRole("button", { name: /^Edited a\.txt, wrote b\.txt · / }).click();
    await log.getByRole("button", { name: /^Edited a\.txt \d/ }).click();
    // After the two messages' own.
    await ways.nth(2).click();
    await expect(bar(page)).toContainText("Rewound to step 1 of the second run");
    await expect(log.getByRole("button", { name: "Files at this step" })).toBeVisible();
    await expect(ways).toHaveCount(2);
    await bar(page).getByRole("button", { name: "Back to now" }).click();
    await expect(ways).toHaveCount(3);

    // Pressed from the keyboard they leave the focus on the control beside them.
    await tabTo(page, ways.nth(2));
    await page.keyboard.press("Enter");
    await expect(ways).toHaveCount(2);
    await expect(log.getByRole("button", { name: "Files at this step" })).toBeFocused();
    await tabTo(page, ways.nth(1), "Shift+Tab");
    await page.keyboard.press("Enter");
    await expect(bar(page)).toContainText("Rewound to the end of the first run");
    await expect(log.getByRole("button", { name: "Edit message" }).nth(1)).toBeFocused();
  });

  test("a mark is labelled at once under the pointer and on the keyboard's focus, clear of what it stands for", async ({
    page,
  }) => {
    await twoTurns(page);
    const log = thread(page);
    const step = tick(page, "step 1: edited a.txt");
    const message = node(page, "!tool edit_file");
    const line = log.getByRole("button", { name: /^Edited a\.txt, wrote b\.txt · / });
    const bubble = log.getByText(/^You: !tool edit_file/);
    await expect(step).not.toHaveAttribute("title");
    await expect(message).not.toHaveAttribute("title");

    // On the left of the line where the pane has the room, and above the marks where it has not.
    for (const width of [1600, 1280, 1000]) {
      await page.setViewportSize({ width, height: 800 });
      for (const [mark, text, about] of [
        [step, "Step 1: edited a.txt", line],
        [message, '!tool edit_file {"path":"a.txt","old_text":"as…', bubble],
      ] as const) {
        await mark.hover();
        await expect(label(page)).toHaveText(`${text}Rewind to here`);
        const drawn = await boxOf(label(page));
        const pane = await boxOf(page.getByRole("main"));
        expect(drawn.x).toBeGreaterThanOrEqual(pane.x);
        expect(drawn.right).toBeLessThanOrEqual(pane.right);
        const described = await boxOf(about);
        expect(drawn.right <= described.x || drawn.bottom <= described.y).toBe(true);
        await page.mouse.move(0, 0);
        await expect(label(page)).toHaveCount(0);
      }
    }

    // The keyboard has it too, tick by tick, and Escape puts it away.
    await tabTo(page, step);
    await expect(label(page)).toContainText("Step 1: edited a.txt");
    await page.keyboard.press("ArrowDown");
    await expect(label(page)).toContainText("Step 2: wrote b.txt");
    await page.keyboard.press("Escape");
    await expect(label(page)).toHaveCount(0);

    // Neither the point the view is at nor a call that is no point offers to go there.
    await page.setViewportSize({ width: 1280, height: 800 });
    await step.click();
    await page.mouse.move(0, 0);
    await step.hover();
    await expect(label(page)).toHaveText("Step 1: edited a.txt");
    await openSession(page, DATES);
    await log.locator(".tick").nth(1).hover();
    await expect(label(page)).toHaveText("Step 1: read tests/test_dates.py");
  });

  test("a label too long for its room is cut before what it ends with in brackets", async ({
    page,
  }) => {
    const command = `python3 -m unittest discover ${"--verbose ".repeat(12)}; exit 1`;
    await startSession(page, tool("run", { command }));
    await runEnded(page);
    // The words take three lines at most on the left of the line, and one above the mark.
    for (const width of [1600, 1280]) {
      await page.setViewportSize({ width, height: 800 });
      await thread(page).locator(".ticks > .tick[data-failed]").hover();
      const words = label(page).locator(".what > :first-child");
      const cut = await words.evaluate(
        (all) => all.scrollWidth > all.clientWidth || all.scrollHeight > all.clientHeight + 4,
      );
      expect(cut).toBe(true);
      await expect(label(page).getByText("(failed)")).toBeInViewport({ ratio: 0.99 });
      await page.mouse.move(0, 0);
      await expect(label(page)).toHaveCount(0);
    }
  });

  test("the ticks of a block are one stop of the Tab key, and the arrow keys go along them", async ({
    page,
  }) => {
    await twoTurns(page);
    const log = thread(page);
    const first = tick(page, "step 1: edited a.txt");
    const second = tick(page, "step 2: wrote b.txt");
    const line = log.getByRole("button", { name: /^Edited a\.txt, wrote b\.txt/ });
    await tabTo(page, first);
    await page.keyboard.press("Tab");
    await expect(line).toBeFocused();
    await page.keyboard.press("Shift+Tab");
    await expect(first).toBeFocused();
    await page.keyboard.press("ArrowDown");
    await expect(second).toBeFocused();
    await page.keyboard.press("ArrowDown");
    await expect(second).toBeFocused();
    await page.keyboard.press("Home");
    await expect(first).toBeFocused();

    // Rewound, the arrows go on past the point, and the focus goes along with the tick.
    await page.keyboard.press("Enter");
    await expect(bar(page)).toContainText("Rewound to step 1 of the second run");
    await expect(first).toBeFocused();
    await page.keyboard.press("ArrowDown");
    await expect(second).toBeFocused();
    await page.keyboard.press("Space");
    await expect(bar(page)).toContainText("Rewound to step 2 of the second run");
    await expect(second).toBeFocused();
    await page.keyboard.press("[");
    await expect(bar(page)).toContainText("Rewound to step 1 of the second run");
    await expect(second).toBeFocused();
    await page.keyboard.press("Escape");
    await expect(bar(page)).toHaveCount(0);

    // Unfolded, they are one stop as well: each step is one of its own right after its tick.
    await line.click();
    await page.keyboard.press("Tab");
    await expect(first).toBeFocused();
    await page.keyboard.press("ArrowDown");
    await expect(second).toBeFocused();
    await page.keyboard.press("Tab");
    await expect(log.getByRole("button", { name: /^Wrote b\.txt \d/ })).toBeFocused();
  });

  test("the ticks of a folded run are all grey, and an unfolded one is red only beside the word", async ({
    page,
  }) => {
    await openSession(page, DATES);
    const log = thread(page);
    // What a tick looks like has no role or name: the ticks are found by their class.
    const colours = async (ticks: Locator) =>
      painted(
        page,
        await ticks.evaluateAll((all) =>
          all.map((one) => getComputedStyle(one, "::before").backgroundColor),
        ),
      );
    const grey = await token(page, "--ink-3");
    const red = await token(page, "--bad");
    const line = page.getByRole("button", { name: /^Read tests\/test_dates\.py, searched for/ });
    const block = log.locator(".agent").filter({ has: line });
    const folded = await colours(block.locator(".ticks > .tick"));
    expect(folded.length).toBeGreaterThan(8);
    expect(folded).toEqual(folded.map(() => grey));

    await line.click();
    const steps = block.locator(".steps > [data-seq]").filter({ has: page.locator(".tick") });
    const failed = steps.filter({ hasText: /not valid|failed/ });
    await expect(failed).toHaveCount(2);
    expect(await colours(failed.locator(".tick"))).toEqual([red, red]);
    const well = steps.filter({ hasNotText: /not valid|failed/ });
    const grown = await colours(well.locator(".tick"));
    expect(grown).toEqual(grown.map(() => grey));
  });

  test("all that is dimmed can still be read, and is at full strength under the pointer", async ({
    page,
  }) => {
    // Steps, a failure with its output, an answer with code in it, a changes row and a check.
    await openSession(page, DATES);
    const log = thread(page);
    await log.getByRole("button", { name: /^Read tests\/test_dates\.py, searched for/ }).click();
    await log.getByRole("button", { name: /^Ran python -m pytest -q\s*failed/ }).click();
    await tick(page, "step 5: edited src/dates.py").click();
    const failure = log.getByText("The command exited with code 1.");
    expect(await dimmed(failure)).toBe(true);
    for (const colorScheme of ["light", "dark"] as const) {
      await page.emulateMedia({ colorScheme });
      const { texts, found } = await tooFaint(page);
      expect(texts).toBeGreaterThan(40);
      expect(found).toEqual([]);
      // What had not failed yet is not red.
      expect(await textColour(failure)).toEqual(await token(page, "--ink-3"));
    }

    // The pointer brings back all of it, and only where it is.
    await failure.hover();
    expect(await isDim(failure)).toBe(false);
    expect(await textColour(failure)).toEqual(await token(page, "--bad"));
    expect(await isDim(log.getByText("I did not touch"))).toBe(true);
  });

  test("the dimming fades, all of it in step, and a change of the theme does not set it off", async ({
    page,
  }) => {
    await openSession(page, DATES);
    const log = thread(page);
    await log.getByRole("button", { name: /^Read tests\/test_dates\.py, searched for/ }).click();
    const answer = log.getByText("I did not touch");
    const failure = log.getByText("failed", { exact: true }).first();
    const [ink, red, grey] = [
      await token(page, "--ink"),
      await token(page, "--bad"),
      await token(page, "--ink-3"),
    ];
    /** Press `button`, and stop what fades by it at 60 ms. Gives how far dimmed each part is then. */
    const at60 = (button: Locator) =>
      button.evaluate(async (element) => {
        if (element instanceof HTMLElement) element.click();
        await new Promise((done) => setTimeout(done));
        const parts: string[] = [];
        for (const one of document.getAnimations()) {
          if (!(one instanceof CSSTransition) || one.transitionProperty !== "--later") continue;
          one.pause();
          one.currentTime = 60;
          const { effect } = one;
          if (effect instanceof KeyframeEffect && effect.target) {
            parts.push(getComputedStyle(effect.target).getPropertyValue("--later"));
          }
        }
        return parts;
      });
    const finish = () =>
      page.evaluate(() => {
        for (const one of document.getAnimations()) one.finish();
      });

    // Into the block: the steps after the point, what follows them and the turn after that.
    await page.emulateMedia({ reducedMotion: "no-preference" });
    const later = await at60(tick(page, "step 5: edited src/dates.py"));
    expect(later.length).toBeGreaterThan(8);
    expect(new Set(later).size).toBe(1);
    expect(Number(later[0])).toBeGreaterThan(0.5);
    expect(Number(later[0])).toBeLessThan(1);
    for (const [text, from] of [
      [answer, ink],
      [failure, red],
    ] as const) {
      const between = await textColour(text);
      expect(between).not.toEqual(from);
      expect(between).not.toEqual(grey);
    }
    await finish();
    expect(await textColour(answer)).toEqual(grey);
    expect(await textColour(failure)).toEqual(grey);

    // The colours of the other theme are there at once.
    await page.evaluate(() => {
      document.addEventListener("transitionrun", ({ propertyName }) => {
        if (propertyName === "--later") document.body.dataset.faded = "";
      });
    });
    await page.emulateMedia({ colorScheme: "dark" });
    expect(await textColour(answer)).toEqual(await token(page, "--ink-3"));
    await page.emulateMedia({ colorScheme: "light" });
    expect(await textColour(answer)).toEqual(grey);
    await expect(page.locator("body")).not.toHaveAttribute("data-faded");

    // And back, by the same way.
    const back = await at60(bar(page).getByRole("button", { name: "Back to now" }));
    expect(back.length).toBeGreaterThan(0);
    expect(new Set(back).size).toBe(1);
    expect(Number(back[0])).toBeLessThan(0.5);
    await finish();
    expect(await textColour(answer)).toEqual(ink);

    // Where nothing may move, it is there in one step.
    await page.emulateMedia({ reducedMotion: "reduce" });
    expect(await at60(tick(page, "step 5: edited src/dates.py"))).toEqual([]);
    expect(await textColour(answer)).toEqual(grey);
  });

  test("the files come along only where the conversation keeps its width, and the Files button has them at the point", async ({
    page,
  }) => {
    await twoTurns(page);
    const panel = filesPanel(page);
    const back = bar(page).getByRole("button", { name: "Back to now" });
    const rewind = () => node(page, "!tool edit_file").click();

    await page.setViewportSize({ width: 1264, height: 800 });
    await rewind();
    await expect(panel).toBeVisible();
    expect((await boxOf(page.getByRole("main"))).width).toBe(540);
    await back.click();
    await expect(panel).toHaveCount(0);

    await page.setViewportSize({ width: 1263, height: 800 });
    await rewind();
    await expect(bar(page)).toBeVisible();
    await expect(panel).toHaveCount(0);
    await filesButton(page).click();
    await expect(panel.getByText("Files as they were at the end of the first run.")).toBeVisible();
    await panel.getByRole("button", { name: "Close files" }).click();
    await back.click();

    // Without the rail there is room again.
    await page.getByRole("button", { name: "Hide the sidebar" }).click();
    await rewind();
    await expect(panel).toBeVisible();
  });

  test("the conversation and the dock are one column at every width, and the bar keeps its words on one line", async ({
    page,
  }) => {
    await twoTurns(page);
    await tick(page, "step 1: wrote a.txt").click();
    await expect(filesPanel(page)).toBeVisible();
    const column = thread(page).locator(".thread");
    const where = bar(page).getByText(/^Rewound to/);
    for (const width of [900, 1000, 1100, 1240, 1280, 1366, 1440, 1700]) {
      await page.setViewportSize({ width, height: 800 });
      // The layout follows the window a moment later, and may do so between two of these.
      await expect(async () => {
        const above = await boxOf(column);
        const under = await boxOf(bar(page));
        expect(under.x).toBeCloseTo(above.x, 0);
        expect(under.width).toBeCloseTo(above.width, 0);
        // The line runs 28 px to the left of the column, and stays well clear of the pane's edge.
        expect(above.x - 28 - (await boxOf(page.getByRole("main"))).x).toBeGreaterThanOrEqual(44);
        expect((await boxOf(where)).height).toBeLessThan(24);
        expect(await bar(page).getByText("Esc").isVisible()).toBe(under.width >= 516);
      }).toPass();
    }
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
    const colour = () => textColour(mark);
    await expect(mark).toBeVisible();
    const atRest = await colour();
    const blue = await token(page, "--accent-mark");
    expect(atRest).not.toEqual(blue);

    await messageBox(page).fill("Count the words in README.md");
    await expect.poll(colour).toEqual(blue);
    await messageBox(page).fill("");
    await expect.poll(colour).toEqual(atRest);
  });

  test("the tab's icon is the mark in ink, in blue while the session works and in amber while it waits", async ({
    page,
  }) => {
    const icon = page.locator('link[rel="icon"][type="image/svg+xml"]');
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
    // The sheet covers the bar, so it has the way back to now too.
    await filesButton(page).tap();
    await filesPanel(page).getByRole("button", { name: "Back to now" }).tap();
    await expect(filesPanel(page).getByText(/^Files as they were/)).toHaveCount(0);
    await filesPanel(page).getByRole("button", { name: "Close files" }).tap();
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

  test("while a run is open a rewound view still says what a new session from it would keep", async ({
    page,
  }) => {
    await startSession(page, tool("run", { command: "sleep 600" }));
    await expect(thread(page).getByRole("button", { name: /^Running sleep 600/ })).toBeVisible();
    await thread(page).getByRole("button", { name: "Rewind to here" }).tap();
    await expect(bar(page)).toContainText("Rewound to the start");
    await expect(continueButton(page)).toBeVisible();
    await expect(stopButton(page)).toBeVisible();
    await expect(page.getByRole("button", { name: "Permissions: Auto" })).toBeVisible();
    await expect(page.getByRole("button", { name: "Model: default" })).toBeVisible();
    await expectNoSidewaysScroll(page);
    await stopButton(page).tap();
    await expect(stopButton(page)).toHaveCount(0);
  });
});
