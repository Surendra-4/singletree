import { beforeEach, describe, expect, it, vi } from "vitest";
import type { Note } from "../api/types";
import { useApp } from "./app";
import { noteLength, useNotes } from "./notes";

/**
 * The browser the stores run in, as far as they use one: storage, the address, and a server
 * that answers the requests named in `answers` ("METHOD path") and 404 to the rest.
 */
const server = vi.hoisted(() => {
  const requests: string[] = [];
  const answers = new Map<string, () => Response>();
  vi.stubGlobal("localStorage", {
    getItem: () => null,
    setItem: () => undefined,
    removeItem: () => undefined,
  });
  vi.stubGlobal("location", { hash: "" });
  vi.stubGlobal("fetch", async (input: RequestInfo | URL, init?: RequestInit) => {
    const { pathname, search } = new URL(String(input), "http://srv");
    const method = init?.method ?? "GET";
    requests.push(`${method} ${pathname}${search}`);
    const answer = answers.get(`${method} ${pathname}`);
    if (answer) return answer();
    return new Response(JSON.stringify({ error: { kind: "not_found", message: "no note" } }), {
      status: 404,
    });
  });
  return { requests, answers };
});

const json = (status: number, body: unknown) => new Response(JSON.stringify(body), { status });

const note = (id: string): Note => ({
  id,
  tenant_id: "tenant_1",
  text: `The note ${id}.`,
  created_at: "2026-01-01T12:00:00Z",
  written_by: "user",
  session_id: null,
});

const page =
  (ids: string[], next: string | null = null) =>
  () =>
    json(200, { memories: ids.map(note), next_before: next });

const notes = () => useNotes.getState();
const listed = () => notes().notes?.map(({ id }) => id);

beforeEach(async () => {
  server.requests.length = 0;
  server.answers.clear();
  server.answers.set("GET /v1/memories", page(["n3", "n2"], "n2"));
  await notes().read();
});

describe("the list of notes", () => {
  it("is read a page at a time, newest first", async () => {
    expect(listed()).toEqual(["n3", "n2"]);
    server.answers.set("GET /v1/memories", page(["n1"]));
    await notes().readOlder();
    expect(server.requests.at(-1)).toBe("GET /v1/memories?limit=50&before=n2");
    expect(listed()).toEqual(["n3", "n2", "n1"]);
    expect(notes().cursor).toBeNull();
  });

  it("puts a new note first and leaves the list alone for one that was kept already", async () => {
    server.answers.set("POST /v1/memories", () => json(201, note("n4")));
    expect(await notes().add("The note n4.")).toBe("added");
    server.answers.set("POST /v1/memories", () => json(200, note("n0")));
    expect(await notes().add("The note n0.")).toBe("kept");
    expect(listed()).toEqual(["n4", "n3", "n2"]);
  });

  it("drops a note that is deleted, also one that was deleted already", async () => {
    server.answers.set("DELETE /v1/memories/n3", () => new Response(null, { status: 204 }));
    expect(await notes().remove("n3")).toBe("deleted");
    expect(await notes().remove("n2")).toBe("gone");
    expect(listed()).toEqual([]);
    // Older ones are still to be read, so there is still something to come here for.
    expect(useApp.getState().keptNotes).toBe(true);
  });

  it("is empty once all are deleted, and then nothing is kept", async () => {
    server.answers.set("DELETE /v1/memories", () => new Response(null, { status: 204 }));
    await notes().removeAll();
    expect(listed()).toEqual([]);
    expect(notes().cursor).toBeNull();
    expect(useApp.getState().keptNotes).toBe(false);
  });

  it("says why it could not be read, and keeps what it had", async () => {
    server.answers.set("GET /v1/memories", () =>
      json(500, { error: { kind: "internal", message: "the store is away" } }),
    );
    await notes().read();
    expect(notes().failed).toBe("The store is away.");
    expect(listed()).toEqual(["n3", "n2"]);
  });

  it("is another one on another server", () => {
    useApp.getState().setConnection({ baseUrl: "http://other", apiKey: "" });
    expect(notes().notes).toBeNull();
  });

  it("is gone when the person signs out", () => {
    useApp.setState({ signIn: { at: "out", provider: "Example ID", why: null } });
    expect(notes().notes).toBeNull();
    useApp.setState({ signIn: { at: "none" } });
  });

  it("asks once for a session that a note came from, and knows when it is deleted", async () => {
    notes().findSources(["ses_gone", "ses_gone"]);
    await vi.waitFor(() => expect(notes().sources).toEqual({ ses_gone: null }));
    notes().findSources(["ses_gone"]);
    expect(server.requests.filter((r) => r === "GET /v1/sessions/ses_gone")).toHaveLength(1);
  });
});

describe("the length of a note", () => {
  it("is that of the one line the server keeps", () => {
    expect(noteLength("  Use \n\t tabs.\u00a0\u3000 ")).toBe("Use tabs.".length);
    expect(noteLength("a\u001c\u0085b")).toBe(3);
    expect(noteLength(" \n ")).toBe(0);
  });

  it("counts characters, not the halves some are written in", () => {
    expect(noteLength("\u{1F333}\u{1F333}")).toBe(2);
  });

  it("counts what only the browser takes for space", () => {
    expect(noteLength("a\ufeff\ufeffb")).toBe(4);
  });
});

describe("notes kept while memory is off", () => {
  it("leave the way to them open", async () => {
    server.answers.set("GET /v1/meta", () => json(200, { memory: false }));
    useApp.setState({ keptNotes: false });
    useApp.getState().connect();
    await vi.waitFor(() => expect(useApp.getState().keptNotes).toBe(true));
    expect(server.requests).toContain("GET /v1/memories?limit=1");
  });
});
