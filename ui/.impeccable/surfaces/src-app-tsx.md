---
version: 1
slug: "src-app-tsx"
primary_target: "src/App.tsx"
related_targets: []
---

# Surface brief: the chat workspace

Scope: the whole web interface (session rail, top bar, conversation, composer and approval card,
files panel, new-session screen, dialogs), and over it the second layer: the line beside the
conversation with rewind, the attempts at a message, the tree of forks and the command bar.
Visitor mode: Operate.

Audience and job: a developer who gives an agent a task in a sandboxed workspace and stays with
it; a second reader who evaluates what the harness did for a small local model. Task: ask, read
the answer, see what changed and whether the check passed, approve, stop, redirect, look at the
files, go back to an earlier point and fork. Content: the session's event log. Constraints: Vite +
React + TypeScript, no component kit, self-hosted fonts, light and dark, 390 px and up.

How the direction was chosen: the owner previewed the first build (a numbered handbook with a
petrol rail and a timeline strip) and rejected it in words, quoted under FORM. That is the
standing exit taken by the owner, so no roll ran. Craft bar: the chat views of ChatGPT, Claude,
Codex and Cursor. Palette and type are the owner's own, taken from his portfolio site. A
clickable mockup of the base was shown and approved ("the UI is awesome i really love it"), with
one reservation: "my only problem is it is looking like every other harness present at the
moment, i want a wow factor, a better UI and UX than everything present right now". Build path:
code-led.

The answer to that reservation is a second layer, mocked in the same mockup and shown to the
owner. Its core, the line, the ring and rewind, was approved by him and is in the main branch. He
then chose the next three parts, which are built too: attempts, a tree of forks, a command bar.
Not built, because he did not choose it: a race of attempts run at once.

## Direction contract

THESIS: A chat that stays a chat, on a session that is a line: what the person asked, what the
agent answered, one quiet line for the work in between that opens to every step, and beside it
the session itself, drawn as a line whose every recorded point can be returned to with the files
as they were. Refused: the trace viewer, which shows steps, reasoning and run metrics by
default; and the timeline strip, a second place to look.

OWN-WORLD: White ground, or near-black #0b0b0d in the dark theme; ink #0f1013; warm-neutral
greys for surfaces and hairlines; one neon blue (#1fcbff, and #0090d0 for thin marks on white)
for the send button, live state, focus and selection only. Amber where a person must act, red
for failure, green for a verified check and added lines. Host Grotesk for everything read,
JetBrains Mono for code, paths and commands. 20 px bubbles, a 22 px composer, 8 to 14 px
controls, shadows on the composer and overlays only. The line and its marks are hairlines and
small marks in the greys; of the layer only the ring, the running part of the line and the mark
of a running attempt take the blue.

STORY: The reader gives a task, sees in one line what is happening now, reads the answer, sees
what changed and whether the check passed. When they want an earlier state they press a point
on the line: what came after dims, the files show as they were, they step or replay, and what
they type next continues from there in a new session, leaving the first as it is.

FIRST VIEWPORT: At 1440 x 900: a 264 px rail on the page's own ground behind a hairline (mark
and name, New session, Search, sessions by day, a session and its forks in one row); a 52 px bar
with the title and the Files button; a conversation column up to 736 px, centred, user bubbles
on the right and answers as plain text; in the 44 px gutter on the column's left a 1 px line
from the first message to now, a small hollow node level with each message, a short tick for
each step of the work, and the ring at its end; the composer docked under the column with Send,
the primary action, at its right end. On a new session a hairline crosses the pane with the ring
on it above the heading "What should the agent do?" and the composer mid-page. Under 760 px
there is no line.

FORM: The category standard, played straight, plus one signature of the product's own. seed:
none (pinned): "the frontend doesn't look like a chat interface at all, too cluttered and a
color design is not good, we need a strong minimalistic design. take other harnesses as
references, just do better than them." Signature interaction: rewinding along the line, with
the files panel following the point, and continuing from it in a new session; the work line
still unfolds in place. Motion grammar: 120 to 260 ms state changes on an exponential ease-out;
the ring travels along the line when rewinding; continuous motion only on the ring while the
agent works and on the stream caret.

FINISH: unreviewed and undocumented is unfinished; this build ends with the finish review, the verdict, DESIGN.md, and every shipping raster carrying its provenance
