# Spec slice: Steering — graph, wheel, Explore… ring, side panel

Part of [SPEC.md](../SPEC.md) (v6.2). Read the core first; this slice holds the captain-facing steering UI: the graph, the wheel and its rings, the side panel and the top bar.
Decisions: D9, D10, D24 · Plan: [tasks/steering.md](../tasks/steering.md) · Often read with: [harness.md](harness.md) (steps and wedges, steer API)

## User stories

- **US2 See the route:** The canvas shows the path of knowledge nodes. The waypoint panel lists the tool and blocked calls for its step. Selecting a call shows its details.
- **US3 Read a waypoint:** Clicking a waypoint opens a side panel. It shows the title, summary, key points (each with a basis badge: *in source ✓*, *in source ⚠ not verified*, or *model's inference*), assumptions, open questions and references. A **code ref** opens the cited lines, with a link to the same lines on GitHub at the pinned commit. A **document ref** opens the text viewer at the cited section with the quoted passage highlighted, and for Link sources an "Open original" link.
- **US4 Steer:** Press and hold (≥300 ms) on any waypoint to open the wheel. Drag toward a wedge and release, and a new child of that node is created.
- **US5 Branch anywhere:** Steering a node that already has children adds a sibling branch. Existing nodes never change.
- **US6 Custom order:** The "Custom…" wedge opens a text box for my own instruction.
- **US9 Persist:** Sessions are saved automatically. Signing in from another browser, or after a server restart, shows the same session list and the same trees.
- **US21 Explore…:** The Explore… wedge opens a second ring with up to 5 directions, each a short label (≤5 words) with the full question shown on hover. They are the questions worth asking next from this node: what serves my goal, what I marked Unknown, what this node assumes, and lateral topics next to it. Standing on "How can I optimize my harness?" I might see *Prompt engineering*, *Context engineering*, *Tool design* and *Evals first?* Releasing on one steers it as a child of this node. Explore… is disabled on a waypoint with no directions.

## Steering wheel (at most 8 wedges)

| Wedge | Source | Meaning |
|---|---|---|
| Deeper | Fixed | Go one level more detailed on this node's topic |
| Zoom out | Fixed | How does this fit the bigger picture? |
| Show source | Fixed | Walk through the actual code or text for this, line by line or passage by passage |
| Learn… | Fixed | Opens the second ring: Simpler, Explain it back, Quiz me, Challenge (US18) |
| Explore… | Fixed | Opens the second ring: 0–5 model directions for this node, e.g. "Context engineering", "Follow `handleRequest` into the router", "Learn what a p-value is first" (US21) |
| Custom… | Fixed | Free-text instruction |
| Allow blocked… | Conditional | Repo sessions only, when this waypoint's step had blocked commands |

The first ring has six fixed wedges, seven when Allow blocked… shows. Model text never appears on it. The Explore… ring holds up to 5 directions; extra ones are trimmed from the end of the order below. The intake node has no wheel; it has the intake form. Quiz waypoints have the wheel plus their answer form. Viewers (D14) never see the wheel.

**Order of directions:** the model tags each direction with a `target` (see "Agent step"). The Explore… ring keeps them in this order, clockwise from the top: `unknown_prerequisite`, `goal`, `assumption`, `tangent`. This is the value-of-information rule from R§4.4 I13 in its simplest form: moves that serve the captain's declared goal or fill a declared gap come first.

## UI

- **Graph:** Cytoscape.js with the `fcose` force layout, in the style of the Obsidian graph view.
  - The canvas draws only the root, the intake diamond and the waypoints, which are large labelled circles. Waypoints keep their "N blocked" label.
  - Each drawn node connects to its nearest drawn ancestor. Selecting a node highlights its root path on this tree and dims everything else. Selecting a tool or blocked call keeps its own step waypoint (the drawn node with the same `step_id`) current in the chart, accessible node list and path trail while the panel shows the call. If the step has no drawn node, as with a failed step's call, selection falls back to the call's nearest drawn ancestor.
- **Wheel:** a custom SVG radial menu. Hold, drag toward a wedge and release. Esc, or releasing in the centre, cancels; Esc in an open second ring cancels the whole wheel, not just the second ring. Learn… opens a second ring with its four checks; Explore… opens a second ring with the node's directions (label on the wedge, full question on hover). Not rendered for viewers.
- **Side panel:** the waypoint's markdown, key points with basis badges, assumptions and open questions as separate lists, and refs. Code refs open a code viewer with the cited lines highlighted (shiki) and an "Open on GitHub" link at the pinned SHA. Doc refs open the **text viewer**, which renders extracted text as **plain text**, never markdown or HTML, with the quote highlighted; "Open original" links to `final_url` with `rel="noopener noreferrer nofollow"` (Link sessions only). Tool and blocked nodes show their full output.
- **Top bar:** `owner/repo @ abc1234` for repos, `title · host` (or the file name) for documents; the mode switch (Shift+Tab cycles it; hidden for viewers; disabled in document sessions); the Remote badge; "View only" badge for viewers; the share toggle for owners of repo sessions; the knowledge-map toggle; and the user avatar menu (Settings, Sign out).
- **During a step:** only the parent shows a pending mark. It pulses while running and shows "Queued" while waiting. Intake uses the root. There are no modal dialogs during a step.

## Failure notice

- A step with status `error` or `interrupted` shows one notice in the panel for its anchor. The anchor is the stored parent if drawn, otherwise its nearest drawn ancestor. Intake uses the root. The anchor label shows "N failed" for its visible notices.
- The notice shows a red "Step failed" label with the reason on its own line. Notices on the same anchor stack oldest-first. They survive reload and remain until dismissed, retried (the retry step is admitted) or superseded.
- Owners see **Dismiss** and, when eligible, **Retry** (see [harness.md → API](harness.md#api)). Eligibility uses the stored parent. Viewers see only the notice text. A rejected Retry leaves the notice visible. A quota error is shown inline.
- A failed `intake` or `overview` step is superseded as soon as a later step with the same wedge exists in the session, regardless of its status.

## Tests

- **Frontend tests (Vitest):** the wheel gesture logic (hold threshold, angle → wedge, cancel), the first ring holds fixed verbs only, the Explore… ring (≤5 directions in `target` order, disabled when empty), the Learn… ring, path highlighting, viewer mode hides wheel and mode switch, markdown renderer drops raw HTML, the intake form sends only touched toggles, the text viewer renders plain text only.
