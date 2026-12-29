// Signing in through an identity provider against a real server with `auth = "oidc"` and the
// stand-in provider of `idp.ts`: the whole way there and back in a browser, the session cookie,
// signing out, an address that is not let in, when the provider is asked to offer its accounts,
// another host name, a sign-in ended from the command line, and the admin page through a
// sign-in.

import { expect, type Page, test } from "@playwright/test";
import { messageBox, rail, runEnded, send, startSession, thread } from "../util";
import { PEOPLE } from "./idp";
import { SERVERS, singletree } from "./servers";

const { ada, grace, eve } = PEOPLE;

test.use({ baseURL: SERVERS.signIn });

const toProvider = (page: Page) => page.getByRole("link", { name: "Sign in with Test ID" });
const account = (page: Page) => rail(page).getByRole("button", { name: /^Account: / });
const answer = (page: Page, text: string) => thread(page).getByText(text, { exact: true });
const title = (page: Page, name: string) => page.getByRole("heading", { level: 1, name });

/** At the provider, which was asked to offer its accounts, or was not. */
async function atProvider(page: Page, { choosing = false } = {}) {
  await toProvider(page).click();
  const heading = choosing ? "Choose an account" : "Sign in";
  await expect(page.getByRole("heading", { name: heading, exact: true })).toBeVisible();
}

/** From a "Sign in with" link, over the provider's page, back to the server. */
async function signIn(page: Page, person: { name: string } = ada, asked = { choosing: false }) {
  await atProvider(page, asked);
  await page.getByRole("link", { name: `Sign in as ${person.name}` }).click();
}

const CHOOSING = { choosing: true };

test("a person signs in, works, stays signed in over a reload, and signs out", async ({
  page,
  context,
}) => {
  const violations: string[] = [];
  page.on("console", (message) => {
    if (/Content Security Policy|Refused to/i.test(message.text())) violations.push(message.text());
  });
  const keys: string[] = [];
  page.on("request", (request) => {
    if (request.headers().authorization !== undefined) keys.push(request.url());
  });

  await page.goto("/");
  await expect(toProvider(page)).toBeVisible();
  await expect(rail(page)).toHaveCount(0);
  await signIn(page);

  await expect(account(page)).toHaveAccessibleName(`Account: ${ada.name}, ${ada.email}`);
  await expect(page).toHaveURL(`${SERVERS.signIn}/`);
  const session = (await context.cookies()).find(({ name }) => name === "singletree_session");
  expect(session).toMatchObject({ httpOnly: true, sameSite: "Lax", path: "/" });
  expect(await page.evaluate(() => document.cookie)).not.toContain("singletree_session");

  await startSession(page, "!say hello from a browser");
  await expect(answer(page, "hello from a browser")).toBeVisible();
  await runEnded(page);
  await send(page, "!say and once more");
  await expect(answer(page, "and once more")).toBeVisible();
  await runEnded(page);
  const here = page.url();

  await page.reload();
  await expect(account(page)).toBeVisible();
  await expect(answer(page, "and once more")).toBeVisible();
  await expect(page).toHaveURL(here);

  await account(page).click();
  await page.getByRole("menuitem", { name: "Sign out" }).click();
  await expect(toProvider(page)).toBeVisible();
  await expect(page.getByRole("alert")).toHaveCount(0);
  // The server has forgotten the sign-in, not only the page.
  expect((await page.request.get("/v1/auth/me")).status()).toBe(401);
  await page.reload();
  await expect(toProvider(page)).toBeVisible();

  // The same person finds their work again, and could have picked another account.
  await signIn(page, ada, CHOOSING);
  await expect(
    rail(page).getByRole("button", { name: /^!say hello from a browser/ }),
  ).toBeVisible();

  expect(keys).toEqual([]);
  expect(violations).toEqual([]);
});

test("an address that is not let in, and a sign-in given up, are said on the sign-in screen", async ({
  page,
}) => {
  await page.goto("/#/s/ses_elsewhere");
  await signIn(page, eve);
  await expect(page.getByRole("alert")).toHaveText(
    "This account may not use this server. Ask whoever runs it to let your address in.",
  );
  // The server sends a failure back to where the sign-in was begun.
  await expect(page).toHaveURL(`${SERVERS.signIn}/#/s/ses_elsewhere`);

  await atProvider(page, CHOOSING);
  await page.getByRole("link", { name: "Cancel" }).click();
  await expect(page.getByRole("alert")).toHaveText(
    "You cancelled the sign-in. Sign in when you are ready.",
  );
});

test("a sign-in ended on the server is said on the page, which comes back to the session with what was typed", async ({
  page,
}) => {
  await page.goto("/");
  await signIn(page);
  await startSession(page, "!say before the end");
  await expect(answer(page, "before the end")).toBeVisible();
  await runEnded(page);
  const here = page.url();
  await messageBox(page).fill("Not sent yet");

  singletree("signIn", "signins", "end", ada.email);
  // Whatever asks next finds out: the list within 5 s, the stream at its next keepalive.
  await expect(page.getByRole("alert")).toHaveText(
    "Your sign-in has ended. Sign in again to go on where you were.",
    { timeout: 45_000 },
  );

  await signIn(page);
  await expect(page).toHaveURL(here);
  await expect(answer(page, "before the end")).toBeVisible();
  await expect(messageBox(page)).toHaveValue("Not sent yet");
});

test("reached by another name than public_url, the first sign-in works, and ends on that one", async ({
  page,
}) => {
  // The cookie that ties a sign-in to its browser belongs to the host name it is set at, so the
  // server has the sign-in begin at the one the provider sends the browser back to.
  await page.goto(`${SERVERS.signIn.replace("127.0.0.1", "localhost")}/#/new`);
  await signIn(page);
  await expect(account(page)).toBeVisible();
  await expect(page).toHaveURL(`${SERVERS.signIn}/#/new`);
});

test("the admin page opens through a sign-in, and after its sign-out only when asked", async ({
  page,
}) => {
  await page.goto("/admin");
  await expect(title(page, "Admin")).toBeVisible();
  await signIn(page);

  const users = page.getByRole("region", { name: "Users" });
  await expect(users).toBeVisible();
  await expect(page).toHaveURL(`${SERVERS.signIn}/admin`);
  await expect(page.getByText(ada.email).first()).toBeVisible();
  await expect(page.getByRole("region", { name: "Server", exact: true })).toContainText(
    "Single sign-on and API keys",
  );

  await page.getByRole("button", { name: "Sign out" }).click();
  await expect(title(page, "You are signed out")).toBeVisible();
  await page.reload();
  await expect(title(page, "You are signed out")).toBeVisible();
  await page.getByRole("button", { name: "Open the admin page" }).click();
  await expect(users).toBeVisible();

  // The chat knows the person, and its sign-out ends the admin session with the rest.
  await page.goto("/");
  await account(page).click();
  await page.getByRole("menuitem", { name: "Sign out" }).click();
  await expect(toProvider(page)).toBeVisible();
  await page.goto("/admin");
  await signIn(page, ada, CHOOSING);
  await expect(users).toBeVisible();
});

test("a sign-in begun on the admin page that is refused is said there", async ({ page }) => {
  await page.goto("/admin");
  await signIn(page, eve);
  await expect(title(page, "Admin")).toBeVisible();
  await expect(page.getByRole("alert")).toHaveText(
    "This account may not use this server. Ask whoever runs it to let your address in.",
  );
  await expect(page).toHaveURL(`${SERVERS.signIn}/admin`);
  await signIn(page, ada, CHOOSING);
  await expect(page.getByRole("region", { name: "Users" })).toBeVisible();
});

test("an account that is not an admin is told so, and can sign out", async ({ page }) => {
  await page.goto("/admin");
  await signIn(page, grace);
  await expect(title(page, "This account cannot open the admin page")).toBeVisible();
  await expect(page.getByRole("alert")).toContainText(grace.email);
  await page.getByRole("button", { name: "Sign out" }).click();
  await expect(title(page, "You are signed out")).toBeVisible();
  expect((await page.request.get("/v1/auth/me")).status()).toBe(401);
  await signIn(page, ada, CHOOSING);
  await expect(page.getByRole("region", { name: "Users" })).toBeVisible();
});
