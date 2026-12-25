// What the files panel and the "files changed" rows load from the workspace routes: a listing,
// a file, what changed between two snapshots, and one changed file's two sides. They are
// resources for the loader, so equal requests are made once and stop when nobody waits for them.

import { type Api, ApiError } from "../api/client";
import type { DirEntry, FileChange } from "../api/types";
import { diffLines, diffStats } from "../diff/lines";
import type { Resource } from "./loader";
import type { Source } from "./points";

export type FileBody =
  | { kind: "text"; text: string }
  | { kind: "binary"; bytes: number }
  /** Over the size the server serves: there is nothing to show. */
  | { kind: "too_large" };

/** A changed file before and after. A side is null when the file was not there. */
export interface FileSides {
  before: FileBody | null;
  after: FileBody | null;
}

export interface FileStat extends FileChange {
  /** Lines added and removed. Null when a side is not text, or the file is past `STAT_FILES`. */
  added: number | null;
  removed: number | null;
}

/**
 * How many changed files have their lines counted. Counting reads both sides of a file, and
 * the server allows a key only so many requests a minute.
 */
export const STAT_FILES = 8;

const UNCOUNTED = { added: null, removed: null };

function countLines({ before, after }: FileSides): Pick<FileStat, "added" | "removed"> {
  if (before !== null && before.kind !== "text") return UNCOUNTED;
  if (after !== null && after.kind !== "text") return UNCOUNTED;
  return diffStats(diffLines(before?.text ?? "", after?.text ?? ""));
}

export type Workspace = ReturnType<typeof workspaceOf>;

export function workspaceOf(api: Pick<Api, "listFiles" | "fileContent" | "diff">) {
  const snapshotOf = (source: Source) => (source.from === "snapshot" ? source.id : undefined);
  const nameOf = (source: Source) =>
    source.from === "snapshot" ? ["snapshot", source.id] : ["live", source.revision];

  /** The files of the workspace, folders included, as the server lists them. */
  const listing = (sessionId: string, source: Source): Resource<DirEntry[]> => ({
    key: JSON.stringify(["listing", sessionId, nameOf(source)]),
    load: async (signal) => (await api.listFiles(sessionId, snapshotOf(source), signal)).entries,
  });

  const file = (sessionId: string, source: Source, path: string): Resource<FileBody> => ({
    key: JSON.stringify(["file", sessionId, nameOf(source), path]),
    load: async (signal) => {
      let bytes: Uint8Array;
      try {
        bytes = await api.fileContent(sessionId, path, snapshotOf(source), signal);
      } catch (error) {
        if (error instanceof ApiError && error.status === 413) return { kind: "too_large" };
        throw error;
      }
      return bytes.includes(0)
        ? { kind: "binary", bytes: bytes.length }
        : { kind: "text", text: new TextDecoder().decode(bytes) };
    },
  });

  /** The files that differ between two snapshots; `from` null is the empty workspace. */
  const changes = (sessionId: string, from: string | null, to: string): Resource<FileChange[]> => ({
    key: JSON.stringify(["changes", sessionId, from, to]),
    load: async (signal) =>
      from === to ? [] : (await api.diff(sessionId, to, from ?? undefined, signal)).changes,
  });

  const sides = (
    sessionId: string,
    from: string | null,
    to: string,
    change: FileChange,
  ): Resource<FileSides> => ({
    key: JSON.stringify(["sides", sessionId, from, to, change.path, change.change]),
    load: async (_signal, use) => {
      const at = (id: string) => use(file(sessionId, { from: "snapshot", id }, change.path));
      const [before, after] = await Promise.all([
        change.change === "added" || from === null ? null : at(from),
        change.change === "deleted" ? null : at(to),
      ]);
      return { before, after };
    },
  });

  /** `changes` with the lines added and removed in each of the first `STAT_FILES` files. */
  const stats = (sessionId: string, from: string | null, to: string): Resource<FileStat[]> => ({
    key: JSON.stringify(["stats", sessionId, from, to]),
    load: async (signal, use) => {
      const counted: FileStat[] = [];
      for (const [at, change] of (await use(changes(sessionId, from, to))).entries()) {
        signal.throwIfAborted();
        const lines =
          at < STAT_FILES ? countLines(await use(sides(sessionId, from, to, change))) : UNCOUNTED;
        counted.push({ ...change, ...lines });
      }
      return counted;
    },
  });

  return { listing, file, changes, sides, stats };
}
