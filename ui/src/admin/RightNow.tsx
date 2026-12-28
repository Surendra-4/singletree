// What runs at this moment: the sessions that are queued or running, the model servers and the
// sandboxes.

import { Ring } from "../components/Ring";
import { Meter } from "./Meter";
import type { ModelState, Overview } from "./types";
import { formatCount, formatCounter, formatFor, plural } from "./words";

/** What a model server has to do. A number this process does not have is a dash, never a zero. */
function loadOf({ slots, busy, waiting }: ModelState): string {
  const noun = slots === 1 ? "slot" : "slots";
  const taken = `${formatCounter(busy)} of ${formatCounter(slots)} ${noun} busy`;
  if (waiting === null) return `${taken}, – calls waiting`;
  return waiting > 0 ? `${taken}, ${plural(waiting, "call")} waiting` : taken;
}

function Model({ model }: { model: ModelState }) {
  const { slots, busy } = model;
  return (
    <li>
      <p className="model-name">
        <strong>{model.name}</strong>
        <span className="state">
          <Ring state={model.ready ? "ok" : "bad"} />
          {model.ready ? "Ready" : "Not ready"}
        </span>
      </p>
      <p className="model-id">
        {model.model} · {model.backend}
      </p>
      {busy !== null && slots !== null && slots > 0 && <Meter value={busy} max={slots} />}
      <p className="model-load">{loadOf(model)}</p>
    </li>
  );
}

export function RightNow({
  overview,
  receivedAt,
  now,
  onOpen,
}: {
  overview: Overview;
  receivedAt: number;
  now: number;
  onOpen: (user: string) => void;
}) {
  const { live, sessions, models, sandboxes } = overview;
  const all = sessions.queued + sessions.running;
  // By the server's clock at the time it answered, plus the time that has passed here since.
  const elapsed = (since: string) =>
    Date.parse(overview.generated_at) - Date.parse(since) + (now - receivedAt);
  return (
    <section aria-labelledby="now-title">
      <div className="section-head">
        <h2 id="now-title">Right now</h2>
      </div>
      <div className="at-work">
        <div>
          <h3>Sessions at work</h3>
          {live.length === 0 ? (
            <p className="nothing">Nothing is queued or running.</p>
          ) : (
            <div className="table-frame">
              <table className="data">
                <thead>
                  <tr>
                    <th scope="col">User</th>
                    <th scope="col">State</th>
                    <th scope="col" className="num">
                      For
                    </th>
                  </tr>
                </thead>
                <tbody>
                  {live.map((session) => (
                    <tr key={session.session_id}>
                      <td>
                        <button
                          type="button"
                          className="name"
                          aria-label={`Open ${session.user_name}`}
                          onClick={() => onOpen(session.user_id)}
                        >
                          {session.user_name}
                        </button>
                      </td>
                      <td>
                        <span className="state">
                          <Ring state={session.status === "running" ? "live" : "idle"} />
                          {session.status === "running" ? "Running" : "Queued"}
                        </span>
                      </td>
                      <td className="num">{formatFor(elapsed(session.since))}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
          {all > live.length && live.length > 0 && (
            <p className="section-note">
              The {formatCount(live.length)} that have waited longest, of {formatCount(all)}.
            </p>
          )}
        </div>
        <div>
          <h3>Model servers</h3>
          {models.length === 0 ? (
            <p className="nothing">None is configured.</p>
          ) : (
            <ul className="models">
              {models.map((model) => (
                <Model key={model.name} model={model} />
              ))}
            </ul>
          )}
          <h3>Sandboxes</h3>
          {sandboxes.running !== null && sandboxes.max !== null && sandboxes.max > 0 && (
            <Meter value={sandboxes.running} max={sandboxes.max} />
          )}
          <p className="model-load">
            {formatCounter(sandboxes.running)}
            {sandboxes.max !== null && ` of ${formatCount(sandboxes.max)}`} running
          </p>
        </div>
      </div>
    </section>
  );
}
