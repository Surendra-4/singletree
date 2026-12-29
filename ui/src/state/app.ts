// The application store: the connection and who is signed in, the session list and the one open
// session with its stream. Components read from it and call its actions; nothing else talks to
// the server.

import { create } from "zustand";
import { askVisitor, endSignIn } from "../api/auth";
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
  SessionFamily,
  SessionRecord,
  SessionStatus,
} from "../api/types";
import { reread, withFork, withList } from "./family";
import { groupSessions } from "./groups";
import { createLoader } from "./loader";
import { hashOf, type Place, type Route, routeOf } from "./route";
import {
  loadChecks,
  loadConnection,
  saveChecks,
  saveConnection,
  takeSettingsNotice,
} from "./settings";
import { dropKept, ENDED, keepPlace, offerAccounts, takeSignInError } from "./signin";
import { callLabel } from "./thread";
import {
  applyDeltas,
  applyEvents,
  emptyTranscript,
  markLiveStale,
  shownStatusOf,
  type Transcript,
} from "./transcript";
import { workspaceOf } from "./workspace";

export interface OutboxMessage {
  messageId: string;
  text: string;
  delivery: Delivery;
  failed: string | null;
}

/** Where the thread of a session opens that was stepped to from another attempt at a message. */
export interface Landing {
  /** The event before the message. */
  seq: number;
  /** How far under the pane's top edge the message ended, in px. It ends there again. */
  bottom: number;
  /** The control that was pressed. The one in its place gets the focus. */
  by: "previous" | "next";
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
  /** Null opens the thread at its end. */
  landing: Landing | null;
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

/**
 * Signing in through an identity provider, on a server that has one. Only the server the page
 * came from can take the cookie it gives, and a key is used instead of it.
 */
export type SignIn =
  /** Not how this page gets in: a key, another server, or a server that signs nobody in. */
  | { at: "none" }
  /** The server is being asked, before anything else, how one gets in. */
  | { at: "checking" }
  | { at: "in"; provider: string; email: string; name: string }
  /** `why` says what became of the last sign-in, when there is something to say. */
  | { at: "out"; provider: string; why: string | null };

interface AppState {
  connection: Connection;
  signIn: SignIn;
  meta: Meta | null;
  metaLoad: Load;
  /**
   * There are notes on a server whose memory is off. They stay their owner's to see and delete,
   * so the way to them stays.
   */
  keptNotes: boolean;
  sessions: SessionRecord[];
  sessionsLoad: Load;
  /** The sessions that are being deleted. They are out of the list already. */
  deleting: ReadonlySet<string>;
  /** Where the next page of older sessions starts; null when everything is listed. */
  olderCursor: string | null;
  route: Route;
  open: OpenSession | null;
  /** The sessions that have been open since the page was loaded, the last one first. */
  visited: readonly string[];
  /** The open session's family. Null until it is read, and when the server cannot say. */
  family: SessionFamily | null;
  /** Why the family could not be read the last time it was asked for. */
  familyError: string | null;
  /** The session that comes on screen as soon as its log has been read: see `stepTo`. */
  arriving: string | null;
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
  /** A request or the stream was refused: the key is not accepted, or the sign-in is over. */
  refused: () => void;
  signOut: () => Promise<void>;
  navigate: (place: Place) => void;
  /** Open the current session's stream again after it failed for good. */
  reopen: () => void;
  /**
   * Go to another attempt at a message. What is on screen stays until the log of the other
   * session is here, and the message stays where it is.
   */
  stepTo: (id: string, landing: Landing) => void;
  refreshFamily: () => Promise<void>;
  refreshSessions: () => Promise<void>;
  loadOlderSessions: () => Promise<void>;
  startSession: (input: {
    title: string;
    config: PartialSessionConfig;
    checks: Check[];
    text: string;
  }) => Promise<void>;
  renameSession: (id: string, title: string) => Promise<void>;
  /**
   * The ids of a session and all sessions forked from the same first one, as the server has them:
   * each before the one it was forked from, and the first one last.
   */
  wholeFamily: (id: string) => Promise<string[]>;
  /**
   * Delete sessions one after the other, in the order given. It ends at the first one that cannot
   * be deleted, and the notice says so: that one and the ones after it are listed again.
   */
  deleteSessions: (ids: readonly string[]) => Promise<void>;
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

/** Works on a plain http address too, where the browser has no `crypto.randomUUID`. */
function newMessageId(): string {
  const bytes = crypto.getRandomValues(new Uint8Array(16));
  return `msg_${Array.from(bytes, (byte) => byte.toString(16).padStart(2, "0")).join("")}`;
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
  const who = item.delegation === null ? "the agent" : "a sub-agent";
  return `${who} ${words.charAt(0).toLowerCase()}${words.slice(1)}`;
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
export const api: Api = createApi(() => useApp.getState().connection, {
  onBusy: (waiting) => {
    waitingOnBusyServer += waiting ? 1 : -1;
    useApp.setState({ busy: waitingOnBusyServer > 0 });
  },
  onRefused: () => useApp.getState().refused(),
});

const NO_SIGN_IN: SignIn = { at: "none" };
/** How long the page waits at its start to learn how one gets in, before it goes on without. */
const ASK_WITHIN_MS = 3000;

/** A sign-in's cookie gets in only at the page's own origin, and only where no key is given. */
const byCookie = ({ baseUrl, apiKey }: Connection) =>
  apiKey === "" && (baseUrl === "" || baseUrl === globalThis.location.origin);

async function askSignIn(withinMs: number, why: string | null = null): Promise<SignIn> {
  const visitor = await askVisitor(withinMs);
  if (!visitor) return NO_SIGN_IN;
  const { provider, user } = visitor;
  if (!user) return { at: "out", provider, why };
  offerAccounts(false);
  return { at: "in", provider, email: user.email, name: user.name };
}

/** The messages sent from this tab that the log does not have. */
const unsent = (open: OpenSession | null) =>
  open?.outbox.filter((m) => !open.transcript.messageIds.has(m.messageId)).map((m) => m.text) ?? [];

/** What the files panel and the "files changed" rows show: see `workspace.ts` and `loader.ts`. */
export const loader = createLoader();
export const workspace = workspaceOf(api);

export const useApp = create<AppState>()((set, get) => {
  let stream: StreamHandle | null = null;
  let pending: (SessionEvent | Delta)[] = [];
  let flushHandle: number | null = null;
  let pollTimer: ReturnType<typeof setInterval> | undefined;
  /**
   * The session that is about to take the place of the open one: a fork, or another attempt. Its
   * log is read out of sight and what is on screen stays, so that the thread, most of which is the
   * same, does not go away and come back. What is read of its family meanwhile comes with it.
   * `settled` is called once it is on screen, or once the user has gone somewhere else.
   */
  let coming: {
    session: OpenSession;
    family: SessionFamily | null;
    settled: () => void;
  } | null = null;
  /** Counts the requests for a family. Only the newest one's answer is used. */
  let familyAsked = 0;
  /** Sessions from pages after the first. The poll refreshes only the first page. */
  let older: SessionRecord[] = [];
  /** A sign-out is under way, and the requests it leaves behind are refused. */
  let signingOut = false;

  /** The session `id` as it is on screen, or as far as it has been read out of sight. */
  const find = (id: string): OpenSession | null => {
    if (coming?.session.id === id) return coming.session;
    const open = get().open;
    return open?.id === id ? open : null;
  };

  const patchOpen = (id: string, patch: (open: OpenSession) => Partial<OpenSession>) => {
    const session = find(id);
    if (!session) return;
    const next = { ...session, ...patch(session) };
    if (coming?.session !== session) {
      set({ open: next });
      return;
    }
    coming.session = next;
    // It comes on screen with its history, or with what there is to say about why it has none.
    const { phase } = next.stream;
    const replayed = next.transcript.lastSeq >= next.historyEnd;
    if (replayed || phase === "failed" || phase === "reconnecting") {
      show(next, coming.family);
      settle();
    }
  };

  /** Puts another session on screen. */
  const show = (session: OpenSession, family: SessionFamily | null) => {
    const { visited, files } = get();
    set({
      open: session,
      family,
      visited: [session.id, ...visited.filter((id) => id !== session.id)],
      files: { ...files, at: null, path: null },
    });
  };

  const settle = () => {
    const settled = coming?.settled;
    coming = null;
    set({ arriving: null });
    settled?.();
  };

  const fail = (error: unknown) => set({ notice: describeError(error) });

  /** Apply everything that arrived since the last frame in one store update. */
  const flush = (id: string) => {
    flushHandle = null;
    const batch = pending;
    pending = [];
    const open = find(id);
    if (!open || batch.length === 0) return;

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
    if (said) set({ announcement: said });
    patchOpen(id, () => ({ transcript }));
    if (fresh.some((e) => e.data.type === "run.completed" || e.data.type === "run.started")) {
      void get().refreshSessions();
    }
    if (fresh.some((e) => e.data.type === "run.completed" && e.seq > open.historyEnd)) {
      void get().refreshFamily();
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

  const unread = (id: string, landing: Landing | null = null): OpenSession => {
    const known = get().sessions.find((s) => s.id === id) ?? null;
    return {
      id,
      record: known,
      transcript: emptyTranscript,
      stream: CONNECTING,
      outbox: [],
      checks: loadChecks(id),
      // The message to land on may be newer than the list, so the server is waited for.
      historyEnd: landing ? Number.MAX_SAFE_INTEGER : (known?.head_seq ?? Number.MAX_SAFE_INTEGER),
      landing,
    };
  };

  const openSession = (id: string) => {
    settle();
    const { family } = get();
    show(unread(id), family?.sessions.some((member) => member.id === id) ? family : null);
    set({ familyError: null });
    read(id);
  };

  /** Goes to session `id` with what is on screen staying there meanwhile: see `coming`. */
  const openQuietly = (
    id: string,
    landing: Landing | null,
    family: SessionFamily | null,
  ): Promise<void> => {
    settle();
    const settled = new Promise<void>((resolve) => {
      coming = { session: unread(id, landing), family, settled: resolve };
    });
    set({ arriving: id });
    read(id);
    get().navigate({ view: "session", id });
    return settled;
  };

  /** Reads session `id` from the start of its log, and its family. */
  const read = (id: string) => {
    closeStream();
    void get().refreshFamily();
    api
      .getSession(id)
      .then((record) => patchOpen(id, () => ({ record, historyEnd: record.head_seq })))
      .catch((error: unknown) => {
        // A missing session or a refused key is reported by the stream, in its own state.
        const reported = error instanceof ApiError && (error.refused || error.status === 404);
        if (reported || !find(id)) return;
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
        if (state.cause === "refused") get().refused();
      },
    });
  };

  const post = async (id: string, message: OutboxMessage) => {
    try {
      const checks = find(id)?.checks ?? [];
      await api.postMessage(id, {
        text: message.text,
        message_id: message.messageId,
        delivery: message.delivery,
        checks: checks.length > 0 ? checks : undefined,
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

  const sendIn = (id: string, text: string, delivery: Delivery) => {
    const message: OutboxMessage = {
      messageId: newMessageId(),
      text,
      delivery,
      failed: null,
    };
    patchOpen(id, (open) => ({ outbox: [...open.outbox, message] }));
    void post(id, message);
  };

  /**
   * Fork the open session, send `text` in the fork if there is one, and open it. Resolves to why
   * not, when there is no fork.
   */
  const fork = async (seq: number, text?: string, checks?: Check[]): Promise<string | null> => {
    const open = get().open;
    if (!open) return "No session is open.";
    let record: SessionRecord;
    try {
      record = await api.fork(open.id, seq);
    } catch (error) {
      fail(error);
      return describeError(error);
    }
    saveChecks(record.id, checks ?? open.checks);
    const { sessions, family } = get();
    set({ sessions: [record, ...sessions] });
    const grown = family && withFork(family, record, text ?? null, open.transcript);
    const opened = openQuietly(record.id, null, grown);
    if (text !== undefined) sendIn(record.id, text, "after_turn");
    await opened;
    return null;
  };

  /** Puts away what was read from the server. */
  const forget = () => {
    closeStream();
    settle();
    loader.clear();
    older = [];
    set({
      meta: null,
      keptNotes: false,
      sessions: [],
      sessionsLoad: { state: "loading" },
      olderCursor: null,
      open: null,
      visited: [],
      family: null,
      keyRefused: false,
    });
  };

  /** Takes what was learnt about the sign-in. Signed out, nothing of the page stays. */
  const take = (signIn: SignIn) => {
    if (signIn.at === "out") {
      forget();
      set({ notice: null, busy: false, announcement: "" });
    }
    set({ signIn });
  };

  /** Finds out how this page gets in, then shows what the address names and reads the list. */
  const enter = async (why: string | null = null) => {
    const { connection } = get();
    let signIn: SignIn = NO_SIGN_IN;
    if (byCookie(connection)) {
      set({ signIn: { at: "checking" } });
      signIn = await askSignIn(ASK_WITHIN_MS, why);
      if (get().connection !== connection) return;
    }
    take(signIn);
    if (signIn.at === "out") return;
    applyRoute(get().route);
    get().connect();
  };

  /** Asks once more, with time to answer, after what it says turned out not to be all. */
  const askAgain = async (connection: Connection) => {
    const signIn = await askSignIn(30_000);
    if (get().connection === connection && signIn.at !== "none") take(signIn);
  };

  const applyRoute = (route: Route) => {
    set({ route, notice: null });
    const { at } = get().signIn;
    // Nothing of the address is asked for before it is known who may see it.
    if (at === "checking" || at === "out") return;
    if (route.view === "session") {
      if ((coming?.session ?? get().open)?.id !== route.id) openSession(route.id);
    } else {
      closeStream();
      settle();
      familyAsked += 1;
      set({ open: null, family: null, familyError: null });
    }
  };

  const saved = loadConnection();

  return {
    connection: saved,
    // Where a cookie may be the way in, nothing is drawn before the server has said: the shell
    // must not flash up before a sign-in screen, or take the words a sign-in kept for it.
    signIn: byCookie(saved) ? { at: "checking" } : NO_SIGN_IN,
    meta: null,
    metaLoad: { state: "loading" },
    keptNotes: false,
    sessions: [],
    sessionsLoad: { state: "loading" },
    deleting: new Set(),
    olderCursor: null,
    route: { view: "new" },
    open: null,
    visited: [],
    family: null,
    familyError: null,
    arriving: null,
    files: { open: false, at: null, tab: "changes", path: null },
    busy: false,
    keyRefused: false,
    announcement: "",
    notice: null,

    boot: () => {
      if (pollTimer !== undefined) return;
      const follow = () => applyRoute(routeOf(globalThis.location.hash));
      globalThis.addEventListener("hashchange", follow);
      const why = takeSignInError();
      const reset = takeSettingsNotice();
      set({ route: routeOf(globalThis.location.hash) });
      void enter(why).then(() => {
        if (reset) set({ notice: reset });
      });
      let polling = false;
      pollTimer = setInterval(async () => {
        // On a slow network an answer can take longer than the time to the next poll. Another
        // request would not bring it sooner, and would take the line from what the user does.
        const { keyRefused, signIn } = get();
        const shut = keyRefused || signIn.at === "checking" || signIn.at === "out";
        if (polling || shut || document.visibilityState !== "visible") return;
        polling = true;
        await get().refreshSessions();
        polling = false;
      }, 5000);
    },

    connect: () => {
      set({ metaLoad: { state: "loading" }, keyRefused: false });
      api
        .meta()
        .then((meta) => {
          set({ meta, metaLoad: { state: "ready" } });
          // The server did not say in time at the start who is signed in.
          const { signIn, connection } = get();
          if (meta.auth === "oidc" && signIn.at === "none" && byCookie(connection)) {
            void askAgain(connection);
          }
          if (meta.memory) return;
          // Nothing is lost when this cannot be told: the address of the page still works.
          api.memories(1).then(
            (page) => set({ keptNotes: page.memories.length > 0 }),
            () => undefined,
          );
        })
        .catch((error) => set({ metaLoad: { state: "error", message: describeError(error) } }));
      void get().refreshSessions();
    },

    setConnection: (next) => {
      saveConnection(next);
      forget();
      set({ connection: next });
      void enter();
    },

    refused: () => {
      const { signIn, connection, open, keyRefused } = get();
      if (signingOut) return;
      if (signIn.at === "in") {
        keepPlace(unsent(open));
        take({ at: "out", provider: signIn.provider, why: ENDED });
      } else if (signIn.at === "none" && !keyRefused) {
        set({ keyRefused: true });
        // Without a key, at the page's own origin, the way in may be a sign-in after all.
        if (byCookie(connection)) void askAgain(connection);
      }
    },

    signOut: async () => {
      const { signIn } = get();
      if (signIn.at !== "in" || signingOut) return;
      signingOut = true;
      try {
        // An admin session of this browser ends with the sign-in. Its code is not the chat's.
        const { endAdminSession } = await import("../admin/gate");
        await endAdminSession();
        await endSignIn();
      } catch (error) {
        // A sign-in that had ended already is as signed out as can be.
        if (!(error instanceof ApiError && error.status === 401)) {
          set({ notice: `You are still signed in. ${describeError(error)}` });
          return;
        }
      } finally {
        signingOut = false;
      }
      dropKept(true);
      // Whoever signs in next picks their account, and starts from the beginning.
      offerAccounts(true);
      history.replaceState(history.state, "", globalThis.location.pathname);
      set({ route: { view: "new" } });
      take({ at: "out", provider: signIn.provider, why: null });
    },

    // The route is applied at once, not on the hashchange that follows, so a caller can act on
    // the opened session in the same tick.
    navigate: (place) => {
      applyRoute(place);
      const hash = hashOf(place);
      if (globalThis.location.hash !== hash) globalThis.location.hash = hash;
    },

    reopen: () => {
      const open = get().open;
      if (open) openSession(open.id);
    },

    stepTo: (id, landing) => {
      if (coming?.session.id !== id) void openQuietly(id, landing, get().family);
    },

    refreshFamily: async () => {
      const id = (coming?.session ?? get().open)?.id;
      if (id === undefined) return;
      familyAsked += 1;
      const asked = familyAsked;
      try {
        const family = await api.family(id);
        if (asked !== familyAsked) return;
        set({ familyError: null });
        if (coming) coming.family = reread(coming.family, family);
        else set({ family: reread(get().family, family) });
      } catch (error) {
        // What was read before stays. Without it there is nothing to show, and nothing is said.
        if (asked === familyAsked) set({ familyError: describeError(error) });
      }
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
        const known = get().family;
        if (known) {
          const { family, outdated } = withList(known, sessions, open?.id ?? null);
          set({ family });
          if (outdated) void get().refreshFamily();
        }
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

    wholeFamily: async (id) => {
      const family = await api.family(id);
      if (!family.truncated) return family.sessions.map((session) => session.id).reverse();
      // The server leaves out the ones that are the most forks away. The last ones it lists may
      // have forks among those, so the family is read from the list of all sessions instead.
      const all: SessionRecord[] = [];
      let before: string | undefined;
      do {
        const page = await api.listSessions(before);
        all.push(...page.sessions);
        before = page.next_before ?? undefined;
      } while (before !== undefined);
      const group = groupSessions(all).find(({ sessions }) => sessions.some((s) => s.id === id));
      return group?.sessions.map((session) => session.id) ?? [id];
    },

    deleteSessions: async (ids) => {
      set({ deleting: new Set([...get().deleting, ...ids]) });
      if (ids.includes(get().open?.id ?? "")) get().navigate({ view: "new" });
      let deleted = 0;
      try {
        for (const id of ids) {
          await api.deleteSession(id).catch((error: unknown) => {
            // It is gone already.
            if (!(error instanceof ApiError && error.status === 404)) throw error;
          });
          deleted += 1;
          saveChecks(id, []);
          older = older.filter((s) => s.id !== id);
          set({ sessions: get().sessions.filter((s) => s.id !== id) });
        }
      } catch (error) {
        const much =
          deleted === 0
            ? "No session was deleted."
            : `Only ${deleted} of ${ids.length} sessions could be deleted.`;
        set({ notice: `${much} ${describeError(error)}` });
      }
      set({ deleting: new Set([...get().deleting].filter((id) => !ids.includes(id))) });
    },

    send: (text, delivery) => {
      const open = get().open;
      if (open) sendIn(open.id, text, delivery);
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

    forkAndSend: fork,

    dismissNotice: () => set({ notice: null }),
  };
});

/** A session's status for display: the open session's log is fresher than the polled record. */
export function liveStatus(record: SessionRecord, open: OpenSession | null): SessionStatus {
  if (open?.id !== record.id || open.transcript.lastSeq === 0) return record.status;
  return shownStatusOf(open.transcript);
}
