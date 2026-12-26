import { useEffect, useState } from "react";
import { describeError } from "../api/client";
import type { SessionRecord } from "../api/types";
import { useApp } from "../state/app";
import { deleteWords } from "../state/commands";
import { groupSessions } from "../state/groups";
import { Dialog } from "./Dialog";
import { titleOf } from "./Rail";

/**
 * A session is deleted together with all it is related to, its forks and what it was forked from,
 * as they are one row of the list. That cannot be undone, so it is asked for once more, with the
 * number of sessions the server has at that moment.
 */
export function DeleteDialog({ record, onClose }: { record: SessionRecord; onClose: () => void }) {
  const wholeFamily = useApp((s) => s.wholeFamily);
  const deleteSessions = useApp((s) => s.deleteSessions);
  const openId = useApp((s) => s.open?.id);
  // What the list knows is the first guess, so that the words do not change in most cases.
  const [listed] = useState(
    () =>
      groupSessions(useApp.getState().sessions)
        .find((group) => group.sessions.some((session) => session.id === record.id))
        ?.sessions.map((session) => session.id) ?? [record.id],
  );
  const [ids, setIds] = useState<string[] | null>(null);
  const [unread, setUnread] = useState<string | null>(null);

  useEffect(() => {
    let shown = true;
    wholeFamily(record.id).then(
      (found) => shown && setIds(found),
      (error: unknown) => shown && setUnread(describeError(error)),
    );
    return () => {
      shown = false;
    };
  }, [wholeFamily, record.id]);

  // The first session is the last to go.
  const all = ids ?? listed;
  const open = all.indexOf(openId ?? "");
  const forks = all.length - 1;

  return (
    <Dialog title={`${deleteWords(all.length)}?`} onClose={onClose}>
      <div className="dialog-body">
        {forks === 0 ? (
          <p>“{titleOf(record)}” is removed with its log and its sandbox. This cannot be undone.</p>
        ) : (
          <p>
            The first session and its {forks === 1 ? "one fork" : `${forks} forks`} are removed,
            with their logs and sandboxes. This cannot be undone.
            {open !== -1 && open < forks && " The session you have open is one of the forks."}
            {open === -1 && ` They are listed as “${titleOf(record)}”.`}
          </p>
        )}
        {unread !== null && (
          <p className="probe" role="alert" data-state="error">
            Its forks could not be read, so nothing can be deleted now. {unread}
          </p>
        )}
        <footer className="dialog-foot">
          <button type="button" className="btn ghost" data-autofocus onClick={onClose}>
            Keep
          </button>
          <button
            type="button"
            className="btn primary"
            disabled={ids === null}
            onClick={() => {
              if (ids) void deleteSessions(ids);
              onClose();
            }}
          >
            {forks === 0 ? "Delete" : `Delete ${all.length} sessions`}
          </button>
        </footer>
      </div>
    </Dialog>
  );
}
