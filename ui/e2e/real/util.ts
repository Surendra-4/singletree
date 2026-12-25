import { expect, type Page } from "@playwright/test";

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
