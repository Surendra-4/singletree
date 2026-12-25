import { createContext, useContext } from "react";

export interface ThreadContext {
  sessionId: string;
  /** Call when the reader opens something: the thread stops following new output. */
  release: () => void;
}

const Context = createContext<ThreadContext>({ sessionId: "", release: () => undefined });

export const ThreadProvider = Context.Provider;
export const useThread = () => useContext(Context);
