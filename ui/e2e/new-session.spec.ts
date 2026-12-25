// The new-session screen: the task, and what a session is created with.

import { expect, test } from "@playwright/test";
import { heading, messageBox, openApp, runEnded, sendButton, sessionRow, thread } from "./util";

test.beforeEach(async ({ page, request }) => {
  await openApp(page, request);
});

test("a session is created with the permissions, model, settings and check chosen on the screen", async ({
  page,
}) => {
  await page.getByRole("button", { name: "Permissions: Auto" }).click();
  await page.getByRole("menuitemradio", { name: /^Ask first/ }).click();
  await expect(page.getByRole("button", { name: "Permissions: Ask first" })).toBeVisible();

  await page.getByRole("button", { name: "Model: default" }).click();
  await expect(page.getByRole("menuitemradio", { name: /^default / })).toBeChecked();
  await page.getByRole("menuitemradio", { name: /^fast .*8,192 token context/ }).click();
  await expect(page.getByRole("button", { name: "Model: fast" })).toBeVisible();

  await page.getByRole("button", { name: "Session settings" }).click();
  const settings = page.getByRole("dialog", { name: "Session settings" });
  await settings.getByRole("textbox", { name: "Title" }).fill("Tidy the notes");
  await settings.getByRole("switch", { name: /^Workspace brief/ }).uncheck();
  await settings.getByRole("combobox", { name: /^Grounding/ }).selectOption("Validate");
  await settings.getByRole("spinbutton", { name: /^Steps/ }).fill("12");
  // A setting put back to the server's default is not a change any more.
  await settings.getByRole("switch", { name: /^Stall guard/ }).uncheck();
  await settings.getByRole("switch", { name: /^Stall guard/ }).check();
  await page.keyboard.press("Escape");
  await expect(settings).toBeHidden();
  await expect(page.getByRole("button", { name: "Session settings, 4 changed" })).toBeVisible();

  await page.getByRole("button", { name: "Add a completion check" }).click();
  const checks = page.getByRole("dialog", { name: "Completion checks" });
  await checks.getByRole("textbox", { name: "Check 1 name" }).fill("tests");
  await checks.getByRole("textbox", { name: "Check 1 command" }).fill("python -m pytest -q");
  await checks.getByRole("button", { name: "Add a check" }).click();
  await checks.getByRole("textbox", { name: "Check 2 command" }).fill("ruff check");
  await checks.getByRole("button", { name: "Remove check 2" }).click();
  await checks.getByRole("button", { name: "Done" }).click();
  await expect(page.getByRole("button", { name: "1 check" })).toBeVisible();

  const created = page.waitForRequest(
    (request) => request.method() === "POST" && request.url().endsWith("/v1/sessions"),
  );
  const posted = page.waitForRequest((request) => request.url().endsWith("/messages"));
  await messageBox(page).fill("Tell me about this project");
  await sendButton(page).click();

  // Only what was changed is sent: the server fills in the rest.
  expect((await created).postDataJSON()).toEqual({
    title: "Tidy the notes",
    config: {
      model: "fast",
      permission_mode: "ask",
      features: { env_brief: false, grounding: "validate" },
      budgets: { max_steps: 12 },
    },
  });
  expect((await posted).postDataJSON()).toMatchObject({
    text: "Tell me about this project",
    delivery: "after_turn",
    checks: [{ name: "tests", command: "python -m pytest -q" }],
  });

  // The session opens under its title and keeps what it was created with.
  await expect(heading(page, "Tidy the notes")).toBeVisible();
  await expect(sessionRow(page, "Tidy the notes")).toHaveAttribute("aria-current", "page");
  await expect(thread(page).getByRole("heading", { name: "What I found" })).toBeVisible();
  await expect(thread(page).getByText("Check passed")).toBeVisible();
  await runEnded(page);
  await expect(page.getByRole("button", { name: "1 check" })).toBeVisible();

  await page.getByRole("button", { name: "Permissions: Ask first" }).click();
  await expect(page.getByRole("dialog", { name: "Permissions" })).toContainText(
    "A session keeps the permissions it started with.",
  );
  await page.keyboard.press("Escape");
  await page.getByRole("button", { name: "Model: fast" }).click();
  await expect(page.getByRole("dialog", { name: "Model" })).toContainText(
    "A session keeps the model it started with.",
  );
});

test("the first line of the task becomes the title, and Shift+Enter makes a new line", async ({
  page,
}) => {
  await messageBox(page).fill("!say one");
  await messageBox(page).press("Shift+Enter");
  await expect(heading(page, "New session")).toBeVisible();
  await messageBox(page).pressSequentially("and a second line");
  await expect(messageBox(page)).toHaveValue("!say one\nand a second line");
  await messageBox(page).press("Enter");

  await expect(heading(page, "!say one")).toBeVisible();
  await expect(page).toHaveTitle("!say one · Singletree");
  await expect(thread(page).getByText("and a second line")).toBeVisible();
  await expect(thread(page).getByText("one", { exact: true })).toBeVisible();
  // The composer of the session is empty and ready for the next message.
  await expect(messageBox(page)).toHaveValue("");
  await expect(messageBox(page)).toBeFocused();
});

test("a task longer than the server takes cannot be sent, and the count says by how much", async ({
  page,
}) => {
  await messageBox(page).fill("x".repeat(64_001));
  await expect(page.getByRole("main").getByRole("status")).toHaveText("64,001 / 64,000");
  await expect(sendButton(page)).toBeDisabled();
  await messageBox(page).press("Backspace");
  await expect(page.getByRole("main").getByRole("status")).toHaveText("64,000 / 64,000");
  await expect(sendButton(page)).toBeEnabled();
});
