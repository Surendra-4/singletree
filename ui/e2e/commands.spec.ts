// The command bar: opening and leaving it from the keyboard, going through its list, the actions it
// has for the open session as it stands, the general ones, finding a session, and the same on a
// phone.

import type { Page } from "@playwright/test";
import {
  ATTEMPTS,
  attempts,
  commandBar,
  commandField,
  expect,
  expectNoSidewaysScroll,
  filesPanel,
  forksButton,
  forkTree,
  heading,
  messageBox,
  openApp,
  openAttempt,
  openSession,
  option,
  rail,
  runEnded,
  said,
  startSession,
  test,
  thread,
  tool,
} from "./util";

const LAYOUT = "Summarise the repo layout";

test.beforeEach(async ({ page, mock }) => {
  await openApp(page, mock);
});

const options = (page: Page) => commandBar(page).getByRole("option");

/** Open the bar, type `words` and do what is marked. */
async function command(page: Page, words: string) {
  await page.keyboard.press("Control+k");
  await commandField(page).fill(words);
  await page.keyboard.press("Enter");
  await expect(commandBar(page)).toHaveCount(0);
}

/** The option that Enter would do. The field names it, since the focus stays there. */
async function expectMarked(page: Page, name: string | RegExp) {
  const marked = option(page, name);
  await expect(marked).toHaveAttribute("aria-selected", "true");
  await expect(commandField(page)).toHaveAttribute(
    "aria-activedescendant",
    (await marked.getAttribute("id")) ?? "",
  );
}

test("Ctrl-K opens it over a message being written; Escape leaves the message as it was", async ({
  page,
}) => {
  await openSession(page, LAYOUT);
  await messageBox(page).fill("half a message");
  await page.keyboard.press("Control+k");
  await expect(commandField(page)).toBeFocused();
  // The keys that act on the page are letters here.
  await page.keyboard.type("n/?[");
  await expect(commandField(page)).toHaveValue("n/?[");
  await expect(page.getByRole("dialog")).toHaveCount(1);
  await expect(page.getByRole("region", { name: "Rewind" })).toHaveCount(0);
  await expect(heading(page, LAYOUT)).toBeVisible();

  await page.keyboard.press("Escape");
  await expect(commandBar(page)).toHaveCount(0);
  await expect(messageBox(page)).toBeFocused();
  await expect(messageBox(page)).toHaveValue("half a message");

  // The same keys close it.
  await page.keyboard.press("Control+k");
  await expect(commandBar(page)).toBeVisible();
  await page.keyboard.press("Control+k");
  await expect(commandBar(page)).toHaveCount(0);
});

test("it opens again right after it has closed", async ({ page }) => {
  for (let times = 0; times < 10; times += 1) {
    await page.keyboard.press("Control+k");
    await expect(commandField(page)).toBeFocused();
    await page.keyboard.press("Escape");
    await expect(commandField(page)).toHaveCount(0);
  }
});

test("the arrow keys go through its groups while the focus stays in the field @core", async ({
  page,
}) => {
  await openSession(page, LAYOUT);
  await expect(thread(page).getByRole("button", { name: "Copy answer" })).toBeVisible();
  await page.keyboard.press("Control+k");
  await expect(options(page)).toHaveText([
    "Rewind to before the last message",
    "Show the files",
    "Try the last message again",
    "Fork this session",
    "Rename this session",
    "Delete this session",
    /^New session/,
    "Memory",
    /^Use the (dark|light) theme$/,
    /^Keyboard shortcuts/,
    "Connection",
  ]);
  for (const name of ["This session", "General"]) {
    await expect(commandBar(page).getByRole("group", { name, exact: true })).toBeVisible();
  }
  // Enter by reflex starts nothing: what is marked first only changes the view.
  await expectMarked(page, "Rewind to before the last message");
  await page.keyboard.press("ArrowUp");
  await expectMarked(page, "Rewind to before the last message");
  await page.keyboard.press("ArrowDown");
  await page.keyboard.press("ArrowDown");
  await expectMarked(page, "Try the last message again");
  await commandBar(page).getByText("General").click();
  await expect(commandField(page)).toBeFocused();
  // Typing starts from the first match again.
  await page.keyboard.type("the");
  await expectMarked(page, "Rewind to before the last message");
  await page.keyboard.type("me");
  await expectMarked(page, /^Use the (dark|light) theme$/);
});

test("Search and its key start from the latest sessions, without the one that is open", async ({
  page,
}) => {
  await openSession(page, LAYOUT);
  const first = commandBar(page).getByRole("group").first();
  const latest = first.getByRole("option");
  await rail(page).getByRole("button", { name: "Search" }).click();
  await expect(first).toHaveAccessibleName("Sessions");
  await expect(latest).toHaveCount(4);
  await expect(latest.filter({ hasText: LAYOUT })).toHaveCount(0);
  await expect(latest.first()).toHaveAttribute("aria-selected", "true");
  await page.keyboard.press("Escape");
  await page.keyboard.press("/");
  await expect(first).toHaveAccessibleName("Sessions");
  await page.keyboard.type("layout");
  await expectMarked(page, LAYOUT);
});

test("a session is found by its title and opened @core @desk", async ({ page }) => {
  await page.keyboard.press("Control+k");
  // With no session open it starts from the latest ones.
  await expect(commandBar(page).getByRole("group", { name: "This session" })).toHaveCount(0);
  const latest = commandBar(page).getByRole("group", { name: "Sessions" }).getByRole("option");
  await expect(latest).toHaveCount(5);
  await expect(latest.last()).toHaveText(/^Review the auth module\d+ days ago$/);
  await page.keyboard.type("json");
  // It says what the session is doing, as the list in the sidebar does.
  await expectMarked(page, "Waiting for you Add a --json flag to the CLI");
  await page.keyboard.press("Enter");
  await expect(commandBar(page)).toHaveCount(0);
  await expect(heading(page, "Add a --json flag to the CLI")).toBeVisible();
  await expect(messageBox(page)).toBeFocused();
});

test("the last message is tried again, and the view rewound to its run and back", async ({
  page,
  mock,
}) => {
  await openAttempt(page, mock, "second");
  await expect(attempts(page)).toContainText("Attempt 2 of 3");
  await command(page, "rewind");
  const rewind = page.getByRole("region", { name: "Rewind" });
  await expect(rewind).toContainText("Rewound to the end of the second run");
  // It is there already, and there is a way back.
  await page.keyboard.press("Control+k");
  await expect(option(page, "Rewind to before the last message")).toHaveCount(0);
  await expect(option(page, "Fork from this point")).toBeVisible();
  await expect(option(page, "Fork this session")).toHaveCount(0);
  await expectMarked(page, /^Go back to now/);
  await expect(option(page, /^Go back to now/)).toHaveAttribute("aria-keyshortcuts", "Escape");
  await page.keyboard.press("Enter");
  await expect(rewind).toHaveCount(0);

  await command(page, "try again");
  await expect(attempts(page)).toContainText("Attempt 4 of 4");
  await expect(page).not.toHaveURL(ATTEMPTS.second);
});

test("a run is stopped from it, and only then offered to be tried again", async ({ page }) => {
  await startSession(page, tool("run", { command: "sleep 600" }));
  await expect(thread(page).getByRole("button", { name: /^Running sleep 600/ })).toBeVisible();
  await page.keyboard.press("Control+k");
  await expectMarked(page, "Rewind to before the last message");
  await expect(option(page, "Try the last message again")).toHaveCount(0);
  await expect(option(page, "Fork this session")).toHaveCount(0);
  await page.keyboard.type("stop");
  await expectMarked(page, /^Stop the run/);
  await page.keyboard.press("Enter");
  await expect(thread(page).getByText("The run was stopped.")).toBeVisible();
  await runEnded(page);
  await page.keyboard.press("Control+k");
  await expect(option(page, /^Stop the run/)).toHaveCount(0);
  await expect(option(page, "Try the last message again")).toBeVisible();
});

test("the files, the title, a fork and the deletion of the open session", async ({ page }) => {
  await openSession(page, LAYOUT);
  await expect(thread(page).getByRole("button", { name: "Copy answer" })).toBeVisible();
  await command(page, "show files");
  await expect(filesPanel(page)).toBeVisible();
  await command(page, "hide files");
  await expect(filesPanel(page)).toHaveCount(0);

  await command(page, "rename");
  const title = page.getByRole("main").getByRole("textbox", { name: "Session title" });
  await expect(title).toBeFocused();
  await page.keyboard.type("Repo tour");
  await page.keyboard.press("Enter");
  await expect(heading(page, "Repo tour")).toBeVisible();

  const parent = page.url();
  await command(page, "fork");
  await expect(page).not.toHaveURL(parent);
  await expect(thread(page).getByText(/^Forked from Repo tour/)).toBeVisible();

  await command(page, "delete");
  const dialog = page.getByRole("dialog", { name: "Delete both sessions?" });
  await expect(dialog.getByRole("button", { name: "Keep" })).toBeFocused();
  // It asks for an answer first: the command bar does not open over it.
  await page.keyboard.press("Control+k");
  await expect(commandBar(page)).toHaveCount(0);
  await dialog.getByRole("button", { name: "Delete 2 sessions" }).click();
  await expect(heading(page, "New session")).toBeVisible();
});

test("the general actions: the theme, the shortcuts, the connection and a new session", async ({
  page,
}) => {
  await openSession(page, LAYOUT);
  await page.emulateMedia({ colorScheme: "light" });
  await command(page, "dark");
  await expect(page.locator("html")).toHaveAttribute("data-theme", "dark");
  await command(page, "light");
  await expect(page.locator("html")).toHaveAttribute("data-theme", "light");

  await command(page, "shortcuts");
  const shortcuts = page.getByRole("dialog", { name: "Keyboard shortcuts" });
  await expect(shortcuts).toContainText("Open the command bar");
  await page.keyboard.press("Escape");
  await expect(shortcuts).toBeHidden();

  await command(page, "conn");
  const connection = page.getByRole("dialog", { name: "Connection" });
  await expect(connection).toBeVisible();
  await page.keyboard.press("Escape");
  await expect(connection).toBeHidden();

  await command(page, "new");
  await expect(heading(page, "New session")).toBeVisible();
  await expect(messageBox(page)).toBeFocused();
  await page.keyboard.type("!say from the bar");
  await page.keyboard.press("Enter");
  await expect(said(page, "from the bar")).toBeVisible();
});

test.describe("where things may move", () => {
  test.use({ contextOptions: { reducedMotion: "no-preference" } });

  test("it fades out, and so does a popover, without keeping the keys or the focus", async ({
    page,
    mock,
  }) => {
    await openAttempt(page, mock, "second");
    await page.keyboard.press("Control+k");
    await expect(commandField(page)).toBeFocused();
    await page.keyboard.press("Escape");
    await expect(messageBox(page)).toBeFocused();
    await expect(commandBar(page)).toHaveCount(0);

    await forksButton(page).click();
    await expect(forkTree(page)).toBeVisible();
    await page.keyboard.press("Escape");
    await expect(forksButton(page)).toBeFocused();
    await expect(forkTree(page)).toHaveCount(0);

    // What it runs takes the focus from there, though it is still fading.
    await command(page, "rename");
    await expect(page.getByRole("textbox", { name: "Session title" })).toBeFocused();
    await page.keyboard.press("Escape");
    await command(page, "json");
    await expect(heading(page, "Add a --json flag to the CLI")).toBeVisible();
    await expect(messageBox(page)).toBeFocused();
  });
});

test.describe("on a phone", () => {
  test.use({ viewport: { width: 390, height: 844 }, hasTouch: true, isMobile: true });

  test("Search in the drawer opens it in the drawer's place", async ({ page, request, mock }) => {
    await request.post(`${mock}/__mock/reset`);
    await page.goto("/#/new");
    await page.getByRole("button", { name: "Open the sidebar" }).tap();
    await rail(page).getByRole("button", { name: "Search" }).tap();
    await expect(commandBar(page)).toBeInViewport();
    await expect(rail(page)).not.toBeInViewport();
    await expectNoSidewaysScroll(page);
    await commandField(page).fill("layout");
    await option(page, LAYOUT).tap();
    await expect(commandBar(page)).toHaveCount(0);
    await expect(heading(page, LAYOUT)).toBeVisible();
  });
});
