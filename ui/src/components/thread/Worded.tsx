import { createElement, Fragment, type ReactElement } from "react";
import type { Part } from "../../state/thread";

/** A worded line of the thread: its file names and commands are set in the code font. */
export function Worded({ parts }: { parts: readonly Part[] }): ReactElement {
  // The parts are passed as arguments: their order is the sentence, so React needs no keys.
  return createElement(
    Fragment,
    null,
    ...parts.map((part) => (part.code ? createElement("code", null, part.text) : part.text)),
  );
}
