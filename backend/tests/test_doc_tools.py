"""Document tools (T47): outline, read_section, search over an ExtractedDocument."""

import json
from pathlib import Path
from uuid import uuid4

import pytest

from ahoy.sources import doc_tools
from ahoy.sources.models import ExtractedDocument
from ahoy.tools import ToolError


def make_doc(sections: list[tuple[str, str, list[str]]]) -> ExtractedDocument:
    secs = [
        {
            "id": sid,
            "title": title,
            "paragraphs": [{"n": i, "text": t} for i, t in enumerate(pars, start=1)],
        }
        for sid, title, pars in sections
    ]
    chars = sum(len(t) for _s, _t, pars in sections for t in pars)
    return ExtractedDocument.model_validate(
        {"extractor": "trafilatura/2.0.0", "title": "Doc", "sections": secs, "char_count": chars}
    )


def test_load_extracted_validates_and_caches(tmp_path: Path) -> None:
    sid = uuid4()
    (tmp_path / str(sid)).mkdir()
    doc = make_doc([("s1", "Intro", ["Hello world."])])
    path = tmp_path / str(sid) / "extracted.json"
    path.write_text(doc.model_dump_json())
    loaded = doc_tools.load_extracted(tmp_path, sid)
    assert loaded == doc
    assert doc_tools.load_extracted(str(tmp_path), sid) is loaded  # cached
    path.write_text(json.dumps({"nope": 1}))
    with pytest.raises(ValueError):  # invalid content (mtime changed) is refused
        doc_tools.load_extracted(tmp_path, sid)


def test_outline_lists_sections() -> None:
    doc = make_doc([("s1", "Intro", ["a", "b"]), ("s2", "Methods", ["c"])])
    assert doc_tools.outline(doc).splitlines() == [
        "s1  Intro  (2 paragraphs)",
        "s2  Methods  (1 paragraphs)",
    ]


def test_read_section_prefixes_paragraph_numbers() -> None:
    doc = make_doc([("s1", "Intro", ["alpha", "beta", "gamma"])])
    out = doc_tools.read_section(doc, "s1")
    assert out.splitlines()[1:] == ["¶1 alpha", "¶2 beta", "¶3 gamma"]
    assert doc_tools.read_section(doc, "s1", 3).splitlines()[1:] == ["¶3 gamma"]


def test_read_section_caps_at_12000_characters_and_says_where_to_continue() -> None:
    pars = ["x" * 5000, "y" * 5000, "z" * 5000]
    doc = make_doc([("s1", "Big", pars)])
    out = doc_tools.read_section(doc, "s1")
    assert "¶1 " in out and "¶2 " in out and "¶3 " not in out
    assert "continue with start_par=3" in out
    body = "\n".join(line for line in out.splitlines() if line.startswith("¶"))
    assert len(body) <= doc_tools.READ_SECTION_MAX_CHARS
    assert "¶3 " in doc_tools.read_section(doc, "s1", 3)


def test_read_section_clips_one_oversized_paragraph() -> None:
    doc = make_doc([("s1", "Big", ["q" * 20_000, "after"])])
    out = doc_tools.read_section(doc, "s1")
    assert "clipped" in out and "continue with start_par=2" in out
    assert out.count("q") == doc_tools.READ_SECTION_MAX_CHARS - len("¶1 ")


@pytest.mark.parametrize(("section", "start"), [("s9", 1), ("s1", 0), ("s1", 4), ("s1", -1)])
def test_read_section_refusals(section: str, start: int) -> None:
    doc = make_doc([("s1", "Intro", ["a", "b", "c"])])
    with pytest.raises(ToolError):
        doc_tools.read_section(doc, section, start)


def test_search_is_literal_case_insensitive_with_snippets() -> None:
    doc = make_doc(
        [
            ("s1", "A", ["The Quick brown fox", "nothing here"]),
            ("s2", "B", ["a.b matches literally, not regex: axb"]),
        ]
    )
    assert doc_tools.search(doc, "quick").splitlines() == ["s1 ¶1: The Quick brown fox"]
    assert doc_tools.search(doc, "a.b").splitlines() == [
        "s2 ¶1: a.b matches literally, not regex: axb"
    ]
    assert doc_tools.search(doc, "zzz") == "no matches"


def test_search_snippet_is_trimmed_around_the_match() -> None:
    text = "l" * 200 + "NEEDLE" + "r" * 200
    out = doc_tools.search(make_doc([("s1", "A", [text])]), "needle")
    assert out.startswith("s1 ¶1: …") and out.endswith("…")
    assert "NEEDLE" in out and len(out) < 120


def test_search_caps_at_50_hits() -> None:
    doc = make_doc([("s1", "A", [f"hit {i}" for i in range(80)])])
    lines = doc_tools.search(doc, "HIT").splitlines()
    assert len(lines) == 51 and lines[-1].startswith("[more than 50")
    assert lines[0] == "s1 ¶1: hit 0" and lines[49] == "s1 ¶50: hit 49"


def test_search_empty_query_is_refused() -> None:
    with pytest.raises(ToolError):
        doc_tools.search(make_doc([("s1", "A", ["a"])]), "   ")


def test_load_extracted_missing_file_and_str_id(tmp_path: Path) -> None:
    with pytest.raises(FileNotFoundError):
        doc_tools.load_extracted(tmp_path, uuid4())
    with pytest.raises(TypeError):
        doc_tools.load_extracted(tmp_path, str(uuid4()))  # type: ignore[arg-type]


def test_snippet_edges() -> None:
    start = doc_tools.search(make_doc([("s1", "A", ["NEEDLE" + "r" * 200])]), "needle")
    assert start.startswith("s1 ¶1: NEEDLE") and start.endswith("…")
    end = doc_tools.search(make_doc([("s1", "A", ["l" * 200 + "NEEDLE"])]), "needle")
    assert end.startswith("s1 ¶1: …") and end.endswith("NEEDLE")
    short = doc_tools.search(make_doc([("s1", "A", ["a needle b"])]), "needle")
    assert short == "s1 ¶1: a needle b"


def test_read_section_on_an_empty_section() -> None:
    doc = make_doc([("s0", "Preamble", []), ("s1", "A", ["x"])])
    assert "empty section" in doc_tools.read_section(doc, "s0")
