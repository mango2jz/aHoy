# Plan: Steering

Tasks for the graph view, side panel, wheel, steering wired end to end, the v6 wheel rings and the v6 panel. Index, dependency graph and checkpoints: [plan.md](plan.md). Status and deviations: [build-status.md](build-status.md).

**Phase brief:** [SPEC.md](../SPEC.md) (core) + [spec/steering.md](../spec/steering.md), [spec/harness.md](../spec/harness.md) (steps and wedges).

Paths are relative to the repo root. `B` = `backend/src/ahoy`, `BT` = `backend/tests`, `F` = `frontend/src`, `FE` = `frontend/e2e`. Sizes and the definition of done: [plan.md → Task conventions](plan.md#task-conventions). Tasks are in build order.

## Phase 3: Overview end to end

- [x] **T34: Graph view + live SSE**
  - **Acceptance:**
    - Session page uses Cytoscape + fcose to draw only the root, intake diamond and waypoints. Node grab is disabled.
    - `useStep(stepId)` subscribes to SSE. A `queued` event or `status: queued` shows "Queued" on the parent, which pulses while running. The waypoint appears when the step completes. A session in `preparing` shows "Preparing `owner/repo` @ `sha`…" and polls every second.
  - **Verify:** `npm test` (graph data mapping). Manually: backend `--provider mock --github mock`, open `/auth/mock/login?user=alice` via 5173, create a session on `fixture/public` with `curl -X POST -b <cookie> -H 'Origin: http://127.0.0.1:5173' -H 'X-Ahoy-CSRF: 1' -H 'Content-Type: application/json' -d '{"repo_id": <id>}' http://127.0.0.1:5173/api/sessions`, open it and check that the parent shows the pending mark during the step and the Overview appears when it completes.
  - **Files:** `F/graph/graph-view.tsx`, `F/graph/to-elements.ts`, `F/api/use-step.ts`, `frontend/tests/graph.test.ts`
  - **Deps:** T8 · **Size:** M

- [x] **T9: Side panel + code viewer**
  - **Acceptance:**
    - Clicking a waypoint shows title, summary (shared markdown component), key points, confidence, and code refs with ⚠ on invalid ones.
    - Clicking a ref opens a shiki-highlighted viewer fed by `GET /api/sessions/{id}/files` (authz + path resolution + denylist), plus "Open on GitHub" at the pinned SHA.
    - Selecting a tool or blocked call in the route list shows its args and full output, keeping its nearest drawn ancestor current in the chart and path trail.
  - **Verify:** `uv run pytest BT/test_api_files.py` (escape, denylist, stranger 404; route in sweep) and `npm test` (panel render)
  - **Files:** `B/api/files.py`, `F/panel/waypoint-panel.tsx`, `F/panel/code-viewer.tsx`, `F/panel/tool-panel.tsx`, `BT/test_api_files.py`
  - **Deps:** T26 · **Size:** M

## Phase 4: Steering and branching

- [x] **T10: Steering wheel component** (built 2026-12-02; see build-status Phase 4)
  - **Acceptance:**
    - Pure `angleToWedge(dx, dy, n)` and a `useHoldGesture` hook: hold ≥300 ms with <6 px movement opens the wheel; Esc or release in the centre cancels.
    - SVG wheel. The first ring holds fixed verbs only, plus conditional "Allow blocked…"; model text never appears on it (SPEC D10, v6.1).
    - **Explore…** opens a second ring built from the node's `next_moves` (label on the wedge, full instruction on hover; up to 5, extras trimmed from the end). Explore… is disabled when the node has none. The second-ring mechanism is generic, so T52 reuses it for Learn….
    - "Custom…" opens an inline text box.
    - Keyboard path: focus a node, Space opens, arrows move, Enter confirms, Esc cancels. (Changed 2026-12-02: Enter on a focused node selects it, so the panel stays reachable by keyboard; only Space opens the wheel, matching the panel footer "press Space".)
  - **Verify:** `npm test` (angle mapping, hold threshold, cancel, Explore… ring and its disabled state, keyboard)
  - **Files:** `F/wheel/wheel.tsx`, `F/wheel/use-hold-gesture.ts`, `F/wheel/wedges.ts`, `frontend/tests/wheel.test.ts`
  - **Deps:** T8 · **Size:** M

- [x] **T11: Steering wired + branching E2E** (built 2026-12-02; local E2E green 5×, CI not yet run: nothing pushed)
  - **Acceptance:**
    - Holding a waypoint opens the wheel; releasing on a wedge POSTs `/steer` and creates exactly one child, which streams in. Fixed verbs map to instruction templates. An Explore… direction is sent as `wedge: "explore"` with that direction's `instruction` (the server-side membership check comes in T51). Selecting a node highlights its root path and dims the rest. The steered node pulses while running.
    - `FE/branching.spec.ts` (uses T38's fixtures): first / second-a / second-b. The pending mark appears on the parent within 1 s of step admission, and the waypoint panel lists tool and blocked calls when the waypoint lands (success criterion 6). After a reload, after `backend.restart()`, and in a second browser context signed in as the same user, the tree is identical (success criterion 13).
  - **Verify:** `npm test` (path-highlight unit test) and `npm run test:e2e`; CI E2E job green.
  - **Files:** `F/graph/path-highlight.ts`, `F/app/session-page.tsx`, `frontend/tests/path-highlight.test.ts`, `FE/branching.spec.ts`
  - **Deps:** T9, T10 · **Size:** M

## Phase 8: v6: sources and known knowns

- [x] **T52: Wheel: Show source, Learn… and Explore… rings, direction order**
  - (deviation: Esc in an open second ring cancels the whole wheel))
  - **Acceptance:**
    - Six fixed wedges on the first ring (Deeper, Zoom out, Show source, Learn…, Explore…, Custom…), plus Allow blocked… only in repo sessions; no model moves on the first ring (SPEC v6.1).
    - The Explore… ring orders directions `unknown_prerequisite`, `goal`, `assumption`, `tangent`, clockwise from the top, at most 5.
    - Learn… opens a second ring: Simpler, Explain it back (text box, placeholder "Walk through how it works, step by step."), Quiz me, Challenge. The intake node has no wheel.
  - **Verify:** `npm test` (wedge list per source kind, first ring fixed-only, direction order and trimming, both second rings, keyboard path)
  - **Files:** `F/wheel/wedges.ts`, `F/wheel/wheel.tsx`, `frontend/tests/wheel.test.ts`
  - **Deps:** T11, T51 · **Size:** S

- [x] **T55: Waypoint panel v6 and the document top bar**
  - **Acceptance:**
    - Key points show basis badges (*in source ✓*, *in source ⚠ not verified*, *model's inference*); assumptions and open questions are separate lists; doc refs open the text viewer.
    - Quiz waypoints show an answer box per question and Submit (steers `quiz_answer`); grading waypoints show each verdict as passed / partial / failed with "graded by the model" and its refs.
    - Top bar for document sessions: `title · host` or the file name, the mode switch disabled with "No commands in document sessions", no share toggle; a knowledge-map toggle in every session.
  - **Verify:** `npm test` (badges, quiz submit body, verdict labels, document top bar)
  - **Files:** `F/panel/waypoint-panel.tsx`, `F/panel/quiz-form.tsx`, `F/panel/verdicts.tsx`, `F/app/top-bar.tsx`, `frontend/tests/panel-v6.test.ts`
  - **Deps:** T51, T54, T14 · **Size:** M
