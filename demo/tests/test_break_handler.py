"""The break function's edge, and the log-line rule for both handlers (the Phase 5 plan, "No visitor-controlled text").

A visitor's only input is the choice of one of three modes. Each request logs one
line of fixed values; nothing a request carries (path, query, a header's name or
value, the body, the method) may reach a log line or an answer. Tested as the
flow's PR body was: the remediation's hostile strings in every field, through
both handlers, each line read back field by field.
"""

import base64
import json
import re
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, get_args

import pytest

from fakes import TABLES, FakeCloudWatch, FakeDynamoDB, recorded
from hostile_corpus import CORPUS
from sentinelops_demo import break_handler, handler
from sentinelops_demo.break_handler import STATUS, serve
from sentinelops_demo.breaks import NOTES, VIEWER_HEADER, Outcome, answer, viewer_address, visitor_id
from sentinelops_demo.contract import BreakAnswer, BreakReason, Injected
from sentinelops_demo.documents import Documents
from sentinelops_demo.metrics import Reader
from sentinelops_demo.store import Store
from sentinelops_demo.texts import Cleaner
from test_breaks import ALICE, BOB, DAY, NOW, SALT, World

CONTRACT = (Path(__file__).resolve().parents[2] / "web" / "src" / "api" / "contract.ts").read_text(encoding="utf-8")
BODY = '{"mode": "bad_deploy"}'
STARTED = Outcome(
    BreakAnswer(
        ok=True,
        reason="started",
        retry_at="2026-12-01T12:20:00.000Z",
        injected=Injected(mode="bad_deploy", at="2026-12-01T12:00:00.000Z", fault_ends_at="2026-12-01T12:06:30.000Z"),
    ),
    used_today=4,
    used_month=31,
)


def post(body: Any = BODY, *, path: str = "/api/break", method: str = "POST", headers: dict[str, Any] | None = None, b64: bool = False) -> dict[str, Any]:
    sent = {"content-type": "application/json", VIEWER_HEADER: ALICE, **(headers or {})}
    return {
        "rawPath": path,
        "rawQueryString": "",
        "headers": sent,
        "body": body,
        "isBase64Encoded": b64,
        "requestContext": {"http": {"method": method, "path": path}},
    }


class Recorder:
    """A breaker that answers one outcome and keeps what it was asked."""

    def __init__(self, outcome: Outcome = STARTED) -> None:
        self.outcome = outcome
        self.calls: list[tuple[str, Any]] = []

    def start(self, mode: str, viewer: Any) -> Outcome:
        self.calls.append((mode, viewer))
        return self.outcome


def lines(capsys: pytest.CaptureFixture[str]) -> list[dict[str, Any]]:
    return [json.loads(line) for line in capsys.readouterr().out.splitlines() if line]


# --- the edge ----------------------------------------------------------------------------------------

SURROGATE = chr(0xD800)
EDGE = {
    "another path": (post(path="/api/breaks"), 404, "not_found"),
    "a trailing slash": (post(path="/api/break/"), 404, "not_found"),
    "GET": (post(method="GET"), 405, "method"),
    "HEAD": (post(method="HEAD"), 405, "method"),
    "PUT": (post(method="PUT"), 405, "method"),
    "no content type": (post(headers={"content-type": None}), 400, "invalid"),
    "text/plain": (post(headers={"content-type": "text/plain"}), 400, "invalid"),
    "no body": (post(None), 400, "invalid"),
    "an extra key": (post('{"mode": "bad_deploy", "x": 1}'), 400, "invalid"),
    "a repeated key": (post('{"mode": "bad_deploy", "mode": "bad_deploy"}'), 400, "invalid"),
    "another case": (post('{"mode": "BAD_DEPLOY"}'), 400, "invalid"),
    "a list": (post('{"mode": ["bad_deploy"]}'), 400, "invalid"),
    "a bare list": (post('["bad_deploy"]'), 400, "invalid"),
    "a form": (post("mode=bad_deploy"), 400, "invalid"),
    "a lone surrogate": (post('{"mode": "' + SURROGATE + '"}'), 400, "invalid"),
    "65 bytes": (post(BODY + " " * (65 - len(BODY))), 413, "too_large"),
    "65 bytes, base64": (post(base64.b64encode((BODY + " " * (65 - len(BODY))).encode()).decode(), b64=True), 413, "too_large"),
    "long base64": (post("QUFB" * 1000, b64=True), 413, "too_large"),
    "bad base64": (post("!!!!", b64=True), 400, "invalid"),
}


@pytest.mark.parametrize(("event", "status", "error"), list(EDGE.values()), ids=list(EDGE))
def test_the_edge_refuses_before_any_break_and_repeats_nothing(event: dict[str, Any], status: int, error: str, capsys: pytest.CaptureFixture[str]) -> None:
    breaker = Recorder()
    reply = serve(event, lambda: breaker)  # type: ignore[arg-type,return-value]

    assert (reply["statusCode"], json.loads(reply["body"])) == (status, {"error": error})
    assert reply["headers"]["cache-control"] == "no-store"
    assert breaker.calls == []
    [line] = lines(capsys)
    assert line["reason"] == error and line["mode"] in (None, "invalid")


@pytest.mark.parametrize(
    "event",
    [
        post(),
        post(headers={"content-type": "Application/JSON; charset=utf-8"}),
        post('{"mode":"bad_deploy"}'),
        post(base64.b64encode(BODY.encode()).decode(), b64=True),
        post(BODY + " " * (64 - len(BODY))),  # exactly 64 bytes
    ],
    ids=["plain", "with a charset", "compact", "base64", "64 bytes"],
)
def test_a_break_in_any_valid_form_reaches_the_breaker_with_its_mode_and_address(event: dict[str, Any]) -> None:
    breaker = Recorder()
    reply = serve(event, lambda: breaker)  # type: ignore[arg-type,return-value]

    assert reply["statusCode"] == 200 and breaker.calls == [("bad_deploy", ALICE)]
    assert json.loads(reply["body"]) == STARTED.answer.model_dump()


def contract_statuses() -> dict[str, int]:
    union = CONTRACT[CONTRACT.index("export type BreakReason") : CONTRACT.index("export interface BreakAnswer")]
    return {m[1]: int(m[2]) for m in re.finditer(r'"(\w+)";? //\s+(\d{3})', union)}


def test_each_reasons_status_is_the_contracts() -> None:
    assert STATUS == contract_statuses()
    assert set(STATUS) == set(get_args(BreakReason))


@pytest.mark.parametrize("reason", [r for r in get_args(BreakReason) if r != "started"])
def test_each_refusal_answers_its_status_and_body(reason: str, capsys: pytest.CaptureFixture[str]) -> None:
    refusal = Outcome(answer(reason, datetime(2026, 12, 2, tzinfo=UTC)), notes=["claim_refused"])  # type: ignore[arg-type]
    reply = serve(post(), lambda: Recorder(refusal))  # type: ignore[arg-type,return-value]

    assert reply["statusCode"] == STATUS[reason]  # type: ignore[index]
    assert json.loads(reply["body"]) == {"ok": False, "reason": reason, "retry_at": "2026-12-02T00:00:00.000Z", "injected": None}
    [line] = lines(capsys)
    assert line == {"event": "break", "route": "break", "mode": "bad_deploy", "reason": reason, "status": STATUS[reason], "ms": line["ms"], "notes": ["claim_refused"]}  # type: ignore[index]


def test_a_started_break_logs_its_counts_and_nothing_else(capsys: pytest.CaptureFixture[str]) -> None:
    serve(post(), lambda: Recorder())  # type: ignore[arg-type,return-value]

    [line] = lines(capsys)
    assert line == {"event": "break", "route": "break", "mode": "bad_deploy", "reason": "started", "status": 200, "ms": line["ms"], "today": 4, "month": 31}


def test_a_failure_answers_unavailable_and_logs_its_type_only(capsys: pytest.CaptureFixture[str]) -> None:
    def fails() -> Any:
        raise RuntimeError("table sentinelops-demo in 203.0.113.7 said no")

    after_mode = serve(post(), fails)
    before_mode = serve({**post(), "requestContext": "not a map"}, fails)

    assert (after_mode["statusCode"], json.loads(after_mode["body"])) == (503, answer("unavailable").model_dump())
    assert (before_mode["statusCode"], json.loads(before_mode["body"])) == (503, {"error": "unavailable"})
    first, second = lines(capsys)
    assert (first["error"], first["mode"], first["reason"]) == ("RuntimeError", "bad_deploy", "unavailable")
    assert (second["error"], second["mode"]) == ("AttributeError", None)
    assert "said no" not in json.dumps([first, second]) and "203.0.113.7" not in json.dumps([first, second])


def test_the_function_makes_its_clients_once_and_invokes_the_controller_once_a_call(monkeypatch: pytest.MonkeyPatch) -> None:
    """_ready's controller: one attempt, the payload as sent, the function's own error raised."""
    import boto3

    made: list[tuple[str, Any]] = []
    sent: list[dict[str, Any]] = []

    class Payload:
        def __init__(self, body: bytes) -> None:
            self.body = body

        def read(self) -> bytes:
            return self.body

    class Lambda:
        error: str | None = None

        def invoke(self, **params: Any) -> dict[str, Any]:
            sent.append(params)
            reply: dict[str, Any] = {"Payload": Payload(b'{"ok": true}')}
            if self.error:
                reply["FunctionError"] = self.error
            return reply

    functions = Lambda()

    def client(name: str, config: Any = None) -> Any:
        made.append((name, config))
        return functions if name == "lambda" else FakeDynamoDB({})

    monkeypatch.setattr(boto3, "client", client)
    monkeypatch.setattr(break_handler, "_breaker", None)
    for name, value in {
        "INCIDENTS_TABLE": TABLES.incidents,
        "SENTINELOPS_TRACE_TABLE": TABLES.trace,
        "FLAGS_TABLE": TABLES.flags,
        "DEMO_TABLE": TABLES.demo,
        "CONTROLLER_FUNCTION": "sentinelops-fault-controller",
    }.items():
        monkeypatch.setenv(name, value)

    breaker = break_handler._ready()
    assert break_handler._ready() is breaker and [n for n, _ in made] == ["dynamodb", "lambda"]
    assert made[1][1].retries == {"total_max_attempts": 1}
    assert breaker._controller({"action": "break", "mode": "bad_deploy"}) == {"ok": True}
    assert sent == [
        {"FunctionName": "sentinelops-fault-controller", "InvocationType": "RequestResponse", "Payload": b'{"action": "break", "mode": "bad_deploy"}'}
    ]
    functions.error = "Unhandled"
    with pytest.raises(break_handler.ControllerFailed):
        breaker._controller({"action": "clear"})


# --- whose address: x-sentinelops-viewer only, which the edge sets ---------------------------------------

# Every other header a client can set to claim an address. CloudFront appends the
# viewer's own to a client's X-Forwarded-For (its docs), so the first entry is the
# client's choice; what it does with a client's CloudFront-Viewer-Address its docs
# don't say. The edge replaces any x-sentinelops-viewer a client sends (web/edge/).
SPOOFS = ("x-forwarded-for", "forwarded", "x-real-ip", "true-client-ip", "x-client-ip", "cf-connecting-ip", "x-cluster-client-ip")


def spoofed(address: str) -> dict[str, str]:
    forged = {name: (f"for={address}" if name == "forwarded" else f"{address}, 192.0.2.1") for name in SPOOFS}
    return {**forged, "cloudfront-viewer-address": f"{address}:443"}


def visitor_keys(w: World) -> set[str]:
    return {i["sk"]["S"] for i in w.db.items[TABLES.demo] if i["pk"] == {"S": "visitor"}}


def key_of(viewer: str) -> str:
    address = viewer_address(viewer)
    assert address is not None
    return f"{DAY}#{visitor_id(SALT, address)}"


def test_a_spoofed_forwarded_address_never_changes_who_the_visitor_is() -> None:
    w = World()
    alice_ip, bob_ip = ALICE, BOB

    # Alice, claiming to be Bob: counted as Alice.
    first = serve(post(headers=spoofed(bob_ip)), lambda: w.breaker)
    assert json.loads(first["body"])["reason"] == "started"
    assert visitor_keys(w) == {key_of(ALICE)}

    w.now = NOW + timedelta(minutes=10)  # the fault is over; Alice's cooldown isn't
    # Alice again, claiming a new address in every forwarding header: still Alice, still cooling down.
    again = serve(post(headers=spoofed("192.0.2.99")), lambda: w.breaker)
    assert json.loads(again["body"])["reason"] == "cooldown"
    # Bob, claiming to be Alice: counted as Bob, not refused by Alice's cooldown.
    bob = serve(post(headers={VIEWER_HEADER: BOB, **spoofed(alice_ip)}), lambda: w.breaker)
    assert json.loads(bob["body"])["reason"] == "started"
    assert visitor_keys(w) == {key_of(ALICE), key_of(BOB)}


class Watched(dict):  # type: ignore[type-arg]
    """Headers that note every name read from them, and any read of them all."""

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.read: list[str] = []

    def get(self, key: Any, default: Any = None) -> Any:
        self.read.append(key)
        return super().get(key, default)

    def __getitem__(self, key: Any) -> Any:
        self.read.append(key)
        return super().__getitem__(key)

    def __contains__(self, key: Any) -> bool:
        self.read.append(key)
        return super().__contains__(key)

    def __iter__(self) -> Any:
        self.read.append("(all)")
        return super().__iter__()

    def keys(self) -> Any:
        self.read.append("(all)")
        return super().keys()

    def items(self) -> Any:
        self.read.append("(all)")
        return super().items()

    def values(self) -> Any:
        self.read.append("(all)")
        return super().values()


def test_the_break_function_reads_two_headers_and_the_read_function_none() -> None:
    w = World()
    sent = Watched({"content-type": "application/json", VIEWER_HEADER: ALICE, **spoofed("198.51.100.20"), "user-agent": "x"})
    serve({**post(), "headers": sent}, lambda: w.breaker)
    assert sorted(set(sent.read)) == ["content-type", "x-sentinelops-viewer"]

    now = datetime(2026, 12, 1, 3, 0, tzinfo=UTC)
    docs = Documents(Store(FakeDynamoDB(recorded()), TABLES), Reader(FakeCloudWatch({})), Cleaner("000011112222"), lambda: now)
    for path in ("/api/live", "/api/incidents", "/api/incidents/checkout-api-20261126T183624Z", "/elsewhere"):
        seen = Watched(spoofed("198.51.100.20"))
        handler.serve({"rawPath": path, "headers": seen, "requestContext": {"http": {"method": "GET"}}}, lambda: docs)
        assert seen.read == []


# --- the log-line rule: the hostile corpus, through both handlers ------------------------------------

BREAK_FIELDS = {"event", "route", "mode", "reason", "status", "ms", "today", "month", "notes"}
BREAK_WORDS = {
    "event": {"break"},
    "route": {"break", "unknown"},
    "mode": {"bad_deploy", "db_pool_exhaustion", "downstream_timeout", "invalid", None},
    "reason": set(get_args(BreakReason)) | {"invalid", "not_found", "method", "too_large", "unavailable"},
}
READ_FIELDS = {"event", "route", "status", "ms"}
READ_WORDS = {"event": {"read"}, "route": {"live", "incidents", "incident", "unknown"}}
HEADERS = ("content-type", VIEWER_HEADER, "user-agent", "referer", "cookie", "x-forwarded-for", "origin", "host", "x-amz-content-sha256")


def with_text(text: str, base: dict[str, Any]) -> list[dict[str, Any]]:
    """The request with the text in each field it has: path, query, method, each header's value, a header's name, the body."""
    raw = text.encode("utf-8", "surrogatepass")
    events = [
        {**base, "rawPath": text},
        {**base, "rawPath": base["rawPath"] + "/" + text},
        {**base, "rawQueryString": text},
        {**base, "requestContext": {"http": {"method": text, "path": base["rawPath"]}}},
        {**base, "headers": {**base["headers"], text: "x"}},
        {**base, "body": text},
        {**base, "body": json.dumps({"mode": text})},
        {**base, "body": base64.b64encode(raw).decode(), "isBase64Encoded": True},
        {**base, "body": base64.b64encode(json.dumps({"mode": text}).encode()).decode(), "isBase64Encoded": True},
    ]
    events += [{**base, "headers": {**base["headers"], h: text}} for h in HEADERS]
    return events


def assert_clean(line: dict[str, Any], text: str, fields: set[str], words: dict[str, set[Any]]) -> None:
    assert set(line) <= fields, set(line) - fields  # no "error": nothing here should fail
    for name, allowed in words.items():
        assert line.get(name) in allowed, (name, line.get(name))
    assert set(line.get("notes", [])) <= NOTES
    assert all(isinstance(line[k], int) for k in ("status", "ms", "today", "month") if k in line)
    assert text not in json.dumps(line, ensure_ascii=False)


@pytest.mark.parametrize("text", CORPUS, ids=[f"h{i:02d}" for i in range(len(CORPUS))])
def test_no_hostile_text_reaches_the_break_functions_log_lines_or_answers(text: str, capsys: pytest.CaptureFixture[str]) -> None:
    w = World()  # the real limits and controller: one break starts, the rest are refused
    for event in with_text(text, post()):
        reply = serve(event, lambda: w.breaker)
        assert text not in reply["body"]
    found = lines(capsys)
    assert len(found) == len(with_text(text, post()))
    for line in found:
        assert_clean(line, text, BREAK_FIELDS, BREAK_WORDS)
    stored = json.dumps({t: items for t, items in w.db.items.items()}, default=lambda b: b.hex(), ensure_ascii=False)
    assert text not in stored


@pytest.mark.parametrize("text", CORPUS, ids=[f"h{i:02d}" for i in range(len(CORPUS))])
def test_no_hostile_text_reaches_the_read_functions_log_lines_or_answers(text: str, capsys: pytest.CaptureFixture[str]) -> None:
    now = datetime(2026, 12, 1, 3, 0, tzinfo=UTC)
    docs = Documents(Store(FakeDynamoDB(recorded()), TABLES), Reader(FakeCloudWatch({})), Cleaner("000011112222"), lambda: now)
    for path in ("/api/live", "/api/incidents", "/api/incidents/checkout-api-20261126T183624Z"):
        base = {"rawPath": path, "rawQueryString": "", "headers": {}, "body": None, "requestContext": {"http": {"method": "GET", "path": path}}}
        plain = handler.serve(base, lambda: docs)
        for event in with_text(text, base):
            reply = handler.serve(event, lambda: docs)
            if reply["statusCode"] == 200:
                assert reply["body"] == plain["body"]  # the same document: nothing sent changed it
            else:
                assert text not in reply["body"]
    for line in lines(capsys):
        assert_clean(line, text, READ_FIELDS, READ_WORDS)
