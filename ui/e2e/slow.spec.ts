// A network that is slow, and a server that takes requests and does not answer them.

import type { Page } from "@playwright/test";
import {
  expect,
  filesButton,
  filesPanel,
  heading,
  messageBox,
  openApp,
  openSession,
  rail,
  runEnded,
  said,
  send,
  sendButton,
  sessionRow,
  startSession,
  test,
  thread,
  words,
} from "./util";

const LAYOUT = "Summarise the repo layout";
const DATES = "Fix the failing date parser test";
const SILENT = "The server did not answer within 30 seconds. It may be busy, or the network slow.";

/** Every request and answer of the page goes over a line like this one from now on. */
async function overLine(page: Page, line: { latency: number; kilobytes: number }) {
  const session = await page.context().newCDPSession(page);
  await session.send("Network.emulateNetworkConditions", {
    offline: false,
    latency: line.latency,
    downloadThroughput: line.kilobytes * 1024,
    uploadThroughput: line.kilobytes * 1024,
  });
}

test.beforeEach(async ({ page, mock }) => {
  await openApp(page, mock);
});

test("over a slow line everything arrives, and nothing is given up on", async ({ page }) => {
  await overLine(page, { latency: 500, kilobytes: 60 });
  await page.reload();
  await expect(sessionRow(page, LAYOUT)).toBeVisible();
  await expect(
    rail(page).getByRole("button", { name: /^Connection: .+, connected/ }),
  ).toBeVisible();

  // The conversation comes in one piece, and not from the top down.
  await openSession(page, DATES);
  await expect(thread(page).getByRole("button", { name: "Copy answer" }).last()).toBeInViewport();
  await filesButton(page).click();
  await filesPanel(page)
    .getByRole("list", { name: "Changed files" })
    .getByRole("button", { name: /dates\.py/ })
    .click();
  await expect(
    filesPanel(page).getByRole("region", { name: /^Changes in src\/dates\.py/ }),
  ).toBeVisible();

  // What is written is on the page before the server has it.
  await send(page, "!say over a slow line");
  await expect(thread(page).getByText("You: !say over a slow line")).toBeVisible();
  await expect(said(page, "over a slow line")).toBeVisible();
  await runEnded(page);
  await expect(page.getByRole("alert")).toHaveCount(0);
});

test("an answer that trickles in is on the page as it comes, whole and in order", async ({
  page,
}) => {
  const text = words(900);
  await startSession(page, "!say Ready.");
  await runEnded(page);
  await overLine(page, { latency: 300, kilobytes: 4 });
  await send(page, `!say ${text}`);
  await expect(thread(page).getByText(/^w1 w2 w3/)).toBeVisible();
  // It is not all there yet, and the page knows that more is to come.
  await expect(said(page, text)).toHaveCount(0);
  await expect(page).toHaveTitle(/^Working · /);
  await expect(said(page, text)).toBeVisible({ timeout: 60_000 });
  await runEnded(page);
  await expect(page.getByRole("status").filter({ hasText: /^Reconnecting/ })).toHaveCount(0);
});

test("a list that is asked for over a slow line is asked for once at a time", async ({ page }) => {
  await page.clock.install();
  await page.reload();
  await expect(sessionRow(page, LAYOUT)).toBeVisible();
  let asked = 0;
  await page.route("**/v1/sessions?*", () => {
    asked += 1;
  });
  for (let polls = 0; polls < 4; polls += 1) await page.clock.runFor(5000);
  await expect.poll(() => asked).toBe(1);
  // Given up on, it is asked for again.
  await page.clock.runFor(20_000);
  await expect.poll(() => asked).toBe(2);
});

test("a server that never answers is given up on after 30 seconds, and can be tried again", async ({
  page,
}) => {
  await page.clock.install();
  await page.route("**/v1/**", () => undefined);
  await page.reload();
  await expect(rail(page).getByRole("status", { name: "Loading sessions" })).toBeVisible();
  await expect(rail(page).getByRole("button", { name: /^Connection: Connecting, / })).toBeVisible();
  await expect(sendButton(page)).toBeDisabled();
  await page.clock.runFor(30_000);

  const notice = page.getByRole("main").getByRole("alert").filter({ hasText: SILENT });
  await expect(notice).toBeVisible();
  await expect(rail(page).getByRole("alert")).toContainText(SILENT);
  await expect(
    rail(page).getByRole("button", { name: /^Connection: Not connected, / }),
  ).toBeVisible();

  await page.unroute("**/v1/**");
  await notice.getByRole("button", { name: "Try again" }).click();
  await expect(notice).toHaveCount(0);
  await expect(sessionRow(page, LAYOUT)).toBeVisible();
  await messageBox(page).fill("!say hello");
  await expect(sendButton(page)).toBeEnabled();
});

test("a message the server never answers to is kept, and sent again it is there once", async ({
  page,
}) => {
  await page.clock.install();
  await page.reload();
  await openSession(page, LAYOUT);
  await page.route("**/messages", () => undefined);
  await send(page, "!say heard at last");
  await expect(thread(page).getByText("You: !say heard at last")).toBeVisible();
  await page.clock.runFor(30_000);
  const failed = thread(page).getByRole("alert").filter({ hasText: SILENT });
  await expect(failed).toBeVisible();

  await page.unroute("**/messages");
  await failed.getByRole("button", { name: "Try again" }).click();
  await expect(said(page, "heard at last")).toBeVisible();
  await expect(thread(page).getByText("You: !say heard at last")).toHaveCount(1);
});

test("a session whose events do not come says that it goes on trying, until they do", async ({
  page,
}) => {
  await page.clock.install();
  await page.reload();
  await page.route("**/stream*", () => undefined);
  await sessionRow(page, LAYOUT).click();
  await expect(heading(page, LAYOUT)).toBeVisible();
  await page.clock.runFor(45_000);
  const note = page
    .getByRole("main")
    .getByRole("status")
    .filter({ hasText: /^Reconnecting/ });
  await expect(note).toContainText("The server went quiet.");

  // The next try, which is open by now, goes nowhere either. The one after it does.
  await page.unroute("**/stream*");
  await page.clock.runFor(50_000);
  await expect(thread(page).getByText("The repository is a small Python package:")).toBeVisible();
  await expect(note).toHaveCount(0);
});
