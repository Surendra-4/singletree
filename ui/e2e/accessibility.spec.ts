// The main screens against the rules of WCAG 2.2 A and AA that axe can check, in both themes, and
// what a page in the user's own high contrast colours has to keep. What axe cannot check (that the
// words make sense, what a screen reader makes of it) is in the other specs or needs a person.

import AxeBuilder from "@axe-core/playwright";
import type { Locator, Page } from "@playwright/test";
import {
  attempts,
  commandBar,
  expect,
  filesButton,
  filesPanel,
  forksButton,
  forkTree,
  heading,
  holdAnswers,
  messageBox,
  oidc,
  openApp,
  openAttempt,
  openSession,
  rail,
  sessionRow,
  signInButton,
  startSession,
  test,
  thread,
  tool,
} from "./util";

const LAYOUT = "Summarise the repo layout";
const DATES = "Fix the failing date parser test";
const WCAG = ["wcag2a", "wcag2aa", "wcag21a", "wcag21aa", "wcag22aa"];

test.beforeEach(async ({ page, mock }) => {
  await openApp(page, mock);
});

async function openAdmin(page: Page) {
  await page.goto("/admin#code=mock-code");
  await expect(page.getByRole("region", { name: "Users" }).getByRole("table")).toBeVisible();
  await expect(page.locator(".plot > svg").first()).toBeVisible();
}

/** What each screen is, and the way there from the new-session screen. */
const SCREENS: Record<string, (page: Page, mock: string) => Promise<void>> = {
  "a new session with its settings": async (page) => {
    await messageBox(page).fill("Count the words in README.md");
    await page.getByRole("button", { name: "Session settings" }).click();
  },
  "a finished conversation": async (page) => {
    await openSession(page, DATES);
    const work = thread(page).getByRole("button", { name: /^Read tests\/test_dates\.py/ });
    await work.click();
    await thread(page)
      .getByRole("button", { name: /^Edited src\/dates\.py/ })
      .first()
      .click();
  },
  "an answer that is being written": async (page, mock) => {
    await holdAnswers(page, mock, 3);
    await startSession(page, "!slow");
    await expect(thread(page).getByText(/This is paragraph 2 of/)).toBeVisible();
  },
  "a call that waits for approval": async (page) => {
    await openSession(page, "Add a --json flag to the CLI");
    await expect(page.getByRole("region", { name: "Allow this edit?" })).toBeVisible();
  },
  "the files that changed": async (page) => {
    await openSession(page, DATES);
    await filesButton(page).click();
    await filesPanel(page)
      .getByRole("button", { name: /dates\.py/ })
      .first()
      .click();
    await expect(filesPanel(page).getByRole("region", { name: /^Changes in/ })).toBeVisible();
  },
  "all files as a tree": async (page) => {
    await openSession(page, DATES);
    await filesButton(page).click();
    await filesPanel(page).getByRole("tab", { name: "All files" }).click();
    await filesPanel(page).getByRole("treeitem", { name: "tests", exact: true }).click();
    await filesPanel(page).getByRole("treeitem", { name: "test_dates.py" }).click();
    await expect(filesPanel(page).getByRole("region", { name: /^Contents of/ })).toBeVisible();
  },
  "a rewound view": async (page) => {
    await openSession(page, DATES);
    await thread(page)
      .getByRole("button", { name: /^Rewind to before this message: Also/ })
      .click();
    await expect(page.getByRole("region", { name: "Rewind" })).toBeVisible();
  },
  "the attempts at a message": async (page, mock) => {
    await openAttempt(page, mock, "second");
    await expect(attempts(page)).toContainText("Attempt 2 of 3");
  },
  "the tree of forks": async (page, mock) => {
    await openAttempt(page, mock, "second");
    await forksButton(page).click();
    await expect(forkTree(page)).toBeVisible();
  },
  "the command bar": async (page) => {
    await openSession(page, LAYOUT);
    await page.keyboard.press("Control+k");
    await expect(commandBar(page)).toBeVisible();
  },
  "the connection dialog": async (page) => {
    await rail(page)
      .getByRole("button", { name: /^Connection: / })
      .click();
    await expect(page.getByRole("dialog", { name: "Connection" })).toBeVisible();
  },
  "the keyboard shortcuts": async (page) => {
    await messageBox(page).blur();
    await page.keyboard.press("?");
    await expect(page.getByRole("dialog", { name: "Keyboard shortcuts" })).toBeVisible();
  },
  "the deletion of a session": async (page) => {
    await openSession(page, LAYOUT);
    await page.getByRole("button", { name: "Session menu" }).click();
    await page.getByRole("menuitem", { name: "Delete" }).click();
    await expect(page.getByRole("dialog", { name: "Delete this session?" })).toBeVisible();
  },
  "the memory page": async (page) => {
    await page.goto("/#/memory");
    await expect(page.getByRole("link", { name: DATES })).toBeVisible();
    await expect(page.getByText("from a deleted session")).toBeVisible();
  },
  "the question before all notes are deleted": async (page) => {
    await page.goto("/#/memory");
    await page.getByRole("button", { name: "Delete all" }).click();
    await expect(page.getByRole("dialog", { name: "Delete all notes?" })).toBeVisible();
  },
  "the work with the web and the notes, opened": async (page, mock) => {
    await page.request.post(`${mock}/__mock/web-session`);
    await openSession(page, "Look up how pytest fixtures work");
    const log = thread(page);
    await log.getByRole("button", { name: /^The agent was shown 2 notes/ }).click();
    await log.getByRole("button", { name: /^Searched the web for .* and 1 more step/ }).click();
    await log.getByRole("button", { name: /^Read https:.* 420 ms$/ }).click();
    await expect(log.getByRole("link", { name: /^https:/ })).toBeVisible();
  },
  "the work with MCP servers, one of them away": async (page, mock) => {
    await page.request.post(`${mock}/__mock/mcp-session`);
    await openSession(page, "Why do the slow tests not run?");
    const log = thread(page);
    await log.getByRole("button", { name: /^Called search on docs.* and 1 more step/ }).click();
    await log.getByRole("button", { name: /^Tried to call read_page on docs/ }).click();
    await expect(log.getByText("docs_read_page reported an error.")).toBeVisible();
    await page.getByRole("button", { name: "Tools: docs, tickets, billing" }).click();
  },
  "a note that waits for approval": async (page) => {
    await page.getByRole("button", { name: "Permissions: Auto" }).click();
    await page.getByRole("menuitemradio", { name: /^Ask first/ }).click();
    await page.getByRole("button", { name: "Session settings" }).click();
    await page.getByRole("switch", { name: /^Memory/ }).check();
    await page.keyboard.press("Escape");
    await messageBox(page).fill(tool("remember", { text: "Use tabs." }));
    await messageBox(page).press("Enter");
    await expect(page.getByRole("region", { name: "Allow saving this note?" })).toBeVisible();
  },
  "an address that names nothing": async (page) => {
    await page.goto("/#/nowhere");
    await expect(heading(page, "Not found")).toBeVisible();
  },
  "a page that stopped working": async (page) => {
    await page.route("**/v1/meta", (route) => route.fulfill({ json: {} }));
    await page.reload();
    await expect(heading(page, "This page stopped working")).toBeVisible();
  },
  "the sign-in screen, after a sign-in that did not work": async (page, mock) => {
    await oidc(page, mock);
    await page.goto("/?signin_error=not_allowed");
    await expect(page.getByRole("alert")).toBeVisible();
    await expect(signInButton(page)).toBeVisible();
  },
  "the account menu": async (page, mock) => {
    await oidc(page, mock);
    await page.reload();
    await signInButton(page).click();
    await rail(page)
      .getByRole("button", { name: /^Account: / })
      .click();
    await expect(page.getByRole("menu", { name: "Account" })).toBeVisible();
  },
  "the admin page's sign-in through a provider": async (page, mock) => {
    await oidc(page, mock);
    await page.goto("/admin");
    await expect(page.getByRole("link", { name: "Sign in with Example ID" })).toBeVisible();
  },
  "the admin sign-in screen": async (page) => {
    await page.goto("/admin");
    await expect(heading(page, "Admin")).toBeVisible();
  },
  "the admin dashboard": openAdmin,
  "a user on the admin page": async (page) => {
    await openAdmin(page);
    await page.getByRole("region", { name: "Right now" }).getByRole("button").first().click();
    await expect(page.getByRole("dialog").getByRole("heading", { name: "API keys" })).toBeVisible();
  },
};

for (const [name, open] of Object.entries(SCREENS)) {
  test(`${name} breaks no rule of WCAG 2.2 AA in either theme`, async ({ page, mock }) => {
    await open(page, mock);
    for (const theme of ["light", "dark"] as const) {
      await page.emulateMedia({ colorScheme: theme });
      const { violations } = await new AxeBuilder({ page }).withTags(WCAG).analyze();
      const found = violations.flatMap(({ id, nodes }) =>
        nodes.map((node) => `${id}: ${node.target.join(" ")}: ${node.failureSummary}`),
      );
      expect(found, `in the ${theme} theme`).toEqual([]);
    }
  });
}

test.describe("in the user's own high contrast colours", () => {
  test.beforeEach(async ({ page }) => {
    await page.emulateMedia({ forcedColors: "active" });
  });

  /** The fill and the ink of an element, and the ring around it when it has one. */
  const look = (target: Locator) =>
    target.evaluate((element) => {
      const { backgroundColor, color, outlineStyle, outlineWidth } = getComputedStyle(element);
      return { fill: backgroundColor, ink: color, ring: `${outlineStyle} ${outlineWidth}` };
    });

  test("the open session, the chosen option, the open file and its tab stand out from the others", async ({
    page,
  }) => {
    // The session that waits for the user has a ring that is filled, and not only of its colour.
    const asks = rail(page).getByRole("img", { name: "Waiting for you" });
    expect((await look(asks)).fill).toBe((await look(asks)).ink);

    await openSession(page, DATES);
    const marked = await look(sessionRow(page, DATES));
    expect(marked).not.toEqual(await look(sessionRow(page, LAYOUT)));

    await filesButton(page).click();
    const panel = filesPanel(page);
    expect(await look(filesButton(page))).toMatchObject({ fill: marked.fill, ink: marked.ink });
    expect(await look(panel.getByRole("tab", { name: /^Changes/ }))).toMatchObject({
      fill: marked.fill,
      ink: marked.ink,
    });
    expect((await look(panel.getByRole("tab", { name: "All files" }))).fill).not.toBe(marked.fill);
    const file = panel.getByRole("button", { name: /dates\.py/ }).first();
    await file.click();
    await page.mouse.move(0, 0);
    expect((await look(file)).fill).toBe(marked.fill);

    await page.keyboard.press("Control+k");
    const options = commandBar(page).getByRole("option");
    await expect(options.first()).toHaveAttribute("aria-selected", "true");
    expect((await look(options.first())).fill).toBe(marked.fill);
    expect((await look(options.last())).fill).not.toBe(marked.fill);
  });

  test("the focus has a ring, also in the message box and on what is marked already", async ({
    page,
  }) => {
    await openSession(page, LAYOUT);
    await expect(messageBox(page)).toBeFocused();
    await page.keyboard.press("Shift+Tab");
    await page.keyboard.press("Tab");
    await expect(messageBox(page)).toBeFocused();
    const composer = messageBox(page).locator("xpath=ancestor::*[contains(@class,'composer')]");
    expect((await look(composer.last())).ring).toBe("solid 2px");

    const row = sessionRow(page, LAYOUT);
    await row.focus();
    await page.keyboard.press("Tab");
    await page.keyboard.press("Shift+Tab");
    await expect(row).toBeFocused();
    expect((await look(row)).ring).toBe("solid 2px");
  });

  test("the marks of the attempts and of the line are drawn", async ({ page, mock }) => {
    await openAttempt(page, mock, "second");
    const pips = attempts(page).getByRole("img");
    await expect(pips).toHaveCount(3);
    expect((await look(pips.nth(1))).ring).toMatch(/^solid/);
    const ground = (await look(page.locator("body"))).fill;
    expect((await look(pips.nth(0))).ink).not.toBe(ground);
    const line = await thread(page)
      .getByRole("button", { name: /^Rewind to before this message/ })
      .first()
      .evaluate((node) => getComputedStyle(node.parentElement ?? node, "::before").backgroundColor);
    expect(line).not.toBe(ground);
  });
});
