// The bar that stands in the dock while the view is rewound: where the view is, a step back and
// a step forward between the points of the log, playing the session again from here, and the
// way back to now.

import { type RefObject, useEffect, useLayoutEffect, useRef } from "react";
import { pointsOf, stepFrom, useRewind, whereOf } from "../state/rewind";
import type { Transcript } from "../state/transcript";
import { Icon } from "./Icon";
import { KeyHint } from "./KeyHint";
import { KEYS } from "./ShortcutsDialog";
import "./rewind.css";

export function RewindBar({
  at,
  transcript,
  inputRef,
}: {
  /** The event the view is rewound to. */
  at: number;
  transcript: Transcript;
  inputRef: RefObject<HTMLTextAreaElement | null>;
}) {
  const playing = useRewind((s) => s.playing);
  const step = useRewind((s) => s.step);
  const now = useRewind((s) => s.now);
  const play = useRewind((s) => s.play);
  const stop = useRewind((s) => s.stop);
  const bar = useRef<HTMLElement>(null);
  const replay = useRef<HTMLButtonElement>(null);
  const points = pointsOf(transcript);

  // The bar goes away when the view is back at now. Focus that was on it moves on to the composer.
  useLayoutEffect(() => {
    const element = bar.current;
    return () => {
      if (element?.contains(document.activeElement)) inputRef.current?.focus();
    };
  }, [inputRef]);

  // Playing stops at any key and any click. The button that started it stops it by itself.
  useEffect(() => {
    if (!playing) return;
    const onPointer = (event: PointerEvent) => {
      if (!(event.target instanceof Node && replay.current?.contains(event.target))) stop();
    };
    const onKey = (event: KeyboardEvent) => {
      const presses = event.key === "Enter" || event.key === " ";
      if (!event.repeat && !(presses && event.target === replay.current)) stop();
    };
    window.addEventListener("keydown", onKey, true);
    window.addEventListener("pointerdown", onPointer, true);
    return () => {
      window.removeEventListener("keydown", onKey, true);
      window.removeEventListener("pointerdown", onPointer, true);
    };
  }, [playing, stop]);

  return (
    <section ref={bar} className="rewind" aria-label="Rewind">
      <p>
        <b>Rewound</b> to {whereOf(points, at)}
      </p>
      <div className="rewind-moves">
        <button
          type="button"
          className="icon-btn"
          aria-label="One step back"
          title="One step back"
          disabled={stepFrom(points, at, -1) === at}
          onClick={() => step(-1)}
        >
          <Icon name="chevronLeft" />
        </button>
        <button
          type="button"
          className="icon-btn"
          aria-label="One step forward"
          title="One step forward"
          onClick={() => step(1)}
        >
          <Icon name="chevron" />
        </button>
        <button
          ref={replay}
          type="button"
          className="icon-btn"
          aria-label={playing ? "Stop the replay" : "Replay from here"}
          title={playing ? "Stop the replay" : "Replay from here to now, a step at a time"}
          onClick={playing ? stop : play}
        >
          <Icon name={playing ? "pause" : "play"} />
        </button>
        <button type="button" className="btn ghost" aria-keyshortcuts="Escape" onClick={now}>
          Back to now
          <KeyHint keys={KEYS.now} />
        </button>
      </div>
    </section>
  );
}
