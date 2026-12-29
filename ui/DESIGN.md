---
name: Singletree
description: The web interface of a self-hosted agent harness. A plain chat in ink and greys, with one neon blue for send, live state, focus and selection, the session drawn as a line beside it that the view can be rewound along, and a switcher between the attempts at a message.
colors:
  accent: "#1fcbff"
  accent-hover: "#5cdaff"
  on-accent: "#0f1013"
  accent-mark: "#0090d0"
  accent-mark-dark: "#1fcbff"
  accent-soft: "#e2f7ff"
  accent-soft-dark: "#0a2532"
  warn: "#a85900"
  warn-dark: "#f0b24a"
  bad: "#c62828"
  bad-dark: "#ff6b62"
  ok: "#1a7f37"
  ok-dark: "#4cc26b"
  add-bg: "#e8f6ec"
  add-bg-dark: "#0f2718"
  del-bg: "#fdeceb"
  del-bg-dark: "#2c1314"
  bg: "#ffffff"
  bg-dark: "#0b0b0d"
  surface: "#f4f4f2"
  surface-dark: "#141417"
  surface-2: "#ebebe7"
  surface-2-dark: "#1b1b1f"
  line: "#e6e6e2"
  line-dark: "#24242a"
  line-2: "#d4d4ce"
  line-2-dark: "#34343c"
  field: "#8a8b91"
  field-dark: "#66666e"
  ink: "#0f1013"
  ink-dark: "#f3f3f0"
  ink-2: "#464850"
  ink-2-dark: "#bcbcc2"
  ink-3: "#6a6c74"
  ink-3-dark: "#91919a"
typography:
  display:
    fontFamily: "Host Grotesk, ui-sans-serif, system-ui, sans-serif"
    fontSize: "28px"
    fontWeight: 600
    lineHeight: "34px"
    letterSpacing: "-0.02em"
  title:
    fontFamily: "Host Grotesk, ui-sans-serif, system-ui, sans-serif"
    fontSize: "15px"
    fontWeight: 600
    lineHeight: "20px"
    letterSpacing: "-0.01em"
  title-sm:
    fontFamily: "Host Grotesk, ui-sans-serif, system-ui, sans-serif"
    fontSize: "14px"
    fontWeight: 600
    lineHeight: "20px"
  reading:
    fontFamily: "Host Grotesk, ui-sans-serif, system-ui, sans-serif"
    fontSize: "16px"
    fontWeight: 400
    lineHeight: "26px"
  message:
    fontFamily: "Host Grotesk, ui-sans-serif, system-ui, sans-serif"
    fontSize: "16px"
    fontWeight: 400
    lineHeight: "24px"
  body:
    fontFamily: "Host Grotesk, ui-sans-serif, system-ui, sans-serif"
    fontSize: "14px"
    fontWeight: 400
    lineHeight: "20px"
  button:
    fontFamily: "Host Grotesk, ui-sans-serif, system-ui, sans-serif"
    fontSize: "14px"
    fontWeight: 500
    lineHeight: "20px"
  label:
    fontFamily: "Host Grotesk, ui-sans-serif, system-ui, sans-serif"
    fontSize: "13.5px"
    fontWeight: 400
    lineHeight: "20px"
  meta:
    fontFamily: "Host Grotesk, ui-sans-serif, system-ui, sans-serif"
    fontSize: "13px"
    fontWeight: 400
    lineHeight: "18px"
  caption:
    fontFamily: "Host Grotesk, ui-sans-serif, system-ui, sans-serif"
    fontSize: "12px"
    fontWeight: 400
    lineHeight: "16px"
  code:
    fontFamily: "JetBrains Mono, ui-monospace, SFMono-Regular, Menlo, monospace"
    fontSize: "13px"
    fontWeight: 400
    lineHeight: "20px"
  code-sm:
    fontFamily: "JetBrains Mono, ui-monospace, SFMono-Regular, Menlo, monospace"
    fontSize: "12.5px"
    fontWeight: 400
    lineHeight: "20px"
  kbd:
    fontFamily: "JetBrains Mono, ui-monospace, SFMono-Regular, Menlo, monospace"
    fontSize: "11px"
    fontWeight: 500
    lineHeight: "16px"
rounded:
  xs: "5px"
  sm: "6px"
  md: "8px"
  control: "8px"
  lg: "10px"
  xl: "12px"
  card: "16px"
  bubble: "20px"
  composer: "22px"
  full: "50%"
spacing:
  rail: "264px"
  files: "460px"
  bar: "52px"
  gutter: "44px"
  column: "736px"
  column-start: "72px"
  column-end: "28px"
  dock-rise: "28px"
components:
  send:
    backgroundColor: "{colors.accent}"
    textColor: "{colors.on-accent}"
    rounded: "{rounded.full}"
    size: "34px"
  send-hover:
    backgroundColor: "{colors.accent-hover}"
  send-disabled:
    backgroundColor: "{colors.surface-2}"
    textColor: "{colors.ink-3}"
  send-stop:
    backgroundColor: "{colors.ink}"
    textColor: "{colors.bg}"
  send-stop-hover:
    backgroundColor: "{colors.ink-2}"
  button-primary:
    backgroundColor: "{colors.ink}"
    textColor: "{colors.bg}"
    typography: "{typography.button}"
    rounded: "{rounded.control}"
    height: "32px"
    padding: "0 12px"
  button-primary-hover:
    backgroundColor: "{colors.ink-2}"
  button-ghost:
    textColor: "{colors.ink}"
    typography: "{typography.button}"
    rounded: "{rounded.control}"
    height: "32px"
    padding: "0 12px"
  button-ghost-hover:
    backgroundColor: "{colors.surface}"
  button-text:
    textColor: "{colors.ink-2}"
    typography: "{typography.body}"
    rounded: "{rounded.control}"
    height: "32px"
    padding: "0 6px"
  button-text-hover:
    textColor: "{colors.ink}"
  icon-button:
    textColor: "{colors.ink-3}"
    rounded: "{rounded.md}"
    size: "32px"
  icon-button-hover:
    backgroundColor: "{colors.surface}"
    textColor: "{colors.ink}"
  chip:
    textColor: "{colors.ink-2}"
    typography: "{typography.label}"
    rounded: "{rounded.md}"
    height: "30px"
    padding: "0 8px"
  chip-hover:
    backgroundColor: "{colors.surface}"
    textColor: "{colors.ink}"
  input:
    backgroundColor: "{colors.bg}"
    textColor: "{colors.ink}"
    typography: "{typography.body}"
    rounded: "{rounded.control}"
    height: "34px"
    padding: "0 10px"
  composer:
    backgroundColor: "{colors.bg}"
    textColor: "{colors.ink}"
    typography: "{typography.message}"
    rounded: "{rounded.composer}"
    padding: "12px 10px 10px 16px"
  bubble:
    backgroundColor: "{colors.surface}"
    textColor: "{colors.ink}"
    typography: "{typography.message}"
    rounded: "{rounded.bubble}"
    padding: "10px 16px"
  work-line:
    textColor: "{colors.ink-3}"
    typography: "{typography.body}"
    rounded: "{rounded.sm}"
    padding: "2px 8px 2px 4px"
  step:
    textColor: "{colors.ink-2}"
    typography: "{typography.body}"
    rounded: "{rounded.sm}"
    padding: "2px 8px"
  step-hover:
    backgroundColor: "{colors.surface}"
    textColor: "{colors.ink}"
  detail:
    backgroundColor: "{colors.surface}"
    textColor: "{colors.ink-2}"
    typography: "{typography.code-sm}"
    rounded: "{rounded.lg}"
    padding: "10px 12px"
  code-block:
    backgroundColor: "{colors.surface}"
    textColor: "{colors.ink}"
    typography: "{typography.code}"
    rounded: "{rounded.xl}"
    padding: "4px 14px 14px"
  changes:
    textColor: "{colors.ink}"
    typography: "{typography.label}"
    rounded: "{rounded.lg}"
    height: "34px"
    padding: "0 8px 0 12px"
  changes-hover:
    backgroundColor: "{colors.surface}"
  approval:
    backgroundColor: "{colors.bg}"
    textColor: "{colors.ink}"
    typography: "{typography.body}"
    rounded: "{rounded.card}"
    padding: "14px 14px 12px 16px"
  nav-row:
    textColor: "{colors.ink-2}"
    typography: "{typography.body}"
    rounded: "{rounded.md}"
    height: "34px"
    padding: "0 8px"
  nav-row-current:
    backgroundColor: "{colors.surface}"
    textColor: "{colors.ink}"
  tab:
    textColor: "{colors.ink-3}"
    typography: "{typography.label}"
    rounded: "{rounded.md}"
    height: "30px"
    padding: "0 10px"
  tab-selected:
    backgroundColor: "{colors.surface}"
    textColor: "{colors.ink}"
  popup-panel:
    backgroundColor: "{colors.bg}"
    textColor: "{colors.ink}"
    typography: "{typography.body}"
    rounded: "{rounded.xl}"
    padding: "6px"
  menu-item:
    textColor: "{colors.ink}"
    typography: "{typography.body}"
    rounded: "{rounded.md}"
    padding: "7px 10px"
  menu-item-hover:
    backgroundColor: "{colors.surface}"
  dialog:
    backgroundColor: "{colors.bg}"
    textColor: "{colors.ink}"
    typography: "{typography.body}"
    rounded: "{rounded.card}"
    width: "440px"
  kbd:
    textColor: "{colors.ink-3}"
    typography: "{typography.kbd}"
    rounded: "{rounded.xs}"
    padding: "0 4px"
  ring:
    textColor: "{colors.ink-3}"
    rounded: "{rounded.full}"
    size: "8px"
  ring-large:
    size: "14px"
  ring-live:
    textColor: "{colors.accent-mark}"
  ring-waiting:
    backgroundColor: "{colors.warn}"
    textColor: "{colors.warn}"
  ring-ok:
    textColor: "{colors.ok}"
  ring-bad:
    textColor: "{colors.bad}"
  ring-now:
    textColor: "{colors.ink}"
    size: "14px"
  ring-mark:
    textColor: "{colors.ink}"
    size: "28px"
  node:
    backgroundColor: "{colors.bg}"
    textColor: "{colors.ink-3}"
    rounded: "{rounded.full}"
    size: "10px"
  tick:
    backgroundColor: "{colors.ink-3}"
    width: "6px"
    height: "1.5px"
  tick-recorded:
    width: "11px"
  mark-label:
    backgroundColor: "{colors.bg}"
    textColor: "{colors.ink}"
    typography: "{typography.meta}"
    rounded: "{rounded.md}"
    padding: "4px 8px"
  rewind-bar:
    backgroundColor: "{colors.bg}"
    textColor: "{colors.ink-2}"
    typography: "{typography.label}"
    rounded: "{rounded.xl}"
    padding: "7px 8px 7px 16px"
  attempts:
    textColor: "{colors.ink-3}"
    typography: "{typography.meta}"
  pip:
    textColor: "{colors.ink-3}"
    rounded: "{rounded.full}"
    size: "10px"
  pip-ok:
    textColor: "{colors.ok}"
  pip-bad:
    textColor: "{colors.bad}"
  pip-live:
    textColor: "{colors.accent-mark}"
  pip-waiting:
    textColor: "{colors.warn}"
  fork-row:
    textColor: "{colors.ink-2}"
    typography: "{typography.label}"
    rounded: "{rounded.md}"
    height: "34px"
    padding: "0 10px 0 6px"
  fork-row-current:
    textColor: "{colors.ink}"
  command-bar:
    backgroundColor: "{colors.bg}"
    textColor: "{colors.ink}"
    typography: "{typography.message}"
    rounded: "{rounded.card}"
    width: "580px"
  command-option:
    textColor: "{colors.ink-2}"
    typography: "{typography.body}"
    rounded: "{rounded.md}"
    height: "36px"
    padding: "0 12px"
  command-option-marked:
    backgroundColor: "{colors.surface}"
    textColor: "{colors.ink}"
---

# Design System: Singletree

## Overview

**Creative North Star: "The One Blue Light"**

Singletree's interface is a chat on a plain ground: white, or near-black in the dark theme, with ink for words and a short run of greys for everything quieter. One colour is not a state colour, a neon blue, and it behaves like the light on a machine. It fills the send button when there is something to send. It draws the ring that turns while the agent works, the caret at the end of a streaming answer, and the focus ring. When nothing is live and nothing is focused, the send button is the only blue on the screen.

Everything else is hierarchy by ink. Three inks and two hairlines do the work that colour and boxes do elsewhere. The user's message is a grey bubble on the right, the answer is plain text with no container, and the agent's work is one grey line that opens in place into steps, and a step into its command and output. Controls have no border and no fill until the pointer is on them. Depth is kept for the few things that float above the page: the composer, the approval card, popovers and dialogs.

A second layer lies beside the chat and is drawn almost entirely in the greys. The session is a 1 px line down the left of the conversation: a node for each message, a tick for each call, and at its end the ring, which is now. Because every session is an append-only log, the ring can be taken back to an earlier point of the line: what follows is dimmed, the files panel shows the files as they were, and a message sent from there continues in a new session. Of this layer only the ring, the part of the line that is running and the mark of an attempt that is running take the blue.

A session that went on in more than one way stays one conversation to the reader. Under a message that was tried again stands one quiet line that steps between its attempts, each a session of its own, and nothing else on the screen moves. All the forks are one press away as a small tree in the bar, and every action and session one key away in the command bar. None of the three is there before there is something for it to show or the person asks for it.

The system is dense and calm: a 14 px interface around 16 px reading text, controls 30 to 34 px high, and corners that get rounder as the thing gets bigger. Motion is short, 120 to 260 ms on one exponential ease-out, and marks a change of state. Only the live ring and the stream caret move continuously. The owner rejected an earlier build of this interface as cluttered and badly coloured, so no region of the layout is coloured and nothing is boxed that can stand as a line of text.

**Key Characteristics:**

- A plain ground in both themes, with no coloured regions.
- One neon blue, for send, live state, focus and selection.
- Amber where a person must act, red for failure, green for a verified check and added lines, each with a word or a shape beside it.
- Host Grotesk for what is read, JetBrains Mono for code, paths and commands.
- Borderless controls that fill on hover, and one shadow for what floats.
- Code in three greys and one heavier weight, with no hue.
- Detail on request: one line that unfolds in place.
- The session as a line in the gutter, with the ring at its end, and any earlier point one press away.
- Attempts at a message as one line under it, stepped between in place.

## Colors

Ink on a plain ground, a five-step run of greys, one neon blue, and three state colours that are darkened or lightened per theme to stay readable. Every themed colour is written once in the stylesheet as a light and dark pair; the keys ending in `-dark` in the frontmatter are the dark side of the same token. The system preference picks the theme and a saved choice overrides it.

### Primary

- **Neon Blue** (`accent`, #1fcbff): the fill of the send button, in both themes. Nothing else is filled with it. It is too light to draw a thin mark on white, so it never draws one there.
- **Neon Blue, lit** (`accent-hover`, #5cdaff): the send button under the pointer.
- **Ink on Blue** (`on-accent`, #0f1013): the arrow on the send button, in both themes.
- **Deep Sky** (`accent-mark`, #0090d0; dark #1fcbff): what the blue draws with: the live ring, the stream caret, the text caret, the focus ring, the mark of an attempt that is running, the mark of a new session once there is something to send, and, at half strength, the part of the line beside the block that is running. On white it is the darker blue so a 2 px mark holds 3:1; on near-black it is the neon itself.
- **Blue Wash** (`accent-soft`, #e2f7ff; dark #0a2532): the background of selected text.

### State

- **Asking Amber** (`warn`, #a85900; dark #f0b24a): a run that waits for the person: the filled ring, the words "needs your approval" on a step, the browser tab's icon.
- **Failure Red** (`bad`, #c62828; dark #ff6b62): a failed or denied step and the tick beside it (not while the view is rewound to before it), a failed check, an error notice's icon, the sign and count of removed lines, an invalid field's border.
- **Check Green** (`ok`, #1a7f37; dark #4cc26b): a verified check, a connected server's ring, the sign and count of added lines.
- **Added Tint** (`add-bg`, #e8f6ec; dark #0f2718) and **Removed Tint** (`del-bg`, #fdeceb; dark #2c1314): the full-width fill behind a changed line in a diff. The code on it stays in ink.

### Neutral

- **Ground** (`bg`, #ffffff; dark #0b0b0d): the page, the rail, the files panel. One ground for all three.
- **Surface** (`surface`, #f4f4f2; dark #141417): the user's bubble, code blocks, inline code, the fill of a hovered control and of the current row in the rail.
- **Surface 2** (`surface-2`, #ebebe7; dark #1b1b1f): a hovered control that already sits on Surface, the disabled send button, loading bars.
- **Hairline** (`line`, #e6e6e2; dark #24242a): lines that divide: the rail's edge, the files panel's edge, the line beside an open step list, table rows, the changes chip's border.
- **Hairline 2** (`line-2`, #d4d4ce; dark #34343c): lines that outline something raised or editable: the composer, the approval card, popovers, dialogs, the ghost button, key caps. Also the scrollbar thumb.
- **Field** (`field`, #8a8b91; dark #66666e): the outline of a text field and of the marked option in the command bar, which nothing else sets apart enough, 3.4:1 on white and 3.2:1 on the dark raised fill. The composer and the approval card keep Hairline 2 because their content says what they are, and the ghost button because its label does.
- **Ink** (`ink`, #0f1013; dark #f3f3f0): text that is read, headings, and the fill of the primary button and the stop button.
- **Ink 2** (`ink-2`, #464850; dark #bcbcc2): labels of controls at rest, secondary sentences, text in command output.
- **Ink 3** (`ink-3`, #6a6c74; dark #91919a): the quietest text that still has to be read: times, counts, hints, placeholders, group labels, icons at rest.

Three more names in the stylesheet are roles, not new colours. Raised is the fill of what floats: Ground in the light theme, Surface in the dark theme, where a lighter step carries the lift that the shadow cannot. Raised 2 is the fill of what sits on a raised thing: Surface in light, Surface 2 in dark. Hover is Surface on the page, and every container that is not on Ground sets its own: Raised 2 inside a floating thing, Surface 2 on a Surface block. The light greys lean a touch warm; the inks and the whole dark theme lean a touch cool.

### Named Rules

**The One Blue Rule.** Neon Blue fills the send button and nothing else. Deep Sky draws the live ring, the mark of a running attempt, the two carets, the focus ring and the running part of the line. Blue Wash is selected text. Links, the current row, tabs, switches, badges and confirm buttons are all ink and grey.

**The Word Beside It Rule.** A state colour never stands alone. Amber comes with a filled ring or the words that ask; red and green come with a sign, an icon or a word ("failed", "Verified by"). A tick on the line has no word of its own, so it is red only where its step stands beside it and says "failed", "not valid" or "denied". The marks of attempts differ in shape before they differ in colour, and each has its word in its name and its tooltip. A call the harness repaired has no colour anywhere: nobody has to act on it, and the note under its step says what was repaired.

**The Grey Code Rule.** Code is toned with the page's own greys: comments in Ink 3, strings and numbers in Ink 2, keywords in Ink at weight 600. The only hue in code is the tint and the sign of an added or removed line.

**The Surface 2 Limit.** In the light theme Ink 3 on Surface 2 is 4.4:1. Ink 3 text goes on Ground or Surface; on Surface 2 use Ink 2 or Ink.

**The System Colours Rule.** In Windows high contrast and what is like it, every token becomes one of the system's colours (`src/styles/forced-colors.css`): ground, words, and one highlight in the place of the blue. The browser takes fills and shadows out there, so what a fill alone marks elsewhere (the current session, a selected tab, the open file, the pressed Files button, the marked option, the chosen segment) is filled with the highlight, and what a fill alone sets apart (the bubble, code) gets an outline. The composer and the message editor get a ring for the focus. The shapes of the rings and of the attempts' marks carry the states, as they always do.

## Typography

**Display Font:** Host Grotesk (with ui-sans-serif, system-ui, sans-serif)
**Body Font:** Host Grotesk (with ui-sans-serif, system-ui, sans-serif)
**Label/Mono Font:** JetBrains Mono (with ui-monospace, SFMono-Regular, Menlo, monospace)

**Character:** One grotesque does everything that is read, from the heading of a new session to a 12 px group label, and one monospace sets everything that is typed or run. Both are variable fonts served from the app's own origin. Hierarchy comes from size, three weights and three inks.

### Hierarchy

- **Display** (600, 28px/34px, -0.02em; 24px/30px at 760 px and under): the one heading of the new-session screen. Nothing else is this large.
- **Title** (600, 15px/20px, -0.01em): the product name in the rail and the heading of a dialog.
- **Title, small** (600, 14px/20px): the session title in the top bar and the heading of the approval card.
- **Reading** (400, 16px/26px): the agent's answer. Headings inside an answer are 600 at 20 px and 18 px; strong text is 600. The column caps the line at 736 px.
- **Message** (400, 16px/24px): the user's bubble and every place a message is typed: the composer and the edit box.
- **Body** (400, 14px/20px): the interface: rail rows, menus, dialogs, the work line and its steps (steps at 22 px line height).
- **Button** (500, 14px/20px): primary and ghost buttons, the current row in the rail, field labels.
- **Label** (400, 13.5px/20px): chips, the Files button, tabs (500), the changes chip, the check line, notices, harness notes.
- **Meta** (400, 13px/18px): times, counts, hints, the run's facts, the line under a message.
- **Caption** (400, 12px/16px): group labels in the rail ("Today"), panel titles, the language of a code block.
- **Code** (JetBrains Mono 400, 13px/20px): code blocks, a command in the approval card, paths in the files list, inline code at 0.875 em.
- **Code, small** (JetBrains Mono 400, 12.5px/20px): diff and file lines, command output, the path on the changes chip.
- **Key** (JetBrains Mono 500, 11px/16px): key caps.

### Named Rules

**The Two Faces Rule.** Host Grotesk sets what a person reads. JetBrains Mono sets what a machine reads: code, paths, commands, output, key caps. A sentence about a file is sans with the path in mono inside it.

**The Three Weights Rule.** 400, 500 and 600 only. 500 marks a control or the current item, 600 marks a heading or a keyword. No uppercase and no positive letter-spacing anywhere; negative tracking only on 600-weight headings of 15 px and up.

**The Steady Figures Rule.** Anything that counts or ticks is set in tabular figures: times, durations, token counts, line counts, step numbers. Ligatures are off in the monospace.

## Layout

A three-part shell on one ground: the rail (264 px), the main pane, and the files panel (460 px) when it is open. The rail and the files panel sit behind a single hairline, with no fill of their own. The shell is a grid whose columns animate over 260 ms when either side opens or closes.

The main pane is a 52 px bar, the conversation, and a dock under it. The bar has no bottom line; the conversation fades out under it over 16 px. The conversation is one column, never wider than 736 px, that stands in the middle of the pane while there is room to spare. In a pane that it fills it keeps 72 px free on the left and 28 px on the right, so that the line stands 44 px from the rail's hairline and the two do not read as one double rule. The dock (approval card over composer, 10 px apart) has the same width and the same left edge, and reaches 28 px up over the end of the conversation, where the ground fades in. The gutter, the 44 px on the column's left, holds the line, 28 px from the column's edge, and nothing else: no mark on it comes nearer to the text than 10 px.

Rhythm inside the column: 36 px before a user message, 16 px before the agent's block, 4 px between two user messages in a row, 12 to 14 px between the parts of one answer. The user's bubble is at most 78% of the column and sits on the right; the agent's block starts at the column's left edge. Controls in a row sit 2 px apart, buttons 8 px apart, an icon and its label 6 to 10 px apart.

On a new session the heading and the composer sit together in the middle of the pane, with one line of hint under them. Above the heading the product's mark is drawn at scale: a hairline across the whole pane with a 28 px ring on it at the column's left edge.

Responsive behaviour is two widths and one input test:

- **760 px and under:** there is no line, and the ring stays in the status line; the way to a point is "Rewind to here" among the actions of a message and of an opened step. The rail becomes a drawer over a scrim, the files panel becomes a full-screen sheet with a back arrow, the column and the dock are the pane less 16 px a side, the bubble may take 88%, tabs and file rows grow to 36 and 40 px, and the Forks and Files buttons show their icon and count only, the tree of forks is a sheet at the foot of the screen over a scrim, and the switcher shares one line with the message's actions.
- **1099 px and under, with the files panel open:** the rail becomes a drawer so the conversation keeps its width. At any width the files panel comes along with a view that is rewound only if it leaves the conversation a pane of 540 px.
- **No hover:** the actions under a message and the menu button of a rail row are always visible. With hover they appear on hover and on keyboard focus.

The interface holds down to a 390 px viewport.

## Elevation & Depth

The page is flat. Regions are divided by a hairline or by nothing, and blocks inside the conversation (the bubble, code, command output) are a step of grey with no border and no shadow. One shadow exists, and it belongs to what floats above the page: the composer, the approval card, a notice, a popover, a dialog, the command bar, the jump-to-latest button, and the rail when it is open as a drawer. Each of these also has a 1 px Hairline 2 outline and the raised fill. In the dark theme the shadow is nearly invisible, so the raised fill is one step lighter than the ground and that step is the lift.

Dialogs and the drawer dim the page with a scrim. Stacking from the top: skip link, drawer, scrim, files sheet, popover.

### Shadow Vocabulary

- **Float** (`box-shadow: 0 1px 2px rgb(15 16 19 / 0.04), 0 12px 32px -12px rgb(15 16 19 / 0.14)`; dark `0 1px 2px rgb(0 0 0 / 0.4), 0 12px 32px -12px rgb(0 0 0 / 0.7)`): everything listed above. A contact line plus one soft, tight drop.
- **Thumb** (`box-shadow: 0 1px 2px rgb(15 16 19 / 0.12)`; dark `rgb(0 0 0 / 0.5)`): the chosen segment of a segmented control. The switch's knob has a contact shadow of its own (`0 1px 2px rgb(0 0 0 / 0.2)`).

### Named Rules

**The Floats Only Rule.** A shadow means the thing is above the page and will go away or move. Nothing that scrolls with the conversation has one.

## Shapes

Corners get rounder as the thing gets bigger, on one ladder: key caps, inline code and loading bars at 5 px; the work line and step rows at 6 px; rows, chips, icon buttons, tabs, menu items, buttons and text fields at 8 px; command output, the changes chip and the segmented track at 10 px; code blocks, notices, popovers and the bar of a rewound view at 12 px; the approval card, dialogs and the command bar at 16 px; the bubble at 20 px; the composer at 22 px. The send button, the jump button, the ring and the knob of a switch are circles.

Borders are 1 px. Controls at rest have none: an icon button, a chip, a rail row and a tab are text or an icon until hovered, then a grey fill. An outline in Hairline 2 marks what is raised, and one in Field a text field or the marked option in the command bar. Two left-hand lines belong to the system: a 1 px Hairline beside an open step list, and a 2 px Hairline 2 beside a quotation in an answer. Gradients appear only as the ground fading in, above and below the conversation.

Icons are the interface's own set, drawn on a 16 px grid with one round 1.2 px stroke in the current colour, used at 14, 16, 18 and 20 px. The send arrow, the check and the product mark are a step heavier (1.45 px). Only the stop square and the three dots are filled. The product mark is a ring on a line; the status ring repeats it, and the line beside the conversation is the same mark turned upright. The browser tab's icon is the mark alone, drawn by one function: in ink at rest, in Deep Sky while the open session works, and in amber with the ring filled while it waits. Its colour follows the browser's own theme.

## Components

Quiet at rest and exact when touched: a control is text or an icon until the pointer or the keyboard reaches it.

### Buttons

- **Shape:** softly squared (8px), 32px high, 12px side padding, weight 500.
- **Primary:** Ink fill with Ground text; Ink 2 on hover. It is the confirm of a card, a panel or a dialog (Allow, Send, and Delete too: a destructive confirm is still ink). It is never blue.
- **Ghost:** no fill, a Hairline 2 outline; the hover fill on hover. The second choice beside a primary (Deny, Cancel, Retry).
- **Text:** Ink 2 at weight 400 with no outline; Ink on hover. For the lesser third choice in a row.
- **Key hints:** a button may carry its key cap after the label; inside a primary button the cap is drawn in translucent Ground.
- **Disabled:** 50% opacity.
- **Focus:** a 2px Deep Sky ring, 2px off the edge, on every focusable thing. Inside scrolling regions, rows and fields it is drawn inset so it is not clipped.

### Send and stop

- **Send:** a 34px Neon Blue circle with an ink arrow, at the right end of the composer. Lighter blue on hover, scales to 0.94 while pressed. With nothing to send it is Surface 2 with an Ink 3 arrow.
- **Stop:** while a run is active the same circle is Ink with a filled square. The blue returns only when there is a message to send.

### Icon buttons and chips

- **Icon button:** 32px square (30px in the composer, 28px inside a message, a code block or a rail row), 8px corners, Ink 3 icon. Hover, pressed and expanded states share one look: the hover fill and Ink.
- **Chip:** 30px high, 13.5px, Ink 2, no outline. It names a setting of the session (permission mode, model) and opens a popover. A 6px ink dot on the settings button marks a value that differs from the server's default.

### Composer

- **Style:** raised fill, Hairline 2 outline, 22px corners, the Float shadow. The outline darkens to Ink 3 while the caret is inside; the composer shows no focus ring of its own.
- **Inside:** a borderless 16px/24px text area over one row: a plus that opens the completion checks, chips for the session's settings, a character count that turns red past the limit, then send.
- **Panels:** every popover it opens hangs on the composer's box, not on the chip.

### Conversation

- **User message:** a Surface bubble, 20px corners, 10px by 16px padding, 16px/24px, right-aligned. A message that is still sending, queued or failed is set in Ink 2 with a 13px line under it. Editing swaps the bubble for a raised, outlined box of the same radius.
- **Work line (signature):** one 14px Ink 3 line with a chevron, saying what the agent did or is doing and for how long. It opens in place: the chevron turns, the list unfolds over 260 ms, and its rows settle in 30 ms apart. Each step is one row in Ink 2 with its time on the right; a step opens to the model's thought in Ink 3 and its command, output or diff in a Surface block of 12.5px mono. Failed and waiting steps carry a red or amber word. A row too long for the line is cut in its words, never in that one. The run's facts close the list in 13px Ink 3.
- **Delegation:** a sub-agent's work is one step of the work, "Delegated" and the first line of its task. It opens to the task, the same list of steps for what the sub-agent did, indented by the list's own hairline, and its answer. The nested steps have no tick on the line and offer only their files: the delegation as a whole is the point to fork or rewind from. While it runs the status line says "Sub-agent:" before what the sub-agent does, and a call of its that waits says so on the delegation too.
- **Status line:** while a run is active, a large ring and one Ink 2 line take the work line's place.
- **Answer:** plain 16px/26px text on the ground. Links are ink with a 1px grey underline. Inline code is a Surface chip; a code block is a Surface block with 12px corners, its language in 12px Ink 3 and a copy button. While streaming, a Deep Sky caret blinks at the end.
- **After the answer:** for an answer that may fall short, one 13px Ink 3 line that says why. One that the stall guard asked for: "The agent was repeating itself and was asked for its final answer, so some of the work may not be done.", or, when the log records it as cut off, "The answer was cut off. The agent was repeating itself and had been asked for its final answer." Any other that the output limit cut off: "The answer was cut off at the output limit." Then a 34px outlined chip that counts changed files, with the path in mono and the added and removed counts in green and red; then a check line with a green check or a red sign and the command in mono.
- **Actions:** copy, edit and "Rewind to here" on a message, and copy, "Try again" and "Fork from here" on an answer, are 28px icon buttons that appear on hover or focus. The newest answer keeps its own in view, also when its run failed, stalled or was stopped. An opened step that has its files recorded ends in three 13px links: "Files at this step", "Fork from this step" and "Rewind to here".

### Ring

The presence mark. Small (8px, 2px stroke) in the rail and beside the server address; large (14px) on a line of the conversation. Idle is an Ink 3 ring. Live is Deep Sky: the small ring breathes, the large one is an arc that turns on a track of the same blue at 45%. Waiting is amber and filled, a ring around a dot when large, so it differs by shape as well as colour. Green and red rings close a run. With reduced motion the arc stays an arc and stands still. While a run waits for a slot of the model server, or for a server that is away, the large ring is idle, because nothing is working yet, and the words beside it say what is waited for.

Where the line is drawn the ring sits on it. At rest it is an Ink ring at the end of the line, in the room under the last block. While a block is at work it is the ring of that block's status line, moved into the gutter; with the work unfolded it stands under the last step, and beside an answer that has no status line it is level with the line being written. In a rewound view it is an Ink ring at the point, and it travels there over 260 ms from where it was.

### The line (signature)

Drawn on screens wider than 760 px, in the gutter left of the column.

- **Line:** 1 px, Hairline 2, from the first message's node to the ring. Each block draws its own part, so the line scrolls with the conversation and costs nothing off screen.
- **Node:** a 10 px hollow ring in Ink 3 on the ground, level with the first line of a message. It is a 24 px button named "Rewind to before this message" with the message's first words, which its label shows; it grows by a third and turns Ink under the pointer. A message that was sent into a run has a node that is not a button.
- **Tick:** one per call the log has closed, stacked 6 px apart beside the block, level with its first line and on down from there (4 px apart from the 21st call on). 6 px long and 1.5 px thick in Ink 3; 11 px where the workspace was recorded after the call. Under the pointer, with the focus, and at the point a view is rewound to, a tick is 18 px long. Only a recorded tick is a button, named "Rewind to step 3: edited parser.py", with "(failed)" or "(the harness repaired the call)" after it where that is so. When the work line is unfolded the stack steps aside and each tick stands level with its own step, on a target of 24 by 26 px, and is red where the row says that the call did not go through. In a stack every tick is the same grey, and Deep Sky while the block is at work.
- **Label:** what a mark stands for, drawn as soon as the pointer or the keyboard is on it: "Step 3: edited parser.py", or the first words of the message, in 13 px Ink, and "Rewind to here" in Ink 3 where a press does that. Words too long for the room are cut before what stands in brackets after them, "(failed)", never in it. It is a small popover (8 px corners, 4 px by 8 px padding). It stands on the left of the line, level with its mark, where the pane has 160 px there, and otherwise above the message or the stack that its mark is in; it is never over the text the mark stands for, and never past the pane's edge. It goes with a press or Escape, and stays while the pointer is on it.
- **Keyboard:** the ticks of a stack are one stop of the Tab key, and the arrow keys, Home and End go along them and on past the point of a rewound view. The ticks of an unfolded list are one stop too: each step is a stop of its own already, and its tick would double them.
- **Running:** the line from the node of the message that started the run down to the ring is Deep Sky at half strength, and the block's four newest ticks stand on it just above the ring. With the work unfolded the line runs on beside the steps. While nothing works on the run, because its model call waits for a slot, the model server is away or it is stopping, that part is grey like the rest and its ring is Ink.

### Tools and notes

What a session can be given besides its files and shell is off until it asks for it. What a server does not offer is not drawn.

- **Switches:** a "Tools" group at the top of a new session's settings: web, memory and sub-agents, each with its one line.
- **Servers:** under the switches, where the operator configured MCP servers: one line that says what they are, "Tools from services the operator connected. They run outside the sandbox.", and a checkbox in ink for each, with its name and how many tools it adds. One with none reads "Unavailable now" and cannot be chosen.
- **Chip:** a session that has any of these names them in a chip beside its model, which opens to the same lines. A session with none has no chip.
- **Without a server:** a run that had no tools of a server the session asked for says why in one 13.5px Ink 3 line above its work: that it could not be reached, that its tools changed after the operator approved them, or that it is no longer set up. The log records it only when that changes, so the line stands at the run where it did.
- **Shown notes:** a session that was shown the notes of earlier sessions has one line at the start of its thread, in the manner of the work line, that opens to them.
- **Steps:** worded like the built-in tools, by what was searched for, which page was read and what was saved or forgotten, a sub-agent's among them. A server's tool is "Called `search` on docs" and opens to its arguments and answer. A note's id is never what a step is named by. A page and search results open in the block a command's output uses, with its lines broken to fit. An address is text; the address of a page that was read is also a link, for http and https only, to a new tab. A step that changed something outside the workspace, a note or a server's, offers no files and no fork.
- **Memory page:** a row in the rail and an entry in the command bar, there while the server keeps notes or still has some. One column where the conversation's stands: a line of what notes are, the field and "Add", then the notes between hairlines, each with who wrote it, when and from which session in 13px Ink 3, and a trash button that deletes at once. "Delete all" asks first. Both say that copies stay in the logs of old sessions.

### Attempts

An attempt is a way the conversation went on from one point: the session's own, and every fork that was made right before the same message, by "Try again", by an edited message or from a rewound view. Each is a session, so nothing is ever replaced.

- **Switcher:** under the bubble and right-aligned like it, 6px below, one 13px Ink 3 line: a step back, a mark for each attempt, "Attempt 2 of 3", a step forward. It is drawn only under a message that has more than one attempt. At the first and the last attempt the step that leads nowhere is at 50% opacity and keeps the focus. Under a finger each step takes 44 by 44px, on a line that is as high as before.
- **Marks:** 10px, 8px apart, one shape for each way a message can be answered, so that none depends on its colour: a Check Green disc with a tick (verified), a bare Failure Red cross (check failed), a closed Failure Red ring (failed, stalled, out of budget), an Ink 3 disc (completed without a check), an Ink 3 square (stopped), a Deep Sky arc that stands still (running), three Ink 3 dots (queued), an Asking Amber ring around a dot (waiting for you), an Ink 3 ring of six dashes with butt ends (no run yet) and an Ink 3 bar (ended, where nothing says how). The attempt that is open has a 1.5px Ink ring around its mark. The words are in each mark's tooltip and name: "Attempt 1: check failed". Past eight attempts, and past six on a phone, there are no marks, only the words and the two steps.
- **What a mark says** is how that attempt answered this message. It stays when the session goes on to other messages, whatever becomes of them.
- **Stepping:** opens the other session with the message exactly where it was, the pressed control under the pointer and the focus on it. What is on screen stays until the log of the other session is here, so nothing goes blank; after 400 ms the words say what is on its way, "Opening 2 of 3", in the room of the ones they stand for, so that the steps do not move. Under an attempt that is too short to be scrolled that far, room is left. It does not animate: the answer is another one, and the rest has not changed.
- **The mark "Forked from … at this point"** is not drawn above a message with a switcher, which says the same and leads to the same place. A fork from the middle of a run keeps it: the session it left has no message there to step back to, so the two are not attempts at one message, and the tree has them both.
- The line beside the conversation has no sign of attempts. A small line leaving the node was tried and taken out: it said beside the message what the switcher says under it, and the gutter holds the line alone.

### Rewind

Pressing a node or a recorded tick rewinds the view, and so does "Rewind to here" on a message or in an opened step. The words are not offered, there or on a mark's label, for the point the view is at already. Nothing in the session changes.

- **In the conversation:** a row marks the point: the ring, and beside it in 13px Ink 3 "You are here. What follows has not happened at this point." Everything after it is dimmed by its colours, not by an opacity, so that it can still be read: all its text is Ink 3, at 4.5:1 or more in both themes, a failure and a passed check as well; its fills, hairlines and diff tints are three fifths of what they were; its icons, rings and ticks, which are Ink 3 already, are at 75% and keep 3:1. It fades there and back over 260 ms, all of it in step. Its part of the line is dashed; a node there is dashed too. Whatever the pointer or the keyboard is on comes back to full strength. A point inside a block puts the row under the block's work line, with the ticks done by then above it and the others below; when the work is unfolded the row stands among the steps, right after the one the view is rewound to. The work line then sums up only what had happened by the point, without a time, and what the run is doing now stands after the row with the rest. The jump button is not drawn: the bar is the way back to the end.
- **Bar:** a raised, outlined strip with 12px corners in the dock above the composer, which rises in like the approval card: "Rewound to" and where in plain words, then a step back, a step forward, Replay (a pause sign while it plays) and a ghost button "Back to now" with its Esc cap. A bar less than 516 px wide has no Esc cap, and in a narrow pane the controls go under the words.
- **Composer:** two lines high, with the placeholder "Continue from here in a new session. This one stays as it is."; the send circle carries the fork icon.
- **Files panel:** opens at the point where the conversation keeps 540 px, and follows it, with its own line of where that is and a "Back to now" that does what the bar's does; it closes again on the way back to now unless the user has closed or opened it since. The count on the Files button is the one of the point too. The focus stays on the line.
- **Replay** shows each later point for 1.2 s until it arrives at now. That pace is for reading and is kept under reduced motion.

### Approval card

- **Corner Style:** 16px.
- **Background:** raised fill, Hairline 2 outline, the Float shadow; it rises 6px into place over 260 ms.
- **Internal Padding:** 14px 14px 12px 16px.
- **Content:** a 14px/600 question, one 13.5px Ink 2 sentence, the command or the change in a mono block on Raised 2, then a row with a text button on the left and Deny (ghost, Esc) and Allow (primary, Enter) on the right.
- It has no amber of its own. The amber is on the ring of the line above it and in the rail.

### Inputs / Fields

- **Style:** 34px high, Ground fill, Field outline, 8px corners, 10px side padding. Mono at 13px for commands and keys.
- **Hover / Focus:** the outline darkens to Ink 3 on hover; focus draws the Deep Sky ring tight on the edge.
- **Error:** a Failure Red outline once the person has entered an invalid value.
- **Limit reached:** a control that would go past a limit of the server is at 50% opacity but keeps the focus, with a 13px Ink 3 line under it that names the limit.
- **Label and hint:** a 14px/500 label above, a 13px Ink 3 hint below, 6px apart.
- **Switch:** an 18px track in Ink 3 that turns Ink when on, with a raised knob. **Segmented choice:** a Raised 2 track with the chosen segment raised, weight 500.

### Navigation

- **Rail:** 264px, the page's ground, a hairline on its right, 10px padding. The mark and name at the top, then New session and Search as rows (Search opens the command bar, which is the one way to find a session), then the sessions, each with its forks as one row, by day under 12px Ink 3 labels, then the server's address with its ring and the settings button.
- **Rows:** 34px high, 8px corners, Ink 2. Hover and the current session take a Surface fill and Ink; the current one is also weight 500. A session that is live or waiting shows a small ring at the right, and the row's menu button comes in beside it on hover. A session and all its forks are one row, however often a message was tried again: forks begin with the title of the session they came from, and a row for each could not be told apart. The row stands where the newest of them does, under the day that any of them was last active. It names the open session if that is one of them, and is then the current row; otherwise the one that was open last, or the one that was active last if none has been open since the page was loaded. A press opens the session it names. Its ring is for all of them, and one that waits for the person comes before one that is at work. Nothing in the row counts the forks: the bar does, for the open session, and the tree and the switcher lead to the others.
- **Top bar:** the session title (click to rename), the Forks button with their count when there are any, the Files button with its count of changes, and a menu. No line under it.
- **Mobile:** the rail is a drawer up to 300px wide, opened by a menu button at the left of the bar.

### Signing in

For a server with an identity provider.

- **Sign-in screen:** no shell. The mark at 48px, the name at the Display size, one primary button "Sign in with <provider>" across a 320px column, 40px high, and under it a text link "Use an API key", all centred. What became of the last sign-in stands above the button as one 15px Ink 2 sentence.
- **Account:** where the foot of the rail names the server, a signed-in person's name stands after their initial on a 24px Surface 2 disc. It opens a menu with the name and address, "Connection" and "Sign out". While the connection is in trouble the row says that instead, with the ring.

### Popovers, menus and dialogs

- **Popover:** raised fill, Hairline 2 outline, 12px corners, 6px padding, the Float shadow, 8px from the control that opens it. It scales in from 0.97 at the corner nearest that control over 180 ms and fades out over 120 ms.
- **Menu item:** at least 34px high, 8px corners, an Ink 3 icon and Ink text, with an optional 13px Ink 3 line of explanation. The chosen item of a set carries an ink check.
- **Dialog:** 440px wide, 16px corners, the Float shadow over a scrim; a 15px/600 heading with a close button, a 20px-padded body, buttons right-aligned. Deleting takes the whole row: the session, its forks and what it was forked from. With more than one the dialog counts them in its heading and on its button, "Delete all 5 sessions?" and "Delete 5 sessions", says that the first session is among them, and adds that the open one is a fork where it is.
- **Forks:** a popover 460px wide that the Forks button opens, with one 34px row for each session of the family. A row is named by the first words said in the session, on 1px Hairline 2 lines that come from the session it left, and ends in a 13px Ink 3 word for how those words were answered: "verified", or "attempt 2, verified" where the switcher counts attempts at them. A session that is at work, queued or waiting for the person says that instead, because that is where they may have to act. The mark on the line says the same. All words start at one edge; each generation of forks is 16px further in, up to the sixth. The open session is in Ink at weight 500 with the ring around its mark. A fork in which nothing was said has "No message yet", or its title once it has one of its own. An attempt that was tried again stands beside the first one and not under it, because both left the conversation at the same point. It is a tree to the keyboard: up and down through the rows, left to the session a fork came from, right to the first of its forks, Enter to open. Under 760 px it is a sheet with 16px corners at the foot of the screen, named "Forks" by a 12px Ink 3 title, which stays in place as the rows scroll, with 44px rows, over a scrim that takes the press which closes it. A tree that is longer than the panel is cut in the middle of a row, so that it shows that more follows.
- **Command bar:** 580px wide, 14% of the window from its top, 16px corners, over a scrim. A borderless 16px field over a hairline, which has the focus for as long as the bar is open and so shows no ring, then groups under 12px Ink 3 labels, and a last line that names the three keys. An option is 36px high, and 44px at 760 px and under: an 18px Ink 3 icon (for a session its small ring), its words, and its key caps where it has a shortcut; a session, which stands for its forks too as in the rail, has how long ago one of them was last active. The marked option has the hover fill, a 1px outline in Field, which is what shows where Enter acts, and Ink for its words and its icon. With Ctrl-K or Cmd-K it starts with the actions of the open session and then the general ones, and lists sessions once something is typed; without an open session the five latest are there too. From Search and its key it starts with the latest sessions, without the open one. What is marked as the bar opens never starts or stops a run; what is typed may mark anything. It arrives over 180 ms and fades out over 120 ms.
- **Notice:** a raised, outlined 12px-cornered strip in the dock with a red alert icon, one or two sentences and small buttons.

### When something is wrong

- **The server does not answer:** a request that has no answer after 30 s is given up on. The place that asked says so and has "Try again": the notice over the composer, the sidebar, the message that was not sent, the files panel. The words say what happened and not whose fault it is: "The server did not answer within 30 seconds. It may be busy, or the network slow." The stream of an open session goes on trying by itself, with one quiet line in the dock.
- **An address that names nothing:** the new-session screen without its composer: the ring on its hairline, a Display heading, one sentence at 15px in Ink 2, and the primary button "New session". The sidebar stays, so a session is one press away.
- **A page that stopped:** the same screen without the sidebar, because nothing of the page can be relied on. "Reload" is the primary button; "New session" stands beside it when a session was open, since that session may be what cannot be drawn. The error itself is under "What failed", closed.
- **A failure that leaves the page standing:** one notice, "Something in this page failed. If it does not respond, reload it." A second failure adds nothing to it. No failure is sent anywhere.

### Files panel

- **Head:** 52px, two tabs (Changes with its count, All files) and a close button. Tabs are 30px high text; the selected one has a Surface fill.
- **File rows:** 32px, mono 13px, Ink 2, with added and removed counts in green and red at the right. Folders have a chevron that turns.
- **Lines:** mono 12.5px on a 20px line, line numbers in 12px Ink 3 that stay put while a long line scrolls, a sign column, and the Added or Removed tint across the full width.

## Do's and Don'ts

### Do:

- **Do** keep Neon Blue (#1fcbff) to the send button, and draw live state, carets and focus with Deep Sky (#0090d0 on white, #1fcbff on near-black).
- **Do** make a confirm button Ink on Ground, 32px high with 8px corners, and put the ghost button beside it.
- **Do** leave a control bare at rest and give it the hover fill of its container: Surface on the page, Raised 2 inside anything that floats, Surface 2 on a Surface block.
- **Do** set code, paths, commands and key caps in JetBrains Mono and everything else in Host Grotesk, in weights 400, 500 and 600.
- **Do** put a word, a sign or a shape beside every state colour.
- **Do** give the Float shadow, a Hairline 2 outline and the raised fill to anything that sits above the page, and to nothing else.
- **Do** pick a radius from the ladder by the size of the thing: 8px for a row or a chip, 10 to 12px for a block in the column, 16px for a card, 20px for a bubble.
- **Do** use tabular figures for anything that counts or ticks.
- **Do** keep state changes between 120 and 260 ms on `cubic-bezier(0.16, 1, 0.3, 1)`, and turn every animation and transition off under reduced motion.
- **Do** keep the line, its nodes and its ticks in the greys, and let only the ring and the running part of the line take the blue.

### Don't:

- **Don't** use blue for a link, the current row, a selected tab, a switch, a badge or a confirm button.
- **Don't** colour a region of the layout. The rail, the bar and the files panel are the page's own ground behind a hairline.
- **Don't** put a border and a shadow on something that scrolls with the conversation, and don't box a tool call that can be a line.
- **Don't** give code a hue. Tones are three greys and weight 600; only added and removed lines are tinted.
- **Don't** set Ink 3 text on Surface 2 in the light theme.
- **Don't** write a label in uppercase or with positive letter-spacing, and don't add a third typeface.
- **Don't** animate anything continuously except the live ring and the stream caret.
- **Don't** signal a state with colour alone.
- **Don't** put anything else in the gutter, and don't let a mark on the line reach the text.

## The admin page

`/admin` is a second surface in the same world: the ground, the inks, the type ladder, the radii,
the motion, both themes and the high contrast rules are the ones above, and the one blue still
means live and focus. It is a document that scrolls, not a shell. What it adds:

- **Bar:** 52px and sticky: the mark, "Singletree" and "Admin" in Ink 3, then the signed-in address,
  the age of the numbers and a ghost "Sign out". On a phone the address and the age take a line of
  their own. What scrolls under it fades out over 16px.
- **Column:** up to 1120px with 32px at each side, 16px at 760px and under.
- **Headline numbers:** no cards. Eight numbers, four to a row and two on a phone, each under a
  Hairline: a 13px Ink 3 label, the number at the Display size in tabular figures, and one 13px
  Ink 3 line under it. A small live ring stands before "Active now" while somebody is.
- **Charts:** a column for each day, drawn in SVG by `DayChart.tsx`, from zero, in at most four
  round steps, on a Hairline grid. Columns are 24px wide at most, rounded 4px at the top, the pieces
  of a stack 1px apart. Colour carries little: one series is the grey of `--field`, written tokens
  Ink 2; of the ways a run ends, completed and cancelled are grey, stalled and out of budget amber,
  failed red, and cancelled and out of budget are hatched, so that no two differ by colour alone.
  The amber (#c98500) and the red (#b3261e, dark #d03b3b) are steps picked for columns, which stay
  apart to colour-blind eyes; text keeps Asking Amber and Failure Red. A legend names each kind
  with its total and switches it off and on, which scales the axis to what is left. A day is read
  in a raised tooltip under the pointer, or with the arrow keys from an unseen range input the size
  of the plot. Each chart has a table for a screen reader, and says what there is not when there is
  nothing.
- **Tables:** 13.5px rows between hairlines, a 12px Ink 3 head. A head that sorts is a text button;
  the sorted one is Ink at weight 500 with an arrow. A row opens its user: it takes a Surface fill
  under the pointer and under the focus, and its name is a button, "Open" and the name. A table that
  is too wide scrolls in its own frame. On a phone the users are a list, and their order is chosen
  from the platform's menu.
- **User panel:** a modal dialog at the right edge, 460px, over the scrim; a sheet at the foot of a
  phone. Facts, today against the daily limits (a 4px meter in Ink 3, amber near the limit and red
  at it, with the words), the 30 days as a small chart, and the keys.
- **Before a sign-in:** the mark at scale on its hairline, as on a new session, a Display heading, a
  sentence, and the command that makes a link in a Surface block.
- **Live:** numbers change in place and nothing flashes. A reading that fails leaves the numbers and
  says in one line that they are old.
