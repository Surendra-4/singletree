import { expect, type Locator, type Page } from "@playwright/test";

/**
 * The transcript renders only the rows near the viewport. Walk it from the top until the row
 * we want exists, then bring it into view.
 */
export async function reveal(log: Locator, target: Locator): Promise<void> {
  await log.evaluate((el) => {
    el.scrollTop = 0;
  });
  for (let step = 0; step < 80 && (await target.count()) === 0; step += 1) {
    await log.evaluate((el) => {
      el.scrollTop += el.clientHeight * 0.7;
    });
    await log.page().waitForTimeout(40);
  }
  await target.first().scrollIntoViewIfNeeded();
}

export const transcript = (page: Page) => page.getByRole("log", { name: "Transcript" });

/** `count` numbered words, so a test can tell whether streamed text has a gap in it. */
export const words = (count: number) =>
  Array.from({ length: count }, (_, i) => `w${i + 1}`).join(" ");

export async function startSession(
  page: Page,
  task: string,
  options: { permission?: "Ask" | "Read only"; model?: string } = {},
) {
  await page.goto("/#/new");
  await expect(page.getByRole("heading", { name: "New session" })).toBeVisible();
  if (options.model)
    await page.getByRole("combobox", { name: "Model", exact: true }).selectOption(options.model);
  if (options.permission) {
    await page.getByRole("radio", { name: new RegExp(`^${options.permission}`) }).check();
  }
  await page.getByRole("textbox", { name: "Task for the agent" }).fill(task);
  await page.getByRole("button", { name: "Start session" }).click();
  await expect(page).toHaveURL(/#\/s\//);
}

export async function send(page: Page, text: string, delivery?: string) {
  const box = page.getByRole("textbox", { name: "Message" });
  await box.fill(text);
  if (delivery) await page.getByText(delivery, { exact: true }).click();
  await box.press("Enter");
}

export const runEnded = (page: Page, run: number, how: string) =>
  transcript(page).getByText(`Run ${run}: ${how}`);
