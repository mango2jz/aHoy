"""PDF uploads (spec/sources.md -> Uploads): one multipart `file` field, streamed to disk.

The route checks the notice and the limits first, then calls `receive_pdf`, which reads
the request body chunk by chunk (python-multipart's streaming parser), writes the file
part into the upload's `.incoming/<random>/original.pdf`, and stops at the 20 MB cap: the
app enforces it while streaming (dev has no proxy). The first bytes must be `%PDF-`; the
declared content type is not trusted. The client's file name is sanitised for display
and never used as a path.
"""

from __future__ import annotations

import hashlib
import unicodedata
from collections.abc import AsyncIterator
from dataclasses import dataclass
from pathlib import Path
from typing import IO, Literal

from python_multipart import MultipartParser
from python_multipart.multipart import parse_options_header

MAX_PDF_BYTES = 20 * 1024 * 1024
# The whole body: the file plus the multipart framing (headers, boundaries).
MAX_BODY_BYTES = MAX_PDF_BYTES + 64 * 1024
MAX_FILE_NAME = 200
PDF_MAGIC = b"%PDF-"
FIELD = "file"
FALLBACK_NAME = "document.pdf"

UploadReason = Literal["bad_upload", "unsupported_type", "too_large"]


class UploadError(Exception):
    """The upload is refused; `reason` is the 422 reason."""

    def __init__(self, reason: UploadReason) -> None:
        super().__init__(reason)
        self.reason: UploadReason = reason


@dataclass(frozen=True)
class Received:
    path: Path  # <incoming>/original.pdf
    file_name: str  # sanitised, display only
    size: int
    sha256: str


def sanitize_file_name(name: str | None) -> str:
    """Display name: no path parts, no control or format characters, at most 200
    characters; FALLBACK_NAME when nothing is left."""
    base = (name or "").replace("\\", "/").rsplit("/", 1)[-1]
    cleaned = "".join(ch for ch in base if unicodedata.category(ch) not in ("Cc", "Cf", "Cs"))
    cleaned = cleaned.strip().lstrip(".").strip()
    if cleaned in ("", ".", ".."):
        return FALLBACK_NAME
    return cleaned[:MAX_FILE_NAME]


def _disposition(value: bytes) -> tuple[str | None, str | None]:
    """(name, filename) of a `Content-Disposition: form-data` header."""
    kind, params = parse_options_header(value)
    if kind.lower() != b"form-data":
        return None, None
    name = params.get(b"name")
    filename = params.get(b"filename")
    return (
        name.decode("utf-8", "replace") if name is not None else None,
        filename.decode("utf-8", "replace") if filename is not None else None,
    )


class _Receiver:
    """python-multipart callbacks: exactly one `file` part, written to `target`."""

    def __init__(self, target: Path) -> None:
        self.target = target
        self.out: IO[bytes] | None = None
        self.hash = hashlib.sha256()
        self.size = 0
        self.head = b""
        self.file_name: str | None = None
        self.parts = 0
        self.seen_file = False
        self._field = b""
        self._value = b""
        self._headers: dict[bytes, bytes] = {}
        self.in_file = False

    # headers of a part
    def on_part_begin(self) -> None:
        self.parts += 1
        if self.parts > 1:
            raise UploadError("bad_upload")  # exactly one field
        self._headers = {}

    def on_header_field(self, data: bytes, start: int, end: int) -> None:
        self._field += data[start:end]

    def on_header_value(self, data: bytes, start: int, end: int) -> None:
        self._value += data[start:end]

    def on_header_end(self) -> None:
        self._headers[self._field.lower()] = self._value
        self._field = self._value = b""

    def on_headers_finished(self) -> None:
        name, filename = _disposition(self._headers.get(b"content-disposition", b""))
        if name != FIELD or filename is None:
            raise UploadError("bad_upload")
        self.file_name = filename
        self.seen_file = self.in_file = True
        self.out = open(self.target, "xb")  # noqa: SIM115 - closed in close()

    # data of the part
    def on_part_data(self, data: bytes, start: int, end: int) -> None:
        if not self.in_file or self.out is None:
            raise UploadError("bad_upload")
        chunk = data[start:end]
        if len(self.head) < len(PDF_MAGIC):
            self.head += chunk[: len(PDF_MAGIC) - len(self.head)]
            if not PDF_MAGIC.startswith(self.head):
                raise UploadError("unsupported_type")
        self.size += len(chunk)
        if self.size > MAX_PDF_BYTES:
            raise UploadError("too_large")
        self.hash.update(chunk)
        self.out.write(chunk)

    def on_part_end(self) -> None:
        self.in_file = False

    def close(self) -> None:
        if self.out is not None:
            self.out.close()


def _boundary(content_type: str | None) -> bytes:
    kind, params = parse_options_header(content_type or "")
    boundary = params.get(b"boundary")
    if kind.lower() != b"multipart/form-data" or not boundary:
        raise UploadError("bad_upload")
    return boundary


async def receive_pdf(
    body: AsyncIterator[bytes], content_type: str | None, incoming: Path
) -> Received:
    """Stream a multipart body with one PDF `file` part into `incoming/original.pdf`.

    Raises UploadError; the caller deletes `incoming` on any failure. Stops reading the
    body as soon as a limit is crossed, so an oversized upload is cut off, not buffered.
    """
    receiver = _Receiver(incoming / "original.pdf")
    parser = MultipartParser(
        _boundary(content_type),
        {
            "on_part_begin": receiver.on_part_begin,
            "on_header_field": receiver.on_header_field,
            "on_header_value": receiver.on_header_value,
            "on_header_end": receiver.on_header_end,
            "on_headers_finished": receiver.on_headers_finished,
            "on_part_data": receiver.on_part_data,
            "on_part_end": receiver.on_part_end,
        },
    )
    total = 0
    try:
        async for chunk in body:
            total += len(chunk)
            if total > MAX_BODY_BYTES:
                raise UploadError("too_large")
            parser.write(chunk)
        parser.finalize()
    except UploadError:
        raise
    except Exception:  # a malformed body: python-multipart's own errors
        raise UploadError("bad_upload") from None
    finally:
        receiver.close()
    if not receiver.seen_file or receiver.in_file:
        raise UploadError("bad_upload")
    if receiver.head != PDF_MAGIC:
        raise UploadError("unsupported_type")
    return Received(
        path=receiver.target,
        file_name=sanitize_file_name(receiver.file_name),
        size=receiver.size,
        sha256=receiver.hash.hexdigest(),
    )
