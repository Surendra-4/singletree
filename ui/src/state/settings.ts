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
} as const;

function read<T>(key: string, fallback: T): T {
  try {
    const raw = localStorage.getItem(key);
    return raw === null ? fallback : (JSON.parse(raw) as T);
  } catch {
    return fallback;
  }
}

function write(key: string, value: unknown): void {
  try {
    localStorage.setItem(key, JSON.stringify(value));
  } catch {
    // Storage is full or blocked: the setting lasts for this visit only.
  }
}

export function loadConnection(): Connection {
  const saved = read<Partial<Connection>>(KEYS.connection, {});
  return { baseUrl: saved.baseUrl ?? "", apiKey: saved.apiKey ?? "" };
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
  return read<Record<string, Check[]>>(KEYS.checks, {})[sessionId] ?? [];
}

export function saveChecks(sessionId: string, checks: Check[]): void {
  const all = read<Record<string, Check[]>>(KEYS.checks, {});
  if (checks.length > 0) all[sessionId] = checks;
  else delete all[sessionId];
  write(KEYS.checks, all);
}

export function loadTimelineOpen(): boolean {
  return read<boolean>(KEYS.timeline, false);
}

export function saveTimelineOpen(open: boolean): void {
  write(KEYS.timeline, open);
}
