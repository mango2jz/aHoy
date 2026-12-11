"""Extraction (T44): split rules, limits, path checks, and the real `ahoy-extract` container.

The unit tests run in the default suite. The `sandbox` tests need Docker, the sandbox
image (the runner refuses to start without it) and the extract image:

    docker build -t ahoy-sandbox:local runner/
    docker build -f runner/extract.Dockerfile -t ahoy-extract:local .
    uv run pytest tests/test_extract.py -m sandbox

A missing image is a failure, not a skip. The runtime comes from AHOY_SANDBOX_RUNTIME
(runc locally, runsc in CI). Test-only images built FROM the extract image swap its
`main.py` for a sleeper, a probe and a garbage writer.
"""

from __future__ import annotations

import asyncio
import base64
import contextlib
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
from collections.abc import Iterator
from pathlib import Path
from uuid import UUID, uuid4

import pytest

from ahoy.config import Settings
from ahoy.extract import main as ex
from ahoy.runner import Extract, ExtractResult
from ahoy.runner.docker import (
    DEFAULT_EXTRACT_IMAGE,
    LABEL_EXTRACT,
    Completed,
    Docker,
    DocumentRefused,
    SandboxConfig,
    extract_args,
    resolve_original,
    run_capture,
)
from ahoy.runner.server import Runner
from ahoy.sandbox.runner_client import RunnerClient, RunnerError, RunnerUnavailable
from ahoy.sources.extract import (
    EXTRACTED_NAME,
    MAX_CHARS,
    MIN_CHARS,
    ExtractError,
    configure_concurrency,
    extract_document,
    parse_output,
)
from ahoy.sources.models import ExtractedDocument

EXTRACT_IMAGE = os.environ.get("AHOY_EXTRACT_IMAGE") or DEFAULT_EXTRACT_IMAGE
SANDBOX_IMAGE = os.environ.get("AHOY_SANDBOX_IMAGE") or "ahoy-sandbox:local"
RUNTIME = os.environ.get("AHOY_SANDBOX_RUNTIME") or "runc"
SIBLING = "ahoy-sibling-secret.txt"
PARA = "This sentence is long enough to count as real body text in the extractor. " * 3


# --- split rules (pure, no parser needed) -------------------------------------------------


def test_sniff_by_first_bytes() -> None:
    assert ex.sniff(b"%PDF-1.7\n...") == "pdf"
    assert ex.sniff(b"<!doctype html><p>hi") == "html"
    assert ex.sniff(b"  %PDF-1.7") == "html"  # magic must be at byte 0
    assert ex.sniff(b"\x89PNG\r\n\x1a\n\x00\x00") is None
    assert ex.sniff("<p>caf\u00e9</p>".encode()) == "html"
    assert ex.sniff("<p>caf\u00e9</p>".encode("latin-1")) is None  # not strict UTF-8
    assert ex.sniff(b"\xff\xd8\xff\xe0JFIF") is None


def test_pdf_page_paragraphs_split_on_blank_lines_after_joining() -> None:
    text = "First line\nwraps here.\n\n  \nSecond\r\npara.\n\n\nThird \x00 one."
    assert ex.split_pdf_page(text) == ["First line wraps here.", "Second para.", "Third one."]
    assert ex.split_pdf_page("") == []
    assert ex.split_pdf_page("\n \n") == []


def test_html_sections_split_with_s0_before_first_heading() -> None:
    blocks = [("p", "intro"), ("head", "A"), ("p", "a1"), ("p", ""), ("p", "a2"), ("head", "B")]
    secs = ex.sections_from_blocks(blocks)
    assert [(s["id"], s["title"]) for s in secs] == [("s0", ""), ("s1", "A"), ("s2", "B")]
    assert secs[1]["paragraphs"] == [{"n": 1, "text": "a1"}, {"n": 2, "text": "a2"}]
    assert secs[2]["paragraphs"] == []


def test_html_without_leading_text_omits_s0() -> None:
    secs = ex.sections_from_blocks([("head", "A"), ("p", "a1"), ("head", "B"), ("p", "b1")])
    assert [s["id"] for s in secs] == ["s1", "s2"]


def test_blocks_from_trafilatura_xml() -> None:
    xml = (
        '<doc title="T  itle" filedate="2026-12-05"><main><p>intro</p>'
        '<head rend="h1">One</head><p>body <hi>bold</hi> text</p>'
        '<list rend="ul"><item>i1</item><item>i2</item></list>'
        '<head rend="h4">Small</head><quote>q</quote>'
        '<head rend="h3">Two</head><table><row><cell>a</cell><cell>b</cell></row></table>'
        "</main><comments/></doc>"
    )
    title, blocks = ex.blocks_from_xml(xml)
    assert title == "T itle"
    assert blocks == [
        ("p", "intro"),
        ("head", "One"),
        ("p", "body bold text"),
        ("p", "i1"),
        ("p", "i2"),
        ("p", "Small"),
        ("p", "q"),
        ("head", "Two"),
        ("p", "a | b"),
    ]


def test_pdf_sections_one_per_page_and_char_count() -> None:
    doc = ex.document("pypdf/7.2.0", "", ex.pdf_sections(["a\nb\n\nc", "", "dd"]))
    assert [(s["id"], s["title"]) for s in doc["sections"]] == [
        ("p1", "Page 1"),
        ("p2", "Page 2"),
        ("p3", "Page 3"),
    ]
    assert doc["sections"][0]["paragraphs"] == [{"n": 1, "text": "a b"}, {"n": 2, "text": "c"}]
    assert doc["char_count"] == len("a b") + len("c") + len("dd")
    ExtractedDocument.model_validate(doc)  # the backend model accepts the shape


# --- output checks and limits --------------------------------------------------------------


def _doc_json(chars: int, *, pages: int | None = None, extra: str = "") -> bytes:
    if pages is not None:
        secs = ex.pdf_sections(["x" * max(1, chars // pages)] * pages)
        doc = ex.document("pypdf/7.2.0", "", secs)
    else:
        doc = ex.document("trafilatura/2.4.0", "T", [{"id": "s1", "title": "H", "paragraphs": []}])
        if chars:
            doc["sections"][0]["paragraphs"] = [{"n": 1, "text": "x" * chars}]
            doc["char_count"] = chars
    return (json.dumps(doc) + extra).encode()


@pytest.mark.parametrize("reason", ["encrypted_pdf", "unsupported_type", "too_large"])
def test_extractor_refusals_pass_through(reason: str) -> None:
    with pytest.raises(ExtractError) as err:
        parse_output(json.dumps({"error": reason}).encode())
    assert err.value.reason == reason


@pytest.mark.parametrize(
    "stdout",
    [
        b"",
        b"not json",
        b"\xff\xfe",
        b"[]",
        b'{"error": "something_else"}',
        b'{"error": "too_large", "x": 1}',
        b'{"extractor": "x", "title": "", "sections": [], "char_count": 5}',  # count mismatch
        b'{"extractor": "x", "title": "", "sections": [], "char_count": 0, "extra": 1}',
        b'{"extractor":"x","title":"","sections":[{"id":"s1","title":"","paragraphs":'
        b'[{"n":2,"text":"a"}]}],"char_count":1}',  # paragraphs not numbered 1..n
        b'{"extractor":"x","title":"","sections":[{"id":"../x","title":"","paragraphs":[]}],'
        b'"char_count":0}',
    ],
)
def test_invalid_output_is_extract_failed(stdout: bytes) -> None:
    with pytest.raises(ExtractError) as err:
        parse_output(stdout)
    assert err.value.reason == "extract_failed"


def test_limits() -> None:
    assert parse_output(_doc_json(MIN_CHARS)).char_count == MIN_CHARS
    for stdout, reason in [
        (_doc_json(MIN_CHARS - 1), "too_little_text"),
        (_doc_json(0), "too_little_text"),
        (_doc_json(MAX_CHARS + 1), "too_large"),
        (_doc_json(301 * 2, pages=301), "too_large"),
    ]:
        with pytest.raises(ExtractError) as err:
            parse_output(stdout)
        assert err.value.reason == reason
    assert len(parse_output(_doc_json(300 * 2, pages=300)).sections) == 300


class FakeClient:
    def __init__(self, result: ExtractResult | Exception) -> None:
        self.result = result
        self.calls: list[tuple[UUID, str]] = []

    async def extract(self, session_id: UUID, original_path: str) -> ExtractResult:
        self.calls.append((session_id, original_path))
        if isinstance(self.result, Exception):
            raise self.result
        return self.result


def _result(stdout: bytes, *, exit_code: int = 0, timed_out: bool = False) -> ExtractResult:
    return ExtractResult(
        exit_code=exit_code,
        stdout_b64=base64.b64encode(stdout).decode(),
        timed_out=timed_out,
        duration_ms=1,
    )


@pytest.mark.parametrize(
    "result",
    [
        _result(_doc_json(1000), timed_out=True),
        _result(_doc_json(1000), exit_code=1),
        _result(b"", exit_code=137),
        ExtractResult(exit_code=0, stdout_b64="!!not base64!!", timed_out=False, duration_ms=1),
        RunnerUnavailable("gone"),
        RunnerError("bad_document", "refused"),
        RunnerError("extract_output_too_large", "too much"),
    ],
)
async def test_crash_timeout_and_runner_failures_are_extract_failed(
    tmp_path: Path, result: ExtractResult | Exception
) -> None:
    with pytest.raises(ExtractError) as err:
        await extract_document(FakeClient(result), uuid4(), tmp_path / "original.pdf", tmp_path)
    assert err.value.reason == "extract_failed"
    assert not (tmp_path / EXTRACTED_NAME).exists()


async def test_extracted_json_is_written_and_stable(tmp_path: Path) -> None:
    client = FakeClient(_result(_doc_json(1000)))
    out = []
    for name in ("a", "b"):
        (tmp_path / name).mkdir()
        doc = await extract_document(client, uuid4(), "/x/original.html", tmp_path / name)
        out.append((tmp_path / name / EXTRACTED_NAME).read_bytes())
        assert ExtractedDocument.model_validate_json(out[-1]) == doc
    assert out[0] == out[1]
    assert not list(tmp_path.glob("*/.extracted.json.tmp"))


# --- runner: path checks and flags -----------------------------------------------------------


@pytest.fixture
def store(tmp_path: Path) -> tuple[Path, UUID, Path]:
    root = (tmp_path / "docs").resolve()
    sid = uuid4()
    (root / str(sid)).mkdir(parents=True)
    original = root / str(sid) / "original.pdf"
    original.write_bytes(b"%PDF-1.4\n")
    return root, sid, original


def test_original_resolves_only_a_regular_file_in_its_session_dir(
    store: tuple[Path, UUID, Path], tmp_path: Path
) -> None:
    root, sid, original = store
    assert resolve_original(root, sid, str(original)) == original
    other = uuid4()
    (root / str(other)).mkdir()
    (root / str(other) / "original.pdf").write_bytes(b"x")
    outside = tmp_path / "outside.pdf"
    outside.write_bytes(b"x")
    (root / str(sid) / "link.pdf").symlink_to(outside)
    (root / str(sid) / "inner").mkdir()
    (root / str(sid) / "inner" / "f.pdf").write_bytes(b"x")
    (root / str(sid) / "a,b=c").write_bytes(b"x")
    linked_session = uuid4()
    (root / str(linked_session)).symlink_to(root / str(sid))
    refused = [
        "original.pdf",  # relative
        str(outside),
        str(root / str(other) / "original.pdf"),  # another session's file
        str(root / str(sid) / "link.pdf"),  # symlink
        str(root / str(sid) / "inner"),  # a directory
        str(root / str(sid) / "inner" / "f.pdf"),  # not directly in the session dir
        str(root / str(sid) / ".." / str(other) / "original.pdf"),
        str(root / str(sid) / "missing.pdf"),
        str(root / str(sid) / "a,b=c"),
        str(root / str(sid) / ".."),
        str(root / str(sid)),
    ]
    for path in refused:
        with pytest.raises(DocumentRefused):
            resolve_original(root, sid, path)
    with pytest.raises(DocumentRefused):  # the session dir itself is a symlink
        resolve_original(root, linked_session, str(root / str(linked_session) / "original.pdf"))


def _config(root: Path) -> SandboxConfig:
    return SandboxConfig(
        docker="/usr/bin/docker",
        runtime="runsc",
        image="ahoy-sandbox:local",
        cache_root=root,
        instance="inst1",
        doc_root=root,
    )


def test_extract_args_flags(store: tuple[Path, UUID, Path]) -> None:
    root, sid, original = store
    args = extract_args(_config(root), "ahoy-extract-x", sid, original)
    joined = " ".join(args)
    for flag in [
        "--rm",
        "--network none",
        "--user 65534:65534",
        "--cap-drop ALL",
        "--security-opt no-new-privileges",
        "--read-only",
        "--pids-limit 128",
        "--memory 1g",
        "--memory-swap 1g",
        "--cpus 1",
        "--runtime runsc",
        "--pull never",
        "--log-driver none",
        f"--label {LABEL_EXTRACT}={sid}",
        "--label ahoy-sandbox=1",
        "--label ahoy-runner=inst1",
        "--tmpfs /tmp:ro,nosuid,nodev,noexec,size=1m",
        f"--mount type=bind,source={original},target=/in,readonly",
    ]:
        assert flag in joined, flag
    assert args.count("--mount") == 1 and "--volume" not in args and "-v" not in args
    assert args.count("--tmpfs") == 1 and "--privileged" not in args and "--detach" not in args
    envs = [args[i + 1] for i, a in enumerate(args) if a == "--env"]
    assert [e.split("=", 1)[0] for e in envs] == ["PATH", "LANG"]
    image_at = args.index(DEFAULT_EXTRACT_IMAGE)
    assert args[image_at - 2 : image_at] == ["--entrypoint", "env"]
    assert args[image_at + 1 :] == ["-i", *envs, "python3", "-I", "/opt/extract/main.py"]


class StubDocker(Docker):
    def __init__(self, root: Path | None, done: Completed) -> None:
        self.config = _config(root or Path("/nonexistent"))
        if root is None:
            self.config = SandboxConfig(
                docker="/usr/bin/docker", runtime="runc", image="i", cache_root=Path("/x")
            )
        self.done = done
        self.calls: list[tuple[UUID, Path]] = []

    async def extract(self, session_id: UUID, original: Path) -> Completed:
        self.calls.append((session_id, original))
        return self.done


async def test_runner_extract_refusals_never_reach_docker(
    store: tuple[Path, UUID, Path], tmp_path: Path
) -> None:
    root, sid, original = store
    docker = StubDocker(root, Completed(0, b"{}", False, False, 3))
    runner = Runner(docker)
    for path in [str(tmp_path / "x.pdf"), str(root / str(uuid4()) / "original.pdf")]:
        line = Extract(op="extract", session_id=sid, original_path=path).model_dump_json()
        resp = await runner.dispatch(line.encode())
        assert resp.error is not None and resp.error.code == "bad_document"
    no_store = Runner(StubDocker(None, Completed(0, b"{}", False, False, 3)))
    line = Extract(op="extract", session_id=sid, original_path=str(original)).model_dump_json()
    resp = await no_store.dispatch(line.encode())
    assert resp.error is not None and resp.error.code == "bad_document"
    assert docker.calls == []
    resp = await runner.dispatch(line.encode())
    assert resp.ok and resp.extract is not None
    assert base64.b64decode(resp.extract.stdout_b64) == b"{}"
    assert docker.calls == [(sid, original)]


async def test_runner_extract_output_over_cap_is_an_error(store: tuple[Path, UUID, Path]) -> None:
    root, sid, original = store
    runner = Runner(StubDocker(root, Completed(0, b"x" * 10, True, False, 3)))
    line = Extract(op="extract", session_id=sid, original_path=str(original)).model_dump_json()
    resp = await runner.dispatch(line.encode())
    assert resp.error is not None and resp.error.code == "extract_output_too_large"


def test_settings_defaults() -> None:
    s = Settings(_env_file=None)
    assert s.extract_timeout_s == 60
    assert s.ahoy_extract_image is None and DEFAULT_EXTRACT_IMAGE == "ahoy-extract:local"
    with pytest.raises(ValueError, match="extract_timeout_s"):
        Settings(_env_file=None, extract_timeout_s=301)


# --- sandbox tests: the real image through a real runner ------------------------------------

PROBE = r"""
import json, os, socket
r = {}
try:
    socket.create_connection(("1.1.1.1", 80), timeout=3).close()
    r["net"] = "connected"
except OSError as e:
    r["net"] = "refused:%s" % e.errno
try:
    socket.getaddrinfo("example.com", 80)
    r["dns"] = "resolved"
except OSError:
    r["dns"] = "failed"
try:
    with open("/proc/net/route") as f:
        r["routes"] = len(f.read().splitlines()[1:])
except OSError:
    r["routes"] = None
with open("/proc/self/mountinfo") as f:
    r["mounts"] = [line.split()[4] for line in f]
found = []
for top in os.listdir("/"):
    if top in ("proc", "sys", "dev"):
        continue
    for dp, dns, fns in os.walk("/" + top):
        found += [os.path.join(dp, n) for n in fns + dns if "ahoy-sibling" in n]
r["found"] = found
with open("/in") as f:
    r["in"] = f.read()
try:
    open("/tmp/x", "w").close()
    r["rootfs_writable"] = True
except OSError:
    r["rootfs_writable"] = False
r["uid"] = os.getuid()
r["env"] = sorted(os.environ)
print(json.dumps(r))
"""
SLEEPER = "import time\ntime.sleep(3600)\n"
GARBAGE = "print('this is not json {')\n"
ENCRYPT = (
    "import io, sys, pypdf\n"
    "r = pypdf.PdfReader(io.BytesIO(sys.stdin.buffer.read()))\n"
    "w = pypdf.PdfWriter(clone_from=r)\n"
    "w.encrypt('secret', algorithm='RC4-128')\n"
    "buf = io.BytesIO()\n"
    "w.write(buf)\n"
    "sys.stdout.buffer.write(buf.getvalue())\n"
)


def make_pdf(pages: list[list[str]], *, image_only: bool = False) -> bytes:
    """A minimal valid PDF: one Helvetica text line per entry, or a 1x1 image (no text)."""
    objs: list[bytes] = []

    def add(body: bytes) -> int:
        objs.append(body)
        return len(objs)

    font = add(b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>")
    img = add(
        b"<< /Type /XObject /Subtype /Image /Width 1 /Height 1 /ColorSpace /DeviceGray "
        b"/BitsPerComponent 8 /Length 1 >>\nstream\n\x80\nendstream"
    )
    pages_id = add(b"")
    kids = []
    for lines in pages:
        if image_only:
            content = b"q 400 0 0 400 100 200 cm /Im1 Do Q"
        else:
            parts = [b"BT /F1 9 Tf 12 TL 40 760 Td"]
            for line in lines:
                esc = line.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
                parts.append(b"(" + esc.encode("latin-1") + b") Tj T*")
            content = b"\n".join([*parts, b"ET"])
        c = add(b"<< /Length %d >>\nstream\n" % len(content) + content + b"\nendstream")
        kids.append(
            add(
                b"<< /Type /Page /Parent %d 0 R /MediaBox [0 0 612 792] /Contents %d 0 R "
                b"/Resources << /Font << /F1 %d 0 R >> /XObject << /Im1 %d 0 R >> >> >>"
                % (pages_id, c, font, img)
            )
        )
    refs = b" ".join(b"%d 0 R" % k for k in kids)
    objs[pages_id - 1] = b"<< /Type /Pages /Kids [%s] /Count %d >>" % (refs, len(kids))
    cat = add(b"<< /Type /Catalog /Pages %d 0 R >>" % pages_id)
    out = bytearray(b"%PDF-1.4\n")
    offsets = []
    for i, body in enumerate(objs, 1):
        offsets.append(len(out))
        out += b"%d 0 obj\n" % i + body + b"\nendobj\n"
    xref = len(out)
    out += b"xref\n0 %d\n0000000000 65535 f \n" % (len(objs) + 1)
    for off in offsets:
        out += b"%010d 00000 n \n" % off
    out += b"trailer\n<< /Size %d /Root %d 0 R >>\nstartxref\n%d\n%%%%EOF\n" % (
        len(objs) + 1,
        cat,
        xref,
    )
    return bytes(out)


TEXT_PDF = make_pdf([[PARA[:90], PARA[90:180]] * 4, ["Second page text line."]])

HTML = f"""<!doctype html><html><head><title>Doc title</title></head><body>
<nav>Home | About | Sign in</nav>
<article><p>{PARA}</p>
<h1>First part</h1><p>{PARA}</p><p>Second paragraph. {PARA}</p>
<h2>Second part</h2><ul><li>{PARA}</li><li>Item two {PARA}</li></ul>
</article><footer>Copyright footer</footer></body></html>"""


def _docker() -> str:
    path = shutil.which("docker")
    if path is None:
        pytest.fail("docker CLI not found (sandbox tests need Docker)")
    return path


@pytest.fixture(scope="session")
def test_images(tmp_path_factory: pytest.TempPathFactory) -> dict[str, str]:
    for image in (EXTRACT_IMAGE, SANDBOX_IMAGE):
        found = subprocess.run(  # noqa: S603
            [_docker(), "image", "inspect", image], capture_output=True, check=False
        )
        if found.returncode != 0:
            pytest.fail(f"image {image} missing (see this module's docstring)")
    images = {"real": EXTRACT_IMAGE}
    for name, script in (("sleep", SLEEPER), ("probe", PROBE), ("garbage", GARBAGE)):
        # create + cp + commit, not `docker build`: a docker-container buildx builder
        # cannot see the locally built base image.
        script_file = tmp_path_factory.mktemp(f"img-{name}") / "main.py"
        script_file.write_text(script)
        script_file.chmod(0o644)
        tag = f"ahoy-extract-test-{name}:local"
        box = f"ahoy-extract-test-{name}-{uuid4().hex[:8]}"
        for cmd in (
            ["create", "--name", box, EXTRACT_IMAGE],
            ["cp", str(script_file), f"{box}:/opt/extract/main.py"],
            ["commit", box, tag],
            ["rm", box],
        ):
            subprocess.run([_docker(), *cmd], check=True, capture_output=True)  # noqa: S603
        images[name] = tag
    return images


@pytest.fixture(scope="session")
def doc_root(tmp_path_factory: pytest.TempPathFactory) -> Path:
    return tmp_path_factory.mktemp("doc-store").resolve()


@contextlib.contextmanager
def _runner(doc_root: Path, image: str, timeout_s: float) -> Iterator[RunnerClient]:
    # Short path: macOS limits Unix socket paths to 104 bytes.
    base = Path(tempfile.mkdtemp(prefix="ahoy-ex-", dir="/tmp"))
    sock = base / "run" / "runner.sock"
    env = {k: v for k, v in os.environ.items() if k in ("PATH", "HOME") or k.startswith("DOCKER_")}
    env |= {
        "AHOY_ENV": "test",
        "AHOY_NO_ENV_FILE": "1",
        "REPO_CACHE_DIR": str(base / "cache"),
        "DOC_STORE_DIR": str(doc_root),
        "RUNNER_SOCKET": str(sock),
        "AHOY_SANDBOX_RUNTIME": RUNTIME,
        "AHOY_SANDBOX_IMAGE": SANDBOX_IMAGE,
        "AHOY_EXTRACT_IMAGE": image,
        "EXTRACT_TIMEOUT_S": str(timeout_s),
    }
    log = open(base / "runner.log", "wb")  # noqa: SIM115
    proc = subprocess.Popen(
        [sys.executable, "-m", "ahoy.runner.server"], env=env, stdout=log, stderr=log
    )
    try:
        deadline = time.monotonic() + 60
        while True:
            if proc.poll() is not None:
                log.flush()
                text = (base / "runner.log").read_text(errors="replace")
                pytest.fail(f"ahoy-runner exited ({proc.returncode}):\n{text[-2000:]}")
            with contextlib.suppress(OSError):
                with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
                    s.connect(str(sock))
                break
            if time.monotonic() > deadline:
                pytest.fail("ahoy-runner did not open its socket")
            time.sleep(0.1)
        yield RunnerClient(str(sock))
    finally:
        proc.terminate()
        try:
            proc.wait(30)
        except subprocess.TimeoutExpired:
            proc.kill()
        log.close()
        shutil.rmtree(base, ignore_errors=True)


@pytest.fixture(scope="session")
def real(doc_root: Path, test_images: dict[str, str]) -> Iterator[RunnerClient]:
    with _runner(doc_root, test_images["real"], 60) as client:
        yield client


def _place(doc_root: Path, name: str, data: bytes) -> tuple[UUID, Path]:
    """A session directory holding `name` and a sibling the container must never see."""
    sid = uuid4()
    session_dir = doc_root / str(sid)
    session_dir.mkdir()
    (session_dir / SIBLING).write_text("sibling secret")
    (session_dir / name).write_bytes(data)
    return sid, session_dir / name


async def _extract(client: RunnerClient, doc_root: Path, name: str, data: bytes) -> Path:
    sid, original = _place(doc_root, name, data)
    out = original.parent
    await extract_document(client, sid, original, out)
    return out / EXTRACTED_NAME


def _encrypt(pdf: bytes) -> bytes:
    done = subprocess.run(  # noqa: S603
        [
            _docker(),
            "run",
            "--rm",
            "-i",
            "--network",
            "none",
            EXTRACT_IMAGE,
            "python3",
            "-I",
            "-c",
            ENCRYPT,
        ],
        input=pdf,
        capture_output=True,
        check=True,
    )
    assert done.stdout.startswith(b"%PDF-")
    return done.stdout


def _reason(exc: pytest.ExceptionInfo[ExtractError]) -> str:
    return exc.value.reason


@pytest.mark.sandbox
async def test_html_document(real: RunnerClient, doc_root: Path) -> None:
    path = await _extract(real, doc_root, "original.html", HTML.encode())
    doc = ExtractedDocument.model_validate_json(path.read_bytes())
    assert doc.extractor.startswith("trafilatura/")
    assert [s.id for s in doc.sections] == ["s0", "s1", "s2"]
    assert [s.title for s in doc.sections[1:]] == ["First part", "Second part"]
    assert [len(s.paragraphs) for s in doc.sections] == [1, 2, 2]
    text = path.read_text()
    assert "Copyright footer" not in text and "Sign in" not in text  # boilerplate removed


@pytest.mark.sandbox
async def test_pdf_document(real: RunnerClient, doc_root: Path) -> None:
    path = await _extract(real, doc_root, "original.pdf", TEXT_PDF)
    doc = ExtractedDocument.model_validate_json(path.read_bytes())
    assert doc.extractor.startswith("pypdf/")
    assert [(s.id, s.title) for s in doc.sections] == [("p1", "Page 1"), ("p2", "Page 2")]
    assert doc.sections[1].paragraphs[0].text == "Second page text line."
    assert PARA[:90].strip() in doc.sections[0].paragraphs[0].text


@pytest.mark.sandbox
async def test_extracted_json_identical_across_two_runs(real: RunnerClient, doc_root: Path) -> None:
    for name, data in (("original.html", HTML.encode()), ("original.pdf", TEXT_PDF)):
        first = await _extract(real, doc_root, name, data)
        second = await _extract(real, doc_root, name, data)
        assert first.read_bytes() == second.read_bytes()


@pytest.mark.sandbox
@pytest.mark.parametrize(
    ("name", "make", "reason"),
    [
        ("original.pdf", lambda: make_pdf([[], []], image_only=True), "too_little_text"),
        ("original.pdf", lambda: _encrypt(TEXT_PDF), "encrypted_pdf"),
        ("original.pdf", lambda: make_pdf([["page"]] * 301), "too_large"),
        ("original.html", lambda: b"\x89PNG\r\n\x1a\n\x00\x00\x00", "unsupported_type"),
        ("original.html", lambda: b"<p>" + b"\xe9t\xe9 " * 300 + b"</p>", "unsupported_type"),
        ("original.html", lambda: b"<html><body><p>tiny</p></body></html>", "too_little_text"),
    ],
)
async def test_refusals(
    real: RunnerClient, doc_root: Path, name: str, make: object, reason: str
) -> None:
    assert callable(make)
    sid, original = _place(doc_root, name, make())
    with pytest.raises(ExtractError) as err:
        await extract_document(real, sid, original, original.parent)
    assert _reason(err) == reason
    assert not (original.parent / EXTRACTED_NAME).exists()


@pytest.mark.sandbox
async def test_path_outside_store_or_symlink_refused(
    real: RunnerClient, doc_root: Path, tmp_path: Path
) -> None:
    outside = tmp_path / "outside.pdf"
    outside.write_bytes(TEXT_PDF)
    sid, original = _place(doc_root, "original.pdf", TEXT_PDF)
    link = original.parent / "link.pdf"
    link.symlink_to(outside)
    for path in (outside, link, original.parent / SIBLING / ".."):
        with pytest.raises(RunnerError) as err:
            await real.extract(sid, str(path))
        assert err.value.code == "bad_document"
        with pytest.raises(ExtractError) as failed:
            await extract_document(real, sid, path, original.parent)
        assert _reason(failed) == "extract_failed"


@pytest.mark.sandbox
async def test_invalid_stdout_is_extract_failed(
    doc_root: Path, test_images: dict[str, str]
) -> None:
    with _runner(doc_root, test_images["garbage"], 60) as client:
        sid, original = _place(doc_root, "original.pdf", TEXT_PDF)
        result = await client.extract(sid, str(original))
        assert result.exit_code == 0 and b"not json" in base64.b64decode(result.stdout_b64)
        with pytest.raises(ExtractError) as err:
            await extract_document(client, sid, original, original.parent)
        assert _reason(err) == "extract_failed"


def _containers_for(sid: UUID) -> str:
    return subprocess.run(  # noqa: S603
        [_docker(), "ps", "--all", "--quiet", "--filter", f"label={LABEL_EXTRACT}={sid}"],
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()


@pytest.mark.sandbox
async def test_sleeping_parser_is_killed_at_the_timeout(
    doc_root: Path, test_images: dict[str, str]
) -> None:
    timeout_s = 5
    with _runner(doc_root, test_images["sleep"], timeout_s) as client:
        sid, original = _place(doc_root, "original.pdf", TEXT_PDF)
        started = time.monotonic()
        result = await client.extract(sid, str(original))
        elapsed = time.monotonic() - started
        assert result.timed_out
        assert timeout_s <= elapsed < timeout_s + 30
        assert _containers_for(sid) == ""  # killed and removed
        with pytest.raises(ExtractError) as err:
            await extract_document(client, sid, original, original.parent)
        assert _reason(err) == "extract_failed"


@pytest.mark.sandbox
async def test_no_network_and_nothing_readable_but_in(
    doc_root: Path, test_images: dict[str, str]
) -> None:
    with _runner(doc_root, test_images["probe"], 60) as client:
        sid, original = _place(doc_root, "original.html", b"<p>the original</p>")
        other_sid, _ = _place(doc_root, "original.pdf", TEXT_PDF)
        assert other_sid != sid
        result = await client.extract(sid, str(original))
        assert result.exit_code == 0, result
        probe = json.loads(base64.b64decode(result.stdout_b64))
    assert probe["net"] != "connected" and probe["dns"] == "failed"
    assert probe["routes"] in (None, 0)  # no IPv4 route at all
    assert probe["in"] == "<p>the original</p>"
    assert probe["found"] == []  # no sibling of the original, here or in another session
    system = ("/proc", "/sys", "/dev", "/etc/hosts", "/etc/hostname", "/etc/resolv.conf")
    # /tmp is our empty read-only tmpfs on both runtimes (gVisor would add a writable one).
    tmp = "/tmp"  # noqa: S108 - the container's own /tmp
    allowed = ("/", "/in", tmp)
    extra = [m for m in probe["mounts"] if m not in allowed and not m.startswith(system)]
    assert extra == [] and "/in" in probe["mounts"] and tmp in probe["mounts"]
    assert probe["rootfs_writable"] is False  # neither the root nor /tmp takes a write
    assert probe["uid"] == 65534
    assert sorted(probe["env"]) == ["LANG", "PATH"]


# --- review fixes: early kill over the cap, concurrency, model limits ------------------------


def test_stdout_over_cap_kills_the_writer_early() -> None:
    yes = shutil.which("yes")
    assert yes is not None
    got: list[Completed] = []

    def go() -> None:
        coro = run_capture(
            [yes], {"PATH": os.environ.get("PATH", "")}, deadline_s=10, cap=1000, stdout_only=True
        )
        got.append(asyncio.run(coro))

    # A daemon thread: without the early kill, draining an endless writer never yields to
    # the event loop, so even the deadline cannot fire; the join timeout fails the test.
    worker = threading.Thread(target=go, daemon=True)
    worker.start()
    worker.join(15)
    assert got, "run_capture did not stop the writer at the cap"
    done = got[0]
    assert done.truncated and not done.wall_timeout
    assert len(done.output) == 1000
    assert done.duration_ms < 5000


class BlockingClient:
    def __init__(self) -> None:
        self.running = 0
        self.peak = 0
        self.release = asyncio.Event()

    async def extract(self, session_id: UUID, original_path: str) -> ExtractResult:
        self.running += 1
        self.peak = max(self.peak, self.running)
        try:
            await self.release.wait()
            return _result(_doc_json(1000))
        finally:
            self.running -= 1


async def test_backend_runs_at_most_extract_concurrency_at_once(tmp_path: Path) -> None:
    configure_concurrency(2)
    client = BlockingClient()
    dirs = []
    for i in range(5):
        dirs.append(tmp_path / str(i))
        dirs[-1].mkdir()
    tasks = [asyncio.create_task(extract_document(client, uuid4(), "/x", d)) for d in dirs]
    await asyncio.sleep(0.05)
    assert client.running == 2
    client.release.set()
    await asyncio.gather(*tasks)
    assert client.peak == 2
    configure_concurrency(Settings(_env_file=None).extract_concurrency)


def test_extract_concurrency_setting() -> None:
    assert Settings(_env_file=None).extract_concurrency == 2
    for bad in (0, 9):
        with pytest.raises(ValueError, match="extract_concurrency"):
            Settings(_env_file=None, extract_concurrency=bad)


class BlockingDocker(StubDocker):
    def __init__(self, root: Path) -> None:
        super().__init__(root, Completed(0, b"{}", False, False, 3))
        self.release = asyncio.Event()

    async def extract(self, session_id: UUID, original: Path) -> Completed:
        self.calls.append((session_id, original))
        await self.release.wait()
        return self.done


async def test_runner_refuses_a_fifth_extract_as_busy(store: tuple[Path, UUID, Path]) -> None:
    root, sid, original = store
    docker = BlockingDocker(root)
    runner = Runner(docker)
    line = Extract(op="extract", session_id=sid, original_path=str(original)).model_dump_json()
    held = [asyncio.create_task(runner.dispatch(line.encode())) for _ in range(4)]
    await asyncio.sleep(0.05)
    resp = await asyncio.wait_for(runner.dispatch(line.encode()), 1)
    assert resp.error is not None and resp.error.code == "busy"
    assert len(docker.calls) == 4
    docker.release.set()
    assert all(r.ok for r in await asyncio.gather(*held))
    assert (await runner.dispatch(line.encode())).ok  # slots are given back
    with pytest.raises(ExtractError) as err:
        await extract_document(FakeClient(RunnerError("busy", "x")), sid, original, root)
    assert err.value.reason == "extract_failed"


def _html_doc(**over: object) -> dict[str, object]:
    doc: dict[str, object] = {
        "extractor": "trafilatura/2.4.0",
        "title": "T",
        "sections": [{"id": "s1", "title": "H", "paragraphs": [{"n": 1, "text": "abc"}]}],
        "char_count": 3,
    }
    return doc | over


@pytest.mark.parametrize(
    "doc",
    [
        _html_doc(extractor="other/1.0"),
        _html_doc(extractor="trafilatura/"),
        _html_doc(extractor="pypdf/7.2.0"),  # p<k> ids required for PDF
        _html_doc(title="x" * 1001),
        _html_doc(char_count="3"),  # strict: no coercion
        _html_doc(sections=[{"id": "p1", "title": "H", "paragraphs": []}], char_count=0),
        _html_doc(sections=[{"id": "s1", "title": "x" * 1001, "paragraphs": []}], char_count=0),
        _html_doc(
            sections=[{"id": f"s{i}", "title": "", "paragraphs": []} for i in range(1, 5002)],
            char_count=0,
        ),
    ],
)
def test_model_rejects(doc: dict[str, object]) -> None:
    with pytest.raises(ValueError):
        ExtractedDocument.model_validate(doc)


def test_model_accepts_limits() -> None:
    ExtractedDocument.model_validate(_html_doc(title="x" * 1000))
    secs = [{"id": f"s{i}", "title": "", "paragraphs": []} for i in range(1, 5001)]
    ExtractedDocument.model_validate(_html_doc(sections=secs, char_count=0))
    pdf = {"id": "p1", "title": "Page 1", "paragraphs": [{"n": 1, "text": "abc"}]}
    ExtractedDocument.model_validate(_html_doc(extractor="pypdf/7.2.0", sections=[pdf]))
