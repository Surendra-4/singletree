import { createContext, useContext } from "react";

export interface ThreadContext {
  sessionId: string;
  /**
   * Call when the reader opens something, with the block that grows by it: the thread stops
   * following new output and keeps the end of that block clear of the dock.
   */
  opened: (block: HTMLElement | null) => void;
}

const Context = createContext<ThreadContext>({ sessionId: "", opened: () => undefined });

export const ThreadProvider = Context.Provider;
export const useThread = () => useContext(Context);
