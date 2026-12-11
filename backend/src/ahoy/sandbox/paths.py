from __future__ import annotations

import fnmatch
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Literal

DENYLIST_PATTERNS: tuple[str, ...] = (".env*", "*.pem", "*.key", "id_*")

PathErrorReason = Literal[
    "nul", "absolute", "escape", "symlink_escape", "denylisted", "git_dir", "invalid"
]


class PathError(ValueError):
    def __init__(self, reason: PathErrorReason, path: str, detail: str = "") -> None:
        self.reason: PathErrorReason = reason
        self.path = path
        msg = f"path refused ({reason}): {path!r}"
        super().__init__(f"{msg}: {detail}" if detail else msg)


@dataclass(frozen=True)
class Snapshot:
    root: Path

    def __post_init__(self) -> None:
        root = Path(self.root).resolve(strict=True)
        if not root.is_dir():
            raise ValueError(f"snapshot root is not a directory: {root}")
        object.__setattr__(self, "root", root)


def is_denylisted(rel_path: str | PurePosixPath) -> bool:
    for part in PurePosixPath(rel_path).parts:
        name = part.lower()
        if any(fnmatch.fnmatchcase(name, pat) for pat in DENYLIST_PATTERNS):
            return True
    return False


def has_git_component(rel_path: str | PurePosixPath) -> bool:
    return any(part.lower() == ".git" for part in PurePosixPath(rel_path).parts)


def is_valid_utf8(name: str) -> bool:
    try:
        name.encode("utf-8")
    except UnicodeEncodeError:
        return False
    return True


def _inside(path: Path, root: Path) -> bool:
    return path.is_relative_to(root)


def resolve(snapshot: Snapshot, path: str) -> Path:
    if "\x00" in path:
        raise PathError("nul", path.replace("\x00", "\\0"))
    if path.startswith(("/", "\\")) or PurePosixPath(path).is_absolute():
        raise PathError("absolute", path)
    if not is_valid_utf8(path):
        raise PathError("invalid", path.encode("utf-8", "backslashreplace").decode(), "not UTF-8")
    if is_denylisted(path):
        raise PathError("denylisted", path)
    if has_git_component(path):
        raise PathError("git_dir", path)

    root = snapshot.root
    cur = root
    for part in PurePosixPath(path).parts:
        if part in ("", "."):
            continue
        if part == "..":
            if cur == root:
                raise PathError("escape", path)
            cur = cur.parent
            continue
        nxt = cur / part
        try:
            is_link = nxt.is_symlink()
        except OSError as exc:
            raise PathError("invalid", path, exc.strerror or "") from exc
        if is_link:
            try:
                target = nxt.resolve(strict=False)
            except (OSError, RuntimeError) as exc:
                raise PathError("invalid", path, "symlink loop") from exc
            if target.is_symlink():
                raise PathError("invalid", path, "symlink loop")
            if not _inside(target, root):
                raise PathError("symlink_escape", path)
            cur = target
        else:
            cur = nxt

    try:
        final = cur.resolve(strict=False)
    except (OSError, RuntimeError) as exc:
        raise PathError("invalid", path, "symlink loop") from exc
    if not _inside(final, root):
        raise PathError("symlink_escape", path)
    final_rel = final.relative_to(root).as_posix()
    if is_denylisted(final_rel):
        raise PathError("denylisted", path)
    if has_git_component(final_rel):
        raise PathError("git_dir", path)
    return final


def relative(snapshot: Snapshot, abs_path: Path) -> str:
    rel = abs_path.relative_to(snapshot.root).as_posix()
    return rel or "."
