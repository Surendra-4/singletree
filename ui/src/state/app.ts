// The application store: the connection, the session list and the one open session with its
// stream. Components read from it and call its actions; nothing else talks to the server.

import { create } from "zustand";
import { type Api, ApiError, type Connection, createApi, describeError } from "../api/client";
import { openEventStream, type StreamHandle, type StreamState } from "../api/sse";
import type {
  Check,
  Delivery,
  Delta,
  Meta,
  PartialSessionConfig,
  RunStatus,
  SessionEvent,
  SessionRecord,
  SessionStatus,
} from "../api/types";
import { createLoader } from "./loader";
import {
  loadChecks,
  loadConnection,
  saveChecks,
  saveConnection,
  takeSettingsNotice,
} from "./settings";
import { callLabel } from "./thread";
import {
  applyDeltas,
  applyEvents,
  emptyTranscript,
  markLiveStale,
  slotWait,
  statusOf,
  type Transcript,
} from "./transcript";
import { workspaceOf } from "./workspace";

type Route = { view: "new" } | { view: "session"; id: string };

export interface OutboxMessage {
  messageId: string;
  text: string;
  delivery: Delivery;
  failed: string | null;
}

export interface OpenSession {
  id: string;
  record: SessionRecord | null;
  /** The fold of the session's log, plus live output. */
  transcript: Transcript;
  stream: StreamState;
  /** Messages posted from this tab that the log has not shown yet. */
  outbox: OutboxMessage[];
  checks: Check[];
  /**
   * The head of the log when the session was opened. What the stream replays up to there is
   * history: it is not announced, and the thread waits for all of it before it draws. Until
   * the server has said where the log ended, everything counts as history.
   */
  historyEnd: number;
}

export type FilesTab = "changes" | "all";

/** The files panel beside the conversation. */
export interface FilesPanel {
  open: boolean;
  /** The event whose files are shown. Null is the workspace as it is now. */
  at: number | null;
  tab: FilesTab;
  /** The file that is open in the panel, if one is. */
  path: string | null;
}

type Load = { state: "loading" } | { state: "ready" } | { state: "error"; message: string };

interface AppState {
  connection: Connection;
  meta: Meta | null;
  metaLoad: Load;
  sessions: SessionRecord[];
  sessionsLoad: Load;
  /** Where the next page of older sessions starts; null when everything is listed. */
  olderCursor: string | null;
  route: Route;
  open: OpenSession | null;
  files: FilesPanel;
  /** A request is waiting to be tried again because the server said it is busy. */
  busy: boolean;
  /**
   * The server refused the API key, on a request or by ending the stream. Nothing works until
   * the connection is changed: the list is not polled meanwhile, and the place to change it
   * opens.
   */
  keyRefused: boolean;
  /** Text for the polite status line: run start and finish, approvals waiting. */
  announcement: string;
  /** The last action that failed, shown until dismissed or the next success. */
  notice: string | null;

  /** Call once at start-up: follows the URL and keeps the session list fresh. */
  boot: () => void;
  /** Load what the server says about itself and the session list. */
  connect: () => void;
  setConnection: (connection: Connection) => void;
  navigate: (route: Route) => void;
  /** Open the current session's stream again after it failed for good. */
  reopen: () => void;
  refreshSessions: () => Promise<void>;
  loadOlderSessions: () => Promise<void>;
  startSession: (input: {
    title: string;
    config: PartialSessionConfig;
    checks: Check[];
    text: string;
  }) => Promise<void>;
  renameSession: (id: string, title: string) => Promise<void>;
  deleteSession: (id: string) => Promise<void>;
  send: (text: string, delivery: Delivery) => void;
  retrySend: (messageId: string) => void;
  discardSend: (messageId: string) => void;
  stop: () => Promise<void>;
  approve: (callId: string, decision: "allow" | "deny", scope: "once" | "session") => Promise<void>;
  setChecks: (checks: Check[]) => void;
  /**
   * Open the files panel on the files as they were at event `at`, or as they are now for null.
   * A `path` is a changed file to open, so it brings the changes tab forward. Without one the
   * open file stays the open one: the panel goes on showing it at every point that has it.
   */
  showFiles: (at: number | null, path?: string) => void;
  /** Move the panel to the files of event `at`, open or not: it follows a view that is rewound. */
  followFiles: (at: number | null) => void;
  closeFiles: () => void;
  selectFile: (path: string | null) => void;
  setFilesTab: (tab: FilesTab) => void;
  /**
   * Start a new session from the first `seq` events and open it. Resolves to null, or to why
   * there is no fork, which the notice says too.
   */
  forkAt: (seq: number) => Promise<string | null>;
  /**
   * Fork at `seq` and send `text` in the new session, for a message that is sent again in
   * other words. `checks` become the new session's completion checks; left out, it keeps this
   * session's. Resolves like `forkAt`. Once the fork exists the text is in its outbox, so a
   * send that fails can be tried again there.
   */
  forkAndSend: (seq: number, text: string, checks?: Check[]) => Promise<string | null>;
  dismissNotice: () => void;
}

const CONNECTING: StreamState = { phase: "connecting", attempt: 0, reason: null };

function routeFromHash(): Route {
  const match = /^#\/s\/(.+)$/.exec(globalThis.location?.hash ?? "");
  return match?.[1] ? { view: "session", id: decodeURIComponent(match[1]) } : { view: "new" };
}

function hashOf(route: Route): string {
  return route.view === "session" ? `#/s/${encodeURIComponent(route.id)}` : "#/new";
}

function titleFrom(text: string): string {
  const line = text.trim().split("\n")[0] ?? "";
  return line.length > 64 ? `${line.slice(0, 61).trimEnd()}…` : line;
}

const RUN_ENDED: Record<RunStatus, string> = {
  completed: "The run completed.",
  failed: "The run failed.",
  cancelled: "The run was stopped.",
  stalled: "The run stalled.",
  budget_exhausted: "The run used up its budget.",
};

/** A call that waits, as the status line says it: "the agent wants to run pytest -q". */
function waitingCall(transcript: Transcript, callId: string): string {
  const at = transcript.index.get(`tool:${callId}`);
  const item = at === undefined ? undefined : transcript.items[at];
  if (item?.kind !== "tool") return "a call waits";
  const words = callLabel(item)
    .map((part) => part.text)
    .join("");
  return `the agent ${words.charAt(0).toLowerCase()}${words.slice(1)}`;
}

/**
 * What the polite status line says for the events that are new in `transcript`: the newest of
 * a run's start, an approval that waits, a run's end.
 */
function announce(
  events: readonly SessionEvent[],
  after: number,
  transcript: Transcript,
): string | null {
  let text: string | null = null;
  for (const { seq, data } of events) {
    if (seq <= after) continue;
    if (data.type === "run.started") text = "The run started.";
    else if (data.type === "approval.requested") {
      text = `Approval needed: ${waitingCall(transcript, data.call_id)}.`;
    } else if (data.type === "run.completed") {
      if (data.status !== "completed" || data.verified === null) text = RUN_ENDED[data.status];
      else if (data.verified) text = "The run completed. Its completion checks passed.";
      else text = "The run completed, but a completion check still fails.";
    }
  }
  return text;
}

const isEvent = (item: SessionEvent | Delta): item is SessionEvent => "seq" in item;

// Declared before the store it reads from: the callbacks only run when a request is made.
let waitingOnBusyServer = 0;
const api: Api = createApi(() => useApp.getState().connection, {
  onBusy: (waiting) => {
    waitingOnBusyServer += waiting ? 1 : -1;
    useApp.setState({ busy: waitingOnBusyServer > 0 });
  },
  onRefused: () => useApp.setState({ keyRefused: true }),
});

/** What the files panel and the "files changed" rows show: see `workspace.ts` and `loader.ts`. */
export const loader = createLoader();
export const workspace = workspaceOf(api);

export const useApp = create<AppState>()((set, get) => {
  let stream: StreamHandle | null = null;
  let pending: (SessionEvent | Delta)[] = [];
  let flushHandle: number | null = null;
  let pollTimer: ReturnType<typeof setInterval> | undefined;
  /** Sessions from pages after the first. The poll refreshes only the first page. */
  let older: SessionRecord[] = [];

  const patchOpen = (id: string, patch: (open: OpenSession) => Partial<OpenSession>) => {
    const open = get().open;
    if (open?.id === id) set({ open: { ...open, ...patch(open) } });
  };

  const fail = (error: unknown) => set({ notice: describeError(error) });

  /** Apply everything that arrived since the last frame in one store update. */
  const flush = (id: string) => {
    flushHandle = null;
    const batch = pending;
    pending = [];
    const open = get().open;
    if (open?.id !== id || batch.length === 0) return;

    let transcript = open.transcript;
    const fresh: SessionEvent[] = [];
    let skipped: { expected: number; got: number } | null = null;
    let at = 0;
    while (at < batch.length) {
      const first = batch[at];
      if (!first) break;
      const durable = isEvent(first);
      let end = at + 1;
      for (let next = batch[end]; next && isEvent(next) === durable; next = batch[end]) end += 1;
      const run = batch.slice(at, end);
      if (durable) {
        const eventsInRun = run.filter(isEvent);
        let head = transcript.lastSeq;
        for (const event of eventsInRun) {
          if (event.seq === head + 1) {
            fresh.push(event);
            head += 1;
          } else if (event.seq > head + 1) skipped ??= { expected: head + 1, got: event.seq };
        }
        transcript = applyEvents(transcript, eventsInRun);
      } else {
        transcript = applyDeltas(
          transcript,
          run.filter((item): item is Delta => !isEvent(item)),
        );
      }
      at = end;
    }
    const said = announce(fresh, open.historyEnd, transcript);
    set({
      open: { ...open, transcript },
      ...(said ? { announcement: said } : {}),
    });
    if (fresh.some((e) => e.data.type === "run.completed" || e.data.type === "run.started")) {
      void get().refreshSessions();
    }
    if (skipped) {
      // The server's stream is gapless by contract. If it is not, stop instead of showing a log
      // with a hole in it; "Try again" reads it from the start.
      closeStream();
      patchOpen(id, () => ({
        stream: {
          phase: "failed",
          attempt: 0,
          reason: `The server sent event ${skipped.got} where event ${skipped.expected} was due.`,
        },
      }));
    }
  };

  const enqueue = (id: string, item: SessionEvent | Delta) => {
    pending.push(item);
    if (flushHandle === null) flushHandle = requestAnimationFrame(() => flush(id));
  };

  const closeStream = () => {
    stream?.close();
    stream = null;
    pending = [];
    if (flushHandle !== null) cancelAnimationFrame(flushHandle);
    flushHandle = null;
  };

  const openSession = (id: string) => {
    closeStream();
    const known = get().sessions.find((s) => s.id === id) ?? null;
    set({
      files: { ...get().files, at: null, path: null },
      open: {
        id,
        record: known,
        transcript: emptyTranscript,
        stream: CONNECTING,
        outbox: [],
        checks: loadChecks(id),
        historyEnd: known?.head_seq ?? Number.MAX_SAFE_INTEGER,
      },
    });
    api
      .getSession(id)
      .then((record) => patchOpen(id, () => ({ record, historyEnd: record.head_seq })))
      .catch((error: unknown) => {
        // A missing session or a refused key is reported by the stream, in its own state.
        const reported = error instanceof ApiError && (error.refused || error.status === 404);
        if (reported || get().open?.id !== id) return;
        fail(error);
        // Where the log ended stays unknown: what the stream has brought by now is the history.
        patchOpen(id, (open) => ({ historyEnd: open.transcript.lastSeq }));
      });
    stream = openEventStream({
      url: api.streamUrl(id),
      headers: api.authHeaders,
      afterSeq: 0,
      onEvent: (event) => enqueue(id, event),
      onDelta: (delta) => enqueue(id, delta),
      onState: (state) => {
        // The server sends the output in flight again. What it sent before and is not applied yet,
        // as in a tab that is out of sight, would come on top of that.
        if (state.phase === "open") pending = pending.filter(isEvent);
        patchOpen(id, (open) => ({
          stream: state,
          transcript: state.phase === "open" ? markLiveStale(open.transcript) : open.transcript,
        }));
        if (state.cause === "refused") set({ keyRefused: true });
      },
    });
  };

  const post = async (id: string, message: OutboxMessage) => {
    try {
      const open = get().open;
      await api.postMessage(id, {
        text: message.text,
        message_id: message.messageId,
        delivery: message.delivery,
        checks: open?.id === id && open.checks.length > 0 ? open.checks : undefined,
      });
      void get().refreshSessions();
    } catch (error) {
      patchOpen(id, (open) => ({
        outbox: open.outbox.map((m) =>
          m.messageId === message.messageId ? { ...m, failed: describeError(error) } : m,
        ),
      }));
    }
  };

  /** Fork the open session and open the fork. Resolves to why not, when there is none. */
  const fork = async (seq: number, checks?: Check[]): Promise<string | null> => {
    const open = get().open;
    if (!open) return "No session is open.";
    try {
      const record = await api.fork(open.id, seq);
      saveChecks(record.id, checks ?? open.checks);
      set({ sessions: [record, ...get().sessions] });
      get().navigate({ view: "session", id: record.id });
      return null;
    } catch (error) {
      fail(error);
      return describeError(error);
    }
  };

  const applyRoute = (route: Route) => {
    set({ route, notice: null });
    if (route.view === "session") {
      if (get().open?.id !== route.id) openSession(route.id);
    } else {
      closeStream();
      set({ open: null });
    }
  };

  return {
    connection: loadConnection(),
    meta: null,
    metaLoad: { state: "loading" },
    sessions: [],
    sessionsLoad: { state: "loading" },
    olderCursor: null,
    route: { view: "new" },
    open: null,
    files: { open: false, at: null, tab: "changes", path: null },
    busy: false,
    keyRefused: false,
    announcement: "",
    notice: null,

    boot: () => {
      if (pollTimer !== undefined) return;
      globalThis.addEventListener("hashchange", () => applyRoute(routeFromHash()));
      applyRoute(routeFromHash());
      get().connect();
      const reset = takeSettingsNotice();
      if (reset) set({ notice: reset });
      pollTimer = setInterval(() => {
        if (document.visibilityState === "visible" && !get().keyRefused) {
          void get().refreshSessions();
        }
      }, 5000);
    },

    connect: () => {
      set({ metaLoad: { state: "loading" }, keyRefused: false });
      api
        .meta()
        .then((meta) => set({ meta, metaLoad: { state: "ready" } }))
        .catch((error) => set({ metaLoad: { state: "error", message: describeError(error) } }));
      void get().refreshSessions();
    },

    setConnection: (next) => {
      saveConnection(next);
      closeStream();
      loader.clear();
      older = [];
      set({
        connection: next,
        meta: null,
        sessions: [],
        sessionsLoad: { state: "loading" },
        olderCursor: null,
        open: null,
      });
      applyRoute(get().route);
      get().connect();
    },

    // The route is applied at once, not on the hashchange that follows, so a caller can act on
    // the opened session in the same tick.
    navigate: (route) => {
      applyRoute(route);
      const hash = hashOf(route);
      if (globalThis.location.hash !== hash) globalThis.location.hash = hash;
    },

    reopen: () => {
      const open = get().open;
      if (open) openSession(open.id);
    },

    refreshSessions: async () => {
      try {
        const page = await api.listSessions();
        const listed = new Set(page.sessions.map((s) => s.id));
        older = older.filter((s) => !listed.has(s.id));
        const sessions = [...page.sessions, ...older];
        // The server answered, so it accepts the key: the poll that a refusal stopped goes on.
        set({
          sessions,
          sessionsLoad: { state: "ready" },
          olderCursor: older.length > 0 ? get().olderCursor : page.next_before,
          keyRefused: false,
        });
        const open = get().open;
        const record = open && sessions.find((s) => s.id === open.id);
        if (open && record) set({ open: { ...open, record } });
      } catch (error) {
        // The list that is on screen stays; the rail says that it is no longer being updated.
        set({ sessionsLoad: { state: "error", message: describeError(error) } });
      }
    },

    loadOlderSessions: async () => {
      const cursor = get().olderCursor;
      if (cursor === null) return;
      try {
        const page = await api.listSessions(cursor);
        const listed = new Set(get().sessions.map((s) => s.id));
        const fresh = page.sessions.filter((s) => !listed.has(s.id));
        older = [...older, ...fresh];
        set({ sessions: [...get().sessions, ...fresh], olderCursor: page.next_before });
      } catch (error) {
        fail(error);
      }
    },

    startSession: async ({ title, config, checks, text }) => {
      try {
        const record = await api.createSession(title || titleFrom(text), config);
        saveChecks(record.id, checks);
        set({ sessions: [record, ...get().sessions] });
        get().navigate({ view: "session", id: record.id });
        get().send(text, "after_turn");
      } catch (error) {
        fail(error);
        throw error;
      }
    },

    renameSession: async (id, title) => {
      try {
        const record = await api.renameSession(id, title);
        older = older.map((s) => (s.id === id ? record : s));
        set({ sessions: get().sessions.map((s) => (s.id === id ? record : s)) });
        patchOpen(id, () => ({ record }));
      } catch (error) {
        fail(error);
      }
    },

    deleteSession: async (id) => {
      try {
        await api.deleteSession(id);
        saveChecks(id, []);
        older = older.filter((s) => s.id !== id);
        set({ sessions: get().sessions.filter((s) => s.id !== id) });
        if (get().open?.id === id) get().navigate({ view: "new" });
      } catch (error) {
        fail(error);
      }
    },

    send: (text, delivery) => {
      const open = get().open;
      if (!open) return;
      const message: OutboxMessage = {
        messageId: `msg_${crypto.randomUUID().replaceAll("-", "")}`,
        text,
        delivery,
        failed: null,
      };
      set({ open: { ...open, outbox: [...open.outbox, message] } });
      void post(open.id, message);
    },

    retrySend: (messageId) => {
      const open = get().open;
      const message = open?.outbox.find((m) => m.messageId === messageId);
      if (!open || !message) return;
      const retried = { ...message, failed: null };
      set({
        open: {
          ...open,
          outbox: open.outbox.map((m) => (m.messageId === messageId ? retried : m)),
        },
      });
      void post(open.id, retried);
    },

    discardSend: (messageId) => {
      const open = get().open;
      if (open) {
        set({ open: { ...open, outbox: open.outbox.filter((m) => m.messageId !== messageId) } });
      }
    },

    stop: async () => {
      const open = get().open;
      if (!open) return;
      try {
        await api.cancel(open.id);
      } catch (error) {
        fail(error);
      }
    },

    approve: async (callId, decision, scope) => {
      const open = get().open;
      if (!open) return;
      try {
        await api.approve(open.id, { call_id: callId, decision, scope });
      } catch (error) {
        fail(error);
      }
    },

    setChecks: (checks) => {
      const open = get().open;
      if (!open) return;
      saveChecks(open.id, checks);
      set({ open: { ...open, checks } });
    },

    showFiles: (at, path) => {
      const files = get().files;
      set({
        files: {
          open: true,
          at,
          tab: path === undefined ? files.tab : "changes",
          path: path ?? files.path,
        },
      });
    },

    followFiles: (at) => set({ files: { ...get().files, at } }),

    closeFiles: () => set({ files: { ...get().files, open: false } }),

    selectFile: (path) => set({ files: { ...get().files, path } }),

    // A file of one tab need not be in the other, so the open file does not carry over.
    setFilesTab: (tab) => {
      const files = get().files;
      if (tab !== files.tab) set({ files: { ...files, tab, path: null } });
    },

    forkAt: (seq) => fork(seq),

    forkAndSend: async (seq, text, checks) => {
      const refused = await fork(seq, checks);
      // The fork is the open session now, so this is its first message.
      if (refused === null) get().send(text, "after_turn");
      return refused;
    },

    dismissNotice: () => set({ notice: null }),
  };
});

/**
 * A session's status for display: the open session's log is fresher than the polled record. A run
 * whose model call waits for a slot is `running` to the server. Here it is queued: nothing works
 * on it yet.
 */
export function liveStatus(record: SessionRecord, open: OpenSession | null): SessionStatus {
  if (open?.id !== record.id || open.transcript.lastSeq === 0) return record.status;
  return slotWait(open.transcript) === null ? statusOf(open.transcript) : "queued";
}
