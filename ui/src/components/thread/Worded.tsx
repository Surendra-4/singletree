import { createElement, Fragment, type ReactElement } from "react";
import type { Part } from "../../state/thread";

const ADDRESS = /^https?:\/\//i;

/**
 * A worded line of the thread: its file names and commands are set in the code font. A web
 * address is marked, for a narrow screen to cut it.
 */
export function Worded({ parts }: { parts: readonly Part[] }): ReactElement {
  // The parts are passed as arguments: their order is the sentence, so React needs no keys.
  return createElement(
    Fragment,
    null,
    ...parts.map((part) => {
      if (!part.code) return part.text;
      const marked = ADDRESS.test(part.text) ? { className: "address" } : null;
      return createElement("code", marked, part.text);
    }),
  );
}
