// The browser tab: its title, and its icon, which is the product's mark, a ring on a line, drawn in
// the colour of how the open session is doing. The icon is made here and not kept as files, so the
// three states cannot drift apart. The one at rest is also public/favicon.svg, for a page whose
// scripts have not run.

export type TabState = "idle" | "working" | "waiting";

/** Ink, the blue that draws and the amber of tokens.css, as [on a light tab, on a dark tab]. */
const COLORS: Record<TabState, readonly [string, string]> = {
  idle: ["#0f1013", "#f3f3f0"],
  working: ["#0090d0", "#1fcbff"],
  waiting: ["#a85900", "#f0b24a"],
};

/**
 * The icon as a data URL. The colour follows the browser's own theme, which is what a tab is
 * drawn on. While the session waits for the user the ring is filled, as the waiting ring is in
 * the page, so the state does not hang on the colour alone.
 */
export function favicon(state: TabState): string {
  const [light, dark] = COLORS[state];
  const fill = state === "waiting" ? "currentColor" : "none";
  const svg =
    `<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 20 20">` +
    `<style>g{color:${light}}@media(prefers-color-scheme:dark){g{color:${dark}}}</style>` +
    `<g fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round">` +
    `<path d="M1.5 10h4.5M14 10h4.5"/><circle cx="10" cy="10" r="4" fill="${fill}"/></g></svg>`;
  return `data:image/svg+xml,${encodeURIComponent(svg)}`;
}

export function showTab(title: string, state: TabState): void {
  document.title = title;
  // The PNG beside it is for browsers that cannot draw this one.
  const icon = document.querySelector<HTMLLinkElement>('link[rel="icon"][type="image/svg+xml"]');
  if (icon) icon.href = favicon(state);
}
