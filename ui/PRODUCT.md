# Product

<!-- impeccable:product-schema 1 -->

> How this record was made: the owner was not available for the init interview (he handed the
> work over with full autonomy and no question channel was open to the builder). Every fact
> below is taken from the written brief, `docs/ARCHITECTURE.md`, `src/singletree/events.py` and
> `src/singletree/protocols.py`. Lines marked *(inferred)* are the builder's reading of those
> sources and are open for the owner to correct.

## Platform

web

## Stack

delegated: Vite + React 19 + TypeScript (strict), zustand for state, @tanstack/react-virtual
for long files and diffs, plain CSS with custom properties, no component kit. The brief named this
stack; the choice was not the builder's.

## Users

- **The person running an agent session.** A developer or technical operator who gives the
  agent a task in a sandboxed workspace and stays with it: reads what it says, watches what it
  does, approves or denies risky calls, stops it, redirects it. They work in this screen for
  hours, usually at a desk with an editor and a terminal next to it. *(inferred: the desk
  scene; the brief says "an app people work in for hours".)*
- **The person evaluating a small local model.** They care about what the harness did to make
  the model usable: repaired calls, guard interventions, compaction, cache hits, queue wait.
  They read the run footer and the harness notes as evidence. *(inferred from the
  architecture's bench and profile features.)*
- Many users share one deployment. Each API key maps to one tenant and sees only its sessions.

## Product Purpose

Singletree is a source-available, self-hosted agent harness server: an LLM agent that calls tools,
edits files and runs commands in a sandbox. This web interface is how a person talks to the
agent, sees exactly what it did, answers its approval requests, and goes back to any earlier
point of a session. Success: the user can trust and steer a run without reading raw JSON, and
never loses their place while output streams.

## Positioning

Every session is an append-only event log, and everything on screen is a fold of that log. So
a session can be resumed after a crash, scrubbed back to any event, shown with the workspace
as it was at that moment, and forked from there into a new session. A chat product that keeps
only the latest state cannot offer this.

## Operating Context

- Small open models served locally (llama.cpp first, any OpenAI-compatible server second).
  They are slow, their slots are shared, and they make malformed tool calls, so the harness
  repairs, validates and guards. Those interventions are product facts the user should see.
- Six tools: `list_files`, `read_file`, `search`, `write_file`, `edit_file`, `run`.
- Permission modes: `auto`, `ask`, `readonly`. In `ask`, mutating calls wait for the user.
- A session has statuses `idle`, `queued`, `running`, `waiting`.
- A user can send a message while a run is active, with a delivery mode: after this turn, at
  the next step, or interrupt now.
- Runs end as `completed` (verified true, false or not checked), `failed`, `cancelled`,
  `stalled` or `budget_exhausted`.
- Connection: a server URL and an API key (`Authorization: Bearer`), or no key when the server
  runs with `auth = "none"`.

## Capabilities and Constraints

- The API contract is `docs/ARCHITECTURE.md` ("The session log", "Server") and `events.py`.
  The UI does not change it.
- The transcript is rendered from the event log through one pure reducer; live deltas are
  never stored and a client that missed them still gets the final event.
- No paid services, no analytics, no fonts or scripts loaded from third-party hosts at run
  time.
- Must work down to a 390 px wide viewport, in light and dark themes.
- Terminology is the server's: session, run, step, tool call, approval, snapshot, fork,
  completion check, harness note. The UI uses these words and no synonyms. It adds one of its
  own, *attempt*: one of the sessions that went on from the same point with a message, which are
  the session itself and the forks made there.
- Undecided: authentication beyond a pasted API key; multi-user presence; import and export
  in the UI (the routes exist, the brief did not ask for them).

## Brand Commitments

- Name: Singletree. No logo was given.
- Palette and type are the owner's own, taken from the owner's portfolio site and approved on
  the mockup: a white ground, or near-black in the dark theme; ink #0f1013; one neon blue,
  #1fcbff; Host Grotesk for what is read and JetBrains Mono for code. *(How they are used is
  recorded in DESIGN.md, not here.)*
- Voice *(inferred from the architecture document's own prose)*: plain, exact, no hype; says
  what happened and what the user can do next.

## Evidence on Hand

- The event schema and architecture document in this repository.
- No screenshots, customers, benchmarks or testimonials exist; none may be invented.
- Demonstration sessions in `ui/mock/` are synthetic fixtures written for development.

## Product Principles

1. The log is the truth. Show what happened in the order it happened; never rewrite history in
   the interface.
2. One line first, detail on request. A tool call is a row, not a card of JSON.
3. The reader keeps their place. Streaming never moves what the user is reading.
4. The harness's work is visible but quiet. Repairs, guards and checks are marked, not shouted.
5. Every state has a next step: errors offer retry, empty screens teach, approvals wait.

## Accessibility & Inclusion

WCAG 2.2 AA contrast in both themes. Everything works from the keyboard with visible focus.
The transcript is a log region; the token stream is not announced; a separate polite status
line announces run start, run finish and pending approvals. Reduced-motion preference is
honoured.
