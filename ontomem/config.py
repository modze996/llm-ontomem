"""Makes llm-ontocheck's `core` package importable (it has no pyproject)."""

import os
import sys
from pathlib import Path


def ensure_ontocheck_on_path() -> None:
    path = os.environ.get("ONTOCHECK_PATH") or str(Path(__file__).resolve().parents[2] / "llm-ontocheck")
    if path not in sys.path:
        sys.path.insert(0, path)
