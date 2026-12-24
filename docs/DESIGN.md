---
name: Voice Studio
description: On-device AI voice studio for creators. Quiet like a vocal booth; the one lit thing is the tally lamp.
colors:
  ground: "#f4f4f1"
  surface: "#ffffff"
  side: "#e8e9e4"
  sunken: "#ecede8"
  ink: "#1b1c19"
  ink-2: "#53574f"
  ink-3: "#62665e"
  line: "#dcded7"
  control: "#8a8e85"
  tally: "#e9a23b"
  on-tally: "#1b1c19"
  tally-ink: "#8a5300"
  tally-tint: "#fbefd9"
  danger: "#b3261e"
  on-danger: "#ffffff"
  danger-tint: "#fbe9e7"
  ok: "#2f6b3b"
  wave: "#b9bcb3"
  spk-1: "#3f6ea5"
  spk-2: "#2e7d6b"
  spk-3: "#8a55a8"
  spk-4: "#5f7d2a"
  spk-5: "#a8507a"
  spk-6: "#55697a"
  toast: "#1b1c19"
  on-toast: "#f4f4f1"
  ground-dark: "#171816"
  surface-dark: "#1f201d"
  side-dark: "#111210"
  sunken-dark: "#2a2c28"
  ink-dark: "#ecede8"
  ink-2-dark: "#a8aca3"
  ink-3-dark: "#959990"
  line-dark: "#30322e"
  control-dark: "#74786e"
  tally-dark: "#f0b44c"
  on-tally-dark: "#1a1405"
  tally-ink-dark: "#f0b44c"
  tally-tint-dark: "#3a2c12"
  danger-dark: "#ff8f84"
  on-danger-dark: "#1a0705"
  danger-tint-dark: "#3a1d1a"
  ok-dark: "#8fd19e"
  wave-dark: "#4c4f48"
  spk-1-dark: "#8db5e6"
  spk-2-dark: "#7fcab6"
  spk-3-dark: "#c9a5e3"
  spk-4-dark: "#b3cf7c"
  spk-5-dark: "#e8a3c3"
  spk-6-dark: "#a9bac8"
  toast-dark: "#2e302b"
  on-toast-dark: "#ecede8"
typography:
  title:
    fontFamily: "-apple-system, BlinkMacSystemFont, SF Pro Text, Helvetica Neue, sans-serif"
    fontSize: "28px"
    fontWeight: 650
    lineHeight: 1.15
    letterSpacing: "-0.02em"
  dialog-title:
    fontFamily: "-apple-system, BlinkMacSystemFont, SF Pro Text, Helvetica Neue, sans-serif"
    fontSize: "22px"
    fontWeight: 650
    lineHeight: 1.2
    letterSpacing: "-0.015em"
  card-title:
    fontFamily: "-apple-system, BlinkMacSystemFont, SF Pro Text, Helvetica Neue, sans-serif"
    fontSize: "18px"
    fontWeight: 600
    lineHeight: 1.3
    letterSpacing: "-0.01em"
  body:
    fontFamily: "-apple-system, BlinkMacSystemFont, SF Pro Text, Helvetica Neue, sans-serif"
    fontSize: "15px"
    fontWeight: 400
    lineHeight: 1.5
  label:
    fontFamily: "-apple-system, BlinkMacSystemFont, SF Pro Text, Helvetica Neue, sans-serif"
    fontSize: "13px"
    fontWeight: 600
    lineHeight: 1.5
  small:
    fontFamily: "-apple-system, BlinkMacSystemFont, SF Pro Text, Helvetica Neue, sans-serif"
    fontSize: "13px"
    fontWeight: 400
    lineHeight: 1.5
  caption:
    fontFamily: "-apple-system, BlinkMacSystemFont, SF Pro Text, Helvetica Neue, sans-serif"
    fontSize: "12px"
    fontWeight: 400
    lineHeight: 1.5
rounded:
  sm: "6px"
  md: "10px"
  lg: "14px"
  pill: "999px"
spacing:
  s1: "4px"
  s2: "8px"
  s3: "12px"
  s4: "16px"
  s5: "24px"
  s6: "32px"
  s7: "48px"
components:
  button-primary:
    backgroundColor: "{colors.tally}"
    textColor: "{colors.on-tally}"
    typography: "{typography.label}"
    rounded: "{rounded.sm}"
    padding: "0 16px"
    height: "36px"
  button-secondary:
    backgroundColor: "{colors.surface}"
    textColor: "{colors.ink}"
    typography: "{typography.label}"
    rounded: "{rounded.sm}"
    padding: "0 16px"
    height: "36px"
  button-secondary-hover:
    backgroundColor: "{colors.sunken}"
  button-quiet:
    textColor: "{colors.ink-2}"
    typography: "{typography.label}"
    rounded: "{rounded.sm}"
    padding: "0 12px"
    height: "36px"
  button-danger-solid:
    backgroundColor: "{colors.danger}"
    textColor: "{colors.on-danger}"
    typography: "{typography.label}"
    rounded: "{rounded.sm}"
    padding: "0 16px"
    height: "36px"
  nav-item:
    textColor: "{colors.ink-2}"
    typography: "{typography.small}"
    rounded: "{rounded.sm}"
    padding: "0 12px"
    height: "34px"
  nav-item-current:
    backgroundColor: "{colors.surface}"
    textColor: "{colors.ink}"
  card:
    backgroundColor: "{colors.surface}"
    rounded: "{rounded.md}"
    padding: "16px"
  dialog:
    backgroundColor: "{colors.surface}"
    rounded: "{rounded.lg}"
    padding: "24px"
    width: "520px"
  banner-error:
    backgroundColor: "{colors.danger-tint}"
    textColor: "{colors.ink}"
    rounded: "{rounded.md}"
    padding: "12px 12px 12px 16px"
  progress-track:
    backgroundColor: "{colors.sunken}"
    rounded: "3px"
    height: "6px"
    width: "128px"
  progress-fill:
    backgroundColor: "{colors.tally}"
  chip:
    textColor: "{colors.ink}"
    typography: "{typography.small}"
    rounded: "{rounded.pill}"
    padding: "0 12px 0 8px"
    height: "30px"
  chip-checked:
    backgroundColor: "{colors.tally-tint}"
  toast:
    backgroundColor: "{colors.toast}"
    textColor: "{colors.on-toast}"
    typography: "{typography.small}"
    rounded: "{rounded.md}"
    padding: "12px 16px"
  notice:
    backgroundColor: "{colors.surface}"
    textColor: "{colors.ink}"
    typography: "{typography.small}"
    rounded: "{rounded.md}"
    padding: "12px 12px 12px 16px"
  record-button:
    backgroundColor: "{colors.surface}"
    textColor: "{colors.ink}"
    typography: "{typography.card-title}"
    rounded: "{rounded.pill}"
    padding: "0 32px 0 24px"
    height: "64px"
  record-button-on:
    backgroundColor: "{colors.tally-tint}"
  interim:
    backgroundColor: "{colors.sunken}"
    textColor: "{colors.ink-3}"
    typography: "{typography.body}"
    rounded: "{rounded.md}"
    padding: "12px 16px"
  timestamp:
    textColor: "{colors.tally-ink}"
    typography: "{typography.label}"
    rounded: "{rounded.sm}"
    padding: "0 8px"
    height: "28px"
  play-button:
    backgroundColor: "{colors.surface}"
    textColor: "{colors.ink}"
    rounded: "{rounded.pill}"
    size: "32px"
  play-button-playing:
    backgroundColor: "{colors.tally}"
    textColor: "{colors.on-tally}"
  voice-pick:
    backgroundColor: "{colors.surface}"
    textColor: "{colors.ink}"
    typography: "{typography.body}"
    padding: "0 12px"
    height: "48px"
  voice-pick-checked:
    backgroundColor: "{colors.tally-tint}"
  phrase:
    backgroundColor: "{colors.sunken}"
    textColor: "{colors.ink}"
    rounded: "{rounded.md}"
    padding: "16px 24px"
    typography: "22px / 500 / 1.45"
  passage:
    backgroundColor: "{colors.sunken}"
    textColor: "{colors.ink}"
    rounded: "{rounded.md}"
    padding: "16px 24px"
    typography: "18px / 400 / 1.6"
  level-meter:
    backgroundColor: "{colors.sunken}"
    rounded: "3px"
    height: "6px"
    width: "120px"
  level-meter-fill:
    backgroundColor: "{colors.tally}"
---

# Voice Studio design system

Source of truth for the localhost web UI (`engine/voicestudio_engine/web/`) and the SwiftUI Mac app that follows. The CSS custom properties in `web/style.css` carry the same names as the tokens above (`--ground`, `--tally`, …); change both together.

## Overview

**Mode:** Operate. People come here to finish a task (download a model, import or record a voice, narrate a script, transcribe a file), often with headphones on and audio playing. The interface should disappear into that task.

**Thesis:** a vocal booth. The room is treated so nothing reflects: graphite and felt-grey neutrals, no decoration, generous quiet. The only lit thing is the **tally lamp** (the amber light a studio switches on when a channel is live). It marks where you are (the dot beside the current tool), what you can do next (the primary button), and what is happening (progress, the played part of a waveform). Everything else stays neutral.

**What it refuses:** the two looks this category usually gets. No near-black canvas with neon purple or cyan glow and gradient "AI" text; no cream paper with serif display and terracotta. Also no costume of audio hardware (fake VU meters, rack screws, brushed metal): the product is a calm tool, not a plug-in skin.

**Signature:** every voice card draws its own waveform from its `reference.wav`. While the preview plays, the waveform fills with tally amber from the left, and clicking it seeks. It is the one authored motion in the product; it proves the voice is real audio on this Mac, not a placeholder.

**Voice of the copy:** plain, short, second person, Mac vocabulary ("Move to Trash", "Finder"). Errors name the problem and the fix in one sentence ("That clip has less than 10 seconds of speech. Use a longer recording."). Never show engine codes to people.

## Colors

Strategy: **Restrained.** Tinted neutrals (a faint green-grey, like acoustic felt) plus one accent. Light and dark are both first-class, chosen by `prefers-color-scheme` (SwiftUI: asset-catalog colors with Any/Dark appearances, same names).

| Role | Light | Dark | Use |
|---|---|---|---|
| `ground` | #f4f4f1 | #171816 | Content area behind everything |
| `surface` | #ffffff | #1f201d | Cards, table panel, dialogs, current nav item |
| `side` | #e8e9e4 | #111210 | Sidebar: the second neutral layer |
| `sunken` | #ecede8 | #2a2c28 | Drop zone, hover fills, progress track |
| `ink` | #1b1c19 | #ecede8 | Primary text |
| `ink-2` | #53574f | #a8aca3 | Secondary text, lede, meta |
| `ink-3` | #62665e | #959990 | Tertiary text: notes, hints, "Soon" |
| `line` | #dcded7 | #30322e | Dividers, card and table edges (decorative) |
| `control` | #8a8e85 | #74786e | Edges of inputs, checkboxes, secondary buttons (3:1 boundary) |
| `tally` | #e9a23b | #f0b44c | The accent as a fill: primary button, progress, waveform played part, current-tool lamp |
| `on-tally` | #1b1c19 | #1a1405 | Text on tally fills |
| `tally-ink` | #8a5300 | #f0b44c | The accent as text or line: focus ring, "Choose a file", caret |
| `tally-tint` | #fbefd9 | #3a2c12 | Selected chip, drop-zone hover, text selection |
| `danger` | #b3261e | #ff8f84 | Destructive text, error text |
| `danger-tint` | #fbe9e7 | #3a1d1a | Error banner ground |
| `ok` | #2f6b3b | #8fd19e | "Installed" |
| `wave` | #b9bcb3 | #4c4f48 | Unplayed waveform bars (decorative) |
| `spk-1`…`spk-6` | #3f6ea5 #2e7d6b #8a55a8 #5f7d2a #a8507a #55697a | #8db5e6 #7fcab6 #c9a5e3 #b3cf7c #e8a3c3 #a9bac8 | Analyze: an 8 px dot beside "Speaker N" on its card and transcript lines (speaker 7 reuses 1). Never text, never the only cue: the words "Speaker N" always sit beside it. Each is at least 3:1 on `surface` and `tally-tint` |
| `toast` / `on-toast` | #1b1c19 / #f4f4f1 | #2e302b / #ecede8 | Status toast |

Measured contrast (WCAG 2.x), all text pairs pass 4.5:1:

- Light: ink on ground 15.5, ink-2 on side 6.1, ink-3 on side 4.8 (the tightest pair), tally-ink on ground 5.7, danger on danger-tint 5.6, on-tally on tally 7.9, on-danger on danger 6.5.
- Dark: ink-3 on sunken 4.9 (tightest), ink-2 on surface 7.1, tally on surface 8.8, danger on danger-tint 6.9, on-tally on tally 9.9.
- Control boundaries: control on surface 3.3 (light), 3.6 (dark).

Rules: the accent never decorates; if amber appears, it means "you are here", "do this", or "this is happening". Amber is never used as text on light grounds (2:1); use `tally-ink`. Red is only for destructive actions and errors.

## Typography

One family: the system UI face (SF Pro on macOS). No web fonts, nothing loaded from a network; the SwiftUI app uses the system font at the same sizes in points. Numerals are tabular everywhere (`font-variant-numeric: tabular-nums`; SwiftUI `.monospacedDigit()`) so sizes, durations and percentages don't jitter while they change.

| Token | Size / weight / leading | Use | SwiftUI |
|---|---|---|---|
| `title` | 28 / 650 / 1.15, -0.02em | Screen title (one per screen) | `.system(size: 28, weight: .semibold)` |
| `dialog-title` | 22 / 650 / 1.2 | Dialog and sheet titles | `.title2.weight(.semibold)` |
| `card-title` | 18 / 600 / 1.3 | Voice name, empty-state heading | `.system(size: 18, weight: .semibold)` |
| `body` | 15 / 400 / 1.5 | Default text, ledes, model name (600) | `.system(size: 15)` |
| `label` | 13 / 600 | Field labels, buttons (550) | `.callout.weight(.semibold)` |
| `small` | 13 / 400 | Meta, table cells, nav (500), toast | `.callout` |
| `caption` | 12 / 400 | Hints, badges, column heads, "Soon" | `.caption` |

Fixed scale, never fluid. Headings use `text-wrap: balance`, paragraphs `text-wrap: pretty`. Prose measure caps at about 62ch.

## Layout

- **Shell:** fixed 232 px sidebar (`side` layer, 1 px `line` on its right) + content column. Content has 48 px padding and a 1180 px max width. The sidebar is sticky and full height; Models sits pinned at its bottom under a divider. SwiftUI: `NavigationSplitView` with a 232 pt sidebar.
- **Screen anatomy:** title + one-line lede on the left, the screen's primary action on the right (bottom-aligned with the lede); content 24 px below; a quiet footer note above a hairline ends every screen.
- **Spacing:** 4 px base: 4, 8, 12, 16, 24, 32, 48. Tight inside groups (4–12), 16–24 between groups, 48 around the page. More space above a heading than below it.
- **Tool column (Transcribe, Dictate, Narrate, Clone, Analyze & Clone, Voice Changer, Design, Dub):** notices, banner, form, result and history share one 760 px column so their edges line up; the footer note still spans the content width. Two exceptions: Analyze & Clone's result (speakers and chosen segments on the left, the transcript beside them, sticky, scrolling inside the window's height; at 1080 px and under it stacks into the 760 px column), and Dub's "Check the translation" panel, which takes the full content width because its lines table sets original and translation side by side.
- **Voice grid:** `repeat(auto-fill, minmax(290px, 1fr))`, 16 px gaps; cards stretch to equal row height.
- **Narrow windows (≤ 760 px):** the sidebar becomes a top bar with a horizontally scrolling tool row, "Soon" tags hide, the screen action drops under the title, and the Licence column hides. No horizontal page scroll at 390 px.

## Elevation & Depth

Flat by default: depth comes from the two neutral layers (`side` darker than `ground`, `surface` lighter) and 1 px `line` edges, not shadows. Only things that float over the page get a shadow:

- Dialog: `0 18px 48px rgb(20 21 18 / 0.20), 0 2px 8px rgb(20 21 18 / 0.08)` (dark: 0.5 / 0.3 black), backdrop `rgb(20 21 18 / 0.42)` (dark: black 0.55). No backdrop blur.
- Toast: the same shadow.

## Shapes

- Radii: 6 px controls (buttons, inputs, nav items, focus ring), 10 px containers (cards, table panel, banner, drop zone, toast), 14 px dialogs, pills for chips and badges.
- Edges: 1 px everywhere. Dashed 1 px `control` edge only for places you can drop or fill (drop zone, empty state).
- Never a coloured bar down one side of a box; status uses a full border, a tint, or a leading dot.

## Components

- **Nav item:** 34 px row, 13 px medium `ink-2`. Hover: half-strength `surface` fill. Current (`aria-current="page"`): `surface` fill, `ink` text, and the **tally lamp**, a 6 px amber dot with a 3 px soft amber ring, leading the label. Unbuilt tools carry a right-aligned "Soon" in `ink-3`.
- **Buttons:** 36 px tall, 6 px radius, 13 px/550. Primary = tally fill + on-tally text (one per screen or dialog). Secondary = surface + `control` edge, hover `sunken`. Quiet = no edge, `ink-2`, hover `sunken`. Danger (quiet) = `danger` text, hover `danger-tint`. Danger solid = only the confirm button of a destructive dialog. Disabled = 45% opacity, not-allowed cursor. Pressed = 1 px down.
- **Focus:** 2 px `tally-ink` outline, 2 px offset, on every focusable thing, shown for keyboard focus only (`:focus-visible`). Composite controls (drop zone, chips) show it on the wrapper. SwiftUI: keep the system focus ring and set the app accent to `tally`.
- **Error banner:** `danger-tint` ground, `danger` edge at 40%, message in `ink`, a secondary **Retry** button on the right. `role="alert"`. One per screen, above the content it concerns.
- **Models table:** a `surface` panel with column heads in `caption`/`ink-3`. Row: model name (body 600) over its use ("Speech to text · Transcribe, Dictate, Clone, Dub") in `small`/`ink-2`; size right-aligned ("1.6 GB", decimal GB, 1 place); licence; status cell right-aligned: **Download** (secondary) → **progress** (128×6 px track in `sunken`, `tally` fill, percent in `small` tabular, `role="progressbar"`, takes focus when it replaces the button) → **Installed** (`ok`, 600, drawn check icon). A download still running from a closed or other tab shows its progress bar as soon as the screen loads, without taking focus.
- **Voice card:** `surface`, 10 px radius, 16 px padding, 12 px gaps. Head: name (`card-title`, wraps anywhere) + source badge (caption pill, `line` edge: "Imported" or "Recorded"). Meta row: languages written out ("English, Swahili") left, duration ("12.0 s") right. Waveform: 44 px tall, 96 bars from the clip's peak levels, `wave` colour; played part in `tally`. Native `<audio controls>` (SwiftUI: a compact play/scrub control). Actions: secondary **Use in Narrate** on the content edge (opens Narrate with this voice picked), quiet **Rename**, quiet danger **Move to Trash** right.
- **Empty state:** dashed `control` box, `card-title` heading, one paragraph that teaches what makes a good clip, secondary action.
- **Coming soon panel:** `surface` box with a grey lamp dot and "Coming in milestone N", the tool's one-line promise as the screen lede, and a way to do the nearest thing today where one exists.
- **Dialog:** 520 px, 24 px padding, 16 px gaps; title, one-line lede, fields, actions right-aligned (secondary then primary). Fades up 6 px over 200 ms. Escape cancels; focus returns to the opener. While importing, Save stays focusable (`aria-disabled`, not `disabled`) so focus never drops to the page; cancelling mid-import takes the voice back out of the library (to the Trash).
- **Drop zone:** the file field itself, stretched over an 84 px `sunken` box with a dashed edge; "Choose a file" in `tally-ink`; hover or drag-over tints it `tally-tint`; the chosen file shows as "name · size".
- **Language chips:** pill, 30 px, checkbox + language name; checked = `tally-tint` fill.
- **Consent box:** bordered row with the checkbox and the exact attestation sentence; required before Save enables.
- **Notice:** a neutral "needs something first" line, not an error: `surface` box, `line` edge, a grey 6 px dot, the sentence in `small`, and the way to fix it on the right as a secondary link-button ("Open Models"). Used when a tool's model isn't on this Mac (Whisper for Transcribe, Dictate and Clone; the speech models for Narrate, naming each missing one); the tool's own controls are disabled underneath it. On Narrate the notice comes and goes with the language, so it is a polite live region; the language's hint repeats that language's missing model (what a screen reader says on choosing it), and Generate stays focusable (`aria-disabled`, described by the notice) so Tab still reaches it and hears why it can't run.
- **Run row (Transcribe, Narrate):** while a file is uploading or transcribing, the Transcribe button gives way to one row: the stage in `small`/`ink-2` ("Uploading", "Loading model", "Waiting for another transcription to finish", "Transcribing"), the progress bar stretched to at most 280 px with its percent, and a secondary **Cancel** on the right that takes focus. The stage line is a polite live region, set only when the stage changes. The file field and language are disabled (the drop zone dims to 60%). On Narrate the stage is "Paragraph 2 of 4", set once per paragraph; Cancel stops after the paragraph in progress.
- **Transcript panel:** `surface` panel in the tool column: `card-title` "Transcript" over "file · length · language" in `small`/`ink-2`; a two-chip switch (Timestamps / Full text) on the right; the file itself in a native `<audio>` or `<video>` (video capped at 360 px tall, black ground, 10 px radius); then the segment list, each row a **timestamp** (`tally-ink` label text, tint on hover, "Play from 0:08") and its text; rows divided by `line`, the list scrolls inside 60vh. Actions under a hairline: Copy text, Download .txt / .srt / .vtt, all secondary (the export is the person's choice, none is primary). If the browser can't play the file (AIFF in Chrome), the player hides, a `caption` note says so, and the timestamps become plain `ink-2` text.
- **Record button:** the one big control on Dictate and each Clone recording step: 64 px pill, `card-title` text "Record" after a 14 px lamp. Off: `surface`, `control` edge, grey lamp. On (`aria-pressed="true"`): `tally-tint` fill, `tally-ink` edge, lit tally lamp that breathes slowly (off under reduced motion); the elapsed time sits beside it in `card-title`/`ink-2`, tabular. While the last take is transcribed it stays focusable but `aria-disabled`. The label never changes; the status line under it says how to stop ("Let go of Space to stop.").
- **Interim text:** what Whisper has heard so far, in a `sunken` box with `ink-3` text, a polite live region; it disappears when the take ends and the final text lands in the editable "Current text" box.
- **History list:** a `surface` panel of rows: time (`small`/`ink-3`), the text, quiet **Copy** and quiet danger **Delete**; newest first; **Clear history** (quiet danger) sits right of the heading and asks first. Every open tab shows the same history: a change in one appears in the others, and none overwrites another's. On narrow windows the time, text and actions stack.
- **Play button:** 32 px circle, `surface` with a `control` edge, a drawn triangle (14 px); while its audio plays it fills `tally` with `on-tally` bars (pause) and its row tints `tally-tint`. Labelled "Play paragraph 2" / "Pause Dayan". One player per screen: starting another stops the first.
- **Voice picker:** a radio list in a `surface` box with `line` edges and dividers, 48 px rows: name (600), meta right (languages · source, `small`/`ink-2`), then a play button for the voice's clip. Every row keeps the play column so the meta lines up; Studio Default (built in) has no clip to play yet. Checked row `tally-tint`; keyboard focus outlines the row. Scrolls inside 17rem.
- **Slider:** native range input in `tally`, 200 px, its value beside it in `small` 600 tabular ("0.50"), a hint under it naming the ends ("Calm at the left, lively at the right.").
- **Character count and estimate:** the count sits right of the field's hint in `caption`/`ink-3` ("1,204 / 20,000"), `danger` 600 when over, with one field error under it. The estimate sits beside the primary button in `small`/`ink-2` ("About 40 s to generate"): characters × the engine's measured speed for that language, rounded to 5 s, then whole minutes.
- **Paragraph list:** the Narrate result, one row per paragraph in a 60vh scrolling list: status column (8.5rem), the text, one quiet action right. States: **Waiting** (grey dot), **Generating…** (16 px spinner: `sunken` ring, `tally` arc; still under reduced motion), done (play button + "3.2 s"), **Failed** (`danger` dot and words + **Retry**, the reason under the text), **Not generated** after Cancel (+ **Generate**), **Finishing…** for the one paragraph a Cancel lets finish. Dot, spinner and play button share a 32 px slot so the words line up. **Regenerate…** opens the text in place with **Regenerate** and **Cancel** (Escape cancels; Regenerate with no text says what to do in a `danger` line under it); the old take stays until the new one lands, and if the new one fails the edited text is kept for the next try. When a redraw removes the focused control, the row itself takes focus and shows the focus ring inset 2 px. The panel's meta line reads "voice · language · 3 paragraphs · 0:42" (or "2 ready"); **Generate the rest (2)** appears beside it when some never ran.
- **Export group:** "Export" (label) + WAV, MP3, M4A as secondary buttons, none primary; enabled when every paragraph is ready. A `caption` note says exported files are labelled AI-generated.
- **Analyze & Clone:** the drop zone and **Analyze** (primary), with an upload run row like Transcribe's; recent analyses under it as a history list (file name as a link to reopen it, then "· Done" in `small`/`ink-3`; quiet danger **Move to Trash**, confirmed). A running analysis is a panel: file name (`card-title`), "0:35 · About 20 s for this file" (0.55 × its length), the five stages as a Steps row, and the run row (stage, progress of the whole job, **Cancel**; "Cancelling…" until the engine stops). The id is in the URL (`#/analyze/<id>`), so a reload, or coming back from another tool, shows the same analysis. Done: **speaker cards** in a radio list ranked by talk time, the first checked: dot + "Speaker 1" (600), "0:25 of speech · English · Quality 84" right in `small`/`ink-2`, then up to three snippet play buttons each with its start time, and grey-dot notes ("Not enough clean speech to clone.", "This recording may be clipped."); the checked card is `tally-tint` and keyboard focus outlines the card. **Chosen segments** lists the picked stretches as rows (play, "0:12–0:18", "5.6 s", "Quality 91", quiet **Remove**), then a play button for them joined with "13.0 s chosen. A voice needs 10 to 30 s." (`danger` 600 outside 10–30 s, and the joined play button and Save are off), then "Add a segment" with the speaker's other passing stretches, best first (quiet **Add**). Focus follows a moved stretch to its new list. Then name, language chips (the detected language ticked), the consent box and **Save voice**. The transcript panel shows time (`small`/`ink-3`), the speaker's dot and name in `caption` 600, and the text; Export TXT / SRT / VTT are secondary link-buttons.
- **Speaker row (Dub):** one bordered row per speaker (10 px radius, `line` edge), in a list above the lines table: the speaker's 8 px dot, the name in a text field (at most 40 characters; emptied, it goes back to "Speaker N"), "1:23 of speech · 12 lines" in `small`/`ink-2`, then **Voice**: a select of Their own voice (only when Voice Studio kept a sample of it), each other speaker's voice ("Speaker 2’s voice": the way to give two speakers diarization split apart one voice), Studio Default, and the Voice Library in its own group, with a play button for the chosen voice's sample (off for Studio Default). A grey-dot note under it says "Short sample: the copy may be less close." or "Not enough clean speech to copy this voice. Choose a voice." A voice is saved as soon as it is chosen; a name 800 ms after typing stops. Narrow windows stack the meta and the voice under the name.
- **Lines table (Dub):** the translation to check, one row per line in a `surface` table scrolling inside 70vh with sticky column heads (`caption`/`ink-3`): **Time** (a play button for the original line, then its start in `small`/`ink-3`), **Speaker** (dot + name in `caption` 600), **Original** (the words heard, `lang` set to the spoken language), **Translation** (a two-line text box, at most 1,000 characters, `lang` set to the dub's language) and, once spoken, a play button for the new speech. Under the box, a grey-dot line when the row needs checking ("Probably too long for its time (about 4.2 s for 3.1 s).", "Not translated: type a translation, or leave it empty to drop the line.", "Too long by 0.8 s: the next lines start late. Shorten it.") or a quiet `caption`/`ink-3` "Starts 1.9 s late" for a line pushed back by the one before; a quiet "Saved" sits right of it after each save. Edits save 800 ms after typing stops, and a box being typed in is never rewritten by a save's answer. "Only lines to check (N)" (a checkbox right of the heading) hides the rest; a line fixed while it is on stays until it is ticked again. A playing row tints `tally-tint`. Narrow windows turn each row into a block: time, speaker and the new speech's play button on one line, the original and the translation under them.
- **Steps (Clone):** a row of three labels over a hairline: done = `ok` drawn check + `ink-2`, current (`aria-current="step"`) = the tally lamp + `ink` 600, upcoming = grey dot + `ink-3`. Each step is its own panel section with a `card-title` question as heading; moving between steps focuses that heading. Back and Start over are quiet on the left, Continue / Save voice primary on the right.
- **Phrase box:** the consent sentence to read aloud, 22 px/500 in a `sunken` box, at most 40ch so it reads in two lines. Under the record button: the result as a status line (`ok` check + "Consent recorded.", or what to do next) and "Heard: “…”" in `small`/`ink-2`, always showing exactly what was heard.
- **Passage box:** the text to read for a sample, 18 px/1.6 in a `sunken` box, 62ch, in the person's first chosen language where one is written (`lang` set on it).
- **Level meter:** a 120×6 px bar like the progress track, `tally` fill scaled to the live input level; shown only while recording, beside the elapsed time. No segments, needles or peak lights.
- **Take playback:** the finished sample in a native `<audio controls>` across the column, with the status line above it ("Recorded 14.2 s. Listen to it, then save the voice, or press Record to try again."); Save appears only for a take of 10 s or more.
- **Toast:** bottom-right, `toast` colours, `role="status"` + `aria-live="polite"`. Announces start and end of long actions and successes ("Moved “Mom” to the Trash."); clears after 6 s. Inside an open dialog the dialog's own lines speak instead, because a modal hides the toast from screen readers: `role="alert"` for errors, a visually hidden `role="status"` line for progress ("Importing “Mom”…").

## Do's and Don'ts

- Do keep amber for state and the next action only. Don't tint headings, icons or borders amber for flavour.
- Do write sizes, durations and percents with tabular numerals and units ("3.2 GB", "12.0 s", "42%").
- Do use Mac words: Move to Trash, Finder, "on this Mac".
- Do confirm anything destructive in a dialog whose safe button is focused first ("Keep voice").
- Don't use modals for things that can happen inline; dialogs are for import, rename, and confirming something that can't be undone (Move to Trash, replacing a transcript nobody copied or downloaded, clearing the dictation history, replacing a narration nobody exported, replacing typed text with an imported file). The confirm dialog focuses its safe button first.
- Don't add icons as decoration or use emoji as icons. The only icons are drawn ones that carry state: the check (Installed, a finished step, consent recorded) and play/pause on play buttons.
- Don't animate on page load; motion is 150–200 ms state feedback plus the waveform fill. Respect reduced motion (all transitions off).
- Don't show engine error codes or stack traces; map each code to one plain sentence with the fix.

## Decisions

Made without a human in the loop (the brief asked for that); each is cheap to revisit.

- **Mode Operate, strategy Restrained.** It is a working tool used while listening; colour would compete with the audio.
- **Accent amber, from the studio tally lamp.** Distinct from the purple/cyan "AI" default, warm without drifting into cream-and-terracotta, and it has a real meaning in a studio (live, this one). Dark text on amber keeps contrast high.
- **Felt-grey neutrals with a faint green tint** rather than pure grey (feels like a treated room) or warm cream (the bookish default).
- **System font only.** No CDN or web fonts allowed, and the Mac app will use SF Pro anyway, so web and native match.
- **No icons in the sidebar.** Text labels read faster for ten tools than ten invented glyphs; the Mac app can add SF Symbols later if they help.
- **Waveform on every card.** Drawn from the real reference audio in the browser (Web Audio `decodeAudioData`); costs one extra local fetch per voice, cached per page.
- **Unbuilt tools stay in the sidebar** with a "Soon" tag and a panel naming their milestone, so the roadmap is visible and Analyze & Clone can point to today's import (which already accepts video).
- **Toast for status, banner for errors.** Success is never silent; failure never disappears on its own.
- **Timestamps are text buttons, not a waveform.** The waveform is the voice card's signature; a transcript is read, so the time sits beside each line in the accent ink and seeks the player.
- **Record is a toggle with a lamp, not a red dot.** Red means danger here; "live" is the tally lamp, the same meaning it has in the sidebar.
- **First visit with no installed model opens Models;** otherwise the Voice Library. A typed or bookmarked route always wins.
- **Narrate's voice picker is a list, not a dropdown,** so every voice can be heard before it is chosen; Studio Default has no play button because the engine serves no URL for its clip yet.
- **Paragraph rows over one long player.** Each paragraph can be heard, fixed and regenerated alone, which is what makes long narration workable; the whole file only exists at export.
- **Imported Markdown is narrated as plain text:** heading and bullet marks, emphasis marks, link targets, images and code blocks are dropped as the file is read, so the box shows exactly what will be spoken; a .txt file is kept as written.
- **Export as three buttons, not a menu.** Three choices fit in one row, and a download needs no extra click to find. Analyze's transcript export follows this too (its plan said "menu").
- **Speakers get colours, but only as dots.** Telling speakers apart at a glance is the point of the transcript beside the cards; text stays in the neutral inks, so the accent keeps its meaning and contrast never depends on the hue.
- **The time estimate leaves out loading the model.** The first run after the engine starts takes longer (measured on this Mac: about 9 s more for English, about 30 s more for Swahili on the slower engine); the estimate is for the speaking itself.
- **Clone shows its steps by name, not number.** The order matters (consent must come before the sample), so a step row shows where you are and what is done; each step is a short form of its own, so a mistake only redoes that step.
- **The sample is recorded raw at 24 kHz** (no echo cancellation or noise suppression, which change the voice), while the consent sentence is cleaned up like Dictate, because only Whisper hears it.
- **A take of 10 s or more is kept for playback before saving;** recording stops by itself at 30 s, and a shorter take is refused with its length, never trimmed or padded.
- **Process note:** the design tooling's direction roll and decision page need a PRODUCT.md and a person to choose; neither existed for this stage, so the direction above was chosen from the spec and brief alone. Write PRODUCT.md and rerun the direction round before the Mac app's visual pass if you want alternatives.
