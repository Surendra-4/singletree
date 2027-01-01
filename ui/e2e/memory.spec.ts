// The Memory page: the notes that sessions keep across sessions, and what a person does with them.

import type { Page } from "@playwright/test";
import { commandBar, expect, heading, messageBox, openApp, option, rail, test } from "./util";

const DATES = "Fix the failing date parser test";
// The mock's notes, newest first. The first was saved by DATES, the last by a deleted session.
const RUN = "Run the tests with python -m pytest -q from the project root.";
const BRITISH = "Answer in British English.";
const CLI = "The CLI keeps its options in src/cli.py.";

const memoryRow = (page: Page) => rail(page).getByRole("button", { name: "Memory", exact: true });
const notes = (page: Page) => page.getByRole("list", { name: "Notes" }).getByRole("listitem");
const note = (page: Page, text: string) => notes(page).filter({ hasText: text });
const newNote = (page: Page) => page.getByRole("textbox", { name: "New note" });
const add = (page: Page) => page.getByRole("button", { name: "Add", exact: true });
const said = (page: Page) => page.getByRole("main").getByRole("status");
const problem = (page: Page) => page.getByRole("main").getByRole("alert");
const bin = (page: Page, firstWords: string) =>
  page.getByRole("button", { name: `Delete the note “${firstWords}`, exact: false });

async function openMemory(page: Page) {
  await memoryRow(page).click();
  await expect(heading(page, "Memory")).toBeVisible();
}

test.beforeEach(async ({ page, mock }) => {
  await openApp(page, mock);
});

test("the notes are one press away, newest first, each with who wrote it, when and where @core", async ({
  page,
}) => {
  await openMemory(page);
  await expect(page).toHaveURL(/#\/memory$/);
  await expect(page).toHaveTitle("Memory · Singletree");
  await expect(memoryRow(page)).toHaveAttribute("aria-current", "page");
  await expect(notes(page)).toContainText([RUN, BRITISH, CLI]);
  await expect(notes(page)).toHaveCount(3);
  await expect(note(page, RUN)).toContainText(`Saved by the agent · 2 h ago · from ${DATES}`);
  await expect(note(page, BRITISH)).toContainText("Added by you · 1 day ago");
  await expect(note(page, BRITISH).getByRole("link")).toHaveCount(0);
  await expect(note(page, CLI)).toContainText("Saved by the agent · 3 days ago");
  await expect(note(page, CLI)).toContainText("from a deleted session");
  await expect(note(page, CLI).getByRole("link")).toHaveCount(0);

  await note(page, RUN).getByRole("link", { name: DATES }).click();
  await expect(heading(page, DATES)).toBeVisible();
  await expect(memoryRow(page)).not.toHaveAttribute("aria-current");

  // The command bar has it too.
  await page.keyboard.press("Control+k");
  await option(page, "Memory").click();
  await expect(commandBar(page)).toBeHidden();
  await expect(heading(page, "Memory")).toBeVisible();
});

test("a note is added once, and one that is too long or one too many is refused in words", async ({
  page,
  mock,
}) => {
  await openMemory(page);
  await expect(notes(page)).toHaveCount(3);
  await expect(add(page)).toBeDisabled();
  await newNote(page).fill("  Use   tabs. ");
  await newNote(page).press("Enter");
  await expect(said(page)).toHaveText("Note added.");
  await expect(newNote(page)).toHaveValue("");
  await expect(newNote(page)).toBeFocused();
  await expect(notes(page).first()).toContainText("Use tabs.");
  await expect(notes(page).first()).toContainText("Added by you · just now");
  await expect(notes(page)).toHaveCount(4);

  await newNote(page).fill("Use tabs.");
  await add(page).click();
  await expect(said(page)).toHaveText("That note is already kept.");
  await expect(notes(page)).toHaveCount(4);

  // A note that is too long is said to be while it is written, and is not sent.
  const tooLong = page.getByText("The note has 401 characters; the limit is 400.");
  await newNote(page).fill("x".repeat(401));
  await expect(tooLong).toBeVisible();
  await expect(add(page)).toBeDisabled();
  await newNote(page).press("Enter");
  await expect(newNote(page)).toHaveValue("x".repeat(401));
  // Spaces that the server would drop do not count.
  await newNote(page).fill(`  ${"x".repeat(400)}  `);
  await expect(tooLong).toHaveCount(0);
  await expect(add(page)).toBeEnabled();
  await expect(notes(page)).toHaveCount(4);

  await page.request.post(`${mock}/__mock/notes`, { data: { limit: 4 } });
  await newNote(page).fill("One more.");
  await add(page).click();
  await expect(problem(page)).toHaveText(
    "The server keeps as many notes for you as it allows. Delete one, then add this one again.",
  );
  await expect(notes(page)).toHaveCount(4);
});

test("a server that gives no note length warns of none, and its refusal is said in words", async ({
  page,
}) => {
  await page.route("**/v1/meta", async (route) => {
    const response = await route.fetch();
    const meta = (await response.json()) as { limits: Record<string, number> };
    delete meta.limits.max_note_chars;
    await route.fulfill({ response, json: meta });
  });
  await page.reload();
  await openMemory(page);
  await newNote(page).fill("x".repeat(401));
  await add(page).click();
  await expect(problem(page)).toHaveText("The note has 401 characters; the limit is 400.");
  // What was written stays, to be shortened.
  await expect(newNote(page)).toHaveValue("x".repeat(401));
});

test("one note is deleted at once, and the words say where its copies stay @core", async ({
  page,
  mock,
}) => {
  await openMemory(page);
  await bin(page, BRITISH).click();
  await expect(said(page)).toHaveText(
    "Note deleted. Its copies in the logs of old sessions stay until those sessions are deleted.",
  );
  await expect(notes(page)).toHaveCount(2);
  // The focus goes on to the note that moved into its place.
  await expect(bin(page, "The CLI keeps")).toBeFocused();

  // One that was deleted somewhere else meanwhile just goes.
  await page.request.delete(`${mock}/v1/memories/note_000001`);
  await bin(page, "The CLI keeps").click();
  await expect(said(page)).toHaveText("That note was already deleted.");
  await expect(notes(page)).toHaveCount(1);
});

test("all notes are deleted after a question that says their copies stay in old sessions", async ({
  page,
}) => {
  await openMemory(page);
  await page.getByRole("button", { name: "Delete all" }).click();
  const question = page.getByRole("dialog", { name: "Delete all notes?" });
  await expect(question).toContainText(
    "Copies stay in the logs of the sessions that were shown a note or saved one, until those sessions are deleted.",
  );
  await expect(question.getByRole("button", { name: "Keep" })).toBeFocused();
  await question.getByRole("button", { name: "Keep" }).click();
  await expect(notes(page)).toHaveCount(3);

  await page.getByRole("button", { name: "Delete all" }).click();
  await question.getByRole("button", { name: "Delete all notes" }).click();
  await expect(
    page.getByText("No notes yet. A session with memory on saves them, and you can add your own."),
  ).toBeVisible();
  await expect(said(page)).toContainText("All notes deleted.");
  await expect(newNote(page)).toBeFocused();
  await expect(page.getByRole("button", { name: "Delete all" })).toHaveCount(0);
});

test("a long list is read a page at a time", async ({ page, mock }) => {
  await page.request.post(`${mock}/__mock/notes`, { data: { count: 80 } });
  await openMemory(page);
  await expect(notes(page)).toHaveCount(50);
  await expect(notes(page).first()).toContainText("Numbered note 80.");
  await page.getByRole("button", { name: "Load older notes" }).click();
  await expect(notes(page)).toHaveCount(83);
  await expect(notes(page).last()).toContainText(CLI);
  await expect(page.getByRole("button", { name: "Load older notes" })).toHaveCount(0);
});

test("with memory off, the way to old notes stays: they can be deleted and none added", async ({
  page,
  mock,
}) => {
  await page.request.post(`${mock}/__mock/offers`, { data: { memory: false } });
  await page.reload();
  await openMemory(page);
  await expect(
    page.getByText(/^Memory is off on this server: sessions read no notes/),
  ).toBeVisible();
  await expect(newNote(page)).toHaveCount(0);
  await expect(notes(page)).toHaveCount(3);

  await page.getByRole("button", { name: "Delete all" }).click();
  await page.getByRole("button", { name: "Delete all notes" }).click();
  await expect(page.getByText("No notes are kept.")).toBeVisible();
  // There is nothing left to come here for.
  await expect(memoryRow(page)).toHaveCount(0);
});

test("with memory off and no notes, nothing leads to an empty page", async ({ page, mock }) => {
  await page.request.delete(`${mock}/v1/memories`);
  await page.request.post(`${mock}/__mock/offers`, { data: { memory: false } });
  const asked = page.waitForResponse(/\/v1\/memories\?limit=1$/);
  await page.reload();
  await asked;
  await expect(memoryRow(page)).toHaveCount(0);
  await messageBox(page).blur();
  await page.keyboard.press("Control+k");
  await expect(option(page, "Connection")).toBeVisible();
  await expect(option(page, "Memory")).toHaveCount(0);
});

test("notes that cannot be read are said to be, and can be asked for again", async ({ page }) => {
  let away = true;
  await page.route(/\/v1\/memories\?limit=50/, (route) =>
    away
      ? route.fulfill({
          status: 500,
          json: { error: { kind: "internal", message: "the store is away" } },
        })
      : route.continue(),
  );
  await openMemory(page);
  await expect(problem(page)).toContainText("The notes could not be read. The store is away.");
  away = false;
  await problem(page).getByRole("button", { name: "Try again" }).click();
  await expect(notes(page)).toHaveCount(3);
});
