// What the specs share: the test object of the flows against the mock, the few places of the
// page every flow goes through, and how a session is started and written to. Everything is found
// by role and name.

import { test as base, expect, type Locator, type Page } from "@playwright/test";

export { expect };

const UI_PORT = Number(process.env.UI_PORT ?? 4173);
const MOCK_PORT = Number(process.env.MOCK_PORT ?? 8787);

/**
 * The `test` of the flows against the mock. Every worker has a mock of its own and a preview
 * server in front of it (see playwright.config.ts), so tests in different workers do not see
 * each other's sessions and each can reset its mock.
 */
export const test = base.extend<{ mock: string }>({
  /** The mock's own address, for its test routes and for reaching it as another origin. */
  // biome-ignore lint/correctness/noEmptyPattern: Playwright reads the fixtures a function asks for from this pattern
  mock: async ({}, use, testInfo) => {
    await use(`http://127.0.0.1:${MOCK_PORT + testInfo.parallelIndex}`);
  },
  // biome-ignore lint/correctness/noEmptyPattern: as above
  baseURL: async ({}, use, testInfo) => {
    await use(`http://127.0.0.1:${UI_PORT + testInfo.parallelIndex}`);
  },
});

export const rail = (page: Page) => page.getByRole("navigation", { name: "Sessions" });
export const thread = (page: Page) => page.getByRole("log", { name: "Conversation" });
export const messageBox = (page: Page) => page.getByRole("textbox", { name: "Message" });
export const filesPanel = (page: Page) => page.getByRole("complementary", { name: "Files" });
export const stopButton = (page: Page) => page.getByRole("button", { name: "Stop", exact: true });
export const sendButton = (page: Page) => page.getByRole("button", { name: "Send", exact: true });

/**
 * Something the agent said, by its whole text. The user's bubble that asked for it with
 * `!say <text>` holds the same words and does not match.
 */
export const said = (page: Page, text: string) => thread(page).getByText(text, { exact: true });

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
export async function openApp(page: Page, mock: string, path = "/#/new") {
  await page.request.post(`${mock}/__mock/reset`);
  await page.goto(path);
  await expect(rail(page).getByRole("button", { name: /^Connection: .*connected/ })).toBeVisible();
}

/** The mock signs people in through a provider from here on, until it is reset. */
export const oidc = (page: Page, mock: string, person: { email?: string; name?: string } = {}) =>
  page.request.post(`${mock}/__mock/oidc`, { data: person });

export const signInButton = (page: Page) =>
  page.getByRole("link", { name: "Sign in with Example ID" });

/** A fresh mock that signs people in, and the sign-in screen at `path`. */
export async function openSignedOut(page: Page, mock: string, path = "/#/new") {
  await page.request.post(`${mock}/__mock/reset`);
  await oidc(page, mock);
  // From elsewhere, so that the app is loaded anew where it was open before.
  await page.goto("about:blank");
  await page.goto(path);
  await expect(signInButton(page)).toBeVisible();
}

export async function openSession(page: Page, title: string) {
  await sessionRow(page, title).first().click();
  await expect(heading(page, title)).toBeVisible();
}

/**
 * The sessions of the mock's /__mock/attempts: the first one with three attempts at its last
 * message, whose checks failed, the second attempt, which is verified, the third, which was
 * stopped, and two forks of the second: one goes on from its end, and one was cut from the middle
 * of its run and has nothing said in it yet.
 */
export const ATTEMPTS = {
  title: "Fix the date parser",
  message: "Raise a clear error when the input is not a date.",
  first: "/#/s/ses_try06",
  second: "/#/s/ses_try07",
  third: "/#/s/ses_try08",
  onwards: "/#/s/ses_try09",
  cut: "/#/s/ses_try10",
} as const;

/** Add those sessions to the mock and open one of them. */
export async function openAttempt(
  page: Page,
  mock: string,
  which: Exclude<keyof typeof ATTEMPTS, "title" | "message">,
) {
  await page.request.post(`${mock}/__mock/attempts`);
  await page.goto(ATTEMPTS[which]);
  await page.reload();
  await expect(heading(page, ATTEMPTS.title)).toBeVisible();
}

/** The command bar, its field, and what it offers under it. */
export const commandBar = (page: Page) => page.getByRole("dialog", { name: "Command bar" });
export const commandField = (page: Page) =>
  commandBar(page).getByRole("combobox", { name: "Command or session" });
export const option = (page: Page, name: string | RegExp) =>
  commandBar(page).getByRole("option", { name });

/** The switcher under a message that has more than one attempt. */
export const attempts = (page: Page) =>
  thread(page).getByRole("group", { name: "Attempts at this message" });

/** The control in the bar that opens the tree of a session's forks, whatever it counts. */
export const forksButton = (page: Page) => page.getByRole("button", { name: /^Forks \d+\+?$/ });

export const forkTree = (page: Page) =>
  page.getByRole("tree", { name: "Sessions and their forks" });

/** Start a session from the new-session screen and wait until it is the open one. */
export async function startSession(
  page: Page,
  task: string,
  options: {
    permission?: "Auto" | "Ask first" | "Read only";
    model?: string;
    subagents?: boolean;
  } = {},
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
  if (options.subagents) {
    await page.getByRole("button", { name: "Session settings" }).click();
    await page.getByRole("switch", { name: /^Sub-agents/ }).check();
    await page.keyboard.press("Escape");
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

/**
 * Make the mock's streamed answers wait once they have sent `paragraphs` paragraphs, so that a
 * test can act while an answer is still arriving however slow the machine is. A stop or an
 * interrupting message still ends such an answer. Lasts until `releaseAnswers` or the next reset.
 */
export async function holdAnswers(page: Page, mock: string, paragraphs: number) {
  await page.request.post(`${mock}/__mock/hold-streams`, { data: { paragraphs } });
}

export async function releaseAnswers(page: Page, mock: string) {
  await page.request.post(`${mock}/__mock/release-streams`);
}

/**
 * The mock's `!slow` answer has arrived in full. It streams for some seconds, and a loaded
 * machine stretches that, so this waits longer than the other checks do.
 */
export async function slowAnswerEnded(page: Page) {
  await expect(thread(page).getByText(/This is paragraph 37 of/)).toBeVisible({ timeout: 60_000 });
}

/**
 * The control cannot be reached: it is under a drawer, a sheet or a dialog, which makes the
 * page behind it inert. Such a control does not take the focus.
 */
export async function expectOutOfReach(target: Locator) {
  await target.focus();
  await expect(target).not.toBeFocused();
}

/** The session list is off the screen and out of reach: hidden as a column, or a closed drawer. */
export async function expectRailAway(page: Page) {
  await expect(rail(page)).not.toBeInViewport();
  await expectOutOfReach(rail(page).getByRole("button", { name: "New session" }));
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
