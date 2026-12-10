"""The `ahoy-extract` entry point: turn the one file at `/in` into ExtractedDocument JSON.

Runs only inside the `ahoy-extract` container (runner/extract.Dockerfile): no network,
read-only root, only `/in` mounted. Standalone on purpose: the standard library plus
`trafilatura` and `pypdf`, no pydantic and no `ahoy` imports. The backend validates the
output (`ahoy.sources.extract`).

Prints exactly one JSON object on stdout, either the document

    {"extractor", "title", "sections": [{"id", "title", "paragraphs": [{"n", "text"}]}],
     "char_count"}

or `{"error": "encrypted_pdf" | "unsupported_type" | "too_large"}`. Any crash is a
non-zero exit with nothing useful on stdout; the backend maps that to `extract_failed`.

The splitting rules are pure functions over strings, and the parsers are imported
lazily, so host unit tests import this module without trafilatura or pypdf.
"""

from __future__ import annotations

import json
import re
import sys
import xml.etree.ElementTree as ET
from collections.abc import Iterable, Sequence
from typing import Any

IN_PATH = "/in"
MAX_PAGES = 300

_WS = re.compile(r"\s+")
_BLANK_LINE = re.compile(r"\n[ \t\r\f\v]*\n")
_SECTION_HEADS = {"h1", "h2", "h3"}

Block = tuple[str, str]  # ("head", text) starts a section; ("p", text) is a paragraph


def sniff(data: bytes) -> str | None:
    """`pdf` for `%PDF-`; `html` for anything else that is strict UTF-8 without NUL;
    None (unsupported) otherwise."""
    if data.startswith(b"%PDF-"):
        return "pdf"
    if b"\x00" in data:
        return None
    try:
        data.decode("utf-8")
    except UnicodeDecodeError:
        return None
    return "html"


def clean(text: str) -> str:
    """Collapse every run of whitespace (and NUL) to one space and trim."""
    return _WS.sub(" ", text.replace("\x00", " ")).strip()


def split_pdf_page(text: str) -> list[str]:
    """Paragraphs of one page: blocks split on blank lines, wrapped lines joined."""
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    paragraphs = []
    for block in _BLANK_LINE.split(text):
        joined = clean(" ".join(block.split("\n")))
        if joined:
            paragraphs.append(joined)
    return paragraphs


def _element_text(el: ET.Element) -> str:
    return clean("".join(el.itertext()))


def blocks_from_xml(xml: str) -> tuple[str, list[Block]]:
    """(title, blocks) from trafilatura's XML output.

    `head` elements with `rend` h1-h3 start a section; lower headings, paragraphs,
    quotes and code are paragraphs; a list gives one paragraph per item and a table one
    per row (cells joined by " | ").
    """
    root = ET.fromstring(xml)  # noqa: S314 - trafilatura's output, inside the sandbox
    title = clean(root.get("title") or "")
    main = root.find("main")
    body = main if main is not None else root
    blocks: list[Block] = []

    def walk(el: ET.Element) -> None:
        for child in el:
            tag = child.tag
            if tag == "head":
                rend = (child.get("rend") or "h2").lower()
                kind = "head" if rend in _SECTION_HEADS else "p"
                blocks.append((kind, _element_text(child)))
            elif tag == "list":
                for item in child.iter("item"):
                    blocks.append(("p", _element_text(item)))
            elif tag == "table":
                for row in child.iter("row"):
                    cells = [_element_text(c) for c in row.iter("cell")]
                    blocks.append(("p", " | ".join(c for c in cells if c)))
            elif tag in ("p", "quote", "code", "lb"):
                blocks.append(("p", _element_text(child)))
            elif tag in ("div", "main", "comments"):
                walk(child)
            else:
                text = _element_text(child)
                if text:
                    blocks.append(("p", text))

    walk(body)
    return title, blocks


def sections_from_blocks(blocks: Iterable[Block]) -> list[dict[str, Any]]:
    """Sections split at headings: `s0` holds text before the first heading (omitted if
    empty), then `s1`, `s2`, ... titled by their heading."""
    sections: list[dict[str, Any]] = [{"id": "s0", "title": "", "paragraphs": []}]
    for kind, text in blocks:
        if kind == "head":
            sections.append({"id": f"s{len(sections)}", "title": text, "paragraphs": []})
        elif text:
            paras = sections[-1]["paragraphs"]
            paras.append({"n": len(paras) + 1, "text": text})
    if not sections[0]["paragraphs"]:
        sections.pop(0)
        for i, section in enumerate(sections, start=1):
            section["id"] = f"s{i}"
    return sections


def pdf_sections(pages: Sequence[str]) -> list[dict[str, Any]]:
    """One section per page (`p1`, `p2`, ... titled "Page N"); empty pages kept."""
    out = []
    for i, text in enumerate(pages, start=1):
        paras = [{"n": n, "text": t} for n, t in enumerate(split_pdf_page(text), start=1)]
        out.append({"id": f"p{i}", "title": f"Page {i}", "paragraphs": paras})
    return out


def document(extractor: str, title: str, sections: list[dict[str, Any]]) -> dict[str, Any]:
    chars = sum(len(p["text"]) for s in sections for p in s["paragraphs"])
    return {"extractor": extractor, "title": title, "sections": sections, "char_count": chars}


# --- parsers (imported lazily: only present in the image) ---------------------------------


def extract_html(data: str) -> dict[str, Any]:
    import trafilatura  # type: ignore[import-not-found,unused-ignore]

    xml = trafilatura.extract(
        data,
        output_format="xml",
        with_metadata=True,
        include_comments=False,
        include_tables=True,
        include_images=False,
        include_links=False,
        deduplicate=False,
    )
    if not xml:
        return document(f"trafilatura/{trafilatura.__version__}", "", [])
    title, blocks = blocks_from_xml(xml)
    return document(f"trafilatura/{trafilatura.__version__}", title, sections_from_blocks(blocks))


def extract_pdf(path: str) -> dict[str, Any]:
    import pypdf  # type: ignore[import-not-found,unused-ignore]

    reader = pypdf.PdfReader(path)
    if reader.is_encrypted:
        return {"error": "encrypted_pdf"}
    if len(reader.pages) > MAX_PAGES:
        return {"error": "too_large"}
    pages = [page.extract_text() or "" for page in reader.pages]
    title = ""
    try:
        meta = reader.metadata
        if meta is not None and meta.title:
            title = clean(str(meta.title))
    except Exception:
        title = ""
    return document(f"pypdf/{pypdf.__version__}", title, pdf_sections(pages))


def run(path: str) -> dict[str, Any]:
    with open(path, "rb") as fh:
        data = fh.read()
    kind = sniff(data)
    if kind == "pdf":
        return extract_pdf(path)
    if kind == "html":
        return extract_html(data.decode("utf-8"))
    return {"error": "unsupported_type"}


def main() -> int:
    out = run(IN_PATH)
    text = json.dumps(out, ensure_ascii=False, separators=(",", ":")) + "\n"
    # A lone surrogate from a parser becomes "?" rather than a crash.
    sys.stdout.buffer.write(text.encode("utf-8", errors="replace"))
    sys.stdout.buffer.flush()
    return 0


if __name__ == "__main__":
    sys.exit(main())
