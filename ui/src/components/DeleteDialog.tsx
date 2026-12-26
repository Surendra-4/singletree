import { useEffect, useState } from "react";
import { describeError } from "../api/client";
import type { SessionRecord } from "../api/types";
import { useApp } from "../state/app";
import { groupSessions } from "../state/groups";
import { Dialog } from "./Dialog";
import { titleOf } from "./Rail";

/**
 * A session is deleted together with its forks, as they are one row of the list. That cannot be
 * undone, so it is asked for once more, with the number of sessions the server has at that moment.
 */
export function DeleteDialog({ record, onClose }: { record: SessionRecord; onClose: () => void }) {
  const wholeFamily = useApp((s) => s.wholeFamily);
  const deleteSessions = useApp((s) => s.deleteSessions);
  // What the list knows is the first guess, so that the words do not change in most cases.
  const [loaded] = useState(
    () =>
      groupSessions(useApp.getState().sessions).find((group) => group.sessions.includes(record))
        ?.sessions.length ?? 1,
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

  const forks = (ids?.length ?? loaded) - 1;
  const title =
    forks === 0
      ? "Delete this session?"
      : `Delete this session and its ${forks === 1 ? "one fork" : `${forks} forks`}?`;

  return (
    <Dialog title={title} onClose={onClose}>
      <div className="dialog-body">
        <p>
          {forks === 0
            ? `“${titleOf(record)}” is removed with its log and its sandbox. This cannot be undone.`
            : `“${titleOf(record)}” is removed with every attempt and fork made from it, and with their logs and sandboxes. This cannot be undone.`}
        </p>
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
            Delete
          </button>
        </footer>
      </div>
    </Dialog>
  );
}
