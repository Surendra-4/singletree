// A few screens against the pictures of them in the folder beside this file, pixel by pixel, for the
// changes that no other test sees: a colour, a gap, a font. The data and the clock are fixed and
// nothing moves.
//
// The pictures are recorded and compared on GitHub's runner. The page brings its own fonts, but how
// their edges are smoothed is the machine's: another system, another version of Chromium or
// another fontconfig can differ by a shade along the letters. The README says how to record them
// again after a change that is meant.

import type { Page } from "@playwright/test";
import {
  attempts,
  expect,
  filesButton,
  filesPanel,
  heading,
  messageBox,
  oidc,
  openAttempt,
  rail,
  sessionRow,
  signInButton,
  test,
  thread,
} from "./util";

const NOW = new Date("2026-06-10T12:00:00");
const DATES = "Fix the failing date parser test";
const PHONE = { width: 390, height: 844 };

async function open(page: Page, title: string) {
  if (page.viewportSize()?.width === PHONE.width) {
    await page.getByRole("button", { name: "Open the sidebar" }).click();
  }
  await sessionRow(page, title).click();
  await expect(heading(page, title)).toBeVisible();
}

async function finished(page: Page) {
  await open(page, DATES);
  await expect(thread(page).getByRole("button", { name: "Copy answer" }).last()).toBeVisible();
}

async function waiting(page: Page) {
  await open(page, "Add a --json flag to the CLI");
  await expect(page.getByRole("region", { name: "Allow this edit?" })).toBeVisible();
}

/** The notes, once the sessions they came from have been looked up. */
async function memory(page: Page) {
  if (page.viewportSize()?.width === PHONE.width) {
    await page.getByRole("button", { name: "Open the sidebar" }).click();
  }
  await rail(page).getByRole("button", { name: "Memory", exact: true }).click();
  await expect(page.getByRole("link", { name: DATES })).toBeVisible();
  await expect(page.getByText("from a deleted session")).toBeVisible();
}

/** The admin page, the whole of it, signed in by the mock's link. */
async function dashboard(page: Page) {
  await page.goto("/admin#code=mock-code");
  await expect(page.getByRole("region", { name: "Users" })).toBeVisible();
  await expect(page.locator(".plot > svg")).toHaveCount(4);
}

/** The sign-in screen of a server with an identity provider, with a refusal to say. */
async function signInScreen(page: Page, mock: string) {
  await oidc(page, mock);
  await page.goto("/?signin_error=not_allowed");
  await expect(page.getByRole("alert")).toBeVisible();
}

/** Signed in through the provider, with the account menu open. */
async function account(page: Page, mock: string) {
  await oidc(page, mock);
  await page.reload();
  await signInButton(page).click();
  await expect(sessionRow(page, DATES)).toBeVisible();
  await rail(page)
    .getByRole("button", { name: /^Account: / })
    .click();
  await expect(page.getByRole("menu", { name: "Account" })).toBeVisible();
}

/** The name of each picture, and the way to what is on it from the new-session screen. */
type Pictures = Record<string, (page: Page, mock: string) => Promise<void>>;

const DESKTOP: Pictures = {
  "new-session": async (page) => {
    await messageBox(page).fill("Find out why the date parser test fails and fix it.");
  },
  conversation: finished,
  approval: waiting,
  files: async (page) => {
    await finished(page);
    await filesButton(page).click();
    await filesPanel(page)
      .getByRole("button", { name: /dates\.py/ })
      .first()
      .click();
    await expect(filesPanel(page).getByRole("region", { name: /^Changes in/ })).toBeVisible();
  },
  attempts: async (page, mock) => {
    await openAttempt(page, mock, "second");
    await expect(attempts(page)).toContainText("Attempt 2 of 3");
  },
  "session-settings": async (page) => {
    await page.getByRole("button", { name: "Session settings" }).click();
    // The panel scrolls: down to the last of the servers, under the switches.
    const last = page.getByRole("checkbox", { name: /^billing/ });
    await last.scrollIntoViewIfNeeded();
    await expect(last).toBeInViewport();
  },
  "web-and-memory": async (page, mock) => {
    await page.request.post(`${mock}/__mock/web-session`);
    await open(page, "Look up how pytest fixtures work");
    const log = thread(page);
    await log.getByRole("button", { name: /^The agent was shown 2 notes/ }).click();
    await log.getByRole("button", { name: /^Searched the web for .* and 1 more step/ }).click();
    await log.getByRole("button", { name: /^Searched the web for .* 640 ms$/ }).click();
    await expect(log.getByText(/1\. How to use fixtures/)).toBeVisible();
  },
  memory,
  mcp: async (page, mock) => {
    await page.request.post(`${mock}/__mock/mcp-session`);
    await open(page, "Why do the slow tests not run?");
    const log = thread(page);
    await log.getByRole("button", { name: /^Called search on docs.* and 1 more step/ }).click();
    await log.getByRole("button", { name: /^Called read_page on docs 52 ms$/ }).click();
    await expect(log.getByText(/Running the tests: run make test/)).toBeVisible();
  },
  delegation: async (page, mock) => {
    await page.request.post(`${mock}/__mock/delegation`);
    await page.reload();
    await open(page, "Which date formats are tested?");
    await thread(page)
      .getByRole("button", { name: /^Delegated a task/ })
      .click();
    await thread(page)
      .getByRole("button", { name: /^Delegated “/ })
      .click();
    await expect(thread(page).getByText(/reads ISO dates and slashed dates/)).toBeVisible();
  },
  admin: dashboard,
  "sign-in": signInScreen,
  account,
};
const ON_A_PHONE: Pictures = {
  "phone-conversation": finished,
  "phone-approval": waiting,
  "phone-memory": memory,
  "phone-admin": dashboard,
  "phone-sign-in": signInScreen,
};

for (const [screens, viewport] of [
  [DESKTOP, { width: 1440, height: 900 }],
  [ON_A_PHONE, PHONE],
] as const) {
  test.describe(`at ${viewport.width}x${viewport.height}`, () => {
    test.use({ viewport });

    for (const [name, go] of Object.entries(screens)) {
      test(`${name} looks as it did`, async ({ page, request, mock }) => {
        await page.clock.setFixedTime(NOW);
        await request.post(`${mock}/__mock/reset`, { data: { now: NOW.getTime() } });
        await page.goto("/#/new");
        await expect(messageBox(page)).toBeVisible();
        await go(page, mock);
        await page.mouse.move(0, 0);
        await page.evaluate(() => document.fonts.ready);
        const themes = name === "phone-admin" ? (["light"] as const) : (["light", "dark"] as const);
        for (const theme of themes) {
          await page.emulateMedia({ colorScheme: theme });
          await expect(page).toHaveScreenshot(`${name}-${theme}.png`, {
            fullPage: name.endsWith("admin"),
            // The server's address, which has the port of this run in it.
            mask: [rail(page).getByRole("button", { name: /^Connection: / })],
          });
        }
      });
    }
  });
}
