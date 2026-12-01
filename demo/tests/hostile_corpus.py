"""The remediation flow's hostile strings (remediation/tests/hostile.py), loaded by path: one corpus for every edge.

The Phase 5 plan's log-line rule is tested as the flow's PR body was: each string
in every field of a request, through both demo handlers.
"""

import importlib.util
from pathlib import Path

_PATH = Path(__file__).resolve().parents[2] / "remediation" / "tests" / "hostile.py"
_spec = importlib.util.spec_from_file_location("remediation_hostile", _PATH)
assert _spec is not None and _spec.loader is not None
_module = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_module)

CORPUS: list[str] = list(_module.CORPUS)
