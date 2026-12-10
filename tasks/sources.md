# Plan: Sources

Tasks for the SSRF-safe fetcher, extraction, document tools and doc refs, Link and Upload sessions, the source tabs and intake panel UI, the text viewer. Index, dependency graph and checkpoints: [plan.md](plan.md). Status and deviations: [build-status.md](build-status.md).

**Phase brief:** [SPEC.md](../SPEC.md) (core) + [spec/sources.md](../spec/sources.md), [spec/harness.md](../spec/harness.md) (document tools, `DocRef`), [spec/claims.md](../spec/claims.md) (intake panel).

Paths are relative to the repo root. `B` = `backend/src/ahoy`, `BT` = `backend/tests`, `F` = `frontend/src`, `FE` = `frontend/e2e`. Sizes and the definition of done: [plan.md → Task conventions](plan.md#task-conventions). Tasks are in build order.

## Phase 8: v6: sources and known knowns

- [x] **T43: SSRF-safe fetcher** ⚠
  - **Acceptance:**
    - `sources/fetch.py` follows SPEC → Fetching a URL: http/https on ports 80/443 only, no `user:pass@`; one resolution, every address unwrapped (IPv4-mapped), NAT64 and 6to4 refused, and every address `is_global` and not multicast, else `url_not_public`; the request goes to the checked IP with the host in `Host` and as SNI, certificate verified against the host; `trust_env=False`; at most 3 redirects, each re-checked; 10 s connect and a 30 s `asyncio.timeout` around the whole fetch; `Accept-Encoding: identity` and a 20 MB cap on decoded bytes; the SPEC's request headers, no cookies or auth; the arXiv `abs` → `pdf` rewrite; type sniffed from the first bytes.
    - The URL never appears in logs or error messages: `httpx`/`httpcore` loggers at `WARNING`, errors re-raised `from None`, logs record source kind and host only.
    - A mock fetch path for dev and test (serving the document fixture), refused unless `AHOY_ENV` is `dev` or `test`, like `--github mock`.
    - Every case in SPEC → Testing Strategy → Fetcher has a test, and no request reaches a private address, asserted on the mock transport (success criterion 18).
  - **Verify:** `uv run pytest BT/test_fetch.py`
  - **Files:** `B/sources/fetch.py`, `BT/test_fetch.py` (edit: logger levels in `B/logging.py`)
  - **Deps:** T21 · **Size:** S

- [x] **T44: `ahoy-extract` image and extraction** ⚠
  - (deviation: pypdf default mode kept, so a PDF yields about one paragraph per page))
  - **Acceptance:**
    - `runner/extract.Dockerfile`: a pinned image with Python, `trafilatura` and `pypdf` only. The entry point turns `/in` into `ExtractedDocument` JSON on stdout (≤30 MB): HTML sections split at `h1`–`h3` with `s0` before the first heading; PDF one section per page (`p1`…), paragraphs split on blank lines after line-joining.
    - The runner's fourth call `extract(session_id, original_path)` starts one container with the shell sandbox's flags (`--network none`, non-root, read-only root, env only `PATH` and `LANG`, `--memory 1g`, `--cpus 1`, gVisor in prod and CI), mounts only the original read-only at `/in`, and kills it after 60 s wall clock.
    - `sources/extract.py` validates the JSON with Pydantic and writes `extracted.json`; a crash, timeout or invalid output → `extract_failed`; under 500 characters → `too_little_text`; over 1.5 M characters or 300 pages → `too_large`; encrypted PDF → `encrypted_pdf`.
    - CI's sandbox job builds the image and runs the extraction suite on `runsc`.
  - **Verify:** `uv run pytest BT/test_extract.py -m sandbox` (scanned PDF, encrypted PDF, a parser that sleeps is killed at 60 s, no network, nothing readable but `/in`, invalid stdout, identical `extracted.json` across two runs)
  - **Files:** `runner/extract.Dockerfile`, `B/extract/main.py`, `B/runner/server.py`, `B/sources/extract.py`, `BT/test_extract.py` (edits: `B/runner/docker.py`, `B/sandbox/runner_client.py`, CI sandbox job)
  - **Deps:** T24, T40 · **Size:** M

- [x] **T47: Document tools and doc-ref checks**
  - **Acceptance:**
    - `outline()`, `read_section(section_id, start_par=1)` (≤12 000 characters, paragraphs prefixed `¶n`) and `search(query)` (literal, case-insensitive, ≤50 hits as `section_id ¶n: …snippet…`) run in the backend against `extracted.json`.
    - The tool set is chosen by the session's source kind; a document step that calls `shell` (or any tool outside its set) fails validation. Document steps record `mode = "read_only"` and never start a sandbox container.
    - `DocRef` checks: the section exists, `1 ≤ start_par ≤ end_par ≤` its paragraph count, and the NFKC-normalised, whitespace-collapsed, case-folded quote is a substring of those paragraphs. A ref of the wrong kind for the source is invalid. Basis follows from the checked refs.
  - **Verify:** `uv run pytest BT/test_doc_tools.py BT/test_docref.py` (correct quote passes; fabricated quote, wrong section, out-of-range paragraph and a code ref in a document session are flagged)
  - **Files:** `B/sources/doc_tools.py`, `B/harness/loop.py`, `BT/test_doc_tools.py`, `BT/test_docref.py`
  - **Deps:** T41, T44 · **Size:** M

- [x] **T45: Document store, Link and Upload sessions, document notice** ⚠
  - (deviation: mock fetcher is tied to `--github mock`; owner/kind is enforced by the `complete_document` guard, not a composite FK or migration; `source_url`/`final_url` live on the `documents` row))
  - **Acceptance:**
    - `POST /api/sessions {source}` takes the repo or Link source; `POST /api/sessions/upload` takes one multipart PDF `file`. Link and Upload: 409 `document_notice_required` until `POST /api/me/document-notice`; then the session limit and "at least 2 steps left today" (429 `quota_exceeded`, nothing created) — both before an upload body is read; then the `Session` (`preparing`) row only, 201 (no `documents` row yet). The repo route also gets the 2-steps check.
    - Uploads: PDF by `%PDF-` magic bytes only; the 20 MB cap enforced by the app while streaming into `${DOC_STORE_DIR}/.incoming/<random>/`, renamed to `<session_id>/` after the session row commits, deleted on failure; file name stripped of path parts and control characters, ≤200 characters, display only.
    - Background preparation: fetch (T43; the URL is held in memory only), size check, extract (T44), limits, then one transaction inserts the complete `documents` row, sets `ready` and creates the Intake step (T48); failures set `failed` with the SPEC reasons; a session still `preparing` at server start becomes `failed` (`interrupted`). The store is read-only after extraction, never evicted, and a daily sweep removes directories without a `documents` row and `.incoming` leftovers older than 1 hour.
    - Deleting a document session removes its `documents`, `claims` and `claim_events` rows and its directory (success criterion 20).
    - A user with no GitHub App installation can create Link and Upload sessions that reach an intake node (success criterion 15, API half).
  - **Verify:** `uv run pytest BT/test_api_documents.py BT/test_authz_sweep.py` (non-PDF bytes refused, 25 MB body cut off, `../` name sanitised, notice 409, quota 429, retention)
  - **Files:** `B/sources/store.py`, `B/sources/upload.py`, `B/api/sessions.py`, `B/api/me.py`, `BT/test_api_documents.py` (wiring: `python-multipart` in `pyproject.toml`, `DOC_*`/`FETCH_TIMEOUT_S`/`EXTRACT_TIMEOUT_S` in `B/config.py` and `.env.example`, the 21 MB upload-route limit in `deploy/Caddyfile`, sweep rows)
  - **Deps:** T43, T44, T46, T47, T48, T29 · **Size:** M

- [x] **T53: Intake panel, source tabs, document notice**
  - (deviation: the "Reading title…" status is dropped: the title exists only after extraction))
  - **Acceptance:**
    - Home: "New session" has Repo, Link and Upload tabs; Link shows "Fetching `host`…" then "Reading *title*…"; refusals show their reason; a 409 `document_notice_required` shows the document notice, and acknowledging retries. The session list shows the source-kind icon and title and host or file name for documents.
    - Intake panel: title, summary, claims with a three-way toggle (none selected) and a load-bearing marker; only touched toggles are sent; "Add a claim" (≤10, own toggle), goal, Start and Skip; Retry with the reason when the Intake or Overview step failed.
    - Sign-in page sentence: what aHoy reads (code from repos you choose, and pages or PDFs you give it) and where it goes (Google Gemini).
    - Graph: the intake node is a diamond between the root and the Overview, and pulses gently before submission.
  - **Verify:** `npm test` (only touched toggles sent, Skip sends an empty body, notice flow, Retry)
  - **Files:** `F/home/source-tabs.tsx`, `F/intake/intake-panel.tsx`, `frontend/tests/intake.test.ts` (edits: `F/graph/to-elements.ts`, `F/home/session-list.tsx`)
  - **Deps:** T45, T49 · **Size:** M

- [x] **T54: Document API and text viewer** ⚠
  - **Acceptance:**
    - `GET /api/sessions/{id}/document?section=&start=&end=` serves extracted text for document sessions through `authorize`; the original file is never served.
    - The text viewer renders the text as **plain text** (never markdown or HTML) with the quoted passage highlighted; "Open original" links to `final_url` with `rel="noopener noreferrer nofollow"` for Link sessions only.
  - **Verify:** `uv run pytest BT/test_api_document.py BT/test_authz_sweep.py` and `npm test` (plain text only, quote highlight)
  - **Files:** `B/api/document.py`, `F/panel/text-viewer.tsx`, `BT/test_api_document.py`, `frontend/tests/text-viewer.test.ts`
  - **Deps:** T45, T46, T47 · **Size:** M
