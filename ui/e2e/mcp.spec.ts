// MCP servers in a session: the boxes that ask for them, the steps of their tools, and what is
// said when a run had none from one of them.

import type { Page } from "@playwright/test";
import {
  expect,
  messageBox,
  openApp,
  openSession,
  runEnded,
  said,
  send,
  sendButton,
  test,
  thread,
  tool,
} from "./util";

const INTRO = "Tools from services the operator connected. They run outside the sandbox.";
/** The session of the mock's /__mock/mcp-session. */
const SLOW_TESTS = "Why do the slow tests not run?";

const settingsButton = (page: Page) => page.getByRole("button", { name: /^Session settings/ });
const settings = (page: Page) => page.getByRole("dialog", { name: "Session settings" });
const box = (page: Page, server: string) =>
  settings(page).getByRole("checkbox", { name: new RegExp(`^${server}`) });
const offers = (page: Page, mock: string, mcp: object[]) =>
  page.request.post(`${mock}/__mock/offers`, { data: { mcp } });

/** Ask for these servers on the new-session screen. */
async function choose(page: Page, ...servers: string[]) {
  await settingsButton(page).click();
  for (const server of servers) await box(page, server).check();
  await page.keyboard.press("Escape");
}

async function start(page: Page, task: string) {
  await messageBox(page).fill(task);
  await sendButton(page).click();
  await expect(page).toHaveURL(/#\/s\//);
}

const posted = (page: Page) =>
  page.waitForRequest(
    (request) => request.method() === "POST" && request.url().endsWith("/v1/sessions"),
  );

test.beforeEach(async ({ page, mock }) => {
  await openApp(page, mock);
});

test("each server has a box with how many tools it adds, and the session says which it has @core", async ({
  page,
}) => {
  await settingsButton(page).click();
  await expect(settings(page)).toContainText(INTRO);
  await expect(box(page, "docs")).toHaveAccessibleName(/^docs\s*2 tools$/);
  await expect(box(page, "tickets")).toHaveAccessibleName(/^tickets\s*1 tool$/);
  await expect(box(page, "billing")).toHaveAccessibleName(/^billing\s*Unavailable now$/);
  await expect(box(page, "billing")).toBeDisabled();
  await box(page, "docs").check();
  await box(page, "tickets").check();
  await page.keyboard.press("Escape");
  await expect(page.getByRole("button", { name: "Session settings, 1 changed" })).toBeVisible();

  const created = posted(page);
  await start(page, "!say hello");
  expect((await created).postDataJSON().config.features).toEqual({ mcp: ["docs", "tickets"] });
  await runEnded(page);

  await page.getByRole("button", { name: "Tools: docs, tickets" }).click();
  const panel = page.getByRole("dialog", { name: "Tools" });
  await expect(panel).toContainText(INTRO);
  await expect(panel.getByText("2 tools")).toBeVisible();
  await expect(panel.getByText("1 tool")).toBeVisible();
});

test("a box that is cleared again is not sent", async ({ page }) => {
  await choose(page, "docs");
  await settingsButton(page).click();
  await box(page, "docs").uncheck();
  await page.keyboard.press("Escape");
  await expect(page.getByRole("button", { name: "Session settings", exact: true })).toBeVisible();
  const created = posted(page);
  await start(page, "!say hello");
  expect((await created).postDataJSON().config.features).toEqual({});
});

test("a server without MCP servers shows nothing of them", async ({ page, mock }) => {
  await offers(page, mock, []);
  await page.reload();
  await settingsButton(page).click();
  await expect(settings(page).getByRole("switch", { name: /^Sub-agents/ })).toBeVisible();
  await expect(settings(page).getByRole("checkbox")).toHaveCount(0);
  await expect(settings(page)).not.toContainText(INTRO);
});

test("a server that no longer has one says why the session was not made", async ({
  page,
  mock,
}) => {
  await choose(page, "docs");
  await offers(page, mock, []);
  await messageBox(page).fill("!say hello");
  await sendButton(page).click();
  await expect(page.getByRole("main").getByRole("alert")).toContainText(
    "No MCP server is named 'docs'; configured servers: none.",
  );
});

test("the calls of a server's tools read like other steps, and open to what was sent and came back @core", async ({
  page,
  mock,
}) => {
  await page.request.post(`${mock}/__mock/mcp-session`);
  await openSession(page, SLOW_TESTS);
  const log = thread(page);
  await expect(
    log.getByText("billing could not be reached, so the agent did not have its tools."),
  ).toBeVisible();
  await log
    .getByRole("button", {
      name: /^Called search on docs, tried to call read_page on docs, called read_page on docs and 1 more step/,
    })
    .click();

  await log.getByRole("button", { name: /^Tried to call read_page on docs\s*failed/ }).click();
  await expect(log.getByText("docs_read_page reported an error.")).toBeVisible();
  await expect(log.getByText(/There is no page ci\./)).toBeVisible();

  await log.getByRole("button", { name: /^Called read_page on docs 52 ms$/ }).click();
  // Both opened steps are headed by the tool and its server.
  await expect(log.getByText("read_page on docs", { exact: true })).toHaveCount(2);
  await expect(log.getByText(/page: testing\s+Running the tests: run make test/)).toBeVisible();
  await expect(log.getByRole("button", { name: "Files at this step" })).toHaveCount(2);

  // A call that changed something of the server's has no files to show and no fork point.
  await log.getByRole("button", { name: /^Called create_ticket on tickets 480 ms$/ }).click();
  await expect(log.getByText(/title: CI does not pass --runslow/)).toBeVisible();
  await expect(log.getByRole("button", { name: "Files at this step" })).toHaveCount(2);

  await page.getByRole("button", { name: "Tools: docs, tickets, billing" }).click();
  await expect(page.getByRole("dialog", { name: "Tools" })).toContainText("Unavailable now");
});

test("why a run had no tools of a server is said once, in words for each reason", async ({
  page,
  mock,
}) => {
  await choose(page, "docs", "tickets");
  await start(page, "!say one");
  await runEnded(page);

  const log = thread(page);
  const changed = log.getByText(
    "The tools of docs changed after the operator approved them, so the agent did not have them.",
  );
  const gone = log.getByText(
    "tickets is no longer set up on this server, so the agent did not have its tools.",
  );
  await expect(changed).toHaveCount(0);

  await offers(page, mock, [{ name: "docs", tools: [], problem: "pin_mismatch" }]);
  await send(page, "!say two");
  await expect(said(page, "two")).toBeVisible();
  await expect(changed).toBeVisible();
  await expect(gone).toBeVisible();
  await runEnded(page);

  // Nothing has changed since, so the log records nothing and the next run repeats no line.
  await send(page, "!say three");
  await expect(said(page, "three")).toBeVisible();
  await expect(changed).toHaveCount(1);
  await expect(gone).toHaveCount(1);
});

test("a change that a server's tool would make waits for approval, in words", async ({ page }) => {
  await page.getByRole("button", { name: "Permissions: Auto" }).click();
  await page.getByRole("menuitemradio", { name: /^Ask first/ }).click();
  await choose(page, "tickets");
  await start(page, tool("tickets_create_ticket", { title: "Broken build" }));

  const card = page.getByRole("region", { name: "Allow create_ticket on tickets?" });
  await expect(card).toContainText("title: Broken build");
  await expect(card).toContainText(
    "This one is made by a service the operator connected, outside the sandbox.",
  );
  await expect(
    card.getByRole("button", { name: "Always allow create_ticket on tickets in this session" }),
  ).toBeVisible();
  await card.getByRole("button", { name: "Allow", exact: true }).click();
  await expect(said(page, "Done.")).toBeVisible();
  await expect(
    thread(page).getByRole("button", { name: /^Called create_ticket on tickets/ }),
  ).toBeVisible();
  await runEnded(page);
});

test("a sub-agent's calls of a server's tools are worded the same", async ({ page }) => {
  await settingsButton(page).click();
  await box(page, "docs").check();
  await settings(page)
    .getByRole("switch", { name: /^Sub-agents/ })
    .check();
  await page.keyboard.press("Escape");
  const task = `${tool("docs_search", { query: "setup" })}\n!say Found it.`;
  await start(page, `${tool("delegate", { task })}\n!say All done.`);
  await expect(said(page, "All done.")).toBeVisible();
  await runEnded(page);

  const log = thread(page);
  await log.getByRole("button", { name: /^Delegated a task/ }).click();
  await log.getByRole("button", { name: /^Delegated “!tool docs_search/ }).click();
  await log.getByRole("button", { name: /^Called search on docs \d/ }).click();
  await expect(log.getByText(/1\. Getting started \(setup\)/)).toBeVisible();
});
