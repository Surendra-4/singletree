// The interface's icons: one 16 px grid and one round stroke, 1.2 px at 16 px. The mark, the send
// arrow and the check are drawn a step heavier, as the signs they are.

import type { ReactNode } from "react";

const HEAVY = "1.45";

const PATHS = {
  plus: <path d="M8 3.6v8.8M3.6 8h8.8" />,
  search: (
    <>
      <circle cx="7.2" cy="7.2" r="4" />
      <path d="m10.4 10.4 2.8 2.8" />
    </>
  ),
  menu: <path d="M3.2 5.2h9.6M3.2 8h9.6M3.2 10.8h9.6" />,
  close: <path d="m4.4 4.4 7.2 7.2M11.6 4.4l-7.2 7.2" />,
  chevron: <path d="m6 4 4 4-4 4" />,
  chevronDown: <path d="m4.4 6.4 3.6 3.6 3.6-3.6" />,
  chevronLeft: <path d="m10 4-4 4 4 4" />,
  play: <path d="M5.6 4.2v7.6L12 8z" />,
  pause: <path d="M6 4.4v7.2M10 4.4v7.2" />,
  // Back to an earlier point: an arrow that turns against the clock, around its hands.
  rewind: (
    <>
      <path d="M3.5 8a4.5 4.5 0 1 0 1.36-3.2M3.5 2.9v2.4h2.4" />
      <path d="M8 5.8V8l1.6 1.1" />
    </>
  ),
  // Once more: an arrow that turns with the clock.
  retry: <path d="M12.5 8a4.5 4.5 0 1 1-1.36-3.2M12.5 2.9v2.4h-2.4" />,
  check: <path d="m3.6 8.4 2.8 2.8 6-6.4" strokeWidth={HEAVY} />,
  pencil: (
    <path d="m3.2 12.8.64-2.72 6.96-6.96a1.12 1.12 0 0 1 1.6 0l.48.48a1.12 1.12 0 0 1 0 1.6l-6.96 6.96z" />
  ),
  trash: <path d="M3 4.5h10M6.5 4.5V3h3v1.5M4.5 4.5l.6 8.5h5.8l.6-8.5" />,
  copy: (
    <>
      <rect x="5.6" y="5.6" width="7.2" height="7.2" rx="1.6" />
      <path d="M10.4 5.6V4.4a1.2 1.2 0 0 0-1.2-1.2H4.4a1.2 1.2 0 0 0-1.2 1.2v4.8a1.2 1.2 0 0 0 1.2 1.2h1.2" />
    </>
  ),
  dots: (
    <g fill="currentColor" stroke="none">
      <circle cx="4" cy="8" r="0.96" />
      <circle cx="8" cy="8" r="0.96" />
      <circle cx="12" cy="8" r="0.96" />
    </g>
  ),
  sliders: (
    <>
      <path d="M3.2 5.2h5.2M12 5.2h.8M3.2 10.8H4M7.6 10.8h5.2" />
      <circle cx="10.16" cy="5.2" r="1.6" />
      <circle cx="5.84" cy="10.8" r="1.6" />
    </>
  ),
  // The app's own settings. The sliders above are the options of one session.
  gear: (
    <>
      <path d="M6.94 3.58 7.13 2.16 8.87 2.16 9.06 3.58 10.38 4.12 11.51 3.26 12.74 4.49 11.88 5.62 12.42 6.94 13.84 7.13 13.84 8.87 12.42 9.06 11.88 10.38 12.74 11.51 11.51 12.74 10.38 11.88 9.06 12.42 8.87 13.84 7.13 13.84 6.94 12.42 5.62 11.88 4.49 12.74 3.26 11.51 4.12 10.38 3.58 9.06 2.16 8.87 2.16 7.13 3.58 6.94 4.12 5.62 3.26 4.49 4.49 3.26 5.62 4.12z" />
      <circle cx="8" cy="8" r="1.9" />
    </>
  ),
  info: (
    <>
      <circle cx="8" cy="8" r="5.6" />
      <path d="M8 7.4v3.2M8 5.2h.01" />
    </>
  ),
  sidebar: (
    <>
      <rect x="2.4" y="3.2" width="11.2" height="9.6" rx="2" />
      <path d="M6.25 3.2v9.6" />
    </>
  ),
  panel: (
    <>
      <rect x="2.4" y="3.2" width="11.2" height="9.6" rx="2" />
      <path d="M9.75 3.2v9.6" />
    </>
  ),
  fork: (
    <>
      <circle cx="4.8" cy="4" r="1.44" />
      <circle cx="11.2" cy="4" r="1.44" />
      <circle cx="8" cy="12" r="1.44" />
      <path d="M4.8 5.44V6.4a2.4 2.4 0 0 0 2.4 2.4h1.6a2.4 2.4 0 0 0 2.4-2.4V5.44M8 8.8v1.76" />
    </>
  ),
  keyboard: (
    <>
      <rect x="1.5" y="4" width="13" height="8" rx="1.5" />
      <path d="M4 7h.01M6.5 7h.01M9 7h.01M11.5 7h.01M5 9.5h6" />
    </>
  ),
  sun: (
    <>
      <circle cx="8" cy="8" r="2.6" />
      <path d="M8 2.4v1M8 12.6v1M2.4 8h1M12.6 8h1M4.04 4.04l.7.7M11.26 11.26l.7.7M4.04 11.96l.7-.7M11.26 4.74l.7-.7" />
    </>
  ),
  moon: <path d="M13 9.4A5.4 5.4 0 0 1 6.6 3a5.4 5.4 0 1 0 6.4 6.4z" />,
  // The notes kept across sessions.
  notes: (
    <>
      <rect x="3.2" y="2.4" width="9.6" height="11.2" rx="1.8" />
      <path d="M5.8 5.6h4.4M5.8 8h4.4M5.8 10.4h2.4" />
    </>
  ),
  // Out through the door.
  signOut: (
    <path d="M6.6 3H4.4a1.2 1.2 0 0 0-1.2 1.2v7.6A1.2 1.2 0 0 0 4.4 13h2.2M10.2 5.2 13 8l-2.8 2.8M13 8H6.4" />
  ),
  // The connection to a server.
  plug: <path d="M6 2.6v2.6M10 2.6v2.6M4.4 5.2h7.2v2.2a3.6 3.6 0 0 1-7.2 0zM8 11v2.4" />,
  stop: (
    <rect x="4.8" y="4.8" width="6.4" height="6.4" rx="1.3" fill="currentColor" stroke="none" />
  ),
  send: <path d="M8 12.4V3.6M4.15 7.35 8 3.5l3.85 3.85" strokeWidth={HEAVY} />,
  down: <path d="M8 3v9.5M3.8 8.5 8 12.7l4.2-4.2" />,
  // The product's mark: a ring on the line it pulls, as a singletree sits in a harness.
  harness: (
    <g strokeWidth={HEAVY}>
      <path d="M2 8h3.44M10.56 8H14" />
      <circle cx="8" cy="8" r="2.56" />
    </g>
  ),
  alert: <path d="M8 2.5 14 13H2zM8 6.5v3M8 11.2h.01" />,
} satisfies Record<string, ReactNode>;

export type IconName = keyof typeof PATHS;

export function Icon({ name, size = 16 }: { name: IconName; size?: number }) {
  return (
    <svg
      className="icon"
      width={size}
      height={size}
      viewBox="0 0 16 16"
      fill="none"
      stroke="currentColor"
      strokeWidth="1.2"
      strokeLinecap="round"
      strokeLinejoin="round"
      aria-hidden="true"
    >
      {PATHS[name]}
    </svg>
  );
}
