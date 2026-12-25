---
version: 1
slug: "src-app-tsx"
primary_target: "src/App.tsx"
related_targets: []
---

# Surface brief: the chat workspace

Scope: the whole web interface (session rail, top bar, conversation, composer and approval card,
files panel, new-session screen, dialogs). Visitor mode: Operate.

Audience and job: a developer who gives an agent a task in a sandboxed workspace and stays with
it; a second reader who evaluates what the harness did for a small local model. Task: ask, read
the answer, see what changed and whether the check passed, approve, stop, redirect, look at the
files, go back to an earlier point and fork. Content: the session's event log. Constraints: Vite +
React + TypeScript, no component kit, self-hosted fonts, light and dark, 390 px and up.

How the direction was chosen: the owner previewed the first build (a numbered handbook with a
petrol rail and a timeline strip) and rejected it in words, quoted under FORM. That is the
standing exit taken by the owner, so no roll ran. Craft bar: the chat views of ChatGPT, Claude,
Codex and Cursor. Palette and type are the owner's own, taken from his portfolio site. A
clickable mockup was shown and approved ("the UI is awesome i really love it"). Build path:
code-led.

Unresolved: the owner then asked for a signature of its own ("i want a wow factor"). A second
layer was added to the mockup and waits for his decision: the session drawn as a line beside the
conversation with a ring at now, rewind with the files following, attempts and a race of
attempts, a tree of branches, a command bar. None of it is in this build.

## Direction contract

THESIS: A chat that stays a chat: what the person asked, what the agent answered, and one quiet
line for the work in between that opens to every step. Refused: the trace viewer, which shows
steps, reasoning and run metrics by default.

OWN-WORLD: White ground, or near-black #0b0b0d in the dark theme; ink #0f1013; warm-neutral
greys for surfaces and hairlines; one neon blue (#1fcbff, and #0090d0 for thin marks on white)
for the send button, live state, focus and selection only. Amber where a person must act, red
for failure, green for a verified check and added lines. Host Grotesk for everything read,
JetBrains Mono for code, paths and commands. 20 px bubbles, a 22 px composer, 8 to 14 px
controls, shadows on the composer and overlays only.

STORY: The reader gives a task, sees in one line what is happening now, reads the answer, sees
what changed and whether the check passed, and opens the work, the files or an earlier point
only when they want to.

FIRST VIEWPORT: At 1440 x 900: a 264 px rail on the page's own ground behind a hairline (mark
and name, New session, Search, sessions by day); a 52 px bar with the title and the Files
button; a conversation column up to 736 px, centred, user bubbles on the right and answers as
plain text; the composer docked under the column with Send, the primary action, at its right
end. On a new session the heading "What should the agent do?" and the composer sit mid-page.

FORM: The category standard, played straight. seed: none (pinned): "the frontend doesn't look
like a chat interface at all, too cluttered and a color design is not good, we need a strong
minimalistic design. take other harnesses as references, just do better than them." Signature
interaction: the work line unfolding in place into steps, and a step into its command and
output. Motion grammar: 120 to 260 ms state changes on an exponential ease-out; continuous
motion only on the ring while the agent works and on the stream caret.

FINISH: unreviewed and undocumented is unfinished; this build ends with the finish review, the verdict, DESIGN.md, and every shipping raster carrying its provenance
