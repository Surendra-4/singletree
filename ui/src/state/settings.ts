// What the browser remembers between visits: where the server is, the look, and the completion
// checks of each session (checks ride on messages, so the server has no place to keep them).

import type { Connection } from "../api/client";
import type { Check } from "../api/types";

export type Theme = "system" | "light" | "dark";

const KEYS = {
  connection: "singletree.connection",
  theme: "singletree.theme",
  checks: "singletree.checks",
  timeline: "singletree.timeline",
  rail: "singletree.rail",
  singleKeys: "singletree.singleKeys",
} as const;

let resetNotice: string | null = null;

/** What to tell the user, once, when stored settings were unreadable and had to be reset. */
export function takeSettingsNotice(): string | null {
  const notice = resetNotice;
  resetNotice = null;
  return notice;
}

function read<T>(key: string, fallback: T, valid: (value: unknown) => value is T): T {
  let raw: string | null;
  try {
    raw = localStorage.getItem(key);
  } catch {
    // Storage is blocked: the defaults apply for this visit.
    return fallback;
  }
  if (raw === null) return fallback;
  try {
    const value: unknown = JSON.parse(raw);
    if (valid(value)) return value;
  } catch {
    // Not JSON: handled below, like a value of the wrong shape.
  }
  localStorage.removeItem(key);
  console.warn(`singletree: the stored setting ${key} was unreadable and has been reset`);
  resetNotice = "Some settings saved in this browser could not be read and were reset.";
  return fallback;
}

const isRecord = (value: unknown): value is Record<string, unknown> =>
  typeof value === "object" && value !== null && !Array.isArray(value);

const isConnection = (value: unknown): value is Connection =>
  isRecord(value) && typeof value.baseUrl === "string" && typeof value.apiKey === "string";

const isCheck = (value: unknown): value is Check =>
  isRecord(value) && typeof value.name === "string" && typeof value.command === "string";

const isChecksBySession = (value: unknown): value is Record<string, Check[]> =>
  isRecord(value) &&
  Object.values(value).every((list) => Array.isArray(list) && list.every(isCheck));

const isBoolean = (value: unknown): value is boolean => typeof value === "boolean";

function write(key: string, value: unknown): void {
  try {
    localStorage.setItem(key, JSON.stringify(value));
  } catch {
    // Storage is full or blocked: the setting lasts for this visit only.
  }
}

export function loadConnection(): Connection {
  return read(KEYS.connection, { baseUrl: "", apiKey: "" }, isConnection);
}

export function saveConnection(connection: Connection): void {
  write(KEYS.connection, connection);
}

export function loadTheme(): Theme {
  try {
    const raw = localStorage.getItem(KEYS.theme);
    return raw === "light" || raw === "dark" ? raw : "system";
  } catch {
    return "system";
  }
}

/** The theme is stored as a bare word so public/theme.js can read it before the app loads. */
export function saveTheme(theme: Theme): void {
  try {
    if (theme === "system") localStorage.removeItem(KEYS.theme);
    else localStorage.setItem(KEYS.theme, theme);
  } catch {
    // See `write`.
  }
  if (theme === "system") delete document.documentElement.dataset.theme;
  else document.documentElement.dataset.theme = theme;
}

export function loadChecks(sessionId: string): Check[] {
  return read(KEYS.checks, {}, isChecksBySession)[sessionId] ?? [];
}

export function saveChecks(sessionId: string, checks: Check[]): void {
  const all = read(KEYS.checks, {}, isChecksBySession);
  if (checks.length > 0) all[sessionId] = checks;
  else delete all[sessionId];
  write(KEYS.checks, all);
}

export function loadTimelineOpen(): boolean {
  return read(KEYS.timeline, false, isBoolean);
}

export function saveTimelineOpen(open: boolean): void {
  write(KEYS.timeline, open);
}

export function loadRailOpen(): boolean {
  return read(KEYS.rail, true, isBoolean);
}

export function saveRailOpen(open: boolean): void {
  write(KEYS.rail, open);
}

/** Whether shortcuts of one character (N, /, ?) are on. They can be turned off, as WCAG 2.1.4 asks. */
export function loadSingleKeys(): boolean {
  return read(KEYS.singleKeys, true, isBoolean);
}

export function saveSingleKeys(on: boolean): void {
  write(KEYS.singleKeys, on);
}
