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
- Settings load the repo-root `.env` first, then `backend/.env`, which overrides it.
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
- Environment: port 5432 was taken by another project's container during this phase. E2E ran with `AHOY_E2E_EXTERNAL_DB=1 AHOY_E2E_PG_PORT=55433 PGUSER=postgres PGPASSWORD=postgres` against a throwaway `postgres:16` with `deploy/db/bootstrap.sh`; setting only `AHOY_E2E_PG_PORT` makes global setup run `docker compose up` on 5432.
- Pre-existing: `tools/fs.py:242` leaves an `os.scandir` iterator unclosed (`ResourceWarning` under `-W error`).
