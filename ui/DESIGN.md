---
name: Singletree
description: The web interface of a self-hosted agent harness, set like a numbered technical handbook in two inks.
colors:
  spot: "oklch(0.43 0.085 208)"
  spot-fill: "oklch(0.38 0.075 210)"
  spot-fill-hover: "oklch(0.33 0.07 211)"
  on-spot: "oklch(0.985 0.01 200)"
  spot-tint: "oklch(0.95 0.022 203)"
  spot-rule: "oklch(0.84 0.045 205)"
  select: "oklch(0.86 0.06 205)"
  rail: "oklch(0.33 0.062 212)"
  rail-2: "oklch(0.385 0.066 211)"
  rail-3: "oklch(0.44 0.07 210)"
  rail-rule: "oklch(0.43 0.06 211)"
  rail-ink: "oklch(0.97 0.012 200)"
  rail-ink-2: "oklch(0.84 0.04 202)"
  rail-ok: "oklch(0.84 0.13 155)"
  amber: "oklch(0.46 0.105 65)"
  amber-mark: "oklch(0.72 0.15 72)"
  amber-tint: "oklch(0.965 0.035 88)"
  amber-rule: "oklch(0.83 0.095 82)"
  red: "oklch(0.5 0.18 28)"
  red-tint: "oklch(0.96 0.022 25)"
  red-rule: "oklch(0.84 0.07 25)"
  green: "oklch(0.45 0.11 152)"
  green-tint: "oklch(0.955 0.035 152)"
  paper: "oklch(0.985 0.003 205)"
  paper-2: "oklch(0.962 0.006 205)"
  paper-3: "oklch(0.932 0.009 205)"
  rule: "oklch(0.89 0.01 205)"
  rule-strong: "oklch(0.76 0.014 205)"
  ink: "oklch(0.23 0.02 225)"
  ink-2: "oklch(0.4 0.02 220)"
  ink-3: "oklch(0.5 0.018 220)"
typography:
  display:
    fontFamily: "Go, Lucida Grande, Lucida Sans Unicode, system-ui, sans-serif"
    fontSize: "1.25rem"
    fontWeight: 500
    lineHeight: 1.45
    letterSpacing: "-0.01em"
  headline:
    fontFamily: "Go, Lucida Grande, Lucida Sans Unicode, system-ui, sans-serif"
    fontSize: "1.0625rem"
    fontWeight: 500
    lineHeight: 1.35
  title:
    fontFamily: "Go, Lucida Grande, Lucida Sans Unicode, system-ui, sans-serif"
    fontSize: "0.9375rem"
    fontWeight: 500
    lineHeight: "24px"
  body:
    fontFamily: "Go, Lucida Grande, Lucida Sans Unicode, system-ui, sans-serif"
    fontSize: "0.9375rem"
    fontWeight: 400
    lineHeight: 1.6
  ui:
    fontFamily: "Go, Lucida Grande, Lucida Sans Unicode, system-ui, sans-serif"
    fontSize: "0.875rem"
    fontWeight: 400
    lineHeight: 1.45
  label:
    fontFamily: "Go, Lucida Grande, Lucida Sans Unicode, system-ui, sans-serif"
    fontSize: "0.8125rem"
    fontWeight: 500
    lineHeight: 1.45
  caption:
    fontFamily: "Go, Lucida Grande, Lucida Sans Unicode, system-ui, sans-serif"
    fontSize: "0.75rem"
    fontWeight: 400
    lineHeight: 1.45
  section-number:
    fontFamily: "Go, Lucida Grande, Lucida Sans Unicode, system-ui, sans-serif"
    fontSize: "0.8125rem"
    fontWeight: 400
    lineHeight: "24px"
    fontFeature: "tnum"
  code:
    fontFamily: "Go Mono, ui-monospace, SF Mono, Menlo, Consolas, monospace"
    fontSize: "0.78125rem"
    fontWeight: 400
    lineHeight: 1.55
rounded:
  box: "4px"
  inner: "3px"
  pill: "9px"
  round: "50%"
spacing:
  pad: "24px"
  pad-narrow: "12px"
  gutter: "56px"
  gutter-narrow: "44px"
  hang: "22px"
  gap: "8px"
components:
  button:
    backgroundColor: "{colors.paper}"
    textColor: "{colors.ink}"
    typography: "{typography.label}"
    rounded: "{rounded.box}"
    padding: "0 11px"
    height: "30px"
  button-hover:
    backgroundColor: "{colors.paper-2}"
  button-pressed:
    backgroundColor: "{colors.spot-tint}"
    textColor: "{colors.spot}"
  button-primary:
    backgroundColor: "{colors.spot-fill}"
    textColor: "{colors.on-spot}"
    typography: "{typography.label}"
    rounded: "{rounded.box}"
    padding: "0 11px"
    height: "30px"
  button-primary-hover:
    backgroundColor: "{colors.spot-fill-hover}"
  button-primary-disabled:
    backgroundColor: "{colors.paper-3}"
    textColor: "{colors.ink-3}"
  button-quiet:
    textColor: "{colors.ink-2}"
    rounded: "{rounded.box}"
    padding: "0 11px"
    height: "30px"
  button-danger:
    backgroundColor: "{colors.paper}"
    textColor: "{colors.red}"
    rounded: "{rounded.box}"
    height: "30px"
  button-danger-hover:
    backgroundColor: "{colors.red-tint}"
  icon-button:
    textColor: "{colors.ink-2}"
    rounded: "{rounded.box}"
    size: "30px"
  icon-button-hover:
    backgroundColor: "{colors.paper-3}"
    textColor: "{colors.ink}"
  input:
    backgroundColor: "{colors.paper}"
    textColor: "{colors.ink}"
    typography: "{typography.label}"
    rounded: "{rounded.box}"
    padding: "0 8px"
    height: "30px"
  tag:
    textColor: "{colors.ink-2}"
    typography: "{typography.caption}"
    rounded: "{rounded.inner}"
    padding: "0 6px"
    height: "18px"
  tag-spot:
    backgroundColor: "{colors.spot-tint}"
    textColor: "{colors.spot}"
  tag-fail:
    backgroundColor: "{colors.red-tint}"
    textColor: "{colors.red}"
  segmented-selected:
    backgroundColor: "{colors.spot-tint}"
    textColor: "{colors.spot}"
    height: "28px"
    padding: "0 10px"
  switch:
    backgroundColor: "{colors.rule-strong}"
    width: "32px"
    height: "18px"
  switch-checked:
    backgroundColor: "{colors.spot-fill}"
  rail:
    backgroundColor: "{colors.rail}"
    textColor: "{colors.rail-ink}"
    width: "264px"
  rail-new:
    backgroundColor: "{colors.rail-ink}"
    textColor: "{colors.rail}"
    rounded: "{rounded.box}"
    height: "32px"
  session-row:
    textColor: "{colors.rail-ink}"
    typography: "{typography.label}"
    rounded: "{rounded.box}"
    padding: "0 8px 0 10px"
    height: "34px"
  session-row-hover:
    backgroundColor: "{colors.rail-2}"
  session-row-current:
    backgroundColor: "{colors.rail-3}"
  work-header:
    backgroundColor: "{colors.paper}"
    height: "48px"
    padding: "0 12px 0 20px"
  tool-row:
    textColor: "{colors.ink}"
    typography: "{typography.label}"
    rounded: "{rounded.box}"
    height: "30px"
  tool-detail:
    backgroundColor: "{colors.paper}"
    rounded: "{rounded.box}"
    padding: "12px 14px"
  approval:
    backgroundColor: "{colors.amber-tint}"
    textColor: "{colors.ink}"
    rounded: "{rounded.box}"
    padding: "12px 14px"
  harness-note:
    textColor: "{colors.spot}"
    typography: "{typography.label}"
  composer:
    backgroundColor: "{colors.paper}"
    textColor: "{colors.ink}"
    typography: "{typography.body}"
    rounded: "{rounded.box}"
  timeline:
    backgroundColor: "{colors.paper-2}"
    height: "44px"
  workspace-panel:
    backgroundColor: "{colors.paper}"
    width: "440px"
  dialog:
    backgroundColor: "{colors.paper}"
    textColor: "{colors.ink}"
    rounded: "{rounded.box}"
    width: "480px"
  banner-fail:
    backgroundColor: "{colors.red-tint}"
    textColor: "{colors.ink}"
    rounded: "{rounded.box}"
    padding: "8px 12px"
---

# Design System: Singletree

## Overview

**Creative North Star: "The Numbered Handbook"**

A session is a document of record, set like a technical handbook from the minicomputer years. Every run and every step carries a section number (1, 1.1, 1.2, 2) in a fixed margin on the left. That number is an address: the timeline reads it out, and "Fork from here" uses it. The page is printed in two inks. Near-black ink on paper white is the user and the model. Petrol, the spot colour, is Singletree itself: the solid session rail, selection, focus, harness notes, repair tags, the running mark.

The interface is dense and quiet. A tool call is one 30 px line until the reader opens it. Boxes are drawn with one hairline and 4 px corners; nothing floats unless it really sits above the page. State changes take 130 to 200 ms and nothing animates on entry. The system was built against two things: the centred column of rounded chat bubbles over a grey sidebar, and its opposite, the terminal costume.

The colour values in the frontmatter are the light theme. Every colour token is a `light-dark()` pair in `src/styles/tokens.css`; the dark values are carried in the sidecar. Dark is the same printing reversed: paper goes to a deep blue-black, the spot colour lightens, and the rail stays petrol but drops in lightness.

**Key Characteristics:**
- A numbered margin beside every run and step; the numbers never move.
- Two inks: ink for people and the model, petrol for the harness.
- Amber, red and green appear only with a meaning attached.
- Go for everything read as language, Go Mono for everything that is literally a string on the machine.
- One hairline, 4 px corners, no shadow on the page.
- Light and dark from one set of tokens; works from 390 px up.

## Colors

A cool, slightly blue paper with near-black ink, one petrol spot colour, and three signal colours that are kept out of decoration.

### Primary
- **Petrol** (`spot`): text and marks that belong to Singletree. Harness notes, repair and "harness" tags, links, the focus ring, the caret, the current section number, the selected tab underline, the timeline handle and snapshot squares, the running mark.
- **Petrol Fill** (`spot-fill`, hover `spot-fill-hover`, text `on-spot`): the one filled button on a view (Send, Allow once, Start session, Back to latest) and the checked switch.
- **Petrol Tint** (`spot-tint`, border `spot-rule`): selected state on paper. The pressed toggle button, the chosen segment, the current file, harness tags, the past part of the timeline, the fork mark's rules.
- **Selection** (`select`): the text selection background.
- **Rail Petrol** (`rail`, `rail-2`, `rail-3`, `rail-rule`): the solid session rail. `rail-2` is hover and the filter field, `rail-3` is the current session, `rail-rule` is the one line above the rail foot.
- **Rail Ink** (`rail-ink`, `rail-ink-2`): text on the rail and the dimmer text beside it (times, placeholder, icons). `rail-ink` reversed with `rail` makes the New session button.

### Secondary
- **Amber** (`amber` for text and icons, `amber-mark` for the diamond and timeline ticks, `amber-tint` and `amber-rule` for the approval block): a person must act.

### Tertiary
- **Red** (`red`, `red-tint`, `red-rule`): something failed. Failed tool status, failed run footer, error flags, the failure banner, the fail tag, the Deny and delete buttons.
- **Green** (`green`, `green-tint`): a check passed. The verified run footer, a passed completion check, a successful connection test.
- **Rail Green** (`rail-ok`): the dot beside the server name while connected. One fixed value in both themes because the rail is dark in both.

### Neutral
- **Paper** (`paper`): the page, buttons, inputs, the composer, dialogs.
- **Paper 2** (`paper-2`): hover on rows and buttons, the timeline strip, code captions, output blocks, the viewer header, the checks editor.
- **Paper 3** (`paper-3`): pressed buttons, icon button hover, inline code, skeleton bars, the disabled primary button.
- **Rule** (`rule`): hairlines between regions and around quiet boxes.
- **Rule Strong** (`rule-strong`): borders of things that can be operated (buttons, inputs, the composer, dialogs) and the off switch.
- **Ink** (`ink`): text of the user and the model.
- **Ink 2** (`ink-2`): secondary text: labels, values in the header, tool targets, explanations.
- **Ink 3** (`ink-3`): the quietest text: margin numbers, timings, hints, placeholders, line numbers.

### Named Rules
**The Two-Ink Rule.** Ink is the user and the model. Petrol is Singletree. If the harness did it, wrote it or owns it, it is petrol; if a person or the model said it, it is ink. Never use petrol to decorate what the model said.

**The Signal Rule.** Amber means a person must act, red means something failed, green means a check passed. A plain successful tool call is not green: its tick and timing stay in Ink 3. Three exceptions follow convention and no others exist: added and removed lines in a diff sit on the green and red tints, the A and D letters in the change list use the same pair, and the dot beside the server name is green while connected.

**The Shape-With-Colour Rule.** A status never rests on colour alone. Queued is a hollow ring, running is a filled pulsing dot, waiting is a diamond, idle is an empty slot of the same width. Signal text always carries an icon or a word beside it.

## Typography

**Display Font:** Go (with Lucida Grande, Lucida Sans Unicode, system-ui, sans-serif)
**Body Font:** Go (same stack)
**Label/Mono Font:** Go Mono (with ui-monospace, SF Mono, Menlo, Consolas, monospace)

**Character:** One humanist sans and its typewriter companion, both from the Bell Labs to Plan 9 line, self-hosted from `public/fonts` in regular, italic, medium and bold (mono in regular and bold). The scale is small and fixed in rem, about 1.13 between steps; hierarchy comes from weight and position, not from size.

### Hierarchy
- **Display** (500, 1.25rem, -0.01em): the heading of the new-session view. Used once per view at most.
- **Headline** (500, 1.0625rem, 1.35): empty-state headings and the top heading level inside model output.
- **Title** (500, 0.9375rem, 24px line): the user's message, which opens a run and is set as its heading; dialog titles; the wordmark. Run numbers in the margin use this size at 700.
- **Body** (400, 0.9375rem, 1.6): the model's prose and the composer. Prose, the user's message and reasoning text hold a 72ch measure; tables, code, diffs and tool rows use the whole column.
- **UI** (400, 0.875rem, 1.45): the base size. Work header title (at 500), setting headings, tables in model output, the approval question.
- **Label** (500 for controls, 400 for rows, 0.8125rem): buttons, inputs, session rows, tool rows, harness notes, header facts, the timeline readout.
- **Caption** (400, 0.75rem): timings, tags, run footer facts, hints, sizes, the timeline key. At this size and at Label size in running explanations, word spacing is opened by 0.08em because the face sets tight.
- **Section number** (400, 0.8125rem, tabular numerals, 24px line): step numbers in the margin, Ink 3. The current one is petrol at 700.
- **Code** (Go Mono 400, 0.78125rem, 1.55): see the rule below. Inline code inside prose is 0.86em on Paper 3.

Weights in use are 400, 500 and 700. 500 is the working emphasis. 700 is kept for run numbers, the current section, the timeline's step readout, bold inside model output and the change letters.

### Named Rules
**The Literal String Rule.** Go Mono is for text that is literally a string on the machine: paths, commands, argument values, tool output, code, diffs, file names in the workspace, the server host, repair lists, key caps, and the A, M and D change letters. Labels, numbers, timings and status words are Go. Margin numbers are Go with tabular numerals, never mono.

**The No-Capitals Rule.** No uppercase labels and no tracked-out small type. Sentence case everywhere; the only letter-spacing in the system is -0.01em on the display heading.

## Layout

The shell is a two-column grid: the rail (264 px) and the work surface. The work surface is a column: a 48 px header, the transcript (the only part that scrolls), an optional timeline strip, and the composer pinned to the bottom. When the timeline is open, a 440 px workspace panel becomes a third column on the right.

The transcript column is 800 px wide at most and centred. Inside it, 24 px of padding on each side and a 56 px margin for section numbers leave a text column of 696 px. Every transcript row is the same two-column grid (margin, then text). The composer and the "looking at the past" bar are indented by the same margin so their left edge meets the text edge. The new-session view uses its own 720 px column with settings laid out as a 168 px heading column beside the controls, each setting separated by a hairline.

Spacing is tight and uneven on purpose: 1 to 2 px between tool and note rows, 6 px around a step, and 36 px with a hairline across the column where a new run opens. Gaps between controls are 6 or 8 px; padding inside a detail box is 12 px by 14 px. There is no global spacing scale beyond these observed values and the layout tokens.

Controls are 30 px tall. With a coarse pointer, buttons and inputs become 38 px, icon buttons 38 px square, and segments 36 px.

Two breakpoints:
- **1180 px and below:** the workspace panel leaves the grid and becomes a fixed overlay on the right edge (440 px or the full width, whichever is smaller) with the overlay shadow.
- **860 px and below:** the rail becomes a drawer (300 px or 86vw) that slides in from the left over a scrim, opened by a menu button in the header. The margin narrows to 44 px and the padding to 12 px. The header wraps its model and permission facts onto a second line at Caption size. Button labels in the header hide and leave their icons. The delivery control drops to its own full-width line in the composer. Settings stack into one column. Tool arguments stack label over value.

### Named Rules
**The Hanging Margin Rule.** Every line of text in the transcript starts on the same edge. Section numbers sit in the margin. Chevrons, note icons, the run-footer mark and the fork mark hang 22 px to the left of the text edge, inside the margin, so they never push text sideways.

**The Fixed Address Rule.** A section number is an address and does not change. Scrubbing the timeline folds the transcript at an event; the numbers above the fold stay exactly where they were.

## Elevation & Depth

The page is flat. Regions are separated by a hairline or by a step of paper tone (Paper, Paper 2, Paper 3), and the rail is separated by being a different ink. One shadow exists and it is used only for things that sit above the page.

### Shadow Vocabulary
- **Overlay** (`box-shadow: 0 12px 32px -8px oklch(0.2 0.04 220 / 0.28), 0 2px 8px -2px oklch(0.2 0.04 220 / 0.18)`): dialogs, the rail when it is open as a drawer, the workspace panel when it is an overlay, and the "Jump to latest" button that floats over the transcript.
- **Scrim** (`oklch(0.2 0.03 220 / 0.45)`): behind dialogs and the open drawer.

### Named Rules
**The Overlay-Only Rule.** A shadow means "this is above the page and will go away". Nothing that lives in the layout has one: no shadow on boxes, rows, buttons, the composer or the rail in its docked position.

## Shapes

Boxes have gently eased corners (4 px) and a single 1 px border. A box nested inside another box drops to 3 px: tags, the output block, a diff, inline code, the copy button, the rename field in the rail. Skeleton bars and the margin number's focus shape use 2 px. Only three things are round: status marks, the server dot and the switch. The waiting mark is the one deliberate exception to the circle: a small square turned 45 degrees.

Borders carry meaning by strength, not by thickness. Rule Strong outlines what can be operated, Rule outlines what is only shown. No box has a thicker border on one side. The only 2 px lines are the selected tab underline, the key cap's bottom edge, the focus ring and the heavy ticks on the timeline.

Icons are inline SVG on a 16 px grid with a 1.5 px round stroke and no fill (the Stop square is the one filled icon). They take the colour of the text beside them.

Focus is a 2 px petrol outline offset by 2 px on paper, and the same outline in Rail Ink on the rail. Inputs pull it in to -1 px; the composer shows it as a petrol border plus a 1 px outline.

## Components

Controls are plain and exact: one height, one border, the label says what happens.

### Buttons
- **Shape:** 30 px tall, 11 px side padding, 4 px corners, Label type at 500, 6 px between icon and label.
- **Default:** Paper with a Rule Strong border. Hover goes to Paper 2 with an Ink 3 border, active to Paper 3. As a toggle (the Timeline button), the pressed state is Petrol Tint with petrol text.
- **Primary:** Petrol Fill with On Spot text; hover darkens the fill. One per view. Disabled is Paper 3 with Ink 3 text.
- **Quiet:** no border and no fill, Ink 2 text; used for low-weight actions such as Checks.
- **Danger:** a default button with red text; hover fills with Red Tint. Used for Deny.
- **Icon button:** 30 px square, no border, Ink 2; hover fills with Paper 3.
- **Link button:** underlined petrol text at Label size for an action inside running text ("Show the workspace after this call").
- **Transitions:** background and border colour only, 130 ms, ease-out. Nothing moves or scales.

### Inputs / Fields
- **Text input and select:** 30 px tall, Paper, Rule Strong border, 4 px corners, Label size. Hover darkens the border; focus is the outline pulled in to -1 px. A mono variant is used when the value is a command or a URL.
- **Field:** a 500-weight label above the input, an optional Caption hint in Ink 3 below, and a one-line result that is green for a passed test and red for a failed one.
- **Switch:** 32 by 18 px, fully round. Off is Rule Strong with a Paper knob; on is Petrol Fill with the knob moved 14 px. Used for on/off features in new-session settings.
- **Segmented control:** a row of segments in one Rule Strong border with dividers between. The chosen segment is Petrol Tint with petrol text at 500. Used for the delivery mode in the composer.
- **Radio choices:** a native radio in petrol, a 500-weight name and an explanation in Ink 2, laid out as three columns (16 px, 84 px, rest); the whole row is the target and takes Paper 2 on hover.

### Tags and status
- **Tag:** 18 px tall, 3 px corners, Caption type, hairline border. Plain for neutral facts, Petrol Tint for "harness" and repair counts, Red Tint for a model error.
- **Status marks:** 8 px. Hollow ring for queued, pulsing petrol dot for running, amber diamond for waiting. On the rail the ring and dot are drawn in Rail Ink.
- **Status chip:** a mark plus a word in the work header, Label size. Amber when waiting for approval, red when disconnected.
- **Banner:** a full-width line with an icon, a sentence and an action, 4 px corners. The failure form is Red Tint with a Red Rule border.

### Navigation: the rail
- **Surface:** solid Rail Petrol, 264 px, full height. Head: the wordmark, the New session button (Rail Ink fill with Rail text, 32 px), a filter field on Rail 2.
- **Session row:** 34 px, Label size. A status mark slot, the title cut with an ellipsis, a relative time in tabular Caption. Hover is Rail 2, the current session is Rail 3 at 500. On hover or focus the time gives way to rename and delete icon buttons. Renaming and confirming a delete happen in the row itself, on Rail 2.
- **Foot:** above a Rail Rule line, the server host in Go Mono with its state under it, a round dot (green when connected, a pulsing dim dot while loading, an amber diamond on error), and icon buttons for shortcuts and theme.
- **Narrow:** a drawer from the left with the overlay shadow and a scrim; it slides in 200 ms.

### Work header
48 px with a hairline below. The session title at 500, then the status chip, then model and permission mode as label and value pairs (label in Ink 3, value in Ink 2), then the Timeline toggle on the right.

### Transcript rows
- **User message:** opens a run. The run number sits in the margin at Title size and 700; the message is set at Title size and 500 as the run's heading, with its time below in Caption. A hairline across the column and 36 px of space separate it from the run before.
- **Step:** the step number in the margin, then the model's prose at Body size. Reasoning is a one-line row (chevron in the margin, the word "Reasoning", a preview cut with an ellipsis) that opens to the full text in Ink 2.
- **Model output:** headings, lists, italic block quotes indented 18 px, tables with hairline rows, and code blocks in a hairline box with a Paper 2 caption line and a copy button. Code is set in ink; there is no syntax colouring.
- **Stream caret:** a 7 px petrol block after the last line while a step streams, blinking in two steps once a second.

### Tool row and its detail
One 30 px line: a chevron hanging in the margin, the verb at 500 ("Read", "Edit", "Run"), the target in Go Mono in Ink 2, optional tags, and on the right a status with its timing in Caption. A passed call shows a tick and its duration in Ink 3; a failed one is red; one that needs approval is amber. When the harness made the call itself, the verb is petrol and a "harness" tag follows. The row takes Paper 2 on hover and the chevron turns 90 degrees when open.

Open, the detail is a hairline box (12 by 14 px padding) with small headed blocks stacked 14 px apart: Arguments as a list with a 96 px label column and mono values, Change as a diff, Output as a mono block on Paper 2 with a 320 px height limit, repairs in petrol, errors in red, and a Caption foot naming the permission rule that applied.

### Diff
A mono table with two line-number columns (38 px each), a sign column and the text. Added lines sit on Green Tint with a green plus, removed lines on Red Tint with a red minus. Runs of unchanged lines collapse to one Paper 2 line in Go ("9 unchanged lines").

### Approval block
Sits directly under the tool row it is about. Amber Tint with an Amber Rule border, a warning icon in amber, the question in UI size with the lead phrase at 500, and three buttons: Allow once (primary), Allow for this session (default), Deny (danger). When the timeline shows a past moment at which a call was waiting, the block is replaced by one amber sentence.

### Harness note
A single petrol line at Label size with a small icon hanging in the margin, for what the harness did: compacted context, repaired a call, ran a completion check. A passed check has a green icon, a failed one a red icon; the text stays petrol. Notes with more to show open like a tool row.

### Run footer
Closes a run. A status line at Label size and 500, hanging in the margin with its icon, coloured by outcome (green when the checks passed; red when it failed, stalled, ran out of budget or the checks still fail; Ink 3 when it was stopped or no checks were set), then a wrapping list of facts in Caption: label in Ink 3, value in Ink (steps, tokens, time, cache, queue wait). A failure adds its message in red below.

### Fork mark
A petrol line between two Spot Rule hairlines saying where this session was forked from.

### Composer and delivery control
A Rule Strong box with 4 px corners holding a borderless textarea at Body size (44 px minimum) over a bar of controls: Checks (quiet) on the left, then, while a run is active, the delivery segments ("After this turn", "At the next step", "Interrupt now"), and on the right Stop and the primary button, whose label follows the mode (Send, Queue). Focus turns the box border petrol. The checks editor opens above the box as a Paper 2 panel with rows of name, command (mono) and remove.

When the timeline is at a past point, the composer is replaced by a bar that says where the reader is and offers Back to latest.

### Timeline strip
A Paper 2 strip between transcript and composer. A 44 px track holds one tick per event, drawn as crisp 1 px lines of different heights and strengths: minor events in Ink 3, tool calls in Ink 2, steps and user messages in Ink, run starts as 2 px ink ticks with the run number above. Harness events are 2 px petrol ticks, approvals amber, failures red; snapshots are small petrol squares under the baseline. Everything up to the handle sits on Petrol Tint. The handle is a 2 px petrol line with a small cap. Below the track: previous and next buttons, a readout (step number at 700, "event 45 of 71", what the event was, its time) and Fork from here.

**The key:** a Caption line at the right of the bar that explains the four coloured marks with a sample of each: Harness note, Needs you, Failed, Snapshot.

### Workspace panel
440 px, Paper, a hairline on its left. A head with the title and a Caption line saying which snapshot is shown; two tabs (Files, Changes) with a 2 px petrol underline on the selected one; a list of 28 px rows with file names in Go Mono, sizes in Caption, folders in Ink 2, and A, M, D letters in mono 700 (green, Ink 2, red). The current file is Petrol Tint. Below a Rule Strong line, a viewer with a 34 px Paper 2 header (path in mono, close button) shows the file with line numbers or its diff, edge to edge.

### New-session settings
A Display heading, a lead paragraph in Ink 2, the task composer, then settings as hairline-separated rows: a 168 px heading column and a body of radio choices, switches with explanations, inputs or the checks editor.

### Dialogs
Up to 480 px wide, Paper, Rule Strong border, 4 px corners, the overlay shadow and the scrim. A head with the title at Title size and a close icon button over a hairline; a body with 20 px padding and 16 px between fields. Key caps in the shortcuts dialog are mono Caption on Paper 2 with a 2 px bottom edge.

### Loading
Skeleton bars (8 to 10 px tall, 3 px corners) in Paper 3, or Rail 2 on the rail, fading between 35% and 100% opacity.

### Motion
State changes only: 130 ms for colour, 200 ms for the drawer, on one ease-out curve (`cubic-bezier(0.16, 1, 0.3, 1)`). Nothing animates on entry. Continuous motion is limited to the running mark's pulse, the stream caret and the fade of loading placeholders. With reduced motion, both durations go to zero and every keyframe animation is switched off from the tokens.

## Do's and Don'ts

### Do:
- **Do** give every run and step its section number in the margin, in Go with tabular numerals, and keep it fixed.
- **Do** colour by author: ink for the user and the model, petrol for anything the harness did or owns.
- **Do** hang chevrons, note icons and status marks 22 px into the margin so text keeps one left edge.
- **Do** show a tool call as one 30 px line and put arguments, diff and output behind the chevron.
- **Do** pair every status colour with a shape, an icon or a word.
- **Do** use Rule Strong for borders of things that can be operated and Rule for things that are only shown.
- **Do** use 4 px corners on boxes and 3 px on boxes nested inside them. The switch is the one pill (9 px); status marks are a circle or a square-cornered diamond.
- **Do** keep one filled petrol button per view.
- **Do** define every new colour as a `light-dark()` pair and check both themes.

### Don't:
- **Don't** set messages as rounded chat bubbles in a centred column over a grey sidebar.
- **Don't** dress the interface as a terminal: no all-mono pages, no green-on-black, no prompt characters as decoration.
- **Don't** use amber, red or green for emphasis or decoration; a passed tool call is not green.
- **Don't** put a shadow on anything that lives in the layout.
- **Don't** set labels, numbers or timings in Go Mono.
- **Don't** use uppercase labels or letter-spaced small type.
- **Don't** let a marker or icon indent the text it belongs to.
- **Don't** animate things in on entry, and don't add continuous motion beyond the running mark, the caret and loading placeholders.
- **Don't** renumber or move section numbers when the timeline is scrubbed.
