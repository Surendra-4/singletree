// While a run is open: messages timed into it, a send that fails, the reader's place while
// output streams, a stream that is cut, and a very long session.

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

test.beforeEach(async ({ page, mock }) => {
  await openApp(page, mock);
});

/** Talk to the mock at its own address, without the preview server in between. */
async function connectDirect(page: Page, mock: string) {
  await page.evaluate((baseUrl) => {
    localStorage.setItem("singletree.connection", JSON.stringify({ baseUrl, apiKey: "" }));
  }, mock);
  await page.reload();
}

const forkButtons = (page: Page) => thread(page).getByRole("button", { name: "Fork from here" });

/**
 * A run that is open for as long as the test wants: it waits for approval before its one
 * call, and gives its answer once the call is allowed. Returns the card to answer.
 */
async function runThatWaits(page: Page) {
  await startSession(
    page,
    `${tool("write_file", { path: "gate.txt", content: "open\n" })}\n!say first answer`,
    { permission: "Ask first" },
  );
  const card = page.getByRole("region", { name: "Allow writing this file?" });
  await expect(card).toBeVisible();
  return card;
}

test("a message sent during a run waits for the end of the turn and then starts the next run @core", async ({
  page,
}) => {
  const card = await runThatWaits(page);
  // The delivery control is there once there is a message to time.
  await expect(page.getByRole("button", { name: "After this turn" })).toHaveCount(0);
  await messageBox(page).fill("!say second answer");
  await expect(page.getByRole("button", { name: "After this turn" })).toBeVisible();
  await messageBox(page).press("Enter");

  const log = thread(page);
  await expect(log.getByText("Queued. Goes to the agent after this turn.")).toBeVisible();
  await card.getByRole("button", { name: "Allow", exact: true }).click();
  await expect(said(page, "first answer")).toBeVisible();
  await expect(said(page, "second answer")).toBeVisible();
  await runEnded(page);
  await expect(log.getByText(/^Queued\./)).toHaveCount(0);
  // Two runs ended, each with its own answer to fork from.
  await expect(forkButtons(page)).toHaveCount(2);
});

test("a message for the next step joins the run in progress", async ({ page }) => {
  const card = await runThatWaits(page);
  await send(page, "!say second answer", "At the next step");

  const log = thread(page);
  await expect(log.getByText("Queued. Goes to the agent at its next step.")).toBeVisible();
  await card.getByRole("button", { name: "Allow", exact: true }).click();
  await expect(said(page, "second answer")).toBeVisible();
  await runEnded(page);
  await expect(log.getByText(/^Queued\./)).toHaveCount(0);
  // It was one run: the agent took the message between two steps and never gave its first answer.
  await expect(forkButtons(page)).toHaveCount(1);
  await expect(said(page, "first answer")).toHaveCount(0);
  await expect(log.getByRole("button", { name: /^Wrote gate\.txt · / })).toBeVisible();
});

test("a message that interrupts cuts the model off and is answered at once", async ({
  page,
  mock,
}) => {
  await holdAnswers(page, mock, 6);
  await startSession(page, "!slow");
  const log = thread(page);
  await expect(log.getByText(/This is paragraph 2 of/)).toBeVisible();
  await send(page, "!say enough of that", "Interrupt now");

  await expect(log.getByText("enough of that", { exact: true })).toBeVisible();
  await runEnded(page);
  await expect(log.getByText(/This is paragraph 37 of/)).toHaveCount(0);
  await expect(forkButtons(page)).toHaveCount(1);
  // What was cut off is in the work of the block above the message, in words.
  await log
    .getByRole("button", { name: /^Details · / })
    .first()
    .click();
  const cut = log.getByRole("button", { name: /^Model call stopped by your message/ });
  await cut.click();
  await expect(log.getByText("A message you sent stopped this model call.")).toBeVisible();
});

test("the delivery goes back to its default after a message is sent", async ({ page }) => {
  await startSession(page, tool("run", { command: "sleep 600" }));
  await expect(stopButton(page)).toBeVisible();
  await messageBox(page).fill("one");
  await page.getByRole("button", { name: "After this turn" }).click();
  await expect(page.getByRole("menuitemradio", { name: /^After this turn/ })).toBeChecked();
  await page.getByRole("menuitemradio", { name: /^At the next step/ }).click();
  await expect(page.getByRole("button", { name: "At the next step" })).toBeVisible();
  await expect(messageBox(page)).toBeFocused();
  await messageBox(page).press("Enter");

  await messageBox(page).fill("two");
  await expect(page.getByRole("button", { name: "After this turn" })).toBeVisible();
  await stopButton(page).click();
  await expect(thread(page).getByText("The run was stopped.")).toBeVisible();
});

test("a model call that waits for a slot says so in the thread and in the rail until it gets one", async ({
  page,
  request,
  mock,
}) => {
  await startSession(page, "!queue 2\n!say my turn now");
  const log = thread(page);
  const waiting = log.getByRole("button", {
    name: /^Waiting for a model slot, 2 ahead when it joined step 1 · /,
  });
  await expect(waiting).toBeVisible();
  await expect(sessionRow(page, "!queue 2")).toHaveAccessibleName("!queue 2 Queued");
  // The run is open all the same: it can be stopped, and a message can be timed into it.
  await expect(stopButton(page)).toBeVisible();
  await messageBox(page).fill("one more thing");
  await expect(page.getByRole("button", { name: "After this turn" })).toBeVisible();
  await messageBox(page).fill("");

  await request.post(`${mock}/__mock/free-slots`);
  await expect(said(page, "my turn now")).toBeVisible();
  await runEnded(page);
  await expect(log.getByText(/^Waiting for a model slot/)).toHaveCount(0);
  await expect(sessionRow(page, "!queue 2")).toHaveAccessibleName("!queue 2");
});

test("a page that joins or comes back while a model call waits for a slot knows whether it still does", async ({
  page,
  request,
  mock,
}) => {
  await connectDirect(page, mock);
  // The answer after the wait is long, so the run is still open when the page comes back to it.
  await startSession(page, "!queue 1\n!slow");
  const log = thread(page);
  const waiting = log.getByRole("button", {
    name: /^Waiting for a model slot, 1 ahead when it joined step 1 · /,
  });
  await expect(waiting).toBeVisible();
  await page.reload();
  await expect(waiting).toBeVisible();

  const again = page.waitForResponse((response) => response.url().includes("/stream"));
  await request.post(`${mock}/__mock/drop-streams`);
  await again;
  await expect(waiting).toBeVisible();
  await expect(sessionRow(page, "!queue 1")).toHaveAccessibleName("!queue 1 Queued");

  // The call gets its slot while the connection is down: nobody tells the page.
  await page.route("**/stream*", (route) => route.abort());
  await request.post(`${mock}/__mock/drop-streams`);
  const note = page
    .getByRole("main")
    .getByRole("status")
    .filter({ hasText: /^Reconnecting/ });
  await expect(note).toBeVisible();
  await request.post(`${mock}/__mock/free-slots`);
  await page.unroute("**/stream*");
  await expect(log.getByText(/This is paragraph 2 of/)).toBeVisible({ timeout: 20_000 });
  await expect(waiting).toHaveCount(0);
  await expect(sessionRow(page, "!queue 1")).toHaveAccessibleName("!queue 1 Running");
  await stopButton(page).click();
  await expect(log.getByText("The run was stopped.")).toBeVisible();
});

test("a run whose model server is away says that it waits for it, also after a reload, and goes on when it is back", async ({
  page,
  request,
  mock,
}) => {
  await startSession(page, "!away\n!say back again");
  const log = thread(page);
  const waiting = log.getByRole("button", { name: /^Waiting for the model server step 1 · / });
  await expect(waiting).toBeVisible();
  await expect(sessionRow(page, "!away")).toHaveAccessibleName("!away Queued");
  await expect(stopButton(page)).toBeVisible();
  await page.reload();
  await expect(waiting).toBeVisible();
  // The work says what happened to the call.
  await waiting.click();
  await expect(log.getByText("Model server unreachable")).toBeVisible();

  await request.post(`${mock}/__mock/model-back`);
  await expect(said(page, "back again")).toBeVisible();
  await runEnded(page);
  await expect(waiting).toHaveCount(0);
  await expect(sessionRow(page, "!away")).toHaveAccessibleName("!away");
});

test("a message that could not be sent stays in the thread, to be discarded or sent again", async ({
  page,
}) => {
  await openSession(page, "Summarise the repo layout");
  await page.route("**/messages", (route) => route.abort());
  await send(page, "!say first try");
  const log = thread(page);
  const failed = log.getByRole("alert").filter({ hasText: "Not sent." });
  await expect(failed).toContainText("Could not reach the server. Check the URL in Connection.");
  await expect(log.getByText("You: !say first try")).toBeVisible();
  await failed.getByRole("button", { name: "Discard" }).click();
  await expect(log.getByText("You: !say first try")).toHaveCount(0);
  await expect(failed).toHaveCount(0);

  await send(page, "!say second try");
  await expect(failed).toBeVisible();
  await page.unroute("**/messages");
  await failed.getByRole("button", { name: "Try again" }).click();
  await expect(failed).toHaveCount(0);
  await expect(log.getByText("second try", { exact: true })).toBeVisible();
  await runEnded(page);
  await expect(log.getByText("You: !say second try")).toHaveCount(1);
});

test("the reader's place is kept while output streams, and Jump to latest returns to the end @core @desk", async ({
  page,
  mock,
}) => {
  await holdAnswers(page, mock, 14);
  await startSession(page, "!slow");
  const log = thread(page);
  const paragraphs = log.getByText(/^This is paragraph \d+ of/);
  await expect(log.getByText(/This is paragraph 12 of/)).toBeVisible();
  const jump = page.getByRole("button", { name: "Jump to latest" });
  await expect(jump).toHaveCount(0);

  // The reader scrolls up while the answer is still being written.
  await log.hover();
  await page.mouse.wheel(0, -400);
  await expect(jump).toBeVisible();
  expect(await paragraphs.count()).toBeLessThan(37);

  // A paragraph the reader now has in front of them, and where on the screen it is.
  const frame = await log.boundingBox();
  let watched = -1;
  for (let at = (await paragraphs.count()) - 1; at >= 0 && watched < 0; at -= 1) {
    const box = await paragraphs.nth(at).boundingBox();
    const inside = box && frame && box.y >= frame.y && box.y + box.height <= frame.y + frame.height;
    if (inside) watched = at;
  }
  expect(watched, "a paragraph is in view").toBeGreaterThanOrEqual(0);
  const where = async () => (await paragraphs.nth(watched).boundingBox())?.y ?? Number.NaN;
  // The scroll has come to rest once two looks in a row find it in the same place.
  let top = await where();
  await expect(async () => {
    const now = await where();
    const still = now === top;
    top = now;
    expect(still).toBe(true);
  }).toPass();

  // The rest arrives below, and what the reader looks at stays where it is.
  await releaseAnswers(page, mock);
  await slowAnswerEnded(page);
  await runEnded(page);
  expect(Math.abs((await where()) - top)).toBeLessThanOrEqual(1);
  await expect(paragraphs.last()).not.toBeInViewport();
  await expect(jump).toBeVisible();

  await jump.click();
  await expect(jump).toHaveCount(0);
  await expect(paragraphs.last()).toBeInViewport();
  await expect(log.getByRole("button", { name: "Copy answer" })).toBeInViewport();
});

test("a scroll back that starts slowly is not undone by the output that arrives meanwhile", async ({
  page,
}) => {
  await startSession(page, "!slow");
  const log = thread(page);
  await expect(log.getByText(/This is paragraph 12 of/)).toBeVisible();
  await log.hover();
  // A few pixels at a time, each of them close enough to the end to count as being there.
  for (let moves = 0; moves < 12; moves += 1) {
    await page.mouse.wheel(0, -6);
    await page.evaluate(() => new Promise((done) => requestAnimationFrame(done)));
  }
  await expect(page.getByRole("button", { name: "Jump to latest" })).toBeVisible();
  await slowAnswerEnded(page);
  await runEnded(page);
  await expect(log.getByText(/This is paragraph 37 of/)).not.toBeInViewport();
});

test("a stream that is cut resumes without losing or repeating output @core", async ({
  page,
  request,
  mock,
}) => {
  await connectDirect(page, mock);
  await startSession(page, "!slow");
  const log = thread(page);
  await expect(log.getByText(/This is paragraph 4 of/)).toBeVisible();
  expect((await (await request.post(`${mock}/__mock/drop-streams`)).json()).dropped).toBe(1);

  await slowAnswerEnded(page);
  await runEnded(page);
  // Every paragraph is there once, in order.
  const paragraphs = await log.getByText(/^This is paragraph \d+ of/).allTextContents();
  expect(paragraphs.map((text) => Number(/paragraph (\d+)/.exec(text)?.[1]))).toEqual(
    Array.from({ length: 37 }, (_, i) => i + 1),
  );
  await expect(log.getByText("You: !slow")).toHaveCount(1);
});

test("a lost connection is shown as reconnecting, and the run is caught up when it is back", async ({
  page,
  request,
  mock,
}) => {
  await connectDirect(page, mock);
  await startSession(page, "!slow");
  const log = thread(page);
  await expect(log.getByText(/This is paragraph 2 of/)).toBeVisible();

  await page.route("**/stream*", (route) => route.abort());
  await request.post(`${mock}/__mock/drop-streams`);
  const note = page
    .getByRole("main")
    .getByRole("status")
    .filter({ hasText: /^Reconnecting/ });
  await expect(note).toBeVisible();
  // It says why, and from the second try on which attempt this is.
  await expect(note).toHaveText(/^Reconnecting, attempt \d+\. Could not reach the server\.$/);

  await page.unroute("**/stream*");
  await expect(note).toHaveCount(0, { timeout: 20_000 });
  await slowAnswerEnded(page);
  await runEnded(page);
  await expect(log.getByText(/^This is paragraph \d+ of/)).toHaveCount(37);
});

test("a page reloaded in the middle of a run shows what was written so far and goes on", async ({
  page,
  mock,
}) => {
  await holdAnswers(page, mock, 12);
  await startSession(page, "!slow");
  const log = thread(page);
  await expect(log.getByText(/This is paragraph 6 of/)).toBeVisible();
  await page.reload();

  await expect(log.getByText(/This is paragraph 6 of/)).toBeVisible();
  await expect(stopButton(page)).toBeVisible();
  await releaseAnswers(page, mock);
  await slowAnswerEnded(page);
  await runEnded(page);
  await expect(log.getByText(/^This is paragraph \d+ of/)).toHaveCount(37);
});

test("a session of 500 turns opens at its end, and its start can be reached", async ({
  page,
  request,
  mock,
}) => {
  const made = await request.post(`${mock}/__mock/long-session`, {
    data: { turns: 500, title: "Five hundred turns" },
  });
  const { id } = (await made.json()) as { id: string };
  await page.goto(`/#/s/${id}`);

  const log = thread(page);
  await expect(heading(page, "Five hundred turns")).toBeVisible();
  // Three thousand events are read and folded first, which a loaded machine takes its time for.
  await expect(log.getByText("Answer 500 of 500.")).toBeInViewport({ timeout: 60_000 });
  await expect(sendButton(page)).toBeVisible();
  await expect(page.getByRole("button", { name: "Jump to latest" })).toHaveCount(0);

  // The older turns are filled in behind the newest: all of them are there in the end.
  await expect(log.getByText(/^You: Question \d+ of 500$/)).toHaveCount(500, { timeout: 60_000 });
  await expect(log.getByText("Answer 500 of 500.")).toBeInViewport();

  await log.focus();
  // The browser glides all the way up, and draws every turn it passes.
  await page.keyboard.press("Home");
  await expect(log.getByText("You: Question 1 of 500")).toBeInViewport({ timeout: 60_000 });
  await page.getByRole("button", { name: "Jump to latest" }).click();
  await expect(log.getByText("Answer 500 of 500.")).toBeInViewport();

  // The session still works at that length.
  await send(page, "!say and one more");
  await expect(log.getByText("and one more", { exact: true })).toBeInViewport();
});
