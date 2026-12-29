// What a session can be given besides its files and its shell: the switches and server boxes of a
// new session, and the chip of a session that has some of it.

import type { Meta } from "../api/types";

export interface SessionTool {
  /** The switch of it in a session's features. */
  key: "web" | "memory" | "subagents";
  label: string;
  /** The server has it on. Sub-agents need nothing turned on. */
  offered: boolean;
  /** One line: what it lets the agent do on this server. */
  explain: string;
}

const OFF = "This server has it turned off now.";

/** What stands above the MCP servers, wherever they are listed. */
export const SERVERS_ARE =
  "Tools from services the operator connected. They run outside the sandbox.";

/** How a server stands: `tools` is what it adds, or null when this server no longer has it. */
export function serverWords(tools: number | null): string {
  if (tools === null) return "No longer set up on this server";
  if (tools === 0) return "Unavailable now";
  return tools === 1 ? "1 tool" : `${tools} tools`;
}

function webWords(fetch: boolean, search: boolean): string {
  if (fetch && search) {
    return "Search the web and read pages. It can open only addresses you gave it or that a search or page showed it.";
  }
  if (fetch) {
    return "Read web pages. It can open only addresses you gave it or that a page showed it.";
  }
  if (search) {
    return "Search the web. It sees each result's title, address and a line of text, and opens no page.";
  }
  return OFF;
}

export function sessionTools({ web, memory }: Pick<Meta, "web" | "memory">): SessionTool[] {
  // A server of an earlier version says nothing about the web, and the page must stand.
  const fetch = web?.fetch === true;
  const search = web?.search === true;
  return [
    { key: "web", label: "Web", offered: fetch || search, explain: webWords(fetch, search) },
    {
      key: "memory",
      label: "Memory",
      offered: memory,
      explain: memory
        ? "Save short notes for later sessions, and read the ones saved before."
        : OFF,
    },
    {
      key: "subagents",
      label: "Sub-agents",
      offered: true,
      explain:
        "Let the agent hand a part of the task to a helper that starts with a fresh context and returns only its answer.",
    },
  ];
}
