---
version: 1
slug: "src-app-tsx"
primary_target: "src/App.tsx"
related_targets: []
---

# Surface brief: the chat workspace

Scope: the whole web interface (session rail, transcript, composer, timeline scrubber, workspace
panel, new-session view, connection settings). Visitor mode: Operate.

Audience and job: a developer who runs an agent session for hours next to an editor and a
terminal; a second reader who evaluates what the harness did for a small local model. Task:
ask, watch, approve, stop, redirect, go back to an earlier point and fork. Content: the event
log itself. Constraints: Vite + React + TypeScript, no component kit, self-hosted fonts, light
and dark, 390 px and up.

How the direction was chosen: the owner was unavailable and no question channel was open to the
builder, so the decision round was not shown. The roll ran degraded (no challengers, no quality
boards). The builder's seven grounded candidates, by resonance: 1 bound lab notebook, 2 transit
line diagram, 3 minicomputer-era technical handbook, 4 flight recorder, 5 engineering revision
block, 6 preprint paper, 7 tree-ring core. The roll assigned candidate 3 and it was built
without a re-roll. Build path: code-led (Operate).

## Direction contract

THESIS: A session is a document of record, set like a numbered technical handbook. Every run
and step carries a section number in a fixed margin, and that number is the address the
timeline and "Fork from here" use. Refused: the centred column of rounded chat bubbles over a
grey sidebar, and its opposite, the terminal costume.

OWN-WORLD: Two-ink printing. Ink (near-black on paper white) is the user and the model. Petrol,
the spot colour, is Singletree itself: the solid session rail, selection, focus, harness notes,
repair marks, the running mark. Amber appears only where a person must act, red only for
failure, green only for a verified pass. Three stated exceptions follow convention: added and
removed lines in a diff sit on green and red tints, the A and D marks in the change list use the
same pair, and the dot beside the server name in the rail is green while connected. Go and Go Mono (the Bell Labs to Plan 9 type line),
fixed rem scale, hairline rules, 4 px corners on every box (status marks and the switch are
round), shadows on overlays only, tabular numerals in the
margin.

STORY: The reader sees what was asked, what the agent did step by step and what the harness
corrected, trusts the run footer, and can return to any numbered point and fork from it.

FIRST VIEWPORT: At 1440 x 900: a 264 px petrol rail on the left (name, New session, filter,
session rows with status marks). The work surface on the right: a 48 px header (title, status,
model, permission mode, timeline toggle), a transcript column up to 800 px wide with
a numbered margin on its left, and the composer pinned to the bottom with Send, the primary
action, at its right end. With the timeline open, a strip of event ticks sits between
transcript and composer and a workspace panel opens on the right.

FORM: Minicomputer-era technical handbook: numbered sections and two-colour printing. Position
3 of 7 on the ordered list. seed:3b874550bd8b8ca0. Signature interaction: dragging the timeline
re-folds the transcript at that event while the margin numbers stay fixed as addresses. Motion
grammar: 130 and 200 ms state changes only, ease-out, no entrance choreography; the only
continuous motion is the running mark and the stream caret.

FINISH: unreviewed and undocumented is unfinished; this build ends with the finish review, the verdict, DESIGN.md, and every shipping raster carrying its provenance

## Unresolved

- No logo exists; the wordmark is set in Go Medium.
- Syntax highlighting is left out of the first build (code is set in ink).
