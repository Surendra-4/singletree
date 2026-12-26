// What the page does when it is the page that fails, when its address names nothing, and in a
// browser that keeps back what a page needs https for.

import {
  expect,
  heading,
  messageBox,
  openApp,
  openSession,
  rail,
  said,
  sendButton,
  sessionRow,
  startSession,
  test,
  thread,
} from "./util";

const LAYOUT = "Summarise the repo layout";
const FAILED = "Something in this page failed. If it does not respond, reload it.";

test.beforeEach(async ({ page, mock }) => {
  await openApp(page, mock);
});

test("a page that cannot be drawn says so, with what failed and a way back", async ({ page }) => {
  // A server that answers with something else than its contract says.
  await page.route("**/v1/meta", (route) => route.fulfill({ json: {} }));
  await page.reload();
  const main = page.getByRole("main");
  await expect(heading(page, "This page stopped working")).toBeVisible();
  await expect(main.getByRole("alert")).toContainText("Your sessions are on the server");
  await expect(page).toHaveTitle("Stopped · Singletree");
  await expect(main.getByText(/^TypeError: /)).toBeHidden();
  await main.getByText("What failed").click();
  await expect(main.getByText(/^TypeError: /)).toBeVisible();

  await page.unroute("**/v1/meta");
  await main.getByRole("button", { name: "Reload" }).click();
  await expect(sessionRow(page, LAYOUT)).toBeVisible();
  await expect(heading(page, "New session")).toBeVisible();
});

test("a session that cannot be drawn can be left for a new one", async ({ page }) => {
  await openSession(page, LAYOUT);
  await page.route("**/v1/meta", (route) => route.fulfill({ json: {} }));
  await page.reload();
  await expect(heading(page, "This page stopped working")).toBeVisible();

  await page.unroute("**/v1/meta");
  await page.getByRole("button", { name: "New session" }).click();
  await expect(heading(page, "New session")).toBeVisible();
  await expect(messageBox(page)).toBeVisible();
  await expect(sessionRow(page, LAYOUT)).toBeVisible();
});

test("a failure in a handler, or in a request nobody waits for, is said once and quietly", async ({
  page,
}) => {
  const notice = page.getByRole("alert").filter({ hasText: FAILED });
  await page.evaluate(() => {
    setTimeout(() => {
      throw new Error("a handler failed");
    });
  });
  await expect(notice).toBeVisible();
  await notice.getByRole("button", { name: "Dismiss" }).click();
  await expect(notice).toHaveCount(0);

  await openSession(page, LAYOUT);
  await page.evaluate(() => {
    void Promise.reject(new Error("nobody waited"));
    void Promise.reject(new Error("nor for this"));
  });
  await expect(notice).toHaveCount(1);
  // The page goes on.
  await messageBox(page).fill("!say still here");
  await sendButton(page).click();
  await expect(said(page, "still here")).toBeVisible();
});

test("an address that names nothing says so and leads to a new session @core", async ({ page }) => {
  for (const address of ["/#/s/%", "/#/nowhere", "/#/s/ses_1/files"]) {
    await page.goto(address);
    await expect(heading(page, "Not found")).toBeVisible();
    await expect(
      page.getByRole("heading", { name: "There is nothing at this address" }),
    ).toBeVisible();
    await expect(page).toHaveTitle("Not found · Singletree");
  }
  // It is there after a reload too, with the sessions beside it.
  await page.reload();
  await expect(heading(page, "Not found")).toBeVisible();
  await expect(sessionRow(page, LAYOUT)).toBeVisible();

  await page.getByRole("main").getByRole("button", { name: "New session" }).click();
  await expect(heading(page, "New session")).toBeVisible();
  await expect(messageBox(page)).toBeFocused();
  await expect(page).toHaveURL(/#\/new$/);

  await page.goBack();
  await expect(heading(page, "Not found")).toBeVisible();
  await openSession(page, LAYOUT);
  await expect(thread(page).getByText("The repository is a small Python package:")).toBeVisible();
});

test("on a plain http address a message can be sent", async ({ page }) => {
  // What a browser keeps from a page that came over http from another machine.
  await page.addInitScript(() => {
    Reflect.deleteProperty(Crypto.prototype, "randomUUID");
    Reflect.deleteProperty(Navigator.prototype, "clipboard");
  });
  await page.reload();
  expect(await page.evaluate(() => "randomUUID" in crypto || "clipboard" in navigator)).toBe(false);
  await startSession(page, "!say sent over http");
  await expect(said(page, "sent over http")).toBeVisible();
  await expect(rail(page).getByRole("button", { name: /^!say sent over http/ })).toBeVisible();
});
