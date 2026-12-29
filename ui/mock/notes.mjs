// The mock's notes: what `/v1/memories` serves, what the note tools of its model do and what a new
// session with memory on is shown. The limits and the words are the server's.

import { errorInfo } from "./harness.mjs";

const MAX_NOTES = 200;
const MAX_NOTE_CHARS = 400;
const MAX_SHOWN_CHARS = 1200;
const HOUR = 3_600_000;

const oneLine = (text) => text.split(/\s+/).filter(Boolean).join(" ");
const words = (text) => new Set(text.toLowerCase().match(/[\p{L}\p{M}\p{N}]+/gu) ?? []);
const done = (output, ids = []) => ({
  ok: true,
  output,
  error: null,
  refs: ids.map((value) => ({ kind: "note", value })),
});
const failed = (kind, message) => ({
  ok: false,
  output: message,
  error: errorInfo(kind, message),
  refs: [],
});

export function createNotes(HttpError) {
  /** Oldest first, as their ids are. */
  let notes = [];
  let counter = 0;
  let max = MAX_NOTES;

  const newest = () => notes.toReversed();

  /** The note with this text, which is kept once, and whether it is new. Null when full. */
  function add(text, written_by, session_id = null, at = Date.now()) {
    const kept = notes.find((note) => note.text === text);
    if (kept) return { note: kept, created: false };
    if (notes.length >= max) return null;
    counter += 1;
    const note = {
      id: `note_${String(counter).padStart(6, "0")}`,
      tenant_id: "tenant_local",
      text,
      created_at: new Date(at).toISOString(),
      written_by,
      session_id,
    };
    notes.push(note);
    return { note, created: true };
  }

  const remove = (id) => {
    const before = notes.length;
    notes = notes.filter((note) => note.id !== id);
    return notes.length < before;
  };

  /** The tools `remember`, `recall` and `forget`. */
  function tool(name, args, session_id) {
    if (name === "remember") {
      const text = oneLine(args.text);
      if (text === "")
        return failed("invalid_arguments", "The note is empty. Write the fact to keep.");
      if (text.length > MAX_NOTE_CHARS) {
        return failed(
          "note_too_long",
          `The note has ${text.length} characters and the limit is ${MAX_NOTE_CHARS}. Say it in fewer words.`,
        );
      }
      const added = add(text, "model", session_id);
      if (!added)
        return failed(
          "memory_full",
          `The limit of ${max} saved notes is reached. Forget one first.`,
        );
      const { id } = added.note;
      return done(
        added.created ? `Saved as note ${id}.` : `This is already saved, as note ${id}.`,
        [id],
      );
    }
    if (name === "recall") {
      const wanted = words(args.query);
      const found = newest()
        .map((note) => ({
          note,
          shared: [...words(note.text)].filter((w) => wanted.has(w)).length,
        }))
        .filter(({ shared }) => shared > 0)
        .sort((a, b) => b.shared - a.shared)
        .slice(0, 5)
        .map(({ note }) => note);
      if (found.length === 0) return done("No saved note shares a word with the query.");
      return done(
        found.map((note) => `- ${note.id}: ${note.text}`).join("\n"),
        found.map((note) => note.id),
      );
    }
    if (!remove(args.id))
      return failed("not_found", `There is no saved note ${args.id}. Find the id with recall.`);
    return done(`Forgot note ${args.id}.`);
  }

  /** What a new session is shown: the newest notes that fit, as lines. */
  function shown() {
    const fit = [];
    let room = MAX_SHOWN_CHARS;
    for (const { id, text } of newest()) {
      room -= `- ${id}: ${text}`.length + 1;
      if (room < 0) break;
      fit.push({ id, text });
    }
    return fit;
  }

  /** `/v1/memories`: answers [status, body]. */
  function answer(method, path, query, body, enabled) {
    const id = path.slice("/v1/memories/".length);
    if (method === "GET" && path === "/v1/memories") {
      const limit = Number(query.get("limit") ?? 50);
      const before = query.get("before");
      const older = newest().filter((note) => before === null || note.id < before);
      const page = older.slice(0, limit);
      return [200, { memories: page, next_before: older.length > limit ? page.at(-1).id : null }];
    }
    if (method === "POST" && path === "/v1/memories") {
      if (typeof body.text !== "string" || body.text === "") {
        throw new HttpError(
          422,
          "invalid_request",
          "text: String should have at least 1 character",
        );
      }
      if (!enabled)
        throw new HttpError(
          409,
          "memory_off",
          "memory is off on this server, so it takes no notes",
        );
      const text = oneLine(body.text);
      if (text === "") throw new HttpError(422, "invalid_request", "text: the note is empty");
      if (text.length > MAX_NOTE_CHARS) {
        throw new HttpError(
          413,
          "note_too_large",
          `the note has ${text.length} characters; the limit is ${MAX_NOTE_CHARS}`,
        );
      }
      const added = add(text, "user");
      if (!added) {
        throw new HttpError(
          429,
          "too_many_notes",
          `this tenant already keeps ${max} notes; delete one to make room`,
          {
            "Retry-After": "60",
          },
        );
      }
      return [added.created ? 201 : 200, added.note];
    }
    if (method === "DELETE" && path === "/v1/memories") {
      notes = [];
      return [204];
    }
    if (method === "DELETE") {
      if (!remove(decodeURIComponent(id))) throw new HttpError(404, "not_found", `no note ${id}`);
      return [204];
    }
    throw new HttpError(404, "not_found", `No route ${method} ${path}.`);
  }

  /** The notes a fresh mock starts with: one of each kind of source. */
  function reset(now = Date.now()) {
    notes = [];
    counter = 0;
    max = MAX_NOTES;
    add("The CLI keeps its options in src/cli.py.", "model", "ses_gone00", now - 72 * HOUR);
    add("Answer in British English.", "user", null, now - 26 * HOUR);
    add(
      "Run the tests with python -m pytest -q from the project root.",
      "model",
      "ses_dates01",
      now - 2 * HOUR,
    );
  }

  /** For tests: `count` more notes of the user's, or another limit on how many are kept. */
  function set({ count = 0, limit }) {
    for (let n = 1; n <= count; n += 1) add(`Numbered note ${n}.`, "user");
    if (limit !== undefined) max = limit;
    return { notes: notes.length };
  }

  return { add, answer, reset, set, shown, tool };
}
