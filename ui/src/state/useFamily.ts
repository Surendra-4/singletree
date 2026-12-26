import { useMemo } from "react";
import type { SessionFamily } from "../api/types";
import { useApp } from "./app";
import { ownPart, withOwn } from "./family";
import { useDerived } from "./useDerived";

/** The open session's family, with what its own log says of it: that is ahead of the server's. */
export function useFamily(): SessionFamily | null {
  const family = useApp((s) => s.family);
  // While the log is still being read, the server knows more.
  const own = useDerived((s) =>
    s.open && s.open.transcript.lastSeq >= s.open.historyEnd ? ownPart(s.open) : null,
  );
  return useMemo(() => (family && own ? withOwn(family, own) : family), [family, own]);
}
