import { expect, type Page, test } from "@playwright/test";
import { reveal, send, startSession, transcript } from "./util";

const MOCK = `http://127.0.0.1:${process.env.MOCK_PORT ?? 8787}`;

test.beforeEach(async ({ page, request }) => {
  await request.post(`${MOCK}/__mock/reset`);
  await page.goto("/");
  await page.evaluate(() => localStorage.clear());
  await page.goto("/#/new");
});

/** Talk to the mock directly, as a deployment without the dev proxy would. */
async function connectDirect(page: Page) {
  await page.evaluate((baseUrl) => {
    localStorage.setItem("singletree.connection", JSON.stringify({ baseUrl, apiKey: "" }));
  }, MOCK);
  await page.reload();
}

test("create, send, stream, expand a tool row, approve, stop, scrub and fork", async ({ page }) => {
  await startSession(page, "Tell me about this project", { permission: "Ask" });

  // The answer streams in and the run closes with its footer.
  await expect(transcript(page).getByText("Tell me about this project")).toBeVisible();
  await expect(transcript(page).getByRole("heading", { name: "What I found" })).toBeVisible();
  await expect(transcript(page).getByText("Run 1: Completed, no checks set")).toBeVisible();
  await expect(page.getByRole("link", { name: "pytest documentation" })).toHaveAttribute(
    "rel",
    /noopener/,
  );

  // A tool call is one line that opens to its arguments and output.
  const read = transcript(page).getByRole("button", { name: /Read README\.md/ });
  await expect(read).toHaveAttribute("aria-expanded", "false");
  await read.click();
  await expect(read).toHaveAttribute("aria-expanded", "true");
  await expect(transcript(page).getByRole("heading", { name: "Output" })).toBeVisible();

  // A mutating call waits for approval, and still does after a reload.
  await send(
    page,
    '!tool write_file {"path":"notes.txt","content":"first line\\n"}\n!say Written.',
  );
  await expect(page.getByText("Waiting for your approval.")).toBeVisible();
  await expect(page.getByText("Waiting for your approval", { exact: true })).toBeVisible();
  await page.reload();
  await expect(page.getByText("Waiting for your approval.")).toBeVisible();
  await page.getByRole("button", { name: "Allow once" }).click();
  await expect(transcript(page).getByText("Run 2: Completed, no checks set")).toBeVisible();
  await expect(page.getByText("Waiting for your approval.")).toHaveCount(0);

  // Stop cancels a run while text is still arriving.
  await send(page, "!slow");
  await expect(transcript(page).getByText(/This is paragraph 2 of/)).toBeVisible();
  await page.getByRole("button", { name: "Stop", exact: true }).click();
  await expect(transcript(page).getByText("Run 3: Stopped")).toBeVisible();
  await expect(page.getByRole("button", { name: "Stop", exact: true })).toHaveCount(0);

  // The timeline shows the session as of an earlier event, with the workspace at that point.
  await page.getByRole("button", { name: "Timeline" }).click();
  const write = transcript(page).getByRole("button", { name: /Write notes\.txt/ });
  await write.click();
  await transcript(page)
    .getByRole("button", { name: "Show the workspace after this call" })
    .click();
  await expect(page.getByText(/Viewing .*event \d+ of \d+/)).toBeVisible();
  await expect(page.getByRole("textbox", { name: "Message" })).toHaveCount(0);
  await expect(transcript(page).getByText("Run 3: Stopped")).toHaveCount(0);

  const workspace = page.getByRole("complementary", { name: "Workspace" });
  await workspace.getByRole("button", { name: /notes\.txt/ }).click();
  await expect(workspace.getByText("first line")).toBeVisible();
  await workspace.getByRole("tab", { name: /Changes/ }).click();
  await expect(workspace.getByRole("button", { name: /Added notes\.txt/ })).toBeVisible();

  // Moving the slider folds the transcript at that event.
  await page.getByRole("slider", { name: "Session timeline" }).fill("4");
  await expect(page.getByText(/Viewing .*event 4 of/)).toBeVisible();
  await expect(transcript(page).getByRole("heading", { name: "What I found" })).toHaveCount(0);

  // Fork from an event in run 2 and land in the new session.
  await write
    .or(page.getByRole("slider", { name: "Session timeline" }))
    .first()
    .waitFor();
  await page.getByRole("button", { name: "Back to latest" }).click();
  await transcript(page)
    .getByRole("button", { name: "Show the workspace after this call" })
    .click();
  const parentUrl = page.url();
  await page.getByRole("button", { name: "Fork from here" }).click();
  await expect(page).not.toHaveURL(parentUrl);
  await expect(page.getByTitle(/Forked from another session at its event/)).toBeVisible();
  await expect(transcript(page).getByText(/Forked here from another session/)).toBeVisible();
  await expect(transcript(page).getByText("Run 3: Stopped")).toHaveCount(0);
  await expect(page.getByRole("textbox", { name: "Message" })).toBeVisible();
});

test("the stream reconnects after a drop without losing or repeating text", async ({
  page,
  request,
}) => {
  await connectDirect(page);
  await startSession(page, "!slow");
  await expect(transcript(page).getByText(/This is paragraph 2 of/)).toBeVisible();
  await request.post(`${MOCK}/__mock/drop-streams`);
  await expect(transcript(page).getByText("Run 1: Completed, no checks set")).toBeVisible({
    timeout: 30_000,
  });
  await expect(transcript(page).getByText(/This is paragraph 2 of/)).toHaveCount(1);
  await expect(transcript(page).getByText(/This is paragraph 37 of/)).toHaveCount(1);
});

test("reading position is kept while output streams, with a way back", async ({ page }) => {
  await startSession(page, "!slow");
  await expect(transcript(page).getByText(/This is paragraph 12 of/)).toBeVisible();
  const log = transcript(page);
  await log.hover();
  await page.mouse.wheel(0, -600);
  const before = await log.evaluate((el) => el.scrollTop);
  await expect(page.getByRole("button", { name: "Jump to latest" })).toBeVisible();
  await expect(transcript(page).getByText(/This is paragraph 20 of/)).toBeAttached();
  expect(await log.evaluate((el) => el.scrollTop)).toBe(before);
  await page.getByRole("button", { name: "Jump to latest" }).click();
  await expect(page.getByRole("button", { name: "Jump to latest" })).toHaveCount(0);
});

test("sessions can be filtered, renamed and deleted", async ({ page }) => {
  const rail = page.getByRole("navigation", { name: "Sessions" });
  await expect(
    rail.getByRole("button", { name: /Fix the failing date parser test/ }).first(),
  ).toBeVisible();

  await rail.getByRole("searchbox").fill("json");
  await expect(rail.getByRole("button", { name: /Add a --json flag/ }).first()).toBeVisible();
  await expect(rail.getByRole("button", { name: /Fix the failing date parser test/ })).toHaveCount(
    0,
  );
  await rail.getByRole("searchbox").fill("zzz");
  await expect(rail.getByText(/No session title contains/)).toBeVisible();
  await rail.getByRole("button", { name: "Clear filter" }).click();

  await rail.getByRole("button", { name: /^Idle Summarise the repo layout/ }).hover();
  await rail.getByRole("button", { name: "Rename Summarise the repo layout" }).click();
  const title = rail.getByRole("textbox", { name: "Session title" });
  await title.fill("Repo tour");
  await title.press("Enter");
  await expect(rail.getByRole("button", { name: /^Idle Repo tour/ })).toBeVisible();

  await rail.getByRole("button", { name: /^Idle Repo tour/ }).hover();
  await rail.getByRole("button", { name: "Delete Repo tour" }).click();
  await rail.getByRole("button", { name: "Delete", exact: true }).click();
  await expect(rail.getByText("Repo tour")).toHaveCount(0);
});

test("a pending approval can be denied, and invalid, repaired and denied calls are legible", async ({
  page,
}) => {
  const rail = page.getByRole("navigation", { name: "Sessions" });
  await rail
    .getByRole("button", { name: /Add a --json flag/ })
    .first()
    .click();
  await expect(page.getByText("Waiting for your approval.")).toBeVisible();
  await page.getByRole("button", { name: "Deny" }).click();
  await expect(
    transcript(page).getByRole("button", { name: /Edit src\/cli\.py.*denied/ }),
  ).toBeVisible();

  await rail
    .getByRole("button", { name: /Fix the failing date parser test/ })
    .first()
    .click();
  const repaired = transcript(page)
    .getByRole("button", { name: /repaired/ })
    .first();
  await reveal(transcript(page), repaired);
  await repaired.click();
  await expect(transcript(page).getByText("Repaired by the harness before running")).toBeVisible();
  const verified = transcript(page).getByText("Run 1: Completed, checks passed");
  await reveal(transcript(page), verified);
  await expect(verified).toBeVisible();
});

test("keyboard shortcuts reach the main actions", async ({ page }) => {
  const rail = page.getByRole("navigation", { name: "Sessions" });
  await rail
    .getByRole("button", { name: /Summarise the repo layout/ })
    .first()
    .click();
  await expect(page.getByRole("textbox", { name: "Message" })).toBeVisible();

  await page.locator("body").press("/");
  await expect(page.getByRole("textbox", { name: "Message" })).toBeFocused();
  await page.keyboard.press("Escape");

  await page.keyboard.press("Alt+KeyH");
  await expect(page.getByRole("slider", { name: "Session timeline" })).toBeVisible();
  await page.keyboard.press("Alt+KeyH");
  await expect(page.getByRole("slider", { name: "Session timeline" })).toHaveCount(0);

  await page.locator("body").press("?");
  await expect(page.getByRole("dialog", { name: "Keyboard shortcuts" })).toBeVisible();
  await page.keyboard.press("Escape");

  await page.keyboard.press("Alt+KeyN");
  await expect(page.getByRole("heading", { name: "New session" })).toBeVisible();
});

test("connection settings are saved in the browser and a wrong server is reported", async ({
  page,
}) => {
  await page.getByRole("button", { name: /^Connection settings/ }).click();
  const dialog = page.getByRole("dialog", { name: "Connection" });
  await expect(dialog.getByLabel("API key")).toHaveAttribute("type", "password");
  await dialog.getByRole("button", { name: "Test connection" }).click();
  await expect(dialog.getByText(/Connected to Singletree/)).toBeVisible();

  await dialog.getByLabel("Server URL").fill("http://127.0.0.1:9");
  await dialog.getByLabel("API key").fill("secret-key");
  await dialog.getByRole("button", { name: "Save" }).click();
  await expect(
    page.getByRole("alert").filter({ hasText: "Could not reach the server" }).first(),
  ).toBeVisible();
  expect(await page.evaluate(() => localStorage.getItem("singletree.connection"))).toContain(
    "secret-key",
  );

  await page.getByRole("button", { name: "Connection", exact: true }).click();
  await dialog.getByLabel("Server URL").fill("");
  await dialog.getByRole("button", { name: "Save" }).click();
  await expect(
    page.getByRole("navigation", { name: "Sessions" }).getByText("Singletree 0.1.0-mock"),
  ).toBeVisible();
});

test("at 390 px the session list is a drawer", async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 });
  const rail = page.getByRole("navigation", { name: "Sessions" });
  await expect(rail).not.toBeInViewport();
  await page.getByRole("button", { name: "Open the session list" }).click();
  await expect(rail).toBeInViewport();
  await rail
    .getByRole("button", { name: /Fix the failing date parser test/ })
    .first()
    .click();
  await expect(rail).not.toBeInViewport();
  await expect(transcript(page).getByText("Run 2: Completed, no checks set")).toBeVisible();
  const overflow = await page.evaluate(
    () => document.documentElement.scrollWidth - window.innerWidth,
  );
  expect(overflow).toBeLessThanOrEqual(0);
});

test("older sessions load on request when there are more than one page", async ({
  page,
  request,
}) => {
  for (let n = 0; n < 104; n += 1) {
    await request.post(`${MOCK}/v1/sessions`, { data: { title: `Batch session ${n}` } });
  }
  await page.reload();
  const rail = page.getByRole("navigation", { name: "Sessions" });
  await expect(rail.getByRole("button", { name: /Batch session 103/ }).first()).toBeVisible();
  await expect(rail.getByRole("button", { name: /Review the auth module/ })).toHaveCount(0);
  await rail.getByRole("button", { name: "Load older sessions" }).click();
  await expect(rail.getByRole("button", { name: /Review the auth module/ }).first()).toBeAttached();
  await expect(rail.getByRole("button", { name: "Load older sessions" })).toHaveCount(0);
});

test("a lost connection is shown as reconnecting, then recovers", async ({ page, request }) => {
  await connectDirect(page);
  await startSession(page, "!slow");
  await expect(transcript(page).getByText(/This is paragraph 2 of/)).toBeVisible();

  await page.route("**/stream*", (route) => route.abort());
  await request.post(`${MOCK}/__mock/drop-streams`);
  await expect(page.getByText(/^Reconnecting/)).toBeVisible();
  await expect(page.getByText(/^Reconnecting, attempt \d+/)).toBeVisible();

  await page.unroute("**/stream*");
  await expect(page.getByText(/^Reconnecting/)).toHaveCount(0, { timeout: 15_000 });
  await expect(transcript(page).getByText("Run 1: Completed, no checks set")).toBeVisible({
    timeout: 30_000,
  });
  await expect(transcript(page).getByText(/This is paragraph 37 of/)).toHaveCount(1);
});

test("a message that could not be sent stays put and can be sent again or discarded", async ({
  page,
}) => {
  const rail = page.getByRole("navigation", { name: "Sessions" });
  await rail
    .getByRole("button", { name: /Summarise the repo layout/ })
    .first()
    .click();
  await expect(page.getByRole("textbox", { name: "Message" })).toBeVisible();

  await page.route("**/messages", (route) => route.abort());
  await send(page, "First try");
  await expect(transcript(page).getByText("Not sent")).toBeVisible();
  await expect(
    transcript(page).getByText("Could not reach the server.", { exact: false }),
  ).toBeVisible();
  await transcript(page).getByRole("button", { name: "Discard" }).click();
  await expect(transcript(page).getByText("First try")).toHaveCount(0);

  await send(page, "Second try");
  await expect(transcript(page).getByText("Not sent")).toBeVisible();
  await page.unroute("**/messages");
  await transcript(page).getByRole("button", { name: "Send again" }).click();
  await expect(transcript(page).getByText("Not sent")).toHaveCount(0);
  await expect(transcript(page).getByText("Run 2: Completed, no checks set")).toBeVisible();
  await expect(transcript(page).getByText("Second try")).toHaveCount(1);
});

test("the rail says when its list is no longer being updated", async ({ page }) => {
  const rail = page.getByRole("navigation", { name: "Sessions" });
  await expect(rail.getByText("Singletree 0.1.0-mock")).toBeVisible();

  await page.route("**/v1/sessions?*", (route) => route.abort());
  await expect(
    rail.getByText(/This list is not being updated: Could not reach the server/),
  ).toBeVisible({
    timeout: 12_000,
  });
  await expect(rail.getByText("Not connected")).toBeVisible();
  await expect(
    rail.getByRole("button", { name: /Fix the failing date parser test/ }).first(),
  ).toBeVisible();

  await page.unroute("**/v1/sessions?*");
  await expect(rail.getByText(/This list is not being updated/)).toHaveCount(0, {
    timeout: 12_000,
  });
  await expect(rail.getByText("Singletree 0.1.0-mock")).toBeVisible();
});

test("a point where the workspace was not recorded says so and cannot be forked", async ({
  page,
}) => {
  // The mock, like the server, does not snapshot a workspace over its size limit.
  await startSession(page, `!tool write_file {"path":"big.txt","content":"${"x".repeat(55_000)}"}`);
  await expect(transcript(page).getByText("Run 1: Completed, no checks set")).toBeVisible();
  await page.getByRole("button", { name: "Timeline" }).click();

  const workspace = page.getByRole("complementary", { name: "Workspace" });
  const timeline = page.getByRole("region", { name: "Timeline" });
  const why = "it is over the snapshot size limit";

  // At the head the panel still lists the files as they are now, and says what is missing.
  await expect(workspace.getByText(/Current files\. Not recorded at event \d+/)).toBeVisible();
  await expect(
    workspace.getByText(new RegExp(`was not recorded at event \\d+: ${why}`)),
  ).toBeVisible();
  await expect(workspace.getByRole("button", { name: /big\.txt/ })).toBeVisible();
  await expect(timeline.getByRole("button", { name: /^Fork from here/ })).toBeDisabled();
  await expect(timeline.getByText(/so a fork cannot start here/)).toBeVisible();

  await transcript(page)
    .getByRole("button", { name: /^Write big\.txt/ })
    .click();
  await expect(
    transcript(page).getByText(`The workspace was not recorded after this call: ${why}.`),
  ).toBeVisible();

  // In the past, at that point, no older snapshot stands in for it.
  await transcript(page).getByRole("button", { name: "Step 1.1", exact: true }).click();
  await expect(page.getByText(/Viewing step 1\.1/)).toBeVisible();
  await expect(timeline.getByText(`Workspace not recorded: ${why}`)).toBeVisible();
  await expect(workspace.getByText(/^Not recorded at event \d+$/)).toBeVisible();
  await expect(workspace.getByText("Nothing was recorded before it either.")).toBeVisible();
  await expect(workspace.getByRole("button", { name: /big\.txt/ })).toHaveCount(0);
  await expect(timeline.getByRole("button", { name: /^Fork from here/ })).toBeDisabled();
});

test("a fork the server refuses for an unrecorded workspace is explained", async ({ page }) => {
  const rail = page.getByRole("navigation", { name: "Sessions" });
  await rail
    .getByRole("button", { name: /Summarise the repo layout/ })
    .first()
    .click();
  await page.getByRole("button", { name: "Timeline" }).click();
  await page.route("**/fork", (route) =>
    route.fulfill({
      status: 409,
      contentType: "application/json",
      body: JSON.stringify({
        error: {
          kind: "workspace_not_recorded",
          message: "the workspace was not recorded at event 9",
        },
      }),
    }),
  );
  const timeline = page.getByRole("region", { name: "Timeline" });
  await timeline.getByRole("button", { name: /^Fork from here/ }).click();
  const why =
    "The workspace was not recorded at that point, so a fork cannot start there. Fork from another step.";
  await expect(timeline.getByText(why)).toBeVisible();
  await expect(page.getByRole("alert")).toHaveText(why);
});

test("a busy server is waited for quietly and the message still goes through", async ({
  page,
  request,
}) => {
  const rail = page.getByRole("navigation", { name: "Sessions" });
  await rail
    .getByRole("button", { name: /Summarise the repo layout/ })
    .first()
    .click();
  await expect(page.getByRole("textbox", { name: "Message" })).toBeVisible();

  await request.post(`${MOCK}/__mock/overload`, {
    data: { count: 2, retry_after: 1, path: "/messages" },
  });
  await send(page, "Are you there?");
  await expect(transcript(page).getByText("The server is busy, retrying")).toBeVisible();
  await expect(rail.getByText("The server is busy, retrying")).toBeVisible();
  await expect(transcript(page).getByText("Not sent")).toHaveCount(0);

  await expect(transcript(page).getByText("Run 2: Completed, no checks set")).toBeVisible();
  await expect(transcript(page).getByText("The server is busy, retrying")).toHaveCount(0);
  await expect(rail.getByText("Singletree 0.1.0-mock")).toBeVisible();
});
