from __future__ import annotations

import re
from typing import Self

from pydantic import BaseModel, ConfigDict, Field, model_validator

_SECTION_ID = re.compile(r"^[sp](0|[1-9][0-9]{0,5})$")
_EXTRACTOR = r"^(trafilatura|pypdf)/[0-9][0-9.]*$"
MAX_TITLE_CHARS = 1000
MAX_HTML_SECTIONS = 5000


class Paragraph(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    n: int = Field(ge=1)
    text: str = Field(min_length=1)


class Section(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    id: str
    title: str = Field(max_length=MAX_TITLE_CHARS)
    paragraphs: list[Paragraph]

    @model_validator(mode="after")
    def _anchors(self) -> Self:
        if not _SECTION_ID.fullmatch(self.id):
            raise ValueError("section id must be s<k> or p<k>")
        if [p.n for p in self.paragraphs] != list(range(1, len(self.paragraphs) + 1)):
            raise ValueError("paragraphs must be numbered 1..n in order")
        return self


class ExtractedDocument(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    extractor: str = Field(pattern=_EXTRACTOR)
    title: str = Field(max_length=MAX_TITLE_CHARS)
    sections: list[Section]
    char_count: int = Field(ge=0)

    @model_validator(mode="after")
    def _consistent(self) -> Self:
        ids = [s.id for s in self.sections]
        if len(set(ids)) != len(ids):
            raise ValueError("section ids must be unique")
        html = self.extractor.startswith("trafilatura/")
        if any(i[0] != ("s" if html else "p") for i in ids):
            raise ValueError("section ids must be s<k> for HTML and p<k> for PDF")
        if html and len(ids) > MAX_HTML_SECTIONS:
            raise ValueError("too many sections")
        if self.char_count != sum(len(p.text) for s in self.sections for p in s.paragraphs):
            raise ValueError("char_count does not match the paragraphs")
        return self
