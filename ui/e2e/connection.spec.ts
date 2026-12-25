// The first load, the connection to the server, and what the page says when the server is
// not there, refuses the key or is busy.

import {
  expect,
  heading,
  messageBox,
  openApp,
  openSession,
  rail,
  sendButton,
  sessionRow,
  test,
  thread,
} from "./util";

const UNREACHABLE = "Could not reach the server. Check the URL in Connection.";
const REFUSED = "The server refused the API key. Check it in Connection.";

test.beforeEach(async ({ page, mock }) => {
  await openApp(page, mock);
});

test("the first load shows the new-session screen and the sessions by day", async ({ page }) => {
  await expect(page).toHaveTitle("Singletree");
  await expect(heading(page, "New session")).toBeVisible();
  await expect(page.getByRole("heading", { name: "What should the agent do?" })).toBeVisible();
  await expect(messageBox(page)).toBeFocused();
  await expect(sendButton(page)).toBeDisabled();

  const today = rail(page).getByRole("region", { name: "Today" });
  await expect(
    today.getByRole("button", { name: /^Fix the failing date parser test/ }),
  ).toBeVisible();
  await expect(
    today.getByRole("button", { name: "Add a --json flag to the CLI Waiting for you" }),
  ).toBeVisible();
  await expect(
    rail(page)
      .getByRole("region", { name: "Yesterday" })
      .getByRole("button", { name: /^Port the build script to Python/ }),
  ).toBeVisible();
  await expect(
    rail(page)
      .getByRole("region", { name: "Earlier" })
      .getByRole("button", { name: /^Review the auth module/ }),
  ).toBeVisible();
  await expect(
    rail(page).getByRole("button", {
      name: /^Connection: .+, connected, Singletree 0\.1\.0-mock$/,
    }),
  ).toBeVisible();
});

test("a wrong server URL is reported in the dialog and on the page, and the right one connects", async ({
  page,
  mock,
}) => {
  await rail(page)
    .getByRole("button", { name: /^Connection: / })
    .click();
  const dialog = page.getByRole("dialog", { name: "Connection" });
  await expect(dialog.getByLabel("API key")).toHaveAttribute("type", "password");
  await dialog.getByRole("button", { name: "Show" }).click();
  await expect(dialog.getByLabel("API key")).toHaveAttribute("type", "text");

  await dialog.getByLabel("Server URL").fill("http://127.0.0.1:9");
  await dialog.getByRole("button", { name: "Test connection" }).click();
  await expect(dialog.getByRole("status")).toHaveText(UNREACHABLE);
  await dialog.getByRole("button", { name: "Save" }).click();
  await expect(dialog).toBeHidden();

  // The page says it too, the sessions are gone and nothing can be sent.
  const notice = page.getByRole("main").getByRole("alert").filter({ hasText: UNREACHABLE });
  await expect(notice).toBeVisible();
  await expect(
    rail(page).getByRole("button", { name: "Connection: Not connected, 127.0.0.1:9" }),
  ).toBeVisible();
  await expect(sessionRow(page, "Summarise the repo layout")).toHaveCount(0);
  await messageBox(page).fill("Anyone there?");
  await expect(sendButton(page)).toBeDisabled();

  // The notice leads back to the dialog. The mock's own address is another origin that works.
  await notice.getByRole("button", { name: "Connection" }).click();
  await dialog.getByLabel("Server URL").fill(mock);
  await dialog.getByRole("button", { name: "Test connection" }).click();
  await expect(dialog.getByRole("status")).toHaveText(
    "Connected to Singletree 0.1.0-mock: 2 models, no key needed.",
  );
  await dialog.getByRole("button", { name: "Save" }).click();
  await expect(notice).toHaveCount(0);
  await expect(sessionRow(page, "Summarise the repo layout")).toBeVisible();
  await expect(sendButton(page)).toBeEnabled();

  // The address is kept in this browser.
  await page.reload();
  await expect(
    rail(page).getByRole("button", {
      name: `Connection: ${mock.replace("http://", "")}, connected, Singletree 0.1.0-mock`,
    }),
  ).toBeVisible();
});

test("a wrong API key is refused in plain words and the right key is used for every call", async ({
  page,
}) => {
  // The mock takes any key, so the key is checked here, the way a server with keys checks it.
  await page.route("**/v1/**", async (route) => {
    if ((await route.request().headerValue("authorization")) === "Bearer st_right_key") {
      await route.continue();
    } else {
      await route.fulfill({
        status: 401,
        contentType: "application/json",
        body: JSON.stringify({ error: { kind: "unauthorized", message: "invalid API key" } }),
      });
    }
  });
  await page.reload();
  const refused = page.getByRole("main").getByRole("alert").filter({ hasText: REFUSED });
  await expect(refused).toBeVisible();
  await expect(
    rail(page).getByRole("button", { name: /^Connection: Not connected/ }),
  ).toBeVisible();

  await refused.getByRole("button", { name: "Connection" }).click();
  const dialog = page.getByRole("dialog", { name: "Connection" });
  await dialog.getByLabel("API key").fill("st_wrong_key");
  await dialog.getByRole("button", { name: "Test connection" }).click();
  await expect(dialog.getByRole("status")).toHaveText(REFUSED);
  await dialog.getByRole("button", { name: "Save" }).click();
  await expect(refused).toBeVisible();

  await refused.getByRole("button", { name: "Connection" }).click();
  await dialog.getByLabel("API key").fill("st_right_key");
  await dialog.getByRole("button", { name: "Test connection" }).click();
  await expect(dialog.getByRole("status")).toHaveText(/^Connected to Singletree 0\.1\.0-mock/);
  await dialog.getByRole("button", { name: "Save" }).click();
  await expect(refused).toHaveCount(0);

  // The key rides on every call, the session's stream included.
  await openSession(page, "Summarise the repo layout");
  await expect(thread(page).getByText("The repository is a small Python package:")).toBeVisible();
  expect(await page.evaluate(() => localStorage.getItem("singletree.connection"))).toContain(
    "st_right_key",
  );
});

test("a session that is not on the server says so and offers the way out", async ({ page }) => {
  await page.goto("/#/s/ses_not_there");
  const notice = page
    .getByRole("alert")
    .filter({ hasText: "This session no longer exists on the server." });
  await expect(notice).toBeVisible();
  await expect(notice.getByRole("button", { name: "Try again" })).toBeVisible();
  await rail(page).getByRole("button", { name: "New session" }).click();
  await expect(heading(page, "New session")).toBeVisible();
  await expect(notice).toHaveCount(0);
});

test("a busy server turns a new session away with a notice that says when to try again", async ({
  page,
  request,
  mock,
}) => {
  await request.post(`${mock}/__mock/overload`, {
    data: { count: 1000, retry_after: 7, path: "/v1/sessions" },
  });
  await messageBox(page).fill("!say hello");
  await sendButton(page).click();
  const notice = page
    .getByRole("alert")
    .filter({ hasText: "The server is busy. Try again in 7 s." });
  await expect(notice).toBeVisible();
  // Nothing was lost: the task is still in the box, on the same screen.
  await expect(heading(page, "New session")).toBeVisible();
  await expect(messageBox(page)).toHaveValue("!say hello");

  await request.post(`${mock}/__mock/overload`, { data: { count: 0 } });
  await notice.getByRole("button", { name: "Dismiss" }).click();
  await expect(notice).toHaveCount(0);
  await sendButton(page).click();
  await expect(thread(page).getByText("hello", { exact: true })).toBeVisible();
});

test("a message sent to a busy server is tried again quietly until it goes through", async ({
  page,
  request,
  mock,
}) => {
  await openSession(page, "Summarise the repo layout");
  await request.post(`${mock}/__mock/overload`, {
    data: { count: 2, retry_after: 1, path: "/messages" },
  });
  await messageBox(page).fill("!say still here");
  await messageBox(page).press("Enter");
  await expect(thread(page).getByText("The server is busy. Trying again.")).toBeVisible();
  await expect(
    rail(page).getByRole("button", { name: /^Connection: Server busy, retrying/ }),
  ).toBeVisible();

  await expect(thread(page).getByText("still here", { exact: true })).toBeVisible();
  await expect(thread(page).getByText(/Not sent/)).toHaveCount(0);
  await expect(thread(page).getByText("The server is busy. Trying again.")).toHaveCount(0);
  await expect(
    rail(page).getByRole("button", { name: /^Connection: .+, connected/ }),
  ).toBeVisible();
});

test("a stream the server is too busy to open is retried, and the top bar says so meanwhile", async ({
  page,
  request,
  mock,
}) => {
  await request.post(`${mock}/__mock/overload`, {
    data: { count: 2, retry_after: 1, path: "/stream" },
  });
  await sessionRow(page, "Summarise the repo layout").click();
  await expect(page.getByRole("main").getByText("The server is busy, retrying")).toBeVisible();
  await expect(thread(page).getByText("The repository is a small Python package:")).toBeVisible();
  await expect(page.getByRole("main").getByText("The server is busy, retrying")).toHaveCount(0);
});

test("the session list says when it is no longer being updated, and recovers", async ({ page }) => {
  await page.route("**/v1/sessions?*", (route) => route.abort());
  const stale = rail(page)
    .getByRole("status")
    .filter({ hasText: "This list is not being updated." });
  await expect(stale).toBeVisible({ timeout: 15_000 });
  await expect(stale).toContainText(UNREACHABLE);
  await expect(
    rail(page).getByRole("button", { name: /^Connection: Not connected/ }),
  ).toBeVisible();
  // The list that was loaded stays on screen.
  await expect(sessionRow(page, "Summarise the repo layout")).toBeVisible();

  await page.unroute("**/v1/sessions?*");
  await stale.getByRole("button", { name: "Try again" }).click();
  await expect(stale).toHaveCount(0);
  await expect(
    rail(page).getByRole("button", { name: /^Connection: .+, connected/ }),
  ).toBeVisible();
});
