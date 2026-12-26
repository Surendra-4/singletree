import { Component, type ReactNode } from "react";
import { showTab } from "../favicon";
import { hashOf, routeOf } from "../state/route";
import { Ring } from "./Ring";

/** What is left of the page when a part of it could not be drawn. */
function Failed({ error }: { error: unknown }) {
  const reload = () => globalThis.location.reload();
  return (
    <div className="app">
      <main className="main">
        <div className="stage">
          <div className="empty">
            <div className="origin">
              <Ring state="idle" />
            </div>
            <h1>This page stopped working</h1>
            <p className="reason" role="alert">
              Something in it failed. Your sessions are on the server and go on without it. Reload
              the page to get back to them.
            </p>
            <div className="ways">
              <button type="button" className="btn primary" onClick={reload}>
                Reload
              </button>
              {/* When it is this session that cannot be drawn, reloading ends here again. */}
              {routeOf(globalThis.location.hash).view === "session" && (
                <button
                  type="button"
                  className="btn ghost"
                  onClick={() => {
                    globalThis.location.hash = hashOf({ view: "new" });
                    reload();
                  }}
                >
                  New session
                </button>
              )}
            </div>
            <details>
              <summary>What failed</summary>
              <pre>{error instanceof Error ? (error.stack ?? error.message) : String(error)}</pre>
            </details>
          </div>
        </div>
      </main>
    </div>
  );
}

/** Shows `Failed` in place of a page that throws while it is drawn, which would leave it blank. */
export class ErrorBoundary extends Component<
  { children: ReactNode },
  { failure: { error: unknown } | null }
> {
  override state: { failure: { error: unknown } | null } = { failure: null };

  static getDerivedStateFromError(error: unknown) {
    return { failure: { error } };
  }

  override componentDidCatch() {
    showTab("Stopped · Singletree", "idle");
  }

  override render() {
    const { failure } = this.state;
    return failure === null ? this.props.children : <Failed error={failure.error} />;
  }
}
