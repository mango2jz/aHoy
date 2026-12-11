# aHoy

**Generated:** 2026-11-24 · **Updated:** 2026-12-02

## Purpose

aHoy is a steerable agent harness. The human is the "captain" and steers an LLM through any bounded source (a GitHub repo, a web page or paper, or a PDF) by holding the mouse on a waypoint to open a radial steering wheel. Every session starts with a known-knowns intake: the model proposes the claims the source relies on, and the captain marks what they know before the Overview. Every explanation becomes a waypoint in a branchable tree, laid out like the Obsidian graph view. Every tool call is listed on its waypoint.

**Status:** the spec is v6.3, approved 2026-12-10. Phase 9 (T59–T64, Google sign-in and confirmed account linking) was built and reviewed on 2026-12-10; Checkpoint I is pending. Phases 1–3 (T1–T9, T12, T19–T23, T25, T26, T31–T38) are built and reviewed; Checkpoint C was committed on 2026-11-30 ("checkpoint C: github login, initial node layouts"), but its checks in `tasks/plan.md` → Checkpoint C (CI, real GitHub + Gemini, readability review) are not ticked yet. Phases 4–7 (T10, T11, T13–T18, T24, T27–T30) were built and reviewed on 2026-12-02 to 2026-12-05. Phase 8 (v6, T39–T58) was built and reviewed on 2026-12-08 and committed as `72d8e5f`. Checkpoint H is pending (its human checks are in `tasks/plan.md`). `tasks/build-status.md` records what was built and every deviation.

## Key Files

| File | Description |
|------|-------------|
| `SPEC.md` | The **core** spec (v6.3, approved 2026-12-10): objective, decisions D1–D24, user-story index, non-goals, architecture and its invariants, the data model and DB roles, the boundaries and the 21 success criteria. It also maps every old "SPEC → Section" reference to its new file |
| `spec/` | One slice per capability: `auth.md`, `github.md`, `sources.md`, `sandbox.md`, `harness.md`, `steering.md`, `claims.md`, `platform.md` (each with its design, API rows, UI and tests), plus `changelog.md` and `open-questions.md` |
| `docs/research/epistemic-framework.md` | The research note behind v6 (cited in SPEC.md as R§n and In) |
| `DESIGN.md` | The **UI design system** ("The Phylogeny Figure"): colors (OKLCH tokens), typography, layout, shapes, components, named rules and Do's/Don'ts. **Binding for every UI change** (see UI Rules below) |
| `design/sketch/` | The static HTML **UI reference**: `index.html` (hub), `main.html` (workspace, wheel live), `start.html` (first run), `blocked.html`, `error.html`, `settings.html`, plus `sketch.css` (the token values) and `chart.js` (chart and wheel drawing, synthetic data). Open these for how a screen should look; do not copy them into the app as-is |

## Subdirectories

| Directory | Purpose |
|-----------|---------|
| `tasks/` | The implementation plan (index, dependency graph, checkpoints), one task file per capability (64 tasks in all) and the build status (see `tasks/AGENTS.md`) |

| `backend/` | Python FastAPI app with the whole harness |
| `frontend/` | React + TypeScript UI only; every screen follows `DESIGN.md` and the `design/sketch/` examples |
| `design/` | `sketch/`: the static HTML screens that show the target look (see UI Rules) |
| `docs/research/` | Research notes; `epistemic-framework.md` is the basis for v6 |

## For AI Agents

### Working In This Directory
- **Read the phase brief before any change: `SPEC.md` (core) + the 1–3 `spec/` slices the task's plan file names.** Do not load the other slices. If a decision changes, update the spec first (core or slice, see `SPEC.md` → How this spec is split), then the code.
- **Pick work in dependency order** from `tasks/plan.md` (phase index, dependency graph) and the capability file it links to (`tasks/<capability>.md`). Check off acceptance criteria as you go. Stop at each **Checkpoint** (in `plan.md`) for human review.
- **Subagents write all the Python**, the harness core included (plan.md Open Question 1 was settled as option (a); see `tasks/build-status.md`).
- **Git repo on `main`.** Commit only when the user asks.
- **Before any UI work** (a component, a screen, a style, an icon, copy shown on screen), read `DESIGN.md` and open the matching sketch in `design/sketch/` (see UI Rules).

### UI Rules (from DESIGN.md, never break these)
`DESIGN.md` is the source of truth for how the UI looks; `design/sketch/` shows it. If the two disagree, `DESIGN.md` wins; fix the sketch or ask. If a screen has no sketch, derive it from `DESIGN.md` and say so in the task notes. A change to the design itself goes into `DESIGN.md` first, then the code (same order as the spec).
- **Screen → sketch:** workspace and wheel → `main.html`; first run / new session → `start.html`; blocked command → `blocked.html`; failure notice → `error.html`; settings → `settings.html`. Tokens → `sketch.css`; chart and wheel geometry → `chart.js`; the hub is `index.html`.
- **Use the tokens, never raw values.** Colors, type, spacing and radii come from `DESIGN.md` (mirrored in `sketch.css`) as CSS variables. No hard-coded hex or off-scale pixel values, no new typeface (only Atkinson Hyperlegible Next and Mono), no dark or cream ground.
- **Cobalt (`route`) marks the active route and the act of steering only.** Not links, buttons, selection or any off-route mark.
- **Red means error or Auto mode only** (Auto always carries its triangle glyph); **blocked is slate with a slash.** No other hue carries state.
- **Numbers are mono.** Every count, step number, line number and time uses Atkinson Hyperlegible Mono with tabular figures; a waypoint's step number is the same in the chart, the path trail and the panel.
- **No cards or boxes in the reading panel.** Hierarchy comes from type, 1px rules and the cobalt trail.
- **Only the steering wheel floats.** No shadow on anything else.
- **No nautical ornament** (anchors, ropes, ship wheels) and no dark-IDE / glowing-node-graph / chat-column look. The metaphor lives in the words.
- **Cytoscape and the custom SVG wheel must reproduce the sketch's marks** (disc sizes, knock-out strokes, labels).
- **Done for UI work** means: compared side by side with the matching sketch at 1440 × 900, every focusable element shows the focus ring, and no Do/Don't in `DESIGN.md` is broken. Say which sketch you compared against.
- **Never ship the sketch files.** They use synthetic data (the fake repo "pocketwiki") and load fonts from Google Fonts; the app self-hosts its fonts.

### Architecture Invariants (from SPEC.md, never break these)
- **All agent logic lives in the Python backend.** The frontend only renders and calls the API.
- **Pydantic models are the single source of truth.** TypeScript types are generated with `npm run gen:types` and never hand-written.
- **Every access to a session, its nodes, files or events goes through `authorize()`** (`authz.py`). Owner steers; viewers of a shared session only read; for repo sessions everyone must currently have GitHub read access to the repo (≤5 min cache); document sessions are owner-only. Unseeable sessions return 404.
- **Auth uses the GitHub App or Google OIDC.** GitHub alone grants repo access. Linking a second identity requires confirmation. Opaque cookie (`__Host-ahoy_sid` in prod, `ahoy_sid` in dev/test), stored only as a hash. Mock sign-in (`/auth/mock/login`) exists only in dev/test with the matching `--github mock` or `--google mock` flag. State-changing requests need `Origin == APP_ORIGIN` and `X-Ahoy-CSRF: 1`.
- **The GitHub App has `Contents: read` + `Metadata: read` only.** aHoy never writes to GitHub. Repo sessions are pinned to a commit SHA; document sessions to the SHA-256 of their bytes.
- **Every shell command runs in the per-step sandbox container** via `ahoy-runner` (gVisor in prod/CI, runc in macOS dev; no network, empty env, read-only `/repo`, Auto mode works on a tmpfs copy). No GitHub token or secret ever enters it. Denylisted files are stripped from every snapshot.
- **Every steer is a `steps` row**; nodes carry `step_id`. Repo access is checked by numeric repo id.
- **A step never pauses to ask the captain.** It always ends in exactly one waypoint, intake or error node.
- **A node's context is built only from its own path from the root.** Sibling branches must never leak into it.
- **Graph nodes are append-only**, enforced by Postgres grants (no `UPDATE`/`DELETE` for `ahoy_app`). Only whole-session or whole-account purge, via `purge_sessions()`. Roles come from `deploy/db/bootstrap.sh`; Alembic runs as `ahoy_owner`.
- **The command mode is a per-user setting** (Read-only / Safe / Auto), separate from the wheel. The denylist (`.env*`, `*.pem`, `*.key`, `id_*`) and the scrubbed shell environment apply in every mode.
- **Claim status is derived per path, never stored.** Claims and claim events are append-only (no `UPDATE`/`DELETE` for `ahoy_app`); a claim's status comes only from events on the node's own root path, so a check in one branch never changes a sibling branch's context or view. Declared is never validated; `validated` needs two passes.
- **Document sessions are owner-only and have no shell.** No sharing (422), 404 for everyone else, no repo check; document tools only, `mode = "read_only"`, no sandbox step container.
- **The model has no network tool.** A source is fetched or uploaded once, at session creation. The URL fetcher (`sources/fetch.py`) is the only new outbound path: http/https on 80/443, every resolved address public, connect to the checked IP, no proxies, checked redirects, size and time caps. A Link URL is never logged and never enters model context.
- **Parsers run only in the `ahoy-extract` container** (no network, only the input file mounted, no secrets, 60 s wall-clock kill). Original documents are never served to the browser; extracted text is rendered as plain text.
- **Secrets (`GEMINI_API_KEY`, GitHub App key/secrets, `TOKEN_ENCRYPTION_KEY`) live only in the backend environment.** They never reach the browser, the sandbox, the model, logs, or the DB in plaintext. GitHub user tokens are stored AES-GCM encrypted.

### Testing Requirements
- **Backend:** `cd backend && uv run pytest && uv run ruff check . && uv run ruff format --check . && uv run mypy src`
- **Frontend:** `cd frontend && npm test && npm run typecheck && npm run lint`
- **E2E:** `cd frontend && npm run test:e2e`, against the backend started with `--provider mock --github mock --google mock`
- Automated tests never call real Gemini or real GitHub. Use the mock provider and mock GitHub. Real Gemini is only for manual checkpoints and `ahoy-eval`.

### Ask First (from SPEC.md → Boundaries)
- Changing the default allowlist or the default mode
- Adding tools, modes, providers or dependencies beyond the Tech Stack
- Adding GitHub App permissions or webhook events; changing sandbox flags or image
- Changing the database schema or the API shape

## Dependencies

### External (planned, pinned at scaffold)
- **Backend:**
  - Python ≥3.12 (3.15 installed) managed with uv
  - FastAPI, uvicorn, Pydantic v2, pydantic-settings, `google-genai`, `pathspec`, `sse-starlette`
  - SQLAlchemy 2 async + asyncpg, Alembic, httpx, PyJWT[crypto], cryptography
  - pytest, ruff, mypy
- **Frontend:**
  - Node ≥22 (26 installed), Vite, React 19, TypeScript 5
  - Cytoscape.js + `cytoscape-fcose`, `react-markdown`, `shiki`, `openapi-typescript`
  - Vitest, Playwright
- **Infra:** PostgreSQL 16, Docker + gVisor (sandbox runner), TLS reverse proxy
- **Optional:** ripgrep for `search`

## Manual Notes

Notes under this heading are written by humans and preserved on regeneration.
