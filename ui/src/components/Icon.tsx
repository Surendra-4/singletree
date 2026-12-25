// The interface's icons: one 16 px grid, one 1.5 px round stroke.

import type { ReactNode } from "react";

const PATHS = {
  plus: <path d="M8 3v10M3 8h10" />,
  search: (
    <>
      <circle cx="7" cy="7" r="4.25" />
      <path d="M10.2 10.2 13.5 13.5" />
    </>
  ),
  menu: <path d="M2.5 4.5h11M2.5 8h11M2.5 11.5h11" />,
  close: <path d="m4 4 8 8M12 4l-8 8" />,
  chevron: <path d="M6 3.5 10.5 8 6 12.5" />,
  check: <path d="m3 8.5 3.2 3.2L13 4.8" />,
  pencil: <path d="m10.8 2.7 2.5 2.5L5.5 13H3v-2.5z" />,
  trash: <path d="M3 4.5h10M6.5 4.5V3h3v1.5M4.5 4.5l.6 8.5h5.8l.6-8.5" />,
  history: (
    <>
      <path d="M2.8 8a5.2 5.2 0 1 0 1.6-3.75" />
      <path d="M2.5 2.8v2.6h2.6M8 5.2V8l2 1.3" />
    </>
  ),
  fork: (
    <>
      <circle cx="4.5" cy="3.5" r="1.5" />
      <circle cx="11.5" cy="3.5" r="1.5" />
      <circle cx="8" cy="12.5" r="1.5" />
      <path d="M4.5 5v1.5a2 2 0 0 0 2 2h3a2 2 0 0 0 2-2V5M8 8.5V11" />
    </>
  ),
  server: (
    <>
      <rect x="2.5" y="3" width="11" height="4" rx="1" />
      <rect x="2.5" y="9" width="11" height="4" rx="1" />
      <path d="M5 5h.01M5 11h.01" />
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
  stop: <rect x="4.25" y="4.25" width="7.5" height="7.5" rx="1" fill="currentColor" />,
  send: <path d="M8 13V3.5M3.8 7.5 8 3.3l4.2 4.2" />,
  down: <path d="M8 3v9.5M3.8 8.5 8 12.7l4.2-4.2" />,
  file: <path d="M4 2h5l3 3v9H4zM9 2v3h3" />,
  folder: <path d="M2 4.5h4l1.5 1.5H14v7H2z" />,
  wrench: (
    <path d="M10.5 2.5a3 3 0 0 0-2.9 3.9L2.8 11.2a1.4 1.4 0 0 0 2 2l4.8-4.8a3 3 0 0 0 3.9-2.9l-1.8 1.8-1.7-.5-.5-1.7z" />
  ),
  // The product's mark: a singletree, the bar a harness pulls through.
  harness: (
    <>
      <path d="M2.5 8h3.7M9.8 8h3.7M2.5 5.8v4.4M13.5 5.8v4.4" />
      <circle cx="8" cy="8" r="1.8" />
    </>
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
      strokeWidth="1.5"
      strokeLinecap="round"
      strokeLinejoin="round"
      aria-hidden="true"
    >
      {PATHS[name]}
    </svg>
  );
}
