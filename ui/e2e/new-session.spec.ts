// The new-session screen: the task, and what a session is created with.

import type { Page } from "@playwright/test";
import {
  expect,
  heading,
  messageBox,
  openApp,
  runEnded,
  sendButton,
  sessionRow,
  test,
  thread,
} from "./util";

test.beforeEach(async ({ page, mock }) => {
  await openApp(page, mock);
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
  await expect(thread(page).getByText("Verified by python -m pytest -q")).toBeVisible();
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

const checksPanel = (page: Page) => page.getByRole("dialog", { name: "Completion checks" });

/** Open the completion checks and fill in `count` of them. */
async function addChecks(page: Page, count: number) {
  await page.getByRole("button", { name: "Add a completion check" }).click();
  const panel = checksPanel(page);
  for (let n = 1; n <= count; n += 1) {
    if (n > 1) await panel.getByRole("button", { name: "Add a check" }).click();
    await panel.getByRole("textbox", { name: `Check ${n} command` }).fill(`make test-${n}`);
  }
}

test("completion checks can be added up to the server's limit, and the panel says what it is", async ({
  page,
}) => {
  const panel = checksPanel(page);
  const add = panel.getByRole("button", { name: "Add a check" });
  const limit = panel.getByRole("status");
  await addChecks(page, 7);
  await expect(add).toBeEnabled();
  await expect(limit).toHaveCount(0);

  await add.click();
  await expect(limit).toHaveText("A message can bring at most 8 completion checks.");
  await expect(limit).toBeInViewport({ ratio: 0.9 });
  await expect(add).toBeDisabled();
  // The button keeps the focus, but a press adds nothing any more.
  await expect(add).toBeFocused();
  await page.keyboard.press("Enter");
  await expect(panel.getByRole("listitem")).toHaveCount(8);

  await panel.getByRole("button", { name: "Remove check 8" }).click();
  await expect(limit).toHaveCount(0);
  await expect(add).toBeEnabled();
  await add.click();
  await expect(limit).toBeVisible();
  await page.keyboard.press("Escape");
  await expect(panel).toBeHidden();
  // The eighth was left empty, so it is not one of them.
  await expect(page.getByRole("button", { name: "7 checks" })).toBeVisible();
});

test("a server that names no limit on checks sets none here, and its refusal is said in words", async ({
  page,
}) => {
  await page.route("**/v1/meta", async (route) => {
    const response = await route.fetch();
    const meta = (await response.json()) as { limits: Record<string, number> };
    delete meta.limits.max_checks_per_message;
    await route.fulfill({ response, json: meta });
  });
  await page.reload();
  await addChecks(page, 9);
  const panel = checksPanel(page);
  await expect(panel.getByRole("status")).toHaveCount(0);
  await panel.getByRole("button", { name: "Done" }).click();
  await messageBox(page).fill("!say done");
  await sendButton(page).click();

  const failed = thread(page).getByRole("alert");
  await expect(failed).toContainText("Not sent. 9 checks are over this server's limit of 8.");
  await page.getByRole("button", { name: "9 checks" }).click();
  await panel.getByRole("button", { name: "Remove check 9" }).click();
  await panel.getByRole("button", { name: "Done" }).click();
  await failed.getByRole("button", { name: "Try again" }).click();
  await expect(failed).toHaveCount(0);
  await expect(thread(page).getByText("done", { exact: true })).toBeVisible();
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
