// The main pane of an open session: the thread, and under it the dock with what needs the
// user (the state of the connection, a notice, the call that waits for approval) and the
// composer.

import type { RefObject } from "react";
import type { StreamState } from "../api/sse";
import { useApp } from "../state/app";
import { statusOf } from "../state/transcript";
import { ApprovalCard } from "./ApprovalCard";
import { Composer } from "./Composer";
import { ModelChip, PermissionChip } from "./ConfigChips";
import { Notice } from "./Notice";
import { Ring } from "./Ring";
import { Thread } from "./thread/Thread";

/** What the dock says while the session's stream is not open, and what can be done about it. */
function StreamNotice({ stream, onConnection }: { stream: StreamState; onConnection: () => void }) {
  const reopen = useApp((s) => s.reopen);
  const navigate = useApp((s) => s.navigate);

  if (stream.phase === "reconnecting") {
    // The count is for the eye. A screen reader hears the line once, not at every attempt.
    return (
      <p className="dock-note" role="status">
        <Ring state="live" />
        <span>
          Reconnecting
          {stream.attempt > 1 && <span aria-hidden="true">, attempt {stream.attempt}</span>}.{" "}
          {stream.reason}
        </span>
      </p>
    );
  }
  if (stream.phase !== "failed") return null;
  if (stream.cause === "refused") {
    return (
      <Notice
        actions={
          <button type="button" className="btn primary" onClick={onConnection}>
            Connection
          </button>
        }
      >
        {stream.reason}
      </Notice>
    );
  }
  if (stream.cause === "gone") {
    return (
      <Notice
        actions={
          <button type="button" className="btn primary" onClick={() => navigate({ view: "new" })}>
            New session
          </button>
        }
      >
        {stream.reason}
      </Notice>
    );
  }
  return (
    <Notice
      actions={
        <>
          <button type="button" className="btn ghost" onClick={onConnection}>
            Connection
          </button>
          <button type="button" className="btn primary" onClick={reopen}>
            Try again
          </button>
        </>
      }
    >
      This session is not being updated. {stream.reason}
    </Notice>
  );
}

export function Session({
  inputRef,
  onConnection,
}: {
  inputRef: RefObject<HTMLTextAreaElement | null>;
  onConnection: () => void;
}) {
  const open = useApp((s) => s.open);
  const meta = useApp((s) => s.meta);
  const notice = useApp((s) => s.notice);
  const dismissNotice = useApp((s) => s.dismissNotice);
  const send = useApp((s) => s.send);
  const stop = useApp((s) => s.stop);
  const setChecks = useApp((s) => s.setChecks);

  if (!open) return null;
  const { transcript, stream } = open;
  const status = statusOf(transcript);
  const config = transcript.config ?? open.record?.config ?? null;
  const [waiting, ...others] = transcript.pendingApprovals;
  const asked = waiting === undefined ? undefined : transcript.index.get(`tool:${waiting}`);
  const call = asked === undefined ? undefined : transcript.items[asked];

  return (
    <>
      <div className="stage">
        <Thread />
      </div>
      <div className="dock">
        <StreamNotice stream={stream} onConnection={onConnection} />
        {notice && <Notice onDismiss={dismissNotice}>{notice}</Notice>}
        {call?.kind === "tool" && (
          <ApprovalCard key={call.callId} item={call} others={others.length} inputRef={inputRef} />
        )}
        <Composer
          inputRef={inputRef}
          kind="message"
          maxChars={meta?.limits.max_message_chars ?? null}
          blocked={stream.cause === "gone"}
          checks={open.checks}
          onChecks={setChecks}
          run={
            status === "running" || status === "waiting"
              ? {
                  working: status === "running",
                  stopping: transcript.cancelRequested,
                  onStop: () => void stop(),
                }
              : null
          }
          onSend={send}
        >
          {config && (
            <>
              <PermissionChip value={config.permission_mode} place="above-start" onChange={null} />
              <ModelChip
                value={config.model}
                models={meta?.models ?? []}
                place="above-start"
                onChange={null}
              />
            </>
          )}
        </Composer>
      </div>
    </>
  );
}
