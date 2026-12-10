# Plan: Claims

Tasks for the claim store and status derivation, the Intake step, intake submission, checks and the knowledge map. Index, dependency graph and checkpoints: [plan.md](plan.md). Status and deviations: [build-status.md](build-status.md).

**Phase brief:** [SPEC.md](../SPEC.md) (core) + [spec/claims.md](../spec/claims.md), [spec/harness.md](../spec/harness.md) (wire models, target resolution).

Paths are relative to the repo root. `B` = `backend/src/ahoy`, `BT` = `backend/tests`, `F` = `frontend/src`, `FE` = `frontend/e2e`. Sizes and the definition of done: [plan.md → Task conventions](plan.md#task-conventions). Tasks are in build order.

## Phase 8: v6: sources and known knowns

- [x] **T42: Claim store and status derivation** ⚠
  - **Acceptance:**
    - `status.py` implements SPEC → Claims → Status derivation: only events whose node is on N's root path, ordered by `created_at`, rules 1–4 in order (`unassessed`, `challenged`, `validated` / `passed_once` counting passes after the last failed or partial check one per step, then the latest declaration). A status is never stored.
    - **Property test** (no new dependency: every sequence of the six event kinds up to length 6, spread over on-path and off-path nodes): exactly one rule matches, and the result depends only on on-path events.
    - `claims.py` + store: `alias_no` assigned as the session's maximum + 1 in the inserting transaction, retried on a unique violation (two concurrent inserts get distinct, stable numbers); key-point claims by insert-or-select on `(origin_node_id, key_point_index)` (two concurrent checks on one waypoint share one claim); claims on a path = claims whose `origin_node_id` is on it, with their on-path event ids.
    - Composite store calls, one transaction each: intake node + candidate claims; intake marks (events + `captain_added` claims) + set-once `goal`/`intake_submitted_at` (`WHERE intake_submitted_at IS NULL`, zero rows → conflict) + the Overview `steps` row; grading node + key-point claims + claim events.
  - **Verify:** `uv run pytest BT/test_status.py BT/test_claims_store.py`
  - **Files:** `B/epistemic/status.py`, `B/epistemic/claims.py`, `B/store/repo.py`, `BT/test_status.py`, `BT/test_claims_store.py`
  - **Deps:** T40 · **Size:** M

- [x] **T48: Intake step, intake node and recovery** ⚠
  - **Acceptance:**
    - A session reaching `ready` starts the Intake step (wedge `intake`, `parent_node_id` None, its nodes hang off the root node) instead of the Overview, for every source kind. It uses read tools only and ends in exactly one intake node (5–12 candidate claims) or one error node; the intake node and its candidate claim rows are written in one transaction (T42).
    - SSE gains the `intake` event: persisted, replayed, and it ends the stream like `waypoint` and `error`.
    - Recovery on server start: `queued`/`running` steps are marked `interrupted`; each `ready` session with no Intake step in `queued`, `running` or `done` and none created in the last 10 minutes gets one new Intake step (one automatic retry per restart).
    - The running limit from SPEC → Limits: Intake and Overview steps are never rejected for it; they wait as `queued`, queued steps do not count, and a queued step starts when the owner has fewer than 2 running steps and a global slot is free.
  - **Verify:** `uv run pytest BT/test_intake_step.py BT/test_limits.py` (ready → intake node; a failed Intake gives an error node; restart → exactly one new Intake step, a second restart within 10 minutes → none; at the running limit an Intake step is queued, not rejected)
  - **Files:** `B/harness/runner.py`, `B/harness/loop.py`, `B/harness/limits.py`, `BT/test_intake_step.py` (edits: `B/harness/events.py`, `BT/test_limits.py`)
  - **Deps:** T41, T42, T28 · **Size:** M

- [x] **T49: Intake submission and retries** ⚠
  - **Acceptance:**
    - `POST /api/sessions/{id}/intake` (owner only, daily quota checked first → 429 before any write) validates the body from SPEC → API (every `claim_id` an intake candidate of this session, at most once, else 422; ≤10 added claims of ≤300 characters; goal ≤300), writes one claim event per touched mark plus the added claims, sets `goal` and `intake_submitted_at` once, and starts exactly one Overview step whose context holds the marks (success criterion 16). An empty body is Skip and writes no events. A second submit, or a missing intake node, gets 409.
    - `POST …/intake/retry` and `POST …/overview/retry` (owner only, quota-checked) start a new step after the last one of that kind ended in error; 409 while one is live or done, and `/overview/retry` also before submission.
    - Failed Intake and Overview steps surface as failure notices. Both error-node parents get 422 `bad_parent` from `/steer`.
    - The new routes are in the authz sweep table.
    - An Overview step interrupted after `/intake` is retried by `/overview/retry` from the same marks; at the running limit the Overview step is queued, not rejected.
  - **Verify:** `uv run pytest BT/test_api_intake.py BT/test_authz_sweep.py`
  - **Files:** `B/api/intake.py`, `B/api/steer.py`, `BT/test_api_intake.py` (wiring: router in `B/app.py`, sweep rows)
  - **Deps:** T48, T50 · **Size:** S

- [x] **T51: Checks and claim events** ⚠
  - **Acceptance:**
    - `/steer` accepts the v6 wedges from SPEC → Steps and wedges; `explain_back` instructions are 1–2000 characters; `answers: [{question_id, text ≤2000}]` is required iff `wedge = quiz_answer`, and then the parent must be a quiz waypoint; `quiz_answer` gets the harness instruction "Grade the captain's answers.". `answers` is persisted on the step and the node's steer.
    - `explore` (SPEC v6.1): the instruction must equal the `instruction` of one of the parent waypoint's `next_moves`, else 422; a parent with no directions (an error node) also gets 422.
    - Target resolution: `quiz` targets are a parent key-point index or a frame alias; `explain_back` verdict targets likewise, with `question_id` empty; `quiz_answer` verdicts name a parent question and reuse its `claim_id`, with `target` empty. Aliases resolve only against `Step.frame_claim_ids`; a sibling-branch alias or an unknown target fails validation (one retry, then an error node).
    - The grading node, any new key-point claims and the `check_passed` / `check_partial` / `check_failed` events (actor `model_grader`) are written in one transaction. An unanswered quiz writes no events.
    - Path-only status (success criterion 17): a quiz pass in branch A leaves the claim `declared_known` in branch B's context; two passes on one path (a quiz, then a later check targeting the alias) give `validated`; a later failure gives `challenged`.
  - **Verify:** `uv run pytest BT/test_checks.py BT/test_api_steer.py` (incl. the `explore` 422 cases)
  - **Files:** `B/epistemic/checks.py`, `B/api/steer.py`, `B/harness/loop.py`, `BT/test_checks.py`
  - **Deps:** T50, T42 · **Size:** M

- [x] **T56: Knowledge map, claims and coverage** ⚠
  - **Acceptance:**
    - `GET /api/sessions/{id}/claims?node_id=` returns the claims on that node's path with their on-path status and on-path event ids only; a key-point claim from branch A is absent from branch B's response (success criterion 17, view half).
    - `GET /api/sessions/{id}/coverage?node_id=` returns the files or sections read by tool calls on that path and those not read, computed from the path's tool nodes.
    - The map panel for the selected node: known knowns (validated solid, passed once half-filled, declared hollow), known unknowns (unsure, unknown, challenged, open questions on the path), unknown knowns (assumptions on the path), unknown unknowns (coverage bar and unread list); every item links to its node.
  - **Verify:** `uv run pytest BT/test_api_claims.py BT/test_authz_sweep.py` and `npm test`
  - **Files:** `B/api/claims.py`, `B/api/coverage.py`, `F/map/knowledge-map.tsx`, `BT/test_api_claims.py`, `frontend/tests/map.test.ts`
  - **Deps:** T51, T47 · **Size:** M
