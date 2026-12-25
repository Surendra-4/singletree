// The main flows against a real Singletree server driven by its scripted model backend.
// The server needs two endpoints: "default" (fast) and "slow" (scripted:5tps).

import { expect, test } from "@playwright/test";
import { runEnded, send, startSession, transcript, words } from "../util";

const DONE = "Completed, no checks set";

test("a session is created, the answer streams, and a write shows as a row with a diff", async ({
  page,
}) => {
  await startSession(page, `!say ${words(30)}`, { model: "slow" });

  // The run opens with the harness's own workspace listing.
  await expect(transcript(page).getByRole("button", { name: /^List.*harness/ })).toBeVisible();

  // Text arrives in pieces before the model call ends.
  const streaming = page.locator(".step.is-streaming .md");
  await expect(streaming).toContainText("w3");
  expect(await streaming.innerText()).not.toContain("w30");
  await expect(runEnded(page, 1, DONE)).toBeVisible({ timeout: 30_000 });
  await expect(transcript(page).getByText(words(30), { exact: true })).toBeVisible();
  await expect(page.locator(".step.is-streaming")).toHaveCount(0);

  await send(page, '!tool write_file {"path":"notes.txt","content":"v1"}');
  await expect(runEnded(page, 2, DONE)).toBeVisible({ timeout: 30_000 });
  const write = transcript(page).getByRole("button", { name: /^Write notes\.txt/ });
  await write.click();
  await expect(transcript(page).getByRole("heading", { name: "Content written" })).toBeVisible();
  await expect(
    transcript(page).getByRole("figure", { name: /Diff: 1 added, 0 removed/ }),
  ).toContainText("v1");
  await expect(
    transcript(page).getByText("Done. The tool returned: Wrote notes.txt (1 line)."),
  ).toBeVisible();

  // The footer carries what the run cost.
  const footer = page.locator(".runfoot").last();
  await expect(footer).toContainText("Steps");
  await expect(footer).toContainText("First token");
});

test("in ask mode a call can be allowed once, allowed for the session, or denied", async ({
  page,
}) => {
  await startSession(page, '!tool write_file {"path":"a.txt","content":"one"}', {
    permission: "Ask",
  });
  const waiting = page.getByText("Waiting for your approval.");

  await expect(waiting).toBeVisible();
  await expect(page.getByText("Waiting for your approval", { exact: true })).toBeVisible();
  await page.getByRole("button", { name: "Allow once" }).click();
  await expect(runEnded(page, 1, DONE)).toBeVisible();
  await expect(transcript(page).getByRole("button", { name: /^Write a\.txt/ })).not.toContainText(
    "denied",
  );

  // Once was once: the next write asks again.
  await send(page, '!tool write_file {"path":"b.txt","content":"two"}');
  await expect(waiting).toBeVisible();
  await page.getByRole("button", { name: "Allow for this session" }).click();
  await expect(runEnded(page, 2, DONE)).toBeVisible();

  // The grant covers later calls of that tool.
  await send(page, '!tool write_file {"path":"c.txt","content":"three"}');
  await expect(runEnded(page, 3, DONE)).toBeVisible();
  await expect(waiting).toHaveCount(0);
  await expect(
    transcript(page).getByText("Done. The tool returned: Wrote c.txt (1 line)."),
  ).toBeVisible();

  // Another tool still asks, and a denial is shown on its row.
  await send(page, '!tool run {"command":"echo hi"}');
  await expect(waiting).toBeVisible();
  await page.getByRole("button", { name: "Deny" }).click();
  await expect(
    transcript(page).getByRole("button", { name: /^Run echo hi.*denied/ }),
  ).toBeVisible();
  await expect(page.locator(".runfoot").nth(3)).toContainText("Run 4:");
  await expect(waiting).toHaveCount(0);
});

test("stop ends a run while the answer is still arriving", async ({ page }) => {
  await startSession(page, `!say ${words(200)}`, { model: "slow" });
  await expect(page.locator(".step.is-streaming .md")).toContainText("w4");
  await page.getByRole("button", { name: "Stop", exact: true }).click();
  await expect(runEnded(page, 1, "Stopped")).toBeVisible();
  await expect(transcript(page).getByText("Stopped before it finished.")).toBeVisible();
  await expect(page.getByRole("button", { name: "Stop", exact: true })).toHaveCount(0);
  await expect(page.locator(".step.is-streaming")).toHaveCount(0);
  // What had streamed stays on screen.
  await expect(transcript(page).getByText(/^w1 w2 w3/)).toBeVisible();
});

test("a queued message is delivered after the turn, at the next step, or by interrupting", async ({
  page,
}) => {
  // After this turn: it waits for the run to end and opens the next one.
  await startSession(page, `!say ${words(25)}`, { model: "slow" });
  await expect(page.locator(".step.is-streaming .md")).toContainText("w2");
  await send(page, "!say second answer");
  await expect(transcript(page).getByText("Goes to the model after this turn")).toBeVisible();
  await expect(runEnded(page, 1, DONE)).toBeVisible({ timeout: 30_000 });
  await expect(runEnded(page, 2, DONE)).toBeVisible({ timeout: 30_000 });
  await expect(transcript(page).getByText("Goes to the model after this turn")).toHaveCount(0);
  await expect(transcript(page).getByRole("button", { name: "Run 2", exact: true })).toBeVisible();
  await expect(transcript(page).getByText("second answer", { exact: true })).toBeVisible();

  // At the next step: handed over between two model calls of the same run.
  // (The call's own JSON takes the slow model several seconds to write, which is the window.)
  await send(page, `!tool write_file {"path":"long.txt","content":"${words(40)}"}`);
  await expect(page.getByRole("button", { name: "Stop", exact: true })).toBeVisible();
  await send(page, "Use tabs in that file", "At the next step");
  await expect(transcript(page).getByText("Delivered at the next step")).toBeVisible({
    timeout: 30_000,
  });
  await expect(runEnded(page, 3, DONE)).toBeVisible({ timeout: 30_000 });
  // It went in between the run's two model calls, not as a run of its own. (The scripted model
  // does not act on it: in the JSON protocol it arrives merged with the tool result.)
  const third = page.locator(".runfoot", { hasText: "Run 3:" });
  await expect(third).toContainText(/Steps\s*2/);
  await expect(transcript(page).getByRole("button", { name: "Run 4", exact: true })).toHaveCount(0);

  // Interrupt: the model call in flight is cut off and the message goes in at once.
  await send(page, `!say ${words(200)}`);
  await expect(page.locator(".step.is-streaming .md")).toContainText("w3");
  await send(page, "Stop, a summary is enough", "Interrupt now");
  await expect(transcript(page).getByText("Interrupted by your message.")).toBeVisible();
  await expect(transcript(page).getByText("Interrupted the model")).toBeVisible();
  // The model is called again within the same run. End the run through the API rather than
  // wait for the script: the server ignores a cancel when nothing is in progress.
  const sessionId = decodeURIComponent(new URL(page.url()).hash.replace("#/s/", ""));
  expect((await page.request.post(`/v1/sessions/${sessionId}/cancel`)).status()).toBe(202);
  await expect(transcript(page).getByText(/^Run 4: /)).toBeVisible({ timeout: 30_000 });
});

test("the timeline shows the workspace as of a snapshot, and a fork continues from there", async ({
  page,
}) => {
  await startSession(page, '!tool write_file {"path":"notes.txt","content":"v1\\n"}');
  await expect(runEnded(page, 1, DONE)).toBeVisible();
  await send(page, '!tool write_file {"path":"notes.txt","content":"v2 with more\\n"}');
  await expect(runEnded(page, 2, DONE)).toBeVisible();

  await page.getByRole("button", { name: "Timeline" }).click();
  const writes = transcript(page).getByRole("button", { name: /^Write notes\.txt/ });
  const workspace = page.getByRole("complementary", { name: "Workspace" });

  // At the head the panel shows the latest snapshot and what it changed.
  await workspace.getByRole("tab", { name: /Changes/ }).click();
  await workspace.getByRole("button", { name: /Modified notes\.txt/ }).click();
  await expect(workspace.getByRole("figure", { name: /Diff: 1 added, 1 removed/ })).toContainText(
    "v2 with more",
  );
  await workspace.getByRole("tab", { name: "Files" }).click();

  // Back at the first write, the file is as it was then.
  await writes.first().click();
  await transcript(page)
    .getByRole("button", { name: "Show the workspace after this call" })
    .click();
  await expect(page.getByText(/Viewing step 1\.1, event \d+ of \d+/)).toBeVisible();
  await expect(runEnded(page, 2, DONE)).toHaveCount(0);
  await expect(page.getByRole("textbox", { name: "Message" })).toHaveCount(0);
  // The file chosen above stays selected, now read from the earlier snapshot.
  await expect(workspace.locator(".code")).toHaveText(/^v1\s*$/);

  // The slider moves by events and folds the transcript at each.
  const slider = page.getByRole("slider", { name: "Session timeline" });
  await slider.fill("4");
  await expect(page.getByText(/Viewing run 1, event 4 of/)).toBeVisible();
  await expect(writes).toHaveCount(0);

  // Fork from step 1.2, the end of run 1: the new session has that run only and can go on.
  await page.getByRole("button", { name: "Back to latest" }).click();
  await transcript(page).getByRole("button", { name: "Step 1.2", exact: true }).click();
  await expect(page.getByText(/Viewing step 1\.2, event 16 of 28/)).toBeVisible();
  const parentUrl = page.url();
  await page.getByRole("button", { name: /^Fork from here/ }).click();
  await expect(page).not.toHaveURL(parentUrl);
  await expect(page.getByTitle(/Forked from another session at its event/)).toBeVisible();
  await expect(transcript(page).getByText(/Forked here from another session/)).toBeVisible();
  await expect(transcript(page).getByText("v2 with more")).toHaveCount(0);

  await send(page, '!tool read_file {"path":"notes.txt"}');
  await expect(transcript(page).getByText(/Done\. The tool returned:.*v1/)).toBeVisible({
    timeout: 30_000,
  });
  await send(page, "!say said in the fork");
  await expect(transcript(page).getByText("said in the fork", { exact: true })).toBeVisible();
});

test("a page reloaded in the middle of a run picks the answer up without a gap", async ({
  page,
}) => {
  await startSession(page, `!say ${words(60)}`, { model: "slow" });
  const streaming = page.locator(".step.is-streaming .md");
  await expect(streaming).toContainText("w8");
  await page.reload();

  // What the model had already said is there again, in order, and more keeps arriving.
  await expect(streaming).toContainText("w10");
  const seen = (await streaming.innerText()).trim().split(/\s+/);
  expect(seen.length).toBeGreaterThan(9);
  expect(seen).toEqual(words(seen.length).split(" "));
  expect(seen.length).toBeLessThan(60);

  await expect(runEnded(page, 1, DONE)).toBeVisible({ timeout: 30_000 });
  await expect(transcript(page).getByText(words(60), { exact: true })).toHaveCount(1);
});

test("with API keys: a missing key and a wrong key are refused plainly, the right key works", async ({
  page,
}) => {
  const keyUrl = process.env.KEY_UI_URL;
  const key = process.env.SINGLETREE_KEY;
  test.skip(
    !keyUrl || !key,
    "set KEY_UI_URL and SINGLETREE_KEY to run against a server with auth = api_key",
  );

  await page.goto(`${keyUrl}/#/new`);
  const refused = page.getByRole("alert").filter({ hasText: "The server refused the API key" });
  await expect(refused.first()).toBeVisible();
  await expect(
    page.getByRole("navigation", { name: "Sessions" }).getByText("Not connected"),
  ).toBeVisible();

  await page.getByRole("button", { name: "Connection", exact: true }).click();
  const dialog = page.getByRole("dialog", { name: "Connection" });
  await dialog.getByLabel("API key").fill("st_this_is_not_a_key");
  await dialog.getByRole("button", { name: "Test connection" }).click();
  await expect(
    dialog.getByText("The server refused the API key. Check it in Connection."),
  ).toBeVisible();
  await dialog.getByRole("button", { name: "Save" }).click();
  await expect(refused.first()).toBeVisible();

  await page.getByRole("button", { name: "Connection", exact: true }).click();
  await dialog.getByLabel("API key").fill(key ?? "");
  await dialog.getByRole("button", { name: "Test connection" }).click();
  await expect(dialog.getByText(/Connected to Singletree .*key accepted/)).toBeVisible();
  await dialog.getByRole("button", { name: "Save" }).click();
  await expect(refused).toHaveCount(0);
  await expect(
    page.getByRole("navigation", { name: "Sessions" }).getByText(/^Singletree \d/),
  ).toBeVisible();

  // The key rides on every call, the stream included.
  await page.getByRole("textbox", { name: "Task for the agent" }).fill("!say hello with a key");
  await page.getByRole("button", { name: "Start session" }).click();
  await expect(transcript(page).getByText("hello with a key", { exact: true })).toBeVisible();
  await expect(runEnded(page, 1, DONE)).toBeVisible();
});

test("a workspace too large to snapshot is marked as not recorded and cannot be forked", async ({
  page,
}) => {
  const tinyUrl = process.env.TINY_UI_URL;
  test.skip(!tinyUrl, "set TINY_UI_URL to a server whose sandbox.snapshot_max_mb is 0");
  const why = "it is over the snapshot size limit";

  await page.goto(`${tinyUrl}/#/new`);
  await page
    .getByRole("textbox", { name: "Task for the agent" })
    .fill('!tool write_file {"path":"notes.txt","content":"v1"}');
  await page.getByRole("button", { name: "Start session" }).click();
  await expect(runEnded(page, 1, DONE)).toBeVisible();
  await page.getByRole("button", { name: "Timeline" }).click();

  const workspace = page.getByRole("complementary", { name: "Workspace" });
  const timeline = page.getByRole("region", { name: "Timeline" });
  const fork = timeline.getByRole("button", { name: /^Fork from here/ });

  // At the head: the files as they are now, and a plain statement of what is missing.
  await expect(workspace.getByText("Current files. Not recorded at event 13")).toBeVisible();
  await expect(
    workspace.getByText(`The workspace was not recorded at event 13: ${why}.`, { exact: false }),
  ).toBeVisible();
  await expect(workspace.getByRole("button", { name: /notes\.txt/ })).toBeVisible();
  await expect(fork).toBeDisabled();
  await expect(timeline.getByText(/so a fork cannot start here/)).toBeVisible();

  await transcript(page)
    .getByRole("button", { name: /^Write notes\.txt/ })
    .click();
  await expect(
    transcript(page).getByText(`The workspace was not recorded after this call: ${why}.`),
  ).toBeVisible();

  // At that point in the past: the marker says why, and no older state stands in for it.
  await transcript(page).getByRole("button", { name: "Step 1.1", exact: true }).click();
  await expect(page.getByText("Viewing step 1.1, event 13 of 16")).toBeVisible();
  await expect(timeline.getByText(`Workspace not recorded: ${why}`)).toBeVisible();
  await expect(workspace.getByText("Not recorded at event 13", { exact: true })).toBeVisible();
  await expect(workspace.getByText("Nothing was recorded before it either.")).toBeVisible();
  await expect(workspace.getByRole("button", { name: /notes\.txt/ })).toHaveCount(0);
  await expect(fork).toBeDisabled();

  // The server agrees with the disabled control.
  const sessionId = decodeURIComponent(new URL(page.url()).hash.replace("#/s/", ""));
  const refused = await page.request.post(`${tinyUrl}/v1/sessions/${sessionId}/fork`, {
    data: { at_seq: 13 },
  });
  expect(refused.status()).toBe(409);
  expect(((await refused.json()) as { error: { kind: string } }).error.kind).toBe(
    "workspace_not_recorded",
  );
});

test("the bundled page runs under the server's content security policy", async ({ page }) => {
  const violations: string[] = [];
  page.on("console", (message) => {
    if (/Content Security Policy|Refused to/i.test(message.text())) violations.push(message.text());
  });
  await page.goto("/#/new");
  await expect(page.getByRole("heading", { name: "New session" })).toBeVisible();
  await page.evaluate(() => document.fonts.ready);
  expect(await page.evaluate(() => document.fonts.check('14px "Go"'))).toBe(true);
  expect(violations).toEqual([]);
});
