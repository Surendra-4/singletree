// The mock's MCP servers: what a session is offered beyond the built-in tools, which the log
// records as `tools.offered`, and what the servers' tools answer. A call of `docs_search` with
// "!away" in its query finds the server gone, and `docs_read_page` has one page, "testing".

import { errorInfo } from "./harness.mjs";

/** As `/v1/meta` lists them. `billing` is away. POST /__mock/offers with {mcp} changes them. */
export const MCP_SERVERS = [
  { name: "docs", tools: ["docs_search", "docs_read_page"] },
  { name: "tickets", tools: ["tickets_create_ticket"] },
  { name: "billing", tools: [] },
];

/** The parameters of each tool of those servers, and whether it changes something. */
const SPECS = {
  docs_search: { required: ["query"], mutating: false },
  docs_read_page: { required: ["page"], mutating: false },
  tickets_create_ticket: { required: ["title"], mutating: true },
};

export const mcpChanges = (name) => SPECS[name]?.mutating === true;

/** Whether a name is of a tool of a server the session asked for. */
export const isMcpTool = (config, name) =>
  (config.features.mcp ?? []).some((server) => name.startsWith(`${server}_`));

const spec = (name, mutating) => ({
  name,
  description: `The tool ${name}.`,
  parameters: {
    type: "object",
    properties: Object.fromEntries(
      (SPECS[name]?.required ?? []).map((key) => [key, { type: "string" }]),
    ),
  },
  mutating,
  idempotent: !mutating,
  ref_params: {},
});

/**
 * What a session is offered beyond the six built-in tools, its web, memory and sub-agent tools
 * among them, and why it has nothing of a server it asked for. Null when there is nothing.
 */
export function offeredTools(config, servers) {
  const { web, memory, subagents, mcp = [] } = config.features;
  const tools = [
    ...(web ? [spec("web_fetch", false), spec("web_search", false)] : []),
    ...(memory ? [spec("remember", true), spec("recall", false), spec("forget", true)] : []),
    ...(subagents ? [spec("delegate", false)] : []),
  ];
  const unavailable = {};
  for (const name of mcp) {
    const server = servers.find((one) => one.name === name);
    if (!server) unavailable[name] = "not_configured";
    else if (server.tools.length === 0) unavailable[name] = server.problem ?? "unreachable";
    else tools.push(...server.tools.map((tool) => spec(tool, mcpChanges(tool))));
  }
  if (tools.length === 0 && Object.keys(unavailable).length === 0) return null;
  return { tools, unavailable };
}

const done = (output) => ({ ok: true, output, error: null, refs: [] });
const failed = (kind, message, output = message) => ({
  ok: false,
  output,
  error: errorInfo(kind, message),
  refs: [],
});

/** The tools of the mock's servers. */
export function mcpTool(name, args) {
  if (name === "docs_search") {
    if (String(args.query).includes("!away")) {
      return failed(
        "unavailable",
        "docs is not available, so docs_search was not run. Go on without it or try again later.",
      );
    }
    return done("1. Getting started (setup)\n2. Running the tests (testing)");
  }
  if (name === "docs_read_page") {
    if (args.page !== "testing") {
      return failed("tool_error", `${name} reported an error.`, `There is no page ${args.page}.`);
    }
    return done(
      "Running the tests: run make test from the project root. The slow tests run only with --runslow, which the CI job does not pass.",
    );
  }
  return done(`Created ticket T-1: ${args.title}`);
}
