// The new-session screen, which is also the first one: the task box, and in its row the
// settings a session is created with.

import { type RefObject, useState } from "react";
import type { Check, PermissionMode } from "../api/types";
import { useApp } from "../state/app";
import { Composer } from "./Composer";
import { ModelChip, PermissionChip } from "./ConfigChips";
import { Notice } from "./Notice";
import { Ring } from "./Ring";
import { NO_SETTINGS, SessionSettings } from "./SessionSettings";
import { sessionTools } from "./tools";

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
  const dismissNotice = useApp((s) => s.dismissNotice);

  // The settings come from the server: nothing is shown or sent as a default before it answers.
  const [model, setModel] = useState<string | null>(null);
  const [permission, setPermission] = useState<PermissionMode | null>(null);
  const [settings, setSettings] = useState(NO_SETTINGS);
  const [checks, setChecks] = useState<Check[]>([]);
  const tools = meta ? sessionTools(meta) : [];
  // A server of an earlier version has none to name.
  const servers = meta?.mcp ?? [];

  return (
    <div className="stage">
      <div className="empty">
        {/* Where a session's line begins: the mark, with its line drawn across the pane. */}
        <div className="origin">
          <Ring state="idle" />
        </div>
        <h2>What should the agent do?</h2>
        {metaLoad.state === "error" && (
          <Notice
            actions={
              <>
                <button type="button" className="btn ghost" onClick={onConnection}>
                  Connection
                </button>
                <button type="button" className="btn primary" onClick={connect}>
                  Try again
                </button>
              </>
            }
          >
            {metaLoad.message}
          </Notice>
        )}
        {notice && <Notice onDismiss={dismissNotice}>{notice}</Notice>}
        <Composer
          inputRef={inputRef}
          kind="task"
          maxChars={meta?.limits.max_message_chars ?? null}
          blocked={meta === null}
          checks={checks}
          onChecks={setChecks}
          run={null}
          onSend={(text) => {
            // What was chosen for another connection and is not drawn here is not sent.
            const { mcp: chosen = [], ...features } = settings.features;
            for (const tool of tools) if (!tool.offered) delete features[tool.key];
            const mcp = chosen.filter((name) => servers.some((server) => server.name === name));
            return startSession({
              title: settings.title.trim(),
              // Only what was changed here: the server fills in the rest from its own defaults.
              config: {
                ...(model !== null && { model }),
                ...(permission !== null && { permission_mode: permission }),
                features: mcp.length > 0 ? { ...features, mcp } : features,
                budgets: settings.budgets,
              },
              checks,
              text,
            });
          }}
        >
          {meta && (
            <>
              <PermissionChip
                value={permission ?? meta.default_config.permission_mode}
                place="below-start"
                onChange={setPermission}
              />
              <ModelChip
                value={model ?? meta.default_config.model}
                models={meta.models}
                place="below-start"
                onChange={setModel}
              />
              <SessionSettings
                defaults={meta.default_config}
                limits={meta.limits}
                tools={tools.filter((tool) => tool.offered)}
                servers={servers}
                draft={settings}
                onChange={setSettings}
              />
            </>
          )}
        </Composer>
        <p className="hint">It works in a fresh sandbox with files and a shell.</p>
      </div>
    </div>
  );
}
