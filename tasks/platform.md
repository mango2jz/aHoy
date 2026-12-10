# Plan: Platform

Tasks for scaffold, CI, fixture repo, domain models, DB and store, frontend scaffold, E2E infrastructure, the v6 migration, secret scan, deploy and the v6 E2E. Index, dependency graph and checkpoints: [plan.md](plan.md). Status and deviations: [build-status.md](build-status.md).

**Phase brief:** [SPEC.md](../SPEC.md) (core) + [spec/platform.md](../spec/platform.md); the core's Data model for T4, T36, T37, T40.

Paths are relative to the repo root. `B` = `backend/src/ahoy`, `BT` = `backend/tests`, `F` = `frontend/src`, `FE` = `frontend/e2e`. Sizes and the definition of done: [plan.md → Task conventions](plan.md#task-conventions). Tasks are in build order.

## Phase 1: Foundation

- [x] **T33: Repo files**
  - **Acceptance:**
    - `.gitignore` covers `.env`, `.venv`, `node_modules`, `dist`, `__pycache__`, `.repo-cache/`, `.coverage`.
    - `.env.example` lists every variable in SPEC → Privacy and safety (secrets and non-secrets), names only, with dev defaults as comments (`APP_ORIGIN=http://127.0.0.1:5173`, `AHOY_ENV=dev`).
    - `docker-compose.yml` with a `postgres:16` service and a named volume. The bootstrap init-script mount is added by T4 together with the script, so `compose up` never creates a directory in its place.
  - **Verify:** `docker compose config` succeeds; `git check-ignore .env` prints `.env`.
  - **Files:** `.gitignore`, `.env.example`, `docker-compose.yml`
  - **Deps:** none · **Size:** M

- [x] **T1: Backend scaffold, config, CLI**
  - **Acceptance:**
    - `config.py` (pydantic-settings) loads all settings; secrets are `SecretStr`, never in `repr` or logs. Startup fails clearly if a required secret is missing (unless `--provider mock --github mock`). `AHOY_ENV=prod` refuses a non-https `APP_ORIGIN`.
    - `uv run ahoy serve [--port 4317] [--provider gemini|mock] [--github real|mock] [--reload]`. `--github mock` is refused unless `AHOY_ENV` is `dev` or `test`.
    - `app.py` is an app factory; `GET /api/health` returns 200 with `{provider, model, github}` and no secrets (the only `/api/*` route exempt from auth).
  - **Verify:** `uv run pytest BT/test_app_config.py`
  - **Files:** `backend/pyproject.toml`, `B/cli.py`, `B/app.py`, `B/config.py`, `BT/test_app_config.py` (generated `uv.lock`)
  - **Deps:** T33 · **Size:** M

- [x] **T32: CI baseline** — first run green 2026-11-25 (run 45540010787)
  - **Acceptance:**
    - `.github/workflows/ci.yml` on Linux: backend job (`uv sync`, `pytest --cov=ahoy --cov-branch`, ruff, ruff format check, mypy); frontend job (skipped until `frontend/package.json` exists). Later tasks add to it: Postgres service + bootstrap + migrations (T4), E2E (T38), sandbox on `runsc` (T24), coverage thresholds (T12, T22, T18).
    - **Human step:** create the GitHub repository and push `main` (this project commits and pushes only when you ask). Until then CI can't run, and the checkpoints that need CI wait.
  - **Verify:** after the push, the backend job runs and passes (frontend job skipped).
  - **Files:** `.github/workflows/ci.yml`
  - **Deps:** T1 · **Size:** S

- [x] **T31: Fixture repo** — answer Open Question 2 first
  - **Acceptance:**
    - `backend/evals/fixture/` holds about 30 files in one language, with a runnable test command (for "run the tests" checks), at least one committed `.env`-style file to test denylist stripping, and a nested directory deep enough to exercise repo-map collapsing.
    - `backend/evals/facts.yaml` holds 10 facts (keywords + expected file).
    - A small script `backend/evals/make_fixture_git.py` turns the fixture into a git repo with ~5 commits (used by T19's mock and `fetch_snapshot` tests).
  - **Verify:** `uv run python backend/evals/make_fixture_git.py /tmp/fx && git -C /tmp/fx log --oneline | wc -l` ≥ 5; the fixture's own tests pass.
  - **Files:** `backend/evals/fixture/**` (fixture content, exempt from the size rule), `backend/evals/facts.yaml`, `backend/evals/make_fixture_git.py`
  - **Deps:** T1 · **Size:** M

- [x] **T37: Domain Pydantic models**
  - **Acceptance:**
    - `schemas.py` gains the API and domain models from SPEC → Data model: `UserSettings`, `User`, `Session`, `Step`, `Steer`, `ToolCall`, `Blocked`, `GraphNode` (with `step_id`), and the SSE event models (with a per-step `seq`).
    - `GitHubTokens` and `AuthSession` are **not** Pydantic API models; they exist only as DB models (T4).
  - **Verify:** `uv run pytest BT/test_schemas.py` (round-trip, discriminators, `Literal` values match SPEC)
  - **Files:** `B/harness/schemas.py`, `BT/test_schemas.py`
  - **Deps:** T2 (same file) · **Size:** S

- [x] **T4: DB models, first migration, DB roles** *(v4: JSONL store; split with T36 and T37)*
  - **Acceptance:**
    - `deploy/db/bootstrap.sh` (shell, `psql -v`, `set -eu`) creates `ahoy_owner` and `ahoy_app` with passwords from `AHOY_OWNER_PASSWORD` / `AHOY_APP_PASSWORD`, `ahoy_purge` as `NOLOGIN`, runs `GRANT ahoy_purge TO ahoy_owner`, and creates the database `OWNER ahoy_owner`. Not run by Alembic. Compose mounts it into `/docker-entrypoint-initdb.d/`. CI gains a Postgres service plus steps that run it with `psql` after checkout and then `alembic upgrade head`.
    - SQLAlchemy models for `users`, `github_tokens`, `auth_sessions`, `sessions` (incl. `private`, `status`, `status_reason`), `steps`, `graph_nodes` (incl. `step_id`), `webhook_deliveries`.
    - Migration `0001_initial` (run as `ahoy_owner` via `MIGRATION_DATABASE_URL`) creates the tables, the per-table grants to `ahoy_app` and `ahoy_purge` from SPEC → Database roles (incl. `SELECT, DELETE` for `ahoy_purge`), and `purge_sessions(owner_id, session_ids)` with `ALTER FUNCTION … OWNER TO ahoy_purge`, `SECURITY DEFINER`, `SET search_path = pg_catalog, public, pg_temp`, `EXECUTE` revoked from `PUBLIC` and granted to `ahoy_app`.
  - **Verify:** `docker compose up -d postgres && uv run alembic upgrade head && uv run alembic downgrade base && uv run alembic upgrade head`; CI backend job runs the bootstrap and migrations.
  - **Files:** `deploy/db/bootstrap.sh`, `B/store/models.py`, `backend/alembic/env.py` (edited from `alembic init`), `backend/alembic/versions/0001_initial.py` (generated `alembic.ini`; wiring edits to `docker-compose.yml` and `ci.yml`)
  - **Deps:** T33, T32, T37 · **Size:** M

- [x] **T36: Store API + grant tests**
  - **Acceptance:**
    - `db.py`: async engine for `DATABASE_URL` (`ahoy_app`).
    - `BT/conftest.py`: per test session, drop and recreate the test database as `ahoy_owner`, run migrations, and give tests an `ahoy_app` session that is rolled back after each test. Every later DB-backed test uses it.
    - Store API: `create_session`, `set_session_status`, `create_step`, `close_step`, `open_steps()`, `append_node` (with `step_id`), `load_nodes(session_id)`, `step_nodes(step_id)`, `children(id)`, `root_path(id)`, `purge(owner_id, session_ids)`.
    - Connected as `ahoy_app`: `UPDATE` and `DELETE` on `graph_nodes` raise permission errors; `purge` removes whole sessions (nodes, steps) and refuses sessions of another owner.
    - The SQLAlchemy and Pydantic field sets of `GraphNode`, `Step` and `Session` match.
  - **Verify:** `uv run pytest BT/test_store.py BT/test_grants.py`
  - **Files:** `B/store/db.py`, `B/store/repo.py`, `BT/conftest.py`, `BT/test_store.py`, `BT/test_grants.py`
  - **Deps:** T4 · **Size:** M

## Phase 3: Overview end to end

- [x] **T8: Frontend scaffold + type generation** *(split with T34)*
  - **Acceptance:**
    - Vite + React + TS strict (from `npm create vite`), ESLint, Prettier, Vitest. Dev server on `127.0.0.1:5173` proxies `/api`, `/auth`, `/webhooks` to `127.0.0.1:4317`.
    - `npm run gen:types` writes `F/api/schema.d.ts` from `/openapi.json`.
    - `F/api/client.ts`: always sends `X-Ahoy-CSRF: 1` and `credentials: 'same-origin'`; on 401 navigates to `/signin` (placeholder route until T26).
    - CI frontend job is enabled.
  - **Verify:** `npm run typecheck && npm run lint && npm test`; CI frontend job green.
  - **Files:** `frontend/package.json`, `frontend/vite.config.ts`, `F/api/client.ts`, `F/app/app.tsx`, `frontend/tests/client.test.ts` (generated: `index.html`, `tsconfig*.json`, `eslint.config.js`, `main.tsx`)
  - **Deps:** T7 (OpenAPI; can be stubbed earlier) · **Size:** M

- [x] **T38: E2E infrastructure**
  - **Acceptance:**
    - `playwright.config.ts` with `globalSetup`/`globalTeardown`. `globalSetup`: `docker compose up -d postgres`, reset the test database (same steps as `BT/conftest.py`), start `ahoy serve --provider mock --github mock` with `AHOY_ENV=test` as a managed child process, and wait for `/api/health`. Vite is a Playwright `webServer` entry.
    - `FE/fixtures.ts`: `signIn(page, user)` (mock login), and a worker-scoped `backend` fixture with `restart()` (kill the child, start it again, wait for health).
    - A smoke spec signs in as alice and sees `/api/me` return her login. CI gains an E2E job (Postgres service, bootstrap, migrations, Playwright Chromium).
    - The runner is **not** started here; T24 adds it.
  - **Verify:** `npm run test:e2e` runs the smoke spec locally and in CI.
  - **Files:** `frontend/playwright.config.ts`, `FE/global-setup.ts`, `FE/fixtures.ts`, `FE/smoke.spec.ts` (+ CI job)
  - **Deps:** T34 · **Size:** M

## Phase 7: Quality and finish

- [x] **T30: Secret-leak scan** (2026-12-05; see build-status Phase 7)
  - **Acceptance:** the E2E run uses canary values for every secret; `globalTeardown` dumps DB rows (as `ahoy_owner`), backend and runner logs, recorded SSE payloads and API bodies, and a sandbox `env` capture; `test_secret_scan.py` finds none of: canaries, `gh[pousr]_`/`ghu_`/`ghr_` patterns, cookie values (success criterion 10).
  - **Verify:** `npm run test:e2e && uv run pytest BT/test_secret_scan.py`
  - **Files:** `BT/test_secret_scan.py`, `FE/global-teardown.ts` (wiring: `globalTeardown` in `playwright.config.ts`)
  - **Deps:** T27, T28, T29 · **Size:** S

- [ ] **T18: Deploy artefacts + full E2E + README** (built 2026-12-05, all local checks green; tick after the first CI run with the coverage gate)
  - **Acceptance:**
    - After `npm run build`, FastAPI serves UI + API from one origin.
    - `backend/Dockerfile`; `deploy/Caddyfile` (TLS, HSTS, `/auth/*` rate limit 20/min per IP); a VM deploy note (Docker + gVisor install, shared `REPO_CACHE_DIR` path, bootstrap SQL, migrations as `ahoy_owner`).
    - The full Playwright suite (signin, branching, modes, blocked, sharing) is green in CI.
    - CI enforces `--cov-fail-under=85` for `ahoy`.
    - README: setup, dev GitHub App registration, `.env`, commands, modes, sharing, privacy note.
  - **Verify:** `npm run build && uv run ahoy serve --provider mock --github mock`, open the app; CI green with coverage gate.
  - **Files:** `backend/Dockerfile`, `deploy/Caddyfile`, `deploy/README.md`, `README.md`
  - **Deps:** T15, T17, T30 · **Size:** M

## Phase 8: v6: sources and known knowns

- [x] **T40: v6 schema and migration** ⚠
  - **Acceptance:**
    - Pydantic domain models from SPEC → Data model: `Session.source_kind` with repo fields required iff `github_repo`, `goal`, `intake_submitted_at`; `Document`; `Claim` (with `alias_no`); `ClaimEvent`; `Step.answers` and `Step.frame_claim_ids`; `GraphNode.kind` gains `intake` with an `intake` payload; `User.document_notice_ack_at`. The SQLAlchemy/Pydantic field-set test covers the new tables.
    - Migration `0002`: the new columns and tables; unique indexes on `claims(session_id, alias_no)` and `claims(origin_node_id, key_point_index)`; two partial unique indexes on `steps(session_id)` for `wedge = 'intake'` and `wedge = 'overview'` with `status IN ('queued', 'running', 'done')`, replacing `uq_steps_one_overview`; `graph_nodes` CHECKs for the `intake` kind (carries `intake`, nothing else).
    - Grants from SPEC → Database roles: `ahoy_app` gets `SELECT, INSERT` on `documents`, `claims`, `claim_events` and column `UPDATE` on `sessions(goal, intake_submitted_at)`, `steps(frame_claim_ids)`, `users(document_notice_ack_at)`; `ahoy_purge` gets `SELECT, DELETE` on the three tables; `purge_sessions()` deletes them before `sessions`.
    - Connected as `ahoy_app`, `UPDATE` and `DELETE` on `claims`, `claim_events` and `documents` raise permission errors.
    - No production data exists, so stored waypoints change shape in place (`code_refs` → `refs`, `key_points` strings → objects) and dev databases are reset.
  - **Verify:** `uv run alembic upgrade head && uv run alembic downgrade -1 && uv run alembic upgrade head`; `uv run pytest BT/test_migration_v6.py BT/test_store.py BT/test_grants.py`
  - **Files:** `B/harness/schemas.py`, `B/store/models.py`, `backend/alembic/versions/0002_v6_sources.py`, `BT/test_migration_v6.py` (edits: `create_session` takes a source kind in `B/store/repo.py`; type-narrowing one-liners for the now-optional repo fields in `B/authz.py`, `B/harness/context.py`, `B/api/sessions.py`, `B/harness/runner.py`, with no behaviour change; split them into their own task if they grow past one-liners)
  - **Deps:** T39 · **Size:** M

- [x] **T58: v6 E2E**
  - (deviation: E2E 45 passed; the CI E2E job has not run, only local runs))
  - **Acceptance:**
    - `FE/documents.spec.ts`: a user with no App installation creates a Link session (mock fetcher) and an Upload session; both reach an intake node with no further input (success criterion 15); marking and submitting shows the Overview; a document session gives "Not found" to a second user.
    - `FE/checks.spec.ts`: Quiz me → answer → grading waypoint → the knowledge map shows the claim moving; a branch sibling still shows it declared.
    - The existing specs follow the Intake step (the fixture repo shows the intake node, then the Overview), and T30's secret scan also finds no Link-URL canary (a token in a query string) in logs or DB rows outside `documents`.
  - **Verify:** `npm run test:e2e`; CI E2E job green
  - **Files:** `FE/documents.spec.ts`, `FE/checks.spec.ts` (edits: existing specs, `BT/test_secret_scan.py` canary)
  - **Deps:** T52, T53, T55, T56, T30 · **Size:** S
