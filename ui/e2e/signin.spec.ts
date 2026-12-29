// Signing in through an identity provider, as with `auth = "oidc"`: the sign-in screen and what it
// says, the account and signing out, a sign-in that ends under the page, and the way in with a
// key. The mock signs its one person in as soon as the login route is asked for.

import type { Page } from "@playwright/test";
import {
  expect,
  heading,
  messageBox,
  oidc,
  openSession,
  openSignedOut,
  rail,
  said,
  sendButton,
  sessionRow,
  signInButton,
  test,
  thread,
} from "./util";

const LAYOUT = "Summarise the repo layout";
const ENDED = "Your sign-in has ended. Sign in again to go on where you were.";
const ANSWER = "The repository is a small Python package:";

const account = (page: Page) => rail(page).getByRole("button", { name: /^Account: / });
const signOut = async (page: Page) => {
  await account(page).click();
  await page.getByRole("menuitem", { name: "Sign out" }).click();
};

/** End every sign-in of the mock; `quietly` leaves the open streams to find out later. */
const endSignIns = (page: Page, mock: string, quietly = false) =>
  page.request.post(`${mock}/__mock/end-sign-ins`, { data: { quietly } });

/**
 * End the sign-ins so that only what the person does next finds out: the list that is asked for
 * every five seconds gets no answer meanwhile.
 */
async function endUnnoticed(page: Page, mock: string) {
  await page.route("**/v1/sessions?*", (route) => route.abort());
  await endSignIns(page, mock, true);
}

async function signedIn(page: Page, mock: string, path = "/#/new") {
  await openSignedOut(page, mock, path);
  await signInButton(page).click();
  await expect(account(page)).toBeVisible();
}

test("a server that signs people in shows the sign-in screen and asks for nothing else @core", async ({
  page,
  mock,
}) => {
  const asked: string[] = [];
  page.on("request", (request) => {
    const { pathname } = new URL(request.url());
    if (pathname.startsWith("/v1/")) asked.push(pathname);
  });
  await openSignedOut(page, mock);

  await expect(page).toHaveTitle("Sign in · Singletree");
  await expect(page.getByRole("heading", { level: 1, name: "Singletree" })).toBeVisible();
  await expect(page.getByRole("button", { name: "Use an API key" })).toBeVisible();
  await expect(rail(page)).toHaveCount(0);
  await expect(page.getByRole("alert")).toHaveCount(0);
  expect(asked).toEqual(["/v1/auth/config", "/v1/auth/me"]);

  // The shortcuts of the chat are not there: there is nothing for them to do.
  await page.keyboard.press("Control+k");
  await page.keyboard.press("?");
  await expect(page.getByRole("dialog")).toHaveCount(0);
});

test("signing in comes back to where the person was, and a reload stays signed in @core", async ({
  page,
  mock,
}) => {
  await openSignedOut(page, mock, "/#/s/ses_layout03");
  await expect(signInButton(page)).toHaveAttribute(
    "href",
    "/v1/auth/login?return_to=%2F%23%2Fs%2Fses_layout03",
  );
  await signInButton(page).click();

  await expect(heading(page, LAYOUT)).toBeVisible();
  await expect(thread(page).getByText(ANSWER)).toBeVisible();
  await expect(page).toHaveURL(/\/#\/s\/ses_layout03$/);
  await expect(account(page)).toHaveAccessibleName("Account: Sam Owner, owner@example.com");

  await page.reload();
  await expect(account(page)).toBeVisible();
  await expect(thread(page).getByText(ANSWER)).toBeVisible();
});

test("signed in, no request carries a key, and a message goes through", async ({ page, mock }) => {
  const keys: (string | undefined)[] = [];
  page.on("request", (request) => keys.push(request.headers().authorization));
  await signedIn(page, mock);

  await messageBox(page).fill("!say in by cookie");
  await messageBox(page).press("Enter");
  await expect(said(page, "in by cookie")).toBeVisible();
  expect(keys.filter((key) => key !== undefined)).toEqual([]);
});

const REASONS: [reason: string, said: string][] = [
  ["cancelled", "You cancelled the sign-in. Sign in when you are ready."],
  [
    "email_not_verified",
    "Your email address has not been verified. Verify it with the sign-in service, then sign in again.",
  ],
  ["invalid_state", "That sign-in had expired or was begun somewhere else. Sign in again."],
  [
    "invalid_token",
    "The answer from the sign-in service could not be checked, so you were not signed in. Try again, and tell whoever runs this server if it happens again.",
  ],
  [
    "no_email",
    "The sign-in service gave no email address for this account. Sign in with an account that has one.",
  ],
  [
    "not_allowed",
    "This account may not use this server. Ask whoever runs it to let your address in.",
  ],
  ["provider_error", "The sign-in service could not finish the sign-in. Try again."],
  [
    "provider_unavailable",
    "The sign-in service cannot be reached right now. Try again in a few minutes.",
  ],
  ["rate_limited", "There have been too many sign-in attempts. Wait a minute, then try again."],
  ["server_busy", "The server is too busy to sign you in right now. Try again in a moment."],
];

test("every reason a sign-in fails for is said, and leaves the address", async ({ page, mock }) => {
  await openSignedOut(page, mock);
  for (const [reason, sentence] of REASONS) {
    await page.goto(`/?signin_error=${reason}`);
    await expect(page.getByRole("alert")).toHaveText(sentence);
    await expect(page).not.toHaveURL(/signin_error/);
    await expect(signInButton(page)).toBeVisible();
  }
  // Read once: a reload is a plain visit.
  await page.reload();
  await expect(signInButton(page)).toBeVisible();
  await expect(page.getByRole("alert")).toHaveCount(0);
});

test("after a refusal another account can cure, the next sign-in offers the accounts", async ({
  page,
  mock,
}) => {
  await openSignedOut(page, mock);
  await page.goto("/?signin_error=cancelled");
  await expect(signInButton(page)).toHaveAttribute("href", "/v1/auth/login?return_to=%2F");

  for (const reason of ["not_allowed", "email_not_verified", "no_email"]) {
    await page.goto(`/?signin_error=${reason}`);
    await expect(signInButton(page)).toHaveAttribute(
      "href",
      "/v1/auth/login?return_to=%2F&choose=1",
    );
  }
  // It is not forgotten with a reload, and is once a sign-in has worked.
  await page.reload();
  await expect(signInButton(page)).toHaveAttribute("href", /&choose=1$/);
  await signInButton(page).click();
  await expect(account(page)).toBeVisible();
  await endSignIns(page, mock);
  await page.reload();
  await expect(signInButton(page)).not.toHaveAttribute("href", /choose/);
});

test("a sign-in that did not work can be tried again @core", async ({ page, mock }) => {
  await openSignedOut(page, mock);
  await page.goto("/?signin_error=cancelled");
  await signInButton(page).click();
  await expect(account(page)).toBeVisible();
  await expect(page.getByRole("alert")).toHaveCount(0);
});

test("signing out is in the account menu, and shows the sign-in screen @core", async ({
  page,
  mock,
}) => {
  await signedIn(page, mock);
  await openSession(page, LAYOUT);

  await account(page).click();
  const menu = page.getByRole("menu", { name: "Account" });
  await expect(menu).toContainText("Sam Owner");
  await expect(menu).toContainText("owner@example.com");
  await expect(menu.getByRole("menuitem")).toHaveText(["Connection", "Sign out"]);
  await menu.getByRole("menuitem", { name: "Sign out" }).click();

  await expect(signInButton(page)).toBeVisible();
  await expect(page.getByRole("alert")).toHaveCount(0);
  // Whoever signs in next does not start in this person's session.
  await expect(page).toHaveURL(/\/$/);
  // The provider would sign the same person straight back in without being asked for a choice.
  await expect(signInButton(page)).toHaveAttribute("href", "/v1/auth/login?return_to=%2F&choose=1");
  await page.reload();
  await expect(signInButton(page)).toHaveAttribute("href", /&choose=1$/);
});

test("signing out ends the admin session of this browser as well", async ({ page, mock }) => {
  await signedIn(page, mock);
  await page.goto("/admin");
  await expect(page.getByRole("region", { name: "Users" })).toBeVisible();
  await page.goto("/");

  const [ended] = await Promise.all([page.waitForResponse("**/v1/admin/logout"), signOut(page)]);
  expect(ended.status()).toBe(204);
  await expect(signInButton(page)).toBeVisible();
  expect(await page.evaluate(() => localStorage.getItem("singletree.admin"))).toBeNull();
});

test("a sign-out the server does not hear of says that the person is still signed in", async ({
  page,
  mock,
}) => {
  await signedIn(page, mock);
  await page.route("**/v1/auth/logout", (route) => route.abort());
  await signOut(page);
  await expect(page.getByRole("alert")).toContainText(
    "You are still signed in. Could not reach the server.",
  );
  await expect(account(page)).toBeVisible();
});

test("a sign-in that ends under an open session keeps what was being typed @core", async ({
  page,
  mock,
}) => {
  await signedIn(page, mock);
  await openSession(page, LAYOUT);
  await messageBox(page).fill("Half a thought about the tests");

  // The server ends the stream with its error frame.
  await endSignIns(page, mock);
  await expect(page.getByRole("alert")).toHaveText(ENDED);
  await expect(rail(page)).toHaveCount(0);
  // It only ran out: the same account is the one wanted.
  await expect(signInButton(page)).not.toHaveAttribute("href", /choose/);

  await signInButton(page).click();
  await expect(heading(page, LAYOUT)).toBeVisible();
  await expect(messageBox(page)).toHaveValue("Half a thought about the tests");
});

test("a message sent after the sign-in ended is back in the box after signing in", async ({
  page,
  mock,
}) => {
  await signedIn(page, mock);
  await openSession(page, LAYOUT);
  await expect(thread(page).getByText(ANSWER)).toBeVisible();

  await endUnnoticed(page, mock);
  await messageBox(page).fill("!say sent too late");
  await messageBox(page).press("Enter");
  await expect(page.getByRole("alert")).toHaveText(ENDED);

  await page.unroute("**/v1/sessions?*");
  await signInButton(page).click();
  await expect(heading(page, LAYOUT)).toBeVisible();
  await expect(messageBox(page)).toHaveValue("!say sent too late");
  await messageBox(page).press("Enter");
  await expect(said(page, "sent too late")).toBeVisible();
  // It is kept until it is in the box again, and no longer.
  await page.reload();
  await expect(messageBox(page)).toHaveValue("");
});

test("a task typed on the new-session screen is kept over a sign-in as well", async ({
  page,
  mock,
}) => {
  await signedIn(page, mock);
  await messageBox(page).fill("!say a whole task");
  // The server has said what a new session can have.
  await expect(sendButton(page)).toBeEnabled();
  await endUnnoticed(page, mock);
  await messageBox(page).press("Enter");
  await expect(page.getByRole("alert")).toHaveText(ENDED);

  await page.unroute("**/v1/sessions?*");
  await signInButton(page).click();
  await expect(heading(page, "New session")).toBeVisible();
  await expect(messageBox(page)).toHaveValue("!say a whole task");
});

test("an edit that was being written is not lost with the sign-in", async ({ page, mock }) => {
  await signedIn(page, mock);
  await openSession(page, LAYOUT);
  await thread(page).getByRole("button", { name: "Edit message" }).first().click();
  await thread(page).getByRole("textbox", { name: "Edit message" }).fill("Put another way");
  await endSignIns(page, mock);

  await expect(page.getByRole("alert")).toHaveText(ENDED);
  await signInButton(page).click();
  await expect(messageBox(page)).toHaveValue("Put another way");
});

test("the way in with an API key is one press from the sign-in screen @core", async ({
  page,
  mock,
}) => {
  await openSignedOut(page, mock);
  await page.getByRole("button", { name: "Use an API key" }).click();
  const dialog = page.getByRole("dialog", { name: "Connection" });
  await expect(dialog.getByLabel("API key")).toBeFocused();
  await expect(dialog).toContainText("Leave empty to use your sign-in.");
  await dialog.getByRole("button", { name: "Test connection" }).click();
  await expect(dialog.getByRole("status")).toHaveText("The server asks for an API key.");

  await dialog.getByLabel("API key").fill("mock-key");
  await dialog.getByRole("button", { name: "Test connection" }).click();
  await expect(dialog.getByRole("status")).toHaveText(
    "Connected to Singletree 0.1.0-mock: 2 models, key accepted.",
  );
  await dialog.getByRole("button", { name: "Save" }).click();

  await expect(sessionRow(page, LAYOUT)).toBeVisible();
  // A key is in use, so there is no account to show and nothing to sign out of.
  await expect(account(page)).toHaveCount(0);
  await expect(rail(page).getByRole("button", { name: /^Connection: / })).toBeVisible();

  // Without the key again, it is the sign-in screen.
  await rail(page)
    .getByRole("button", { name: /^Connection: / })
    .click();
  await dialog.getByLabel("API key").fill("");
  await dialog.getByRole("button", { name: "Save" }).click();
  await expect(signInButton(page)).toBeVisible();
});

test("a wrong key is refused although the person is signed in", async ({ page, mock }) => {
  await signedIn(page, mock);
  await account(page).click();
  await page.getByRole("menuitem", { name: "Connection" }).click();
  const dialog = page.getByRole("dialog", { name: "Connection" });
  await dialog.getByRole("button", { name: "Test connection" }).click();
  await expect(dialog.getByRole("status")).toHaveText(
    "Connected to Singletree 0.1.0-mock: 2 models, signed in as owner@example.com.",
  );
  await dialog.getByLabel("API key").fill("st_wrong_key");
  await dialog.getByRole("button", { name: "Save" }).click();
  await expect(dialog.getByRole("status")).toHaveText("The server refused this API key.");
});

test("a server that does not say in time how to sign in is asked again", async ({ page, mock }) => {
  await openSignedOut(page, mock);
  let first = true;
  await page.route("**/v1/auth/config", (route) => {
    // The first question gets no answer. The others go through.
    if (first) first = false;
    else void route.continue();
  });
  await page.reload();
  await expect(signInButton(page)).toBeVisible();
  await expect(page.getByRole("dialog")).toHaveCount(0);
});

test.describe("the admin page", () => {
  const dashboard = (page: Page) => page.getByRole("region", { name: "Users" });
  const title = (page: Page, name: string) => page.getByRole("heading", { level: 1, name });
  const adminSignIn = (page: Page) => page.getByRole("link", { name: "Sign in with Example ID" });

  test("signed out, it offers to sign in and comes back to the dashboard @core", async ({
    page,
    mock,
  }) => {
    await openSignedOut(page, mock);
    await page.goto("/admin");
    await expect(title(page, "Admin")).toBeVisible();
    await expect(page.getByText("singletree admin link")).toHaveCount(0);
    await adminSignIn(page).click();

    await expect(dashboard(page)).toBeVisible();
    await expect(page).toHaveURL(/\/admin$/);
    await expect(page.getByText("owner@example.com").first()).toBeVisible();
    await expect(page.getByRole("region", { name: "Server", exact: true })).toContainText(
      "Single sign-on and API keys",
    );
  });

  test("a person signed in to the chat is let in without a press", async ({ page, mock }) => {
    await signedIn(page, mock);
    const logins: (string | null)[] = [];
    page.on("request", (request) => {
      if (request.url().endsWith("/v1/admin/login")) logins.push(request.postData());
    });
    await page.goto("/admin");
    await expect(dashboard(page)).toBeVisible();
    expect(logins).toEqual(["{}"]);
  });

  test("after its sign-out it waits to be asked", async ({ page, mock }) => {
    await signedIn(page, mock);
    await page.goto("/admin");
    await page.getByRole("button", { name: "Sign out" }).click();
    await expect(title(page, "You are signed out")).toBeVisible();
    await expect(page.getByRole("alert")).toHaveText(
      "You are still signed in to Singletree as owner@example.com.",
    );

    await page.reload();
    await expect(title(page, "You are signed out")).toBeVisible();
    await page.getByRole("button", { name: "Open the admin page" }).click();
    await expect(dashboard(page)).toBeVisible();
  });

  test("an account that is not an admin is told, and can sign out", async ({ page, mock }) => {
    await page.request.post(`${mock}/__mock/reset`);
    await oidc(page, mock, { email: "guest@example.com", name: "Gale Guest" });
    await page.goto("/admin");
    await adminSignIn(page).click();

    await expect(title(page, "This account cannot open the admin page")).toBeVisible();
    await expect(page.getByRole("alert")).toHaveText(
      "You are signed in as guest@example.com, which is not an address the server names for this page.",
    );
    await expect(page.getByRole("link", { name: "Go to Singletree" })).toBeVisible();
    await page.getByRole("button", { name: "Sign out" }).click();
    await expect(title(page, "You are signed out")).toBeVisible();
    await expect(adminSignIn(page)).toHaveAttribute(
      "href",
      "/v1/auth/login?return_to=%2Fadmin&choose=1",
    );
  });

  test("a sign-in begun here that did not work is said here", async ({ page, mock }) => {
    await openSignedOut(page, mock);
    await page.goto("/admin?signin_error=not_allowed");
    await expect(title(page, "Admin")).toBeVisible();
    await expect(page.getByRole("alert")).toHaveText(
      "This account may not use this server. Ask whoever runs it to let your address in.",
    );
    await expect(page).toHaveURL(/\/admin$/);
    await expect(adminSignIn(page)).toHaveAttribute(
      "href",
      "/v1/auth/login?return_to=%2Fadmin&choose=1",
    );
  });

  test("a sign-in link works as before", async ({ page, mock }) => {
    await openSignedOut(page, mock);
    await page.goto("/admin#code=mock-code");
    await expect(dashboard(page)).toBeVisible();
    await expect(page).toHaveURL(/\/admin$/);
  });
});
