// Sub-agents: the switch that offers them, a delegation as one line of the work that opens to
// what the sub-agent did, and a sub-agent at work: its approvals and the way to stop it.

import {
  expect,
  filesButton,
  holdAnswers,
  messageBox,
  openApp,
  openSession,
  runEnded,
  said,
  sendButton,
  startSession,
  stopButton,
  test,
  thread,
  tool,
} from "./util";

test.beforeEach(async ({ page, mock }) => {
  await openApp(page, mock);
});

test("a delegation is one line of the work that opens to the task, the sub-agent's steps and its answer @core", async ({
  page,
  mock,
}) => {
  await page.request.post(`${mock}/__mock/delegation`);
  await page.reload();
  await openSession(page, "Which date formats are tested?");

  const log = thread(page);
  await log.getByRole("button", { name: /^Delegated a task/ }).click();
  const delegation = log.getByRole("button", { name: /^Delegated “Read src\/dates\.py/ });
  await expect(log.getByRole("button", { name: /^Read src\/dates\.py/ })).toHaveCount(0);
  await delegation.click();

  await expect(log.getByText(/^Read src\/dates\.py and tests\/test_dates\.py\. Say/)).toBeVisible();
  await expect(log.getByText(/reads ISO dates and slashed dates/)).toBeVisible();
  const fork = log.getByRole("button", { name: "Fork from this step" });
  await expect(fork).toHaveCount(1);

  // A step of the sub-agent has its files to show and is no point to go on from.
  const read = log.getByRole("button", { name: /^Read src\/dates\.py \d/ });
  await read.click();
  await expect(read).toHaveAttribute("aria-expanded", "true");
  await expect(log.getByRole("button", { name: "Files at this step" })).toHaveCount(2);
  await expect(fork).toHaveCount(1);
});

test("a sub-agent asks for approval as a sub-agent, and what it wrote counts for the run @core", async ({
  page,
}) => {
  const write = tool("write_file", { path: "gate.txt", content: "open\n" });
  const task = `${write}\n!say Wrote the gate.`;
  await startSession(page, `${tool("delegate", { task })}\n!say All done.`, {
    permission: "Ask first",
    subagents: true,
  });

  const card = page.getByRole("region", { name: "Allow writing this file?" });
  await expect(card).toContainText("A sub-agent is asking.");
  const log = thread(page);
  const status = log.getByRole("button", { name: /^Sub-agent: waiting for you step 1/ });
  await status.click();
  await expect(
    log.getByRole("button", { name: /^Delegating “.* needs your approval/ }),
  ).toBeVisible();

  await card.getByRole("button", { name: "Allow", exact: true }).click();
  await expect(said(page, "All done.")).toBeVisible();
  await runEnded(page);
  await expect(filesButton(page)).toHaveAccessibleName("Files 1 changed");
  await expect(log.getByRole("button", { name: /^Delegated a task/ })).toBeVisible();
});

test("stopping a run stops its sub-agent", async ({ page, mock }) => {
  await holdAnswers(page, mock, 3);
  await startSession(page, tool("delegate", { task: "!slow" }), { subagents: true });

  const log = thread(page);
  await expect(log.getByRole("button", { name: /^Sub-agent: writing/ })).toBeVisible();
  await stopButton(page).click();
  await runEnded(page);

  await expect(log.getByText("The run was stopped.")).toBeVisible();
  await log.getByRole("button", { name: /^Delegated a task/ }).click();
  await expect(log.getByRole("button", { name: /^Delegated “!slow” stopped/ })).toBeVisible();
});

test("sub-agents are off until a new session asks for them", async ({ page }) => {
  await page.getByRole("button", { name: "Session settings" }).click();
  const settings = page.getByRole("dialog", { name: "Session settings" });
  const offer = settings.getByRole("switch", { name: /^Sub-agents/ });
  await expect(offer).not.toBeChecked();
  await offer.check();
  await page.keyboard.press("Escape");

  const created = page.waitForRequest(
    (request) => request.method() === "POST" && request.url().endsWith("/v1/sessions"),
  );
  await messageBox(page).fill("Look around");
  await sendButton(page).click();
  expect((await created).postDataJSON().config.features).toEqual({ subagents: true });
});
