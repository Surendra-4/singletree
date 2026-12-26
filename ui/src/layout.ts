// The widths the shell is laid out by, for what is decided in code. `--rail` and `--files` in
// styles/tokens.css are the same two.

const RAIL = 264;
const FILES = 460;

/** Up to this window width the rail is a drawer while the files are open beside the conversation. */
export const TIGHT = 1099;

/**
 * The width the conversation's pane has with the files open beside it, in a window `viewport` wide.
 * `railOpen`: the rail is a column there, unless the window is so narrow that it becomes a drawer.
 */
export const paneBesideFiles = (viewport: number, railOpen: boolean): number =>
  viewport - FILES - (railOpen && viewport > TIGHT ? RAIL : 0);
