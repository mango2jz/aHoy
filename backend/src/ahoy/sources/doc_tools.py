"""Document tools and doc-ref checks (spec/harness.md -> Tools, Agent step 4; T47).

Synchronous and pure over an `ExtractedDocument`; the loop calls them via
`asyncio.to_thread`. Refusals raise `ToolError` with a short message for the model.
"""

from __future__ import annotations

import json
import unicodedata
from collections import OrderedDict
from pathlib import Path
from uuid import UUID

from ahoy.sources.models import ExtractedDocument, Paragraph, Section
from ahoy.tools import ToolError

READ_SECTION_MAX_CHARS = 12_000
SEARCH_MAX_HITS = 50
MAX_QUOTE_CHARS = 300  # spec: a quote is at most 300 characters
SNIPPET_CHARS = 80  # context shown around a match, in total
_CACHE_SIZE = 8

_cache: OrderedDict[tuple[str, int], ExtractedDocument] = OrderedDict()


def load_extracted(doc_store_dir: Path | str, session_id: UUID) -> ExtractedDocument:
    """`<dir>/<session_id>/extracted.json`, validated; cached by path and mtime."""
    if not isinstance(session_id, UUID):
        raise TypeError("session_id must be a UUID")
    root = Path(doc_store_dir).resolve()
    path = (root / str(session_id) / "extracted.json").resolve()
    if not path.is_relative_to(root):
        raise ValueError("extracted.json resolves outside the document store")
    mtime = path.stat().st_mtime_ns
    key = (str(path), mtime)
    doc = _cache.get(key)
    if doc is not None:
        _cache.move_to_end(key)
        return doc
    doc = ExtractedDocument.model_validate(json.loads(path.read_text(encoding="utf-8")))
    _cache[key] = doc
    while len(_cache) > _CACHE_SIZE:
        _cache.popitem(last=False)
    return doc


def _section(doc: ExtractedDocument, section_id: str) -> Section:
    for s in doc.sections:
        if s.id == section_id:
            return s
    raise ToolError(f"no section {section_id!r}; call outline to list the section ids")


def outline(doc: ExtractedDocument) -> str:
    """One line per section: id, title, paragraph count."""
    lines = [f"{s.id}  {s.title}  ({len(s.paragraphs)} paragraphs)" for s in doc.sections]
    return "\n".join(lines) if lines else "(the document has no sections)"


def read_section(doc: ExtractedDocument, section_id: str, start_par: int = 1) -> str:
    """Paragraphs from `start_par`, each prefixed `¶n `, up to 12 000 characters."""
    sec = _section(doc, section_id)
    total = len(sec.paragraphs)
    if not 1 <= start_par <= max(total, 1):
        raise ToolError(f"start_par must be between 1 and {total} for {section_id}")
    if total == 0:
        return f"{section_id} {sec.title}: (empty section)"
    out: list[str] = []
    used = 0
    n = start_par
    note = ""
    for p in sec.paragraphs[start_par - 1 :]:
        line = f"¶{p.n} {p.text}"
        cost = len(line) + (1 if out else 0)
        if out and used + cost > READ_SECTION_MAX_CHARS:
            break
        if not out and len(line) > READ_SECTION_MAX_CHARS:
            line = line[:READ_SECTION_MAX_CHARS]
            note = f"¶{p.n} was clipped at {READ_SECTION_MAX_CHARS} characters"
        out.append(line)
        used += cost
        n = p.n + 1
    head = f"{section_id} {sec.title}: ¶{start_par}-{n - 1} of {total}"
    tail = []
    if note:
        tail.append(f"[{note}]")
    if n <= total:
        tail.append(f"[more follows; continue with start_par={n}]")
    return "\n".join([head, *out, *tail])


def _snippet(text: str, at: int, length: int) -> str:
    pad = max(0, (SNIPPET_CHARS - length) // 2)
    lo, hi = max(0, at - pad), min(len(text), at + length + pad)
    return ("…" if lo else "") + text[lo:hi].replace("\n", " ") + ("…" if hi < len(text) else "")


def search(doc: ExtractedDocument, query: str) -> str:
    """Literal, case-insensitive hits as `section_id ¶n: …snippet…`, at most 50."""
    if not query.strip():
        raise ToolError("query is empty")
    needle = query.casefold()
    hits: list[str] = []
    more = False
    for s in doc.sections:
        for p in s.paragraphs:
            at = p.text.casefold().find(needle)
            if at < 0:
                continue
            if len(hits) >= SEARCH_MAX_HITS:
                more = True
                break
            hits.append(f"{s.id} ¶{p.n}: {_snippet(p.text, at, len(query))}")
        if more:
            break
    if not hits:
        return "no matches"
    if more:
        hits.append(f"[more than {SEARCH_MAX_HITS} matches; narrow the query]")
    return "\n".join(hits)


def normalize_quote(s: str) -> str:
    return " ".join(unicodedata.normalize("NFKC", s).split()).casefold()


def check_doc_ref(doc: ExtractedDocument, ref: object) -> bool:
    """The section exists, the paragraph range is inside it, and the quote is in it."""
    section_id = getattr(ref, "section_id", None)
    start, end, quote = (getattr(ref, a, None) for a in ("start_par", "end_par", "quote"))
    if not (isinstance(section_id, str) and isinstance(quote, str)):
        return False
    if not (isinstance(start, int) and isinstance(end, int)):
        return False
    sec = next((s for s in doc.sections if s.id == section_id), None)
    if sec is None or not 1 <= start <= end <= len(sec.paragraphs):
        return False
    wanted = normalize_quote(quote)
    if not wanted or len(wanted) > MAX_QUOTE_CHARS:
        return False
    pars: list[Paragraph] = sec.paragraphs[start - 1 : end]
    return wanted in normalize_quote(" ".join(p.text for p in pars))
