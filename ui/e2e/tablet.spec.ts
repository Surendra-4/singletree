// The layout at the width of a tablet: the line beside the conversation is there, as on a desk, and
// the files take the place of the session list.

import {
  expect,
  expectNoSidewaysScroll,
  expectRailAway,
  filesButton,
  filesPanel,
  openApp,
  openSession,
  rail,
  sessionRow,
  test,
  thread,
} from "./util";

const DATES = "Fix the failing date parser test";

test.use({ viewport: { width: 834, height: 1194 }, hasTouch: true });

test("a finger rewinds the view, and the files wait until they are asked for @core", async ({
  page,
  mock,
}) => {
  await openApp(page, mock);
  await openSession(page, DATES);
  await thread(page)
    .getByRole("button", { name: /^Rewind to before this message: Also/ })
    .tap();
  const rewind = page.getByRole("region", { name: "Rewind" });
  await expect(rewind).toContainText("Rewound to the end of the first run");
  await expect(filesPanel(page)).toHaveCount(0);

  await filesButton(page).tap();
  await expect(filesPanel(page).getByText(/^Files as they were/)).toBeVisible();
  await expectRailAway(page);
  await expectNoSidewaysScroll(page);

  // The list is still one press away.
  await page.getByRole("button", { name: "Open the sidebar" }).tap();
  await expect(sessionRow(page, DATES)).toBeInViewport();
  await rail(page).getByRole("button", { name: "Close the sidebar" }).tap();
  await rewind.getByRole("button", { name: "Back to now" }).tap();
  await expect(rewind).toHaveCount(0);
});
