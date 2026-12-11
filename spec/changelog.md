# Spec changelog

What changed in each approved version of [SPEC.md](../SPEC.md). History only; the slices hold the current design.

## What changed in v6.3 (2026-12-10)

**Sign in with Google (D7, D13):** Google OIDC is a second sign-in provider. Google-only users can open Link and Upload sessions. GitHub still grants all repo access. Accounts can link the other identity after explicit confirmation. Each provider id is set once.

**GitHub token loss:** GitHub-only users are signed out. Linked users stay signed in and can reconnect GitHub from Settings. Google tokens are discarded after verification.

**Phase 9:** T59–T64 cover the spec, identity schema, GitHub token gating, Google OIDC, linking and UI. Checkpoint I covers CI, real providers, the sketches and readability.

## v6.2 clarifications from Phase 8 (2026-12-08)

Behaviour clarified while building T39–T58; no new version, no new decision number.
- **sources.md:** the Link flow has no "Reading *title*…" step (the title exists only after extraction). `GET /document` returns `final_url` to the owner for "Open original". Session metadata gains `source_kind` and nullable `doc_title`, `doc_host` (host only), `doc_file_name`. A 422 body never echoes the input or its context. The fetcher also refuses `::/96` and `::ffff:0:0:0/96` (a tightening, accepted by the user).
- **claims.md:** Skip is not failure at question level (an unanswered question writes no event; verdicts for unanswered questions are dropped). One verdict per answered question. Coverage counts successful `read_file` and `read_section` calls only; the repo file list is capped at 500 with `truncated`.
- **steering.md:** Esc in an open second ring cancels the whole wheel.

## What changed in v6.2 (2026-12-08)

**Knowledge-only canvas (D9):** the canvas draws root, intake and waypoints. The harness still records error, tool and blocked nodes. The waypoint panel lists tool and blocked calls. A failed step surfaces as a persistent notice. Dismiss records an immutable row. `/steer` accepts only waypoint parents.

**Deviations from the interview:** Retry uses `POST /api/sessions/{id}/steps/{step_id}/retry`, which starts the new step and dismisses the original failure in one transaction. It uses the owner's current command mode. Intake and Overview offer Dismiss only until T48/T52. Quiz answers offer Dismiss only until Retry supports the `answers` field. Asking for a quiz is retryable if its stored parent is a waypoint.

## What changed in v6.1

**Explore… wedge (D24):** a sixth fixed wedge that opens a second ring of **directions**: 1–5 short questions the captain could steer toward next, chosen for the captain's goal and gaps. Standing on "How can I optimize my harness?", Explore… might offer *Prompt engineering*, *Context engineering*, *Tool design*, *Evals first?* Picking one steers it like any wedge. The model's next moves **move off the first ring into this one**, so the first ring is now six fixed verbs (seven with Allow blocked…) and never holds model text. D10 is revised. Directions are written by the same model call that writes the waypoint; no second model is added (see Open Question 16).

## What changed in v6

aHoy stops being only a codebase reader. It becomes a **steerable explainer for any bounded source**, built on the known/unknown framework:
1. **More kinds of source (D18):** a session reads one pinned source: a **GitHub repo** (as in v5.1), a **web page or paper URL** (HTML or PDF), or an **uploaded PDF**.
2. **Known knowns first (D19):** before any explanation, an **Intake** step reads the source and proposes the claims a reader needs. The captain marks each one *known*, *unsure* or *unknown*, adds their own, and states a goal. Only then is the **Overview** built, written for what the captain already knows.
3. **Epistemic status (D20):** every claim the captain holds and every key point the model makes carries a status. A captain's "I know this" is recorded as **declared**, never as **validated**. Key points are marked by whether the harness could verify them against the source.
4. **Checks on demand (D21):** a new **Learn…** wedge opens checks that can promote a declared claim to validated: *Explain it back* and *Quiz me*, plus *Challenge* and *Simpler*.
5. **Knowledge map (D22):** a 2×2 panel shows the claims on the selected node's path by quadrant. Unknown unknowns are shown the only honest way: as the parts of the source no node on this path has read yet.

D8, D14 and D15 are revised; D18–D23 are new. The step loop (no mid-step pauses), append-only nodes, path-only context, auth, authz for repo sessions, the sandbox and the gate are unchanged.

**Why.** Self-declared knowledge is weak evidence (R§3), and "I know how X works" claims are the most inflated kind (Rozenblit & Keil 2002). Being asked for a mechanistic explanation exposes those false knowns: people's self-ratings drop (Rozenblit & Keil 2002; Fernbach et al. 2013). Retrieval practice beats re-reading (Roediger & Karpicke 2006). Neither result shows that one passed check *proves* knowledge, so aHoy never promotes a claim on a single observation (In I14). The model's verbalized `confidence` is also weak evidence (R§3, point 5), so the harness's own checks against the source matter more than the model's label.

## What changed in v5

aHoy is now a **hosted, multi-user web app** instead of a local single-user tool. v5 adds:
- **Authentication:** sign in with GitHub, through a GitHub App (D13)
- **Authorization:** sessions are private to their owner and can be shared view-only (D14)
- **GitHub integration:** code is read from the user's GitHub repos at a pinned commit (D15)
- **Sandboxed shell:** every shell command runs in an isolated, network-less container (D16)
- **Storage:** Postgres replaces the per-session JSONL files (D17)

D2, D7 and D12 are revised. Everything about the step loop, the wheel, branching, the context builder and the readability contract is unchanged.

**v5.1 (same day), after architect + critic review:** a persisted `steps` table; three database roles with an admin bootstrap script; the GitHub install-redirect case and a refresh-token lock; repo access checked by numeric id plus installation; denylisted files stripped from snapshots and a per-command flag denylist in Safe mode; the Auto-mode overlay replaced by a tmpfs copy; snapshot leases, truncated-tree and on-disk size checks; SSE replay with per-step sequence ids; asynchronous session preparation; a private-repo acknowledgement route; mock sign-in and dev-origin rules; CI; owner can always delete; per-IP limit moved to the proxy. A second critic pass then fixed role grants, the bootstrap script format, Auto-mode write and exec permissions in `/work`, and SSE resume semantics.
