---
name: aHoy
description: A steerable agent harness drawn as a journal phylogeny figure of a branching argument.
colors:
  chart: "oklch(97.2% 0.006 232)"
  chart-grid: "oklch(93.6% 0.008 232)"
  paper: "oklch(99.4% 0.002 240)"
  tint: "oklch(95.6% 0.006 245)"
  code: "oklch(96.6% 0.005 245)"
  highlight: "oklch(91.6% 0.014 250)"
  ink: "oklch(24% 0.028 258)"
  ink-2: "oklch(40% 0.022 258)"
  ink-3: "oklch(49% 0.018 258)"
  ink-4: "oklch(72% 0.012 258)"
  ink-5: "oklch(82% 0.01 258)"
  rule: "oklch(89.5% 0.008 250)"
  route: "oklch(47% 0.165 260)"
  route-tint: "oklch(94.2% 0.032 260)"
  red: "oklch(52% 0.19 27)"
  red-tint: "oklch(95.6% 0.028 27)"
  slate: "oklch(60% 0.012 258)"
  syntax-keyword: "oklch(44% 0.09 205)"
  syntax-string: "oklch(46% 0.1 150)"
  syntax-number: "oklch(50% 0.12 45)"
typography:
  headline:
    fontFamily: "Atkinson Hyperlegible Next, ui-sans-serif, system-ui, sans-serif"
    fontSize: "22px"
    fontWeight: 700
    lineHeight: 1.22
    letterSpacing: "-0.012em"
  title:
    fontFamily: "Atkinson Hyperlegible Next, ui-sans-serif, system-ui, sans-serif"
    fontSize: "13.5px"
    fontWeight: 700
    lineHeight: 1.3
  body:
    fontFamily: "Atkinson Hyperlegible Next, ui-sans-serif, system-ui, sans-serif"
    fontSize: "15px"
    fontWeight: 400
    lineHeight: 1.58
  body-list:
    fontFamily: "Atkinson Hyperlegible Next, ui-sans-serif, system-ui, sans-serif"
    fontSize: "14px"
    fontWeight: 400
    lineHeight: 1.5
  label:
    fontFamily: "Atkinson Hyperlegible Next, ui-sans-serif, system-ui, sans-serif"
    fontSize: "12.5px"
    fontWeight: 400
  caption:
    fontFamily: "Atkinson Hyperlegible Next, ui-sans-serif, system-ui, sans-serif"
    fontSize: "11.5px"
    fontWeight: 400
    lineHeight: 1.45
  mono:
    fontFamily: "Atkinson Hyperlegible Mono, ui-monospace, SF Mono, Menlo, monospace"
    fontSize: "11.5px"
    fontWeight: 400
    lineHeight: 1.6
    fontFeature: "tnum"
  wordmark:
    fontFamily: "Atkinson Hyperlegible Next, ui-sans-serif, system-ui, sans-serif"
    fontSize: "18px"
    fontWeight: 700
    letterSpacing: "-0.01em"
rounded:
  xs: "4px"
  sm: "6px"
  md: "7px"
  lg: "8px"
  pill: "999px"
spacing:
  xxs: "4px"
  xs: "6px"
  sm: "8px"
  md: "12px"
  lg: "16px"
  xl: "20px"
  xxl: "28px"
components:
  segmented-track:
    backgroundColor: "{colors.tint}"
    rounded: "{rounded.lg}"
    padding: "2px"
  segmented-option:
    textColor: "{colors.ink-2}"
    rounded: "{rounded.sm}"
    height: "26px"
    padding: "0 12px"
  segmented-option-selected:
    backgroundColor: "{colors.paper}"
    textColor: "{colors.ink}"
  segmented-option-auto-selected:
    backgroundColor: "{colors.red}"
    textColor: "{colors.paper}"
  icon-button:
    backgroundColor: "{colors.paper}"
    textColor: "{colors.ink-2}"
    rounded: "{rounded.md}"
    size: "30px"
  pill-auto:
    backgroundColor: "{colors.red-tint}"
    textColor: "{colors.red}"
    height: "18px"
    padding: "0 7px"
  inline-code:
    backgroundColor: "{colors.tint}"
    textColor: "{colors.ink}"
    rounded: "{rounded.xs}"
    padding: "1px 4px"
  code-block:
    backgroundColor: "{colors.code}"
    textColor: "{colors.ink}"
    typography: "{typography.mono}"
    rounded: "{rounded.sm}"
    padding: "8px 0"
  code-line-cited:
    backgroundColor: "{colors.highlight}"
  wheel-wedge:
    backgroundColor: "{colors.paper}"
    textColor: "{colors.ink}"
  wheel-wedge-hover:
    backgroundColor: "{colors.route-tint}"
    textColor: "{colors.route}"
---

# Design System: aHoy

## Overview

**Creative North Star: "The Phylogeny Figure"**

The session is a scientific figure of a branching argument, not a chat log and not a dashboard. The chart is a cool paper ground ruled with a faint graticule. The root, intake diamond and waypoint discs sit on hairline branches. Tool and blocked calls appear as rows in the waypoint's route list. One route, root to the current waypoint, is overprinted in cobalt, the way an orienteering course is printed over terrain without changing it.

The figure language carries the chrome. The upper-left key uses the chart's glyphs for the active route, root, intake and waypoints. Other states are drawn as lettered inset panels, as a journal figure would. Type, hairline rules and the cobalt trail set the reading panel's hierarchy. The steering wheel is the one object that lifts off the page.

The density is that of a well-set figure caption: small, calm, legible type at 11.5 to 15px, tabular figures for every count, and generous air around the chart. It explicitly rejects the category default, a dark IDE with a purple-glowing node graph and a chat column, and it never uses nautical ornament; the metaphor lives in vocabulary and in the chart-like reading of the graph.

**Key Characteristics:**
- Cool paper chart ground (never cream) with a blue-black ink ramp.
- Cobalt marks the active route and steering. Red marks failures and Auto. A slate slash identifies a blocked row.
- Atkinson Hyperlegible Next and Mono are the only faces.
- Hairline branches, 1px rules, no cards in the reading panel.
- The wheel is the only floating ply.
- Step numbers are shared by the chart, the path trail and the panel, always in tabular mono.

## Colors

A cool, low-chroma paper-and-ink palette in OKLCH, where saturated hue appears only as reserved signal.

### Primary
- **Course Cobalt** (route): the root-to-current branches and marks, their step numbers, the path trail, the hovered wheel wedge's stroke and label, and the pending mark on the parent.
- **Course Wash** (route-tint): the fill of the hovered wheel wedge and the halo stroke behind its label. Never a surface tint elsewhere.

### Secondary
- **Signal Red** (red): the failure notice's rule, exclamation glyph and label, the anchor's "N failed" text, and the Auto command mode (selected segment fill, Auto pill border and text, the triangle glyph).
- **Signal Wash** (red-tint): the fill inside the Auto pill.
- **Blocked Slate** (slate): the slashed open circle in a blocked route-list row, and the strike-through on an invalid code reference.

### Neutral
- **Chart Paper** (chart): page and canvas ground and the knock-out stroke around marks and SVG labels.
- **Graticule** (chart-grid): the 120px grid lines on the chart. Nothing else.
- **Sheet** (paper): the top bar, the reading panel and footer, the wheel face, the selected segment, icon buttons and keycaps.
- **Tint** (tint): the segmented track and inline code chips.
- **Code Paper** (code): code block ground.
- **Citation Highlight** (highlight): background of cited code lines, quoted document spans and text selection.
- **Ink** (ink): primary text, the current waypoint's label, the cursor.
- **Ink 2** (ink-2): secondary text, metadata values, unselected segments, the unread ring.
- **Ink 3** (ink-3): captions, labels, line numbers, off-route waypoint labels and their numbers.
- **Ink 4** (ink-4): off-route waypoint discs and intake diamond. Graphic only.
- **Ink 5** (ink-5): off-route branch hairlines, scrollbar thumb, link underline.
- **Rule** (rule): every 1px divider and control border, and the wheel's wedge separators.
- **Syntax keyword / string / number**: muted teal, green and amber for code only, held darker than the reserved signals so code never competes with cobalt or red.

### Named Rules
**The Course Layer Rule.** Cobalt marks the one active route and nothing else. If a mark is not on the root-to-current path, or the act of steering it, it is not cobalt.

**The Two Signals Rule.** Red marks failures and Auto mode. Slate with a slash marks blocked rows. No other hue carries state.

Check verdicts, claim statuses, and coverage use neutral ink, fill and explicit labels. A failed verdict is a completed check and uses the same neutral palette as a pass.

**The Cool Paper Rule.** Every neutral sits at hue 230 to 258 with chroma at or below 0.028. No warm or cream grounds.

## Typography

**Display Font:** none; the wordmark and headline use the body family at weight 700.
**Body Font:** Atkinson Hyperlegible Next (with ui-sans-serif, system-ui)
**Label/Mono Font:** Atkinson Hyperlegible Mono (with ui-monospace, SF Mono, Menlo)

**Character:** One legibility-first family in two widths. The sans sets prose and labels; the mono sets every number, path, command and the figure letters, always with tabular figures. The sans loads as a variable font (weights 200 to 800); "semibold" throughout means 650, and bold means 700.

### Hierarchy
- **Wordmark** (700, 18px, -0.01em): "aHoy" in the top bar only.
- **Headline** (700, 22px, 1.22, -0.012em, balanced wrap): the selected waypoint's title. Inline code in it drops to 0.86em, weight 600.
- **Title** (700, 13.5px): panel section heads ("Key points", "Cited code", "Route of this step").
- **Body** (400, 15px, 1.58, max 66ch): the waypoint summary.
- **Body list** (400, 14px, 1.5): key points, with ink-3 markers.
- **Label** (400, 12.5px): status key, metadata row, chart labels, top-bar controls, footer.
- **Caption** (400, 11.5px, 1.45): inset text, the strip legend, wheel crew caption, sub-labels on the chart.
- **Mono** (400, 10.5 to 12px, tabular): step numbers, counts, times, file paths and line numbers, code (11.5px, 1.6).

### Named Rules
**The Fixed Columns Rule.** Every count, step number, line number and time is set in the mono with tabular figures.

**The One Number Rule.** A waypoint's step number is the same figure in the chart label, the path trail and the panel metadata.

## Layout

The only defined layout is a fixed 1440 by 900 desktop frame (the artifact pins the viewport at 1440). A 48px top bar spans the width. Below it, a 960px canvas column holds the chart (690px tall) above an inset strip, and a 480px reading panel sits to the right behind a 1px rule. The panel scrolls internally with 18px / 28px padding and keeps a footer pinned below.

Overlays sit on the canvas at 16px from its edges: the figure key (panel letter, marks and counts in one line) top left, and the zoom tools top right. The inset strip is three equal columns separated by hairlines, with a full-width caption.

Spacing is a loose 4px-based rhythm of 4, 6, 8, 12, 16, 20 and 28px; 28px is the panel's side gutter. The chart graticule is a 120px grid.

**Narrow window** (below 1100px wide, for example with browser DevTools docked): the chart fills the width and the reading panel becomes a side sheet over the chart's right edge, `min(480px, 100vw - 48px)` wide, with a 1px rule on its left and no shadow (the One Ply Rule still holds). A Panel icon button in the top bar shows and hides it (`aria-expanded`); selecting a node opens it, and Esc inside it closes it and returns focus to the button. At 1100px and wider nothing changes. The page never scrolls sideways down to 360px. The sketches stay fixed at 1440.

**Narrow Settings** (no sketch; same rules): below 1100px the margin note moves under the sheet; at 768px and below there is one column, with the section nav as a wrapping row above the sheet. At 1100px and wider Settings matches `settings.html`.

## Elevation & Depth

The system is flat. Depth is conveyed by the two papers (chart and sheet), hairline rules, and knock-out strokes in the chart color around marks and labels. The steering wheel is the single lifted object, carried by a two-layer drop shadow so it reads as a dial laid over the figure.

### Shadow Vocabulary
- **Wheel lift** (SVG drop shadows: `0 8px 14px #1b2434 / 0.16` plus `0 1px 1.2px #1b2434 / 0.14`): the steering wheel only.

### Named Rules
**The One Ply Rule.** Only the wheel floats above the canvas. Panels, overlays, insets and buttons sit flat on the page.

## Shapes

The canvas has three marks. Waypoints are discs sized by weight (6 to 15px radius). The root is a disc with an extra open ring at 55% cobalt. Intake is a labelled diamond. An unread waypoint carries a thin open ring until opened.

Chrome corners are small and tight: 4px for code chips, keycaps and the focus ring; 6px for code blocks and segments; 7px for icon buttons and the key overlay; 8px for the segmented track. Badges, pills, switches and the avatar are fully rounded (pill, 999px; height over two). Keycaps have a 2px bottom border. Icons are 16px outlined strokes at 1.4px with round caps and joins.

## Components

### Command Mode Control
Calm segmented control, red only when it means it.
- **Track:** tint ground, 1px rule border, 8px corners, 2px inset padding.
- **Option:** 26px tall, 12px side padding, 13px ink-2 text, 6px corners; hover lifts text to ink.
- **Selected:** sheet ground, ink text semibold, a 1px rule ring.
- **Auto selected:** red fill with white text and a white triangle glyph. Auto always carries its triangle.
- Paired with a "Shift+Tab" keycap and a "Commands" label in ink-3.

### Icon Buttons
- 30px square, sheet ground, 1px rule border, 7px corners, ink-2 glyph; hover raises the glyph to ink and the border to ink-5.

### Remote Badge
- 30px tall, fully rounded (pill), sheet ground, 1px rule border, outlined cloud-upload glyph, "Remote: **Gemini**" in 12.5px. Always visible in the top bar.

### Session Owner Controls
- **Repo and commit:** `owner/repo` in 14px semibold ink, then `@ sha` in 12px ink-3 mono; the title names the branch the commit came from. The session is pinned to that commit for life.
- **Shared switch:** 32 by 18px pill track on tint with an ink-5 border and a sheet knob; on, the track fills ink. Label "Shared" in 12.5px ink-2. Owners only.
- **Avatar menu:** a 28px ink-2 disc with the user's initials in sheet, 11.5px semibold, plus a chevron; opens Settings and Sign out.
- The owner group sits at the right end of the top bar after a 1px rule.

### Status Pill
- **Queued:** 20px pill, sheet ground, ink-5 border, 11.5px semibold ink-2. Neutral: a queued step is waiting, not failing.
- **View only:** 22px pill, sheet ground, ink-2 border, 11.5px semibold ink with an outlined eye glyph. Shown to viewers of a shared session in place of the mode switch and share toggle, next to the owner's 22px initials disc and "Shared by <login>". Viewers never see the wheel. Neutral ink, never cobalt or red: viewing is a permission, not a state of risk.

### Waypoint Marks (signature)
- **Off-route:** ink-4 disc with a 2px chart knock-out, label in ink-3 with its step number.
- **On route:** cobalt disc; label in ink, weight 600, number in cobalt.
- **Current:** cobalt disc; label weight 700.
- **Unread:** an open ink-2 ring around the disc and a "New, not opened" sub-label.
- **Blocked count:** "N blocked" in ink-3 under the waypoint label.
- **Failure count:** "N failed" in Signal Red under the anchor label, with the count in tabular mono. When both counts appear, stack "N failed" below "N blocked".
- Labels sit on the chart with a 4px chart-colored halo (paint-order stroke).

### Steering Wheel (signature)
- A 172px-radius sheet dial with a 48px hub area, split into eight 45° slots by rule hairlines. The first ring uses `typography.title` at semibold weight. Clockwise from the top it holds Deeper (N), Explore… (NE), Show source (E), Learn… (SE), Zoom out (S), Custom… (SW), and Allow blocked… (W, repo only, when the step had blocked commands). Empty slots are blank and inert. Model text appears only in the Explore… ring.
- **Hover:** course-wash fill, 1.6px cobalt stroke, cobalt label semibold.
- **Hub:** chart-colored with a rule ring, the current waypoint disc and "Release here to cancel".
- The cursor rests in the hovered wedge, clear of its label; a two-line hint sits below the wheel.
- **Hold ring:** on waypoints only. A 2.4px cobalt arc with round caps, 7px outside the disc, fills clockwise from 12 o'clock over the 300 ms hold (as in `main.html`). With reduced motion it shows whole at once. It is removed when the press moves or ends early, and when the wheel opens. Space opens the wheel without it.
- **Dragging:** drag a waypoint or root disc to move it (cursor `grab`, then `grabbing`), or drag the background to pan. Hold a waypoint still for 300 ms to open the wheel. Dragged positions last for the open page. The layout leaves room for labels.

### Path Trail (signature)
- A thin cobalt line (1.4px at 45% opacity) connects evenly spaced rows for the root, intake and waypoints on the active route. Intake uses a diamond. Waypoints are 10px cobalt points with a 2px sheet ring. Step numbers are cobalt mono, titles are links and the steering verb sits at the right in ink-3. The current row is semibold ink with an extra cobalt ring on the waypoint.
- The panel footer reads "The next step sees only this path. To steer, hold a waypoint or press Space."

### Route List
- Tool and blocked calls appear only in the waypoint panel's route list. Use hairline-separated rows with the tool, call and result in mono. A blocked row uses a slate open circle with a slash and the label "blocked". Opening a call keeps its own step waypoint (the drawn node with the same `step_id`) current in the chart, accessible node list and trail while the panel shows the call. If the step has no drawn node, as with a failed step's call, selection falls back to the call's nearest drawn ancestor.

### Failure Notice
- At the top of the anchor's reading panel, use a 1px Signal Red top rule, a red exclamation glyph and the red label "Step failed", followed by the reason in ink. Use tabular mono for the time. Keep the surface flat, with no box, card or shadow.
- The anchor is the stored parent when drawn, otherwise its nearest drawn ancestor. Intake failures use the root. Stack visible notices oldest-first. The anchor label's "N failed" line counts these notices.
- Owners see Dismiss and, when the stored parent and wedge are eligible, Retry. Both use the ink text-button style and the standard focus ring. The viewer variant shows the notice without buttons.

### Code Block
- Code-paper ground, 1px rule border, 6px corners, 11.5px mono at 1.6. A 40px line-number gutter in ink-3; cited lines get the highlight ground and an ink, weight 700 line number. Folded ranges show as an ink-3 sans line.

### Code References
- 16px file glyph, path in mono ink, note in ink-3. An invalid reference uses a warning glyph, strikes the path through in slate and says "Not in file … Flagged."

### Inline Code and Keycaps
- **Inline code:** 0.86em mono on tint, 4px corners, 1px 4px padding.
- **Keycap:** 11px mono ink-3 on sheet, 1px rule border with a 2px bottom, 4px corners.

### Figure Key and Insets
- **Key:** a translucent chart-colored overlay (88% chart over the canvas, 7px corners) with the figure letter in mono and glyphs for the active route, root, intake and waypoints.
- **Insets:** a lettered heading (mono letter, 12px semibold title), hairline column separators, and a caption stating the insets are alternate states.

### Third-party sign-in mark
- Google’s official sign-in button may use its own mark and colours on the sign-in page and in the Connected accounts row only. The standard focus ring applies. [Google branding guidelines](https://developers.google.com/identity/branding-guidelines)

### Focus
- Every focusable element shows a 2px ink outline at 2px offset with 4px corners.

### Component additions (v6, pending user review)

#### Intake node mark
- Draw the labelled diamond from `main.html` and `chart.js` between Root and Overview. Use `ink-4` off-route, `route` on the active path, and the waypoint `chart` knock-out and label halo. Keep the diamond in the figure key and path trail. Use `typography.label` and the waypoint label weights for the chart label.
- Before submission, gently pulse an outline around the diamond in `route` on the active path. Use a static outline under reduced motion. Opening Intake shows its panel. Hold and Space do not open a wheel on the diamond.

#### Intake panel
- On `paper`, set the source title in `typography.headline` and summary in `typography.body`. Set claims in `typography.body-list` on open rows separated by `rule`, and mark load-bearing claims with the text “Load-bearing” in `typography.caption` and `ink-2`.
- Each row has a labelled Known / Unsure / Unknown control with no initial selection. Reuse `segmented-track` and the neutral `segmented-option` and `segmented-option-selected` treatments. Send only touched marks. Add a claim uses a one-sentence example as its placeholder and gives each added claim its own toggle. Follow with the one-line goal, Start and Skip. Skip submits without marks.
- Use the Failure Notice treatment for the reason and the owner’s Retry on Intake or Overview failure. Keep Start, Skip and Retry in neutral ink with the standard focus outline.

#### Learn… ring
- Both second rings share the first ring’s centre and extend from its outer edge as adjoining 45° sectors on `paper`, divided by `rule` hairlines. Size the outer band to fit wrapped `typography.label` text with `spacing.sm` around it. Reuse `wheel-wedge` and `wheel-wedge-hover` and keep both rings on the same lifted wheel. Leave unused outer slots undrawn.
- Learn… shows Simpler, Explain it back, Quiz me and Challenge clockwise from the top. Rest on the parent wedge to reveal the ring and drag out to an action before releasing. With the keyboard, activate the parent wedge, move through the available actions with arrow keys and use Enter to confirm. Esc or release in the hub cancels.

#### Explain it back form
- Open a labelled multiline field in the reading panel. Use `typography.body` in `ink` on `paper` and the placeholder “Walk through how it works, step by step.” Place the same neutral Submit action used for quizzes below the field. Submit steers a grading child. Use the standard focus outline on both controls.

#### Explore… ring
- Use the shared outer geometry and the `ink-3` `typography.caption` “Proposed by the crew for this waypoint”. Show up to five directions clockwise from the top: unknown prerequisite, goal, assumption, tangent, preserving the waypoint’s order within each group. Trim extras from the end. Use the short label in the wedge and show the full instruction below the wheel on hover and keyboard focus.
- With no directions, keep Explore… visible with `ink-3` text and a disabled state. Use the Learn… ring’s pointer and keyboard behaviour when directions are available. The sketch still illustrates the older north-arc model moves.

#### Quiz and grading marks
- Quiz and grading use the existing waypoint disc and path trail. Use `typography.title` to identify the panel section. Give each quiz question its own labelled answer box in `typography.body`, separated by `rule`, and use a neutral ink Submit action. An unanswered quiz has no verdict.
- In the grading panel, list one verdict per claim with its source references. Pair **Passed** with a check, **Partial** with a dash, and **Failed** with a cross. Set each glyph and semibold label in `ink` and put “graded by the model” in `ink-3` `typography.caption` beside it.

#### Key-point basis badges
- Set the badge inline beside its key point in `typography.caption` and `ink-2` on `paper`. Pair a check with “in source” (`source_verified`), a warning glyph with “in source · not verified” (`source_unverified`), and an open diamond with “model’s inference” (`inference`). Keep the glyphs in the same ink as their labels.

#### Claim status chips
- Use inline `typography.caption` labels on `paper` with `ink` or `ink-2`. Keep the text visible beside the glyph so status is readable without fill. Use this key for the selected path’s status.
  - **Unassessed** uses a dash.
  - **Declared known** uses a hollow circle. **Declared unsure** uses a question mark. **Declared unknown** uses the same question mark with its own text label.
  - **Passed once** uses a half-filled circle. **Validated** uses a solid circle.
  - **Challenged** uses a cross for a latest failed or partial check.

#### Knowledge map
- Open the selected node’s map from the top bar as a flat figure inset on `paper`. Use `typography.title` quadrant headings, `spacing.lg` gutters and two `rule` hairlines dividing the grid. Use the claim status chips and `typography.body-list` rows. Every item that has a node links to it in neutral ink with an `ink-5` underline.
- **Top left · Known knowns** lists validated, passed-once and declared-known claims. **Top right · Known unknowns** lists unsure, unknown and challenged claims and open questions. **Bottom left · Unknown knowns** lists assumptions surfaced on the path. Unassessed claims sit outside the grid.
- **Bottom right · Unknown unknowns** shows unread sections or files as plain text because they have no node. Use `ink-2` read length on a `tint` track for the coverage bar. Label the read count and total in `typography.mono`. Coverage and every quadrant use the selected path.

#### Text viewer
- Open document references at the cited passage within the reading panel. Render the extracted paragraphs as plain text in `typography.body` on `paper`, with `spacing.md` between paragraphs. Use `ink-3` and tabular `typography.mono` for section-relative `¶` anchors and page numbers, as in `p. 12 ¶3`.
- Apply `highlight` to the exact quoted span and use semibold `ink` on its paragraph anchor. “Open original” is an `ink-2` link with an `ink-5` underline in Link sessions only. For Upload, the extracted text is the available view.

#### Source tabs
- Order New session tabs Repo, Link, Upload. On `paper`, use `typography.label` in `ink-2` with a shared `rule` baseline. Mark the active tab with semibold `ink` and an `ink` underline, using the standard outline for keyboard focus.
- Repo shows the picker and ref field. Link shows a URL field and neutral `ink-3` status text for “Fetching [host]…” and “Reading [title]…”. Upload shows a labelled PDF drop zone with `rule` and a keyboard-accessible file picker.

#### Home session list source-kind mark
- Lead each row with an outlined glyph in `ink-2` and its `typography.label` text. Use a repository glyph for Repo, a chain link for Link, and a document glyph for Upload. Use `spacing.xs` between glyph and label, and set commit SHAs and last-activity times in tabular `typography.mono`.

#### Document top bar
- Keep the shared `paper` top bar and `rule` divider. Show the Link title in `typography.title` and host in `ink-3` `typography.label`, separated by a middle dot. Show the filename for Upload. Keep the Remote badge and avatar menu. Place the knowledge-map toggle in the same top-bar position for every source kind and show its open state in semibold `ink`.
- Show a disabled Read-only Commands control in `tint` and `ink-3` with “No commands in document sessions”. Sharing controls are reserved for repo owners.

#### Document notice
- On the first Link or Upload attempt that needs acknowledgement, show a flat notice beside the source input. Use `paper`, a `rule` top divider, a `typography.title` heading and `typography.body` in `ink` to say that the document’s text will be sent to Google Gemini. Offer an ink acknowledgement button with the standard focus outline. Acknowledging retries creation for the selected source.

#### Document preparation failures
- Reuse the Failure Notice’s flat top-rule, exclamation glyph and reason layout beside the source input for a refusal, or in the failed session view if preparation stops. Use `rule` and `ink` with `typography.title` for “Couldn’t prepare document” and `typography.body` for the reason in plain language. Set any times or numeric limits in tabular `typography.mono`.
- State the specific reason: the URL must be public (`url_not_public`), the fetch failed (`fetch_failed`), the source exceeds a limit (`too_large`), the source type is unsupported (`unsupported_type`), the PDF is encrypted (`encrypted_pdf`), there is too little extractable text (`too_little_text`), or extraction failed (`extract_failed`). For `interrupted`, say preparation was interrupted and direct the reader to New session. Keep the submitted URL out of the notice.

## Do's and Don'ts

### Do:
- **Do** reserve cobalt (route) for the active route and the act of steering it.
- **Do** use red only for the failure notice, the anchor's failure count and Auto mode. Always pair Auto with its triangle glyph.
- **Do** identify a blocked call with a slate slash and "blocked" in its route-list row.
- **Do** draw only the root, intake diamond and waypoints on the canvas. Connect each to its nearest drawn ancestor.
- **Do** set every count, step number, line number and time in Atkinson Hyperlegible Mono with tabular figures.
- **Do** carry hierarchy in the reading panel with type and 1px rule lines, not boxes.
- **Do** knock marks and labels out of the branches with a chart-colored stroke.
- **Do** keep the figure key and lettered insets as the way the screen explains itself.

### Don't:
- **Don't** use cobalt for links, buttons, selection or any off-route mark.
- **Don't** cast a shadow on anything but the steering wheel.
- **Don't** put cards or boxed containers in the reading panel.
- **Don't** add call or failure marks to the canvas, figure key or path trail.
- **Don't** use a warm, cream or dark ground; the chart is cool paper.
- **Don't** add a typeface beyond Atkinson Hyperlegible Next and Mono.
- **Don't** decorate with nautical ornament (anchors, ropes, ship wheels); the metaphor lives in words.
- **Don't** fall back to the category default of a dark IDE, a glowing purple node graph and a chat column.
