---
version: 1
slug: "src-admin-admin-tsx"
primary_target: "src/admin/Admin.tsx"
related_targets: []
---

# Surface brief: the admin page

Scope: /admin, the screens before a sign-in, the dashboard and one user's panel. Visitor mode:
Operate.

Audience and job: whoever runs a Singletree server, at one of the addresses its configuration
names. The questions: how many use it, who is active now, today, this week and this month, what
happens over time, is anything failing, who is this user. Content: counts and times, and names and
emails; never message text. Constraints: the chat's stack and design system, no charting library,
light and dark, 390 px and up.

How the direction was chosen: an extension of the chat's world, shaped from a precise written
brief (the category's familiar operations dashboard, as minimal as the chat, details one press
away), so no roll ran.

## Direction contract

THESIS: A plain operations dashboard that reads from the top: the numbers that were asked for by
name, what happened over time, what runs now, the users, the server. Refused: a grid of shadowed
stat cards with coloured accents and one oversized hero number.

OWN-WORLD: The chat's. Ink and greys on a plain ground, hairlines where others use boxes, Host
Grotesk, tabular figures, the one blue for what is live; amber and red only for what stalled or
failed, with hatching beside the colour.

STORY: The admin opens the link, sees how many people there are and how many are active, sees
whether runs are failing, and finds any user by name or email, one press from their detail.

FIRST VIEWPORT: At 1440 x 900: a 52 px bar with the mark, "Admin", the address and Sign out; eight
numbers in two rows of four under hairlines; a line on what active means; "Over time" with its
range and the first two charts.

FORM: The category standard. seed: none (pinned): the written brief asks for a conventional
operations dashboard, strongly minimal.

FINISH: unreviewed and undocumented is unfinished; this build ends with the finish review, the verdict, DESIGN.md, and every shipping raster carrying its provenance
