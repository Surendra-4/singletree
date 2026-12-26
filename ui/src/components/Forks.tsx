// The forks of the open session: a control in the bar that says how many there are, and the tree it
// opens, with a row for every session of the family and a line from each one to its forks. It is
// there only when there is more than one session to show.

import { type KeyboardEvent, useMemo } from "react";
import type { FamilyMember, SessionFamily } from "../api/types";
import { useApp } from "../state/app";
import { type Outcome, outcomeOf, ownOutcome, type TreeRow, treeRows } from "../state/family";
import { useRoving } from "./files/keys";
import { Icon } from "./Icon";
import { outcomeWords, Pip } from "./Pip";
import { Popup } from "./Popup";
import "./forks.css";

/** From one generation of forks to the next, in px. */
const STEP = 16;
/** Generations past this one are drawn at the same depth. */
const DEEPEST = 6;

const drawnAt = (depth: number) => Math.min(depth, DEEPEST) * STEP;

/** The line that comes to a row from the session it left, and the ones that go past it. */
function Lines({ row }: { row: TreeRow }) {
  return (
    <>
      {row.passing.map((depth) => (
        <i key={depth} className="past" style={{ left: drawnAt(depth) }} />
      ))}
      {row.parent !== null && <i className="from" style={{ left: drawnAt(row.depth - 1) }} />}
      {row.forks && <i className="on" style={{ left: drawnAt(row.depth) }} />}
    </>
  );
}

function Tree({
  family,
  openId,
  onOpen,
}: {
  family: SessionFamily;
  openId: string | null;
  onOpen: (session: FamilyMember) => void;
}) {
  const own = useApp((s) => (s.open ? ownOutcome(s.open.transcript) : "none"));
  const rows = useMemo(() => treeRows(family), [family]);
  const roving = useRoving<HTMLDivElement>(
    rows.map((row) => row.session.id),
    openId,
  );
  const deepest = Math.max(...rows.map((row) => row.depth));

  const onKeyDown = (event: KeyboardEvent<HTMLElement>, row: TreeRow, index: number) => {
    if (event.key === "Enter" || event.key === " ") onOpen(row.session);
    else if (event.key === "ArrowLeft") roving.focus(row.parent ?? index);
    else if (event.key === "ArrowRight") roving.focus(row.forks ? index + 1 : index);
    else {
      roving.onKey(event, index);
      return;
    }
    event.preventDefault();
  };

  return (
    <div className="fork-tree" role="tree" aria-label="Sessions and their forks" ref={roving.list}>
      {rows.map((row, index) => {
        const { session } = row;
        const current = session.id === openId;
        const outcome: Outcome = current ? own : outcomeOf(session);
        const words = session.first_message ?? (session.title || "Untitled session");
        return (
          <div
            key={session.id}
            className="fork-row"
            role="treeitem"
            aria-level={row.depth + 1}
            aria-selected={current}
            aria-current={current ? "page" : undefined}
            data-autofocus={roving.tabIndex(session.id) === 0 ? "" : undefined}
            title={words}
            tabIndex={roving.tabIndex(session.id)}
            onClick={() => onOpen(session)}
            onKeyDown={(event) => onKeyDown(event, row, index)}
            {...roving.row(session.id, index)}
          >
            <span className="fork-lines" style={{ width: drawnAt(deepest) + STEP }}>
              <Lines row={row} />
              <span className="fork-point" style={{ left: drawnAt(row.depth) }}>
                <Pip outcome={outcome} current={current} />
              </span>
            </span>
            <span className="words">{words}</span>
            <span className="outcome">{outcomeWords(outcome)}</span>
          </div>
        );
      })}
    </div>
  );
}

export function Forks() {
  const family = useApp((s) => s.family);
  const openId = useApp((s) => s.open?.id ?? null);
  const error = useApp((s) => s.familyError);
  const refresh = useApp((s) => s.refreshFamily);
  const navigate = useApp((s) => s.navigate);
  if (!family || family.sessions.length < 2) return null;

  return (
    <div className="forks">
      <Popup
        kind="dialog"
        label="Forks"
        place="below-end"
        onToggle={(open) => {
          if (open) void refresh();
        }}
        trigger={(props) => (
          <button type="button" className="tool" title="The forks of this session" {...props}>
            <Icon name="fork" size={18} />
            <span className="words">Forks</span>
            <span className="count">
              {family.sessions.length - 1}
              {family.truncated && "+"}
            </span>
          </button>
        )}
      >
        {(close) => (
          <>
            <Tree
              family={family}
              openId={openId}
              onOpen={(session) => {
                close();
                navigate({ view: "session", id: session.id });
              }}
            />
            {family.truncated && (
              <p className="fork-note">
                Only the first {family.sessions.length} sessions are listed here.
                {!family.sessions.some((session) => session.id === openId) &&
                  " This one is not among them."}
              </p>
            )}
            {error !== null && (
              <p className="fork-note" role="status">
                This list may be out of date. {error}
              </p>
            )}
          </>
        )}
      </Popup>
    </div>
  );
}
