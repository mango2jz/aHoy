"""`ahoy-eval` console script: runs `backend/evals/run.py`.

The eval harness lives in `backend/evals/` (outside the installed package, like the
fixture it ships with), so this shim puts `backend/` on the path and delegates. It only
works from a source checkout.
"""

import importlib
import sys
from collections.abc import Sequence
from pathlib import Path


def main(argv: Sequence[str] | None = None) -> int:
    backend = str(Path(__file__).resolve().parents[2])
    if backend not in sys.path:
        sys.path.insert(0, backend)
    run = importlib.import_module("evals.run")
    return int(run.main(argv))
