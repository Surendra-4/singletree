import { useMemo } from "react";
import { useApp } from "./app";
import { groupSessions, type SessionGroup } from "./groups";

/** The rows of the session list: every session that is loaded, together with its forks. */
export function useGroups(): SessionGroup[] {
  const sessions = useApp((s) => s.sessions);
  const deleting = useApp((s) => s.deleting);
  return useMemo(
    () => groupSessions(sessions.filter((session) => !deleting.has(session.id))),
    [sessions, deleting],
  );
}
