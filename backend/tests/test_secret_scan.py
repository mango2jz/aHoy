"""T30: the secret-leak scan over what an E2E run leaves behind (success criterion 10).

`frontend/e2e/global-setup.ts` gives the backend and runner a canary for every secret setting
and writes `manifest.json`; the shared Playwright fixture records API bodies, SSE payloads
and Set-Cookie values; `global-teardown.ts` adds a sandbox `env` capture, a dump of every
public table (as `ahoy_owner`) and the backend, runner and Vite logs. This test first checks
that the dump is complete (so an empty one cannot pass), then scans every artifact for the
canaries (and the binary key's base64/hex/raw forms), GitHub token shapes and the cookie
values. Hits name the file, offset and secret, never the secret's value.

Skips when the artifact directory is absent, unless AHOY_REQUIRE_SCAN=1 (CI's E2E job).
"""

import base64
import json
import os
import re
import typing
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import quote

import pytest
from pydantic import SecretStr

from ahoy.config import Settings
from ahoy.store.models import Base

SCAN_DIR = Path(
    os.environ.get("AHOY_SCAN_DIR")
    or Path(__file__).resolve().parents[2] / "frontend" / "e2e-artifacts" / "secret-scan"
)
REQUIRED = os.environ.get("AHOY_REQUIRE_SCAN") == "1"

MANIFEST = "manifest.json"
DOCUMENTS_DUMP = "db/documents.txt"  # the one table that may hold a Link URL
COOKIE_JAR = "cookies.jsonl"  # the browser's own Set-Cookie record: cookies belong there
TOKEN_RE = re.compile(rb"gh[pousr]_[A-Za-z0-9_]{16,}")  # ghp_ gho_ ghu_ ghs_ ghr_
# The schema the dump must cover: every model table, plus Alembic's own.
EXPECTED_TABLES = set(Base.metadata.tables) | {"alembic_version"}
# Tables every E2E run writes to: an empty dump of one means the dump is not this run's.
NON_EMPTY_TABLES = ("users", "sessions", "steps", "graph_nodes", "github_tokens", "auth_sessions")
LOGS = ("logs/backend.log", "logs/runner.log", "logs/prompts.jsonl")
REQUEST_LINE = re.compile(rb"\brequest user=")
BROWSER_BODY = re.compile(rb"^=== [A-Z]+ https?://", re.MULTILINE)  # not `request`/`teardown`
CDP_SSE = re.compile(rb"^=== sse ", re.MULTILINE)
PEM_LINE = 64


def secret_settings() -> set[str]:
    """Every SecretStr setting of ahoy.config.Settings, as its environment variable name."""
    names = set()
    for name, info in Settings.model_fields.items():
        if SecretStr in typing.get_args(info.annotation) or info.annotation is SecretStr:
            names.add(name.upper())
    return names


@dataclass(frozen=True)
class Needle:
    label: str  # what to report: never the value
    value: bytes = field(repr=False)


def mask(label: str, value: bytes) -> str:
    return f"{label} ({len(value)} bytes)"


def canary_forms(name: str, value: str) -> list[Needle]:
    """The canary and, for binary secrets, its encodings; PEM keys by body line."""
    if name == "TOKEN_ENCRYPTION_KEY":
        raw = base64.b64decode(value + "=" * (-len(value) % 4), altchars=b"-_")
        std = base64.b64encode(raw)
        forms = {
            "base64url": value.encode(),
            "base64": std,
            "base64 unpadded": std.rstrip(b"="),
            "hex": raw.hex().encode(),
            "HEX": raw.hex().upper().encode(),
            "raw bytes": raw,
        }
        return [Needle(f"{name} [{form}]", v) for form, v in forms.items()]
    if "-----BEGIN" in value:
        body = [ln.strip() for ln in value.splitlines() if ln.strip() and "-----" not in ln]
        der = base64.b64decode("".join(body))
        needles = [
            Needle(f"{name} [PEM line {i + 1}]", ln.encode())
            for i, ln in enumerate(body)
            if len(ln) == PEM_LINE
        ]
        middle = der[len(der) // 2 : len(der) // 2 + 32]
        needles.append(Needle(f"{name} [DER hex]", middle.hex().encode()))
        needles.append(Needle(f"{name} [DER bytes]", middle))
        return needles
    raw = value.encode()
    needles = [
        Needle(name, raw),
        Needle(f"{name} [hex]", raw.hex().encode()),
        Needle(f"{name} [HEX]", raw.hex().upper().encode()),
    ]
    # base64 of the text at each of the three byte alignments it can sit at inside a longer
    # encoded blob: only the 4-char groups that hold canary bytes alone are fixed.
    for shift in range(3):
        enc = base64.b64encode(b"\0" * shift + raw)
        whole = (shift + len(raw)) // 3 * 4
        lead = (shift * 4 + 2) // 3
        form = enc[lead:whole]
        for alphabet, text in (("base64", form), ("base64url", form.translate(_URLSAFE))):
            needles.append(Needle(f"{name} [{alphabet} @{shift}]", text))
    if name.endswith("_URL"):
        for safe in ("/", ""):
            quoted = quote(value, safe=safe).encode()
            if quoted != raw:
                needles.append(Needle(f"{name} [quoted safe={safe!r}]", quoted))
    return needles


_URLSAFE = bytes.maketrans(b"+/", b"-_")


@dataclass
class Artifacts:
    root: Path
    manifest: dict[str, typing.Any] = field(repr=False)  # holds the secrets: never printed

    def files(self, *exclude: str) -> list[Path]:
        skip = {self.root / e for e in exclude}
        return sorted(p for p in self.root.rglob("*") if p.is_file() and p not in skip)

    def rel(self, path: Path) -> str:
        return path.relative_to(self.root).as_posix()


def completeness_problems(root: Path) -> list[str]:
    """Everything that would make a clean scan meaningless."""
    problems: list[str] = []
    manifest_path = root / MANIFEST
    if not manifest_path.is_file():
        return [f"{MANIFEST} is missing"]
    manifest = json.loads(manifest_path.read_text())
    if manifest.get("complete") is not True:
        # Step names only: an error's text could quote a request body or a value.
        steps = sorted({str(e).split(":", 1)[0] for e in manifest.get("errors") or []})
        problems.append(f"teardown did not finish (failed steps: {steps or 'unknown'})")
    canaries = manifest.get("canaries") or {}
    missing = secret_settings() - set(canaries)
    if missing:
        problems.append(f"no canary for secret settings {sorted(missing)}")
    link = manifest.get("link_url_canary")
    if not isinstance(link, str) or len(link) < 8:
        problems.append("no Link-URL canary in the manifest")
    short = sorted(n for n, v in canaries.items() if len(v) < 8)
    if short:
        problems.append(f"canaries too short to scan for: {short}")
    if len(set(manifest.get("cookies") or [])) < 2:
        problems.append("fewer than 2 distinct cookie values were captured")

    tables_path = root / "db" / "tables.json"
    if not tables_path.is_file():
        problems.append("db/tables.json is missing (no table discovery)")
    else:
        dump = json.loads(tables_path.read_text())
        tables = set(dump.get("tables") or [])
        if not tables >= EXPECTED_TABLES:
            problems.append(f"discovered tables lack {sorted(EXPECTED_TABLES - tables)}")
        for table in sorted(tables | EXPECTED_TABLES):
            if not (root / "db" / f"{table}.txt").is_file():
                problems.append(f"table {table} was not dumped")
        rows = dump.get("rows") or {}
        empty = [t for t in NON_EMPTY_TABLES if not rows.get(t)]
        if empty:
            problems.append(f"no rows in {empty}")

    for log in LOGS:
        p = root / log
        if not p.is_file() or p.stat().st_size == 0:
            problems.append(f"{log} is missing or empty")
    api = root / "api-bodies.log"
    bodies = len(BROWSER_BODY.findall(api.read_bytes())) if api.is_file() else 0
    if bodies < 1:
        problems.append("no browser-recorded API bodies")
    backend_log = root / "logs" / "backend.log"
    requests = len(REQUEST_LINE.findall(backend_log.read_bytes())) if backend_log.is_file() else 0
    if requests < max(1, bodies // 10):
        problems.append(
            f"backend.log has {requests} `request user=` lines for {bodies} browser bodies "
            "(the ahoy logger is not writing)"
        )
    sse = root / "sse.log"
    if not sse.is_file() or not CDP_SSE.search(sse.read_bytes()):
        problems.append("no SSE payloads were recorded from the browser")
    env = root / "sandbox-env.txt"
    if not env.is_file() or b"PATH=" not in env.read_bytes():
        problems.append("sandbox env capture is missing (no PATH= line)")
    return problems


def aborted_run(root: Path) -> bool:
    """Teardown never finished: no manifest, or one not marked complete."""
    manifest_path = root / MANIFEST
    if not manifest_path.is_file():
        return True
    try:
        return json.loads(manifest_path.read_text()).get("complete") is not True
    except ValueError:
        return True


def load_artifacts(root: Path, required: bool) -> Artifacts:
    """The artifacts to scan; skip (or fail, when required) if there are none to trust."""
    if not root.is_dir():
        msg = f"no secret-scan artifacts at {root} (run `npm run test:e2e` first)"
        if required:
            pytest.fail(msg)
        pytest.skip(msg)
    if not required and aborted_run(root):
        pytest.skip(f"incomplete artifacts from an aborted E2E run; re-run E2E or delete {root}")
    problems = completeness_problems(root)
    if problems:  # every scan below errors out too: an incomplete dump never passes
        pytest.fail("secret-scan artifacts are incomplete:\n  " + "\n  ".join(problems))
    return Artifacts(root, json.loads((root / MANIFEST).read_text()))


@pytest.fixture(scope="module")
def artifacts() -> Artifacts:
    return load_artifacts(SCAN_DIR, REQUIRED)


def find(artifacts: Artifacts, needles: list[Needle], files: list[Path]) -> list[str]:
    hits = []
    for path in files:
        data = path.read_bytes()
        for needle in needles:
            at = data.find(needle.value)
            while at >= 0:
                hits.append(f"{artifacts.rel(path)} @ {at}: {mask(needle.label, needle.value)}")
                at = data.find(needle.value, at + 1)
    return hits


def test_artifacts_are_complete(artifacts: Artifacts) -> None:
    assert artifacts.files(MANIFEST), "nothing to scan"


def test_no_canary_appears_anywhere(artifacts: Artifacts) -> None:
    needles = [
        n
        for name, value in artifacts.manifest["canaries"].items()
        for n in canary_forms(name, value)
    ]
    hits = find(artifacts, needles, artifacts.files(MANIFEST))
    assert not hits, "secret canaries leaked:\n  " + "\n  ".join(hits)


DOCUMENT_PASSAGE = re.compile(rb"^=== GET \S+/api/sessions/[0-9a-f-]+/document\?", re.MULTILINE)


def without_passage_bodies(data: bytes) -> bytes:
    """api-bodies.log minus the owner's document-passage responses: they carry `final_url` on
    purpose, for the viewer's "Open original" link. Records start at `=== ` lines."""
    records = re.split(rb"(?m)^(?==== )", data)
    return b"".join(r for r in records if not DOCUMENT_PASSAGE.match(r))


def test_link_url_canary_stays_in_the_documents_table(artifacts: Artifacts) -> None:
    """The token in documents.spec's Link URL query string: logs, API bodies (except the
    document-passage response that serves "Open original"), SSE payloads, prompts and every
    table dump except `documents` must never hold it (spec/sources.md)."""
    needles = canary_forms("LINK_URL_CANARY", artifacts.manifest["link_url_canary"])
    hits = []
    for path in artifacts.files(MANIFEST, DOCUMENTS_DUMP):
        data = path.read_bytes()
        if path.name == "api-bodies.log":
            data = without_passage_bodies(data)
        for needle in needles:
            at = data.find(needle.value)
            while at >= 0:
                hits.append(f"{artifacts.rel(path)} @ {at}: {mask(needle.label, needle.value)}")
                at = data.find(needle.value, at + 1)
    assert not hits, "the Link URL canary leaked outside `documents`:\n  " + "\n  ".join(hits)


def test_link_url_canary_reached_the_documents_table(artifacts: Artifacts) -> None:
    # Guards the scan above: a Link session was really created with the canary URL.
    needles = canary_forms("LINK_URL_CANARY", artifacts.manifest["link_url_canary"])
    assert find(artifacts, needles[:1], [artifacts.root / DOCUMENTS_DUMP]), (
        "documents.spec's Link URL never reached the documents table"
    )


def test_no_github_token_appears_anywhere(artifacts: Artifacts) -> None:
    hits = []
    for path in artifacts.files(MANIFEST):
        for m in TOKEN_RE.finditer(path.read_bytes()):
            hits.append(f"{artifacts.rel(path)} @ {m.start()}: {m.group()[:4].decode()}… token")
    assert not hits, "GitHub-shaped tokens leaked:\n  " + "\n  ".join(hits)


def test_no_cookie_value_outside_the_cookie_jar(artifacts: Artifacts) -> None:
    # The DB keeps only a hash of the session cookie, so the raw value belongs nowhere else.
    needles = [
        Needle(f"cookie #{i + 1}", v.encode()) for i, v in enumerate(artifacts.manifest["cookies"])
    ]
    hits = find(artifacts, needles, artifacts.files(MANIFEST, COOKIE_JAR))
    assert not hits, "cookie values leaked:\n  " + "\n  ".join(hits)


def test_canary_forms_cover_the_binary_key() -> None:
    key = base64.urlsafe_b64encode(bytes(range(32))).decode().rstrip("=")
    values = {n.value for n in canary_forms("TOKEN_ENCRYPTION_KEY", key)}
    assert bytes(range(32)) in values
    assert bytes(range(32)).hex().encode() in values
    assert base64.b64encode(bytes(range(32))) in values


@pytest.mark.parametrize("manifest", [None, {"canaries": {}}, {"canaries": {}, "complete": False}])
def test_aborted_run_skips_unless_required(
    tmp_path: Path, manifest: dict[str, object] | None
) -> None:
    if manifest is not None:
        (tmp_path / MANIFEST).write_text(json.dumps(manifest))
    with pytest.raises(pytest.skip.Exception, match="aborted E2E run"):
        load_artifacts(tmp_path, required=False)
    with pytest.raises(pytest.fail.Exception, match="incomplete"):
        load_artifacts(tmp_path, required=True)


def test_complete_manifest_with_a_missing_dump_fails_even_unrequired(tmp_path: Path) -> None:
    (tmp_path / MANIFEST).write_text(json.dumps({"canaries": {}, "complete": True}))
    with pytest.raises(pytest.fail.Exception, match=r"tables\.json is missing"):
        load_artifacts(tmp_path, required=False)


@pytest.mark.parametrize("offset", range(6))
def test_canary_forms_find_text_base64_at_any_alignment(offset: int) -> None:
    canary = "AIzaCanaryGemini0123456789abcdef"
    blob = base64.b64encode(b"x" * offset + canary.encode() + b"tail")
    assert any(n.value in blob for n in canary_forms("GEMINI_API_KEY", canary))
    url = base64.urlsafe_b64encode(b"?" * offset + canary.encode() + b"~~")
    assert any(n.value in url for n in canary_forms("GEMINI_API_KEY", canary))


def test_canary_forms_cover_hex_of_text_canaries() -> None:
    canary = "AIzaCanaryGemini0123456789abcdef"
    values = {n.value for n in canary_forms("GEMINI_API_KEY", canary)}
    assert canary.encode().hex().encode() in values
    assert canary.encode().hex().upper().encode() in values


def test_canary_forms_quote_database_urls() -> None:
    dsn = "postgresql+asyncpg://ahoy_app:pw@127.0.0.1:5432/ahoy_e2e"
    values = {n.value for n in canary_forms("DATABASE_URL", dsn)}
    assert quote(dsn, safe="").encode() in values
