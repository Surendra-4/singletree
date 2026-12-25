// The session rail: search, rename, delete, older sessions, and the settings kept in the browser.

import { expect, test } from "@playwright/test";
import { heading, MOCK, openApp, openSession, rail, sessionRow, thread } from "./util";

const LAYOUT = "Summarise the repo layout";
const DATES = "Fix the failing date parser test";

test.beforeEach(async ({ page, request }) => {
  await openApp(page, request);
});

test("search narrows the list to the titles that contain the words, and says when none does", async ({
  page,
}) => {
  const search = rail(page).getByRole("searchbox", { name: "Search sessions by title" });
  await search.fill("JSON");
  await expect(sessionRow(page, "Add a --json flag to the CLI")).toBeVisible();
  await expect(sessionRow(page, DATES)).toHaveCount(0);
  await expect(sessionRow(page, LAYOUT)).toHaveCount(0);

  await search.fill("zebra");
  await expect(rail(page).getByText("No session title contains “zebra”.")).toBeVisible();
  await expect(rail(page).getByRole("listitem")).toHaveCount(0);
  await rail(page).getByRole("button", { name: "Clear the search" }).click();
  await expect(search).toHaveValue("");
  await expect(sessionRow(page, DATES)).toBeVisible();

  // Escape clears the search too.
  await search.fill("auth");
  await expect(sessionRow(page, DATES)).toHaveCount(0);
  await search.press("Escape");
  await expect(search).toHaveValue("");
  await expect(sessionRow(page, DATES)).toBeVisible();
});

test("a session is renamed from its menu in the rail, and Escape leaves the title alone", async ({
  page,
}) => {
  await openSession(page, LAYOUT);
  await rail(page)
    .getByRole("button", { name: `Actions for ${LAYOUT}` })
    .click();
  await page.getByRole("menuitem", { name: "Rename" }).click();
  const title = rail(page).getByRole("textbox", { name: "Session title" });
  await expect(title).toHaveValue(LAYOUT);
  await expect(title).toBeFocused();
  await title.fill("Repo tour");
  await title.press("Enter");

  await expect(title).toHaveCount(0);
  await expect(sessionRow(page, "Repo tour")).toBeVisible();
  await expect(sessionRow(page, LAYOUT)).toHaveCount(0);
  await expect(heading(page, "Repo tour")).toBeVisible();
  await expect(page).toHaveTitle("Repo tour · Singletree");
  // The server has the new title.
  await page.reload();
  await expect(sessionRow(page, "Repo tour")).toBeVisible();

  await rail(page).getByRole("button", { name: "Actions for Repo tour" }).click();
  await page.getByRole("menuitem", { name: "Rename" }).click();
  await title.fill("Not this");
  await title.press("Escape");
  await expect(title).toHaveCount(0);
  await expect(sessionRow(page, "Repo tour")).toBeVisible();
});

test("the open session is renamed from its title in the top bar and from its menu", async ({
  page,
}) => {
  await openSession(page, LAYOUT);
  await heading(page, LAYOUT).getByRole("button").click();
  const title = page.getByRole("main").getByRole("textbox", { name: "Session title" });
  await title.fill("Layout notes");
  await title.press("Enter");
  await expect(heading(page, "Layout notes")).toBeVisible();
  await expect(sessionRow(page, "Layout notes")).toBeVisible();

  await page.getByRole("button", { name: "Session menu" }).click();
  await page.getByRole("menuitem", { name: "Rename" }).click();
  await title.fill("Layout notes, again");
  // Leaving the field keeps the new title.
  await thread(page).click();
  await expect(heading(page, "Layout notes, again")).toBeVisible();
  await expect(sessionRow(page, "Layout notes, again")).toBeVisible();
});

test("deleting asks first: Keep keeps the session, Delete removes it", async ({ page }) => {
  await rail(page)
    .getByRole("button", { name: `Actions for ${LAYOUT}` })
    .click();
  await page.getByRole("menuitem", { name: "Delete" }).click();
  const dialog = page.getByRole("dialog", { name: "Delete this session?" });
  await expect(dialog).toContainText(
    `“${LAYOUT}” is removed with its log and its sandbox. This cannot be undone.`,
  );
  await expect(dialog.getByRole("button", { name: "Keep" })).toBeFocused();
  await dialog.getByRole("button", { name: "Keep" }).click();
  await expect(dialog).toBeHidden();
  await expect(sessionRow(page, LAYOUT)).toBeVisible();

  await rail(page)
    .getByRole("button", { name: `Actions for ${LAYOUT}` })
    .click();
  await page.getByRole("menuitem", { name: "Delete" }).click();
  await dialog.getByRole("button", { name: "Delete", exact: true }).click();
  await expect(dialog).toBeHidden();
  await expect(sessionRow(page, LAYOUT)).toHaveCount(0);
  await page.reload();
  await expect(sessionRow(page, DATES)).toBeVisible();
  await expect(sessionRow(page, LAYOUT)).toHaveCount(0);
});

test("deleting the open session from its menu goes to the new-session screen", async ({ page }) => {
  await openSession(page, LAYOUT);
  await page.getByRole("button", { name: "Session menu" }).click();
  await page.getByRole("menuitem", { name: "Delete" }).click();
  await page
    .getByRole("dialog", { name: "Delete this session?" })
    .getByRole("button", { name: "Delete", exact: true })
    .click();
  await expect(heading(page, "New session")).toBeVisible();
  await expect(page).toHaveURL(/#\/new$/);
  await expect(sessionRow(page, LAYOUT)).toHaveCount(0);
});

test("older sessions are loaded on request when the list is longer than a page", async ({
  page,
  request,
}) => {
  for (let n = 1; n <= 104; n += 1) {
    await request.post(`${MOCK}/v1/sessions`, { data: { title: `Batch session ${n}` } });
  }
  await page.reload();
  await expect(sessionRow(page, "Batch session 104")).toBeVisible();
  await expect(sessionRow(page, "Review the auth module")).toHaveCount(0);

  const more = rail(page).getByRole("button", { name: "Load older sessions" });
  await more.scrollIntoViewIfNeeded();
  await more.click();
  await expect(sessionRow(page, "Review the auth module")).toBeVisible();
  await expect(more).toHaveCount(0);
  await expect(rail(page).getByRole("listitem")).toHaveCount(109);
});

test("the theme is switched in the settings and survives a reload", async ({ page }) => {
  const html = page.locator("html");
  const paper = () => page.evaluate(() => getComputedStyle(document.body).backgroundColor);
  await rail(page).getByRole("button", { name: "Settings" }).click();
  const settings = page.getByRole("dialog", { name: "Settings" });
  await expect(settings.getByRole("radio", { name: "System" })).toBeChecked();

  await settings.getByRole("radio", { name: "Dark" }).check();
  await expect(html).toHaveAttribute("data-theme", "dark");
  const dark = await paper();
  await settings.getByRole("radio", { name: "Light" }).check();
  await expect(html).toHaveAttribute("data-theme", "light");
  expect(await paper()).not.toBe(dark);
  await settings.getByRole("radio", { name: "Dark" }).check();

  await page.reload();
  await expect(html).toHaveAttribute("data-theme", "dark");
  expect(await paper()).toBe(dark);
  await rail(page).getByRole("button", { name: "Settings" }).click();
  await expect(settings.getByRole("radio", { name: "Dark" })).toBeChecked();

  // System follows the browser again.
  await settings.getByRole("radio", { name: "System" }).check();
  await expect(html).not.toHaveAttribute("data-theme");
  await page.emulateMedia({ colorScheme: "dark" });
  expect(await paper()).toBe(dark);
});

test("the sidebar hides and comes back, and stays hidden over a reload", async ({ page }) => {
  await rail(page).getByRole("button", { name: "Hide the sidebar" }).click();
  await expect(rail(page)).toHaveCount(0);
  const show = page.getByRole("button", { name: "Show the sidebar" });
  await expect(show).toBeVisible();

  await page.reload();
  await expect(heading(page, "New session")).toBeVisible();
  await expect(rail(page)).toHaveCount(0);
  await show.click();
  await expect(sessionRow(page, DATES)).toBeVisible();
  await expect(show).toHaveCount(0);
});

test("the row of the open session is marked as the current page", async ({ page }) => {
  await openSession(page, LAYOUT);
  await expect(sessionRow(page, LAYOUT)).toHaveAttribute("aria-current", "page");
  await expect(sessionRow(page, DATES)).not.toHaveAttribute("aria-current");
  await rail(page).getByRole("button", { name: "New session" }).click();
  await expect(heading(page, "New session")).toBeVisible();
  await expect(sessionRow(page, LAYOUT)).not.toHaveAttribute("aria-current");
});
