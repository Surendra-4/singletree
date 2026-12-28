// The admin page at /admin: signing in by a link, and what the dashboard shows. The mock's users
// and numbers follow from the time it is seeded at, which each test fixes.

import type { Page } from "@playwright/test";
import { completion } from "../src/admin/shape";
import type { Overview, Series } from "../src/admin/types";
import { formatCount, formatShare } from "../src/admin/words";
import { formatTokens } from "../src/format";
import { expect, expectNoSidewaysScroll, tabTo, test } from "./util";

const NOW = new Date("2026-06-10T12:00:00Z");
const LINK = "/admin#code=mock-code";

const title = (page: Page, name: string) =>
  page.getByRole("heading", { level: 1, name, exact: true });
const usersList = (page: Page) => page.getByRole("region", { name: "Users" });
const userRows = (page: Page) => usersList(page).getByRole("table").getByRole("row");
const trends = (page: Page) => page.getByRole("region", { name: "Over time" });
const person = (page: Page, name: string) =>
  page.getByRole("button", { name: `Open ${name}`, exact: true });
const detail = (page: Page, name: string) => page.getByRole("dialog", { name });
const signOut = (page: Page) => page.getByRole("button", { name: "Sign out" });
const value = (page: Page, label: string) =>
  page
    .locator(".tile")
    .filter({ has: page.getByText(label, { exact: true }) })
    .locator(".value");

/** Change what the mock's admin routes answer. */
const change = async (page: Page, mock: string, directive: Record<string, unknown>) =>
  (await page.request.post(`${mock}/__mock/admin`, { data: directive })).json();

/** A mock seeded at a fixed time, with `directive` applied, and a page that shows that time. */
async function seed(page: Page, mock: string, directive: Record<string, unknown> = {}) {
  await page.clock.setFixedTime(NOW);
  await page.request.post(`${mock}/__mock/reset`, { data: { now: NOW.getTime() } });
  await change(page, mock, directive);
}

/** Sign in by the link and wait for the dashboard with its users. */
async function signIn(page: Page, mock: string, directive: Record<string, unknown> = {}) {
  await seed(page, mock, directive);
  await page.goto(LINK);
  await expect(usersList(page)).toBeVisible();
}

/** What the mock itself answers on `path`, read with a token of its own. */
async function fromServer<T>(page: Page, mock: string, path: string): Promise<T> {
  const { token } = await change(page, mock, { token: true });
  const answer = await page.request.get(`${mock}${path}`, {
    headers: { Authorization: `Bearer ${token}` },
  });
  return answer.json();
}

const stored = (page: Page) => page.evaluate(() => localStorage.getItem("singletree.admin"));

test("a sign-in link opens the dashboard and leaves no code in the address @core", async ({
  page,
  mock,
}) => {
  const asked: string[] = [];
  page.on("request", (request) => {
    if (request.url().includes("/v1/admin/login")) asked.push(request.url());
  });
  await signIn(page, mock);

  await expect(page).toHaveURL(/\/admin$/);
  await expect(title(page, "Singletree Admin")).toBeVisible();
  await expect(page.getByText("owner@example.com")).toBeVisible();
  await expect(signOut(page)).toBeVisible();
  expect(await stored(page)).toContain("adm_");

  // The session is kept, so another visit needs no link and spends no code.
  await page.reload();
  await expect(usersList(page)).toBeVisible();
  expect(asked).toHaveLength(1);
});

test("without a link the page says what it is and how to make one @core", async ({
  page,
  mock,
}) => {
  await seed(page, mock);
  await page.goto("/admin");
  await expect(title(page, "Admin")).toBeVisible();
  await expect(page.getByText("singletree admin link <your address>")).toBeVisible();
});

test("a link that does not work says so, and offers the dashboard to who is signed in", async ({
  page,
  mock,
}) => {
  await seed(page, mock);
  await page.goto("/admin#code=wrong");
  await expect(title(page, "That sign-in link does not work")).toBeVisible();
  await expect(page).toHaveURL(/\/admin$/);
  await expect(page.getByRole("button", { name: "Go to the dashboard" })).toHaveCount(0);

  await page.goto(LINK);
  await expect(usersList(page)).toBeVisible();
  // The same link again, in the same tab: the code has been used.
  await page.goto(LINK);
  await expect(title(page, "That sign-in link does not work")).toBeVisible();
  await page.getByRole("button", { name: "Go to the dashboard" }).click();
  await expect(usersList(page)).toBeVisible();
});

test("after too many tries the page says how long to wait", async ({ page, mock }) => {
  await seed(page, mock, { throttle: 120 });
  await page.goto(LINK);
  await expect(title(page, "Too many tries")).toBeVisible();
  await expect(page.getByRole("alert")).toContainText("Try again in 2 minutes.");

  await change(page, mock, { throttle: 0 });
  await page.getByRole("button", { name: "Try again" }).click();
  await expect(usersList(page)).toBeVisible();
});

test("a server whose admin page is off says so", async ({ page, mock }) => {
  await seed(page, mock, { off: true });
  await page.goto(LINK);
  await expect(title(page, "The admin page is not turned on")).toBeVisible();
});

test("a server that cannot be reached is tried again with the same link", async ({
  page,
  mock,
}) => {
  await seed(page, mock);
  await page.route("**/v1/admin/login", (route) => route.abort());
  await page.goto(LINK);
  await expect(title(page, "The server cannot be reached")).toBeVisible();

  await page.unroute("**/v1/admin/login");
  await page.getByRole("button", { name: "Try again" }).click();
  await expect(usersList(page)).toBeVisible();
});

test("a sign-in that ends while the page is open goes back to the start @core", async ({
  page,
  mock,
}) => {
  await signIn(page, mock);
  await change(page, mock, { end_sessions: true });
  // The next reading of the numbers is refused, within five seconds.
  await expect(title(page, "Your sign-in has ended")).toBeVisible({ timeout: 30_000 });
  expect(await stored(page)).toBeNull();
});

test("signing out ends the session here and on the server", async ({ page, mock }) => {
  await signIn(page, mock);
  await signOut(page).click();
  await expect(title(page, "You are signed out")).toBeVisible();
  expect(await stored(page)).toBeNull();
  await page.reload();
  await expect(title(page, "Admin")).toBeVisible();
});

test("the headline numbers are the server's @core", async ({ page, mock }) => {
  await signIn(page, mock);
  const { users, today, sessions } = await fromServer<Overview>(page, mock, "/v1/admin/overview");
  const { days } = await fromServer<Series>(page, mock, "/v1/admin/series?days=30");
  const done = completion(days);
  expect(users.total).toBe(42);

  const shown: [string, string][] = [
    ["Users", formatCount(users.total)],
    ["Active today", formatCount(users.active_today)],
    ["Active in 7 days", formatCount(users.active_7d)],
    ["Active in 30 days", formatCount(users.active_30d)],
    ["Active now", formatCount(users.active_now)],
    ["Runs today", formatCount(today.runs)],
    ["Tokens today", formatTokens(today.prompt_tokens + today.completion_tokens)],
    ["Completed, 30 days", formatShare(done.completed, done.ended)],
  ];
  for (const [label, number] of shown) await expect(value(page, label)).toHaveText(number);
  await expect(
    page.getByText(`${sessions.running} sessions running, ${sessions.queued} queued`),
  ).toBeVisible();
  await expect(page.getByText("Days are in UTC.")).toBeVisible();
});

test("the numbers follow the server by themselves", async ({ page, mock }) => {
  await signIn(page, mock);
  const runs = value(page, "Runs today");
  const before = Number(await runs.textContent());
  await change(page, mock, { add_run: true });
  await expect(runs).toHaveText(String(before + 1), { timeout: 30_000 });
});

test("numbers that cannot be read again stay, and are said to be old", async ({ page, mock }) => {
  await signIn(page, mock);
  const shown = await value(page, "Runs today").textContent();
  await page.route("**/v1/admin/overview", (route) => route.abort());
  await expect(page.getByText(/^Not updating: the latest numbers/)).toBeVisible({
    timeout: 30_000,
  });
  await expect(value(page, "Runs today")).toHaveText(shown ?? "");

  await page.unroute("**/v1/admin/overview");
  await page.getByRole("button", { name: "Try now" }).click();
  await expect(page.getByText(/^Not updating/)).toHaveCount(0);
});

test("the range changes every chart and the share of runs that completed", async ({
  page,
  mock,
}) => {
  await signIn(page, mock);
  const table = (name: string) => trends(page).getByRole("table", { name });
  await expect(table("Active users per day").getByRole("row")).toHaveCount(31);

  await trends(page).getByRole("radio", { name: "7 days" }).check();
  for (const name of ["Active users per day", "Runs per day, by how they ended"]) {
    await expect(table(name).getByRole("row")).toHaveCount(8);
  }
  await expect(value(page, "Completed, 7 days")).toBeVisible();

  await trends(page).getByRole("radio", { name: "90 days" }).check();
  await expect(table("New users per day").getByRole("row")).toHaveCount(91);
});

test("a chart says what a day held under the pointer and from the keyboard", async ({
  page,
  mock,
}) => {
  await signIn(page, mock);
  const chart = trends(page).locator(".chart").nth(2);
  const reading = chart.locator(".tip");
  await chart.locator(".plot").hover({ position: { x: 200, y: 60 } });
  await expect(reading).toContainText("Completed");
  await page.mouse.move(0, 0);
  await expect(reading).toHaveCount(0);

  const days = page.getByRole("slider", { name: "Active users per day, day by day" });
  await tabTo(page, days);
  await expect(trends(page).locator(".chart").first().locator(".tip")).toContainText("Wed 10 Jun");
  await page.keyboard.press("ArrowLeft");
  await expect(days).toHaveAttribute("aria-valuetext", /^Tue 9 Jun: Active users \d+$/);
  await page.keyboard.press("Home");
  await expect(days).toHaveAttribute("aria-valuetext", /^Tue 12 May/);
  await page.keyboard.press("Escape");
  await expect(trends(page).locator(".tip")).toHaveCount(0);
});

test("a kind of run can be taken out of the chart, so that the others show", async ({
  page,
  mock,
}) => {
  await signIn(page, mock);
  const chart = trends(page).locator(".chart").nth(2);
  const completed = chart.getByRole("button", { name: /^Completed/ });
  await expect(chart.locator('[data-kind="completed"]').first()).toBeAttached();
  await completed.click();
  await expect(completed).toHaveAttribute("aria-pressed", "false");
  await expect(chart.locator('[data-kind="completed"]')).toHaveCount(0);
  await expect(chart.locator('[data-kind="stalled"]').first()).toBeAttached();
});

test("the users are searched, sorted and read a page at a time @core", async ({ page, mock }) => {
  await signIn(page, mock);
  const list = usersList(page);
  await expect(userRows(page)).toHaveCount(26);
  await expect(list.getByText("25 of 42 shown")).toBeVisible();
  await list.getByRole("button", { name: "Load more" }).click();
  await expect(userRows(page)).toHaveCount(43);
  await expect(list.getByRole("button", { name: "Load more" })).toHaveCount(0);

  const search = list.getByRole("searchbox", { name: "Search users by name or email" });
  await search.fill("MINA.VOSS@");
  await expect(userRows(page)).toHaveCount(2);
  await expect(list.getByText("1 of 42", { exact: true })).toBeVisible();
  await search.fill("nobody at all");
  await expect(list.getByText("No user matches “nobody at all”.")).toBeVisible();
  await search.fill("");
  await expect(userRows(page)).toHaveCount(26);

  const name = list.getByRole("button", { name: "Name", exact: true });
  const first = userRows(page).nth(1);
  await name.click();
  await expect(first).toContainText("Aisha Varma");
  await expect(list.getByRole("columnheader", { name: "Name" })).toHaveAttribute(
    "aria-sort",
    "ascending",
  );
  await name.click();
  await expect(first).toContainText("Zara Mboyo");
});

test("a user opens beside the list with their keys and their 30 days", async ({ page, mock }) => {
  await signIn(page, mock);
  await usersList(page).getByRole("searchbox").fill("mina");
  await expect(userRows(page)).toHaveCount(2);
  const row = person(page, "Mina Voss").last();
  await row.click();

  const panel = detail(page, "Mina Voss");
  await expect(panel.getByText("mina.voss@example.com")).toBeVisible();
  await expect(panel.getByRole("heading", { name: "API keys" })).toBeVisible();
  await expect(panel.getByText("laptop")).toBeVisible();
  await expect(
    panel.getByRole("table", { name: "Runs per day, last 30 days" }).getByRole("row"),
  ).toHaveCount(31);
  await expect(panel.getByText(/of 500k/)).toBeVisible();

  await page.keyboard.press("Escape");
  await expect(panel).toHaveCount(0);
  await expect(row).toBeFocused();
});

test("today is set against the daily limit, and says when the limit is near", async ({
  page,
  mock,
}) => {
  await signIn(page, mock);
  const { live } = await fromServer<Overview>(page, mock, "/v1/admin/overview");
  const busiest = live[0]?.user_name ?? "";
  await page
    .getByRole("region", { name: "Right now" })
    .getByRole("button", { name: `Open ${busiest}` })
    .click();
  const panel = detail(page, busiest);
  await expect(panel.getByText(/near the limit|at the limit/)).toBeVisible();
  await panel.getByRole("button", { name: "Close" }).click();
  await expect(panel).toHaveCount(0);
});

test("a user who is gone by the time they are opened is said to be gone", async ({
  page,
  mock,
}) => {
  await signIn(page, mock);
  await usersList(page).getByRole("searchbox").fill("mina");
  await expect(userRows(page)).toHaveCount(2);
  await change(page, mock, { retire: "ten_001" });
  await person(page, "Mina Voss").last().click();
  await expect(page.getByRole("dialog")).toContainText("This user no longer exists.");
});

test("the keyboard goes through the range, the table and a user's panel", async ({
  page,
  mock,
}) => {
  await signIn(page, mock);
  const thirty = trends(page).getByRole("radio", { name: "30 days" });
  await tabTo(page, thirty);
  await page.keyboard.press("ArrowLeft");
  await expect(trends(page).getByRole("radio", { name: "7 days" })).toBeChecked();
  await expect(value(page, "Completed, 7 days")).toBeVisible();

  const sort = usersList(page).getByRole("button", { name: "Name", exact: true });
  await tabTo(page, sort);
  await page.keyboard.press("Enter");
  await expect(userRows(page).nth(1)).toContainText("Aisha Varma");
  const row = usersList(page).getByRole("button", { name: "Open Aisha Varma" });
  await tabTo(page, row);
  await page.keyboard.press("Enter");
  await expect(detail(page, "Aisha Varma")).toBeVisible();
  await page.keyboard.press("Escape");
  await expect(row).toBeFocused();
});

test("a new server shows zeros and says what there is to do", async ({ page, mock }) => {
  // A new server whose process has none of the numbers it can lack.
  await signIn(page, mock, { empty: true, unknown: true });
  for (const label of ["Users", "Active today", "Active now", "Runs today"]) {
    await expect(value(page, label)).toHaveText("0");
  }
  await expect(page.getByText("Nothing is queued or running.")).toBeVisible();
  await expect(page.getByText(/^No users yet\./)).toBeVisible();
  await expect(page.getByText("No runs in these 30 days.")).toBeVisible();
  await expect(page.getByText("No active users in these 30 days.")).toBeVisible();
  await expect(value(page, "Completed, 30 days")).toHaveText("–");
  // What the process does not have is a dash or is left out, and is never spelled out.
  const server = page.getByRole("region", { name: "Server", exact: true });
  await expect(server.getByText("memory", { exact: true })).toBeVisible();
  await expect(page.getByText("– of 64 running")).toBeVisible();
  await expect(page.getByText("– of – slots busy, – calls waiting")).toHaveCount(2);
  for (const term of ["Model calls", "Model calls that failed", "Model call, average"]) {
    const fact = server.locator("div").filter({ has: page.getByText(term, { exact: true }) });
    await expect(fact.locator("dd")).toHaveText("–");
  }
  await expect(page.locator(".admin")).not.toContainText(/null|NaN|undefined/);
  await expectNoSidewaysScroll(page);
});

test("the chat does not download the admin page", async ({ page, mock }) => {
  await seed(page, mock);
  const scripts: string[] = [];
  page.on("request", (request) => {
    if (request.resourceType() === "script") scripts.push(request.url());
  });
  await page.goto("/#/new");
  await expect(page.getByRole("textbox", { name: "Message" })).toBeVisible();
  expect(scripts.filter((url) => url.includes("Admin"))).toEqual([]);
  await page.goto("/admin");
  await expect(title(page, "Admin")).toBeVisible();
  expect(scripts.some((url) => url.includes("Admin"))).toBe(true);
});
