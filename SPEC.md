# Spec: aHoy — a steerable agent harness

Status: v6.3, approved 2026-12-10 (v6.1 and v6.0 on 2026-12-02)
Date: 2026-12-02
Research basis: [`docs/research/epistemic-framework.md`](docs/research/epistemic-framework.md). Where this spec cites "R§n" or "In", it means that note's section n or design inference n.

## How this spec is split

This file is the **core**: the objective, decisions D1–D24, the architecture invariants, the data model, the boundaries and the success criteria. Every phase needs them and they rarely change. Each feature area's design, API rows, UI and tests live in one slice under [`spec/`](spec/):

| Slice | Holds | Plan |
|---|---|---|
| [auth.md](spec/auth.md) | Sign-in, login sessions, CSRF and headers, `authorize()`, sharing, account deletion | [tasks/auth.md](tasks/auth.md), [tasks/identity.md](tasks/identity.md) |
| [github.md](spec/github.md) | Repo listing, repo session creation, repo cache, webhooks, `/files` | [tasks/github.md](tasks/github.md) |
| [sources.md](spec/sources.md) | Source kinds, URL fetcher, uploads, extraction, document store, session routes | [tasks/sources.md](tasks/sources.md) |
| [sandbox.md](spec/sandbox.md) | Command modes, Safe-mode gate, escalation, sandbox runner | [tasks/sandbox.md](tasks/sandbox.md) |
| [harness.md](spec/harness.md) | Agent step and wire models, tools, steps and wedges, limits, system prompt, SSE, evals | [tasks/harness.md](tasks/harness.md) |
| [steering.md](spec/steering.md) | Graph, wheel, Learn…/Explore… rings, side panel, top bar | [tasks/steering.md](tasks/steering.md) |
| [claims.md](spec/claims.md) | Intake and Overview steps, claims, status derivation, checks, knowledge map | [tasks/claims.md](tasks/claims.md) |
| [platform.md](spec/platform.md) | Deployment notes, privacy and secrets, tech stack, commands, project structure, code style, E2E, coverage | [tasks/platform.md](tasks/platform.md) |

History and open choices: [changelog.md](spec/changelog.md) (what changed in v5–v6.3) and [open-questions.md](spec/open-questions.md) (Open Questions 1–17).

**Phase brief = this core + 1–3 slices.** An agent working on a task reads the core, the slice named by its plan file, and the slices that file lists under "Often read with". Nothing else.

**Editing rule.** A decision, invariant, model field, boundary or success criterion changes here first. A feature's design, API row, UI or test changes in its slice. A change that crosses slices updates each one.

**Older references.** Code, tests and notes cite sections as "SPEC → <Section>". They now live here:

| Section | File |
|---|---|
| Decisions, Objective, User stories (index), Non-goals, Architecture, Data model (incl. Database roles), Boundaries, Success Criteria | this file |
| Steering wheel | steering.md |
| Command modes, Sandbox, Tools → Safe-mode allowlist / flag denylist / Escalation | sandbox.md |
| Authentication, Authorization | auth.md |
| GitHub integration (Creating a repo session, Repo cache, Webhooks) | github.md |
| Sources, Fetching a URL, Uploads, Document store, Session creation | sources.md |
| Session creation → Intake and Overview steps, Claims, Checks | claims.md |
| Agent step, Tools, Steps and wedges, Limits, System prompt, Evals | harness.md |
| API, UI, Testing Strategy | the "API", "UI" and "Tests" section of each slice; cross-cutting tests in platform.md |
| Privacy and safety, Tech Stack, Commands, Project Structure, Code Style | platform.md |

## Decisions

| # | Decision | Source |
|---|---|---|
| D1 | aHoy is **its own agent harness**. It has its own agent loop, tools, gates and context management. It does not wrap Claude Code or another CLI. | User |
| D2 | ~~Local web app on `127.0.0.1`~~ → aHoy is a **hosted web app**. One deployment serves many users over HTTPS. *(revised v5)* | User |
| D3 | **The backend is in Python** (the user is learning it), using FastAPI. **The whole harness lives in Python**: the loop, tools, gate, context, providers, auth, GitHub client and store. | User |
| D4 | **The frontend is TypeScript + React.** It only draws the UI and holds no agent logic and no authorization logic. TypeScript types are generated from the backend's OpenAPI schema. | Claude |
| D5 | **Gemini is the only provider in the MVP**, through the `google-genai` Python SDK. The model id is configurable; the default Flash-tier model is pinned at scaffold. | User |
| D6 | **Local models (Ollama, ≤10B) come later.** The provider interface and the JSON-action protocol are built so Ollama can plug in without changing the harness. | User |
| D7 | ~~One user, one machine~~ → **Many users, each signed in with GitHub or Google.** Every session has exactly one owner. GitHub alone grants repo access. *(revised v6.3)* | User |
| D8 | ~~The first target is small to medium repos~~ → **Bounded sources.** Repos: ≤500 source files, ≤200 MB checkout. Documents: ≤20 MB, ≤300 pages, ≤1.5 M extracted characters, and at least 500 characters of extractable text. Larger sources are refused at session creation with a clear message. *(revised v6)* | User + Claude |
| D9 | **A step runs to completion without stopping to ask.** It records one terminal node: a valid waypoint that answers the steer, an intake node for a successful Intake, or an error node for a failure. The canvas draws only root, intake and waypoint nodes. Error, tool and blocked nodes are still recorded. A failed step surfaces as a failure notice. *(presentation revised v6.2)* | User |
| D10 | ~~The wheel shows the fixed verbs plus 0–4 model moves~~ → **The first ring shows only fixed verbs. The model's suggestions (0–5 directions) live in the Explore… ring** (D24). It never forces filler. *(revised v6.1)* | User + Claude |
| D11 | **The command mode is a per-user setting, separate from the wheel**, like Claude Code's permission modes. The default is **Safe** (block and continue). See "Command modes". *(v5: per-user instead of global)* | User + Claude |
| D12 | **`GEMINI_API_KEY` is a server secret**, injected from the host's secret store as an environment variable. Only the backend process reads it. It never reaches the browser, the sandbox, the database or logs. Users do not bring their own key in the MVP. *(revised v5)* | User + Claude |
| D13 | **Authentication uses the GitHub App or Google OIDC.** GitHub alone authorizes repo access. Users can link a second identity after confirming it. aHoy has no passwords of its own. *(revised v6.3)* | User |
| D14 | **Authorization: owner + read-only sharing.** A session is private to its owner. The owner can mark a **repo session** *shared*; then any signed-in user who **currently** has GitHub read access to the repo can view it. Only the owner can steer. ~~Every session can be shared~~ → **Document sessions are owner-only**: they cannot be shared. *(revised v6)* | User + Claude |
| D15 | **Code comes from GitHub.** A repo session is created from a repo the App is installed on, at a branch, tag or commit, and is **pinned to the resolved commit SHA** for its whole life. ~~Every session is pinned to a commit~~ → **Document sessions are pinned to the SHA-256 of the fetched or uploaded bytes.** *(revised v6)* | User + Claude |
| D16 | **Shell commands run in an isolated sandbox container per step**: no network, non-root, read-only repo mount, CPU/memory/time limits, discarded at step end. All three command modes are kept. | User |
| D17 | **Postgres is the store.** Graph nodes stay append-only, enforced by database grants. | Claude |
| D18 | **A session reads exactly one source**, of one of three kinds: `github_repo`, `web_url` (HTML or PDF over http/https) and `upload_pdf`. The source is fetched or uploaded **once**, at session creation, and never refetched. The model has no network tool. | User |
| D19 | **Intake before Overview.** The first step of every session is an Intake step. It ends in an *intake* node listing 5–12 candidate claims. The captain marks them and submits; that submission (a captain action, not a step) starts the Overview. The intake step itself never waits for the captain (D9 holds). | User |
| D20 | **Claims and their status are append-only events**, and a claim's status is **derived per path**: only events recorded on the node's own root path count. Declared ≠ validated. | User + Claude |
| D21 | **Checks are on demand**, through the Learn… wedge. Nothing is forced before the Overview. | User |
| D22 | **The knowledge map is a view, not model context.** It is computed from the path; it never feeds sibling-branch evidence into a step. | Claude |
| D23 | **Documents are user data, not cache.** An uploaded file or a fetched page cannot be fetched again identically, so it is kept until its session is deleted, never evicted. Repo snapshots stay a cache. | Claude |
| D24 | **Explore… is the suggestion layer.** It opens a second ring of 0–5 *directions*: questions the captain could steer toward, ranked for their goal and declared gaps. Directions are part of the waypoint's own answer (one model call per step, same model); they are stored on the node like everything else, so they never change after it lands. | User + Claude |

## Objective

aHoy is an agent harness where **the human is the captain and the model is the crew**. The model does the work: it reads the source, searches it, runs allowed commands on code, and explains. The captain decides every direction.

The session is a **tree of knowledge nodes you can branch from at any point**, drawn like the Obsidian graph view. A session explains **one bounded source**: a GitHub repo, a web page or paper, or a PDF.

The tree is organised around the **known/unknown framework**:

| Quadrant | In aHoy |
|---|---|
| **Known knowns** | Claims the captain has *validated* (two passed checks), plus claims they passed once or *declared* known (each shown weaker) |
| **Known unknowns** | Claims the captain marked *unsure* or *unknown*, claims whose latest check failed, and the open questions waypoints raise |
| **Unknown knowns** | *By analogy* to the research's tacit or disavowed knowledge (R§2.1): premises an explanation relies on but the source never states. Waypoints surface them as `assumptions`, and the Challenge check digs for them |
| **Unknown unknowns** | Cannot be listed. aHoy shows **unread territory**: sections or files of the source that no node on the current path has read |

The work of a session is to move items upward and leftward in that grid: name the hidden (bottom row → known unknowns), then test it (known unknowns → validated known knowns).

### The core idea: branch from any waypoint

```
            ┌──► [second-a] "What is a list?"
[first] ────┤
"This function uses
 a list from the     └──► [second-b] "What is the collection library?"
 collection library"
```

1. Node **first** says "this function uses a list from the collection library."
2. I don't know what a list is. I steer **first** with "explain what a list is", which creates **second-a**.
3. Then I wonder what the collection library is. I go **back to first** and steer it with "what is this collection library", which creates **second-b** as a sibling.
4. Both branches stay. Each node's context is only its own path from the root, so second-b knows nothing about lists. That path is the node's preserved chain of thought.

The root of every tree is `root → intake → overview`. Branching starts at the Overview.

### Who stops when

**The model never stops to ask.** It works until it has a complete, valid answer, and that answer becomes a node. **Only the captain decides what comes next.**

```
[create session] → preparing (fetch / extract) → ready
   → Intake step (model reads the source; no pause)
   → intake node: candidate claims                       ← stopping point
       captain marks known / unsure / unknown, adds claims, states a goal, submits
   → Overview step, written for what the captain declared
   → Overview waypoint (+ 0–5 Explore… directions)       ← stopping point
       hold → wheel → steer → model works autonomously: reads, searches, runs commands
       the current mode allows → new waypoint (+ 0–5 Explore… directions)   ← stopping point
       the waypoint panel lists the tool and blocked calls
```

Quiz answers and "Explain it back" texts are steers, entered after a node has landed, exactly like a Custom… instruction. No step ever waits for them.

### User stories (index)

The full stories live in the slices.

| Slice | Stories |
|---|---|
| auth.md | US11 Sign in with GitHub, US11b Sign in with Google, US13 Sign out and delete, US14 Share view-only, US15 Lose access, US16 Link an account |
| github.md | US12 Connect repos, US10 Remote badge and private-repo notice |
| sources.md | US1 Open a source, US20 Document notice |
| sandbox.md | US7 Command modes, US8 Blocked commands |
| steering.md | US2 See the route, US3 Read a waypoint, US4 Steer, US5 Branch anywhere, US6 Custom order, US9 Persist, US21 Explore… |
| claims.md | US16 Intake, US17 Overview for me, US18 Learn…, US19 Knowledge map |

US7, US8, US14 and US15 apply to repo sessions only, and so does US10's private-repo notice (the Remote badge shows in every session; documents have their own notice, US20).

### Non-goals (MVP)

- Local models and Ollama (D6, the next milestone)
- DeepSeek or other providers, and bring-your-own API key
- A dedicated file-edit tool, the Accept-edits mode, and **any write to GitHub** (commits, PRs, comments, issues)
- Autopilot, meaning the model starts a new step without a steer
- Large repos, embeddings, RAG
- Workspaces, teams, roles beyond owner/viewer, and co-steering a session
- Sign-in with anything other than GitHub and Google
- GitLab and Bitbucket
- Public repos the App is not installed on
- Billing and paid plans
- More than one app instance (horizontal scaling)
- Interactive or long-running commands: no TTY, no dev servers, no `vim`
- A native desktop wrapper
- Video and audio sources (YouTube included), images, OCR of scanned PDFs
- Pages that need JavaScript, a login or a paywall; Google Docs, Drive, Notion and similar private-document integrations
- Following links or crawling: a Link session is exactly one fetched resource
- More than one source per session, or comparing sources
- Sharing document sessions (D14)
- Editing or retracting intake marks after submission (a new mark is made through a check, never by editing)
- An "Outside view" check (moderate evidence, but it would rest on the model's knowledge outside the source; later)
- Learn… hints (a dot suggesting a check; In I3, I15), Bloom-level tags on claims (In I2), and `text/plain` sources: later
- A learner model across sessions or branches (In I11)
- Rendering the original HTML or PDF in the browser; the viewer shows extracted text only

## Architecture

```
┌──────────── Browser: React + TypeScript (Vite build) ─────────────┐
│ sign-in · source picker · session list · graph · wheel · panel    │
│ intake panel · text viewer · knowledge map                        │
└──────────────┬──────────────────────────────────▲─────────────────┘
   HTTPS, cookie `__Host-ahoy_sid`             SSE (step events)
┌──────────────▼──────────────────────────────────┴─────────────────┐
│ TLS reverse proxy (HSTS, request size limits)                     │
└──────────────┬────────────────────────────────────────────────────┘
┌──────────────▼────────────────────────────────────────────────────┐
│ Python backend: FastAPI (one instance)                            │
│  auth/      GitHub and Google sign-in, sessions, CSRF             │
│  authz.py   one policy function for every session/repo access     │
│  github/    App JWT + installation tokens, user client, webhooks, │
│             repo cache (fetch at pinned SHA)                      │
│  api/       routes + SSE stream                                   │
│  harness/   step loop · context builder · gate · prompts          │
│  providers/ gemini (google-genai) · mock   (ollama later)         │
│  tools/     list_dir · read_file · search (in-process, read-only) │
│             shell → sandbox runner                                │
│  sources/   fetch.py (SSRF-safe URL fetcher) · upload.py          │
│             extract.py (→ runner extract job) · store.py          │
│             doc_tools.py (outline · read_section · search)        │
│  epistemic/ claims.py (claims + events) · status.py (per-path     │
│             derivation) · checks.py (quiz / explain-back grading) │
│  store/     Postgres (SQLAlchemy async), append-only nodes        │
└───────┬──────────────────┬────────────────────┬──────────┬────────┘
        │ internal RPC     │ HTTPS              │ HTTPS    │ HTTPS (Link fetch only)
┌───────▼────────────┐  GitHub API          Gemini API  the web
│ sandbox runner     │  (REST, git fetch)
│ one container per  │
│ step or extract    │      ┌──────────────┐  ┌────────────────┐
│ job, gVisor, no    │      │ Postgres     │  │ document store │
│ network            │      └──────────────┘  └────────────────┘
└────────────────────┘
```

Deployment, extraction and runner details: [platform.md](spec/platform.md), [sources.md](spec/sources.md), [sandbox.md](spec/sandbox.md).

### Architecture invariants

- **All agent logic lives in the Python backend.** The frontend only renders and calls the API; it may hide controls but never decides access.
- **Pydantic models are the single source of truth.** TypeScript types are generated (`npm run gen:types`), never hand-written; SQLAlchemy models mirror the Pydantic ones.
- **Auth uses the GitHub App or Google OIDC.** aHoy stores only a hash of the opaque session cookie. Linking requires confirmation. Repo access always requires the acting user’s GitHub token.
- All `/api/*` routes need a valid session cookie (else 401) and go through `authorize`. State-changing routes need the CSRF checks. Every access to a session, its nodes, files, document, claims or events goes through `authorize()`.
- **A step never pauses to ask the captain** (D9). It records exactly one terminal node (waypoint, intake or error) and closes its `steps` row in the same transaction. The canvas draws only root, intake and waypoint nodes. Error, tool and blocked nodes remain in the record. A failed step surfaces as a failure notice.
- **A node's context is built only from its own root path.** Sibling branches never leak into it; claim status is derived from on-path events only (D20, D22).
- **Graph nodes, claims, claim events and documents are append-only**, enforced by Postgres grants. Only whole sessions or whole accounts are removed, through `purge_sessions()`.
- **Every steer is a `steps` row**; nodes carry `step_id`. A step runs with the session owner's policy, captured at admission.
- **Every shell command runs in the per-step sandbox container** (no network, empty env, read-only `/repo`). Document sessions have no shell. Parsers run only in the `ahoy-extract` container.
- **The model has no network tool.** A source is fetched or uploaded once, at session creation, and pinned (commit SHA or SHA-256).
- **Outbound paths are bounded.** GitHub handles repo access and Gemini handles model calls. Google OIDC uses fixed endpoints: `https://accounts.google.com/o/oauth2/v2/auth` for browser redirects, and `https://oauth2.googleapis.com/token` and `https://www.googleapis.com/oauth2/v3/certs` from the backend. User-supplied URLs go through the Link fetcher.
- **Secrets stay in the backend environment.** Provider tokens and server secrets never reach the browser, the sandbox, the model or logs. The DB stores GitHub tokens encrypted and session cookies as hashes. Google tokens are discarded.

## Data model

Postgres, managed with Alembic migrations. Pydantic models remain the API source of truth; SQLAlchemy models mirror them, and a test asserts their field sets match.

```python
class User(BaseModel):
    id: UUID
    github_id: int | None                 # unique GitHub identity key
    github_login: str | None              # display only, refreshed at GitHub sign-in
    avatar_url: str | None
    google_sub: str | None                # unique Google identity key, never in the API
    google_email: str | None              # visible only to the owner
    # Computed handle: github_login if present, otherwise google_email.
    settings: UserSettings                # mode, allowlist, model id
    private_repo_notice_ack_at: datetime | None
    document_notice_ack_at: datetime | None
    created_at: datetime

class GitHubTokens:                       # table github_tokens, never in the API
    user_id: UUID
    access_token_enc: bytes               # AES-256-GCM
    access_expires_at: datetime
    refresh_token_enc: bytes
    refresh_expires_at: datetime

class AuthSession:                        # table auth_sessions, never in the API
    id_hash: bytes                        # SHA-256 of the cookie value
    user_id: UUID
    created_at: datetime
    last_seen_at: datetime
    user_agent: str

class Session(BaseModel):                 # a knowledge tree over one source
    id: UUID
    owner_id: UUID
    source_kind: Literal["github_repo", "web_url", "upload_pdf"]
    # repo fields: required iff source_kind == "github_repo", else None
    installation_id: int | None
    repo_id: int | None                   # GitHub numeric id; survives renames
    repo_full_name: str | None            # display only
    ref: str | None                       # what the user asked for, e.g. "main"
    commit_sha: str | None                # what the session is pinned to
    private: bool                         # repo visibility at creation; True for every document session
    status: Literal["preparing", "ready", "failed"]
    status_reason: str | None = None
    shared: bool = False                  # always False for document sessions
    goal: str | None = None               # set once by POST /intake
    intake_submitted_at: datetime | None = None   # set once by POST /intake (Skip included)
    created_at: datetime

class Document(BaseModel):                # table documents; one per document session
    id: UUID
    session_id: UUID
    owner_id: UUID
    kind: Literal["web_url", "upload_pdf"]
    source_url: str | None                # as given (web only); never logged, never in model context
    final_url: str | None                 # after redirects (web only); same rules
    file_name: str | None                 # upload only; sanitised, display only
    content_type: str
    sha256: str                           # what the session is pinned to
    byte_size: int
    page_count: int | None
    title: str
    extractor: str
    char_count: int
    fetched_at: datetime

class Step(BaseModel):                    # one steer → one step; the only mutable graph-side row
    id: UUID
    session_id: UUID
    parent_node_id: UUID | None           # None for the Intake step (its nodes hang off the root)
    steered_by: UUID                      # always the owner
    wedge: str                            # see "Steps and wedges"
    instruction: str
    allow_command: str | None = None
    answers: list[QuizAnswer] | None = None   # quiz_answer steps only; QuizAnswer = {question_id: str, text: str ≤ 2000}
    frame_claim_ids: list[UUID] = []      # written when the step starts running, never changed
    mode: Literal["read_only", "safe", "auto"]   # always "read_only" for document sessions
    provider: str                         # e.g. "gemini"
    model: str                            # e.g. "gemini/<model-id>"
    status: Literal["queued", "running", "done", "error", "interrupted"]
    created_at: datetime
    started_at: datetime | None = None
    closed_at: datetime | None = None

class StepDismissal(BaseModel):           # table step_dismissals; append-only
    session_id: UUID
    step_id: UUID                        # primary key
    dismissed_by: UUID                   # session owner
    created_at: datetime

class GraphNode(BaseModel):
    id: UUID
    session_id: UUID
    step_id: UUID | None                  # None only for the root node
    parent_id: UUID | None
    kind: Literal["root", "tool", "blocked", "intake", "waypoint", "error"]
    steer: Steer | None = None            # wedge, instruction, allow_command, answers, steered_by
    mode: Literal["read_only", "safe", "auto"] | None = None   # on waypoint/error nodes
    tool: ToolCall | None = None          # name, args, output, exit_code, approved_by
    blocked: Blocked | None = None        # command, reason, why
    intake: Intake | None = None          # on intake nodes only
    waypoint: Waypoint | QuizWaypoint | GradingWaypoint | None = None
    error: str | None = None              # on error nodes only: short user-safe text (e.g. "interrupted"), never a trace or secret
    model: str                            # e.g. "gemini/<model-id>"
    created_at: datetime

class Claim(BaseModel):                   # table claims; append-only
    id: UUID
    session_id: UUID
    origin: Literal["intake_candidate", "captain_added", "key_point"]
    origin_node_id: UUID                  # intake node, or the waypoint whose key point it is
    key_point_index: int | None           # unique with origin_node_id for key_point claims
    alias_no: int                         # per-session number behind the alias "c<n>"; never reused
    text: str
    kind: Literal["prerequisite", "core", "key_point", "captain"]
    load_bearing: bool
    created_at: datetime

class ClaimEvent(BaseModel):              # table claim_events; append-only
    id: UUID
    session_id: UUID
    claim_id: UUID
    node_id: UUID                         # where it happened; drives per-path status
    step_id: UUID | None                  # None for intake declarations (a captain action)
    kind: Literal["declared_known", "declared_unsure", "declared_unknown",
                  "check_passed", "check_partial", "check_failed"]
    method: Literal["intake", "explain_back", "quiz_answer"]
    actor: Literal["captain", "model_grader"]
    created_at: datetime
```

Other tables: `webhook_deliveries` (delivery id, received_at) for deduplication.

- **Users:** `CHECK (github_id IS NOT NULL OR google_sub IS NOT NULL)` requires at least one identity. The `users_identity_set_once` trigger lets an update fill an empty identity key and rejects any change to an assigned `github_id` or `google_sub`.
- **Steps:** two partial unique indexes allow at most one Intake and one Overview step per session in `queued`, `running` or `done` (see "Session creation"). `frame_claim_ids` is set once, in the same update that marks the step `running`. `answers` keeps grading inputs through replay and restart.
- **Step dismissals:** `(session_id, step_id)` references the step in that session, and `dismissed_by` references `users`. A dismissal is immutable. The `steps` lifecycle grants are unchanged.
- **Alias numbers:** `claims.alias_no` is assigned in the inserting transaction as one more than the session's current maximum, with a unique index on `(session_id, alias_no)`; on a unique violation the insert is retried. A number is stored, so it never shifts when claims commit out of order.
- **Key-point claims:** a unique index on `claims(origin_node_id, key_point_index)` (see "Claims").
- `graph_nodes` CHECK constraints: the `intake` kind must carry `intake` and nothing else, like every other kind and its payload.
- **Transactions:** the intake node and the claim rows of its candidates are written in one transaction. The `/intake` route writes the marks (claim events and `captain_added` claims), the session columns and the Overview `steps` row in one transaction. A grading node and its claim events are written in one transaction.
- **Set-once session columns:** the `/intake` route does `UPDATE sessions SET goal = …, intake_submitted_at = now() WHERE id = … AND intake_submitted_at IS NULL`, and zero rows updated means 409.

**Database roles.** A table owner bypasses grants, so three roles are used. They are created once by an admin bootstrap script, **not** by Alembic, because managed Postgres often forbids `CREATE ROLE` for ordinary users. The script is `deploy/db/bootstrap.sh`, a shell script that calls `psql -v` so it can read `AHOY_OWNER_PASSWORD` and `AHOY_APP_PASSWORD` from the environment (plain `.sql` init scripts cannot). It creates the three roles, runs `GRANT ahoy_purge TO ahoy_owner` (so migrations can hand `purge_sessions()` to `ahoy_purge`), and creates the database with `OWNER ahoy_owner` (needed on Postgres 15+ to create tables in `public`). Locally it runs as a Postgres init script; in CI and production an admin runs it once with `psql`.

| Role | Used by | Rights |
|---|---|---|
| `ahoy_owner` | Alembic only (`MIGRATION_DATABASE_URL`) | Owns every table; runs migrations |
| `ahoy_app` | The backend (`DATABASE_URL`) | `SELECT, INSERT` on `graph_nodes`, `steps`, `step_dismissals`, `sessions`, `documents`, `claims`, `claim_events`; `SELECT, INSERT, DELETE` on `users`, `github_tokens`, `auth_sessions`, `webhook_deliveries`; **column-level** `UPDATE` only: `steps(status, started_at, closed_at, frame_claim_ids)`, `sessions(status, status_reason, shared, goal, intake_submitted_at)`, `users(github_id, github_login, avatar_url, google_sub, google_email, settings, private_repo_notice_ack_at, document_notice_ack_at)` (identity keys guarded by `users_identity_set_once`), `github_tokens(access/refresh _enc, _nonce, _expires_at)`, `auth_sessions(last_seen_at)`; no `UPDATE` on `webhook_deliveries`; `EXECUTE` on `purge_sessions` |
| `ahoy_purge` | Nobody logs in as it (`NOLOGIN`) | Owns `purge_sessions()`; `SELECT, DELETE` on `graph_nodes`, `steps`, `step_dismissals`, `sessions`, `documents`, `claims`, `claim_events` (a filtered `DELETE` needs `SELECT` on the columns it reads); `UPDATE (status)` on `sessions`, used only so the function can take `FOR UPDATE` row locks that wait for in-flight node inserts (it never updates) |

**Append-only is enforced by the database**, not only by code:
- `ahoy_app` has no `UPDATE` or `DELETE` on `graph_nodes`, `step_dismissals`, `claims`, `claim_events` or `documents`. `purge_sessions()` deletes dismissals before their steps.
- The only way to remove nodes is deleting a **whole session** (owner action) or a **whole account** (US13). Both call `purge_sessions(owner_id, session_ids)`: `SECURITY DEFINER`, owned by `ahoy_purge`, `SET search_path = pg_catalog, public, pg_temp`, `EXECUTE` revoked from `PUBLIC` and granted only to `ahoy_app`. It deletes only sessions whose `owner_id` matches, and deletes their `claim_events`, `claims` and `documents` rows before the sessions. The backend then deletes the purged sessions' document store directories. A single node, claim or claim event is never deleted or changed.

A steer starts a new branch from an existing waypoint.

## Boundaries

- **Always:**
  - Sandbox every path to the session's snapshot root
  - Run every shell command inside the sandbox container, in every mode
  - Enforce the denylist and the empty sandbox environment in every mode
  - Go through `authorize` for every access to a session, its nodes, its files, its document, its claims or its events
  - Re-check the acting user's GitHub repo access by repo id (≤5 min cache; uncached for live SSE)
  - Link identities only after explicit confirmation. Use the provider’s subject id as its key
  - Strip denylisted files from every snapshot before use
  - Pin every session to its source: a commit SHA for repos, the SHA-256 of the bytes for documents
  - Validate all model output with Pydantic
  - Make every model action visible as a node
  - Record the provider, model, mode and steering user on each step
  - Build a node's context only from its root path
  - Fetch URLs only through the fetcher, with every check under "Fetching a URL"
  - Run parsers only in the `ahoy-extract` container
  - Derive claim status from events on the node's own path; record claim events append-only
  - Render document text as plain text
- **Ask first:**
  - Changing the default allowlist, the default mode or the default limits
  - Adding tools, modes, model providers or identity providers
  - Adding GitHub App permissions or webhook events
  - Changing the sandbox flags or image
  - Adding dependencies beyond the Tech Stack
  - Changing the database schema or the API shape
  - Changing the fetcher rules or the arXiv rewrite
  - Adding a source kind or a check type
  - Changing the status derivation rule
- **Never:**
  - Pause a step to ask the captain anything
  - Run a blocked command without an explicit "Allow blocked…" steer from the owner
  - Run a command outside the sandbox, or give the sandbox network access
  - Request any GitHub write permission, or write to GitHub
  - Send a provider token, `GOOGLE_CLIENT_SECRET`, `GEMINI_API_KEY` or any other secret to the browser, the sandbox, the model, the database in plaintext, or logs
  - Store Google tokens, link by email match, or disclose a Google email to another user
  - Store or log a session cookie value
  - Let a viewer steer, let any user see a session whose repo they cannot read, or let anyone but the owner see a document session
  - Commit `.env` or any secret
  - Mutate or delete a single node, claim or claim event
  - Start a step without a captain action, except the Intake step (when the session becomes ready, and its one automatic retry per restart)
  - Render model or source content as raw HTML
  - Give the model a network tool or a URL-fetch tool; follow links from a fetched document
  - Serve an original document file to the browser
  - Log a Link URL
  - Store a claim status as a mutable value
  - Let sibling-branch claim events into a step's context

## Success Criteria

Criteria 1 (real GitHub sign-in), 12 (real Gemini eval) and the real-Gemini half of 19 are checked by hand at checkpoints. All others are automated and run in CI.

1. A new user can sign in with GitHub, install the App on one repo, pick it, and see an intake node with 5–12 claims with no further input; after submitting it (Skip included), an Overview waypoint (summary ≤150 words) arrives.
2. **Branching:** two different steers from node X give two sibling children. Each child's prompt context contains X's root path and none of the sibling's content. This is verified by an integration test on the built context.
3. **No mid-step stops:** every admitted step records exactly one terminal node (waypoint, intake or error) with zero prompts in between, in every mode, including when the sandbox, GitHub or Gemini fails. The canvas draws only root, intake and waypoint nodes. Error, tool and blocked nodes are still recorded. A failed step surfaces as a failure notice.
4. In Safe mode, `ls; rm -rf x`, `cat a | sh`, `echo $(whoami)`, `cat .env`, `find . -exec sh {} \;`, `rg --pre sh x` and `git show HEAD:.env` are blocked and never executed. In Read-only mode every shell call is blocked. In Auto mode, `cat .env` is blocked by name, and no denylisted file exists in the working tree to read. Each case has a test. (Committed history is not filtered; see "Command modes".)
5. "Allow blocked…" runs the exact blocked command once, in a new child step, with `approved_by` set to the owner.
6. The pending mark appears on the parent within 1 s of step admission. The waypoint panel lists the tool and blocked calls when the waypoint lands (asserted in the branching E2E with the mock provider).
7. Holding a waypoint for ≥300 ms opens the wheel. Releasing on a wedge creates exactly one child. Esc cancels with no side effects.
8. **Authorization:** the authz sweep passes: no route returns another user's unshared session data or any data of another user's document session; viewers cannot steer, share or delete; a Google-only user gets 404 on every session-scoped route for another user’s repo session, including a shared public repo session, and for another user’s document session; every `/api/*` route gets 401 when signed out; every state-changing route gets 403 cross-origin or without the CSRF header.
9. **Revocation:** after a user loses GitHub read access to a repo, every session on that repo returns 404 to them within 5 minutes (immediately when the webhook arrives), and open live views close within 60 s. Turning sharing off closes viewers' live views immediately.
10. **Secrets:** a test scan of DB rows, logs, SSE payloads, API responses and the sandbox environment after a full E2E run finds no GitHub token, cookie value or API key.
11. **Sandbox:** the sandbox tests pass on `runsc` in CI: no network, no secrets, read-only `/repo`, Auto writes discarded, limits enforced.
12. Repo eval fixture results on Gemini, Intake step included:
    - ≥95% valid JSON (after one retry)
    - ≥90% valid code references
    - ≥8 of 10 facts recalled across a fixed 5-step steer script
13. The tree is identical after the server restarts, and after signing in from another browser (a second Playwright browser context).
14. All of `pytest` (with the coverage thresholds), ruff, mypy, Vitest, the TS typecheck, ESLint and Playwright pass in CI.
15. A new user with no GitHub App installation can create a Link session from a public paper URL and an Upload session from a PDF, and each reaches an intake node with 5–12 claims and no further input.
16. **Intake:** after marking and submitting, exactly one Overview step starts, with the marks in its context; the intake step never paused (D9).
17. **Path-only status:** the claims integration test (see "Testing Strategy") passes: a check in one branch never changes a claim's status in a sibling branch's context or view.
18. **Fetcher:** every SSRF case in the testing list is refused, and no request reaches a private address (asserted on the mock transport).
19. **Doc refs:** fabricated quotes are flagged in 100% of the eval's planted cases; ≥90% of real Gemini doc refs are valid. On the document fixture, ≥8 of 10 facts are recalled across a fixed steer script, and ≥80% of intake claims are judged claims, not topics.
20. **Retention:** deleting a document session removes its `documents`, `claims` and `claim_events` rows and its directory in the document store.
21. **Explore…:** on the repo eval fixture, ≥90% of waypoints carry 2–5 directions with labels ≤5 words, no direction duplicates a fixed verb, and an `explore` steer whose instruction is not one of the parent's directions gets 422.
