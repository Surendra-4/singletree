import type { SessionRecord } from "../api/types";
import { useApp } from "../state/app";
import { Dialog } from "./Dialog";
import { titleOf } from "./Rail";

/** Deleting a session cannot be undone, so it is asked for once more. */
export function DeleteDialog({ record, onClose }: { record: SessionRecord; onClose: () => void }) {
  const deleteSession = useApp((s) => s.deleteSession);
  return (
    <Dialog title="Delete this session?" onClose={onClose}>
      <div className="dialog-body">
        <p>“{titleOf(record)}” is removed with its log and its sandbox. This cannot be undone.</p>
        <footer className="dialog-foot">
          <button type="button" className="btn ghost" data-autofocus onClick={onClose}>
            Keep
          </button>
          <button
            type="button"
            className="btn primary"
            onClick={() => {
              void deleteSession(record.id);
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
