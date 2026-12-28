// The tokens and the primitives come first, so that what a component says about itself wins, and
// the browser's high contrast mode comes last, because there it is what wins.
import "./styles/tokens.css";
import "./styles/base.css";
import "./styles/shell.css";
import { lazy, StrictMode, Suspense } from "react";
import { createRoot } from "react-dom/client";
import { App } from "./App";
import { ErrorBoundary } from "./components/ErrorBoundary";
import { useApp } from "./state/app";
import { isAdminPath } from "./state/route";
import "./styles/forced-colors.css";

// A chunk of its own: who never opens /admin does not download it.
const Admin = lazy(async () => ({ default: (await import("./admin/Admin")).Admin }));

// What fails outside of drawing the page, in a handler or a request that nobody waits for, leaves
// it standing. It is said on the page and in the browser's console, and is sent nowhere.
const sayFailed = () =>
  useApp.setState((app) => ({
    notice: app.notice ?? "Something in this page failed. If it does not respond, reload it.",
  }));
window.addEventListener("error", (event) => {
  // Without an error it is the browser's own remark, as on a ResizeObserver that needs a second go.
  if (event.error) sayFailed();
});
window.addEventListener("unhandledrejection", sayFailed);

const root = document.getElementById("root");
if (root) {
  createRoot(root).render(
    <StrictMode>
      <ErrorBoundary>
        {isAdminPath(window.location.pathname) ? (
          <Suspense>
            <Admin />
          </Suspense>
        ) : (
          <App />
        )}
      </ErrorBoundary>
    </StrictMode>,
  );
}
