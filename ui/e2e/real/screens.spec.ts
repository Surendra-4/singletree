// Screenshots of the main states from a real server, at both sizes and in both themes.
// Run with SHOTS=1 against a server with an empty database; they assert nothing about pixels.

import { type APIRequestContext, expect, type Page, test } from "@playwright/test";
import { runEnded, send, transcript, words } from "../util";

const SIZES = {
  desktop: { width: 1440, height: 900 },
  mobile: { width: 390, height: 844 },
} as const;
const THEMES = ["light", "dark"] as const;

test.skip(!process.env.SHOTS, "set SHOTS=1 to capture screenshots");

async function create(api: APIRequestContext, title: string, config: object = {}): Promise<string> {
  const response = await api.post("/v1/sessions", { data: { title, config } });
  return ((await response.json()) as { id: string }).id;
}

async function say(
  api: APIRequestContext,
  id: string,
  text: string,
  settle: "idle" | "waiting" | null = "idle",
) {
  await api.post(`/v1/sessions/${id}/messages`, { data: { text } });
  if (settle === null) return;
  await expect
    .poll(
      async () =>
        ((await (await api.get(`/v1/sessions/${id}`)).json()) as { status: string }).status,
    )
    .toBe(settle);
}

const NOTES_1 =
  "# Release notes\\n\\n## 0.3.2\\n\\n- Fixed day and month being swapped in slashed dates.\\n";
const NOTES_2 = `${NOTES_1}- Dotted dates such as 25.12.2024 are accepted.\\n- Bad input raises ValueError with a clear message.\\n`;

test.beforeAll(async ({ playwright }) => {
  const api = await playwright.request.newContext({ baseURL: test.info().project.use.baseURL });
  const { sessions } = (await (await api.get("/v1/sessions")).json()) as { sessions: unknown[] };
  if (sessions.length === 0) {
    const denied = await create(api, "Run the test suite", { permission_mode: "ask" });
    await say(api, denied, '!tool run {"command":"python -m pytest -q"}', "waiting");
    const events = (await (await api.get(`/v1/sessions/${denied}/events`)).json()) as {
      events: { data: { type: string; call_id?: string } }[];
    };
    const call = events.events.find((e) => e.data.type === "approval.requested")?.data.call_id;
    await api.post(`/v1/sessions/${denied}/approvals`, {
      data: { call_id: call, decision: "deny" },
    });

    const budget = await create(api, "Find the TODOs in one step", {
      budgets: { max_steps: 1 },
    });
    await say(api, budget, '!tool search {"pattern":"TODO"}');

    const notes = await create(api, "Draft the release notes");
    await say(api, notes, `!tool write_file {"path":"NOTES.md","content":"${NOTES_1}"}`);
    await say(api, notes, `!tool write_file {"path":"NOTES.md","content":"${NOTES_2}"}`);
    await say(
      api,
      notes,
      "!say The notes now list all three fixes for **0.3.2**. I left `CHANGELOG.md` alone; say the word and I will tag the release.",
    );

    const approval = await create(api, "Turn on verbose logging", { permission_mode: "ask" });
    await say(
      api,
      approval,
      '!tool write_file {"path":"config.toml","content":"[log]\\nverbose = true\\n"}',
      "waiting",
    );
  }
  await api.dispose();
});

for (const [size, viewport] of Object.entries(SIZES)) {
  for (const theme of THEMES) {
    test(`screens ${size} ${theme}`, async ({ page, request }) => {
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
      const log = (p: Page) => transcript(p);

      await page.goto("/#/new");
      await page.evaluate(() => localStorage.clear());
      await page.reload();
      await page.getByRole("heading", { name: "New session" }).waitFor();
      // The rail is inert at 390 px until its drawer opens, so wait on the element, not its role.
      await page
        .locator(".session-title", { hasText: "Draft the release notes" })
        .waitFor({ state: "attached" });
      await shot("01-new");

      if (size === "mobile") {
        await page.getByRole("button", { name: "Open the session list" }).click();
        await shot("02-drawer");
        await page.keyboard.press("Escape");
      }

      await openSession(/Draft the release notes/);
      await runEnded(page, 3, "Completed, no checks set").waitFor();
      await shot("03-session-end");

      const writes = log(page).getByRole("button", { name: /^Write NOTES\.md/ });
      await writes.nth(1).click();
      await writes.nth(1).evaluate((el) => el.scrollIntoView({ block: "start" }));
      await shot("05-tool-open");

      await page.getByRole("button", { name: "Timeline" }).click();
      await log(page).getByRole("button", { name: "Show the workspace after this call" }).click();
      if (size === "mobile") {
        await shot("06-scrubbed");
        await page.getByRole("button", { name: "Workspace", exact: true }).click();
      }
      const workspace = page.getByRole("complementary", { name: "Workspace" });
      await workspace.getByRole("tab", { name: /Changes/ }).click();
      await workspace.getByRole("button", { name: /NOTES\.md/ }).click();
      await workspace.getByRole("figure").waitFor();
      await shot("07-workspace-diff");
      await workspace.getByRole("tab", { name: "Files" }).click();
      await workspace.locator(".code").waitFor();
      await shot("08-workspace-file");
      if (size === "mobile") await page.keyboard.press("Escape");
      await page.getByRole("button", { name: "Back to latest" }).click();
      await page.getByRole("button", { name: "Timeline" }).click();

      await openSession(/Turn on verbose logging/);
      await page.getByText("Waiting for your approval.").waitFor();
      await shot("09-approval");

      await openSession(/Find the TODOs in one step/);
      await log(page)
        .getByText(/Run 1: Budget used up/)
        .waitFor();
      await shot("10-budget-exhausted");

      await openSession(/Run the test suite/);
      await log(page)
        .getByRole("button", { name: /denied/ })
        .waitFor();
      await shot("11-denied");

      const slow = await create(request, "Explain the build", { model: "slow" });
      await say(request, slow, `!say ${words(220)}`, null);
      await page.goto(`/#/s/${slow}`);
      await page.locator(".step.is-streaming .md").getByText(/w12/).waitFor();
      await send(page, "Keep it shorter next time");
      await log(page).getByText("Goes to the model after this turn").waitFor();
      await shot("12-streaming-queued");
      await page.goto("/#/new");
      await request.delete(`/v1/sessions/${slow}`);

      if (size === "mobile")
        await page.getByRole("button", { name: "Open the session list" }).click();
      await page.getByRole("button", { name: /^Connection settings/ }).click();
      await page.getByRole("dialog", { name: "Connection" }).waitFor();
      await shot("13-connection");

      // A server whose snapshot limit is zero: the workspace is never recorded.
      const tinyUrl = process.env.TINY_UI_URL;
      if (tinyUrl) {
        const made = await request.post(`${tinyUrl}/v1/sessions`, {
          data: { title: "Write the notes file" },
        });
        const { id } = (await made.json()) as { id: string };
        await request.post(`${tinyUrl}/v1/sessions/${id}/messages`, {
          data: { text: '!tool write_file {"path":"notes.txt","content":"v1"}' },
        });
        await page.goto(`${tinyUrl}/#/s/${id}`);
        await runEnded(page, 1, "Completed, no checks set").waitFor();
        await page.getByRole("button", { name: "Timeline" }).click();
        await log(page).getByRole("button", { name: "Step 1.1", exact: true }).click();
        await page.getByText("Viewing step 1.1").waitFor();
        if (size === "mobile") {
          await shot("14-not-recorded-timeline");
          await page.getByRole("button", { name: "Workspace", exact: true }).click();
        }
        await page
          .getByRole("complementary", { name: "Workspace" })
          .getByText("Nothing was recorded before it either.")
          .waitFor();
        await shot("14-not-recorded");
        await request.delete(`${tinyUrl}/v1/sessions/${id}`);
      }
    });
  }
}
