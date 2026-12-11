# Implementation Plan: aHoy MVP

Spec: [../SPEC.md](../SPEC.md) (v6.3, approved 2026-12-10: Google sign-in and confirmed account linking)
Task details and checkboxes: one plan file per capability, matching the spec slices: [platform.md](platform.md) · [auth.md](auth.md) · [github.md](github.md) · [sandbox.md](sandbox.md) · [harness.md](harness.md) · [steering.md](steering.md) · [sources.md](sources.md) · [claims.md](claims.md) · [identity.md](identity.md). The former `todo.md` was split into them on 2026-12-02; task IDs did not change.

> **History.** Rewritten 2026-11-24 for SPEC v5 (no task had started). Revised the same day after an architect review ("sound with fixes") and a critic review ("reject", fixable): steps table, DB roles, fixture and CI moved to Phase 1, oversized tasks split, private-repo notice moved before the first real run, dev-origin and mock sign-in rules, E2E infrastructure. A second critic pass ("approve with changes") then fixed task ordering (T35 before T20, E2E setup in its own task T38), added T37 for the domain models, and fixed DB grants, CI bootstrap and Auto-mode writes. Task IDs T1–T18 keep their v4 meaning where the work still exists; T19–T38 are new.
>
> **v6 (2026-12-02).** SPEC v6.0 was approved after Phases 1–3 were built (Checkpoint C committed, its human checks still open). It adds Phase 8 (T39–T58, Checkpoint H): Link and Upload sources, the Intake step, claims with per-path status, checks and the knowledge map. Phases 1–7 keep their tasks; Phase 8 changes what v6 changed. See "v6: impact on the existing build".

> **v6.1 (2026-12-02).** SPEC v6.1 adds the **Explore… wedge** (D24): the model's next moves move off the first ring into a second ring of 0–5 directions, steered with the `explore` wedge. No new tasks; T10, T11, T41, T50, T51, T52 and T57 absorb it (see the capability plan files). The directions come from the waypoint's own model call; a separate fast model is deferred (SPEC Open Question 16).

## Overview

aHoy is a hosted web app. A Python (FastAPI) backend holds the whole agent harness plus authentication, authorization and the GitHub integration. A React + TypeScript frontend draws a branching graph of knowledge nodes and a hold-to-steer wheel. Users sign in with GitHub or Google. They can open a document or use GitHub to open a repo the App is installed on. Gemini explores and explains the pinned source. Shell commands run in a per-step sandbox container. Sessions are private to their owner and can be shared view-only.

We build it as **vertical slices**:

1. Foundation (scaffold, CI, fixture repo, provider spike, tools, store, gate, GitHub clients)
2. Identity and GitHub (sign-in, cookies, CSRF, authz, repos, snapshots, webhooks)
3. The Overview node working end to end, signed in, on a real repo
4. Steering and branching
5. Sandbox, shell commands and modes
6. Multi-user features (sharing, limits, deletion)
7. Evals, secret scan, deploy and polish
8. v6: sources (Link, Upload) and known knowns (intake, claims, checks, knowledge map)

Security-critical pieces (auth, authz, CSRF) come **before** the first end-to-end slice, so no API route ever exists without them. The private-repo notice exists before any real repo is sent to Gemini (Checkpoint C).

## Environment (checked 2026-11-24)

| Tool | Installed | Note |
|---|---|---|
| uv | 0.11.6 | ok |
| python3 | 3.15.1 | ok. `requires-python = ">=3.12"`; uv pins the version via `.python-version` |
| node / npm | 26.12.1 / 11.20.0 | Spec says Node 22 LTS. We use the installed 26 and set `engines` to `>=22` |
| rg | 14.1.1 | `search` uses rg and falls back to pure Python |
| git | 2.50.1 | Repo initialised on `main`, no commits yet |
| docker | 29.9.2 (CLI) | **Daemon not running.** Needed for local Postgres (T4) and the runner (T24). Start Docker Desktop first |
| gVisor (`runsc`) | — | **Linux only.** macOS dev uses `runc`; `runsc` runs in CI (T32) and production |
| Postgres | via Docker | No local `psql`. `docker compose up -d postgres` |
| gh | 2.86.0 | Handy for the dev GitHub App and CI |

## Architecture Decisions

- **Pydantic models are the single source of truth for every API shape.** TypeScript types are generated from FastAPI's OpenAPI schema (`npm run gen:types`). SQLAlchemy models mirror the Pydantic ones; a test asserts the field sets match.
- **The Turn schema is flat** if Gemini's `response_schema` can't handle a discriminated union with free-form `args`, which T2 checks. Flat form: `action` plus optional typed fields (`path`, `start_line`, `query`, `glob`, `command`, `depth`, `answer`), turned into `ToolTurn | AnswerTurn` in Python. **T2 decision (2026-11-25): union, not flat.** The real probe against `gemini-3.5-flash` (union wire, `response_json_schema`) returned a valid tool turn and a valid answer turn. `gemini-3.8-flash` returned a valid tool turn, then failed with 503 (high demand). The flat wire failed on 3.5-flash: Gemini left out `why` ("tool turn without a why"). `DEFAULT_WIRE` stays `"union"`. The default model is now `gemini-3.5-flash`, because `gemini-2.5-flash` answers new keys with 404 "no longer available to new users". The real responses are in `backend/tests/fixtures/gemini/recorded_union_*.json`, and the parse tests use them. The text below is the earlier offline evidence. Earlier status (2026-11-24): spike pending real probe (no `GEMINI_API_KEY` was available). Found offline with google-genai 3.6.1: the SDK's `response_schema` rejects the union client-side in Developer API mode, before any request (`Schema` validation: `discriminator`/`oneOf` "Extra inputs are not permitted"; without the discriminator: "additionalProperties is only supported in Gemini Enterprise Agent Platform mode … not in Gemini Developer API mode", caused by `args: dict[str, Any]`). `FlatTurn` and `AnswerTurn` pass the SDK conversion. Both wire shapes are built behind one switch in `providers/gemini.py` (`wire="union"` default: the `Turn` JSON Schema sent via `response_json_schema`; `wire="flat"`: `FlatTurn` via `response_schema`); the public `Turn` type is the same either way. To decide: `uv run python -m ahoy.providers.gemini --probe` (union), then `--wire flat` if it fails; record the model id (default `gemini-2.5-flash`), Gemini's error text and the decision here, and `--record backend/tests/fixtures/gemini` to add real fixtures.
- **A provider is a `Protocol`** with one method: `async def next_turn(messages, schema) -> Turn`. Gemini and Mock now; Ollama later adds one file.
- **GitHub is behind two Protocols**, `GitHubApp` and `GitHubUser`. Real implementations use `httpx`; `--github mock` swaps in an in-process fake (users alice, bob, mallory; repos `fixture/demo` private and `fixture/public` public; tokens shaped like `ghu_…` so the secret scan is meaningful). `respx` tests pin the real client's HTTP shapes. The mock refuses to start unless `AHOY_ENV` is `dev` or `test`.
- **Repo access is checked by numeric id** (`GET /repositories/{id}`) plus "the installation can still mint a token for it", cached together for 5 minutes.
- **`authorize()` is the only door.** Routes never load a `Session` from the store directly. A sweep test enumerates every route from the FastAPI app: all `/api/*` must 401 signed out, all state-changing routes must 403 without CSRF, and every route with a session/step id must appear in the authz table, else the test fails.
- **Steps are rows.** `steer` inserts a `steps` row (queued/running) and returns its id; nodes carry `step_id`; the row is closed in the same transaction as the step's final node. Quotas count rows; startup marks open rows `interrupted` with an error node.
- **Steps run as background asyncio tasks** in the single backend instance. Nodes are **inserted before they are broadcast**. Every SSE event carries a per-step sequence number as its `id`. On connect: a `status` event, then persisted node events above `Last-Event-ID`, then live. Transient `queued`/`tool_started` events are never replayed. Turning sharing off or deleting a session closes its SSE subscribers in-process at once; access is re-checked uncached every 60 s.
- **A step captures the owner's policy at admission** (mode, allowlist, model, installation, snapshot lease). Mid-step settings changes apply to the next step.
- **Session creation is asynchronous.** `POST /api/sessions` validates and returns `preparing`; a background task fetches the snapshot, sets `ready`, and starts the Overview. The UI polls `GET /api/sessions/{id}`.
- **Snapshots** are fetched with `git fetch --depth=20` at the pinned SHA (token only on that process's argv), denylisted files are deleted, then the tree is made read-only. Cache keyed by `(repo_id, sha)`, shared across users, leased by preparation and running steps; eviction skips leased entries.
- **Sandbox runner.** A Python service in the same package (`ahoy-runner`), driving the `docker` CLI via `create_subprocess_exec` (no Docker SDK). Unix-socket API: `start_step(step_id, snapshot_id, mode)`, `run(step_id, argv|shell_cmd, timeout_s)`, `end_step(step_id)`. In dev it runs on the host next to the backend; in prod both run on the VM with `REPO_CACHE_DIR` at the same absolute path everywhere, because the Docker daemon resolves bind-mount sources on the host.
- **Sandbox runtime.** Production and CI use gVisor (`runsc`); macOS dev uses `runc` with the same flags. **Auto mode copies `/repo` into a 512 MB tmpfs `/work`** (`rw,exec,uid=65534`) at container start and runs `chmod -R u+w /work`, which behaves identically on both runtimes. The runner refuses `runc` when `AHOY_ENV=prod`.
- **Database roles** are created by `deploy/db/bootstrap.sh` (a shell init script calling `psql -v`, so it can read `AHOY_OWNER_PASSWORD` / `AHOY_APP_PASSWORD`), not by Alembic. It also grants `ahoy_purge` to `ahoy_owner` and creates the database `OWNER ahoy_owner`. Locally it is a compose init script; in CI a workflow step runs it with `psql` after checkout (service containers start before checkout and can't mount repo files). Alembic runs as `ahoy_owner`; the app connects as `ahoy_app`; `purge_sessions()` is owned by `ahoy_purge`.
- **Test database.** `BT/conftest.py` (from T36) resets the test database per session: drop and recreate as `ahoy_owner`, migrate, then hand tests an `ahoy_app` connection. Every later DB-backed test uses it.
- **Dev origin.** The browser only talks to Vite on `127.0.0.1:5173`, which proxies `/api`, `/auth`, `/webhooks`. `APP_ORIGIN` and the dev App's callback both use 5173. In dev/test the cookie is `ahoy_sid` without `Secure`; prod uses `__Host-ahoy_sid` and refuses a non-https `APP_ORIGIN`.
- **Mock sign-in.** `GET /auth/mock/login?user=alice` exists only with `--github mock` and `AHOY_ENV` dev/test. Playwright uses it to switch users.
- **E2E infrastructure (T38).** Playwright `globalSetup`: `docker compose up -d postgres`, reset the test DB (as in `conftest.py`), then start `ahoy serve --provider mock --github mock` (`AHOY_ENV=test`) as a **managed child process** and wait on `/api/health`. Vite is a `webServer` entry. A `backend` fixture exposes `restart()` (kill, start, wait on health) for the restart test. A `signIn(page, user)` fixture uses mock login. The runner joins in T24: `globalSetup` starts `ahoy-runner` and waits until its Unix socket accepts a connection, since it has no HTTP port.
- **Refresh tokens** are single-use; refresh runs under a per-user `asyncio.Lock` with re-read and one-transaction save.
- **Cytoscape node dragging is disabled** (`autoungrabify`). Press-and-hold always means "steer". Dragging the background pans.
- **Flesch reading ease is a small in-house function** in the eval scorer, so we don't add `textstat`.
- **v6 wire schemas (T39), probed 2026-12-08 on `gemini-3.5-flash`.** Union wire: 3/3 pass (waypoint with a code and a doc ref, intake, quiz); union is the default. Flat wire: 0/3 at first, Gemini 400 "Unknown name additional_properties" in `response_schema`; after stripping it, 3/3. Recorded fixtures: `backend/tests/fixtures/gemini/recorded_v6_union_{waypoint,intake,quiz}.json`.
- **The claims property test needs no new dependency.** T42 enumerates every event sequence up to length 6 instead of adding `hypothesis` (which would be Ask first).

## Dependency Graph

```
T33 repo files ── T1 backend scaffold ──┬── T32 CI baseline (human: create remote, push)
                                        ├── T31 fixture repo
                                        ├── T2 provider spike ⚠ ── T37 domain models
                                        ├── T3 path resolution + read-only tools
                                        │      T37 ── T4 DB models + migration + roles ── T36 store API + conftest
                                        ├── T12 gate (pure, any time)
                                        ├── T24 sandbox runner (any time; placed in Phase 5)
                                        └── T19 GitHub clients + mock (needs T31, T3)
                                                 │
                         T36 + T19 ── T35 cookie sessions + crypto + refresh lock + /api/me
                                                 │
                                     T20 sign-in flow + install redirect + mock login
                                                 │
                                     T21 CSRF + headers + redaction
                                                 │
                                     T22 authorize() + access cache + sweep harness
                                                 │
                       T3 + T22 ── T23 repos + session create + snapshots + private notice API
                                                 └── T25 webhooks
T2 + T3 + T36 ── T5 context builder ── T6 step loop ──┐
                                      T23 ────────── T7 steer API + SSE (behind authz)
                                                      │
                          T8 frontend scaffold + type gen ── T34 graph view + SSE
                                                      │
                          T38 E2E infrastructure (Playwright, Postgres reset, backend process)
                                                      │
                          T26 sign-in page, home, picker, notice UI + signin E2E
                          T9 side panel + files API
                                                      │
                          T10 wheel (pure UI; after T8)
                                                      │
                          T11 steering wired + branching E2E
                                                      │
      T12 + T24 runner ── T13 shell tool via runner + block-and-continue
                                                      │
                          T14 settings API + page + mode UI ── T15 Allow blocked…
                                                      │
          T27 sharing + viewer   T28 limits + queue   T29 deletion
                                                      │
                          T16 evals ── T17 prompt tuning
                                                      │
                          T30 secret-leak scan
                                                      │
                          T18 deploy artefacts + full E2E + README

Phase 8 (v6), after Checkpoint C:
T39 probe ⚠ ── T40 schema + migration ⚠ ──┬── T41 wire models through the loop ⚠
                                          └── T42 claim store + status ⚠
T21 ── T43 fetcher ⚠          T24 + T40 ── T44 ahoy-extract ⚠
T41 + T42 + T28 ── T48 Intake step + recovery ⚠
T41 + T42 ── T50 frame + prompts ⚠ ── T49 /intake + retries ⚠ (+ T48)
T43 + T44 + T48 + T29 ── T45 document store + Link/Upload ⚠
T40 + T27 ── T46 authz for documents ⚠
T41 + T44 ── T47 document tools + doc refs
T50 + T42 ── T51 checks + claim events ⚠
T11 + T51 ── T52 wheel       T45 + T49 ── T53 intake panel + tabs
T45 + T46 + T47 ── T54 /document + text viewer ── T55 panel v6 (+ T51, T14)
T51 + T47 ── T56 knowledge map    T16 + T47 + T49 ── T57 v6 evals
T52 + T53 + T55 + T56 + T30 ── T58 v6 E2E ── Checkpoint H
```

## Task conventions

Paths in the plan files are relative to the repo root. `B` = `backend/src/ahoy`, `BT` = `backend/tests`, `F` = `frontend/src`, `FE` = `frontend/e2e`.

> Rewritten 2026-11-24 for SPEC v5, then revised after architect review and two critic passes. T1–T18 keep their v4 IDs (T4, T8, T11, T13 and T20 changed scope); T19–T38 are new. Tasks are listed in **build order**, not ID order.

> **v6 (2026-12-02).** SPEC v6.0 (sources and known knowns) adds **Phase 8: T39–T58 and Checkpoint H**, listed after Checkpoint G. Phase 8 starts after Checkpoint C. T39–T43 need nothing beyond Phases 1–3, but T44 needs **T24** (the runner runs extraction) and T48 needs **T28** (queued Intake and Overview steps need the FIFO queue), so Link and Upload sessions cannot be finished before both exist. Phases 4–7 are built as their tasks describe; where v6 changed that behaviour (Show code → Show source, Simpler inside Learn…, Intake before the Overview, `code_refs` → `refs`), a Phase 8 task makes the change. Impact on the existing build: plan.md → "v6: impact on the existing build".

> **v6.1 (2026-12-02).** SPEC v6.1 adds the **Explore… wedge** (D24, US21): the model's next moves leave the first ring and become a second ring of 0–5 directions, steered with the new `explore` wedge. No new task: T10 and T11 build the Explore… ring from the start (no throwaway first-ring moves), T41 raises `next_moves` to 0–5, T50 updates the prompt, T51 adds the `explore` check, T52 adds the sixth fixed wedge, T57 scores success criterion 21.

**Sizes:** S = 1–2 files, M = 3–5 files, counting hand-written files only. Not counted, but named in the task: files generated unchanged by a tool (`npm create vite`, `alembic init`, lockfiles), and one-line wiring edits (registering a router in `B/app.py`, adding a row to the authz sweep table, a step in `ci.yml`, a script entry in `pyproject.toml`).

**Definition of done for every task:**
- Its tests pass, and every new route is in the authz sweep table.
- Backend: `uv run ruff check . && uv run ruff format --check . && uv run mypy src` is clean. Frontend: `npm run typecheck && npm run lint` is clean.
- CI (once T32 exists) is green on the branch.
- No unchecked acceptance criteria remain.
- No secret, token or cookie value appears in test output or logs.

## Phases (index; task details in the capability files)

Each line: task, title, capability file. Checkboxes for tasks live only in the capability files; checkpoint checkboxes live here.

### Phase 1: Foundation

- T33 Repo files → [platform.md](platform.md)
- T1 Backend scaffold, config, CLI → [platform.md](platform.md)
- T32 CI baseline → [platform.md](platform.md)
- T31 Fixture repo → [platform.md](platform.md)
- T2 Provider spike — Gemini + Mock + Turn schema → [harness.md](harness.md)
- T37 Domain Pydantic models → [platform.md](platform.md)
- T3 Path resolution + read-only tools → [sandbox.md](sandbox.md)
- T4 DB models, first migration, DB roles → [platform.md](platform.md)
- T36 Store API + grant tests → [platform.md](platform.md)
- T12 Gate → [sandbox.md](sandbox.md)
- T19 GitHub clients + mock GitHub → [github.md](github.md)

**Checkpoint A:** CI green (needs the GitHub remote from T32). The spike shows Gemini returning a valid Turn for both actions. `ahoy_app` cannot update or delete nodes. **Human:** answer Open Question 1, register the dev GitHub App (Open Question 3). Open Question 2 must be answered **before T31**.

#### Checkpoint A
- [x] CI green (backend job, with bootstrap + migrations); the GitHub remote exists (T32)
- [x] The Gemini probe works, and the schema decision is recorded in plan.md
- [x] `ahoy_app` cannot update or delete nodes
- [x] Human: answer Open Question 1; register the dev GitHub App (Open Question 3). (Open Question 2 was needed before T31.)

### Phase 2: Identity and GitHub

- T35 Cookie sessions, token crypto, refresh lock → [auth.md](auth.md)
- T20 Sign-in flow + mock login → [auth.md](auth.md)
- T21 CSRF, security headers, log redaction → [auth.md](auth.md)
- T22 `authorize()` + access cache + sweep harness → [auth.md](auth.md)
- T23 Repos, session creation, snapshot cache, private-repo notice API → [github.md](github.md)
- T25 GitHub webhooks → [github.md](github.md)

**Checkpoint B:** with the **real dev GitHub App**, sign in (including straight after installing), see installed repos, create a session that reaches `ready`. Sweep green over `/api/me`, `/api/repos`, `/api/sessions`, `/api/sessions/{id}`. **Human:** the GitHub screens show Contents read + Metadata read only.

#### Checkpoint B
> **Status (2026-11-25): passed with mocks only. No real-GitHub test yet.** Local gate green (981 passed, 8 skipped; ruff, mypy clean; authz 100% branch). `backend/.env` with the real dev App was checked: settings valid, token key and `.pem` load, DB at head. The user deferred the real-GitHub checks below to **Checkpoint C**, once Phase 3 and the frontend exist. Nothing pushed yet, so CI has not run on Phase 2.
- [ ] CI green (not run: Phase 2 not committed/pushed yet); authz at 100% branch coverage ✓ locally; sweep covers `/api/me`, `/api/repos`, `/api/sessions`, `/api/sessions/{id}`, `/api/me/private-repo-notice` ✓ locally
- [ ] **Deferred to Checkpoint C (no real test yet):** with the **real dev GitHub App**: sign in (also straight after installing), see installed repos, create a session that reaches `ready`
- [ ] **Deferred to Checkpoint C (no real test yet):** Human: the GitHub install/authorize screens show Contents read + Metadata read only
- [ ] **Deferred to Checkpoint C (no real test yet):** git fetch with the `x-access-token` Basic header works against real GitHub (from T19)
- [ ] **Deferred to Checkpoint C (no real test yet):** fork-commit spike (T23): does GitHub resolve a commit that exists only in a fork? A pasted fork SHA must get 422 `ref_not_on_default_branch`. Record the result in plan.md

### Phase 3: Overview end to end

- T5 Context builder → [harness.md](harness.md)
- T6 Step loop (read-only tools) → [harness.md](harness.md)
- T7 Steer API + SSE, behind authz → [harness.md](harness.md)
- T8 Frontend scaffold + type generation → [platform.md](platform.md)
- T34 Graph view + live SSE → [steering.md](steering.md)
- T38 E2E infrastructure → [platform.md](platform.md)
- T26 Sign-in page, session list, repo picker, private-repo notice → [github.md](github.md)
- T9 Side panel + code viewer → [steering.md](steering.md)

**Checkpoint C:** with real GitHub and real Gemini, a new user signs in, installs the App on one repo, acknowledges the private-repo notice if needed, and gets the Overview (success criterion 1). **Human review of tone and readability.**

#### Checkpoint C
- [ ] CI green (backend + frontend)
- [ ] **Real GitHub + real Gemini:** a new user signs in, installs the App on one repo, acknowledges the notice if private, and the Overview arrives (summary ≤150 words) — success criterion 1
- [ ] Human: review the readability and tone of 2–3 real waypoints; adjust `prompts/system.md` if needed
- [ ] **Carried over from Checkpoint B (never tested against real GitHub):** sign-in also straight after installing; installed repos listed; session reaches `ready` (real git fetch with the `x-access-token` header); install screen shows only Contents read + Metadata read; fork-commit spike recorded in plan.md. Set `APP_ORIGIN` back to `http://127.0.0.1:5173` in `backend/.env` once Vite runs

### Phase 4: Steering and branching

- T10 Steering wheel component → [steering.md](steering.md)
- T11 Steering wired + branching E2E → [steering.md](steering.md)

**Checkpoint D:** first / second-a / second-b works in the browser. The pending mark appears on the parent within 1 s of step admission. The tree is identical after restart and in a second browser context. **Human review of the wheel's feel.**

#### Checkpoint D
- [ ] The E2E branching scenario is green in CI
- [ ] Human: try the wheel by hand. Hold time right? Wedges big enough? Layout readable after ~15 nodes?

### Phase 5: Sandbox, shell and command modes

- T24 Sandbox runner + image + sandbox tests → [sandbox.md](sandbox.md)
- T13 Shell tool via runner + block-and-continue → [sandbox.md](sandbox.md)
- T14 Settings API + settings page + mode UI → [sandbox.md](sandbox.md)
- T15 "Allow blocked…" escalation → [sandbox.md](sandbox.md)

**Checkpoint E:** success criteria 4 and 5 pass locally; success criterion 11 passes on `runsc` **in CI**.

#### Checkpoint E
- [ ] Success criteria 4 and 5 pass locally and in CI
- [ ] Success criterion 11 passes on `runsc` in the CI sandbox job
- [ ] Manual: in Safe mode, ask "run the tests" on the fixture repo; it is blocked, then "Allow blocked…" runs it in the sandbox

### Phase 6: Multi-user

- T27 Sharing + viewer mode → [auth.md](auth.md)
- T28 Limits and step queue → [harness.md](harness.md)
- T29 Session and account deletion → [auth.md](auth.md)

**Checkpoint F:** success criteria 8 and 9 pass. **Human:** two real GitHub accounts; share; remove the second account's repo access on GitHub; the session disappears for them within 5 minutes.

#### Checkpoint F
- [ ] Success criteria 8 and 9 pass in CI
- [ ] Human: two real GitHub accounts; share a session; remove the second account's repo access on GitHub; the session disappears for them within 5 minutes

### Phase 7: Quality and finish

- T16 Eval harness → [harness.md](harness.md)
- T17 Prompt tuning to targets → [harness.md](harness.md)
- T30 Secret-leak scan → [platform.md](platform.md)
- T18 Deploy artefacts + full E2E + README → [platform.md](platform.md)

**Checkpoint G:** success criteria 2–11, 13 and 14 pass in CI; 1 and 12 were checked by hand (Checkpoint C and T17). Ready for review and a first deploy.

#### Checkpoint G — Complete
> **Status (2026-12-05):** Phase 7 built and reviewed locally; CI not run (nothing pushed). Criterion 12 waits for the T17 baseline (key) and tuning after T50.
- [ ] Success criteria 2–11, 13 and 14 pass in CI; 1 (Checkpoint C) and 12 (T17) were checked by hand and are re-checked once on the release build
- [ ] Human review before any further scope (Ollama, file edits, BYO key, workspaces)

### Phase 8: v6: sources and known knowns

- T39 Gemini probe of the v6 wire schemas → [harness.md](harness.md)
- T40 v6 schema and migration → [platform.md](platform.md)
- T41 v6 wire models through the step loop → [harness.md](harness.md)
- T42 Claim store and status derivation → [claims.md](claims.md)
- T43 SSRF-safe fetcher → [sources.md](sources.md)
- T44 `ahoy-extract` image and extraction → [sources.md](sources.md)
- T46 Authorization for document sessions → [auth.md](auth.md)
- T47 Document tools and doc-ref checks → [sources.md](sources.md)
- T48 Intake step, intake node and recovery → [claims.md](claims.md)
- T50 Captain's frame and v6 prompts → [harness.md](harness.md)
- T49 Intake submission and retries → [claims.md](claims.md)
- T45 Document store, Link and Upload sessions, document notice → [sources.md](sources.md)
- T51 Checks and claim events → [claims.md](claims.md)
- T52 Wheel: Show source, Learn… and Explore… rings, direction order → [steering.md](steering.md)
- T53 Intake panel, source tabs, document notice → [sources.md](sources.md)
- T54 Document API and text viewer → [sources.md](sources.md)
- T55 Waypoint panel v6 and the document top bar → [steering.md](steering.md)
- T56 Knowledge map, claims and coverage → [claims.md](claims.md)
- T57 v6 evals and document fixture → [harness.md](harness.md)
- T58 v6 E2E → [platform.md](platform.md)

**Checkpoint H:** success criteria 15–18, 20 and the automated half of 21 pass in CI (SSRF tests and the extraction suite included). **Human:** a real Link session on an arXiv paper and a real upload reach an intake node; the intake reads as claims, not topics; real Gemini doc refs are ≥90% valid (criterion 19); Explore… directions meet criterion 21 on real Gemini and read as useful.

#### Checkpoint H
Phase 8 (T39–T58) built and reviewed 2026-12-08, uncommitted. Remaining human checks from the build:
- [ ] Review the DESIGN.md "Component additions (v6, pending user review)" section; refresh `.impeccable/design.json` afterwards
- [ ] Hand-judge the intake claims in the T57 real run (`.omc/plans/phase8-eval-real-2026-12-08.json`: 6 repo, 8 document claims)
- [ ] Decide on repo facts 6/10 (target 8; prompt tuning?) and on the Explore fixed-verb overlaps (repo 2/5 compliant; labels are now in the report)
- [ ] Decide whether the knowledge map should dedupe identical assumption texts
- [ ] "Remote: Gemini" badge shows on mock sessions (pre-existing)
- [ ] CI run of the sandbox and E2E jobs (only run locally so far)
- [ ] Visual check of the wheel near the canvas top (second ring was clipped; fix round 8.17c)
- [ ] T17 baseline with a real key
- [ ] CI green, including the SSRF fetcher tests and the extraction suite on `runsc` (success criterion 18); success criteria 15–18, 20 and the `explore` 422 half of 21 pass in CI
- [ ] **Real Link session:** a real arXiv paper URL (`abs` link) reaches an intake node with 5–12 claims; marking and submitting gives an Overview written for the marks
- [ ] **Real upload:** a real PDF reaches an intake node
- [ ] **Real repo (success criterion 1 as revised):** sign in, pick a real repo, see the intake node, submit, and see an Overview written for the marks
- [ ] Human: the intake claims read as claims, not topics (≥80% on the document fixture)
- [ ] **Gemini doc refs:** ≥90% of real Gemini doc refs are valid and ≥8 of 10 document facts are recalled (success criterion 19, by hand)
- [ ] **Explore… directions:** on the repo eval fixture with real Gemini, ≥90% of waypoints carry 2–5 directions with labels ≤5 words and none duplicating a fixed verb (success criterion 21); by hand, they read as useful next questions, not filler
- [ ] Human review before any further scope

### Phase 9: v6.3: Sign in with Google

- T59 Spec and docs → [identity.md](identity.md)
- T60 Identity schema and its consumers → [identity.md](identity.md)
- T61 GitHub token gating and status → [identity.md](identity.md)
- T62 Google OIDC → [identity.md](identity.md)
- T63 Account linking and reconnect → [identity.md](identity.md)
- T64 Frontend and E2E → [identity.md](identity.md)

Phase 9 built and reviewed 2026-12-10, Checkpoint I pending. The user waived the Checkpoint H prerequisite for T60 on 2026-12-10. Checkpoint H stays open.

#### Checkpoint I

- [ ] CI green, including backend and frontend suites, generated types, E2E and the secret scan on fresh artifacts. — local: pass (2026-12-10)
- [ ] Sign in with a real Google OAuth client from a dev project.
- [ ] Link both ways with the real GitHub App. Revoke the grant and reconnect. When a first-time connect also installs the App, verify the return to Settings and the second Connect click.
- [ ] Compare at 1440 × 900 with `start.html` and `settings.html`. Check every new focus ring with the keyboard and verify the Google button exception in DESIGN.md. — local: pass (2026-12-10)
- [ ] Readability review.

## Parallelization

- **After T1:** T2, T3, T12, T31 and T32 are independent. T2 first, because it carries the model risk; T37 → T4 → T36 follow it. T19 waits for T31 and T3.
- **After T22:** T23 and T25 in parallel. T5 → T6 can run alongside Phase 2 once T2, T3 and T36 are done (the loop does not need auth).
- **Frontend:** T8, T10, T38 and T26 can run alongside T5–T7 once the `GraphNode`, `Step`, event and `/api/me` schemas are frozen.
- **T24 (runner)** depends only on T1 and can be built any time.
- **Phase 6:** T27, T28 and T29 touch mostly different files; T27 and T29 both touch `B/api/sessions.py`, so merge carefully or run them in sequence.
- **Must be sequential:** T2 → T37 → T4 → T36, T35 → T20 → T21 → T22, T5 → T6 → T7, T8 → T34 → T38 → T26, T13 → T15.
- **Phase 8:** T39, T40, T41, T42 and T43 need nothing past Checkpoint C and can run alongside Phases 4–7. T44 waits for T24 and T48 for T28; Link and Upload sessions (T45) also need T29. T41, T47, T48 and T51 all edit `B/harness/loop.py`, so run them in sequence. Must be sequential: T39 → T40 → T41, T42 → T50 → T49, T48 → T45.

## v6: impact on the existing build

Phases 1–3 were built against v5.1 (1096 backend tests). Most of it stays:
- **Unchanged:** auth, the GitHub client, the repo cache, the sandbox runner, the gate, SSE replay, quotas, the authz core for repo sessions.
- **Changed:** `harness/schemas.py` (`Waypoint`, refs union, node kinds, step kinds, wire flattening), `harness/context.py` (source map, captain's frame, claims filtered by path), `harness/loop.py` (tool set by source kind, answer schema by step kind, extended ref checks), `harness/runner.py` (Intake instead of the Overview on ready), `api/sessions.py` (source union), `authz.py` (document sessions), the store and migrations, and the frontend panel and home.
- **New:** `sources/`, `epistemic/`, the new routes, the intake panel, the text viewer, the knowledge map.
- **Store:** every store call commits today (see build-status.md), so the intake node + candidate claims, the `/intake` submission, and the grading node + claim events each need a new composite store call (T42).
- **Migration:** no production data exists, so `0002` changes the stored waypoint shape in place (`code_refs` → `refs`, `key_points` strings → objects) and dev databases are reset. The two partial unique indexes on Intake and Overview steps replace `uq_steps_one_overview` (T40).

**Recommended order:**
1. Finish Checkpoint C on v5.1 (real GitHub + real Gemini, as planned), so the v6 changes land on a verified base.
2. **Prerequisites from v5.1 that are not built yet:** T24 (the sandbox runner; v6 extraction runs in it) and T28 (the FIFO step queue; v6's queued Intake and Overview steps need it). Link and Upload sessions cannot be finished before both exist.
3. Start Phase 8 with T39, the T2-style probe of the new schemas on real Gemini (refs union, intake schema, check targets, flat mode).

## Risks and Mitigations

| Risk | Impact | Mitigation |
|---|---|---|
| Gemini `response_schema` rejects the union or `dict[str, Any]` args | High | T2 spike first, flat-schema fallback designed |
| **A route skips `authorize()`** | High | Single door, route-enumeration sweep, 100% branch coverage on `authz.py` |
| **Stale repo access** after a user leaves an org | High | Id-based check every ≤5 min, webhook cache drops, uncached SSE re-check every 60 s |
| **Token leak** via logs, DB, sandbox, `.git/config` | High | Encrypted at rest, hash-only cookies, redaction filter, token only on one `git` argv, T30 scan with canaries |
| **Committed secrets in history** reachable via git | Med | Working-tree stripping, Safe-mode `rev:path` block and exclude pathspecs; documented as a guard, not a boundary |
| **Safe-mode programs that execute** (`find -exec`, `rg --pre`, `git --ext-diff`) | High | Flag denylist table in the gate, ≥1 test per row |
| **Sandbox escape or abuse** (prompt-injected Auto commands) | High | gVisor in prod, no network, no secrets, non-root, read-only `/repo`, limits; runner sole holder of the Docker socket |
| gVisor unavailable on macOS dev | Med | `runc` with identical flags and the tmpfs-copy Auto mode; `runsc` job in CI; runner refuses `runc` in prod |
| Snapshot evicted under a running step | Med | Leases; eviction skips leased entries |
| GitHub install redirect without `state` | High | Explicit bounce to `/auth/github/login`, tested |
| Concurrent refresh logs users out | Med | Per-user lock, re-read, single transaction |
| Managed Postgres forbids `CREATE ROLE` in migrations | Med | Roles in an admin bootstrap shell script (`psql -v`); Alembic only creates tables, grants and functions |
| Prompt injection in repo content exfiltrating via waypoints | Med | No network in sandbox, no raw HTML, CSP blocks remote images and connects, system-prompt rule |
| GitHub API rate limits | Med | Caches (60 s listing, 5 min access), `Retry-After` handling, shared snapshots |
| Sibling context leaks | High | Context test (T5) plus E2E (T11) |
| Gemini cost on a shared key | Med | Quotas and global cap (T28); mock provider in all automated tests |
| Hold-to-steer conflicts with Cytoscape pan and drag | Med | Disable node grab; hold timer + movement threshold; tune at Checkpoint D |
| Node 26 vs a toolchain that expects LTS | Low | Pin versions that support 26; fall back to `nvm use 22` |
| **v6: Gemini rejects the new wire schemas** (a second union in `SourceRef`, intake, check targets) | High | T39 probe before T41 freezes them; flat mode flattens `SourceRef` like `FlatTurn` |
| **v6: SSRF through the Link fetcher** (private addresses, DNS rebinding, redirects, proxies, IPv6 tricks) | High | One resolution, every address `is_global`, connect to the checked IP with SNI, `trust_env=False`, checked redirects; every case tested on a mock transport (T43, criterion 18) |
| **v6: parser exploits** in hostile HTML or PDF | High | Parsers run only in the `ahoy-extract` container: gVisor, no network, only `/in` mounted, no secrets, 60 s wall-clock kill; output validated with Pydantic (T44) |
| **v6: grader injection** (source text talks the grader into "passed") | Med | Source treated as data in every prompt; passes labelled "graded by the model"; `validated` needs two passes from different steps (T42, T51) |
| **v6: intake quality** (topics instead of claims, weak claims) | Med | Intake prompt asks for one declarative sentence per claim; eval judged by hand (≥80% claims) at Checkpoint H (T57) |
| **v6: a Link URL leaks** (a token in its query string) | Med | Never logged (`httpx` loggers at WARNING, errors `from None`), never in model context; secret-scan canary (T43, T58) |

## Open Questions

The v6 defaults (Simpler inside Learn…, no sharing for document sessions, two passes for `validated`, the model as grader, `intake_submitted_at`, no robots.txt, PDF sections as pages, no video, the R§5 questions, Challenge, the coverage view) are in [spec/open-questions.md](../spec/open-questions.md), items 1–11; the v6.1 Explore… questions (who writes the directions, model moves off the first ring) are items 16–17. The build questions below are from v5.1.

1. **Who writes the Python?** You're learning Python. Options:
   - (a) I implement everything and you review.
   - (b) I write the tests and stubs for each Python task, you implement, and I review.
   - (c) Mixed: you take the harness core (T5 context, T6 loop, T12 gate); I take every other Python task (all of T1–T4, T7, T13–T17, T19–T25, T27–T31, T35–T37), including all security-critical ones.

   Recommendation: (c). Auth and authz are unforgiving to learn on in a hosted app.

   **Answered 2026-11-24: (a).** Subagents implement every Python task, including T5, T6 and T12; the user reviews.
2. **Fixture repo** (answer **before T31**): a small purpose-built repo (about 30 files, known facts, runnable tests), or a real small repo you know well (license permitting, vendored into `backend/evals/fixture/`)? It backs the mock GitHub, the E2E suite and the evals.

   **Answered 2026-11-24:** a curated subset of the user's own repo `speak-lab` (TS/Next.js): about 40–60 git-tracked source files (one feature slice of `src/`, a vitest test, `package.json`). No media, no `.docx`, and **never** its real untracked `.env`. T31 plants a fake `.env` and a deep nested directory. Consequence: the fixture's test command needs Node, so the sandbox image (T24) gains Node. That is a sandbox-image change, to be confirmed at T24.
3. **Dev GitHub App** (at Checkpoint A): register one with callback `http://127.0.0.1:5173/auth/github/callback`, "Request user authorization during installation" on, expiring user tokens on, Contents read + Metadata read, and events `installation`, `installation_repositories`, `github_app_authorization`. Webhooks to localhost need a tunnel (e.g. `smee.io`) or can be skipped in dev because correctness does not depend on them. I'll write the exact field values when we get there.
4. **VM provider** for the first deploy (affects T18 only): the design needs a Linux VM with Docker + gVisor plus managed Postgres. Which provider?
5. **Auto mode in the MVP?** Kept per D16. Deferring it would remove the tmpfs copy and most Auto-only risk. Your call.
