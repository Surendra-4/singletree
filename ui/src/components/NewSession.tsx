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

/** Tasks a new sandbox can carry out with nothing in it but files and a shell. */
const EXAMPLES = [
  "Write a script that counts the words in a text file, and test it on a sample.",
  "Keep a to-do list in a Markdown file, and add a command that prints the open items.",
  "Write a function that reads dates like 25/12/2024 and 25.12.2024, with tests, and run them.",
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
  const dismissNotice = useApp((s) => s.dismissNotice);

  // The settings come from the server: nothing is shown or sent as a default before it answers.
  const [model, setModel] = useState<string | null>(null);
  const [permission, setPermission] = useState<PermissionMode | null>(null);
  const [settings, setSettings] = useState(NO_SETTINGS);
  const [checks, setChecks] = useState<Check[]>([]);
  // An example is put into the composer by starting the composer again with it.
  const [start, setStart] = useState({ text: "", round: 0 });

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
          key={start.round}
          inputRef={inputRef}
          kind="task"
          draft={start.text}
          maxChars={meta?.limits.max_message_chars ?? null}
          blocked={meta === null}
          checks={checks}
          onChecks={setChecks}
          run={null}
          onSend={(text) =>
            startSession({
              title: settings.title.trim(),
              // Only what was changed here: the server fills in the rest from its own defaults.
              config: {
                ...(model !== null && { model }),
                ...(permission !== null && { permission_mode: permission }),
                features: settings.features,
                budgets: settings.budgets,
              },
              checks,
              text,
            })
          }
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
                draft={settings}
                onChange={setSettings}
              />
            </>
          )}
        </Composer>
        <div className="starters">
          <p>It works in a fresh sandbox with files and a shell.</p>
          <ul aria-label="Example tasks">
            {EXAMPLES.map((text) => (
              <li key={text}>
                <button type="button" onClick={() => setStart({ text, round: start.round + 1 })}>
                  {text}
                </button>
              </li>
            ))}
          </ul>
        </div>
      </div>
    </div>
  );
}
