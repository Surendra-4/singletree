import { Ring } from "./Ring";

/** The main pane at an address that names no place in the interface. */
export function NotFound({ onNew }: { onNew: () => void }) {
  return (
    <div className="stage">
      <div className="empty">
        <div className="origin">
          <Ring state="idle" />
        </div>
        <h2>There is nothing at this address</h2>
        <p className="reason">
          It does not name a session, or a part of it is missing. Your sessions are in the sidebar.
        </p>
        <div className="ways">
          <button type="button" className="btn primary" onClick={onNew}>
            New session
          </button>
        </div>
      </div>
    </div>
  );
}
