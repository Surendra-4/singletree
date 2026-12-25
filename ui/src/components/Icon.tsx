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
  history: (
    <>
      <path d="M2.8 8a5.2 5.2 0 1 0 1.6-3.75" />
      <path d="M2.5 2.8v2.6h2.6M8 5.2V8l2 1.3" />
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
  sun: (
    <>
      <circle cx="8" cy="8" r="2.6" />
      <path d="M8 1.8v1.4M8 12.8v1.4M1.8 8h1.4M12.8 8h1.4M3.6 3.6l1 1M11.4 11.4l1 1M3.6 12.4l1-1M11.4 4.6l1-1" />
    </>
  ),
  moon: <path d="M13 9.2A5.5 5.5 0 0 1 6.8 3a5.5 5.5 0 1 0 6.2 6.2z" />,
  keyboard: (
    <>
      <rect x="1.5" y="4" width="13" height="8" rx="1.5" />
      <path d="M4 7h.01M6.5 7h.01M9 7h.01M11.5 7h.01M5 9.5h6" />
    </>
  ),
  stop: (
    <rect x="4.8" y="4.8" width="6.4" height="6.4" rx="1.3" fill="currentColor" stroke="none" />
  ),
  send: <path d="M8 12.4V3.6M4.15 7.35 8 3.5l3.85 3.85" strokeWidth={HEAVY} />,
  down: <path d="M8 3v9.5M3.8 8.5 8 12.7l4.2-4.2" />,
  file: <path d="M4 2h5l3 3v9H4zM9 2v3h3" />,
  folder: <path d="M2 4.5h4l1.5 1.5H14v7H2z" />,
  wrench: (
    <path d="M10.5 2.5a3 3 0 0 0-2.9 3.9L2.8 11.2a1.4 1.4 0 0 0 2 2l4.8-4.8a3 3 0 0 0 3.9-2.9l-1.8 1.8-1.7-.5-.5-1.7z" />
  ),
  // The product's mark: a ring on the line it pulls, as a singletree sits in a harness.
  harness: (
    <g strokeWidth={HEAVY}>
      <path d="M2 8h3.44M10.56 8H14" />
      <circle cx="8" cy="8" r="2.56" />
    </g>
  ),
  alert: <path d="M8 2.5 14 13H2zM8 6.5v3M8 11.2h.01" />,
  layers: <path d="M8 2.5 13.5 5.5 8 8.5 2.5 5.5zM2.5 8.5 8 11.5l5.5-3" />,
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
