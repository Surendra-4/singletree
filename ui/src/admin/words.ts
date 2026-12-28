// How the numbers, days and times of the admin page are worded. Days are UTC, as the server keeps
// them, and are written the same way in every browser.

import { formatDuration, formatElapsed, formatTokens } from "../format";

/** A count: in full below 10,000, shortened above it the way token counts are. */
export const formatCount = (count: number): string =>
  count < 10_000 ? count.toLocaleString("en-US") : formatTokens(count);

/** The label of an axis tick: "500", "2k", "12.5k", "40M". */
export const formatTick = (count: number): string =>
  count < 1000 ? String(count) : formatTokens(count).replace(/\.0(?=[kMB]$)/, "");

/** `part` of `whole` as a percentage with one decimal, rounded down: 99.96% is not 100%. */
export function formatShare(part: number, whole: number): string {
  if (whole <= 0) return "–";
  return `${Math.floor((part / whole) * 1000) / 10}%`;
}

/**
 * A share of the users in whole per cent. What is not all of them is never 100%, and somebody is
 * never 0%.
 */
export function formatUserShare(part: number, whole: number): string {
  if (whole <= 0) return "–";
  const percent = Math.round((part / whole) * 100);
  if (part > 0 && percent === 0) return "<1%";
  return `${part < whole ? Math.min(percent, 99) : percent}%`;
}

export const plural = (count: number, one: string, many = `${one}s`): string =>
  `${formatCount(count)} ${count === 1 ? one : many}`;

const MONTHS = "Jan Feb Mar Apr May Jun Jul Aug Sep Oct Nov Dec".split(" ");
const WEEKDAYS = "Sun Mon Tue Wed Thu Fri Sat".split(" ");
const DAY_MS = 86_400_000;

/** The UTC day of a moment, as the server writes one: "2026-12-29". */
export const utcDay = (ms: number): string => new Date(ms).toISOString().slice(0, 10);

/** "29 Dec". Takes a day or a moment. */
export function formatDay(iso: string): string {
  const at = new Date(iso);
  return `${at.getUTCDate()} ${MONTHS[at.getUTCMonth()]}`;
}

/** "Tue 29 Dec". */
export const formatWeekday = (iso: string): string =>
  `${WEEKDAYS[new Date(iso).getUTCDay()]} ${formatDay(iso)}`;

/** "29 Dec 2026". */
export const formatDate = (iso: string): string =>
  `${formatDay(iso)} ${new Date(iso).getUTCFullYear()}`;

/** "29 Dec 2026, 22:10 UTC". */
export const formatMoment = (iso: string): string =>
  `${formatDate(iso)}, ${new Date(iso).toISOString().slice(11, 16)} UTC`;

/** When a key was last used, which the server knows by the day. */
export const formatKeyUse = (day: string | null): string =>
  day === null ? "never used" : `last used ${formatDay(day)}`;

/** When a user was last active, from the day of it and the day it is now. */
export function formatLastActive(day: string | null, today: string): string {
  if (day === null) return "Never";
  const ago = Math.round((Date.parse(today) - Date.parse(day)) / DAY_MS);
  if (ago <= 0) return "Today";
  if (ago === 1) return "Yesterday";
  return ago <= 30 ? `${ago} days ago` : formatDate(day);
}

/** How long something has been going on. */
export function formatFor(ms: number): string {
  if (ms < 3_600_000) return formatElapsed(ms);
  const minutes = Math.floor(ms / 60_000);
  if (minutes < 48 * 60) {
    return `${Math.floor(minutes / 60)} h ${String(minutes % 60).padStart(2, "0")} min`;
  }
  return `${Math.floor(minutes / (24 * 60))} days`;
}

/** How old the numbers on the page are. */
export function formatAge(ms: number): string {
  const seconds = Math.floor(ms / 1000);
  if (seconds < 5) return "just now";
  if (seconds < 60) return `${seconds} s ago`;
  const minutes = Math.floor(seconds / 60);
  return minutes < 60 ? `${minutes} min ago` : `${Math.floor(minutes / 60)} h ago`;
}

/** An average time, which there is none of before the first call. */
export const formatAverage = (ms: number | null): string =>
  ms === null ? "–" : formatDuration(ms);

/** A counter the process may not have. */
export const formatCounter = (count: number | null): string =>
  count === null ? "–" : formatCount(count);
