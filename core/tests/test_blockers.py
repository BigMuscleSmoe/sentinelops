"""sentinelops_core.models.PrBlocker against the page's contract (web/src/api/contract.ts): the same names, in order."""

import re
from pathlib import Path

from sentinelops_core.models import PrBlocker

CONTRACT = (Path(__file__).resolve().parents[2] / "web" / "src" / "api" / "contract.ts").read_text(encoding="utf-8")


def test_the_blockers_are_the_contracts_in_pr_blockers_order() -> None:
    union = re.search(r"export type Blocker = ([^;]+);", CONTRACT)[1]  # type: ignore[index]

    assert re.findall(r'"(\w+)"', union) == [b.value for b in PrBlocker]
