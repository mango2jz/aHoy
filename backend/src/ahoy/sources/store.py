"""The document store (spec/sources.md -> Document store, D23).

Layout: `${DOC_STORE_DIR}/<session_id>/original.<pdf|html>` and `extracted.json`, made
read-only after extraction. Uploads stream into `${DOC_STORE_DIR}/.incoming/<random>/`
first and are renamed to `<session_id>/` once the session row commits.

Never evicted. A session's directory goes when the session is purged (`remove`). The
daily `sweep` removes session directories that have no `documents` row (crash safety)
and `.incoming` leftovers, both only once they are older than an hour, so a preparation
in flight is never swept. Only the backend writes here; nothing in it is a path the user
chose (an upload's file name is display only).
"""

from __future__ import annotations

import contextlib
import logging
import os
import secrets
import shutil
import stat
import time
from collections.abc import Iterable
from pathlib import Path
from typing import Literal
from uuid import UUID

from ahoy.sources.fetch import Fetched

log = logging.getLogger("ahoy.sources.store")

INCOMING = ".incoming"
SWEEP_GRACE_S = 3600.0  # leftovers younger than this are kept (a preparation may own them)
SWEEP_INTERVAL_S = 24 * 3600.0
OriginalKind = Literal["pdf", "html"]


def original_name(kind: OriginalKind) -> str:
    return f"original.{kind}"


def stored_html(fetched: Fetched) -> bytes:
    """A fetched HTML body as UTF-8 text: decoded with its declared charset, else UTF-8
    (the fetcher's own rule, which already refused anything that does not decode). The
    extractor reads only UTF-8. `documents.sha256` stays the hash of the fetched bytes."""
    return fetched.body.decode(fetched.charset or "utf-8").encode("utf-8")


_CHMOD_NOFOLLOW = os.chmod in os.supports_follow_symlinks


def _writable(path: Path) -> None:
    """Make a store directory owner-writable again. Never follows a symlink: where chmod
    cannot act on the link itself, a symlink is left alone."""
    with contextlib.suppress(OSError):
        if _CHMOD_NOFOLLOW:
            os.chmod(path, stat.S_IRWXU, follow_symlinks=False)
        elif not path.is_symlink():
            os.chmod(path, stat.S_IRWXU)


def _is_real_dir(path: Path) -> bool:
    """A directory, not a symlink to one."""
    try:
        return stat.S_ISDIR(path.lstat().st_mode)
    except OSError:
        return False


def _rmtree(path: Path) -> None:
    """Remove `path` (a store directory, possibly made read-only). Missing is fine."""
    if not path.exists() and not path.is_symlink():
        return
    if path.is_symlink() or not path.is_dir():
        path.unlink(missing_ok=True)
        return
    _writable(path)
    for child in path.iterdir():
        if child.is_dir() and not child.is_symlink():
            _writable(child)

    def retry(func: object, p: str, _exc: BaseException) -> None:
        _writable(Path(p).parent)
        _writable(Path(p))
        if callable(func):
            func(p)

    shutil.rmtree(path, onexc=retry)


class DocStore:
    """`${DOC_STORE_DIR}`. The root is canonical (the runner refuses non-canonical paths)
    and is created on first use, not at construction."""

    def __init__(self, root: Path | str) -> None:
        self.root = Path(os.path.realpath(root))

    def _ensure_root(self) -> None:
        self.root.mkdir(mode=0o700, parents=True, exist_ok=True)

    def session_dir(self, session_id: UUID) -> Path:
        return self.root / str(UUID(str(session_id)))

    def original_path(self, session_id: UUID, kind: OriginalKind) -> Path:
        return self.session_dir(session_id) / original_name(kind)

    # --- uploads -------------------------------------------------------------------------

    def new_incoming(self) -> Path:
        """A fresh, empty `.incoming/<random>/` directory for one upload."""
        self._ensure_root()
        incoming = self.root / INCOMING
        incoming.mkdir(mode=0o700, exist_ok=True)
        path = incoming / secrets.token_hex(16)
        path.mkdir(mode=0o700)
        return path

    def adopt(self, incoming: Path, session_id: UUID) -> Path:
        """Rename an upload's incoming directory to the session's directory."""
        if incoming.parent != self.root / INCOMING:
            raise ValueError("not an incoming directory of this store")
        target = self.session_dir(session_id)
        os.rename(incoming, target)  # fails if the target exists: never merged
        return target

    def discard(self, path: Path) -> None:
        """Delete an incoming or session directory after a failure."""
        if path.parent not in (self.root, self.root / INCOMING):
            raise ValueError("not a directory of this store")
        _rmtree(path)

    # --- fetched documents ---------------------------------------------------------------

    def write_original(self, session_id: UUID, kind: OriginalKind, data: bytes) -> Path:
        """Write the session's original (Link sources) into a new session directory."""
        self._ensure_root()
        directory = self.session_dir(session_id)
        directory.mkdir(mode=0o700)
        path = directory / original_name(kind)
        with open(path, "xb") as fh:
            fh.write(data)
            fh.flush()
            os.fsync(fh.fileno())
        return path

    def make_read_only(self, session_id: UUID) -> None:
        """After extraction: files 0400, the directory 0500 (owner only, read-only)."""
        directory = self.session_dir(session_id)
        for child in directory.iterdir():
            if child.is_file() and not child.is_symlink():
                os.chmod(child, stat.S_IRUSR)
        os.chmod(directory, stat.S_IRUSR | stat.S_IXUSR)

    # --- deletion ------------------------------------------------------------------------

    def remove(self, session_id: UUID) -> None:
        """Delete the session's directory (purge). Missing is fine."""
        _rmtree(self.session_dir(session_id))

    def sweep(self, keep: Iterable[UUID], *, now: float | None = None) -> int:
        """Remove session directories not in `keep` and `.incoming` entries, each only
        when older than SWEEP_GRACE_S. Anything that is not a session id is left alone.
        Returns how many entries were removed."""
        if not self.root.is_dir():
            return 0
        cutoff = (time.time() if now is None else now) - SWEEP_GRACE_S
        kept = {str(k) for k in keep}
        removed = 0

        def old(path: Path) -> bool:
            try:
                return path.lstat().st_mtime < cutoff
            except OSError:
                return False

        for entry in self.root.iterdir():
            if entry.name == INCOMING:
                continue
            try:
                name = str(UUID(entry.name))
            except ValueError:
                continue
            if name != entry.name or name in kept or not old(entry):
                continue
            _rmtree(entry)
            removed += 1
        incoming = self.root / INCOMING
        if _is_real_dir(incoming):  # a symlinked .incoming is never followed
            for entry in incoming.iterdir():
                if old(entry):
                    _rmtree(entry)
                    removed += 1
        if removed:
            log.info("document store sweep removed %d entries", removed)
        return removed
