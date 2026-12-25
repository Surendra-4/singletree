// The main pane of an open session: the thread, and under it the dock with what needs the
// user (a notice, the call that waits for approval) and the composer.

import type { RefObject } from "react";
import { useApp } from "../state/app";
import { statusOf } from "../state/transcript";
import { ApprovalCard } from "./ApprovalCard";
import { Composer } from "./Composer";
import { ModelChip, PermissionChip } from "./ConfigChips";
import { Notice } from "./Notice";
import { Thread } from "./thread/Thread";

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
  const reopen = useApp((s) => s.reopen);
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
        {stream.phase === "failed" && (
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
            The session stream stopped. {stream.reason}
          </Notice>
        )}
        {notice && <Notice onDismiss={dismissNotice}>{notice}</Notice>}
        {call?.kind === "tool" && (
          <ApprovalCard key={call.callId} item={call} others={others.length} inputRef={inputRef} />
        )}
        <Composer
          inputRef={inputRef}
          kind="message"
          maxChars={meta?.limits.max_message_chars ?? null}
          blocked={false}
          checks={open.checks}
          onChecks={setChecks}
          run={
            status === "running" || status === "waiting"
              ? { stopping: transcript.cancelRequested, onStop: () => void stop() }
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
