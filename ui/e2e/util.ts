import type { Locator } from "@playwright/test";

/**
 * The transcript renders only the rows near the viewport. Walk it from the top until the row
 * we want exists, then bring it into view.
 */
export async function reveal(log: Locator, target: Locator): Promise<void> {
  await log.evaluate((el) => {
    el.scrollTop = 0;
  });
  for (let step = 0; step < 80 && (await target.count()) === 0; step += 1) {
    await log.evaluate((el) => {
      el.scrollTop += el.clientHeight * 0.7;
    });
    await log.page().waitForTimeout(40);
  }
  await target.first().scrollIntoViewIfNeeded();
}
