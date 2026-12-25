// Screenshots of the main states at both sizes and in both themes, for looking at the design.
// Run with SHOTS=1; they are not assertions about pixels.

import { type Page, test } from "@playwright/test";
import { reveal } from "./util";

const MOCK = `http://127.0.0.1:${process.env.MOCK_PORT ?? 8787}`;
const SIZES = {
  desktop: { width: 1440, height: 900 },
  mobile: { width: 390, height: 844 },
} as const;
const THEMES = ["light", "dark"] as const;

test.skip(!process.env.SHOTS, "set SHOTS=1 to capture screenshots");

for (const [size, viewport] of Object.entries(SIZES)) {
  for (const theme of THEMES) {
    test(`screens ${size} ${theme}`, async ({ page, request }) => {
      await request.post(`${MOCK}/__mock/reset`);
      await page.setViewportSize(viewport);
      await page.emulateMedia({ colorScheme: theme, reducedMotion: "reduce" });
      const shot = async (name: string) => {
        await page.evaluate(() => document.fonts.ready);
        await page.waitForTimeout(250);
        await page.screenshot({ path: `test-results/shots/${name}-${size}-${theme}.png` });
      };
      const openSession = async (title: RegExp) => {
        if (size === "mobile")
          await page.getByRole("button", { name: "Open the session list" }).click();
        await page
          .getByRole("navigation", { name: "Sessions" })
          .getByRole("button", { name: title })
          .first()
          .click();
      };
      const log = (p: Page) => p.getByRole("log", { name: "Transcript" });

      await page.goto("/#/new");
      await page.evaluate(() => localStorage.clear());
      await page.reload();
      await page.getByRole("heading", { name: "New session" }).waitFor();
      await shot("01-new");

      if (size === "mobile") {
        await page.getByRole("button", { name: "Open the session list" }).click();
        await shot("02-drawer");
        await page.keyboard.press("Escape");
      }

      await openSession(/Fix the failing date parser test/);
      await log(page).getByText("Run 2: Completed, no checks set").waitFor();
      await shot("03-session-end");

      await log(page).evaluate((el) => {
        el.scrollTop = 0;
      });
      await page.waitForTimeout(200);
      await shot("04-session-top");

      const edit = log(page)
        .getByRole("button", { name: /Edit src\/dates\.py/ })
        .nth(1);
      await reveal(log(page), edit);
      await edit.click();
      await page.waitForTimeout(150);
      await edit.evaluate((el) => el.scrollIntoView({ block: "start" }));
      await shot("05-tool-open");

      await page.getByRole("button", { name: "Timeline" }).click();
      await log(page)
        .getByRole("button", { name: "Show the workspace after this call" })
        .first()
        .click();
      if (size === "mobile") {
        await shot("06-scrubbed");
        await page.getByRole("button", { name: "Workspace", exact: true }).click();
      }
      const workspace = page.getByRole("complementary", { name: "Workspace" });
      await workspace.getByRole("tab", { name: /Changes/ }).click();
      await workspace.getByRole("button", { name: /src\/dates\.py/ }).click();
      await workspace.getByRole("figure").waitFor();
      await shot("07-workspace-diff");
      await workspace.getByRole("tab", { name: "Files" }).click();
      await workspace.getByRole("button", { name: /test_dates\.py/ }).click();
      await shot("08-workspace-file");
      if (size === "mobile") await page.keyboard.press("Escape");
      await page.getByRole("button", { name: "Back to latest" }).click();
      await page.getByRole("button", { name: "Timeline" }).click();

      await openSession(/Add a --json flag/);
      await page.getByText("Waiting for your approval.").waitFor();
      await shot("09-approval");

      await openSession(/Port the build script/);
      await log(page)
        .getByText(/Run 1: Stalled/)
        .waitFor();
      await shot("10-stalled");

      await openSession(/Review the auth module/);
      await log(page)
        .getByText(/Run 1:/)
        .waitFor();
      await shot("11-readonly");

      await page.goto("/#/new");
      await page.getByRole("textbox", { name: "Task for the agent" }).fill("!slow");
      await page.getByRole("button", { name: "Start session" }).click();
      await log(page)
        .getByText(/This is paragraph 3 of/)
        .waitFor();
      const box = page.getByRole("textbox", { name: "Message" });
      await box.fill("Keep it shorter next time");
      await box.press("Enter");
      await log(page).getByText("Goes to the model after this turn").waitFor();
      await shot("12-streaming-queued");
      await page.getByRole("button", { name: "Stop", exact: true }).click();

      if (size === "mobile")
        await page.getByRole("button", { name: "Open the session list" }).click();
      await page.getByRole("button", { name: /^Connection settings/ }).click();
      await page.getByRole("dialog", { name: "Connection" }).waitFor();
      await shot("13-connection");
    });
  }
}
