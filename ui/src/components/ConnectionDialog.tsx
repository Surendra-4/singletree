import { type FormEvent, useState } from "react";
import { ApiError, createApi, describeError } from "../api/client";
import { useApp } from "../state/app";
import { Dialog } from "./Dialog";

type Probe =
  | { state: "idle" }
  | { state: "testing" }
  | { state: "ok"; text: string }
  | { state: "error"; text: string };

export function ConnectionDialog({ onClose }: { onClose: () => void }) {
  const saved = useApp((s) => s.connection);
  const keyRefused = useApp((s) => s.keyRefused);
  const setConnection = useApp((s) => s.setConnection);
  const signIn = useApp((s) => s.signIn);
  const serverAuth = useApp((s) => s.meta?.auth);
  // The server at this address signs people in, so a key is not the only way in.
  const signsIn = signIn.at === "in" || signIn.at === "out" || serverAuth === "oidc";
  // Opened from the sign-in screen, it is opened to enter a key.
  const forKey = keyRefused || signIn.at === "out";
  const [baseUrl, setBaseUrl] = useState(saved.baseUrl);
  const [apiKey, setApiKey] = useState(saved.apiKey);
  const [reveal, setReveal] = useState(false);
  // Opened because the server refused the key, the dialog starts by saying so.
  const [probe, setProbe] = useState<Probe>(() =>
    keyRefused
      ? {
          state: "error",
          text:
            saved.apiKey === ""
              ? "The server asks for an API key."
              : "The server refused this API key.",
        }
      : { state: "idle" },
  );
  const draft = { baseUrl: baseUrl.trim().replace(/\/+$/, ""), apiKey: apiKey.trim() };

  const test = async () => {
    setProbe({ state: "testing" });
    try {
      const meta = await createApi(() => draft).meta();
      const models = `${meta.models.length} model${meta.models.length === 1 ? "" : "s"}`;
      // Without a key, a server that asks for one was got into by the sign-in's cookie.
      const signedIn = signIn.at === "in" ? `signed in as ${signIn.email}` : "signed in";
      const way =
        meta.auth === "none" ? "no key needed" : draft.apiKey === "" ? signedIn : "key accepted";
      const text = `Connected to Singletree ${meta.version}: ${models}, ${way}.`;
      setProbe({ state: "ok", text });
    } catch (error) {
      // No key was sent, so none was refused.
      const asks = error instanceof ApiError && error.refused && draft.apiKey === "";
      setProbe({
        state: "error",
        text: asks ? "The server asks for an API key." : describeError(error),
      });
    }
  };

  const save = (event: FormEvent) => {
    event.preventDefault();
    setConnection(draft);
    onClose();
  };

  return (
    <Dialog title="Connection" onClose={onClose}>
      <form className="dialog-body" onSubmit={save}>
        <label className="field">
          <span className="field-label">Server URL</span>
          <input
            className="input mono"
            type="url"
            inputMode="url"
            placeholder={globalThis.location.origin}
            data-autofocus={forKey ? undefined : ""}
            value={baseUrl}
            spellCheck={false}
            onChange={(e) => setBaseUrl(e.target.value)}
          />
          <span className="field-hint">
            Leave empty to use the address this page was served from.
            {signsIn && " A sign-in works only there."}
          </span>
        </label>
        <div className="field">
          <label className="field-label" htmlFor="api-key">
            API key
          </label>
          <div className="field-row">
            <input
              id="api-key"
              className="input mono"
              type={reveal ? "text" : "password"}
              autoComplete="off"
              spellCheck={false}
              data-autofocus={forKey ? "" : undefined}
              value={apiKey}
              onChange={(e) => setApiKey(e.target.value)}
            />
            <button
              type="button"
              className="btn ghost"
              aria-pressed={reveal}
              onClick={() => setReveal(!reveal)}
            >
              {reveal ? "Hide" : "Show"}
            </button>
          </div>
          <span className="field-hint">
            Sent as a bearer token. Leave empty{" "}
            {signsIn ? "to use your sign-in" : "when the server runs without keys"}. Both values are
            kept in this browser only.
          </span>
        </div>
        <p className="probe" data-state={probe.state} role="status">
          {probe.state === "testing" && "Asking the server"}
          {(probe.state === "ok" || probe.state === "error") && probe.text}
        </p>
        <footer className="dialog-foot">
          <button
            type="button"
            className="btn ghost"
            disabled={probe.state === "testing"}
            onClick={() => void test()}
          >
            Test connection
          </button>
          <span className="spacer" />
          <button type="button" className="btn ghost" onClick={onClose}>
            Cancel
          </button>
          <button type="submit" className="btn primary">
            Save
          </button>
        </footer>
      </form>
    </Dialog>
  );
}
