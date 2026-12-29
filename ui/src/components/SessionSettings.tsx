// What a new session is created with besides its model and permissions: a title, the tools it
// can have besides the files and the shell, the harness features and the budgets of a run. Only
// what is changed here is sent; the server fills in the rest from its own defaults.

import type { Budgets, Features, Limits, McpServer, SessionConfig } from "../api/types";
import { Icon } from "./Icon";
import { Popup } from "./Popup";
import { SERVERS_ARE, type SessionTool, serverWords } from "./tools";

export interface SettingsDraft {
  title: string;
  features: Partial<Features>;
  budgets: Partial<Budgets>;
}

export const NO_SETTINGS: SettingsDraft = { title: "", features: {}, budgets: {} };

type Toggle =
  "repair" | "stall_guard" | "final_on_stall" | "env_brief" | "verify_completion" | "snapshots";

const SWITCHES: { key: Toggle; label: string; explain: string }[] = [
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
    key: "final_on_stall",
    label: "Final answer on a second stall",
    explain:
      "When the stall guard has to step in a second time, take the tools away and ask for the final answer.",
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
      "Record the workspace after every call that changes it. The files at a step and forks rely on this.",
  },
];

type Choice = "protocol" | "grounding" | "compaction";

const CHOICES: {
  [Key in Choice]: { label: string; explain: string; options: [Features[Key], string][] };
} = {
  protocol: {
    label: "Action protocol",
    explain:
      "How the model states its action. Auto uses a JSON action when the server can enforce its schema, and native tool calls otherwise.",
    options: [
      ["auto", "Auto"],
      ["native", "Native tool calls"],
      ["json", "JSON action"],
    ],
  },
  grounding: {
    label: "Grounding",
    explain:
      "Hold file arguments to paths the workspace has shown. Constrain does it while the model writes; validate checks afterwards.",
    options: [
      ["constrain", "Constrain"],
      ["validate", "Validate"],
      ["off", "Off"],
    ],
  },
  compaction: {
    label: "Compaction",
    explain:
      "What happens when the context fills up: replace old tool outputs with stubs, then summarise old steps. Your messages are never cut.",
    options: [
      ["elide_then_summarize", "Elide, then summarise"],
      ["elide", "Elide only"],
      ["off", "Off"],
    ],
  },
};

type Budget = "max_steps" | "max_tokens" | "max_seconds";
type Bound = "max_steps" | "max_run_seconds";

/** `bound` is the server's limit on the budget. Tokens have none: steps bound them. */
const BUDGETS: { key: Budget; label: string; explain: string; bound: Bound | null }[] = [
  { key: "max_steps", label: "Steps", explain: "Model calls a run may make.", bound: "max_steps" },
  {
    key: "max_tokens",
    label: "Tokens",
    explain: "Prompt and completion tokens a run may use.",
    bound: null,
  },
  {
    key: "max_seconds",
    label: "Seconds",
    explain: "How long a run may take.",
    bound: "max_run_seconds",
  },
];

function Select<Key extends Choice>({
  name,
  value,
  onChange,
}: {
  name: Key;
  value: Features[Key];
  onChange: (value: Features[Key]) => void;
}) {
  const { label, explain, options } = CHOICES[name];
  return (
    <label className="switch-row">
      <span className="text">
        {label}
        <span className="explain">{explain}</span>
      </span>
      <select
        className="input"
        value={value}
        onChange={(event) => {
          const chosen = options.find(([option]) => option === event.target.value);
          if (chosen) onChange(chosen[0]);
        }}
      >
        {options.map(([option, words]) => (
          <option key={option} value={option}>
            {words}
          </option>
        ))}
      </select>
    </label>
  );
}

function Switch({
  label,
  explain,
  checked,
  onChange,
}: {
  label: string;
  explain: string;
  checked: boolean;
  onChange: (on: boolean) => void;
}) {
  return (
    <label className="switch-row">
      <span className="text">
        {label}
        <span className="explain">{explain}</span>
      </span>
      <input
        type="checkbox"
        role="switch"
        className="switch"
        checked={checked}
        aria-checked={checked}
        onChange={(event) => onChange(event.target.checked)}
      />
    </label>
  );
}

export function SessionSettings({
  defaults,
  limits,
  tools,
  servers,
  draft,
  onChange,
}: {
  defaults: SessionConfig;
  limits: Limits;
  /** What the server offers besides the files and the shell. Sub-agents always are. */
  tools: SessionTool[];
  /** The MCP servers the operator configured. */
  servers: McpServer[];
  draft: SettingsDraft;
  onChange: (draft: SettingsDraft) => void;
}) {
  const features = { ...defaults.features, ...draft.features };
  const changed =
    Object.keys(draft.features).length +
    Object.keys(draft.budgets).length +
    (draft.title.trim() === "" ? 0 : 1);

  /** A setting put back to the server's default is not an override any more. */
  const setFeature = <Key extends keyof Features>(key: Key, value: Features[Key]) => {
    const { [key]: _, ...others } = draft.features;
    const next = value === defaults.features[key] ? others : { ...others, [key]: value };
    onChange({ ...draft, features: next });
  };
  const chosen = features.mcp ?? [];
  const setServer = (name: string, on: boolean) => {
    const names = on ? [...chosen, name] : chosen.filter((other) => other !== name);
    const { mcp: _, ...others } = draft.features;
    onChange({ ...draft, features: names.length > 0 ? { ...others, mcp: names } : others });
  };
  const setBudget = (key: Budget, text: string) => {
    const { [key]: _, ...others } = draft.budgets;
    const value = Number(text);
    const usable = text.trim() !== "" && Number.isInteger(value) && value > 0;
    const next = usable ? { ...others, [key]: value } : others;
    onChange({ ...draft, budgets: next });
  };

  return (
    <Popup
      kind="dialog"
      label="Session settings"
      place="below-start"
      trigger={(props) => (
        <button
          type="button"
          className="icon-btn"
          aria-label={changed === 0 ? "Session settings" : `Session settings, ${changed} changed`}
          title="Session settings"
          data-changed={changed > 0}
          {...props}
        >
          <Icon name="sliders" size={18} />
        </button>
      )}
    >
      {() => (
        <div className="settings-panel">
          <label className="field">
            <span className="field-label">Title</span>
            <input
              className="input"
              placeholder="Taken from your first message"
              value={draft.title}
              maxLength={200}
              onChange={(event) => onChange({ ...draft, title: event.target.value })}
            />
          </label>
          <hr className="panel-rule" />
          <p className="panel-title">Tools</p>
          {tools.map((tool) => (
            <Switch
              key={tool.key}
              label={tool.label}
              explain={tool.explain}
              checked={features[tool.key]}
              onChange={(on) => setFeature(tool.key, on)}
            />
          ))}
          {servers.length > 0 && (
            <>
              <p className="panel-text">{SERVERS_ARE}</p>
              {servers.map((server) => (
                <label key={server.name} className="switch-row">
                  <span className="text">
                    {server.name}
                    <span className="explain">{serverWords(server.tools.length)}</span>
                  </span>
                  <input
                    type="checkbox"
                    className="server-box"
                    checked={chosen.includes(server.name)}
                    disabled={server.tools.length === 0}
                    onChange={(event) => setServer(server.name, event.target.checked)}
                  />
                </label>
              ))}
            </>
          )}
          <hr className="panel-rule" />
          <p className="panel-title">Harness</p>
          {SWITCHES.map((item) => (
            <Switch
              key={item.key}
              label={item.label}
              explain={item.explain}
              checked={features[item.key]}
              onChange={(on) => setFeature(item.key, on)}
            />
          ))}
          <Select
            name="protocol"
            value={features.protocol}
            onChange={(value) => setFeature("protocol", value)}
          />
          <Select
            name="grounding"
            value={features.grounding}
            onChange={(value) => setFeature("grounding", value)}
          />
          <Select
            name="compaction"
            value={features.compaction}
            onChange={(value) => setFeature("compaction", value)}
          />
          <hr className="panel-rule" />
          <p className="panel-title">Budgets of a run</p>
          {BUDGETS.map((item) => (
            <label key={item.key} className="switch-row">
              <span className="text">
                {item.label}
                <span className="explain">
                  {item.explain}
                  {item.bound && ` At most ${limits[item.bound].toLocaleString()} on this server.`}
                </span>
              </span>
              <input
                className="input"
                type="number"
                inputMode="numeric"
                min={1}
                max={item.bound ? limits[item.bound] : undefined}
                step={1}
                placeholder={String(defaults.budgets[item.key])}
                value={draft.budgets[item.key] ?? ""}
                onChange={(event) => setBudget(item.key, event.target.value)}
              />
            </label>
          ))}
        </div>
      )}
    </Popup>
  );
}
