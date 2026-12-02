"""The page's test inputs that come from elsewhere in the repo stay equal to their sources.

web/src/test/hostile.json is the flow's hostile corpus, which the page's render
test (web/src/test/render.test.tsx) puts in every text the page shows. The web
tests run on Node alone, so the corpus is written out as JSON; this keeps it
the flow's, string for string.
"""

import json
from pathlib import Path

from hostile_corpus import CORPUS

WEB = Path(__file__).resolve().parents[2] / "web"


def _decoded(entry: str | dict[str, object]) -> str:
    if isinstance(entry, str):
        return entry
    unit, times = entry["repeat"], entry["times"]
    assert isinstance(unit, str) and isinstance(times, int)
    return unit * times


def test_the_pages_hostile_corpus_is_the_flows() -> None:
    doc = json.loads((WEB / "src" / "test" / "hostile.json").read_text(encoding="utf-8"))
    assert [_decoded(e) for e in doc["corpus"]] == CORPUS


def test_the_corpus_file_is_ascii_and_names_no_address() -> None:
    raw = (WEB / "src" / "test" / "hostile.json").read_bytes()
    assert raw.isascii()
    assert b"@" not in raw  # escaped, so no line reads as an email to the commit scan
