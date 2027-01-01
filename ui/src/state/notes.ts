// The notes that sessions keep across sessions, as the memory page shows them: read a page at a
// time, newest first, and added to and deleted from by the person who looks at them.

import { create } from "zustand";
import { ApiError, describeError } from "../api/client";
import type { Note, SessionRecord } from "../api/types";
import { api, useApp } from "./app";

const NOTES_PAGE = 50;

// What the server takes for space when it joins a note into one line.
// biome-ignore lint/suspicious/noControlCharactersInRegex: Unicode leaves these four out
const SPACE = /[\p{White_Space}\x1c-\x1f]+/u;

/** The characters of a note as the server counts them: see `note_text` in `notes.py`. */
export const noteLength = (written: string): number =>
  [...written.split(SPACE).filter(Boolean).join(" ")].length;

interface NotesState {
  /** Newest first. Null until the first page is read. */
  notes: Note[] | null;
  /** Where the next page of older notes starts. Null when all of them are listed. */
  cursor: string | null;
  /** Why the newest notes could not be read. */
  failed: string | null;
  /**
   * The sessions that notes came from and the session list does not hold, as the server has
   * them. Null is one that was deleted.
   */
  sources: Readonly<Record<string, SessionRecord | null>>;
  /** Read the newest notes, in place of what is listed. */
  read: () => Promise<void>;
  readOlder: () => Promise<void>;
  /** `kept`: a note had this text already, so there is no new one. */
  add: (text: string) => Promise<"added" | "kept">;
  /** `gone`: it had been deleted already. */
  remove: (id: string) => Promise<"deleted" | "gone">;
  removeAll: () => Promise<void>;
  findSources: (ids: readonly string[]) => void;
}

const UNREAD = { notes: null, cursor: null, failed: null, sources: {} };

export const useNotes = create<NotesState>()((set, get) => {
  /** Counts the readings of the newest notes. Only the answer to the last one is used. */
  let asked = 0;
  /** The sessions that have been asked for, answered or not. */
  const sought = new Set<string>();

  /** The list as it now is. The way to the page stays while there is something on it. */
  const list = (notes: Note[], cursor: string | null) => {
    useApp.setState({ keptNotes: notes.length > 0 || cursor !== null });
    set({ notes, cursor });
  };

  useApp.subscribe((app, before) => {
    // Another server has other notes, and nothing of a person who has signed out stays.
    const signedOut = app.signIn.at === "out" && before.signIn.at !== "out";
    if (app.connection === before.connection && !signedOut) return;
    asked += 1;
    sought.clear();
    set(UNREAD);
  });

  return {
    ...UNREAD,

    read: async () => {
      asked += 1;
      const mine = asked;
      sought.clear();
      set({ failed: null });
      try {
        const page = await api.memories(NOTES_PAGE);
        if (mine === asked) list(page.memories, page.next_before);
      } catch (error) {
        if (mine === asked) set({ failed: describeError(error) });
      }
    },

    readOlder: async () => {
      const { cursor } = get();
      if (cursor === null) return;
      const mine = asked;
      const page = await api.memories(NOTES_PAGE, cursor);
      if (mine !== asked) return;
      const listed = get().notes ?? [];
      list([...listed, ...page.memories], page.next_before);
    },

    add: async (text) => {
      const { note, kept } = await api.addMemory(text);
      const { notes, cursor } = get();
      // A note that was kept already may be further down than the list has been read.
      if (!kept && notes) list([note, ...notes], cursor);
      // A list that is still on its way was asked for before the note was there.
      else if (!kept) void get().read();
      return kept ? "kept" : "added";
    },

    remove: async (id) => {
      let outcome: "deleted" | "gone" = "deleted";
      try {
        await api.deleteMemory(id);
      } catch (error) {
        if (!(error instanceof ApiError && error.status === 404)) throw error;
        outcome = "gone";
      }
      const { notes, cursor } = get();
      if (notes) {
        const left = notes.filter((note) => note.id !== id);
        list(left, cursor);
      }
      return outcome;
    },

    removeAll: async () => {
      await api.deleteMemories();
      list([], null);
    },

    findSources: (ids) => {
      for (const id of ids) {
        if (sought.has(id)) continue;
        sought.add(id);
        const found = (record: SessionRecord | null) =>
          set({ sources: { ...get().sources, [id]: record } });
        api.getSession(id).then(found, (error: unknown) => {
          // Any other failure says nothing about the session, so no word is said about it.
          if (error instanceof ApiError && error.status === 404) found(null);
        });
      }
    },
  };
});
