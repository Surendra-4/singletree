import { describe, expect, it, vi } from "vitest";
import { createApi } from "../api/client";
import { createLoader, type Loader, type Resource } from "./loader";
import type { Source } from "./points";
import { STAT_FILES, workspaceOf } from "./workspace";

type Files = Record<string, string>;

const TOO_LARGE = "more than the server serves";

/**
 * The workspace routes of a server with these snapshots and these files now, behind a fetch
 * that notes every request. A request that contains `held`, when that is set, gets no answer
 * until it is stopped.
 */
function serverWith(snapshots: Record<string, Files>, now: Files = {}) {
  const requests: string[] = [];
  const signals: AbortSignal[] = [];
  const state = { held: "" };

  const answer = (url: URL): Response => {
    const query = url.searchParams;
    /** The files of the snapshot that the query names under `name`, or null when it names none. */
    const named = (name: string): Files | null => {
      const id = query.get(name);
      return id === null ? null : (snapshots[id] ?? {});
    };
    const json = (status: number, body: unknown) => new Response(JSON.stringify(body), { status });
    const route = url.pathname.replace("/v1/sessions/s/", "");
    if (route === "files") {
      const entries = Object.entries(named("snapshot") ?? now).map(([path, text]) => ({
        path,
        is_dir: false,
        size: text.length,
      }));
      return json(200, { entries });
    }
    if (route === "files/content") {
      const text = (named("snapshot") ?? now)[query.get("path") ?? ""];
      if (text === undefined)
        return json(404, { error: { kind: "not_found", message: "no file there" } });
      if (text === TOO_LARGE)
        return json(413, { error: { kind: "file_too_large", message: "over the limit" } });
      return new Response(text);
    }
    const before = named("from") ?? {};
    const after = named("to") ?? {};
    const changes = [...new Set([...Object.keys(before), ...Object.keys(after)])]
      .sort()
      .filter((path) => before[path] !== after[path])
      .map((path) => ({
        path,
        change: !(path in before) ? "added" : path in after ? "modified" : "deleted",
      }));
    return json(200, { changes });
  };

  const fetchImpl = ((input: RequestInfo | URL, init?: RequestInit) => {
    const url = new URL(String(input));
    const request = `${url.pathname.replace("/v1/sessions/s/", "")}${url.search}`;
    requests.push(request);
    const signal = init?.signal;
    if (signal) signals.push(signal);
    if (state.held === "" || !request.includes(state.held)) return Promise.resolve(answer(url));
    return new Promise<Response>((_resolve, reject) => {
      signal?.addEventListener("abort", () => reject(signal.reason));
    });
  }) as typeof fetch;

  const api = createApi(() => ({ baseUrl: "http://srv", apiKey: "" }), { fetchImpl });
  return { requests, signals, state, loader: createLoader(), workspace: workspaceOf(api) };
}

/** Watch `resource` until it has loaded, and return what it loaded. */
async function loaded<T>(loader: Loader, resource: Resource<T>): Promise<T> {
  loader.watch(resource, () => undefined);
  await vi.waitFor(() => expect(loader.read(resource).state).not.toBe("loading"));
  const result = loader.read(resource);
  if (result.state !== "ready") throw new Error(result.state === "error" ? result.message : "");
  return result.data;
}

const at = (id: string): Source => ({ from: "snapshot", id });
const live = (revision: string): Source => ({ from: "live", revision });

const BEFORE: Files = {
  "a.py": "one\ntwo\nthree\n",
  "big.log": TOO_LARGE,
  "logo.png": "\0PNG 1",
  "old.txt": "bye\n",
};
const AFTER: Files = {
  "a.py": "one\n2\nthree\nfour\n",
  "big.log": TOO_LARGE,
  "logo.png": "\0PNG 2",
  "new.md": "# hi\nthere\n",
};

describe("a listing", () => {
  it("is read from the snapshot of a past point and from the workspace for now", async () => {
    const { loader, workspace, requests } = serverWith({ snap_1: BEFORE }, { "now.txt": "hi" });
    expect((await loaded(loader, workspace.listing("s", at("snap_1")))).map((e) => e.path)).toEqual(
      Object.keys(BEFORE),
    );
    expect(await loaded(loader, workspace.listing("s", live("1.0")))).toEqual([
      { path: "now.txt", is_dir: false, size: 2 },
    ]);
    expect(requests).toEqual(["files?snapshot=snap_1", "files"]);
  });

  it("is asked for again when the workspace has a new revision, and only then", async () => {
    const { loader, workspace, requests } = serverWith({}, { "now.txt": "hi" });
    await loaded(loader, workspace.listing("s", live("1.0")));
    await loaded(loader, workspace.listing("s", live("1.0")));
    expect(requests).toHaveLength(1);
    await loaded(loader, workspace.listing("s", live("2.0")));
    expect(requests).toHaveLength(2);
  });

  it("is stopped when the panel turns to another point before it arrived", () => {
    const { loader, workspace, signals, state } = serverWith({ snap_1: BEFORE, snap_2: AFTER });
    state.held = "files";
    const leave = loader.watch(workspace.listing("s", at("snap_1")), () => undefined);
    leave();
    loader.watch(workspace.listing("s", at("snap_2")), () => undefined);
    expect(signals.map((signal) => signal.aborted)).toEqual([true, false]);
  });
});

describe("a file", () => {
  it("is text, or binary with its size, or too large to show", async () => {
    const { loader, workspace } = serverWith({ snap_1: BEFORE });
    const file = (path: string) => loaded(loader, workspace.file("s", at("snap_1"), path));
    expect(await file("a.py")).toEqual({ kind: "text", text: "one\ntwo\nthree\n" });
    expect(await file("logo.png")).toEqual({ kind: "binary", bytes: 6 });
    expect(await file("big.log")).toEqual({ kind: "too_large" });
  });

  it("fails in the server's words when it is not there", async () => {
    const { loader, workspace } = serverWith({ snap_1: BEFORE });
    await expect(loaded(loader, workspace.file("s", at("snap_1"), "gone.py"))).rejects.toThrow(
      "No file there.",
    );
  });

  it("is read from the workspace for now", async () => {
    const { loader, workspace, requests } = serverWith({}, { "now.txt": "hi" });
    expect(await loaded(loader, workspace.file("s", live("1.0"), "now.txt"))).toEqual({
      kind: "text",
      text: "hi",
    });
    expect(requests).toEqual(["files/content?path=now.txt"]);
  });
});

describe("what changed between two snapshots", () => {
  it("lists the files that differ, against the empty workspace when there is no first one", async () => {
    const { loader, workspace, requests } = serverWith({ snap_1: BEFORE, snap_2: AFTER });
    expect(await loaded(loader, workspace.changes("s", "snap_1", "snap_2"))).toEqual([
      { path: "a.py", change: "modified" },
      { path: "logo.png", change: "modified" },
      { path: "new.md", change: "added" },
      { path: "old.txt", change: "deleted" },
    ]);
    expect(
      (await loaded(loader, workspace.changes("s", null, "snap_1"))).map((c) => c.change),
    ).toEqual(["added", "added", "added", "added"]);
    expect(requests).toEqual(["diff?from=snap_1&to=snap_2", "diff?to=snap_1"]);
  });

  it("asks nothing when both are the same snapshot", async () => {
    const { loader, workspace, requests } = serverWith({ snap_1: BEFORE });
    expect(await loaded(loader, workspace.changes("s", "snap_1", "snap_1"))).toEqual([]);
    expect(requests).toEqual([]);
  });

  it("counts the lines added and removed in each file that is text", async () => {
    const { loader, workspace } = serverWith({ snap_1: BEFORE, snap_2: AFTER });
    expect(await loaded(loader, workspace.stats("s", "snap_1", "snap_2"))).toEqual([
      { path: "a.py", change: "modified", added: 2, removed: 1 },
      { path: "logo.png", change: "modified", added: null, removed: null },
      { path: "new.md", change: "added", added: 2, removed: 0 },
      { path: "old.txt", change: "deleted", added: 0, removed: 1 },
    ]);
    expect(await loaded(loader, workspace.stats("s", null, "snap_1"))).toEqual([
      { path: "a.py", change: "added", added: 3, removed: 0 },
      { path: "big.log", change: "added", added: null, removed: null },
      { path: "logo.png", change: "added", added: null, removed: null },
      { path: "old.txt", change: "added", added: 1, removed: 0 },
    ]);
  });

  it("reads each side of each file once, whoever else wants it", async () => {
    const { loader, workspace, requests } = serverWith({ snap_1: BEFORE, snap_2: AFTER });
    await loaded(loader, workspace.stats("s", "snap_1", "snap_2"));
    expect(requests.toSorted()).toEqual([
      "diff?from=snap_1&to=snap_2",
      "files/content?path=a.py&snapshot=snap_1",
      "files/content?path=a.py&snapshot=snap_2",
      "files/content?path=logo.png&snapshot=snap_1",
      "files/content?path=logo.png&snapshot=snap_2",
      "files/content?path=new.md&snapshot=snap_2",
      "files/content?path=old.txt&snapshot=snap_1",
    ]);

    const change = { path: "a.py", change: "modified" } as const;
    expect(await loaded(loader, workspace.sides("s", "snap_1", "snap_2", change))).toEqual({
      before: { kind: "text", text: BEFORE["a.py"] },
      after: { kind: "text", text: AFTER["a.py"] },
    });
    await loaded(loader, workspace.changes("s", "snap_1", "snap_2"));
    await loaded(loader, workspace.file("s", at("snap_2"), "a.py"));
    expect(requests).toHaveLength(7);
  });

  it("gives a file that was added or deleted one side only", async () => {
    const { loader, workspace } = serverWith({ snap_1: BEFORE, snap_2: AFTER });
    const sides = (path: string, change: "added" | "deleted") =>
      loaded(loader, workspace.sides("s", "snap_1", "snap_2", { path, change }));
    expect(await sides("new.md", "added")).toEqual({
      before: null,
      after: { kind: "text", text: "# hi\nthere\n" },
    });
    expect(await sides("old.txt", "deleted")).toEqual({
      before: { kind: "text", text: "bye\n" },
      after: null,
    });
  });

  it("counts lines in the first files only when many changed", async () => {
    const many = Object.fromEntries(
      Array.from({ length: STAT_FILES + 2 }, (_unused, n) => [
        `f${String(n).padStart(2, "0")}`,
        "x\n",
      ]),
    );
    const { loader, workspace, requests } = serverWith({ snap_1: many });
    const stats = await loaded(loader, workspace.stats("s", null, "snap_1"));
    expect(stats.map((file) => file.added)).toEqual([
      ...Array.from({ length: STAT_FILES }, () => 1),
      null,
      null,
    ]);
    expect(requests).toHaveLength(1 + STAT_FILES);
  });

  it("stops counting, and the reads it was waiting for, when nobody waits for the counts", async () => {
    const { loader, workspace, requests, signals, state } = serverWith({ snap_1: BEFORE });
    state.held = "logo.png";
    const stats = workspace.stats("s", null, "snap_1");
    const leave = loader.watch(stats, () => undefined);
    // The diff, then a.py, big.log and logo.png, which gets no answer.
    await vi.waitFor(() => expect(requests).toHaveLength(4));
    leave();
    await new Promise((done) => setTimeout(done, 0));
    expect(signals.at(-1)?.aborted).toBe(true);
    expect(requests).toHaveLength(4);
    expect(loader.read(stats)).toEqual({ state: "loading" });
  });
});
