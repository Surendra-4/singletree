// Screenshots of every screen and state, in both themes, at 1440x900 and 390x844. Run by
// hand, with the folder to write to:
//
//   SHOTS_DIR=/tmp/shots npm run e2e -- screens.spec.ts
//
// The files are <number>-<screen>-<size>-<theme>.png. Nothing is asserted about the pixels.

import { mkdirSync } from "node:fs";
import { join } from "node:path";
import type { Page } from "@playwright/test";
import type { RunStatus, SessionFamily, SessionStatus } from "../src/api/types";
import {
  ATTEMPTS,
  attempts,
  commandBar,
  commandField,
  expect,
  filesButton,
  filesPanel,
  forksButton,
  forkTree,
  heading,
  messageBox,
  oidc,
  rail,
  runEnded,
  said,
  send,
  sendButton,
  sessionRow,
  signInButton,
  startSession,
  stopButton,
  test,
  thread,
  tool,
} from "./util";

const DIR = process.env.SHOTS_DIR;
const SIZES = {
  desktop: { width: 1440, height: 900 },
  phone: { width: 390, height: 844 },
} as const;
const THEMES = ["light", "dark"] as const;

test.skip(!DIR, "set SHOTS_DIR to the folder the screenshots go to");
test.describe.configure({ timeout: 240_000 });

/** The first screen at a size and in a theme, and what takes the screenshots there. */
async function start(page: Page, mock: string, size: keyof typeof SIZES, theme: "light" | "dark") {
  mkdirSync(DIR ?? "", { recursive: true });
  await page.setViewportSize(SIZES[size]);
  await page.emulateMedia({ colorScheme: theme, reducedMotion: "reduce" });
  await page.request.post(`${mock}/__mock/reset`);
  await page.goto("/#/new");
  await expect(heading(page, "New session")).toBeVisible();
  return async (name: string, fullPage = false) => {
    await page.evaluate(() => document.fonts.ready);
    await page.screenshot({ path: join(DIR ?? "", `${name}-${size}-${theme}.png`), fullPage });
  };
}

/** The admin page, seeded at a fixed time so that its numbers are the same every time. */
async function adminScreens(
  page: Page,
  mock: string,
  size: keyof typeof SIZES,
  theme: "light" | "dark",
) {
  const shot = await start(page, mock, size, theme);
  const now = new Date("2026-06-10T12:00:00Z");
  await page.clock.setFixedTime(now);
  const seed = async (directive: Record<string, unknown> = {}) => {
    await page.request.post(`${mock}/__mock/reset`, { data: { now: now.getTime() } });
    await page.request.post(`${mock}/__mock/admin`, { data: directive });
  };
  const users = page.getByRole("region", { name: "Users" });
  const gate = (name: string) => page.getByRole("heading", { level: 1, name });

  await seed();
  await page.goto("/admin");
  await expect(gate("Admin")).toBeVisible();
  await shot("90-admin-sign-in");
  await page.goto("/admin#code=wrong");
  await expect(gate("That sign-in link does not work")).toBeVisible();
  await shot("91-admin-bad-link");

  await page.goto("/admin#code=mock-code");
  await expect(users).toBeVisible();
  await expect(page.locator(".plot > svg").first()).toBeVisible();
  await shot("92-admin");
  await shot("93-admin-full", true);
  const chart = page.locator(".chart").nth(2);
  await chart.locator(".plot").hover({ position: { x: size === "phone" ? 200 : 360, y: 60 } });
  await expect(chart.locator(".tip")).toBeVisible();
  await shot("94-admin-reading", true);
  await page.mouse.move(0, 0);
  // The busiest user, who is near the daily limit.
  await page.getByRole("region", { name: "Right now" }).getByRole("button").first().click();
  await expect(page.getByRole("dialog").getByRole("heading", { name: "API keys" })).toBeVisible();
  await shot("95-admin-user");
  await page.getByRole("dialog").getByRole("button", { name: "Close" }).click();

  await page.route("**/v1/admin/overview", (route) => route.abort());
  await expect(page.getByText(/^Not updating: the latest numbers/)).toBeVisible({
    timeout: 30_000,
  });
  await page.evaluate(() => window.scrollTo(0, 0));
  await shot("96-admin-stale");
  await page.unroute("**/v1/admin/overview");

  await seed({ empty: true });
  await page.goto("/admin#code=mock-code");
  await expect(users).toBeVisible();
  await expect(page.getByText("No runs in these 30 days.")).toBeVisible();
  await shot("97-admin-empty", true);
}

for (const size of ["desktop", "phone"] as const) {
  const viewport = SIZES[size];
  for (const theme of THEMES) {
    test(`the admin page at ${viewport.width}x${viewport.height}, ${theme}`, async ({
      page,
      mock,
    }) => {
      await adminScreens(page, mock, size, theme);
    });

    test(`failures at ${viewport.width}x${viewport.height}, ${theme}`, async ({ page, mock }) => {
      const shot = await start(page, mock, size, theme);
      const silent = () => undefined;

      await page.goto("/#/nowhere");
      await expect(heading(page, "Not found")).toBeVisible();
      await shot("80-not-found");

      // Nothing answers, then the messages alone do not.
      await page.clock.install();
      await page.route("**/v1/**", silent);
      await page.goto("/#/new");
      await page.reload();
      await expect(messageBox(page)).toBeVisible();
      await shot("81-loading");
      await page.clock.runFor(30_000);
      const notice = page.getByRole("main").getByRole("alert");
      await expect(notice).toContainText("did not answer");
      await shot("82-no-answer");
      await page.unroute("**/v1/**");
      await notice.getByRole("button", { name: "Try again" }).click();
      await page.goto("/#/new");
      if (size === "phone") await page.getByRole("button", { name: "Open the sidebar" }).click();
      await sessionRow(page, "Summarise the repo layout").click();
      await expect(thread(page).getByRole("button", { name: "Copy answer" })).toBeVisible();
      await page.route("**/messages", silent);
      await send(page, "Which file should I read first?");
      await page.clock.runFor(30_000);
      await expect(thread(page).getByRole("alert")).toContainText("did not answer");
      await shot("83-message-no-answer");

      await page.evaluate(() => void Promise.reject(new Error("nobody waited")));
      await expect(notice.filter({ hasText: "Something in this page failed." })).toBeVisible();
      await shot("84-something-failed");

      await page.route("**/v1/meta", (route) => route.fulfill({ json: {} }));
      await page.goto("/#/new");
      await page.reload();
      await expect(heading(page, "This page stopped working")).toBeVisible();
      await shot("85-stopped");
      await page.getByText("What failed").click();
      await shot("86-stopped-details");
    });

    test(`screens at ${viewport.width}x${viewport.height}, ${theme}`, async ({
      page,
      request,
      mock,
    }) => {
      const phone = size === "phone";
      const shot = await start(page, mock, size, theme);
      const open = async (title: string) => {
        if (phone) await page.getByRole("button", { name: "Open the sidebar" }).click();
        await sessionRow(page, title).first().click();
        await expect(heading(page, title)).toBeVisible();
      };
      const newSession = async () => {
        await page.goto("/#/new");
        await expect(heading(page, "New session")).toBeVisible();
      };
      const log = thread(page);
      const panel = filesPanel(page);

      // The new-session screen, empty and with each of its panels open.
      await shot("01-new-session");
      await page.getByRole("button", { name: /^Permissions: / }).click();
      await shot("02-new-session-permissions");
      await page.keyboard.press("Escape");
      await page.getByRole("button", { name: "Session settings" }).click();
      await shot("03-new-session-settings");
      await page.keyboard.press("Escape");
      await page.getByRole("button", { name: "Add a completion check" }).click();
      await page.getByRole("textbox", { name: "Check 1 name" }).fill("tests");
      await page.getByRole("textbox", { name: "Check 1 command" }).fill("python -m pytest -q");
      await shot("04-new-session-checks");
      for (let n = 2; n <= 8; n += 1) {
        await page.getByRole("button", { name: "Add a check" }).click();
      }
      await shot("07-new-session-checks-full");
      await page.getByRole("button", { name: "Done" }).click();
      await messageBox(page).fill("Find out why the date parser test fails and fix it.");
      await shot("05-new-session-task");
      await newSession();

      if (phone) {
        await page.getByRole("button", { name: "Open the sidebar" }).click();
        await expect(sessionRow(page, "Review the auth module")).toBeVisible();
        await shot("06-drawer");
        await page.keyboard.press("Escape");
      } else {
        await rail(page).getByRole("button", { name: "Settings" }).click();
        await shot("06-settings");
        await page.keyboard.press("Escape");
      }

      // Chat: a short answer, and a long session at its end.
      await open("Summarise the repo layout");
      await expect(log.getByRole("button", { name: "Copy answer" })).toBeVisible();
      await shot("10-chat");
      await open("Fix the failing date parser test");
      await expect(log.getByRole("button", { name: "Copy answer" }).last()).toBeVisible();
      await shot("11-chat-two-turns");

      // Work opened: the line unfolded, then one entry of each kind opened.
      const work = log.getByRole("button", { name: /^Read tests\/test_dates\.py, searched for/ });
      await work.click();
      await work.scrollIntoViewIfNeeded();
      await shot("12-work-opened");
      await log
        .getByRole("button", { name: /^Edited src\/dates\.py/ })
        .first()
        .click();
      await log
        .getByRole("button", { name: /^Edited src\/dates\.py/ })
        .first()
        .scrollIntoViewIfNeeded();
      await shot("13-work-edit-opened");
      const failedRun = log.getByRole("button", { name: /^Ran python -m pytest -q\s*failed/ });
      await failedRun.click();
      await failedRun.scrollIntoViewIfNeeded();
      await shot("14-work-failed-command-opened");

      // Files open: the changes with a diff, all files with a file, and an earlier step.
      await filesButton(page).click();
      await panel
        .getByRole("list", { name: "Changed files" })
        .getByRole("button", { name: /dates\.py/ })
        .click();
      await expect(panel.getByRole("region", { name: /^Changes in src\/dates\.py/ })).toBeVisible();
      await shot("20-files-changes");
      await panel.getByRole("tab", { name: "All files" }).click();
      await panel.getByRole("treeitem", { name: "tests", exact: true }).click();
      await panel.getByRole("treeitem", { name: "test_dates.py" }).click();
      await expect(panel.getByRole("region", { name: /^Contents of / })).toBeVisible();
      await shot("21-files-all");
      await panel.getByRole("button", { name: "Close files" }).click();
      await log
        .getByRole("button", { name: /^Edited src\/dates\.py/ })
        .first()
        .scrollIntoViewIfNeeded();
      await log.getByRole("button", { name: "Files at this step" }).first().click();
      await expect(panel.getByText(/^Files as they were/)).toBeVisible();
      await shot("22-files-at-a-step");
      await panel.getByRole("button", { name: "Close files" }).click();

      // Rewound: to before a message, into a block at one of its steps, and with a message
      // to go on with from there. A phone has no line, so it rewinds from the actions. The
      // pointer goes out of the way each time: what it is on is not dimmed.
      const rewind = page.getByRole("region", { name: "Rewind" });
      const here = log.getByRole("button", { name: "Rewind to here" });
      if (phone) await here.last().click();
      else await log.getByRole("button", { name: /^Rewind to before this message: Also/ }).click();
      await expect(rewind).toContainText("the end of the first run");
      await page.mouse.move(0, 0);
      await shot("23-rewound");
      if (phone) await here.nth(1).click();
      else {
        await log
          .getByRole("button", { name: "Rewind to step 5: edited src/dates.py", exact: true })
          .click();
      }
      await expect(rewind).toContainText("step 5 of the first run");
      await page.mouse.move(0, 0);
      await shot("24-rewound-into-a-block");
      await messageBox(page).fill("Keep the old error message instead.");
      await shot("25-rewound-continue");
      await messageBox(page).fill("");
      await rewind.getByRole("button", { name: "Back to now" }).click();
      await expect(rewind).toHaveCount(0);

      // Approval, and the ways a run ends.
      await open("Add a --json flag to the CLI");
      await expect(page.getByRole("region", { name: "Allow this edit?" })).toBeVisible();
      await shot("30-approval");
      await open("Port the build script to Python");
      await expect(log.getByText(/^The run stalled\./)).toBeVisible();
      await shot("31-run-stalled");
      await open("Review the auth module");
      await log.getByRole("button", { name: /^Read src\/auth\.py, tried to write/ }).click();
      await log.getByRole("button", { name: /^Tried to write REVIEW\.md\s*denied/ }).click();
      await shot("32-call-denied");

      await newSession();
      await startSession(page, "!fail The model server did not answer in time");
      await expect(log.getByText(/^The run failed\./)).toBeVisible();
      await shot("33-run-failed");

      await newSession();
      await page.getByRole("button", { name: "Add a completion check" }).click();
      await page.getByRole("textbox", { name: "Check 1 command" }).fill("make it-fail");
      await page.getByRole("button", { name: "Done" }).click();
      await messageBox(page).fill("!say All done.");
      await sendButton(page).click();
      await expect(log.getByText("Completed, but a completion check still fails.")).toBeVisible();
      await log.getByRole("button", { name: "Check failed make it-fail" }).click();
      await shot("34-check-failed");

      await startSession(page, "!cut The parser reads the day first, so 03/04 is taken for");
      await expect(log.getByText("The answer was cut off at the output limit.")).toBeVisible();
      await runEnded(page);
      await shot("35-answer-cut");

      // Running: a command in progress with a message queued, then stopped.
      await startSession(page, tool("run", { command: "sleep 600" }));
      await expect(log.getByRole("button", { name: /^Running sleep 600/ })).toBeVisible();
      await send(page, "Also print the exit code");
      await expect(log.getByText(/^Queued\./)).toBeVisible();
      await messageBox(page).fill("And keep it short");
      await shot("40-running-queued");
      await page.getByRole("button", { name: "After this turn" }).click();
      await shot("41-running-delivery-menu");
      await page.keyboard.press("Escape");
      await stopButton(page).click();
      await expect(log.getByText("The run was stopped.").first()).toBeVisible();
      await shot("42-run-stopped");

      // A model call that waits for a slot.
      await startSession(page, "!queue 2\n!say My turn.");
      await expect(log.getByRole("button", { name: /^Waiting for a model slot/ })).toBeVisible();
      await shot("44-waiting-for-slot");
      await stopButton(page).click();
      await runEnded(page);

      // A model server that is away.
      await startSession(page, "!away\n!say Back again.");
      await expect(
        log.getByRole("button", { name: /^Waiting for the model server/ }),
      ).toBeVisible();
      await shot("45-waiting-for-server");
      await stopButton(page).click();
      await runEnded(page);

      // An answer while it streams.
      await startSession(page, "!slow");
      await expect(log.getByText(/This is paragraph 3 of/)).toBeVisible();
      await shot("43-streaming");
      await stopButton(page).click();
      await runEnded(page);

      // A message that could not be sent.
      await open("Summarise the repo layout");
      await page.route("**/messages", (route) => route.abort());
      await send(page, "Which file should I read first?");
      await expect(log.getByRole("alert")).toBeVisible();
      await shot("50-send-failed");
      await page.unroute("**/messages");
      await log.getByRole("button", { name: "Discard" }).click();

      // A fork, and a message being edited.
      await log.getByRole("button", { name: "Fork from here" }).click();
      await expect(log.getByText(/^Forked from /)).toBeVisible();
      await shot("51-fork");
      await log.getByRole("button", { name: "Edit message" }).click();
      await shot("52-edit-message");
      await log.getByRole("button", { name: "Cancel" }).click();

      // A message with three attempts, the tree of the forks, how the rail marks them, and the
      // command bar, before and after something is typed. The sessions of the shots so far go.
      await request.post(`${mock}/__mock/reset`);
      await request.post(`${mock}/__mock/attempts`);
      await page.goto(ATTEMPTS.second);
      await page.reload();
      await expect(attempts(page)).toContainText("Attempt 2 of 3");
      await page.mouse.move(0, 0);
      await shot("55-attempts");
      await forksButton(page).click();
      await expect(forkTree(page)).toBeVisible();
      await shot("56-tree");
      await page.keyboard.press("Escape");
      if (phone) {
        await page.getByRole("button", { name: "Open the sidebar" }).click();
        await shot("57-rail-forks");
        await page.keyboard.press("Escape");
      } else await shot("57-rail-forks");
      await page.keyboard.press("Control+k");
      await expect(commandBar(page)).toBeVisible();
      await shot("58-command");
      await commandField(page).fill("date");
      await shot("59-command-filtered");
      await commandField(page).fill("zebra");
      await shot("65-command-empty");
      await page.keyboard.press("Escape");
      if (phone) await page.getByRole("button", { name: "Open the sidebar" }).click();
      await rail(page).getByRole("button", { name: "Search" }).click();
      await shot("66-command-search");
      await page.keyboard.press("Escape");
      await page.getByRole("button", { name: "Session menu" }).click();
      await page.getByRole("menuitem", { name: "Delete" }).click();
      const deletion = page.getByRole("dialog", { name: "Delete all 5 sessions?" });
      await expect(deletion.getByRole("button", { name: "Delete 5 sessions" })).toBeEnabled();
      await shot("67-delete-family");
      await page.keyboard.press("Escape");

      // Every way an attempt can stand, which no mock can be made to have all at once, in a family
      // that is cut short and longer than the tree has room for.
      await page.route("**/family", async (route) => {
        const family = (await (await route.fetch()).json()) as SessionFamily;
        const like = (id: string) => family.sessions.find((session) => session.id === id);
        const [third, onwards] = [like("ses_try08"), like("ses_try09")];
        if (!third || !onwards) throw new Error("the fixture changed");
        const ended = (status: RunStatus) => ({ first_run: { status, verified: null } });
        const doing = (status: SessionStatus) => ({ first_run: null, status });
        const attempts = [
          ended("failed"),
          doing("queued"),
          doing("running"),
          doing("waiting"),
          doing("idle"),
        ];
        const later = [ended("stalled"), ended("budget_exhausted"), ...Array(9).fill({})];
        await route.fulfill({
          json: {
            ...family,
            truncated: true,
            sessions: [
              ...family.sessions,
              ...attempts.map((more, n) => ({ ...third, id: `ses_more${n}`, ...more })),
              ...later.map((more, n) => ({ ...onwards, id: `ses_later${n}`, ...more })),
            ],
          },
        });
      });
      await page.reload();
      await expect(attempts(page)).toContainText("Attempt 2 of 8");
      await page.mouse.move(0, 0);
      await shot("68-attempts-every-mark");
      await forksButton(page).click();
      await shot("69-tree-long");
      await page.keyboard.press("End");
      await shot("70-tree-long-end");
      await page.keyboard.press("Escape");
      await page.unroute("**/family");

      // A workspace that was not recorded, and the fork the server refuses.
      await startSession(
        page,
        `${tool("write_file", { path: "big.txt", content: "x".repeat(55_000) })}\n!say Written.`,
      );
      await expect(said(page, "Written.")).toBeVisible();
      await runEnded(page);
      await log.getByRole("button", { name: "Fork from here" }).click();
      await expect(page.getByRole("alert")).toBeVisible();
      await shot("53-fork-refused");
      await filesButton(page).click();
      await expect(panel.getByText(/too large to record/)).toBeVisible();
      await shot("54-files-not-recorded");
      await panel.getByRole("button", { name: "Close files" }).click();

      // The web and the notes: a session that used both, the notes, and a note that waits.
      await page.request.post(`${mock}/__mock/web-session`);
      await open("Look up how pytest fixtures work");
      await log.getByRole("button", { name: /^The agent was shown/ }).click();
      await log.getByRole("button", { name: /and 1 more step/ }).click();
      await log.getByRole("button", { name: /^Read https:.* 420 ms$/ }).click();
      await shot("71-web-and-memory");
      await page.getByRole("button", { name: "Tools: Web, memory" }).click();
      await shot("72-tools");
      await page.keyboard.press("Escape");
      if (!phone) {
        await log.getByRole("button", { name: /^Rewind to before this message/ }).click();
        await shot("73-rewound-before-the-notes");
        await page.keyboard.press("Escape");
      }
      if (phone) await page.getByRole("button", { name: "Open the sidebar" }).click();
      await rail(page).getByRole("button", { name: "Memory", exact: true }).click();
      await expect(page.getByText("from a deleted session")).toBeVisible();
      await shot("74-memory");
      await page.getByRole("button", { name: "Delete all" }).click();
      await shot("75-memory-delete-all");
      await page.getByRole("button", { name: "Delete all notes" }).click();
      await expect(page.getByText(/^No notes yet\./)).toBeVisible();
      await shot("76-memory-empty");
      await newSession();
      await page.getByRole("button", { name: "Permissions: Auto" }).click();
      await page.getByRole("menuitemradio", { name: /^Ask first/ }).click();
      await page.getByRole("button", { name: /^Session settings/ }).click();
      await page.getByRole("switch", { name: /^Memory/ }).check();
      await page.keyboard.press("Escape");
      await messageBox(page).fill(tool("remember", { text: "Use tabs, not spaces." }));
      await sendButton(page).click();
      await expect(page.getByRole("region", { name: "Allow saving this note?" })).toBeVisible();
      await shot("77-note-approval");
      await page.getByRole("button", { name: "Deny" }).click();
      await runEnded(page);

      // MCP servers: their boxes, a session that used them and did without one, and an approval.
      await newSession();
      await page.getByRole("button", { name: /^Session settings/ }).click();
      await page.getByRole("checkbox", { name: /^billing/ }).scrollIntoViewIfNeeded();
      await shot("78-settings-servers");
      await page.keyboard.press("Escape");
      await page.request.post(`${mock}/__mock/mcp-session`);
      await open("Why do the slow tests not run?");
      await log.getByRole("button", { name: /and 1 more step/ }).click();
      await log.getByRole("button", { name: /^Tried to call read_page/ }).click();
      await shot("79-servers-work");
      await page.getByRole("button", { name: /^Tools: docs/ }).click();
      await shot("79b-servers-chip");
      await page.keyboard.press("Escape");

      // Dialogs.
      const fromRail = async (name: string | RegExp) => {
        if (phone) await page.getByRole("button", { name: "Open the sidebar" }).click();
        await rail(page).getByRole("button", { name }).click();
      };
      await page.getByRole("button", { name: "Session menu" }).click();
      await shot("60-session-menu");
      await page.getByRole("menuitem", { name: "Delete" }).click();
      await expect(page.getByRole("dialog", { name: "Delete this session?" })).toBeVisible();
      await shot("61-delete-dialog");
      await page.keyboard.press("Escape");
      await fromRail("Settings");
      await page.getByRole("button", { name: "Keyboard shortcuts" }).click();
      await expect(page.getByRole("dialog", { name: "Keyboard shortcuts" })).toBeVisible();
      await shot("62-shortcuts");
      await page.keyboard.press("Escape");
      await fromRail(/^Connection: /);
      const connection = page.getByRole("dialog", { name: "Connection" });
      await connection.getByLabel("Server URL").fill("http://127.0.0.1:9");
      await connection.getByRole("button", { name: "Test connection" }).click();
      await expect(connection.getByRole("status")).toHaveText(/^Could not reach/);
      await shot("63-connection-dialog");

      // No server.
      await connection.getByRole("button", { name: "Save" }).click();
      await newSession();
      await expect(page.getByRole("main").getByRole("alert")).toBeVisible();
      await shot("64-not-connected");

      // A server that signs people in: its screen, a refusal on it, and the account.
      await page.request.post(`${mock}/__mock/reset`);
      await oidc(page, mock);
      await page.evaluate(() => localStorage.removeItem("singletree.connection"));
      await page.goto("/");
      await expect(signInButton(page)).toBeVisible();
      await shot("70-sign-in");
      await page.goto("/?signin_error=not_allowed");
      await expect(page.getByRole("alert")).toBeVisible();
      await shot("71-sign-in-refused");
      await signInButton(page).click();
      await fromRail(/^Account: /);
      await expect(page.getByRole("menu", { name: "Account" })).toBeVisible();
      await shot("72-account");
      await page.keyboard.press("Escape");
      await page.goto("/admin");
      await expect(page.getByRole("region", { name: "Users" })).toBeVisible();
      await page.getByRole("button", { name: "Sign out" }).click();
      await expect(heading(page, "You are signed out")).toBeVisible();
      await shot("73-admin-signed-out");
      await page.request.post(`${mock}/__mock/reset`);
      await oidc(page, mock);
      await page.goto("/admin");
      await expect(page.getByRole("link", { name: "Sign in with Example ID" })).toBeVisible();
      await shot("74-admin-sign-in-provider");
    });
  }
}

// A narrow phone, where a long web address is what strains a line.
for (const theme of THEMES) {
  test(`a web session on a 360 px phone, ${theme}`, async ({ page, mock }) => {
    const shot = await start(page, mock, "phone", theme);
    await page.setViewportSize({ width: 360, height: 780 });
    await page.request.post(`${mock}/__mock/hold-tools`);
    await page.getByRole("button", { name: /^Session settings/ }).click();
    await page.getByRole("switch", { name: /^Web/ }).check();
    await page.keyboard.press("Escape");
    const open = "https://docs.example.com/en/stable/how-to/fixtures.html#teardown-cleanup";
    const refused = "http://wiki.corp.internal/spaces/ENG/pages/testing/how-we-write-fixtures";
    const calls = [open, refused].map((url) => tool("web_fetch", { url }));
    await messageBox(page).fill([...calls, "!say Done."].join("\n"));
    await sendButton(page).click();
    const log = thread(page);
    await expect(log.getByRole("button", { name: /^Reading https/ })).toBeVisible();
    await shot("87-web-reading");
    await page.request.post(`${mock}/__mock/release-tools`);
    await runEnded(page);
    await shot("88-web-done");
    await log
      .getByRole("button", { name: /^Read / })
      .first()
      .click();
    await shot("89-web-steps");
    // The work line is worded the same way, and comes first.
    await log
      .getByRole("button", { name: /^Read https/ })
      .last()
      .click();
    await shot("89-web-step-opened");
  });
}

test("the same in the user's own high contrast colours", async ({ page, mock }) => {
  const shot = await start(page, mock, "desktop", "dark");
  await page.emulateMedia({ forcedColors: "active" });
  await messageBox(page).fill("Count the words in README.md");
  await page.getByRole("button", { name: "Session settings" }).click();
  await shot("90-forced-new-session");
  await page.request.post(`${mock}/__mock/attempts`);
  await page.goto(ATTEMPTS.second);
  await page.reload();
  await expect(attempts(page)).toContainText("Attempt 2 of 3");
  await filesButton(page).click();
  await filesPanel(page).getByRole("button", { name: /\.py/ }).first().click();
  await shot("91-forced-files");
  await filesButton(page).click();
  await forksButton(page).click();
  await shot("92-forced-tree");
  await page.keyboard.press("Escape");
  await page.keyboard.press("Control+k");
  await shot("93-forced-command");
  await page.keyboard.press("Escape");
  await sessionRow(page, "Fix the failing date parser test").click();
  await thread(page)
    .getByRole("button", { name: /^Rewind to before this message: Also/ })
    .click();
  await shot("94-forced-rewound");
  await rail(page).getByRole("button", { name: "Settings" }).click();
  await shot("95-forced-settings");
  await page.keyboard.press("Escape");
  await startSession(page, tool("run", { command: "sleep 600" }));
  await expect(thread(page).getByRole("button", { name: /^Running sleep 600/ })).toBeVisible();
  await shot("96-forced-running");
  await stopButton(page).click();
  await runEnded(page);
});
