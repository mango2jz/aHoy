# Spec slice: Claims — intake, claims, checks, knowledge map

Part of [SPEC.md](../SPEC.md) (v6.2). Read the core first; this slice holds the known-knowns framework: the Intake step, claims and per-path status, checks and the knowledge map.
Decisions: D19, D20, D21, D22 · Plan: [tasks/claims.md](../tasks/claims.md) · Often read with: [harness.md](harness.md) (wire models, target resolution)

## User stories

- **US16 Intake:** After preparation, an intake node appears. Its panel lists 5–12 claims the source relies on or makes, each one sentence ("A hash map looks up a key in constant time on average"), not a topic ("hash maps"). For each I can pick **Known**, **Unsure** or **Unknown**. There is no default: a claim I leave untouched records nothing. I can add up to 10 claims of my own, each with its own mark, and write a one-line goal ("Understand why their method beats the baseline"). I submit once. **Skip** submits with nothing marked. Then the Overview is generated. If the Intake or the Overview step fails, the intake node offers **Retry**.
- **US17 Overview for me:** The Overview does not re-explain what I marked Known, gives a one-line refresher for Unsure claims, and turns my Unknown prerequisites into Explore… directions.
- **US18 Learn…:** The Learn… wedge opens a second ring with **Simpler**, **Explain it back**, **Quiz me** and **Challenge**.
  - *Explain it back* opens a text box. I write how the thing works in my words. The child waypoint critiques my explanation claim by claim.
  - *Quiz me* creates a child waypoint with 2–3 questions. I type my answers in its panel and submit, which steers a grading child.
  - *Challenge* creates a child that lists the assumptions this node rests on and what in the source (or missing from it) would make it wrong.
  - *Simpler* re-explains for a beginner, with an analogy (v5.1's Simpler wedge, moved into this ring).
- **US19 Knowledge map:** A toggle in the top bar opens a 2×2 panel for the selected node: my validated and declared known knowns, my known unknowns, the surfaced assumptions, and the unread parts of the source. Clicking an item jumps to the node it came from.

## Intake and Overview steps

**Intake and Overview steps: one live at a time, retry after failure.** These two steps start without a steer, so they need explicit rules:
- At most one Intake step per session may be `queued`, `running` or `done`: a partial unique index on `steps(session_id) WHERE wedge = 'intake' AND status IN ('queued', 'running', 'done')`. Likewise for `wedge = 'overview'`.
- On server start, recovery marks `queued` and `running` steps `interrupted` (see "Agent step"). Then each `ready` session that has **no** Intake step in `queued`, `running` or `done` and **no** Intake step created in the last 10 minutes gets one new Intake step. That is at most one automatic retry per restart, so a bad source cannot loop.
- T48/T52 add **Retry** to Intake and Overview failure notices. `POST /api/sessions/{id}/intake/retry` (owner only, quota-checked) starts a new Intake step. `POST /api/sessions/{id}/overview/retry` starts a new Overview step from the recorded marks. Both return 409 while a live step of that kind exists.
- Intake and Overview failure notices offer **Retry** (the dedicated `/intake/retry` and `/overview/retry` routes) and **Dismiss** to the owner. `/steer` requires a waypoint parent (422 `bad_parent`). The generic step retry route refuses the `intake` and `overview` wedges with 409 `retry_unsupported`.

## Claims (D20)

**Claims** are what the captain knows or doesn't. They come from three places:
- `intake_candidate`: proposed by the Intake step. The harness inserts one row per candidate when the intake node is written, in the same transaction.
- `captain_added`: typed by the captain at intake.
- `key_point`: created when a check targets a waypoint key point that is not yet a claim. There is exactly one claim per key point: a unique index on `claims(origin_node_id, key_point_index)`, and the harness does insert-or-select in the **same transaction** that writes the quiz or grading node. So two checks running at once on the same waypoint share one claim.

Once a claim exists, it is in the frame of every node below its origin, under its alias. A later check anywhere on that path can target it by alias. That is how a key-point claim collects observations from more than one step.

**Claim events** record everything that happens to a claim. Each event names the **node it belongs to**:

| Event | Node | Actor |
|---|---|---|
| `declared_known`, `declared_unsure`, `declared_unknown` | the intake node | captain |
| `check_passed`, `check_partial`, `check_failed` | the grading waypoint | `model_grader` |

**Status derivation**, for a claim seen from node N. Only claims whose origin node is on N's root path are seen at all. Take only the claim's events whose node is on N's root path, ordered by `created_at`, and apply these rules **in order**; the first that matches decides:

1. No events → `unassessed` (shown in no quadrant).
2. There is at least one check event, and the **latest** is `check_failed` or `check_partial` → `challenged` (Known unknown). Partial counts as not passed.
3. There is at least one check event, and the latest is `check_passed`. Count the passes after the most recent failed or partial check, one per step. Two or more → `validated` (Known known). One → `passed_once` (Known known, shown half-filled).
4. Otherwise (declarations only), the latest declaration decides: `declared_known` (Known known, shown hollow), `declared_unsure` or `declared_unknown` (Known unknown).

- The rules are total: every event sequence matches exactly one. A property test checks this over generated sequences.
- This keeps two invariants at once. **Append-only:** a status is never stored, only derived, so nothing is updated (In I10). **Path-only context:** a quiz passed in branch A is not on branch B's path, so B's context and B's map still show the claim as declared (In I11).
- **One pass of any kind is not enough for `validated`**, explain-back included. Two separate observations are needed, in line with knowledge tracing combining several observations (Corbett & Anderson 1994; In I14). The research shows explaining *exposes* false knowns (R§2.2); it does not show one passed explanation proves knowledge.
- **The grader is the model**, so `check_passed` is model judgment, not proof. The UI says "passed (graded by the model)". It is still stronger evidence than a self-declaration, and it is grounded: the grading step must cite the source for what a correct answer contains.

## Checks (D21)

- **Which claims a check targets.** *Quiz me* and *Explain it back* target the parent waypoint's key points (by index) and any claim in the frame (by alias) that the parent's key points restate or depend on. The harness resolves targets to `claim_id`s (see "Agent step").
- **Quiz questions** must be retrieval or diagnostic questions answerable from the source (R§3: retrieval beats re-reading). Yes/no questions are discouraged by the prompt.
- **Explain it back** asks the captain for the mechanism, never for reasons (Fernbach et al. 2013; In I4). The text box placeholder says "Walk through how it works, step by step."
- **Grading** produces one `ClaimVerdict` per targeted claim, with refs for what the correct answer is. The harness appends the claim events in the same transaction as the grading node.
- **Skip is not failure.** An unanswered quiz has no events. This holds per question too: a quiz question the captain left unanswered writes no claim event, and a verdict for an unanswered question id is dropped. A grading turn gives exactly one verdict per answered question (a second one for the same question is repaired, not stored).
- **Known limit: the grader can be injected.** Source text can try to talk the grader into "passed". The grading prompt treats the source as data like every prompt, and a pass is labelled "graded by the model", but this is not a defence. It is one more reason `validated` needs two passes.

## API

All `/api/*` rules from the core apply (cookie, `authorize`, CSRF).

| Method | Path | Purpose |
|---|---|---|
| `POST` | `/api/sessions/{id}/intake` | Owner only. `{marks: [{claim_id, mark: known\|unsure\|unknown}], added: [{text (≤300), mark}] (≤10), goal?: str (≤300)}`. Every `claim_id` must be an intake candidate of this session, at most once (else 422). Writes the claim events, sets `goal` and `intake_submitted_at`, starts the Overview step, returns `{step_id}`. 409 if already submitted or the intake node does not exist. An empty body is Skip |
| `POST` | `/api/sessions/{id}/intake/retry` | Owner only. A new Intake step after the last one ended in error. 409 while one is live or done |
| `POST` | `/api/sessions/{id}/overview/retry` | Owner only. A new Overview step from the recorded marks after the last one ended in error. 409 while one is live or done, or before intake submission |
| `GET` | `/api/sessions/{id}/claims?node_id=` | The claims on that node's path, each with its status derived on that path and the ids of its **on-path** events only. Powers the panel and the knowledge map |
| `GET` | `/api/sessions/{id}/coverage?node_id=` | Sections or files read by tool calls on that node's path, and those not read (the unknown-unknowns proxy). Computed from the path's tool nodes, with no table of its own. Only successful `read_file` and `read_section` calls count as read; shell `cat`/`search` do not. A repo's list of files is capped at 500 entries and the response sets `truncated` when it cuts |

## UI

- **Intake panel:** the source title and summary, then the claims as rows with a three-way toggle (Known / Unsure / Unknown, none selected) and a *load-bearing* marker. Only toggles the captain touched are sent. An "Add a claim" field (one sentence, with its own toggle; the placeholder shows a claim, not a topic), a goal field, **Start** and **Skip**. Before submission the intake node pulses gently; it is the only node. If the Intake or Overview step failed, the panel shows the reason and **Retry**.
- **Quiz waypoints:** an answer box per question and a Submit button (which steers `quiz_answer`). **Grading waypoints:** each verdict shows passed / partial / failed, "graded by the model", and the refs.
- **Knowledge map:** a 2×2 panel for the selected node. Known knowns (validated solid, passed once half-filled, declared hollow), known unknowns (unsure, unknown, challenged, and open questions on the path), unknown knowns (assumptions on the path), unknown unknowns (a coverage bar and the list of unread sections or files). Every item links to its node.

## Tests

- **Backend unit tests (pytest):**
  - **Status rules (property test):** for generated event sequences, exactly one rule matches, and the result depends only on on-path events
- **Backend integration tests (pytest, mock provider, `--github mock` / `respx`, real Postgres, `httpx.AsyncClient`):**
  - **Intake and Overview recovery:** a failed step records an error node and shows a notice with Retry and Dismiss. A restart during Intake starts exactly one automatic new Intake step, and a second restart within 10 minutes starts none. `/overview/retry` uses the same marks after an Overview failure or interruption. Both error-node parents get 422 `bad_parent` from `/steer`.
  - **Claims:** intake submit writes one event per touched mark and starts exactly one Overview; a second submit gets 409; Skip writes no events; a foreign or duplicated `claim_id` gets 422. A quiz pass in branch A leaves the claim `declared_known` in branch B's context **and** in branch B's `/claims` response. A key-point claim created in branch A does not appear in branch B's frame or `/claims` at all. Two concurrent quizzes on one waypoint create one claim per key point. A pass in a quiz below a waypoint plus a pass in a later check further down the path (targeting the alias) gives `validated`; a later failure gives `challenged`. `ahoy_app` cannot update or delete `claims` or `claim_events`
  - **Aliases:** two steps inserting claims at once get distinct, stable `alias_no` values
