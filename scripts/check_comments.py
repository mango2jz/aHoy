import argparse
import ast
import io
import json
import re
import subprocess
import sys
import tokenize
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

PY_ROOTS = ("backend/src", "backend/tests", "backend/evals", "backend/alembic")
TS_ROOTS = ("frontend/src", "frontend/tests", "frontend/e2e", "frontend/scripts")
TS_FILES = ("frontend/eslint.config.js", "frontend/vite.config.ts", "frontend/playwright.config.ts")
EXCLUDED = ("backend/evals/fixture/", "frontend/src/api/schema.d.ts")

PY_PRAGMA = re.compile(
    r"^# (?:"
    r"noqa: [A-Z]+[0-9]+(?:, ?[A-Z]+[0-9]+)*"
    r"|ruff: noqa: [A-Z]+[0-9]+(?:, ?[A-Z]+[0-9]+)*"
    r"|type: ignore\[[a-z-]+(?:, ?[a-z-]+)*\]"
    r"|pragma: no cover"
    r")$"
)
TS_PRAGMA = re.compile(
    r"^(?:// eslint-disable-next-line [@a-z/-]+(?:, ?[@a-z/-]+)*"
    r"|/// <reference [a-z]+=\"[^\"]+\" />)$"
)
TS_TEST_PRAGMA = re.compile(r"^// @ts-expect-error\b")
MODEL_BASES = {"BaseModel", "RootModel", "BaseSettings", "Enum", "StrEnum", "IntEnum"}
ROUTE_METHODS = {"get", "post", "put", "patch", "delete", "head", "options", "api_route", "websocket"}

HELP = (
    "Comments are not allowed. Say it in a name, a type, a test or the spec. "
    "If the comment explains a workaround, fix the cause instead and stop if it is out of scope. "
    "Allowed: rule-specific pragmas (# noqa: CODE, # type: ignore[code], # pragma: no cover, "
    "// eslint-disable-next-line rule, /// <reference ... />, // @ts-expect-error in frontend/tests) "
    "and docstrings on Pydantic models, enums and FastAPI route handlers in backend/src."
)


def tracked(roots: tuple[str, ...], suffixes: tuple[str, ...]) -> list[str]:
    out = subprocess.run(
        ["git", "ls-files", "--cached", "--others", "--exclude-standard", *roots],
        cwd=ROOT,
        check=True,
        capture_output=True,
        text=True,
    ).stdout.split()
    return [f for f in out if f.endswith(suffixes) and not f.startswith(EXCLUDED)]


def model_class_names(files: list[str]) -> set[str]:
    bases: dict[str, set[str]] = {}
    for f in files:
        if not f.startswith("backend/src/"):
            continue
        for node in ast.walk(ast.parse((ROOT / f).read_text())):
            if isinstance(node, ast.ClassDef):
                names = {b.id if isinstance(b, ast.Name) else getattr(b, "attr", "") for b in node.bases}
                bases.setdefault(node.name, set()).update(names)
    models = set(MODEL_BASES)
    changed = True
    while changed:
        changed = False
        for name, parents in bases.items():
            if name not in models and parents & models:
                models.add(name)
                changed = True
    return models


def is_route(node: ast.AST) -> bool:
    if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
        return False
    for dec in node.decorator_list:
        target = dec.func if isinstance(dec, ast.Call) else dec
        if isinstance(target, ast.Attribute) and target.attr in ROUTE_METHODS:
            return True
    return False


def docstring_allowed(node: ast.AST, path: str, models: set[str]) -> bool:
    if not path.startswith("backend/src/"):
        return False
    if isinstance(node, ast.ClassDef):
        return node.name in models
    return is_route(node)


def py_violations(path: str, models: set[str]) -> list[tuple[int, str]]:
    text = (ROOT / path).read_text()
    found: list[tuple[int, str]] = []
    for tok in tokenize.generate_tokens(io.StringIO(text).readline):
        if tok.type != tokenize.COMMENT:
            continue
        if tok.start[0] == 1 and tok.string.startswith("#!"):
            continue
        if not PY_PRAGMA.match(tok.string):
            found.append((tok.start[0], tok.string))
    for node in ast.walk(ast.parse(text)):
        if not isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        if ast.get_docstring(node, clean=False) is None:
            continue
        if not docstring_allowed(node, path, models):
            doc = node.body[0]
            found.append((doc.lineno, "docstring"))
    return found


def ts_violations(paths: list[str]) -> dict[str, list[tuple[int, str]]]:
    if not paths:
        return {}
    out = subprocess.run(
        ["node", "scripts/comment-ranges.mjs", *[str(ROOT / p) for p in paths]],
        cwd=ROOT / "frontend",
        check=True,
        capture_output=True,
        text=True,
    ).stdout
    ranges = json.loads(out)
    result: dict[str, list[tuple[int, str]]] = {}
    for p in paths:
        bad = []
        for r in ranges[str(ROOT / p)]:
            first = r["text"].splitlines()[0]
            if TS_PRAGMA.match(r["text"]):
                continue
            if p.startswith("frontend/tests/") and TS_TEST_PRAGMA.match(r["text"]):
                continue
            bad.append((r["line"], first))
        result[p] = bad
    return result


def added_lines(base: str) -> dict[str, set[int]]:
    diff = subprocess.run(
        ["git", "diff", "-U0", "--no-color", base, "--"],
        cwd=ROOT,
        check=True,
        capture_output=True,
        text=True,
    ).stdout
    lines: dict[str, set[int]] = {}
    current = None
    for row in diff.splitlines():
        if row.startswith("+++ "):
            current = row[6:] if row.startswith("+++ b/") else None
        elif row.startswith("@@") and current:
            m = re.search(r"\+(\d+)(?:,(\d+))?", row)
            assert m
            start, count = int(m.group(1)), int(m.group(2) or "1")
            lines.setdefault(current, set()).update(range(start, start + count))
    untracked = subprocess.run(
        ["git", "ls-files", "--others", "--exclude-standard"],
        cwd=ROOT,
        check=True,
        capture_output=True,
        text=True,
    ).stdout.split()
    for f in untracked:
        lines[f] = set(range(1, len((ROOT / f).read_text(errors="replace").splitlines()) + 2))
    return lines


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--lang", choices=["py", "ts", "all"], default="all")
    parser.add_argument("--base", help="check only lines added since this git ref")
    args = parser.parse_args()

    found: dict[str, list[tuple[int, str]]] = {}
    if args.lang in ("py", "all"):
        files = tracked(PY_ROOTS, (".py",))
        models = model_class_names(files)
        for f in files:
            found[f] = py_violations(f, models)
    if args.lang in ("ts", "all"):
        files = tracked(TS_ROOTS, (".ts", ".tsx", ".js", ".mjs")) + [
            f for f in TS_FILES if (ROOT / f).exists()
        ]
        found.update(ts_violations(files))

    if args.base:
        added = added_lines(args.base)
        found = {f: [v for v in vs if v[0] in added.get(f, set())] for f, vs in found.items()}

    total = 0
    for f, vs in sorted(found.items()):
        for line, text in vs:
            print(f"{f}:{line}: {text[:100]}")
            total += 1
    if total:
        print(f"\n{total} comment(s) found. {HELP}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
