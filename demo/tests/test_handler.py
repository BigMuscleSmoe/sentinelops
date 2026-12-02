"""The read function's edge: its routes, its Cache-Control, and one typed log line a request holding nothing it was sent."""

import json
from datetime import UTC, datetime
from typing import Any

import pytest

from fakes import TABLES, FakeCloudWatch, FakeDynamoDB, recorded
from sentinelops_demo import handler
from sentinelops_demo.contract import SECURITY_HEADERS, IncidentDetail, Incidents, Live
from sentinelops_demo.documents import RECORDED_RUN, Documents
from sentinelops_demo.metrics import Reader
from sentinelops_demo.store import Store
from sentinelops_demo.texts import Cleaner

AFTER = datetime(2026, 12, 1, 3, 0, tzinfo=UTC)
HOSTILE = (
    "<script>alert(1)</script>",
    "../../etc/passwd",
    "checkout-api-20261126T183624Z\r\nX-Injected: 1",
    "%0d%0aSet-Cookie:%20a=b",
    "' OR 1=1 --",
    "{{7*7}}",
    "@everyone",
)


def event(path: str, method: str = "GET", query: str = "", headers: dict[str, str] | None = None) -> dict[str, Any]:
    return {
        "rawPath": path,
        "rawQueryString": query,
        "headers": headers or {},
        "requestContext": {"http": {"method": method, "path": path}},
    }


def docs(now: datetime = AFTER) -> Documents:
    return Documents(Store(FakeDynamoDB(recorded()), TABLES), Reader(FakeCloudWatch({})), Cleaner("000011112222"), lambda: now)


def serve(capsys: pytest.CaptureFixture[str], request: dict[str, Any], documents: Any = None) -> tuple[dict[str, Any], dict[str, Any]]:
    built = documents or docs()
    answer = handler.serve(request, lambda: built)
    [line] = capsys.readouterr().out.splitlines()
    return answer, json.loads(line)


def test_the_live_view_is_kept_15_s_when_nothing_is_live(capsys: pytest.CaptureFixture[str]) -> None:
    answer, line = serve(capsys, event("/api/live"))

    assert answer["statusCode"] == 200
    assert answer["headers"] == {"content-type": "application/json", "cache-control": "max-age=15", **SECURITY_HEADERS}
    Live.model_validate_json(answer["body"])
    assert line.keys() == {"event", "route", "status", "ms"} and (line["route"], line["status"]) == ("live", 200)


def test_the_live_view_is_kept_2_s_while_a_break_is_live(capsys: pytest.CaptureFixture[str]) -> None:
    class Live2:
        def live(self) -> tuple[Any, bool]:
            return docs().live()[0], True

    answer, _ = serve(capsys, event("/api/live"), Live2())
    assert answer["headers"]["cache-control"] == "max-age=2"


def test_the_timeline_is_kept_15_s_and_its_body_has_the_contracts_names(capsys: pytest.CaptureFixture[str]) -> None:
    answer, line = serve(capsys, event("/api/incidents"))
    body = json.loads(answer["body"])

    assert (answer["statusCode"], answer["headers"]["cache-control"], line["route"]) == (200, "max-age=15", "incidents")
    assert [i.id for i in Incidents.model_validate(body).incidents] == ["checkout-api-20261201T014954Z", RECORDED_RUN]


def test_a_settled_incident_is_kept_300_s_and_an_open_one_2_s(capsys: pytest.CaptureFixture[str]) -> None:
    settled, line = serve(capsys, event(f"/api/incidents/{RECORDED_RUN}"))
    still_open, _ = serve(capsys, event("/api/incidents/checkout-api-20261201T014954Z"), docs(datetime(2026, 12, 1, 2, 0, tzinfo=UTC)))

    assert (settled["statusCode"], settled["headers"]["cache-control"]) == (200, "max-age=300")
    assert line == {"event": "read", "route": "incident", "status": 200, "ms": line["ms"]}
    assert RECORDED_RUN not in json.dumps(line)
    IncidentDetail.model_validate_json(settled["body"])
    assert (still_open["statusCode"], still_open["headers"]["cache-control"]) == (200, "max-age=2")


@pytest.mark.parametrize(
    ("path", "method", "code", "error"),
    [
        ("/api/incidents/checkout-api-20990101T000000Z", "GET", 404, "not_found"),
        ("/api/incidents/checkout-api-20261114T222905Z", "GET", 404, "not_found"),  # no trace
        ("/api/incidents/not-an-id", "GET", 404, "not_found"),
        ("/api/incidents/", "GET", 404, "not_found"),
        ("/api/break", "GET", 404, "not_found"),  # the break function's, not this one's
        ("/", "GET", 404, "not_found"),
        ("/api/live", "POST", 405, "method"),
        ("/api/incidents", "DELETE", 405, "method"),
    ],
)
def test_other_paths_and_methods_are_refused_with_an_error_body(
    capsys: pytest.CaptureFixture[str], path: str, method: str, code: int, error: str
) -> None:
    answer, line = serve(capsys, event(path, method))

    assert (answer["statusCode"], json.loads(answer["body"]), answer["headers"]["cache-control"]) == (code, {"error": error}, "max-age=15")
    assert line["status"] == code and line.keys() == {"event", "route", "status", "ms"}


def test_head_reads_as_get(capsys: pytest.CaptureFixture[str]) -> None:
    answer, _ = serve(capsys, event("/api/incidents", "HEAD"))
    assert answer["statusCode"] == 200


@pytest.mark.parametrize("hostile", HOSTILE)
def test_nothing_a_request_carries_reaches_the_log_line_or_the_answer(capsys: pytest.CaptureFixture[str], hostile: str) -> None:
    requests = [
        event(f"/api/incidents/{hostile}"),
        event(f"/api/{hostile}"),
        event("/api/live", query=f"q={hostile}", headers={"user-agent": hostile, "referer": hostile, "cookie": hostile}),
        event("/api/live", method=hostile),
    ]
    for request in requests:
        answer = handler.serve(request, lambda: docs())
        out = capsys.readouterr().out
        assert hostile not in out
        assert hostile not in answer["body"]
        assert json.loads(out).keys() == {"event", "route", "status", "ms"}


def test_a_failure_is_unavailable_and_logs_only_its_type(capsys: pytest.CaptureFixture[str]) -> None:
    class Failing:
        def incidents(self) -> Any:
            raise ValueError("invalid literal for int() with base 10: '<script>alert(1)</script>'")

    answer, line = serve(capsys, event("/api/incidents"), Failing())

    assert (answer["statusCode"], json.loads(answer["body"]), answer["headers"]["cache-control"]) == (503, {"error": "unavailable"}, "no-store")
    assert line == {"event": "read", "route": "incidents", "status": 503, "ms": line["ms"], "error": "ValueError"}


def test_a_table_failure_is_unavailable(capsys: pytest.CaptureFixture[str]) -> None:
    db = FakeDynamoDB(recorded())
    db.fail = "Query"
    built = Documents(Store(db, TABLES), Reader(FakeCloudWatch({})), Cleaner("000011112222"), lambda: AFTER)
    answer, line = serve(capsys, event("/api/incidents"), built)

    assert answer["statusCode"] == 503 and line["error"] == "ClientError"
