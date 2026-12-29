// The server itself: what it is, and what it has done since it started.

import { formatTokens } from "../format";
import type { Overview } from "./types";
import { formatAverage, formatCounter, formatMoment, plural } from "./words";

function Facts({ facts }: { facts: [string, string][] }) {
  return (
    <dl className="admin-facts">
      {facts.map(([term, value]) => (
        <div key={term}>
          <dt>{term}</dt>
          <dd>{value}</dd>
        </div>
      ))}
    </dl>
  );
}

function limitsSaid(limits: Overview["server"]["daily_limits"]): string {
  const said = [
    limits.tokens_per_user === null ? null : `${formatTokens(limits.tokens_per_user)} tokens`,
    limits.runs_per_user === null ? null : plural(limits.runs_per_user, "run"),
  ].filter((limit) => limit !== null);
  return said.length > 0 ? `${said.join(", ")} a user` : "None";
}

const AUTH: Record<string, string> = {
  api_key: "API keys",
  none: "None",
  oidc: "Single sign-on and API keys",
};

export function ServerFacts({ overview }: { overview: Overview }) {
  const { server, since_start: since } = overview;
  // The memory store has no schema to have a version of.
  const schema = server.schema_version === null ? "" : `, schema ${server.schema_version}`;
  return (
    <section aria-labelledby="server-title">
      <div className="section-head">
        <h2 id="server-title">Server</h2>
      </div>
      <Facts
        facts={[
          ["Version", server.version],
          ["Running since", formatMoment(server.started_at)],
          ["Store", `${server.store}${schema}`],
          ["Role", server.role],
          ["Authentication", AUTH[server.auth] ?? server.auth],
          [
            "Sessions are kept",
            server.retention_days === null ? "Until deleted" : plural(server.retention_days, "day"),
          ],
          ["Daily limits", limitsSaid(server.daily_limits)],
        ]}
      />
      <h3>Since the server started</h3>
      <Facts
        facts={[
          ["Requests", formatCounter(since.requests)],
          ["Server errors", formatCounter(since.server_errors)],
          ["Refused for any limit", formatCounter(since.rate_limited)],
          ["Of those, for a daily limit", formatCounter(since.quota_refused)],
          ["Model calls", formatCounter(since.model_calls)],
          ["Model calls that failed", formatCounter(since.model_failures)],
          ["Model calls that timed out", formatCounter(since.model_timeouts)],
          ["Time to first token, average", formatAverage(since.first_token_ms_avg)],
          ["Model call, average", formatAverage(since.model_call_ms_avg)],
        ]}
      />
    </section>
  );
}
