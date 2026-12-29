// The chips of the composer: the permission mode and the model, and on a session that has them,
// its tools. On a new session the first two are a choice. A session keeps all of it for its whole
// life, so afterwards a chip says what it has.

import type { Features, McpServer, ModelInfo, PermissionMode } from "../api/types";
import { Icon } from "./Icon";
import { Popup } from "./Popup";
import { SERVERS_ARE, type SessionTool, serverWords } from "./tools";

type Place = "above-start" | "below-start";

const PERMISSIONS: { value: PermissionMode; label: string; explain: string }[] = [
  { value: "auto", label: "Auto", explain: "Every call runs. The sandbox is the boundary." },
  {
    value: "ask",
    label: "Ask first",
    explain: "Calls that change files or run commands wait for your approval.",
  },
  {
    value: "readonly",
    label: "Read only",
    explain: "Calls that would change anything are denied.",
  },
];

function modelFacts(info: ModelInfo): string {
  const facts = [info.model, info.backend];
  if (info.context_window !== null) {
    facts.push(`${info.context_window.toLocaleString()} token context`);
  }
  if (info.slots !== null) {
    facts.push(
      `${info.slots} slot${info.slots === 1 ? "" : "s"} shared by everyone on this server`,
    );
  }
  return facts.join(" · ");
}

interface Option {
  value: string;
  label: string;
  explain: string;
}

function ConfigChip<Value extends string>({
  name,
  kept,
  value,
  options,
  place,
  onChange,
}: {
  /** What the chip sets, for its accessible name: "Permissions". */
  name: string;
  /** What to say under the value once it cannot be changed. */
  kept: string;
  value: Value;
  options: (Option & { value: Value })[];
  place: Place;
  /** Null on a session that exists. */
  onChange: ((value: Value) => void) | null;
}) {
  const chosen = options.find((option) => option.value === value);
  const label = chosen?.label ?? value;

  if (onChange === null) {
    return (
      <Popup
        kind="dialog"
        label={name}
        place={place}
        trigger={(props) => (
          <button type="button" className="chip" aria-label={`${name}: ${label}`} {...props}>
            <span>{label}</span>
          </button>
        )}
      >
        {() => (
          <div className="fact-panel">
            <p className="panel-title">{name}</p>
            <p className="panel-text">
              <strong>{label}</strong>
              {chosen && <span className="explain">{chosen.explain}</span>}
            </p>
            <p className="panel-text">{kept}</p>
          </div>
        )}
      </Popup>
    );
  }

  return (
    <Popup
      kind="menu"
      label={name}
      place={place}
      trigger={(props) => (
        <button type="button" className="chip" aria-label={`${name}: ${label}`} {...props}>
          <span>{label}</span>
          <Icon name="chevronDown" size={14} />
        </button>
      )}
    >
      {(close) =>
        options.map((option) => (
          <button
            key={option.value}
            type="button"
            role="menuitemradio"
            aria-checked={option.value === value}
            className="menu-item"
            onClick={() => {
              onChange(option.value);
              close();
            }}
          >
            <Icon name="check" />
            <span className="text">
              {option.label}
              <span className="explain">{option.explain}</span>
            </span>
          </button>
        ))
      }
    </Popup>
  );
}

export function PermissionChip({
  value,
  place,
  onChange,
}: {
  value: PermissionMode;
  place: Place;
  onChange: ((mode: PermissionMode) => void) | null;
}) {
  return (
    <ConfigChip
      name="Permissions"
      kept="A session keeps the permissions it started with."
      value={value}
      options={PERMISSIONS}
      place={place}
      onChange={onChange}
    />
  );
}

/** What a session has besides its files and shell. Nothing is drawn when it has nothing more. */
export function ToolsChip({
  features,
  tools,
  servers,
  place,
}: {
  features: Features;
  tools: SessionTool[];
  /** The MCP servers this server has now. */
  servers: McpServer[];
  place: Place;
}) {
  const has = tools.filter((tool) => features[tool.key]);
  const asked = features.mcp ?? [];
  if (has.length === 0 && asked.length === 0) return null;
  const words = has.map((tool, at) => (at === 0 ? tool.label : tool.label.toLowerCase()));
  // A server's name is kept as the operator wrote it.
  const label = [...words, ...asked].join(", ");
  return (
    <Popup
      kind="dialog"
      label="Tools"
      place={place}
      trigger={(props) => (
        <button type="button" className="chip" aria-label={`Tools: ${label}`} {...props}>
          <span>{label}</span>
        </button>
      )}
    >
      {() => (
        <div className="fact-panel">
          <p className="panel-title">Tools</p>
          {has.map((tool) => (
            <p key={tool.key} className="panel-text">
              <strong>{tool.label}</strong>
              <span className="explain">{tool.explain}</span>
            </p>
          ))}
          {asked.length > 0 && <p className="panel-text">{SERVERS_ARE}</p>}
          {asked.map((name) => {
            const server = servers.find((one) => one.name === name);
            return (
              <p key={name} className="panel-text">
                <strong>{name}</strong>
                <span className="explain">{serverWords(server?.tools.length ?? null)}</span>
              </p>
            );
          })}
          <p className="panel-text">A session keeps the tools it started with.</p>
        </div>
      )}
    </Popup>
  );
}

export function ModelChip({
  value,
  models,
  place,
  onChange,
}: {
  /** The name of the model as the session's configuration has it. */
  value: string;
  models: ModelInfo[];
  place: Place;
  onChange: ((name: string) => void) | null;
}) {
  return (
    <ConfigChip
      name="Model"
      kept="A session keeps the model it started with."
      value={value}
      options={models.map((info) => ({
        value: info.name,
        label: info.name,
        explain: modelFacts(info),
      }))}
      place={place}
      onChange={onChange}
    />
  );
}
