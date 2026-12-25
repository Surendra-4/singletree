import type { ReactNode } from "react";
import type { Span } from "./tones";
import "./tones.css";

/** A line of code, or a whole block of it, in its tones. */
export function Toned({ spans }: { spans: readonly Span[] }): ReactNode {
  return spans.map((span, at) =>
    span.tone === null ? (
      span.text
    ) : (
      // A span is known by its place in the text and by nothing else.
      <span key={at} className={`tone-${span.tone}`}>
        {span.text}
      </span>
    ),
  );
}
