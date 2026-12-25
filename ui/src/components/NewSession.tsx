// The new-session view, which is also the first screen: the task box first, then the settings
// a session is created with (model, permissions, harness features, completion checks).

import { type FormEvent, type KeyboardEvent, type RefObject, useState } from "react";
import type { Check, Features, PermissionMode } from "../api/types";
import { useApp } from "../state/app";
import { ChecksEditor, usableChecks } from "./ChecksEditor";
import { Icon } from "./Icon";

const PERMISSIONS: { value: PermissionMode; label: string; explain: string }[] = [
  { value: "auto", label: "Auto", explain: "Every call runs. The sandbox is the boundary." },
  {
    value: "ask",
    label: "Ask",
    explain: "Calls that change files or run commands wait for your approval.",
  },
  {
    value: "readonly",
    label: "Read only",
    explain: "Calls that would change anything are denied.",
  },
];

type Switch = {
  key: "repair" | "stall_guard" | "env_brief" | "verify_completion" | "snapshots";
  label: string;
  explain: string;
};

const SWITCHES: Switch[] = [
  {
    key: "repair",
    label: "Repair malformed calls",
    explain:
      "Fix broken JSON, misspelt tool names and wrong argument types before asking the model again.",
  },
  {
    key: "stall_guard",
    label: "Stall guard",
    explain:
      "Notice when the model repeats a step or keeps failing, and ask it for a different approach.",
  },
  {
    key: "env_brief",
    label: "Workspace brief",
    explain: "Show the model the workspace layout before its first call.",
  },
  {
    key: "verify_completion",
    label: "Verify completion",
    explain: "Run your completion checks before accepting a final answer.",
  },
  {
    key: "snapshots",
    label: "Snapshots",
    explain:
      "Record the workspace after every call that changes it. The timeline's file view and forks rely on this.",
  },
];

export function NewSession({
  inputRef,
  onConnection,
}: {
  inputRef: RefObject<HTMLTextAreaElement | null>;
  onConnection: () => void;
}) {
  const meta = useApp((s) => s.meta);
  const metaLoad = useApp((s) => s.metaLoad);
  const connect = useApp((s) => s.connect);
  const startSession = useApp((s) => s.startSession);
  const notice = useApp((s) => s.notice);

  // The settings come from the server: nothing is shown or sent as a default before it answers.
  const defaults = meta?.default_config;
  const [text, setText] = useState("");
  const [title, setTitle] = useState("");
  const [model, setModel] = useState<string | null>(null);
  const [permission, setPermission] = useState<PermissionMode | null>(null);
  const [features, setFeatures] = useState<Partial<Features>>({});
  const [checks, setChecks] = useState<Check[]>([]);
  const [starting, setStarting] = useState(false);

  const chosenModel = model ?? defaults?.model;
  const chosenPermission = permission ?? defaults?.permission_mode;
  const chosenFeatures = defaults ? { ...defaults.features, ...features } : null;
  const modelInfo = meta?.models.find((m) => m.name === chosenModel);
  const ready = text.trim() !== "" && !starting && meta !== null;

  const start = (event?: FormEvent) => {
    event?.preventDefault();
    if (!ready) return;
    setStarting(true);
    startSession({
      title: title.trim(),
      // Only what was changed here: the server fills in the rest from its own defaults.
      config: {
        ...(model !== null && { model }),
        ...(permission !== null && { permission_mode: permission }),
        features,
      },
      checks: usableChecks(checks),
      text: text.trim(),
    }).catch(() => setStarting(false));
  };

  const onKeyDown = (event: KeyboardEvent<HTMLTextAreaElement>) => {
    if (event.key === "Enter" && !event.shiftKey && !event.nativeEvent.isComposing) {
      event.preventDefault();
      start();
    }
  };

  const feature = <K extends keyof Features>(key: K, value: Features[K]) =>
    setFeatures({ ...features, [key]: value });

  return (
    <form className="new" onSubmit={start}>
      <div className="new-column">
        <h1>New session</h1>
        <p className="new-lead">
          Give the agent a task. It works in its own sandbox with six tools, and every step lands in
          a log you can scrub back through and fork from.
        </p>

        {metaLoad.state === "error" && (
          <div className="banner banner-fail" role="alert">
            <Icon name="alert" />
            <p>{metaLoad.message}</p>
            <button type="button" className="btn" onClick={connect}>
              Try again
            </button>
            <button type="button" className="btn" onClick={onConnection}>
              Connection
            </button>
          </div>
        )}
        {notice && (
          <div className="banner banner-fail" role="alert">
            <Icon name="alert" />
            <p>{notice}</p>
          </div>
        )}

        <div className="composer-box new-task">
          <textarea
            ref={inputRef}
            rows={4}
            aria-label="Task for the agent"
            placeholder="What should the agent do? For example: the date parser test fails on two-digit years, find out why and fix it."
            value={text}
            onChange={(e) => setText(e.target.value)}
            onKeyDown={onKeyDown}
          />
          <div className="composer-bar">
            <span className="new-hint">Enter starts the session. Shift + Enter adds a line.</span>
            <span className="composer-fill" />
            <button type="submit" className="btn btn-primary" disabled={!ready}>
              <Icon name="send" />
              {starting ? "Starting…" : "Start session"}
            </button>
          </div>
        </div>

        {meta && chosenFeatures ? (
          <>
            <section className="setting">
              <h2>Model</h2>
              <div className="setting-body">
                <select
                  className="input"
                  aria-label="Model"
                  value={chosenModel}
                  onChange={(e) => setModel(e.target.value)}
                >
                  {meta.models.map((m) => (
                    <option key={m.name} value={m.name}>
                      {m.name} ({m.model})
                    </option>
                  ))}
                </select>
                {modelInfo && (
                  <p className="setting-explain facts num">
                    <span>{modelInfo.backend}</span>
                    {modelInfo.context_window !== null && (
                      <span>{modelInfo.context_window.toLocaleString()} token context</span>
                    )}
                    {modelInfo.slots !== null && (
                      <span>
                        {modelInfo.slots} slot{modelInfo.slots === 1 ? "" : "s"} shared by everyone
                        on this server
                      </span>
                    )}
                  </p>
                )}
              </div>
            </section>

            <section className="setting">
              <h2>Permissions</h2>
              <fieldset className="setting-body choices">
                <legend className="sr-only">Permission mode</legend>
                {PERMISSIONS.map((option) => (
                  <label key={option.value} className="choice">
                    <input
                      type="radio"
                      name="permission"
                      value={option.value}
                      checked={chosenPermission === option.value}
                      onChange={() => setPermission(option.value)}
                    />
                    <span className="choice-label">{option.label}</span>
                    <span className="choice-explain">{option.explain}</span>
                  </label>
                ))}
              </fieldset>
            </section>

            <section className="setting">
              <h2>Completion checks</h2>
              <div className="setting-body">
                <p className="setting-explain">
                  Commands the harness runs in the sandbox when the agent says it is done. Exit code
                  0 passes. A failing check sends the agent back to work.
                </p>
                <ChecksEditor checks={checks} onChange={setChecks} />
              </div>
            </section>

            <section className="setting">
              <h2>Harness</h2>
              <div className="setting-body features">
                {SWITCHES.map((item) => (
                  <label key={item.key} className="feature">
                    <span className="feature-text">
                      <span className="choice-label">{item.label}</span>
                      <span className="choice-explain">{item.explain}</span>
                    </span>
                    <input
                      type="checkbox"
                      role="switch"
                      className="switch"
                      checked={chosenFeatures[item.key]}
                      aria-checked={chosenFeatures[item.key]}
                      onChange={(e) => feature(item.key, e.target.checked)}
                    />
                  </label>
                ))}
                <label className="feature">
                  <span className="feature-text">
                    <span className="choice-label">Action protocol</span>
                    <span className="choice-explain">
                      How the model states its action. Auto uses a JSON action when the server can
                      enforce its schema, and native tool calls otherwise.
                    </span>
                  </span>
                  <select
                    className="input"
                    value={chosenFeatures.protocol}
                    onChange={(e) => feature("protocol", e.target.value as Features["protocol"])}
                  >
                    <option value="auto">Auto</option>
                    <option value="native">Native tool calls</option>
                    <option value="json">JSON action</option>
                  </select>
                </label>
                <label className="feature">
                  <span className="feature-text">
                    <span className="choice-label">Grounding</span>
                    <span className="choice-explain">
                      Hold file arguments to paths the workspace has shown. Constrain does it while
                      the model writes; validate checks afterwards.
                    </span>
                  </span>
                  <select
                    className="input"
                    value={chosenFeatures.grounding}
                    onChange={(e) => feature("grounding", e.target.value as Features["grounding"])}
                  >
                    <option value="constrain">Constrain</option>
                    <option value="validate">Validate</option>
                    <option value="off">Off</option>
                  </select>
                </label>
                <label className="feature">
                  <span className="feature-text">
                    <span className="choice-label">Compaction</span>
                    <span className="choice-explain">
                      What happens when the context fills up: replace old tool outputs with stubs,
                      then summarise old steps. Your messages are never cut.
                    </span>
                  </span>
                  <select
                    className="input"
                    value={chosenFeatures.compaction}
                    onChange={(e) =>
                      feature("compaction", e.target.value as Features["compaction"])
                    }
                  >
                    <option value="elide_then_summarize">Elide, then summarise</option>
                    <option value="elide">Elide only</option>
                    <option value="off">Off</option>
                  </select>
                </label>
              </div>
            </section>

            <section className="setting">
              <h2>Title</h2>
              <div className="setting-body">
                <input
                  className="input"
                  aria-label="Session title"
                  placeholder="Taken from your first message"
                  value={title}
                  maxLength={200}
                  onChange={(e) => setTitle(e.target.value)}
                />
              </div>
            </section>
          </>
        ) : (
          metaLoad.state === "loading" && (
            <div
              className="panel-skeleton"
              role="status"
              aria-busy="true"
              aria-label="Loading the server's settings"
            >
              <span style={{ width: "40%" }} />
              <span style={{ width: "70%" }} />
              <span style={{ width: "55%" }} />
            </div>
          )
        )}
      </div>
    </form>
  );
}
