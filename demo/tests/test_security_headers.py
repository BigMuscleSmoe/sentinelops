"""Both functions' answers carry the edge's five security headers, refusals included.

A viewer-response CloudFront Function doesn't run when the origin answers 400 or
above (measured 2026-12-02), so the edge's headers reached only the functions'
200s: a refusal went out bare. The functions now set the same five on every
answer themselves (handler.respond), and these tests keep them the edge's.
"""

import re
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, get_args

import pytest

from sentinelops_demo import break_handler, handler
from sentinelops_demo.breaks import Outcome, answer
from sentinelops_demo.contract import SECURITY_HEADERS, BreakReason, ErrorBody
from sentinelops_demo.documents import RECORDED_RUN
from test_break_handler import EDGE as BREAK_EDGE
from test_break_handler import STARTED, Recorder, post
from test_handler import docs, event

EDGE_DIR = Path(__file__).resolve().parents[2] / "web" / "edge"
PACKAGE = Path(handler.__file__).resolve().parent
STRING = r"'[^'\\\n]*'|\"[^\"\\\n]*\""


def edge_security(name: str) -> dict[str, str]:
    """An edge function's SECURITY object, each value's string literals joined as the runtime joins them."""
    source = (EDGE_DIR / name).read_text(encoding="utf-8")
    [block] = re.findall(r"\nvar SECURITY = \{\n(.*?)\n\};\n", source, re.S)
    pairs = re.findall(rf"^\s*({STRING}):\s*((?:{STRING})(?:\s*\+\s*(?:{STRING}))*),?$", block, re.M | re.S)
    found = {key[1:-1]: "".join(part[1:-1] for part in re.findall(STRING, value)) for key, value in pairs}
    # Every line of the block was read: a key or a value this parser missed would fail here.
    assert sum(len(re.findall(STRING, value)) + 1 for _, value in pairs) == len(re.findall(STRING, block))
    return found


def security(reply: dict[str, Any]) -> dict[str, Any]:
    return {name: reply["headers"].get(name) for name in SECURITY_HEADERS}


@pytest.mark.parametrize("name", ["viewer-response.js", "viewer-request.js"])
def test_the_functions_headers_are_the_edges(name: str) -> None:
    assert edge_security(name) == SECURITY_HEADERS
    assert len(SECURITY_HEADERS) == 5
    assert all(header == header.lower() for header in SECURITY_HEADERS)  # no second spelling beside the edge's


READS = {
    "the live view": (event("/api/live"), 200),
    "the timeline": (event("/api/incidents"), 200),
    "an incident": (event(f"/api/incidents/{RECORDED_RUN}"), 200),
    "an incident not there": (event("/api/incidents/checkout-api-20990101T000000Z"), 404),
    "a malformed ID": (event("/api/incidents/not-an-id"), 404),
    "another path": (event("/"), 404),
    "another method": (event("/api/live", "POST"), 405),
    "HEAD": (event("/api/incidents", "HEAD"), 200),
}


@pytest.mark.parametrize(("request_", "status"), list(READS.values()), ids=list(READS))
def test_every_read_answer_carries_the_headers(request_: dict[str, Any], status: int, capsys: pytest.CaptureFixture[str]) -> None:
    reply = handler.serve(request_, docs)

    assert reply["statusCode"] == status
    assert security(reply) == SECURITY_HEADERS


def test_a_read_failure_carries_the_headers(capsys: pytest.CaptureFixture[str]) -> None:
    def fails() -> Any:
        raise RuntimeError("no tables")

    reply = handler.serve(event("/api/incidents"), fails)
    assert (reply["statusCode"], security(reply)) == (503, SECURITY_HEADERS)


@pytest.mark.parametrize(("request_", "status", "error"), list(BREAK_EDGE.values()), ids=list(BREAK_EDGE))
def test_every_break_refusal_before_the_limits_carries_the_headers(
    request_: dict[str, Any], status: int, error: str, capsys: pytest.CaptureFixture[str]
) -> None:
    reply = break_handler.serve(request_, lambda: Recorder())  # type: ignore[arg-type,return-value]

    assert reply["statusCode"] == status
    assert security(reply) == SECURITY_HEADERS


@pytest.mark.parametrize("reason", list(get_args(BreakReason)))
def test_every_break_answer_carries_the_headers(reason: str, capsys: pytest.CaptureFixture[str]) -> None:
    outcome = STARTED if reason == "started" else Outcome(answer(reason, datetime(2026, 12, 2, tzinfo=UTC)))  # type: ignore[arg-type]
    reply = break_handler.serve(post(), lambda: Recorder(outcome))  # type: ignore[arg-type,return-value]

    assert reply["statusCode"] == break_handler.STATUS[reason]  # type: ignore[index]
    assert security(reply) == SECURITY_HEADERS


def test_a_break_failure_carries_the_headers(capsys: pytest.CaptureFixture[str]) -> None:
    def fails() -> Any:
        raise RuntimeError("no controller")

    after_mode = break_handler.serve(post(), fails)
    before_mode = break_handler.serve({**post(), "requestContext": "not a map"}, fails)

    for reply in (after_mode, before_mode):
        assert (reply["statusCode"], security(reply)) == (503, SECURITY_HEADERS)


def test_the_cases_above_reach_every_status_either_function_answers() -> None:
    break_statuses = {status for _, status, _ in BREAK_EDGE.values()} | set(break_handler.STATUS.values())
    assert break_statuses == {200, 400, 404, 405, 409, 413, 429, 503}
    assert {status for _, status in READS.values()} | {503} == {200, 404, 405, 503}


def test_only_respond_builds_an_answer() -> None:
    """Every answer goes through handler.respond, so none can leave without the headers."""
    found = [
        (path.name, number)
        for path in sorted(PACKAGE.glob("*.py"))
        for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1)
        if re.search(r"""["']statusCode["']\s*:""", line)
    ]
    assert [name for name, _ in found] == ["handler.py"]
    assert "def respond(" in (PACKAGE / "handler.py").read_text(encoding="utf-8")


def test_the_headers_follow_the_answers_own_so_nothing_overrides_them() -> None:
    reply = handler.respond(404, ErrorBody(error="not_found"), 15)
    assert list(reply["headers"]) == ["content-type", "cache-control", *SECURITY_HEADERS]
    assert reply["headers"]["content-type"] == "application/json"
