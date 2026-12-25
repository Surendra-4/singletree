// What the specs share: where the mock is, the few places of the page every flow goes through,
// and how a session is started and written to. Everything is found by role and name.

import { type APIRequestContext, expect, type Locator, type Page } from "@playwright/test";

/** The mock API, for its test routes. The page itself reaches it through the preview server. */
export const MOCK = `http://127.0.0.1:${process.env.MOCK_PORT ?? 8787}`;

export const rail = (page: Page) => page.getByRole("navigation", { name: "Sessions" });
export const thread = (page: Page) => page.getByRole("log", { name: "Conversation" });
export const messageBox = (page: Page) => page.getByRole("textbox", { name: "Message" });
export const filesPanel = (page: Page) => page.getByRole("complementary", { name: "Files" });
export const stopButton = (page: Page) => page.getByRole("button", { name: "Stop", exact: true });
export const sendButton = (page: Page) => page.getByRole("button", { name: "Send", exact: true });

/** The Files button of the top bar, whatever count it carries. */
export const filesButton = (page: Page) =>
  page.getByRole("button", { name: /^Files( \d+ changed)?$/ });

const literal = (text: string) => text.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");

/** A session's row in the rail. Its name starts with the title; a presence word may follow. */
export const sessionRow = (page: Page, title: string) =>
  rail(page).getByRole("button", { name: new RegExp(`^${literal(title)}`) });

/** The title of the open session, or "New session", in the top bar. */
export const heading = (page: Page, title: string) =>
  page.getByRole("heading", { level: 1, name: title });

/** A fresh mock and the app on its first screen, with the session list loaded. */
export async function openApp(page: Page, request: APIRequestContext, path = "/#/new") {
  await request.post(`${MOCK}/__mock/reset`);
  await page.goto(path);
  await expect(rail(page).getByRole("button", { name: /^Connection: .*connected/ })).toBeVisible();
}

export async function openSession(page: Page, title: string) {
  await sessionRow(page, title).first().click();
  await expect(heading(page, title)).toBeVisible();
}

/** Start a session from the new-session screen and wait until it is the open one. */
export async function startSession(
  page: Page,
  task: string,
  options: { permission?: "Auto" | "Ask first" | "Read only"; model?: string } = {},
) {
  await page.goto("/#/new");
  await expect(heading(page, "New session")).toBeVisible();
  if (options.permission) {
    await page.getByRole("button", { name: /^Permissions: / }).click();
    await page.getByRole("menuitemradio", { name: new RegExp(`^${options.permission}`) }).click();
  }
  if (options.model) {
    await page.getByRole("button", { name: /^Model: / }).click();
    await page.getByRole("menuitemradio", { name: new RegExp(`^${options.model} `) }).click();
  }
  await messageBox(page).fill(task);
  await sendButton(page).click();
  await expect(page).toHaveURL(/#\/s\//);
}

/** Send a message in the open session. `delivery` is chosen first when a run is open. */
export async function send(
  page: Page,
  text: string,
  delivery?: "After this turn" | "At the next step" | "Interrupt now",
) {
  await messageBox(page).fill(text);
  if (delivery) {
    await page.getByRole("button", { name: "After this turn" }).click();
    await page.getByRole("menuitemradio", { name: new RegExp(`^${delivery}`) }).click();
  }
  await messageBox(page).press("Enter");
}

/** The run is over: there is nothing to stop and the composer sends again. */
export async function runEnded(page: Page) {
  await expect(stopButton(page)).toHaveCount(0);
  await expect(sendButton(page)).toBeVisible();
}

/** The id of the open session, from the address. */
export const sessionId = (page: Page) =>
  decodeURIComponent(new URL(page.url()).hash.replace("#/s/", ""));

/** `count` numbered words, so a test can tell whether streamed text has a gap in it. */
export const words = (count: number) =>
  Array.from({ length: count }, (_, i) => `w${i + 1}`).join(" ");

/** A `!tool` line for the scripted model of the mock and of the real server. */
export const tool = (name: string, args: Record<string, unknown>) =>
  `!tool ${name} ${JSON.stringify(args)}`;

/**
 * Press `key` until `target` has the focus, the way a keyboard user gets there: Tab and
 * Shift+Tab between controls, an arrow key inside a list. Nothing is pressed when it has it.
 */
export async function tabTo(page: Page, target: Locator, key = "Tab") {
  const focused = () => target.evaluate((element) => element === document.activeElement);
  for (let presses = 0; presses < 60; presses += 1) {
    if (await focused()) return;
    await page.keyboard.press(key);
  }
  if (!(await focused())) throw new Error(`${key} did not reach ${target}`);
}

/** The page is no wider than the window: nothing has to be scrolled sideways. */
export async function expectNoSidewaysScroll(page: Page) {
  const overflow = await page.evaluate(
    () => document.documentElement.scrollWidth - window.innerWidth,
  );
  expect(overflow).toBeLessThanOrEqual(0);
}
