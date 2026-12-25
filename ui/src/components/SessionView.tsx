// One open session: header, transcript, timeline, composer and, beside them, the workspace.

import { type RefObject, useCallback, useMemo } from "react";
import type { SessionStatus } from "../api/types";
import { formatClock, notRecordedWhy, sectionEnd, sectionWords, ticksOf } from "../format";
import { type OpenSession, useApp } from "../state/app";
import { foldEvents, isRecorded, recordedBefore, snapshotAt, statusOf } from "../state/transcript";
import { Composer } from "./Composer";
import { Icon } from "./Icon";
import { StatusMark } from "./Rail";
import { buildRows } from "./rows";
import { Timeline } from "./Timeline";
import { Transcript } from "./Transcript";
import { Workspace } from "./Workspace";

const PERMISSION_WORDS = { auto: "auto", ask: "asks first", readonly: "read only" } as const;

function statusText(status: SessionStatus, open: OpenSession): string {
  const { transcript } = open;
  if (status === "waiting") return "Waiting for your approval";
  if (status === "queued") return "Queued";
  if (status === "running") {
    if (transcript.cancelRequested) return "Stopping";
    return transcript.run && transcript.run.steps > 0
      ? `Running, step ${transcript.run.steps}`
      : "Running";
  }
  return "Idle";
}

export function SessionView({
  open,
  inputRef,
  sheet,
  workspaceOpen,
  onWorkspace,
  onMenu,
  onConnection,
}: {
  open: OpenSession;
  inputRef: RefObject<HTMLTextAreaElement | null>;
  /** The workspace panel is an overlay at this width, not a column. */
  sheet: boolean;
  workspaceOpen: boolean;
  onWorkspace: (open: boolean) => void;
  onMenu: () => void;
  onConnection: () => void;
}) {
  const timelineOpen = useApp((s) => s.timelineOpen);
  const setTimelineOpen = useApp((s) => s.setTimelineOpen);
  const scrubTo = useApp((s) => s.scrubTo);
  const reopen = useApp((s) => s.reopen);
  const notice = useApp((s) => s.notice);
  const dismissNotice = useApp((s) => s.dismissNotice);

  const { transcript, events, scrubSeq, stream } = open;
  const head = events.length;
  const live = scrubSeq === null;
  const viewed = useMemo(
    () => (scrubSeq === null ? transcript : foldEvents(events.slice(0, scrubSeq))),
    [transcript, events, scrubSeq],
  );
  const rows = useMemo(
    () => buildRows(viewed, live ? open.outbox : []),
    [viewed, live, open.outbox],
  );

  const status = statusOf(transcript);
  const config = transcript.config ?? open.record?.config ?? null;
  const title = open.record ? open.record.title || "Untitled session" : "Loading…";
  const atSeq = scrubSeq ?? head;
  // The newest snapshot event at this point decides what can be shown: if recording failed
  // there, an older snapshot is not the workspace as of this event and is not offered as one.
  const latest = snapshotAt(transcript.snapshots, atSeq);
  const snapshot = isRecorded(latest) ? latest : null;
  const notRecorded = latest !== null && snapshot === null ? latest : null;
  const previous = latest ? recordedBefore(transcript.snapshots, latest.seq) : null;
  const showPanel = timelineOpen && (!sheet || workspaceOpen);
  const ticks = useMemo(() => ticksOf(events), [events]);
  const scrubbed = scrubSeq === null ? null : (ticks[scrubSeq - 1] ?? null);

  // Stable, so a streamed chunk does not re-render every tool row.
  const locate = useCallback(
    (seq: number, wholeSection = false) => {
      setTimelineOpen(true);
      const events = useApp.getState().open?.events ?? [];
      scrubTo(wholeSection ? sectionEnd(ticksOf(events), seq) : seq);
    },
    [setTimelineOpen, scrubTo],
  );

  const loading = head === 0 && (stream.phase === "connecting" || stream.phase === "open");

  return (
    <div className={`session-view${showPanel && !sheet ? " has-panel" : ""}`}>
      <div className="work">
        <header className="work-head">
          <button
            type="button"
            className="icon-btn menu-btn"
            aria-label="Open the session list"
            onClick={onMenu}
          >
            <Icon name="menu" />
          </button>
          <h1 className="work-title" title={title}>
            {title}
          </h1>
          {transcript.parentId && (
            <span
              className="tag"
              title={`Forked from another session at its event ${transcript.forkedAtSeq}`}
            >
              <Icon name="fork" size={12} />
              fork
            </span>
          )}
          {stream.phase === "reconnecting" ? (
            <span className="chip" title={stream.reason ?? undefined}>
              <span className="mark mark-running" aria-hidden="true" />
              {stream.busy
                ? "The server is busy, retrying"
                : `Reconnecting${stream.attempt > 1 ? `, attempt ${stream.attempt}` : ""}`}
            </span>
          ) : stream.phase === "failed" ? (
            <span className="chip chip-fail">Disconnected</span>
          ) : (
            <span className={`chip chip-${status}`}>
              <StatusMark status={status} />
              {statusText(status, open)}
            </span>
          )}
          <span className="composer-fill" />
          {config && (
            <dl className="work-facts">
              <div>
                <dt>Model</dt>
                <dd>{config.model}</dd>
              </div>
              <div>
                <dt>Permissions</dt>
                <dd>{PERMISSION_WORDS[config.permission_mode]}</dd>
              </div>
            </dl>
          )}
          <button
            type="button"
            className="btn btn-quiet"
            aria-label="Timeline"
            aria-pressed={timelineOpen}
            onClick={() => setTimelineOpen(!timelineOpen)}
          >
            <Icon name="history" />
            <span className="btn-label">Timeline</span>
          </button>
        </header>

        {notice && (
          <div className="banner banner-fail" role="alert">
            <Icon name="alert" />
            <p>{notice}</p>
            <button type="button" className="icon-btn" aria-label="Dismiss" onClick={dismissNotice}>
              <Icon name="close" size={14} />
            </button>
          </div>
        )}

        {stream.phase === "failed" ? (
          <div className="blank" role="alert">
            <h2>The session stream stopped</h2>
            <p>{stream.reason}</p>
            <div className="blank-actions">
              <button type="button" className="btn btn-primary" onClick={reopen}>
                Try again
              </button>
              <button type="button" className="btn" onClick={onConnection}>
                Connection
              </button>
            </div>
          </div>
        ) : loading ? (
          <div
            className="blank-skeleton"
            role="status"
            aria-busy="true"
            aria-label="Loading the session"
          >
            <span style={{ width: "42%" }} />
            <span style={{ width: "88%" }} />
            <span style={{ width: "76%" }} />
            <span style={{ width: "30%" }} />
          </div>
        ) : rows.length === 0 ? (
          <div className="blank">
            <h2>Nothing has happened here yet</h2>
            <p>
              Tell the agent what to do below. Its answer streams in here, each tool call becomes
              one line you can open, and the numbers in the margin are the points you can come back
              to.
            </p>
          </div>
        ) : (
          <Transcript
            rows={rows}
            live={live}
            resetKey={`${open.id}:${scrubSeq ?? "live"}`}
            currentSection={scrubbed?.section || null}
            onLocate={locate}
          />
        )}

        {timelineOpen && (
          <Timeline
            ticks={ticks}
            scrubSeq={scrubSeq}
            showWorkspaceButton={sheet}
            onWorkspace={() => onWorkspace(true)}
            forkBlocked={
              notRecorded &&
              `The workspace was not recorded at event ${notRecorded.seq} (${notRecordedWhy(notRecorded.reason)}), so a fork cannot start here.`
            }
          />
        )}

        {live ? (
          <Composer
            inputRef={inputRef}
            active={status === "running" || status === "waiting"}
            stopping={transcript.cancelRequested}
          />
        ) : (
          <div className="pastbar" role="status">
            <div className="pastbar-inner">
              <p>
                <strong>
                  Viewing{" "}
                  {scrubbed?.section ? `${sectionWords(scrubbed.section).toLowerCase()}, ` : ""}
                  event {scrubSeq} of {head}
                </strong>
                {scrubbed ? `, ${formatClock(scrubbed.ts)}` : ""}. The session is unchanged
                {notRecorded
                  ? "."
                  : `; fork from ${scrubbed?.section || "here"} to continue from this point.`}
              </p>
              <button type="button" className="btn btn-primary" onClick={() => scrubTo(null)}>
                Back to latest
              </button>
            </div>
          </div>
        )}
      </div>

      {showPanel && (
        <>
          {sheet && (
            <button
              type="button"
              className="scrim"
              aria-label="Close workspace"
              onClick={() => onWorkspace(false)}
            />
          )}
          <Workspace
            key={open.id}
            sessionId={open.id}
            snapshot={snapshot}
            notRecorded={notRecorded}
            previous={previous}
            atSeq={atSeq}
            head={head}
            onClose={sheet ? () => onWorkspace(false) : null}
          />
        </>
      )}
    </div>
  );
}
