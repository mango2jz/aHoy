# Spec slice: Platform — deployment, privacy, stack, commands, layout, style, cross-cutting tests

Part of [SPEC.md](../SPEC.md) (v6.3). Read the core first; this slice holds what every phase shares: deployment notes, privacy and secrets, the tech stack, commands, project structure, code style, E2E and coverage.
Decisions: D2, D3, D4, D12, D17 · Plan: [tasks/platform.md](../tasks/platform.md) · Often read with: the slice of the feature you are building

## Deployment notes (from Architecture)

- FastAPI serves the built frontend and the API from one origin (`APP_ORIGIN`). In dev, the Vite dev server proxies `/api`, `/auth` and `/webhooks` to the backend, and **the browser only ever talks to the Vite origin**: `APP_ORIGIN=http://127.0.0.1:5173` and the dev GitHub App's callback is `http://127.0.0.1:5173/auth/github/callback`.
- The backend listens only on the internal network behind the TLS proxy. It trusts `X-Forwarded-*` headers only from the proxy's address.
- MVP runs a single backend instance, so step events are fanned out in-process. Horizontal scaling is a non-goal.

## Privacy and safety

- **Everything in the context goes to Google** while Gemini is the provider. The badge is always on, private repos need a one-time acknowledgement (US10), and so do documents: the one-time document notice (US20) covers Link and Upload sessions.
- **Source content is untrusted input.** Repo files and documents can contain prompt injection. The blast radius is bounded by: the sandbox (no network, no secrets), no write permission on GitHub at all, no network tool for the model, markdown without raw HTML, and a CSP that blocks outbound requests from the page. In document sessions it is smaller still: no shell, no network, no writes, no raw HTML.
- The denylist applies to `read_file`, `search`, `shell` and `/files` in every mode.
- **A Link URL is treated as a secret-bearing value:** never logged, never sent anywhere but the fetch itself and the owner's own API responses, never in model context.
- **The fetcher is an SSRF surface.** Its rules ("Fetching a URL") are a Boundary, and changing them is Ask first.
- **Parsers handle hostile files.** They run only in the `ahoy-extract` container (no network, nothing mounted but the one input file, no secrets, a wall-clock kill). Original files are never served to the browser.
- Secrets live only in the host's secret store and the backend's environment: `GEMINI_API_KEY`, `GITHUB_APP_PRIVATE_KEY`, `GITHUB_CLIENT_SECRET`, `GOOGLE_CLIENT_SECRET`, `GITHUB_WEBHOOK_SECRET`, `TOKEN_ENCRYPTION_KEY`, `DATABASE_URL`, `MIGRATION_DATABASE_URL`, `AHOY_OWNER_PASSWORD`, `AHOY_APP_PASSWORD`. None are in the repo; `.env` is for local dev only and is gitignored.
- Non-secret settings: `APP_ORIGIN`, `AHOY_ENV` (`dev` | `test` | `prod`), `GITHUB_APP_ID`, `GITHUB_APP_SLUG`, `GITHUB_CLIENT_ID`, `GOOGLE_CLIENT_ID`, `GEMINI_MODEL`, `ALLOWED_MODELS`, `TRUSTED_PROXY_IPS`, `REPO_CACHE_DIR`, `REPO_CACHE_MAX_GB`, `GIT_HISTORY_DEPTH`, `MAX_CONCURRENT_STEPS`, `USER_MAX_RUNNING_STEPS`, `USER_MAX_DAILY_STEPS`, `USER_MAX_SESSIONS`, `AHOY_SANDBOX_RUNTIME`, `RUNNER_SOCKET`, `DOC_STORE_DIR`, `DOC_MAX_BYTES`, `DOC_MAX_PAGES`, `DOC_MAX_CHARS`, `FETCH_TIMEOUT_S`, `EXTRACT_TIMEOUT_S`. `.env.example` lists every name, secret or not, with no values.
- **Google identity:** `google_email` is personal data. Only the owner sees it, for account display and account-delete confirmation. Account deletion removes it. Google tokens are discarded after verification and never stored.
- Logs never contain cookies, tokens, keys, file contents or model prompts. Request logs record user id, route, status and latency.
- **Data retention:** sessions, nodes, documents, claims and claim events are kept until the owner deletes them or the account. Repo snapshots are a cache and can be evicted at any time; documents are not (D23). Deleting an account removes every row tied to the user and revokes the GitHub grant with `DELETE /applications/{client_id}/grant`, refreshing the user token first if needed. Skip the grant revoke when the user has no GitHub tokens, including Google-only users. Revocation is best-effort: if it fails, the local data is still deleted and the failure is logged (without the token).

## Tech Stack

- **Backend:**
  - Python 3.12+, managed with **uv**
  - FastAPI, uvicorn, Pydantic v2, pydantic-settings, `google-genai`, `pathspec`, `sse-starlette`
  - **v5 additions:** SQLAlchemy 2 (async) + `asyncpg`, Alembic, `httpx` (GitHub API), `PyJWT[crypto]` (App JWT, RS256), `cryptography` (AES-GCM)
  - **v6 additions:** `python-multipart` (FastAPI file uploads)
  - **Extraction image only** (`ahoy-extract`, never in the backend's dependencies): `trafilatura` (HTML main-text extraction; check the licence at pin time; Apache-2.0 in recent versions) and `pypdf` (PDF text, BSD)
  - Tooling: pytest, pytest-asyncio, pytest-cov, `respx` (mock GitHub HTTP), ruff (lint + format), mypy (strict)
- **Frontend:**
  - Node 22 LTS, TypeScript 5.x (strict), Vite, React 19
  - Cytoscape.js and `cytoscape-fcose`, `react-markdown`, `shiki`, `openapi-typescript`
  - Tooling: Vitest, Playwright, ESLint, Prettier
- **Infrastructure:** PostgreSQL 16, Docker Engine + gVisor (`runsc`) for the sandbox runner, two pinned container images (`ahoy-sandbox` for shell steps, `ahoy-extract` for document extraction), a TLS reverse proxy (Caddy) that also rate-limits `/auth/*` and allows 21 MB bodies on the upload route only
- **CI:** GitHub Actions on Linux runners: backend and frontend checks, E2E with Postgres + runner, and the sandbox suite on `runsc`
- **Optional:** ripgrep (`rg`) for faster search
- Exact versions are pinned at scaffold.

## Commands

```bash
# one-time (local dev)
cp .env.example .env                         # fill in values; APP_ORIGIN=http://127.0.0.1:5173, AHOY_ENV=dev
docker compose up -d postgres                # local Postgres; runs deploy/db/bootstrap.sh on first start
docker build -t ahoy-sandbox runner/         # sandbox image
docker build -t ahoy-extract -f runner/extract.Dockerfile runner/   # extraction image
cd backend && uv sync && uv run alembic upgrade head        # as ahoy_owner (MIGRATION_DATABASE_URL)
cd frontend && npm install

# dev (three terminals)
cd backend && uv run ahoy-runner                            # sandbox runner on the host (runc on macOS)
cd backend && uv run ahoy serve --reload                    # API on 127.0.0.1:4317
cd frontend && npm run dev                                  # browser uses 127.0.0.1:5173 only; proxies /api /auth /webhooks

# dev without GitHub or Gemini: sign in at /auth/mock/login?user=alice
cd backend && uv run ahoy serve --provider mock --github mock

# single-origin run
cd frontend && npm run build
cd backend && uv run ahoy serve                             # serves UI + API

# quality
cd backend && uv run pytest --cov=ahoy --cov-branch          # -m sandbox tests need Docker + the runner
cd backend && uv run ruff check . && uv run ruff format --check . && uv run mypy src
cd frontend && npm run gen:types             # regenerate TS types from backend OpenAPI
cd frontend && npm test && npm run typecheck && npm run lint
cd frontend && npm run test:e2e              # playwright; backend with --provider mock --github mock

# evals
cd backend && uv run ahoy-eval --model gemini/<model-id>
```

`--github mock` replaces GitHub with an in-process fake (fixed users, repos and access rules, a local fixture repo as the snapshot). It is refused at startup unless `AHOY_ENV=dev` or `test`.

## Project Structure

```
backend/
  pyproject.toml
  alembic/            → migrations (tables, grants to ahoy_app, purge_sessions() owned by ahoy_purge)
  src/ahoy/
    cli.py            → `ahoy serve`, `ahoy-runner`, `ahoy-eval`
    app.py            → FastAPI app factory, router and middleware wiring, static UI mount
    security.py       → CSRF middleware, security headers, trusted-proxy handling
    logging.py        → request logging + secret redaction filter
    config.py         → pydantic-settings (all secrets from env)
    runner/           → sandbox runner service (Unix socket server, docker CLI driver, extract jobs)
    extract/          → the entry point run inside the ahoy-extract container (trafilatura, pypdf)
    evals/            → `ahoy-eval` runner and scorer
    auth/             → github_oauth.py (login/callback/refresh), sessions.py (cookie ↔ auth_sessions),
                        crypto.py (AES-GCM), deps.py (current_user)
    authz.py          → authorize(user, session, action), repo-access cache
    github/           → app_client.py (JWT, installation tokens), user_client.py, webhooks.py,
                        repo_cache.py (fetch at SHA, LRU), mock.py
    api/              → me.py, repos.py, sessions.py (incl. the upload route), sharing.py, steer.py,
                        events.py, files.py, intake.py, claims.py, document.py, coverage.py
    harness/
      loop.py         → step loop, runaway guard, block-and-continue, tool set and answer model by kind
      context.py      → source map + captain's frame + root-path builder
      gate.py         → modes, allowlist, chaining + denylist checks
      prompts/        → system prompt per source kind; intake, overview, quiz, grading, challenge
      schemas.py      → Turn, Waypoint, refs, Intake, checks, GraphNode, Step, events
      events.py       → per-step in-process channels, SSE replay + live fan-out
      limits.py       → per-user quotas, global step queue
    providers/        → base.py (Protocol), gemini.py, mock.py   (ollama.py later)
    tools/            → fs.py, search.py, shell.py (→ runner client)
    sandbox/          → paths.py (resolution, denylist), runner_client.py
    sources/          → fetch.py (SSRF-safe fetcher), upload.py, extract.py (runner client),
                        store.py (document store), doc_tools.py
    epistemic/        → claims.py, status.py (per-path derivation), checks.py
    store/            → db.py, models.py, repo.py (append-only node writes)
  tests/              → unit + integration (pytest)
  evals/              → fixture/ (≈30-file repo with runnable tests; also the --github mock snapshot), facts.yaml,
                        doc_fixture/ (a self-written ~20-page paper as PDF and HTML), doc_facts.yaml
runner/               → Dockerfile for the pinned sandbox image; extract.Dockerfile for ahoy-extract
deploy/
  db/bootstrap.sh     → creates ahoy_owner, ahoy_app, ahoy_purge and the database (admin, once; psql -v)
  Caddyfile           → TLS, HSTS, /auth/* rate limit
.github/workflows/    → ci.yml
frontend/
  package.json
  src/
    api/              → generated types + fetch/SSE client (sends X-Ahoy-CSRF)
    auth/             → sign-in page, signed-in guard, avatar menu
    home/             → session list, source tabs (repo picker, link, upload), private-repo and document notices
    intake/           → intake panel
    settings/         → settings page (mode, allowlist, model, inaccessible sessions, delete account)
    graph/            → Cytoscape wrapper, styling, path highlight
    wheel/            → radial menu + hold/drag gesture hook
    panel/            → waypoint panel, code viewer, text viewer, quiz form, verdicts, basis badges, tool output
    map/              → knowledge map
    app/              → top bar, mode switch, share toggle, layout
  tests/              → vitest
  e2e/                → playwright
docker-compose.yml    → postgres (dev; mounts deploy/db/bootstrap.sh as an init script)
.env.example          → names of every variable, no values
docs/research/        → research notes behind the spec (epistemic-framework.md)
SPEC.md
```

## Code Style

```python
# Python: typed, small async functions, Pydantic at every boundary, no global state.
async def run_shell(cmd: str, ctx: StepContext) -> ToolResult | Blocked:
    decision = gate.check(cmd, mode=ctx.mode, policy=ctx.policy, pre_authorized=ctx.allow_command)
    if decision.blocked:
        return Blocked(command=cmd, reason=decision.reason, why=ctx.current_why)
    return await ctx.runner.run(
        step_id=ctx.step_id,          # container started lazily by start_step on first call
        argv=decision.argv,           # None in Auto mode → `/bin/sh -c cmd` in /work
        shell_cmd=decision.shell_cmd,
        timeout_s=30,
    )
```

```python
# Every route gets the session through authz, never straight from the store.
@router.get("/api/sessions/{session_id}")
async def get_session(session_id: UUID, user: CurrentUser, deps: Deps) -> SessionView:
    session = await deps.authz.load_session(user, session_id, Action.VIEW)   # 404/403 inside
    return await deps.store.session_view(session)
```

```ts
// TS: components draw state; all decisions come from the API.
export function useStep(stepId: string) {
  return useEventSource<StepEvent>(`/api/steps/${stepId}/events`);
}
```

**Python:**
- `snake_case` for modules and functions, `PascalCase` for classes
- mypy strict; no `Any` except at the raw JSON boundary, which is parsed into Pydantic immediately
- ruff handles both lint and format

**TypeScript:**
- kebab-case files, camelCase functions, PascalCase components
- No `any`
- Never hand-write API types; they are generated
- The UI may hide controls a user cannot use, but it never decides access; the API does

## API

All `/api/*` rules from the core apply (cookie, `authorize`, CSRF).

| Method | Path | Purpose |
|---|---|---|
| `GET` | `/api/health` | Liveness: provider, model id, GitHub mode. The only `/api/*` route without auth; no secrets |

## Tests (cross-cutting)

- **Backend integration tests (pytest, mock provider, `--github mock` / `respx`, real Postgres, `httpx.AsyncClient`):**
  - `ahoy_app` cannot `UPDATE` or `DELETE` a `graph_nodes` row; `purge_sessions` refuses another owner's session
- **E2E (Playwright, backend with `--provider mock --github mock --google mock`):**
  1. Sign in (mock), see an empty session list, pick the fixture repo, see the intake node, submit it, and see the Overview.
  2. Hold a node, pick a wedge, and see a child appear.
  3. Go back to the parent, steer again, and see a sibling (the first / second-a / second-b case).
  4. Switch mode and see the badge change.
  5. A blocked command shows its badge, and "Allow blocked…" works.
  6. Reload, and the tree is intact.
  7. Share the session; a second mock user with repo access opens it view-only; a third without access gets "Not found".
  8. Sign out, and `/api/me` returns 401.
  9. Link (mock fetcher) and Upload sessions reach the intake node; marking and submitting shows the Overview.
  10. Quiz me → answer → grading waypoint → the knowledge map shows the claim moving; a branch sibling still shows it declared.
- **Coverage:** at least 85% for `backend/src/ahoy`, and 100% branch coverage for `authz.py` and `harness/gate.py`, enforced with `pytest --cov-fail-under` in CI.
