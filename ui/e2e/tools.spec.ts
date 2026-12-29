// The web tools and memory in a session: the switches that give them, the words for what the agent
// did with them, and the notes it was shown.

import type { Page } from "@playwright/test";
import {
  expect,
  heading,
  messageBox,
  openApp,
  openSession,
  runEnded,
  said,
  send,
  sendButton,
  startSession,
  test,
  thread,
  tool,
} from "./util";

const RUN = "Run the tests with python -m pytest -q from the project root.";
const BRITISH = "Answer in British English.";
/** The session of the mock's /__mock/web-session. */
const LOOKED_UP = "Look up how pytest fixtures work";

const settingsButton = (page: Page) => page.getByRole("button", { name: /^Session settings/ });
const settings = (page: Page) => page.getByRole("dialog", { name: "Session settings" });
type Tool = "Web" | "Memory" | "Sub-agents";
const switchOf = (page: Page, name: Tool) =>
  settings(page).getByRole("switch", { name: new RegExp(`^${name}`) });
const toolsChip = (page: Page) => page.getByRole("button", { name: /^Tools: / });

/** A new session with these switched on, started with a task. */
async function startWith(page: Page, task: string, ...names: Tool[]) {
  await settingsButton(page).click();
  for (const name of names) await switchOf(page, name).check();
  await page.keyboard.press("Escape");
  await messageBox(page).fill(task);
  await sendButton(page).click();
  await expect(page).toHaveURL(/#\/s\//);
}

test.beforeEach(async ({ page, mock }) => {
  await openApp(page, mock);
});

test("the web and memory are switched on for a new session, which says so afterwards @core", async ({
  page,
}) => {
  await settingsButton(page).click();
  await expect(switchOf(page, "Web")).not.toBeChecked();
  await expect(switchOf(page, "Memory")).not.toBeChecked();
  await expect(settings(page)).toContainText(
    "Search the web and read pages. It can open only addresses you gave it or that a search or page showed it.",
  );
  await expect(settings(page)).toContainText(
    "Save short notes for later sessions, and read the ones saved before.",
  );
  await switchOf(page, "Web").check();
  await switchOf(page, "Memory").check();
  await page.keyboard.press("Escape");
  await expect(page.getByRole("button", { name: "Session settings, 2 changed" })).toBeVisible();

  const created = page.waitForRequest(
    (request) => request.method() === "POST" && request.url().endsWith("/v1/sessions"),
  );
  await messageBox(page).fill("!say hello");
  await sendButton(page).click();
  expect((await created).postDataJSON().config.features).toEqual({ web: true, memory: true });
  await runEnded(page);

  await page.getByRole("button", { name: "Tools: Web, memory" }).click();
  const panel = page.getByRole("dialog", { name: "Tools" });
  await expect(panel).toContainText("Search the web and read pages.");
  await expect(panel).toContainText("Save short notes for later sessions");
  await expect(panel).toContainText("A session keeps the tools it started with.");
});

test("a session has no chip without tools, and a switch is drawn only for what the server has", async ({
  page,
  mock,
}) => {
  await startSession(page, "!say hello");
  await runEnded(page);
  await expect(toolsChip(page)).toHaveCount(0);

  await page.request.post(`${mock}/__mock/offers`, {
    data: { web: { fetch: true, search: false }, memory: false },
  });
  await page.goto("/#/new");
  await page.reload();
  await settingsButton(page).click();
  await expect(switchOf(page, "Web")).toBeVisible();
  await expect(settings(page)).toContainText(
    "Read web pages. It can open only addresses you gave it or that a page showed it.",
  );
  await expect(switchOf(page, "Memory")).toHaveCount(0);

  await page.request.post(`${mock}/__mock/offers`, {
    data: { web: { fetch: false, search: false } },
  });
  await page.reload();
  await settingsButton(page).click();
  // Sub-agents need nothing turned on, so they are offered by any server.
  await expect(settings(page).getByRole("switch", { name: /^Sub-agents/ })).toBeVisible();
  await expect(settings(page).getByRole("switch", { name: /^(Web|Memory)/ })).toHaveCount(0);
});

test("a server that has stopped offering one says why the session was not made", async ({
  page,
  mock,
}) => {
  await settingsButton(page).click();
  await switchOf(page, "Memory").check();
  await page.keyboard.press("Escape");
  await page.request.post(`${mock}/__mock/offers`, { data: { memory: false } });
  await messageBox(page).fill("!say hello");
  await sendButton(page).click();
  await expect(page.getByRole("main").getByRole("alert")).toContainText(
    "Memory is off on this server.",
  );
  // The task is still there to be sent.
  await expect(messageBox(page)).toHaveValue("!say hello");
});

test("what was searched for, read and saved is in the work, and opens to what came back @core", async ({
  page,
  mock,
}) => {
  await page.request.post(`${mock}/__mock/web-session`);
  await openSession(page, LOOKED_UP);
  const log = thread(page);
  const work = log.getByRole("button", {
    name: /^Searched the web for “pytest fixtures clean up”, read https:.* and 1 more step/,
  });
  await work.click();

  await log.getByRole("button", { name: /^Searched the web for .* 640 ms$/ }).click();
  await expect(log.getByText(/1\. How to use fixtures/)).toBeVisible();

  await log
    .getByRole("button", { name: /^Read https:\/\/docs\.example\.com\/pytest\/fixtures 420 ms$/ })
    .click();
  await expect(log.getByText(/A fixture that yields runs what follows the yield/)).toBeVisible();
  const link = log.getByRole("link", { name: "https://docs.example.com/pytest/fixtures" });
  await expect(link).toHaveAttribute("href", "https://docs.example.com/pytest/fixtures");
  await expect(link).toHaveAttribute("target", "_blank");
  await expect(link).toHaveAttribute("rel", "noopener noreferrer");

  await log
    .getByRole("button", { name: /^Tried to read http:\/\/wiki\.corp\.internal\/testing\s*failed/ })
    .click();
  await expect(
    log.getByText(
      "wiki.corp.internal is not on the public web, so it is not fetched. Use a public address.",
    ),
  ).toBeVisible();
  await expect(log.getByRole("button", { name: "Files at this step" })).toHaveCount(3);

  // A step that changed the notes has no files to show and nothing to fork from.
  await log
    .getByRole("button", {
      name: /^Saved the note “A fixture that yields cleans up after the test\.” 5 ms$/,
    })
    .click();
  await expect(log.getByText("Saved as note note_000004.")).toBeVisible();
  await expect(log.getByRole("button", { name: "Files at this step" })).toHaveCount(3);
});

test("a session that was shown notes says so at its start, and opens to them @core", async ({
  page,
  mock,
}) => {
  await page.request.post(`${mock}/__mock/web-session`);
  await openSession(page, LOOKED_UP);
  const shown = thread(page).getByRole("button", {
    name: "The agent was shown 2 notes from earlier sessions",
  });
  await expect(shown).toHaveAttribute("aria-expanded", "false");
  await shown.click();
  await expect(thread(page).getByRole("listitem")).toHaveText([RUN, BRITISH]);
  await thread(page).getByRole("link", { name: "Manage notes" }).click();
  await expect(heading(page, "Memory")).toBeVisible();
});

test("the status line says what a web call is doing while it runs", async ({ page, mock }) => {
  await page.request.post(`${mock}/__mock/hold-tools`);
  await startWith(page, tool("web_search", { query: "pytest fixtures" }), "Web");
  const status = thread(page).getByRole("button", {
    name: /^Searching the web for “pytest fixtures” step 1/,
  });
  await expect(status).toBeVisible();
  await page.request.post(`${mock}/__mock/release-tools`);
  await expect(said(page, "Done.")).toBeVisible();
  await runEnded(page);
});

test("a sub-agent's web calls are worded like the agent's own, at work and afterwards", async ({
  page,
  mock,
}) => {
  await page.request.post(`${mock}/__mock/hold-tools`);
  const task = `${tool("web_search", { query: "pytest fixtures" })}\n!say Found them.`;
  await startWith(page, `${tool("delegate", { task })}\n!say All done.`, "Web", "Sub-agents");

  const log = thread(page);
  await expect(
    log.getByRole("button", {
      name: /^Sub-agent: searching the web for “pytest fixtures” step 1/,
    }),
  ).toBeVisible();
  await page.request.post(`${mock}/__mock/release-tools`);
  await expect(said(page, "All done.")).toBeVisible();
  await runEnded(page);

  await log.getByRole("button", { name: /^Delegated a task/ }).click();
  await log.getByRole("button", { name: /^Delegated “!tool web_search/ }).click();
  await log.getByRole("button", { name: /^Searched the web for “pytest fixtures” \d/ }).click();
  await expect(log.getByText(/1\. How to use fixtures/)).toBeVisible();
});

test("a note is saved and deleted only with approval where permissions ask, in its own words", async ({
  page,
}) => {
  await page.getByRole("button", { name: "Permissions: Auto" }).click();
  await page.getByRole("menuitemradio", { name: /^Ask first/ }).click();
  await startWith(page, tool("remember", { text: "Use tabs." }), "Memory");

  const save = page.getByRole("region", { name: "Allow saving this note?" });
  await expect(save).toContainText("Use tabs.");
  await expect(save).toContainText("so every change to the notes waits for you.");
  await expect(
    save.getByRole("button", { name: "Always allow saving notes in this session" }),
  ).toBeVisible();
  await save.getByRole("button", { name: "Allow", exact: true }).click();
  await expect(said(page, "Done.")).toBeVisible();
  await runEnded(page);

  // The session was shown the mock's notes, so it can name one to forget, and the card says it.
  await send(page, tool("forget", { id: "note_000002" }));
  const forget = page.getByRole("region", { name: "Allow deleting this note?" });
  await expect(forget).toContainText(BRITISH);
  await forget.getByRole("button", { name: "Allow", exact: true }).click();
  await expect(
    thread(page).getByRole("button", { name: /^Forgot the note “Answer in British English\.”/ }),
  ).toBeVisible();
  await runEnded(page);
});
