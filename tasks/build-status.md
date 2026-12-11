# Build status

What was actually built, and how it differs from `SPEC.md` (core + `spec/` slices) and the plan files (`plan.md` and `<capability>.md`; `todo.md` until 2026-12-02). Read this before you start a task.

## Phase 1: Foundation (backend). Built and reviewed 2026-11-25

Done and reviewed: T33, T1, T31, T37, T12, T3, T19, T4, T36. Gate on 2026-11-25: 621 passed, 8 skipped; ruff, ruff format, mypy and `alembic check` clean.

Also done: T2 (real probe: union wire, default model `gemini-3.5-flash`; see plan.md) and T32 (first CI run on `main` green, 2026-11-25).

### Decisions and deviations

**Ownership and fixture**
- Subagents write all the Python, T5, T6 and T12 included (Open Question 1 → (a)).
- The fixture is a curated 58-file subset of speak-lab: TypeScript, tests run with `node --test`, no npm install. The sandbox image (T24) therefore needs Node 26, which is a sandbox-image change to confirm at T24. The denylist bait files (`.env`, `config/dev.pem`, `deploy/id_ed25519`, fake canaries) are not in the repo: `make_fixture_git.py` writes them from constants into the generated repo's first commit (user decision, 2026-11-25).

**Config**
- Settings load only the repo-root `.env` (2026-12-08: `backend/.env` and `backend/.env.example` were removed and their values merged into the root file).
- `AHOY_ENV` defaults to **`prod`** as a fail-safe. Unset means an https origin is required and the mock is refused.
- Some limit defaults were corrected to SPEC's values: cache 20 GB, git depth 20, 8 concurrent steps, 2 running steps per user.

**Provider (T2)**
- The SDK's `response_schema` rejects the discriminated union, and it rejects `dict[str, Any]` args in Developer API mode. So union mode sends the schema through `response_json_schema`, and flat mode uses `response_schema`. Both sit behind one `wire` switch.
- A tool turn without `why` is rejected.
- Each call has a 60 s HTTP timeout.
- Provider errors are raised `from None`, so the SDK cause, which holds the key in its headers, never ends up in the traceback.

**Path checks and read-only tools (T3)**
- **Denylist and `.git`:** the denylist match ignores case on every path component. A path containing a `.git` component is refused with the reason `git_dir`.
- **`read_file`:**
  - It returns at most 64 KiB, clips lines longer than 2000 characters, and counts them in `clipped_lines`.
  - A NUL byte anywhere in the file means binary, and the file is refused.
- **Search:**
  - The match is a literal string and case-sensitive.
  - rg runs with `--json`, so its binary-file warning lines can't corrupt the parse.
  - A hit is kept only if its file is a regular file and not binary.
  - Hits whose line text is not valid UTF-8 are dropped by rg. The Python fallback keeps them with replacement characters. This difference is accepted.
- **Calling convention:** the tools are synchronous, so T6 calls them through `asyncio.to_thread`. They raise `PathError` or `ToolError`.

**Gate (T12)**, beyond SPEC's flag table. Every item here fails closed.
- In Safe mode, git runs only `status`, `log`, `diff`, `show` and `blame`, even when the allowlist contains bare `git`.
- **Excludes:** 8 exclude pathspecs (`:(exclude,icase,glob)**/<p>` and `**/<p>/**`) are always appended to log, diff, show and status, even after the model's own `--`.
  - Cost: `git log --follow`, `git log -L`, `diff --no-index` and `git log f.py` without `--` all fail.
- **Extra blocks:**
  - rg `--hostname-bin` and tree `-R`
  - `--full-diff`
  - any git global option
  - abbreviated long options
  - a lone `&`, CR and NUL
- **Pre-authorization** works only in Safe mode, runs as `shell_cmd`, and never lifts the denylist. The runner (T24) must therefore accept `shell_cmd` in Safe mode.
- **Known gaps, accepted by SPEC:** Auto-mode names built at runtime, and history reads by raw blob hash.
- **Note for T24:** the image must not contain `gpg`, because `--show-signature` makes git run it.

**Domain models (T37)**
- `GraphNode` gained `error: str | None`, with the user's approval; SPEC was updated. A validator enforces two rules:
  - the root node, and only the root, has `step_id` None;
  - each node kind carries exactly its own payload.
- `REPLAYABLE_EVENT_TYPES` lists the node-bearing events: tool_done, blocked, waypoint and error.
- There are two steer models: `SteerRequest` is the API body and `Steer` is embedded in a node.
- T7 decides which `seq` the initial `status` event gets.

**GitHub clients and mock (T19)**
- Git fetches send `Authorization: Basic base64(x-access-token:<token>)` (SPEC updated). This has not been tried against real GitHub; check it at Checkpoint B.
- **Repos are id-based:** `RepoTarget` holds only `(id, installation_id)`. Each operation calls `GET /repositories/{id}` first and builds its URLs from the answer.
- **Installation tokens:** the reply must list exactly `[repo_id]`, or the token is refused.
- **Snapshots:**
  - Git runs with an allowlist environment, and hooks and fsmonitor are off.
  - Denylisted files and directories are deleted from the working tree and marked `skip-worktree`.
  - The tree is made read-only in Python.
  - The blobs stay in `.git/objects`. SPEC treats history as a guard, not a boundary.
- Rate limiting raises an error; it is never reported as "no access".
- Mock hooks: `revoke_access`/`restore_access`, `remove_from_installation`/`add_to_installation`, `rename_repo`, `set_tree_truncated`, `issue_code`.

**Database (T4)**
- **Column-level UPDATE grants** for `ahoy_app` (SPEC roles table updated). There is no UPDATE on `webhook_deliveries`.
- **No ON DELETE CASCADE** into sessions, steps or graph_nodes. Account deletion (T29) must call `purge_sessions` before it deletes the user.
- **Constraints:**
  - composite FKs keep a node's parent and step inside the same session;
  - a partial unique index allows one root per session;
  - CHECKs mirror the GraphNode validator;
  - JSONB payloads must be objects.
- **`purge_sessions`** first locks the rows with `FOR UPDATE`, which waits for running inserts. That needs `UPDATE(status)` on sessions for `ahoy_purge`. Its search path is `pg_catalog, public, pg_temp`.
- **New SPEC columns:** `github_tokens` gained `*_nonce` columns (12 bytes). `auth_sessions.id_hash` must be 32 bytes.
- **Connections:** PUBLIC CONNECT is revoked, and `ahoy_owner` has CREATEDB so the test conftest can recreate `ahoy_test`.
- **Migrations:** CHECK names need `op.f()` in later migrations. `env.py` reads only `MIGRATION_DATABASE_URL`.

**Store API and test conftest (T36)**
- `create_session` inserts the root node in the same transaction, and `append_node` refuses root nodes.
- Every timestamp comes from the database clock (`clock_timestamp()`).
- `start_step` moves a step from queued to running. `append_node` requires the step to be running.
- The conftest sets `AHOY_ENV=test` and rebuilds `ahoy_test` for each test session. Each test runs in a savepoint that is rolled back.
- DB tests skip when Postgres is down, unless `AHOY_REQUIRE_DB=1` is set (CI sets it).
- **Lock order:** every write locks the session row (`FOR KEY SHARE`) before the step. This removed a purge/write deadlock. `purge()` retries once on 40P01.
- **Branch rule:** a node's parent must be the step's `parent_node_id` (the root, for the Overview step) or a node of the same step.
- **Graph shape:** `CHECK parent_id IS DISTINCT FROM id`. `root_path` uses a `CYCLE` clause and raises on a cycle. `uq_steps_one_overview` allows one parentless step per session.
- **Transactions:** every store call commits, reads included. T6 must not keep other writes pending on a session it passes to the store.
- **Return shapes:** `create_session` returns `(Session, root GraphNode)` and takes `model=`. `close_step` and `mark_interrupted` return `(Step, GraphNode)`.

### Follow-ups for later phases
- The GitHub App key can be set as `GITHUB_APP_PRIVATE_KEY_FILE` (a path). T20's JWT code must read it through `Settings.github_app_private_key_value()`, never the raw field.
- Empty `NAME=` lines in `.env` count as unset (`env_ignore_empty`).
- ~~CLI hint when `AHOY_ENV` is unset~~ done in Phase 2 (F1).
- Optional: bump the actions in CI (checkout v7, setup-node v7, setup-uv v10).
- The Unicode-whitespace gap in the DB `error` CHECK is accepted; Pydantic catches it first.

## Phase 2: Identity and GitHub (backend). Built and reviewed 2026-11-25

Done and reviewed: T35, T23a (repo cache), T20, T21, T22, T25, T23b, F1 (CLI hint). Each ⚠ row had a separate Opus review with mutation checks; T22, T23a, T23b, T35 and T21 took a second review round. Gate: see the Checkpoint B list in plan.md.

### Decisions and deviations

**Auth core (T35)**
- Signatures: `sessions.start(request, db, user, tokens)` (303 to `/`); `deps.user_token(auth, db, user)`; `AuthState` lives at `app.state.auth` (`sessions.get_auth`). Call `store.auth.upsert_user` before `start`.
- AES-GCM AAD is `"<user_id>:access"` / `"<user_id>:refresh"`, so the two ciphertexts can't be swapped.
- Refresh: refused, expired, missing or undecryptable tokens → all of that user's sessions end, 401. Network, 5xx or rate limit → 503, session kept. The locked refresh+save runs as a shielded task with its own DB session (needs `AuthState.sessionmaker`); the save is retried once; the app drains `auth.tasks` (10 s) at shutdown.
- A random per-process `TOKEN_ENCRYPTION_KEY` is generated only with `--github mock` (dev/test). A malformed key fails at startup.
- `last_seen_at` is written at most once a minute; a steady-state request only reads. Expired rows are deleted on lookup. A 401 clears the cookie.

**Sign-in (T20)**
- Pre-auth cookie: `b64url(json).b64url(HMAC)`, keyed by `derive_subkey(TOKEN_ENCRYPTION_KEY, b"ahoy-preauth")`, strict canonical base64, 10 min. Every callback failure clears it. `GitHubAuthError` → 400, other GitHub errors → 503.
- The install bounce and rejected callbacks never touch the DB. Real GitHub requires `GITHUB_CLIENT_ID` and `GITHUB_APP_ID`.
- FastAPI 0.165 wraps included routers (`_IncludedRouter`): walk `route.original_router.routes` to enumerate routes.

**Security middleware and logging (T21)**
- Pure ASGI middleware outside `ServerErrorMiddleware` (`AhoyApp.build_middleware_stack`), so 500s get the headers. CSRF applies to every method except GET/HEAD/OPTIONS; exactly one `Origin` == `APP_ORIGIN` and exactly one `X-Ahoy-CSRF: 1`; only `/webhooks/github` is exempt. WebSockets are refused (1008).
- `APP_ORIGIN` must be exactly `scheme://host[:port]`. `TRUSTED_PROXY_IPS="*"` is refused in prod. uvicorn runs with `proxy_headers=False, access_log=False`.
- Redaction wraps `logging.Logger.makeRecord` process-wide (reload-safe sentinel), plus logger and handler filters. It covers `extra=` fields, dict/JSON cookie and Authorization forms, exception chains and stack info. A record whose redaction fails becomes `<unloggable record redacted>`; a log call never raises. `raiseExceptions=False` in prod. Request log: user id, method, route template (`<unmatched>` otherwise), status, latency.

**Authorization (T22)**
- Order: missing → 404; owner + DELETE → allowed without a repo check; non-owner on an unshared session → 404 with zero GitHub calls; repo access (owner and shared viewers) → none = 404; non-owner with access + a write action → 403 (SPEC updated).
- `AccessCache` key `(user_id, repo_id, installation_id)`, 300 s, caches True and False, `GitHubError` → 503 never cached. Per-key ordering: a check stores only if it started after the key's last stored answer or invalidation, so an older check can't overwrite a fresh re-check or outlive an invalidation. `invalidate`, `invalidate_user`, `invalidate_installation`; `fresh=True` for SSE re-checks. Single-flight, bounded at 10k. `check_repo_access(auth, db, user, repo_id, installation_id)` shares the cache with `has_repo_access`.
- `can_mint_for`: only 403/404/422 mean "no"; a 401 (App JWT refused) raises → 503.
- Sweep: any `/api/` route with a path parameter (any method, any converter) needs a `SWEEP_TABLE` entry; parameters are filled by name (`id`/`session_id`, `step_id`, `node_id`), and an unknown name fails with "add a fill rule".
- CI runs the authz 100%-branch command as its own step.

**Repo cache (T23a)**
- `RepoCache.lease(repo_id, sha, fetch)`: `fetch(tmp)` gets an empty temp sibling and must mint a fresh installation token itself. Single-flight, atomic rename, LRU eviction skips leased entries, an evicted or externally deleted snapshot is re-fetched, an unindexed final dir is adopted. Releasing the last lease schedules eviction in the background; `drain()` waits for it (call at shutdown). `size_of` is apparent bytes including `.git`.

**Sessions API (T23b)**
- Refs: the default branch or an exact existing branch/tag name is accepted; anything else GitHub resolves must be reachable from the default branch, else 422 `ref_not_on_default_branch` (SPEC updated). The fork-commit spike against real GitHub is still open (Checkpoint B).
- Other 422 reasons: `bad_ref`, `ref_not_found`, `tree_truncated`, `too_many_files`, `repo_too_large`. 404 `repo_not_found`; 409 `private_repo_notice_required`. Clients key off `detail.reason`.
- `status_reason` values: `snapshot_fetch_failed`, `github_rate_limited`, `github_unavailable`, `internal_error`, `snapshot_too_large`, `interrupted`. Status writes from preparation are conditional on `preparing`. Startup marks leftover `preparing` sessions failed (single instance assumed).
- Visibility and default branch come from GitHub by repo id at creation; the 60 s listing supplies only `installation_id`. 200 MB = 200 MiB. The binary list is wider than SPEC's examples (media, pdf, objects, `.min.css`, `.svg`).
- `/api/me` gained `private_repo_notice_ack: bool`; the ack keeps the first timestamp. `SessionOut.owner` is the owner's login.
- `GET /api/sessions` fails with 503 if any access check hits a GitHub error (never read as "no access").

**Webhooks (T25)**
- Signature checked before any parsing; 5 MB body cap; no secret configured → always 401. The delivery is recorded in the same transaction as its DB effects; ignored events and 400s are not recorded. Installation deleted/suspend → `invalidate_installation` + listed repos. Every installation event clears the repo listings; revoke deletes tokens and all auth sessions and drops that user's cache and listing. The route is not in OpenAPI.

**Tests**
- Each pytest run uses its own database `ahoy_test_<pid>` (or `AHOY_TEST_DB_NAME`, which must match `*_test` / `*_test_<n>`), dropped at the end; stale ones from dead pids are dropped at start. Unique only within one machine. Shared fixtures in `conftest.py`: `SameSession`, `sign_up`, `make_session`.

### Checkpoint B
Passed with mocks only; **no real-GitHub test yet**. The user deferred every real-GitHub check (sign-in, repo listing, session reaching `ready`, the `x-access-token` git fetch, the install screen's permissions, and the fork-commit spike) to Checkpoint C, after Phase 3 and the frontend. `backend/.env` holds the real dev App and was validated (settings, key, `.pem`, DB at head). It has `APP_ORIGIN=http://127.0.0.1:4317` for now; switch it to 5173 once Vite runs.

### Follow-ups for later phases
- **T7:** start the Overview in `Preparer.prepare` once `ready`; steps re-lease snapshots through `app.state.repo_cache`; SSE re-checks use `fresh=True`. Add new id routes to `SWEEP_TABLE`.
- **T28:** the session limit goes in `create_session` after the 409 check.
- **T26:** read `detail.reason` for 422s; `private_repo_notice_ack` is on `/api/me`.
- Accepted, low: while GitHub is down a stranger gets 503 instead of 404 for a shared session id; a listing started before a webhook clear can still be stored (60 s bound); a running git fetch outlives shutdown (temp dir cleaned at next start).
- Efficiency: one session create mints up to 5 installation tokens; consider sharing one per request. Take the SHA from the `git/ref` response to close the branch-name-vs-SHA-prefix corner.
- `webhook_deliveries` is never pruned.
- The mock's `show-ref --verify` exactness has no test.

## Phase 3: First steer, end to end. Built and reviewed 2026-11-26 (Checkpoint C pending)

All Phase 3 tasks built and reviewed: T5, T6, T7, T8, T9 (a+b), T26, T34, T38. Final gate: backend 1096 passed / 8 skipped, ruff + mypy clean, authz coverage 100%; frontend 80 unit tests; E2E 11 passed + 1 fixme (`phase3.spec.ts` 3b: the page doesn't follow steps started elsewhere; re-enable with the Phase 4 wheel).

### Decisions and deviations
- **T5 context builder (`harness/context.py`).** Data blocks are `<<<KIND id=H>>>…<<<end KIND id=H>>>` with H = the first 32 hex digits of sha256(text). Repo map: chars/4 budget, header counts toward it, deepest directories collapse first, at most 20 submodule names, control characters in names escaped, rendered without recursion. Route so far: waypoints only; the last 5 in full, older ones as title + steer + summary; a steered error node is shown as data, earlier error nodes are dropped. Tool and blocked calls are replayed without `why`. `build_messages` raises `ValueError` on a broken root path or mixed-step node lists.
- **T6 step loop (`harness/loop.py`, `harness/events.py`).**
  - Seq scheme (no schema change): the k-th node of a step has seq 2k, its `tool_started` 2k-1; `queued` and `status` have seq 0.
  - `replay_then_live(step_id, last_seq, *, session_id, load_status, load_nodes)`: two more keyword arguments than planned, so the channel is registered before any DB read and the status is read before the nodes. Waypoint and error events always pass the dedupe and end the stream.
  - Final nodes go through the new `store.close_step_at_tip`: one transaction, parent = the step's latest node, else its parent, else the root; returns k for the seq. A step whose `start_step` is refused is never closed by that run.
  - `shell` turns become `blocked` nodes ("shell is not available yet") until T13.
  - **SPEC deviation (user-approved):** `CodeRef.valid: bool = True`, set by the harness after checking the ref against the snapshot; left out of the schema sent to Gemini.
  - **Waypoint validation:** only Pydantic and non-empty fields are rejected (SPEC wording). Key points are trimmed to 5 and next moves to 4; titles over 8 words and summaries over 150 are accepted with a count-only warning. Watch real Gemini output at Checkpoint C.
- **T9a files API.** `.git` paths answer 404 like missing or outside paths; denylisted names answer 403 (checked on the name, so a missing `.env` also gives 403). The GitHub link ends at the last returned line. A snapshot fetch failure gives 503 `snapshot_unavailable`. `tools.fs` gained `BinaryFileError` and `RangeError` (subclasses of `ToolError`); for an empty file only `start_line=1` is valid. The lease is held until the read thread ends, even on cancel.
- **T8/T26 frontend.** `ApiError.reason` is the string detail itself, or `detail.reason` (the backend sends 409/404 as strings and 422s as `{reason}`). **SPEC deviation:** the repo picker has a free-text "branch, tag or SHA" field prefilled with the default branch instead of a branch dropdown (no branch-list API). The session list shows `created_at` (no last-activity field). Avatars render as initials, because CSP `img-src 'self' data:` blocks GitHub avatar URLs. Markdown: no raw HTML, safe `rel`/`target` on every link, remote images become links.
- **T38 E2E.** Backend on 4318, Vite on 5174, database `ahoy_e2e` (the name must match `*_e2e`), so the dev backend on 4317 is never touched. The child gets an explicit env with `AHOY_NO_ENV_FILE=1`, a new backend flag that turns off all `.env` loading (alembic too). The setup signals only a pid it has verified as its own `ahoy serve --port 4318`, and refuses to start if the port is taken. Logs go to `$TMPDIR/ahoy-e2e-4318/`.
- **T7 steer API + SSE (`api/steer.py`, `api/events.py`, `harness/runner.py`).**
  - `StepRunner` on `app.state.runner`: one task per step (a second submit is ignored); it holds the snapshot lease for the whole `run_step`; `cancel_session` cancels, awaits and closes the session's streams; `shutdown` closes every running step with one error node; `recover` at startup marks queued/running steps interrupted.
  - Startup `recover()` also starts a missing Overview for every `ready` session without one (crash between `ready` and the Overview insert); `uq_steps_one_overview` refuses doubles. Single dispatch = one live task per step + `start_step` accepting only `queued`.
  - The Overview starts only when the conditional `finish_preparing` applied: wedge `overview`, instruction "Give an overview of this repo: what it is, its main parts, and where to start reading." (my wording; SPEC had none).
  - Steer body is the existing `SteerRequest` (instruction stripped, 1..2000 chars). Parent must be a waypoint or error node of this session, else 422 `bad_parent` (same body for root, other session, missing). Session not ready: 409 `session_not_ready`.
  - Events use `Action.SUBSCRIBE`. SSE `id` of `status`/`queued` is the resume cursor (Last-Event-ID or the highest seq sent), so a reconnect never replays from 0; their JSON `seq` stays 0. Bad Last-Event-ID → 0, clamp 10**9. Re-check every 60 s with `fresh=True`: 401/403/404 close the stream, 503 keeps it open.
  - `GET /api/sessions/{id}` returns `SessionDetail` (+ `nodes`, `steps`). New dependency `sse-starlette` (planned Tech Stack).
  - Mock provider: every step under `--provider mock` runs `demo_script()` (one `list_dir`, then a "Mock answer" waypoint).
  - Follow-ups: **T29** delete must `await runner.cancel_session(id)` before purge. **T28** adds `MAX_CONCURRENT_STEPS`/FIFO (today every admitted step runs at once). The `queued` event is published before anyone can subscribe; clients rely on `status`. Each Gemini step records the user's `settings.model`, but the client always calls `settings.gemini_model`; settle when per-user models arrive.
  - Follow-ups from review: **Phase 4 (wheel)** cap `wedge` and `allow_command` length (API shape, so ask first; `instruction` is already 1..2000). **T28** a per-user cap on open streams (each stream makes 2 fresh GitHub calls a minute). A logged-out viewer's open stream ends only at the 60 s repo re-check (SPEC only requires share-off and delete). `recover()` assumes a single server process. `SessionDetail` has no size cap and shows internal user ids (`steered_by`). **T29** delete: `cancel_session`, block new admits, then purge.
- **T34 graph view.** Cytoscape + fcose, node grab off. New nodes start next to their parent and existing nodes are pinned (`fixedNodeConstraint`). The steered node's border pulses while its step runs (static with `prefers-reduced-motion`); "Queued" is a label. `useStep` listens per event type, dedupes seq > 0, closes on the final event or a closed status, and leaves mid-step reconnects to EventSource. The session page polls every 1 s while preparing; 404 shows "Session not found.", 503 a Retry. Under the canvas is a collapsible "Nodes" list of buttons (and a hidden aria-live region), used by keyboard users and the E2E specs. Not yet checked in a real browser: pulse, pinning, dim/highlight look.
- **T9b side panel.** Waypoint panel (lazy, safe Markdown), tool/blocked panel, error text, root info. Invalid code refs show ⚠ and are not clickable. Code viewer (lazy): shiki core + JS regex engine + github-light, ~20 grammars each in its own lazy chunk, tokens rendered as React spans (no `dangerouslySetInnerHTML` anywhere). It fetches the cited range ±5 lines (span ≤500); "Open on GitHub" keeps the server URL and points the fragment at the cited lines. An error boundary wraps each lazy part. Main chunk 808 kB (cytoscape); markdown 120 kB and shiki 150 kB are lazy.
- **T26.** `e2e/signin.spec.ts` runs the whole flow through the UI: signed-out redirect, sign in (mock), pick `fixture/demo`, private notice, Overview, sign out → `/api/me` 401, session listed after signing in again.
- **E2E findings fixed.** Sign-in (`complete_sign_in`, real and mock) now clears the user's AccessCache entries (stamp-guarded, so an in-flight old check can't write back) and their 60 s repo listing. Mock GitHub user tokens are stateless and HMAC-signed, so they survive a restart; revocations and spent refresh tokens are in-memory only (mock).
  - Follow-up: `RepoListCache` has no stamp guard, so a listing request that started before an invalidation can store its old result for up to 60 s.

### Checkpoint C
Waiting for the human: real GitHub + real Gemini, plus the Checkpoint B items carried over (see plan.md → Checkpoint C).

## Phase 4: Steering and branching (+ design system). Built and reviewed 2026-12-02 (Checkpoint D pending)

Done and reviewed: T10, T11, plus orchestrator rows for the design system (the user decided every screen must obey `DESIGN.md`). Rows: 4.1 tokens + self-hosted fonts, 4.2 wheel logic, 4.3 wheel SVG, 4.4 chart restyle + route highlight, 4.5 steering wired (⚠, two Opus review rounds), 4.6 `e2e/branching.spec.ts`, 4.7 steer field caps, 4.8 every screen restyled, 4.9 visual polish, 4.10 repo picker as the `start.html` panel. Gate: backend 1104 passed / 8 skipped, ruff + mypy clean; frontend 150 unit tests, typecheck + lint clean; E2E 19 passed (5 consecutive green runs of the full suite; max criterion-6 delay 49 ms). CI not run (nothing pushed).

### Decisions and deviations
- **Design system.** `F/app/tokens.css` holds every DESIGN.md token; app CSS uses variables only (named size tokens for DESIGN.md's fixed sizes: `--h-top-bar`, `--w-panel`, `--gutter-code`, `--size-icon-btn`, `--fs-kbd`, `--w-newpanel`). Fonts are self-hosted variable woff2 in `frontend/public/fonts/` with `OFL.txt` (Next from `googlefonts/atkinson-hyperlegible-next`; Mono converted to woff2 from the `google/fonts` TTF). CSP unchanged (`default-src 'self'` covers fonts). `button.primary` is ink, not blue (cobalt is reserved for the route). Shiki uses a CSS-variables theme mapped to the syntax tokens; finer token kinds flatten to ink.
- **DESIGN.md updated first** (2026-12-02): the wheel's first ring holds fixed verbs only; model directions live in the Explore… outer ring (SPEC v6.1). `design/sketch/chart.js` still shows the old north-arc moves; DESIGN.md wins.
- **Wheel.** Slots clockwise: Deeper N, Explore… NE, Show code E, Simpler SE, Zoom out S, Custom… SW, Allow blocked… W (hidden until T15; its placeholder body is never sent while hidden), NW empty. Wedge ids `deeper / explore / show_code / simpler / zoom_out / custom`; fixed instruction templates live in `F/wheel/wedges.ts`. The Explore… ring opens after 250 ms resting on Explore… or on crossing its outer edge; up to 5 directions in server order (`target` ordering comes with T41/T52). The dial is clamped on screen (272 px margin with directions, 180 without); a release before the pointer has moved 6 px always cancels. Held Space/Enter auto-repeat never picks a wedge.
- **Keyboard (deviation from T10's wording):** on a focused node row, **Space** opens the wheel and **Enter** selects the node, so the reading panel stays reachable by keyboard. T10 updated.
- **Steer API (approved API change):** `SteerRequest.wedge` 1..32 `^[a-z_]+$`, `allow_command` ≤2000. The body field is `parent_id`.
- **One Number Rule:** `stepNumbers(nodes)` in `F/graph/to-elements.ts` is the only source of step numbers: each step's final node (waypoint or error) by `created_at`. The chart, path trail, panel, wheel hint and footer use it. The figure key's waypoint count excludes the root.
- **Chart.** Cytoscape styles read the tokens once (oklch converted to rgb, a documented fallback map for tests). Labels are single-font, so chart step numbers are sans, not mono (accepted deviation). Root is labelled "Start". No unread ring (no data). Tool dots are placed by fcose, not evenly along the branch. Fit zoom is capped at 1 so marks keep the sketch's screen scale.
- **Session page.** Follows every open step (one EventSource per step id, never reopened); re-fetches `GET /api/sessions/{id}` every 3 s while visible and ready (fetch at once on becoming visible), which also picks up steps started elsewhere (E2E 3b re-enabled). An unchanged poll returns the same state, so Cytoscape is not touched; a terminal status from the poll wins over a stale live `running`. Owner check via `/api/me` (one extra fetch); viewers get no wheel; the avatar shows the signed-in login. Steer errors show inline (`.steer-error`).
- **Test hooks:** `li[data-node-id]` in the node list; `window.__ahoyNodePos(id)` only in non-production builds (verified absent from the prod bundle).
- **Screens.** Sign-in and home have no sketch; derived from DESIGN.md. The repo picker is the `start.html` right-hand panel (flat, no scrim); "Create session" is now "Open repo". Not built (no backend support): the first-question box, per-repo descriptions, the branch dropdown (free-text field kept). The keyboard "Nodes (N)" list stays docked under the canvas where the sketch has the inset strip, until that strip exists. The error panel lacks "What failed" / "What you can do"; the invalid-ref line has no line count.
- **E2E.** Criterion 6 is measured on the Graph-nodes list row (same React commit as the canvas dot). Criterion 13 compares UI id/kind sets and the API's `(id, parent_id, kind)`. Only one Playwright run at a time: parallel runs collide on port 5174 and database `ahoy_e2e`.

### Follow-ups
- **Done (row 4.11, user-approved API change, Opus-reviewed):** `GET /api/sessions/{id}` sends a strong `ETag` (first 32 hex of sha256 over the exact body bytes), `Cache-Control: private, no-cache` and `Vary: Cookie`; a matching `If-None-Match` (lists, `*`, `W/` compared weakly) gives a bodiless 304. `authorize()` runs first, so a revoked viewer with a valid tag gets 404. The body is now serialized via `JSONResponse(model_dump(mode="json"))`. The frontend's `api.getIfChanged` (`cache: 'no-store'`) keeps one ETag per session; a 304 skips the merge and causes no re-render. Accepted nits: HEAD answers 405 (app-wide), an empty list element in `If-None-Match` is treated as malformed (costs a 200, never a wrong 304), and 404/401 carry no `Cache-Control`. Gate: backend 1107 passed / 8 skipped, frontend 152, E2E 19.
- Visual polish left: wheel hint/footer are checked in unit tests and screenshots, but the pulse on two nodes at once and the Explore… ring have not been seen in a real browser with real directions (the mock waypoint has one next move).
- T15 wires Allow blocked… (replace the wheel's placeholder body). T52 renames Show code → Show source and adds Learn….
- **Done (2026-12-02, Phase 4 follow-ups, plan `.omc/plans/phase4-followups.md`):** DESIGN.md first (Narrow window, Hold ring, Dragging). Nodes are draggable (root/waypoint/error/blocked; tool dots are not; locked while the wheel is open; positions last for the open page only); fcose counts labels (`nodeDimensionsIncludeLabels`). Hold ring ported from `main.html` (`useHoldGesture` gained `onStart` and `HOLD_MS`); Cytoscape's grey `:active` box is off. Below 1100px the reading panel is a sheet toggled from the top bar (`#reading-panel`, `inert` when hidden, Esc closes); page min-width 960 → 360; the canvas resizes with its container (ResizeObserver). The panel's `.scroll` is focusable. The full-circle Explore… ring was dropped by the user. Tests: 158 unit, 21 E2E (new `e2e/followups.spec.ts`).

## Phase 5: Sandbox, shell and command modes. Built and reviewed 2026-12-02 (Checkpoint E pending)

Done and reviewed: T24, T13, T14, T15 (plan `.omc/plans/phase5.md`, rows 5.1–5.6). Each ⚠ row (T24, T13, T15 back half) had a separate Opus review with mutation checks; T24 took two rounds, T13 a fix round re-checked in the T15 review. Gate: backend 1292 passed / 8 skipped / 23 deselected (the `-m sandbox` suite, 23 passed on runc), ruff + mypy clean, authz coverage 100%; frontend 186 unit tests, typecheck + lint clean; E2E 32 passed (new `e2e/modes.spec.ts`, `e2e/blocked.spec.ts`). **Not yet run:** the CI `sandbox` job on `runsc` (nothing pushed), so success criterion 11 is open and T24 stays unticked.

### Decisions and deviations
- **User decisions (defaults accepted 2026-12-02):** D1 the allowlist is any subset of `DEFAULT_SAFE_ALLOWLIST` (spec updated); D2 Shift+Tab cycles the mode only when the keydown target is `body` or `.graph-canvas` and never while the wheel is open (spec updated); D3 a runner failure is a `tool` node with an error text, so "N blocked" counts only policy blocks; D4 an escalated command in Safe mode runs in the read-only `/repo`; D5 after a timeout or limit kill the step's sandbox stays dead (`step_sandbox_ended`).
- **Runner (T24, `B/runner/`, `B/sandbox/runner_client.py`, `runner/Dockerfile`).** NDJSON over a Unix socket (dir 0700, socket 0600); a second runner on a live socket is refused. `snapshot_id = <repo_id>/<40-hex sha>` (RepoCache's layout), checked by regex, lstat and realpath under `REPO_CACHE_DIR`. Flags beyond SPEC: `--memory-swap 1g`, `--rm`, `--log-driver none`, `--pull never`, `nosuid,nodev` tmpfs, `--mount …,readonly`, main process `sleep 600` (a container dies by itself if the runner is gone); every exec passes `--user 65534:65534` and `env -i`; commands run under `timeout --signal=KILL`. Image: `debian:trixie-slim` + the `node` binary from `node:26-trixie-slim`, both pinned by digest; no gpg, no curl; **no image `USER`** (removed so a `docker inspect` test proves the runner passes `--user`). Labels `ahoy-sandbox=1`, `ahoy-step=<id>`, `ahoy-runner=<instance>` (12 hex of sha256 of the socket realpath, or `AHOY_RUNNER_INSTANCE`, which must be unique per host); startup cleanup removes only its own instance's containers. start/end share a per-step lock; ended ids are tombstoned (last 4096, in memory; step ids are never reused). Read-only `start_step` → `mode_forbids_shell`, no container. `START_WORST_CASE_S` = 270 s; the client waits 300 s, the shell tool 305 s. `RunnerTimeout(RunnerUnavailable)` = request sent, outcome unknown (anything but a parsed `ok:false`). New setting `AHOY_SANDBOX_IMAGE` (default `ahoy-sandbox:local`); pytest marker `sandbox`, deselected by default.
- **CI.** `sandbox` job installs gVisor **20261102.0** from the official tarball (`sha512sum -c` from the same bucket: integrity, not authenticity), `runsc install`, reload Docker, `hello-world` smoke test, then `-m sandbox` with `AHOY_SANDBOX_RUNTIME=runsc`. The E2E job builds the image and uses runc; `e2e/runner.ts` starts and stops the E2E runner (own pid only).
- **Shell tool (T13, `B/tools/shell.py`).** Accepted signature change: `StepSandbox` (client, step, snapshot, mode) + `run_shell(sandbox, decision)` instead of the planned multi-argument `run_shell`. `start_step` is lazy (first run decision); `end_step` runs from `run_step`'s `finally`, shielded and strongly referenced, also after a cancelled or timed-out start. The model's copy is capped at 300 lines / 24 KB **including** the marker and the status notes (timeout, kill, 1 MB), which are always kept; the node keeps up to 1 MB. NUL and lone surrogates are cleaned in node args, outputs and `tool_started` events. No local-subprocess path exists; with `RUNNER_SOCKET` unset every shell call reports the sandbox unavailable. Mock provider: `[[shell: <cmd>]]` in an instruction issues that shell call; an `allow_blocked` step issues its `allow_command`.
- **Settings (T14).** `GET`/`PUT /api/me/settings` return `SettingsView` (= `UserSettings` + `allowed_models` + `default_allowlist`; API shape extended, PUT body unchanged). 422 reasons `bad_model`, `bad_allowlist`; an unchanged stored model or allowlist that is no longer allowed is accepted, so a mode switch never fails on it. Settings page at `/settings` (from the avatar menu) derives from `settings.html`; D1 replaces the sketch's free-text Add with "Add back" / "Reset to default"; "Sessions I can no longer open" and "Delete my account" wait for T29. Top bar: `owner/repo @ sha`, mode switch (owner only, a radio group), "Remote: Gemini", model id; below 1100px the label, hint and model are hidden. "N blocked" is a second chart label line (Cytoscape cannot draw the sketch's pill; adds to the sans-in-chart deviation) and a slate slashed pill with a mono number in the panel.
- **Allow blocked… (T15).** Wheel W slot, owner only, Safe mode only, only on a waypoint whose own step has blocked nodes; one command sends at once, several open a chooser (mono rows, `pre-wrap`, max-height 40vh); commands over 2000 chars are left out. The server authorizes with `Action.ALLOW_BLOCKED`, accepts only an exact blocked command of the parent waypoint's own step (else 422 `bad_allow_command`; `allow_command` on any other wedge is 422) and writes the instruction itself, with the command in a data block. The approved command is used up before its run; a second identical call is gated again. **`approved_by` is on the tool node only** (no steps column: `steered_by` + `allow_command` already identify it; no schema change).

### Follow-ups
- **First runsc CI run (2026-12-04, run 47120945362): 21/23.** Under gVisor a pids or memory limit hit takes down the whole sandbox: `docker exec` exits 128 (`containerManager.WaitPID failed: EOF`), the fork error is ENOMEM, and `docker inspect` can still say running. Fix: `Docker.responds()` runs `true` in the container; the runner probes it for exit ≥126 when inspect says running, so the step is marked killed (D5). Fork-bomb test now accepts "Cannot allocate memory" or a killed step. New unit test `test_sandbox_dead_while_docker_still_says_running`; runc suite 23/23, backend 1341 passed. Re-run on runsc pending.
- Checkpoint E: push and get the `sandbox` (runsc) job green; adjust any `/proc`-based check gVisor reports differently. Then tick T24 and criterion 11.
- Checkpoint E manual: in Safe mode, "run the tests" on the fixture is blocked, then Allow blocked… runs it (D4: `/repo` is read-only; if `node --test` needs to write, revisit D4).
- UI gaps seen in E2E (not Phase 5 regressions): the keyboard-opened wheel is not anchored on the node; a stray "a" before "Session chart" in the legend; the waypoint panel lacks `blocked.html`'s "Blocked command / Why blocked" block; the two-command chooser is unit-tested only (the mock makes one shell call per step); top bar below 800px untested.
- Accepted nits: shell `command` has no length cap (a >2000-char blocked command cannot be escalated); the server instruction can exceed 2000 chars (Text column, fine); status notes are detected by suffix; a `run` racing `end_step` returns `killed` with Docker's text; `prepare_socket_path` is called twice; the runner's fake-server tests print a rare `PytestUnraisableExceptionWarning`; whole-object last-write-wins on concurrent settings PUTs; hard-coded px values in the new CSS mirror `sketch.css`.
- Never mutation-test `--pids-limit` on a shared Docker (a fork bomb container could not be killed until its `sleep 600` ended).

## Phase 6: Multi-user. Built and reviewed 2026-12-03 (Checkpoint F pending)

Done and reviewed: T27, T28, T29 (plan `.omc/plans/phase6.md`, rows 6.1–6.8). Each ⚠ row (6.1 sharing, 6.2 deletion, 6.3 limits/queue) had its own Opus review with mutation checks; `harness/events.py` took two extra review rounds. Gate: backend 1340 passed / 8 skipped / 23 deselected, ruff + mypy clean, authz coverage 100%; frontend 197 unit tests, typecheck + lint clean; E2E 38 passed, twice in a row (new `e2e/sharing.spec.ts`, `e2e/deletion.spec.ts`). CI not run (nothing pushed).

### Decisions and deviations
- **User decisions (2026-12-03):** P1 a captain steer gets 429 `running_limit` when the owner's running steps + queued captain steps ≥ `USER_MAX_RUNNING_STEPS` (queued Overview steps never count; "captain" = `parent_node_id IS NOT NULL`); P2 the daily count is the user's `steps` rows since 00:00 UTC by the DB clock, so purging sessions frees quota (accepted); P3 in-process FIFO queue by `(created_at, id)`, a step whose owner is at the limit or whose session is being deleted is skipped, not head-of-line blocking (single process); P4 unsharing closes only viewers' streams; P5 `confirm_login` is compared case-insensitively, no trim; P6 delete UI only in Settings.
- **Sharing (T27).** `PUT /api/sessions/{id}/sharing` (`B/api/sharing.py`), body `{shared: StrictBool}` (extra fields 422) → 200 `SessionOut`. Turning off commits, then `bus.close_session_streams(id, keep_user=owner)`. The document-session 422 `sharing_not_supported` waits for T46.
- **Live-view revocation (`harness/events.py`).** Subscribers record `user_id`. The bus keeps a per-session revocation record (an epoch per `close_session_streams` call, keyed by `keep_user`; a revoke-all replaces it), alive only while a stream of the session is open. Each subscriber notes the epoch at subscribe; `replay_then_live` stops on a later revocation that applies to it: before the status (sent only after both reads), before each replayed node, after the backlog re-read, and after every live `queue.get()`. A `still_visible` DB check (exists and shared-or-owner) runs right after subscribing and again before a backlog-dropped subscriber re-reads. A backlog-dropped subscriber keeps the old behaviour (re-reads and replays from the DB).
- **Deletion (T29).** `DELETE /api/sessions/{id}` → 204 via `purge_owned`: `runner.begin_delete` (admit refuses with 404 before and after the step insert) → `cancel_session` → `repo.purge` → close streams again → `end_delete` (counted; pumps the queue). `GET /api/me/inaccessible-sessions` (GitHub error → 503). `DELETE /api/me {confirm_login}`: mismatch 400 `{reason: confirm_login_mismatch}`; `begin_user_delete` makes `POST /api/sessions` answer 409 `account_deleting`; up to 3 purge passes; best-effort grant revoke (token via `user_token`, failure logged by exception type only); `store.auth.delete_user` (auth sessions, tokens, users row — settings live on the users row); caches dropped; cookie cleared.
- **Limits (T28, `B/harness/limits.py`).** 429 `{reason, message}`, reasons `quota_exceeded`, `running_limit`, `session_limit`. The check runs inside the insert's transaction after `pg_advisory_xact_lock` on the user id (lock order: session row, then user advisory lock, then insert), so concurrent steers or creates can't both pass. Each of the user's non-failed sessions without an Overview step reserves 1 step today (create check, steer check and `/api/me`). The Overview gets no daily check and is never refused for the running limit. `cancel_session`/`shutdown` close not-yet-started queued steps with an error node. `/api/me` gained `quota {steps_left_today, running_steps, max_running_steps, sessions, max_sessions}` (`running_steps` is the P1 number). Limits in `config.py` are `ge=1`. Signature deviation: `check_steer(db, user_id, limits)` / `check_create_session(db, user_id, limits)`; tests override `runner.limits`.
- **Frontend.** Top-bar "Shared" switch (owner only, `role="switch"`, follows the server answer, no optimistic state), session URL + Copy (only while shared; "Couldn't copy." when the clipboard is unavailable). View-only bar below the top bar ("View only", "Shared by <login>", initials avatar). A poll that started before a sharing PUT is ignored. A 404 from the session poll replaces the page with "Session not found." and stops polling; 503 keeps the page. Settings: "Sessions I can no longer open" (Delete each) and "Delete my account" (type the login). 429 messages show in `.steer-error` and in the repo picker (`limitMessage`, per-reason fallback). No quota display.
- **E2E.** The sharing spec uses bob as owner and alice as viewer (acking the private-repo notice for alice breaks `signin.spec.ts`). The deletion spec deletes mallory's account. **Not covered by E2E (accepted):** deleting an inaccessible session (no test hook to revoke mock access over HTTP; covered by backend + unit tests) and the 429 UI flow (covered by `test_limits.py` + unit tests). `modes.spec.ts` now expects the "Delete my account" heading.
- **Lock note.** `_lock_session` compiles to `FOR NO KEY UPDATE`, not `FOR KEY SHARE`: one session's writers are serialized. Kept as is (stricter, short transactions); docstrings corrected.

### Follow-ups
- Checkpoint F (human): two real GitHub accounts; share; remove the second account's repo access; the session disappears for them within 5 minutes.
- T46: the document-session 422 on `PUT /sharing`.
- Accepted, low: a session create whose insert commits after an account delete's last empty listing makes that delete 500; a stuck `queued` row after a DB failure counts toward P1 until restart; a steer racing a delete can get 422 `bad_parent` or a 201 for an already-purged step (nothing is written); a deleted user's streams on others' shared sessions end at the 60 s re-check.
- Environment: port 5432 was taken by another project's container during this phase. E2E ran with `AHOY_E2E_EXTERNAL_DB=1 AHOY_E2E_PG_PORT=55433 PGUSER=postgres PGPASSWORD=postgres` against a throwaway `postgres:16` with `deploy/db/bootstrap.sh`; setting only `AHOY_E2E_PG_PORT` makes global setup run `docker compose up` on 5432. A fresh throwaway DB also needs `AHOY_OWNER_PASSWORD` and `AHOY_APP_PASSWORD` set for `bootstrap.sh` (e.g. `ahoy_owner_dev` / `ahoy_app_dev`, the passwords the test URLs default to).
- Pre-existing: `tools/fs.py:242` leaves an `os.scandir` iterator unclosed (`ResourceWarning` under `-W error`).

## Phase 7: Quality and finish. Built and reviewed 2026-12-05 (Checkpoint G pending)

Done and reviewed: T16 (eval harness; real run pending), T30, T18 (local only), plus two rows found along the way: 7.6 malformed tool-turn repair and 7.7 SSE re-check race (plan `.omc/plans/phase7.md`, rows 7.1–7.7; verification brief `.omc/plans/phase7-e2e.md`). Every ⚠ row (7.2, 7.6, 7.7) had a separate Opus review with mutation checks; 7.2 failed round 1 and passed round 2. Gate: backend 1426 passed / 8 skipped / 23 deselected, coverage 89.28% (gate 85), authz 100%, ruff + mypy clean; sandbox suite 23 passed (runc); frontend 197 unit tests, typecheck + lint + build clean; E2E 38 passed, secret scan 17 passed with zero hits; both images build, `caddy validate` passes; the revoked-stream test passed 60 of 60 under load. CI not run (nothing pushed).

### Decisions and deviations
- **User decisions (2026-12-04):** Q1 Phase 6 was already done, so Phase 7 ran; Q2 T17 = one real-Gemini baseline now, tuning after T50 (v6 prompts); Q3 `/auth/*` rate limit via Caddy built with xcaddy + `mholt/caddy-ratelimit` (new dependency, approved). Then the baseline itself was **parked until the user updates `GEMINI_API_KEY`** (the free tier allows 20 requests a day, and two partial runs used it up).
- **Eval (T16, `backend/evals/{run,score}.py`, `ahoy.eval_cli`, script `ahoy-eval`).** Runs the real `loop._Run` with in-memory `start`/`append` overrides (no DB; touches a private class, so a refactor of `_Run` breaks the eval). The snapshot is a copy of `evals/fixture/`. `evals` is imported through a sys.path shim (source checkout only); pytest has `pythonpath = ["."]`. A fact counts only when every keyword in `facts.yaml` appears (strict). It reports valid JSON after retry (criterion 12) and on the first try (diagnostic); failed steps are left out of refs and Flesch; `--dump-raw <dir>` saves raw replies; Gemini 429s are waited out (per minute only). `yaml` comes in transitively through `uvicorn[standard]`.
- **First real runs (2026-12-04, not a baseline):** cut short by quota. Diagnosis: the bare `ProviderError` was a hidden 429. A real bug: Gemini returned `action: "tool_call"`/`"search"`, and the loop turned that into an answer-only retry, so the model answered without reading (wrong constants, 0/10 facts). Fixed by 7.6.
- **7.6 Malformed tool-turn repair (`harness/loop.py`, `providers/gemini.py`, spec/harness.md updated).** The union wire sends a one-value `enum` next to each `const` (Gemini documents `enum`). A turn that fails to parse while tools are still available and is not answer-shaped (`wants_tools`) gets ONE repair per step with tools on (the raw reply echoed, capped at 4000; the error capped at 1000; not kept afterwards). It counts as a tool turn and happens only if `tool_turns + 1 < max_tool_turns`. Non-JSON or answer-tagged turns keep the old path. Not yet probed live.
- **T30 Secret scan.** Canaries for every `SecretStr` setting (the role passwords use their real dev/CI values). Teardown captures a sandbox `env` through a real Auto-mode `[[shell: env]]` step and dumps every `Base.metadata` table plus `alembic_version` as `ahoy_owner`. It also collects logs (backend, runner, vite), API/3xx bodies, CDP SSE, cookies, and the mock model's prompts (`AHOY_MOCK_PROMPT_LOG`, only when `AHOY_ENV` is dev or test). The completeness check is strict (rows in core tables, request lines per body, ≥2 cookies, browser SSE). The scan covers plain, base64/base64url at 3 offsets, hex, `quote()` and PEM line/DER forms. An incomplete dir skips locally and fails with `AHOY_REQUIRE_SCAN=1` (CI). The CI scan runs `if: !cancelled()`; artifacts are uploaded on failure, kept 3 days.
- **Logging fix (found by T30 review):** nothing gave the `ahoy` logger a handler, so every ahoy INFO line, the request log included, had never been written. `install_logging()` now adds one idempotent stderr handler carrying the redaction filter; all ahoy INFO lines now reach stderr in dev and prod (call sites reviewed: ids, counts and route templates only).
- **T18 One origin + deploy.** `static.py` serves `FRONTEND_DIST_DIR` through the 404 handler (not a catch-all, which broke 28 tests); the default `<repo>/frontend/dist` applies only in `ahoy serve`. The SPA answers GET/HEAD only, never for `/api`, `/auth`, `/webhooks` or docs; assets are immutable, index is no-cache, `/index.html` is served; NUL bytes and traversal return 404; route-raised 404s stay JSON; no 304 support (accepted). `ahoy serve --host`. `backend/Dockerfile`: 3 stages, `uv sync --frozen --no-dev`, uid 10001, Python 3.13, base images pinned by tag. Caddy 2.11.9 + caddy-ratelimit at commit `5625512f…` (its only tag is old); HSTS is one value, 63072000, set with `defer` and in `handle_errors`, so Caddy's 429/502 carry it too. The runner runs on the host (the docker group is root-equivalent; the README says so). `TRUSTED_PROXY_IPS` = Caddy's fixed network IP. CI: `--cov-fail-under=85`. The root README describes only repo sessions as built.
- **7.7 SSE re-check race (`api/events.py`).** The flaky `test_revoked_access_closes_the_stream` was a test race that failed closed. Found while fixing it: when an event was always ready at the deadline, `guarded` skipped the access re-check, so a revoked viewer of a busy step kept receiving events past `sse_recheck_s`. Now a due re-check always runs before the next event. Tests pin the order, the at-most-once-per-interval rate, and that a GitHub 503 keeps the stream open.

### Follow-ups
- **When the key is updated:** `uv run ahoy-eval --model gemini/gemini-3.5-flash --dump-raw <dir>` once (record the baseline here, then tick T16), and the T2 probe for the `enum` wire change.
- T17 tuning after T50 (criterion 12). The fact matcher is strict: revisit if real answers are right but worded differently.
- Checkpoint G: push; CI green with the coverage gate, full E2E and the scan (then tick T18).
- Accepted nits: N2, redirect hops behind the E2E `signIn` helper aren't recorded; N3, `ahoy` propagates to root (duplicate lines if a root handler is ever added); the Playwright build warns about a chunk over 500 kB; E2E with `AHOY_E2E_EXTERNAL_DB=1` needs a host `psql` (none on this Mac; a `docker exec` shim was used); the 8 skipped backend tests weren't examined; `frontend/e2e-evidence/s2-viewer.png` is rewritten by every sharing E2E run.

## Phase 8 (v6: sources and known knowns). Built and reviewed 2026-12-08 (Checkpoint H pending)

Done and reviewed: T39–T58 (plan `.omc/plans/phase8.md`, rows 8.1–8.20). Nothing committed.

Built:
- **T39/T41 wire models.** Probe module `providers/probe_v6.py`; v6 wire models (`SourceRef` union, `KeyPoint`, `Waypoint` with `refs`, `Intake`, `CheckTarget`, quiz and grading turns) through the loop in union (default) and flat mode; mock scripts every step kind. Live probe on `gemini-3.5-flash`: union 3/3; flat 0/3 (400 "Unknown name additional_properties") then fixed, 3/3. Recorded fixtures are secret-scanned.
- **T40 schema.** Migration 0002 (documents, claims, claim_events, intake node kind, partial unique indexes, CHECKs, grants and purge).
- **T42 claims.** Status derivation per path with a property test; alias numbering and key-point claims safe under concurrency; composite store calls.
- **T43 fetcher.** SSRF-safe, injectable resolver and transport; no URL in logs.
- **T44 extraction.** `ahoy-extract` image; 13 sandbox tests on runc (runsc not run locally).
- **T45 documents.** Link and Upload sessions, document notice, sweeper, shared runner client, extract concurrency configured at startup.
- **T46 authz.** Document sessions owner-only; authz 100% branch; sweep covers document rows with 0 GitHub calls.
- **T47 document tools** and doc-ref checks; **T48/T49** Intake step, recovery, submit and retries (4 parallel submits give one Overview); **T50** frame and v6 prompts; **T51** checks (Explore, Explain it back, Quiz me, Challenge) and claim events; **T52, T53, T55** wheel, intake panel, source tabs, waypoint panel and document top bar; **T54** document API and text viewer; **T56** `/claims`, `/coverage` and the knowledge map; **T57** eval code and document fixture (31 scorer tests); **T58** E2E.

Test counts (2026-12-08): backend full suite 2037 passed, 8 skipped, 0 failed (ruff, format, mypy clean); frontend 272 tests (typecheck and lint clean); E2E 45 passed; secret scan 19 passed (includes the Link-URL canary).

T57 real run (`gemini-3.5-flash`, report `.omc/plans/phase8-eval-real-2026-12-08.json`): repo JSON 100%, code refs 11/11, facts 6/10 (target 8: MISS; missed max-active-sessions, end-gate-tolerance, wav-target-rate, farewell-detection), Explore compliance 2/5 (3 fail on fixed-verb overlap); document JSON 100%, doc refs 19/19, facts 8/10 (PASS), Explore 3/4. Intake: 6 repo and 8 document claims, plausible on read; hand judging is the user's.

### Decisions and deviations
- **Executors.** Codex ran out of credits on 2026-12-08; 8.12 fixes, 8.17a/b, 8.17 fixes and 8.18 fixes fell back to Claude executors.
- **Env.** `backend/.env` and `backend/.env.example` removed; the repo-root `.env` is the only one (`config.py` reads only it).
- **Fetcher range.** `::/96` and `::ffff:0:0:0/96` refused (a tightening, accepted).
- **PDF paragraphs.** pypdf default mode kept (about one paragraph per page); layout mode and a line-gap heuristic were declined.
- **Documents table.** Owner/kind enforced by the `complete_document` guard, no migration. `source_url` and `final_url` are stored on the `documents` row only (never on the session, logs or context).
- **Intake** starts after the ready commit; recovery restarts it. **Mock fetcher** is tied to `--github mock`.
- **Link URL hygiene.** The global 422 handler drops `input`/`ctx`; the engine sets `hide_parameters=True` (also in alembic env) so DBAPI errors carry no URL; logs carry the exception type name only.
- **Runner.** `run_capture` post-deadline hang fixed (bounded drain, `KILL_DRAIN_S=5`).
- **Claims.** Skip is not failure (unanswered quiz questions write no events); one verdict per answered question, enforced via repair.
- **Coverage** counts successful `read_file`/`read_section` only; the repo list is capped at 500 with `truncated`.
- **SessionOut** gains nullable `doc_title`, `doc_host`, `doc_file_name`; "Reading title…" dropped (title exists only after extraction).
- **UI.** Esc in an open second ring cancels the wheel; intake actions are a fixed footer row; `GET /document` returns `final_url` to the owner for Open original (the secret scan exempts only that route).
- **Extract.** `EXTRACT_CONCURRENCY=2`, runner cap 4 (over it: `busy`); `original.txt` dropped from the extract output; the extract TOCTOU is accepted (backend is the only writer).
- **Authz (T46).** `ALLOW_BLOCKED` gives the owner a 422 in authz; `has_repo_access` is ownership for document sessions.
- **T47.** A disallowed tool use gets the one repair.
- **T48.** Overview is reserved like Intake; `submit_existing(db, step_id)` starts a step already created.
- **T50.** The frame lists unassessed claims as a third group (needed as check targets); `frame_claim_ids` = all listed.
- **8.12.** A double-targeted `explain_back` claim is a resolver validation failure (repair), not an internal error; duplicate quiz question ids are rejected.
- **8.13.** The sweeper never follows a symlinked `.incoming`; `.incoming` entries older than 1 h are swept (accepted).
- **8.17.** Plain-language failure reasons; basis badges per DESIGN.md. **8.17c:** the wheel clamps to `.graph-stage`; intake actions are a footer row outside the scrolling body.
- **Design.** DESIGN.md gained "Component additions (v6, pending user review)"; the sketch `main.html` still shows the v5 wheel.

### Follow-ups (Checkpoint H, in `tasks/plan.md`)
- Review the DESIGN.md v6 additions, then refresh `.impeccable/design.json`; hand-judge the intake claims; decide on repo facts 6/10 and the Explore overlap; dedupe identical assumption texts in the map?; "Remote: Gemini" badge on mock sessions (pre-existing); CI for sandbox and E2E jobs; wheel near the canvas top; T17 baseline with a real key.

## Knowledge-only canvas (v6.2). Built 2026-12-08

Shipped (`.omc/plans/canvas-knowledge-only.md`): the canvas draws only the root, intake and waypoints. Failed or interrupted steps show persistent notices with Dismiss and, when eligible, Retry for owners. Migration `0003_step_dismissals` adds the append-only `step_dismissals` table. `POST /api/sessions/{id}/steps/{step_id}/dismiss` and `/retry` handle notices. `/steer` refuses error-node parents with 422 `bad_parent`. The mock provider supports `[[mock:fail-once]]` and `[[mock:hang]]`. E2E uses the test-only Overview seed in `backend/tests/e2e_seed.py`.

### Decisions and deviations

- **Retry.** The dedicated server route admits a new step and records the dismissal in one transaction. This replaces the draft client re-POST of `/steer`. Retry uses the owner's current command mode, even if it differs from the failed step's mode. Failed `intake`, `overview` and `quiz_answer` steps offer Dismiss only. Intake and Overview Retry wait for T48/T52, and quiz-answer Retry waits for `answers` on `SteerRequest`.
- **Overview coverage.** The seed is temporary until T48 lands. No E2E runs a real mock Overview step, so the prompt-log scan lacks Overview context.
- **Calls and selection.** Calls from a failed step have no waypoint route list and cannot be opened. The selection contract changed after the browser check: opening a call keeps its own drawn step waypoint current by `step_id`, with the nearest drawn ancestor as a fallback when the step has no drawn node.
- **Pending mark.** SPEC criterion 6 now measures the pending mark on the parent within 1 second. Calls appear in the panel when the waypoint lands.

### Follow-ups

- Re-check T13/T24 for references to steering from error nodes.
- Pre-existing: `--provider mock` is available outside dev/test. Separate reads can briefly leave `StepOut.error` as `None`.
- Canvas captions can overlap a vertical parent edge.

## Phase 9 (v6.3: Google sign-in and account linking). Built and reviewed 2026-12-10 (Checkpoint I pending)

Done and reviewed: T59–T64 (plan `.omc/plans/phase9.md`, rows 9.1–9.7).

Built:
- **9.1 / T59 spec and docs.** v6.3 auth, revocation and platform contracts, Google config, and sign-in and Settings sketches with the official Google mark exception.
- **9.2 / T60 schema.** Migration 0004, set-once provider identities, nullable GitHub identity, handles and owner-safe API labels.
- **9.3 / T61 token gating.** GitHub status `none` / `linked` / `reconnect`, repo access gating and account deletion coverage.
- **9.4 / T62 Google OIDC.** Sign-in, verified claims, PKCE and nonce checks, mock Google and Google-only authorization coverage.
- **9.5 / T63 linking.** Confirmed linking both ways, conflict handling, session rotation and GitHub reconnect.
- **9.6 / T64 frontend and E2E.** Google button, linked account controls and reconnect notices, source availability, generated API types and identity E2E.
- **9.7 integrated gate.** Backend and frontend checks, E2E, fresh-artifact secret scan and browser review with responsive fixes.

Test counts (local, 2026-12-10): backend pytest 2160 passed. One secret-scan test depends on E2E artifacts. After E2E, `AHOY_REQUIRE_SCAN=1 AHOY_REQUIRE_DB=1 uv run pytest -q tests/test_secret_scan.py` passed all 19. Ruff, format, mypy and Alembic check clean. Frontend 289 unit tests, typecheck, lint and `gen:types:check` passed. E2E 47/47 including `e2e/identity.spec.ts`. Browser review passed 61 screen × viewport checks at widths 1440/1024/768/390 against `design/sketch/start.html` and `design/sketch/settings.html`.

### Decisions and deviations

- **Gate 0.** Checkpoint H was unsigned. The user waived Gate 0 on 2026-12-10. Checkpoint H stays open.
- **C1.** Concurrent requests without usable GitHub tokens both get 401 for a GitHub-only user regardless of the session DELETE count. A user who just linked Google stays signed in. C10 supplies the locking mechanism.
- **C2.** Link confirmation commits the set-once identity update and GitHub token save together, rolls back on token-save failure and rotates the session cookie after commit.
- **C3.** Missing or empty Google `sub` or `email` returns 400 without a user row or cookie.
- **C4.** Link tests cover both directions, including `account_in_use` for an occupied Google identity.
- **C5.** Dev/test mock authorize redirects through the real callback, pending-link and confirm flow. Mock GitHub user `dave` gets one installation with one fixture repo.
- **C6.** E2E `makeSecrets()` supplies a Google client secret canary and a test client ID, enabling Google and exercising the fresh-artifact scan.
- **C7.** Updated the SPEC sign-in boundary and story index, the GitHub revocation split and both Google variables in `.env.example`.
- **C8.** Without GitHub, new sessions start on Link. The disabled Repo tab is unfocusable and arrow navigation skips it.
- **C9.** The seeded migration test preserves data and revision when downgrade is refused with a Google-only user present. After deletion it verifies restored grants and NOT NULL, then upgrades again.
- **C10.** Token gating and link confirmation lock the same user row. Gating decides and deletes sessions for GitHub-only users in one transaction before returning 401. Tests cover both commit orders.
- **C11.** Account deletion skips grant revocation when no tokens exist and tests full purge for Google-only and linked users.
- **C12.** `get_me` uses `user.handle` for `login` and permits a null avatar URL. GitHub status fields landed in 9.3.
- **C13.** 9.3 verifies an empty repo list with `github:"none"` and 409 on repo creation. 9.4 sweeps Google-only `carol` against shared public repo 7002 and the existing private fixture.
- **C14.** 9.4–9.5 report stale-artifact canary failures. 9.6 generates fresh E2E artifacts and 9.7 requires the scan against them.
- **C15.** Mock authorize codes bind GitHub and Google to S256 PKCE and Google to its nonce. Callback tests reject a wrong verifier or nonce.
- **C16.** The reconnect notice appears in Settings and on the Home session list.
- **C17.** 9.6 owns `frontend/openapi.json` and `frontend/src/api/schema.d.ts`. `gen:types:check` is required from 9.6 onward.
- **Token CAS.** Refresh saves and token deletes are guarded by `refresh_token_nonce`. A CAS miss re-reads the current row.
- **Pending link.** Missing, unknown or expired entries return 400. A foreign read returns 404, and a foreign confirm returns 400 and preserves the entry.
- **`/api/me`.** `google_email` is self-only. The danger-zone label names the exact handle.
- **9.7 UI fixes.** Initials-only avatars match CSP `img-src 'self' data:`. New session stays disabled until `/api/me` resolves. Settings reflows below 1100 px and again at ≤768 px (DESIGN.md "Narrow Settings"). The new-session dialog fits at 390 px, long repo names wrap and initial dialog focus skips disabled controls.

### Codex threads

| Row | Codex thread |
|---|---|
| 9.1 spec/docs | `01a25ecc-113a-78e0-9fbb-dd15606354d2` |
| 9.2 schema | `01a25ed5-2bd2-72b0-bdee-2dcf47c877fd` |
| 9.3 token gating | `01a25ee3-5baf-72e1-9d72-aee2691b3e86` |
| 9.4 Google OIDC | `01a25f01-2590-7c40-8037-8233ccab3ce2` |
| 9.5 linking | `01a25f17-fcef-76d3-8b3b-4dc2564d794c` |
| 9.6 frontend/E2E | `01a25f2d-b4ca-74f0-85d8-07cb9c41f7a5` |
| 9.7 integrated gate | Codex sol run complete (thread ID unrecorded) |
| 9.7 UI fix | `01a25f52-2b7d-7da1-9920-3b34d386ea3b` |
| 9.8 close | `01a25f5e-a1bf-78d0-86e0-50c537c510e4` |

### Follow-ups (Checkpoint I, in `tasks/plan.md`)

- The `deps.py` CAS-miss re-read can accept a token inside `REFRESH_MARGIN` (low).
- A CAS miss with no usable row skips `_discard_tokens` and cache invalidation (low, pre-existing).
- `test_sse_guard_closes_when_access_fails_at_next_recheck` appeared flaky once.
- CSP blocks remote avatars, including GitHub's (pre-existing). Initials work.
- Switching between Link and Upload triggers a React controlled-input warning (pre-existing).
- `github_oauth` imports the private `_sqlstate` helper (cosmetic).
- Commit `72d8e5f` tracked six dev files in `backend/.doc-store/`. Lifespan tests use the default store, where the sweeper deletes or creates files. Untracking and ignoring the store and switching tests to a temporary store need a user decision. Moving three files was proposed and remains unauthorized.
- An unidentified frontend unit test failed once in four runs.
- The existing non-identity Settings layouts and new-session dialog had no narrow sketch. Their responsive rules were derived from DESIGN.md.
- Dialog focus has no test for skipping a disabled first control.
- Old dev processes on port 4338 were observed and predate this phase.
