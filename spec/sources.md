# Spec slice: Sources — Link and Upload documents, fetcher, extraction, document store

Part of [SPEC.md](../SPEC.md) (v6.2). Read the core first; this slice holds the three source kinds, the SSRF-safe fetcher, uploads, extraction and session creation.
Decisions: D8, D18, D23 · Plan: [tasks/sources.md](../tasks/sources.md) · Often read with: [harness.md](harness.md) (document tools, `DocRef` checks), [claims.md](claims.md) (Intake step)

## User stories

- **US1 Open a source:** "New session" offers three tabs:
  - **Repo:** I choose a repo and a branch (default: the repo's default branch), or paste a tag or commit SHA. aHoy resolves it to a commit and shows "Preparing `owner/repo` @ `abc1234`…" while it fetches the code.
  - **Link:** I paste an `http(s)` URL to a page or a PDF. aHoy fetches it once, shows "Fetching `host`…" (there is no "Reading *title*…" step: the title exists only after extraction, so the panel shows the title once the session is ready). An arXiv `abs` link is turned into its PDF link.
  - **Upload:** I drop a PDF (≤20 MB).

  When the source is ready, the intake node appears (US16). aHoy refuses, with a clear reason, a page that needs JavaScript or a login (too little text), a scanned PDF with no text layer, a source over the limits, or a URL that points at a private network.
- **US20 Document notice:** The first time I create a Link or Upload session, aHoy shows a one-time notice that the document's text will be sent to Google, and I must acknowledge it.

## Architecture notes

- **The URL fetcher runs in the backend**, at session creation only. It is never callable by the model. Its rules are under "Fetching a URL".
- **Extraction runs in the sandbox runner**, because the parsers (`lxml` is C code) handle hostile files and a process on the host could read the backend `.env`. The `extract` call starts one container from a separate pinned image, `ahoy-extract` (Python with `trafilatura` and `pypdf` only), with the same flags as the shell sandbox: gVisor in prod and CI, `runc` in macOS dev, `--network none`, non-root, read-only root, no environment beyond `PATH` and `LANG`, `--memory 1g`, `--cpus 1`. The original is bind-mounted read-only at `/in`. `/tmp` is an empty read-only tmpfs (`--tmpfs /tmp:ro,nosuid,nodev,noexec,size=1m`), so gVisor does not add its own writable one and both runtimes behave the same. Nothing else is mounted, and the container writes `ExtractedDocument` JSON (≤ 30 MB) to stdout. The runner kills it after **60 s wall clock**. The backend validates the JSON with Pydantic and writes `extracted.json`. A crash, a timeout or invalid output sets the session `failed` with `extract_failed`.
- **Document tools run in the backend** against `extracted.json`, like the read-only file tools. Document sessions never start a sandbox step container.

## Sources (D18)

| Kind | Pinned by | Content model | Ref type | Tools |
|---|---|---|---|---|
| `github_repo` | commit SHA | files and lines | `CodeRef` | `list_dir`, `read_file`, `search`, `shell` |
| `web_url` | SHA-256 of the fetched bytes, `fetched_at`, final URL | sections and numbered paragraphs | `DocRef` | `outline`, `read_section`, `search` |
| `upload_pdf` | SHA-256 of the uploaded bytes | sections (one per page) and numbered paragraphs | `DocRef` | `outline`, `read_section`, `search` |

**Extracted document** (`extracted.json`, written once, never changed):

```python
class Paragraph(BaseModel):
    n: int                          # 1-based within its section; the anchor "¶n"
    text: str

class Section(BaseModel):
    id: str                         # "s1", "s2", … for HTML; "p1", "p2", … (one per page) for PDF
    title: str                      # heading text for HTML; "Page 12" for PDF
    paragraphs: list[Paragraph]

class ExtractedDocument(BaseModel):
    extractor: str                  # e.g. "trafilatura/<version>" or "pypdf/<version>"; pinned
    title: str
    sections: list[Section]
    char_count: int
```

- **HTML:** main-content extraction with `trafilatura` (boilerplate, navigation and ads removed). Sections split at `h1`–`h3`. Text before the first heading is section `s0`.
- **PDF:** `pypdf`, text per page. One section per page, so refs read "p. 12 ¶3". Paragraphs split on blank lines after line-joining.
- **Type:** decided by the first bytes, not only the `Content-Type` header. `%PDF-` is a PDF. Anything else must be declared `text/html` or `application/xhtml+xml` and decode as text. Everything else is refused (`unsupported_type`).
- **Refusals (the session goes `failed` with the reason):** extracted text under 500 characters (`too_little_text`: JavaScript page, login wall or scanned PDF), over 1.5 M characters or 300 pages (`too_large`), an encrypted PDF (`encrypted_pdf`), or an unsupported type.

## Fetching a URL

The fetcher is the only outbound network path besides GitHub and Gemini, and it is user-triggered. Rules, all enforced in `sources/fetch.py` and covered by tests:
- **Scheme and port:** `http` or `https` only, ports 80 and 443 only. No credentials in the URL (`user:pass@`).
- **Address check:** the host is resolved once. Every resolved address is unwrapped first (IPv4-mapped IPv6 to IPv4), NAT64 (`64:ff9b::/96`, `64:ff9b:1::/48`), 6to4 (`2002::/16`), IPv4-compatible (`::/96`) and IPv4-translated (`::ffff:0:0:0/96`) addresses are refused outright, and the fetch is refused (`url_not_public`) unless **every** address is `ipaddress.ip_address(...).is_global` and not multicast. That covers loopback, RFC 1918, RFC 4193, link-local (including `169.254.169.254`), carrier-grade NAT, reserved and unspecified ranges.
- **No DNS rebinding:** the request goes to the **checked IP** (`https://<ip>/path`), with the original host name in the `Host` header and as the TLS SNI name (`extensions={"sni_hostname": host}` in `httpx`). The certificate is verified against that name, as normal.
- **No proxies:** the client is built with `trust_env=False`, so `HTTP(S)_PROXY` and `.netrc` cannot bypass the pinned IP.
- **Redirects:** followed manually, at most 3, and every hop repeats the scheme, port and address checks.
- **Limits:** 10 s connect, and an `asyncio.timeout(30)` around the **whole** fetch (httpx timeouts are per operation). The request sends `Accept-Encoding: identity`, and the 20 MB cap is counted on the **decoded** bytes anyway, so a compressed bomb is cut off.
- **Request:** `GET`, no cookies, no auth, `User-Agent: aHoy-fetch/<version> (+<APP_ORIGIN>/about/fetch)`, `Accept: text/html, application/pdf;q=0.9`. No user data in the request.
- **arXiv:** `https://arxiv.org/abs/<id>` is rewritten to `https://arxiv.org/pdf/<id>` before fetching. No other site-specific rules.
- **The URL is user data.** It may carry a private token in its query string. It is stored on the document row and shown to the owner only. It is **never logged**: the `httpx` and `httpcore` loggers are set to `WARNING`, fetch exceptions are re-raised as aHoy errors without the URL (`from None`), and logs record the source kind and host only. **`source_url` and `final_url` never enter model context.**

## Uploads

- An upload creates its session in one request: `POST /api/sessions/upload` (multipart: one `file` field). There is no staging area.
- Only PDFs, checked by the `%PDF-` magic bytes, not only the declared type.
- The 20 MB cap is enforced **by the app while streaming** the body (dev has no proxy). The reverse proxy's request size limit is raised to 21 MB for this route only.
- The file name is kept for display only (`Document.file_name`), stripped of path parts and control characters, at most 200 characters. It is never used as a path.

## Document store (D23)

- Path: `${DOC_STORE_DIR}/<session_id>/original.<pdf|html>` and `extracted.json`. Made read-only after extraction.
- One document per session, owned by the session's owner. No sharing between users or sessions, so no dedupe.
- Never evicted. Deleted when the session is purged: `purge_sessions()` deletes the `documents` rows, and the backend then deletes the directories of the purged session ids. A daily sweep removes directories with no `documents` row (crash safety).

## Session creation

Two routes: `POST /api/sessions {source}` (JSON) with `source` one of `{kind: "github_repo", repo_id, ref?}` or `{kind: "web_url", url}`, and `POST /api/sessions/upload` (multipart) for PDFs.
- **Repo:** steps 1–7 under "GitHub integration"; step 7 starts the Intake step.
- **Link and Upload:**
  1. If the user has not acknowledged the document notice (`POST /api/me/document-notice`), return 409 `document_notice_required`. Nothing is created.
  2. Per-user session limit and quota checks (see "Limits").
  3. Create the `Session` (`status = "preparing"`) and return 201. The client polls as for repo sessions. **No `documents` row yet:** its fields are only known after extraction, and `ahoy_app` cannot update it.
  - **Upload order:** checks 1 and 2 run **before the body is read**. Then the file is streamed, within the size cap, to `${DOC_STORE_DIR}/.incoming/<random>/`. After the session row commits, that directory is renamed to `<session_id>/`. If anything fails, it is deleted, and the daily sweep removes leftovers in `.incoming` older than 1 hour.
  4. In the background: fetch (Link; the URL is held in memory until then), check the size, run the extract job, check the extraction limits, then, **in one transaction**, insert the complete `documents` row, set `status = "ready"` and create the Intake step. A session still `preparing` at server start is set `failed` with `interrupted` (the URL was never stored, so it cannot be resumed; the owner creates a new session). Any failure sets `status = "failed"` with a reason shown to the user (`url_not_public`, `fetch_failed`, `too_large`, `unsupported_type`, `too_little_text`, `extract_failed`, `encrypted_pdf`).

Intake and Overview step rules (one live at a time, recovery, retry routes) are in [claims.md → Intake and Overview steps](claims.md#intake-and-overview-steps).

## API

All `/api/*` rules from the core apply (cookie, `authorize`, CSRF).

| Method | Path | Purpose |
|---|---|---|
| `POST` | `/api/me/document-notice` | Acknowledge the one-time document notice (US20) |
| `GET` | `/api/sessions` | The user's own sessions (hidden if repo access is lost) |
| `POST` | `/api/sessions` | `{source}`: `{kind: "github_repo", repo_id, ref?}` or `{kind: "web_url", url}` (see "Session creation"). 409 `private_repo_notice_required` or `document_notice_required`, 422 with a reason (too large, bad ref, …; a 422 body never echoes the request input or its context, so a Link URL cannot leak through a validation error), 429 `quota_exceeded`. Returns the session as `preparing`; fetch, extraction and the Intake step run in the background |
| `POST` | `/api/sessions/upload` | Multipart, one PDF `file`; same checks and responses as `POST /api/sessions` |
| `GET` | `/api/sessions/{id}` | Session metadata (incl. `status`) + full node list + steps (owner or viewer). Session metadata also carries `source_kind` and the nullable document label fields `doc_title`, `doc_host` (the host only, never the full URL) and `doc_file_name` (Upload); the repo fields are null for document sessions. Each step includes `wedge`, `error` (the user-safe error text, or `null`) and `dismissed` (whether a dismissal exists). Sends a strong `ETag` over the response body with `Cache-Control: private, no-cache` and `Vary: Cookie`; a request whose `If-None-Match` matches gets `304` with no body. `authorize()` runs first on every request, 304 included, so a 304 is never sent to someone who would get 404 (added 2026-12-02 for the session page's 3 s poll) |
| `DELETE` | `/api/sessions/{id}` | Purge the whole session (owner only) |
| `GET` | `/api/sessions/{id}/document?section=&start=&end=` | Text viewer source for document sessions (the `/files` equivalent). For a Link session it also returns `final_url` to the owner only, for "Open original"; no other response, log or model context carries it |

## UI

- **Session list (home):** the user's sessions with a source-kind icon, status, last activity and a "Shared" marker; repo, ref and pinned short SHA for repos; title and host (Link) or file name (Upload) for documents. "New session" has three tabs:
  - **Repo:** the **repo picker** (search, then a "branch, tag or SHA" field prefilled with the default branch; a branch dropdown needs a branch-list API and is deferred), with "Install on GitHub" when no repo is available. Picking a private repo for the first time shows the private-repo notice.
  - **Link:** a URL field. **Upload:** a PDF drop zone. The first Link or Upload session shows the document notice.

## Tests

- **Backend unit tests (pytest):**
  - **Fetcher (no real network):** every refused address class (IPv4, IPv6, IPv4-mapped, NAT64, 6to4), a redirect to a private address, DNS rebinding (first lookup public, second private: the connection still goes to the first), `HTTPS_PROXY` set in the environment (ignored), `user:pass@` URLs, non-80/443 ports, non-http schemes, the 20 MB cut-off on decoded bytes (a gzip bomb), a slow-drip body against the 30 s whole-fetch limit, a PDF served as `text/html` (sniffed as PDF), a wrong type, and that the URL appears neither in captured logs (httpx loggers included) nor in error messages
  - **Upload:** non-PDF bytes with a PDF content type refused; a 25 MB body cut off by the app while streaming (no proxy in the test); a file name with `../` and control characters is sanitised
- **Backend integration tests (pytest, mock provider, `--github mock` / `respx`, real Postgres, `httpx.AsyncClient`):**
  - Session creation: private repo without acknowledgement → 409; a Link or Upload session without the document notice → 409; truncated tree → 422; status goes `preparing` → `ready` → Intake step → intake node
  - **Retention:** deleting a document session removes its `documents`, `claims` and `claim_events` rows and its document store directory
- **Sandbox tests (need Docker + gVisor; run in CI and before release):**
  - **Extraction:** a scanned PDF (no text layer) → `too_little_text`; an encrypted PDF → `encrypted_pdf`; a parser that blocks (sleeps) is killed at 60 s wall clock and the session ends `failed`; the container has no network and cannot read anything but `/in`; invalid JSON on stdout → `extract_failed`; `extracted.json` is identical across two runs (stable anchors)
