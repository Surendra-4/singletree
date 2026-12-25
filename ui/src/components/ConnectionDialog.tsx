import { type FormEvent, useState } from "react";
import { createApi, describeError } from "../api/client";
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
      setProbe({
        state: "ok",
        text: `Connected to Singletree ${meta.version}: ${models}, ${meta.auth === "none" ? "no key needed" : "key accepted"}.`,
      });
    } catch (error) {
      setProbe({ state: "error", text: describeError(error) });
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
            data-autofocus={keyRefused ? undefined : ""}
            value={baseUrl}
            spellCheck={false}
            onChange={(e) => setBaseUrl(e.target.value)}
          />
          <span className="field-hint">
            Leave empty to use the address this page was served from.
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
              data-autofocus={keyRefused ? "" : undefined}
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
            Sent as a bearer token. Leave empty when the server runs without keys. Both values are
            kept in this browser only.
          </span>
        </div>
        <p className="probe" data-state={probe.state} role="status">
          {probe.state === "testing" && "Asking the server…"}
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
