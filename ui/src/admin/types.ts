// What the server sends under /v1/admin/. The names are the server's own. Every number that
// counts something in a process may be null when the process does not have it.

/** What happened in a stretch of time: a day, or today so far. */
export interface Counts {
  sessions: number;
  runs: number;
  completed: number;
  failed: number;
  cancelled: number;
  stalled: number;
  budget_exhausted: number;
  prompt_tokens: number;
  completion_tokens: number;
}

export interface LiveSession {
  session_id: string;
  user_id: string;
  user_name: string;
  status: "queued" | "running";
  /** When the session last changed state. */
  since: string;
}

export interface ModelState {
  name: string;
  model: string;
  backend: string;
  ready: boolean;
  slots: number | null;
  busy: number | null;
  waiting: number | null;
}

export interface DailyLimits {
  tokens_per_user: number | null;
  runs_per_user: number | null;
}

export interface Overview {
  generated_at: string;
  users: {
    total: number;
    with_email: number;
    new_today: number;
    new_7d: number;
    new_30d: number;
    active_now: number;
    active_today: number;
    active_7d: number;
    active_30d: number;
  };
  sessions: { total: number; queued: number; running: number };
  today: Counts;
  live: LiveSession[];
  models: ModelState[];
  sandboxes: { running: number | null; max: number | null };
  server: {
    version: string;
    started_at: string;
    store: string;
    /** Null for the memory store, which has no schema. */
    schema_version: number | null;
    role: string;
    auth: string;
    retention_days: number | null;
    daily_limits: DailyLimits;
  };
  since_start: {
    requests: number | null;
    server_errors: number | null;
    rate_limited: number | null;
    quota_refused: number | null;
    model_calls: number | null;
    model_failures: number | null;
    model_timeouts: number | null;
    first_token_ms_avg: number | null;
    model_call_ms_avg: number | null;
  };
}

export interface SeriesDay extends Counts {
  day: string;
  active_users: number;
  new_users: number;
}

export interface Series {
  days: SeriesDay[];
}

export interface UserRow {
  id: string;
  name: string;
  email: string | null;
  created_at: string;
  last_active_day: string | null;
  active_now: boolean;
  sessions: number;
  keys: number;
  runs_30d: number;
  tokens_30d: number;
}

export type SortKey = "last_active" | "name" | "created" | "runs" | "tokens";
export type SortOrder = "asc" | "desc";

export interface UsersQuery {
  q: string;
  sort: SortKey;
  order: SortOrder;
}

export interface UsersPage {
  total: number;
  matching: number;
  users: UserRow[];
  next_cursor: string | null;
}

export interface UserKey {
  label: string;
  prefix: string;
  created_at: string;
  last_used_on: string | null;
}

export interface UserDetail {
  user: UserRow;
  keys: UserKey[];
  days: (Counts & { day: string })[];
  today: { tokens: number; runs: number };
}

export interface SignedIn {
  token: string;
  email: string;
  expires_at: string;
}
