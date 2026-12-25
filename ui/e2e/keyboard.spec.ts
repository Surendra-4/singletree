// The keyboard alone: the main flow, the files panel, menus and dialogs, and the shortcuts.

import {
  expect,
  filesButton,
  filesPanel,
  heading,
  messageBox,
  openApp,
  openSession,
  rail,
  runEnded,
  said,
  sessionRow,
  startSession,
  tabTo,
  test,
  thread,
  tool,
} from "./util";

const LAYOUT = "Summarise the repo layout";

test.beforeEach(async ({ page, mock }) => {
  await openApp(page, mock);
});

test("the main flow with the keyboard alone: a task, a stop, the list, a message, a new session", async ({
  page,
}) => {
  // The task box has the focus on arrival: type and send.
  await expect(messageBox(page)).toBeFocused();
  await page.keyboard.type(tool("run", { command: "sleep 600" }));
  await page.keyboard.press("Enter");
  await expect(thread(page).getByRole("button", { name: /^Running sleep 600/ })).toBeVisible();

  // The run is stopped from anywhere.
  await page.keyboard.press("Control+.");
  await expect(thread(page).getByText("The run was stopped.")).toBeVisible();
  await runEnded(page);

  // Out of the box, "/" goes to the search; the match is one Tab away.
  await expect(messageBox(page)).toBeFocused();
  await page.keyboard.press("Escape");
  await expect(messageBox(page)).not.toBeFocused();
  await page.keyboard.press("/");
  await expect(rail(page).getByRole("searchbox")).toBeFocused();
  await page.keyboard.type("layout");
  await page.keyboard.press("Tab");
  await expect(sessionRow(page, LAYOUT)).toBeFocused();
  await page.keyboard.press("Enter");
  await expect(heading(page, LAYOUT)).toBeVisible();

  // The message box of the opened session takes the focus.
  await expect(messageBox(page)).toBeFocused();
  await page.keyboard.type("!say typed and sent");
  await page.keyboard.press("Enter");
  await expect(thread(page).getByText("typed and sent", { exact: true })).toBeVisible();
  await runEnded(page);

  // Shift+Escape comes back to the box from wherever the focus is.
  await tabTo(page, thread(page), "Shift+Tab");
  await page.keyboard.press("Shift+Escape");
  await expect(messageBox(page)).toBeFocused();

  // "N" starts a new session, ready to be typed into.
  await page.keyboard.press("Escape");
  await page.keyboard.press("n");
  await expect(heading(page, "New session")).toBeVisible();
  await expect(messageBox(page)).toBeFocused();
});

test("a menu is worked with the arrow keys and gives the focus back to its button", async ({
  page,
}) => {
  const chip = page.getByRole("button", { name: /^Permissions: / });
  await tabTo(page, chip);
  await page.keyboard.press("Enter");
  const auto = page.getByRole("menuitemradio", { name: /^Auto/ });
  const ask = page.getByRole("menuitemradio", { name: /^Ask first/ });
  const readOnly = page.getByRole("menuitemradio", { name: /^Read only/ });
  // The focus starts on the choice that is in force.
  await expect(auto).toBeFocused();
  await page.keyboard.press("ArrowDown");
  await expect(ask).toBeFocused();
  await page.keyboard.press("End");
  await expect(readOnly).toBeFocused();
  await page.keyboard.press("ArrowDown");
  await expect(auto).toBeFocused();
  await page.keyboard.press("ArrowUp");
  await expect(readOnly).toBeFocused();
  await page.keyboard.press("Home");
  await page.keyboard.press("ArrowDown");
  await page.keyboard.press("Enter");

  await expect(page.getByRole("menu", { name: "Permissions" })).toHaveCount(0);
  await expect(chip).toHaveAccessibleName("Permissions: Ask first");
  await expect(chip).toBeFocused();

  // Escape closes a menu without choosing.
  await page.keyboard.press("Enter");
  await expect(ask).toBeFocused();
  await page.keyboard.press("ArrowDown");
  await page.keyboard.press("Escape");
  await expect(page.getByRole("menu", { name: "Permissions" })).toHaveCount(0);
  await expect(chip).toHaveAccessibleName("Permissions: Ask first");
  await expect(chip).toBeFocused();
});

test("the files panel with the keyboard alone: tabs, the tree, a file, and back out", async ({
  page,
}) => {
  await startSession(
    page,
    [
      tool("write_file", { path: "notes.txt", content: "a note\n" }),
      tool("write_file", { path: "docs/guide.md", content: "# Guide\n" }),
      "!say Written.",
    ].join("\n"),
  );
  await expect(said(page, "Written.")).toBeVisible();
  await runEnded(page);

  await tabTo(page, filesButton(page), "Shift+Tab");
  await page.keyboard.press("Enter");
  const panel = filesPanel(page);
  // Opened from the keyboard, the panel takes the focus, on its selected tab.
  await expect(panel.getByRole("tab", { name: /^Changes/ })).toBeFocused();

  // The list of changes is one stop: the arrows move inside it.
  const changed = panel.getByRole("list", { name: "Changed files" }).getByRole("button");
  await tabTo(page, changed.first());
  await page.keyboard.press("End");
  await expect(changed.last()).toBeFocused();
  await page.keyboard.press("Enter");
  await expect(changed.last()).toHaveAttribute("aria-current", "true");

  // The arrows move between the tabs.
  await tabTo(page, panel.getByRole("tab", { name: /^Changes/ }), "Shift+Tab");
  await page.keyboard.press("ArrowRight");
  const all = panel.getByRole("tab", { name: "All files" });
  await expect(all).toBeFocused();
  await expect(all).toHaveAttribute("aria-selected", "true");

  // In the tree, Right opens a folder and goes into it, Enter opens a file, Left goes back up.
  const tree = panel.getByRole("tree", { name: "All files" });
  const docs = tree.getByRole("treeitem", { name: "docs", exact: true });
  await tabTo(page, tree.getByRole("treeitem").first());
  await tabTo(page, docs, "ArrowDown");
  await page.keyboard.press("ArrowRight");
  await expect(docs).toHaveAttribute("aria-expanded", "true");
  await page.keyboard.press("ArrowRight");
  const guide = tree.getByRole("treeitem", { name: "guide.md" });
  await expect(guide).toBeFocused();
  await page.keyboard.press("Enter");
  await expect(guide).toHaveAttribute("aria-selected", "true");
  await expect(panel.getByRole("region", { name: "Contents of docs/guide.md" })).toBeVisible();
  await page.keyboard.press("ArrowLeft");
  await expect(docs).toBeFocused();
  await page.keyboard.press("ArrowLeft");
  await expect(docs).toHaveAttribute("aria-expanded", "false");

  // Escape closes the panel and the focus goes back to what opened it.
  await page.keyboard.press("Escape");
  await expect(panel).toHaveCount(0);
  await expect(filesButton(page)).toBeFocused();
});

test("a dialog keeps the focus inside it, and Escape closes it and gives the focus back", async ({
  page,
}) => {
  const connection = rail(page).getByRole("button", { name: /^Connection: / });
  await tabTo(page, connection, "Shift+Tab");
  await page.keyboard.press("Enter");
  const dialog = page.getByRole("dialog", { name: "Connection" });
  await expect(dialog).toBeVisible();

  // Tab goes round inside the dialog and never to the page behind it.
  const inside = () =>
    dialog.evaluate((element) => {
      const focused = document.activeElement;
      return focused === document.body || element.contains(focused);
    });
  expect(await inside()).toBe(true);
  for (let presses = 0; presses < 12; presses += 1) {
    await page.keyboard.press("Tab");
    expect(await inside()).toBe(true);
  }
  await tabTo(page, dialog.getByLabel("Server URL"));
  await page.keyboard.type("http://127.0.0.1:9");
  await page.keyboard.press("Escape");
  await expect(dialog).toBeHidden();
  await expect(connection).toBeFocused();
  // Escape saved nothing.
  await expect(connection).toHaveAccessibleName(/connected, Singletree/);

  // Enter in a field saves.
  await page.keyboard.press("Enter");
  await tabTo(page, dialog.getByLabel("API key"));
  await page.keyboard.type("st_typed_key");
  await page.keyboard.press("Enter");
  await expect(dialog).toBeHidden();
  expect(await page.evaluate(() => localStorage.getItem("singletree.connection"))).toContain(
    "st_typed_key",
  );
});

test.fixme("a row that has the keyboard focus still says what its session is doing", {
  annotation: {
    type: "bug",
    description:
      "A session row loses Running, Queued or Waiting for you from its name while it is focused from the keyboard or hovered: the ring is hidden with display none.",
  },
}, async ({ page }) => {
  const waiting = sessionRow(page, "Add a --json flag to the CLI");
  await expect(waiting).toHaveAccessibleName("Add a --json flag to the CLI Waiting for you");
  await tabTo(page, waiting, "Shift+Tab");
  await expect(waiting).toBeFocused();
  await expect(waiting).toHaveAccessibleName("Add a --json flag to the CLI Waiting for you");
});

test("the delete dialog starts on Keep, so Enter by reflex deletes nothing", async ({ page }) => {
  const actions = rail(page).getByRole("button", { name: `Actions for ${LAYOUT}` });
  await tabTo(page, actions, "Shift+Tab");
  await page.keyboard.press("Enter");
  await expect(page.getByRole("menuitem", { name: "Rename" })).toBeFocused();
  await page.keyboard.press("ArrowDown");
  await expect(page.getByRole("menuitem", { name: "Delete" })).toBeFocused();
  await page.keyboard.press("Enter");

  const dialog = page.getByRole("dialog", { name: "Delete this session?" });
  await expect(dialog.getByRole("button", { name: "Keep" })).toBeFocused();
  await page.keyboard.press("Enter");
  await expect(dialog).toBeHidden();
  await expect(sessionRow(page, LAYOUT)).toBeVisible();
});

test("the shortcuts are listed on ?, and the single-key ones can be switched off", async ({
  page,
}) => {
  await page.keyboard.press("Escape");
  await page.keyboard.press("?");
  const shortcuts = page.getByRole("dialog", { name: "Keyboard shortcuts" });
  await expect(shortcuts).toContainText("New session");
  await expect(shortcuts).toContainText("Stop the run");
  await expect(shortcuts).toContainText("Allow the call that waits for you, unless you are typing");
  // A shortcut does not reach the page behind a dialog.
  await page.keyboard.press("n");
  await expect(shortcuts).toBeVisible();
  await page.keyboard.press("Escape");
  await expect(shortcuts).toBeHidden();

  await rail(page).getByRole("button", { name: "Settings" }).click();
  await page.getByRole("switch", { name: /^Single-key shortcuts/ }).uncheck();
  await page.getByRole("button", { name: "Keyboard shortcuts" }).click();
  await expect(shortcuts).toContainText("Stop the run");
  await expect(shortcuts).not.toContainText("Search the sessions");
  await page.keyboard.press("Escape");

  await openSession(page, LAYOUT);
  await page.keyboard.press("Escape");
  await expect(messageBox(page)).not.toBeFocused();
  await page.keyboard.press("?");
  await page.keyboard.press("n");
  await page.keyboard.press("/");
  await expect(shortcuts).toBeHidden();
  await expect(heading(page, LAYOUT)).toBeVisible();
  await expect(rail(page).getByRole("searchbox")).not.toBeFocused();

  // The choice is kept, and can be taken back.
  await page.reload();
  await rail(page).getByRole("button", { name: "Settings" }).click();
  await expect(page.getByRole("switch", { name: /^Single-key shortcuts/ })).not.toBeChecked();
  await page.getByRole("switch", { name: /^Single-key shortcuts/ }).check();
  await page.keyboard.press("Escape");
  await page.keyboard.press("Shift+Escape");
  await page.keyboard.press("Escape");
  await page.keyboard.press("n");
  await expect(heading(page, "New session")).toBeVisible();
});

test("typing in a field is typing: the single keys do nothing there", async ({ page }) => {
  await openSession(page, LAYOUT);
  await expect(messageBox(page)).toBeFocused();
  await page.keyboard.type("n/? and so on");
  await expect(messageBox(page)).toHaveValue("n/? and so on");
  await expect(heading(page, LAYOUT)).toBeVisible();
  await expect(page.getByRole("dialog")).toHaveCount(0);
});

test("the skip button takes the focus past the session list to the session", async ({ page }) => {
  await openSession(page, LAYOUT);
  const skip = page.getByRole("button", { name: "Skip to the session" });
  await tabTo(page, skip, "Shift+Tab");
  await expect(skip).toBeInViewport();
  await page.keyboard.press("Enter");
  await expect(page.getByRole("main")).toBeFocused();
  // The next stop is in the session, not in the list.
  await page.keyboard.press("Tab");
  await expect(heading(page, LAYOUT).getByRole("button")).toBeFocused();
});
