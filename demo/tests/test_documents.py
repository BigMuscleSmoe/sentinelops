"""The read function's documents from the recorded items (record_items.py): the 2026-11-26 run, the 2026-11-30 break."""

import copy
import json
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from fakes import TABLES, FakeCloudWatch, FakeDynamoDB, n, recorded, s
from sentinelops_demo import incidents as inc
from sentinelops_demo.documents import DAILY_LIMIT, MONTHLY_LIMIT, RECORDED_RUN, Documents
from sentinelops_demo.metrics import Reader
from sentinelops_demo.store import Store, plain_item
from sentinelops_demo.texts import Cleaner

MOCK = json.loads((Path(__file__).resolve().parent / "fixtures" / "mockup-20261126.json").read_text(encoding="utf-8"))  # the approved mockup's data (Phase 5, evening 1)
BREAK_1130 = "checkout-api-20261201T014954Z"  # 2026-11-30 local; its alarm fired at 01:49:54Z
NO_TRACE = "checkout-api-20261114T222905Z"
ACCOUNT = "000011112222"


def at(text: str) -> datetime:
    return datetime.fromisoformat(text.replace("Z", "+00:00"))


def documents(db: FakeDynamoDB, now: datetime, cw: FakeCloudWatch | None = None) -> Documents:
    return Documents(Store(db, TABLES), Reader(cw or FakeCloudWatch({})), Cleaner(ACCOUNT), lambda: now)


def incident_item(db: FakeDynamoDB, incident_id: str) -> dict[str, Any]:
    return next(i for i in db.items[TABLES.incidents] if i["sk"]["S"] == f"incident#{incident_id}")


def break_item(mode: str, started: str, ends: str) -> dict[str, Any]:
    return {"pk": s("break"), "sk": s(started), "mode": s(mode), "at": s(started), "fault_ends_at": s(ends)}


AFTER = at("2026-12-01T03:00:00Z")


# --- the timeline -------------------------------------------------------------------------


def test_the_timeline_lists_the_traced_incidents_newest_first_each_with_its_line() -> None:
    listed = documents(FakeDynamoDB(recorded()), AFTER).incidents().incidents

    assert [(i.id, i.status, i.pr_state, i.closed_at) for i in listed] == [
        (BREAK_1130, "answered", "same_fix_open", "2026-12-01T02:06:14.321Z"),
        (RECORDED_RUN, "answered", "ready", "2026-11-26T18:52:44.326Z"),
    ]
    assert [i.summary for i in listed] == [
        "Errors over 5% since 01:49:54 UTC; diagnosed in 51 s: this service, bad-deploy.md, confidence 0.93; "
        "the same fix is already open (PR #2)",
        "Errors over 5% since 18:36:24 UTC; diagnosed in 49 s: this service, bad-deploy.md, confidence 0.95; "
        "fix PR #2 ready for review",
    ]
    assert [(m.alarm, m.label, m.at, m.ok_at) for m in listed[1].alarms] == [
        ("errors", "Errors over 5%", "2026-11-26T18:36:24.319Z", "2026-11-26T18:42:44.326Z")
    ]
    assert listed[1].run.model_dump() == {  # type: ignore[union-attr]
        "seconds": 48.9,
        "tool_calls": 7,
        "model_calls": 4,
        "input_tokens": 78289,
        "cost_usd": 0.010148,
    }


def test_the_recorded_run_reads_back_as_the_approved_mockup_shows_it() -> None:
    db = FakeDynamoDB(recorded())
    db.put(TABLES.demo, break_item("bad_deploy", MOCK["break"]["at"], MOCK["break"]["fault_ends_at"]))
    detail, settled = documents(db, AFTER).incident(RECORDED_RUN)  # type: ignore[misc]
    shown = detail.model_dump()
    mock = MOCK["incident"]

    assert settled
    # The answer: every text capped and scanned as the mockup's fixture was.
    assert shown["answer"] == mock["answer"]
    # The PR card. as_of is the flow's record, which keeps whole seconds; the mockup took its last event's.
    assert {k: v for k, v in shown["pr"].items() if k != "as_of"} == {k: v for k, v in mock["pr"].items() if k != "as_of"}
    assert shown["pr"]["as_of"] == "2026-11-26T18:38:31.000Z"
    assert shown["injected"] == mock["injected"]
    assert [e["kind"] for e in shown["trace"]] == [e["kind"] for e in mock["trace"]]
    assert [e["seq"] for e in shown["trace"]] == list(range(1, 33))
    assert [e["at"] for e in shown["trace"]] == sorted(e["at"] for e in shown["trace"])
    # The mockup's run seconds and summary were the trigger's invoke (54.3 s, cold start included);
    # the stored run's own is 48.9 s, which the live trace's span matches on a live run.
    assert (shown["run"]["seconds"], mock["run"]["seconds"]) == (48.9, 54.3)


def test_the_live_break_reads_back_as_the_same_fix_with_its_comment() -> None:
    detail, settled = documents(FakeDynamoDB(recorded()), AFTER).incident(BREAK_1130)  # type: ignore[misc]

    assert settled
    assert detail.pr.state == "same_fix_open" and detail.pr.number == 2  # type: ignore[union-attr]
    # Its event was written before the flow recorded the open PR's title, so the card has none.
    assert detail.pr.title is None  # type: ignore[union-attr]
    same_fix = [e for e in detail.trace if e["kind"] == "pr_same_fix"]
    assert same_fix == [{"seq": same_fix[0]["seq"], "at": same_fix[0]["at"], "kind": "pr_same_fix", "number": 2, "commented": True, "title": None}]


def test_an_answer_the_gate_refuses_has_no_pr_and_says_why() -> None:
    db = FakeDynamoDB(recorded())
    when = at("2026-11-14T23:00:00Z")
    docs = documents(db, when)
    summary = docs._summary(plain_item(incident_item(db, NO_TRACE)), when, None, [])  # noqa: SLF001

    assert docs.incident(NO_TRACE) is None  # no trace: neither listed nor served
    assert summary.pr_state == "none"
    # A 2026-11-14 answer: before runbook search and patches, so no runbook and no patch.
    assert summary.summary == "Errors over 5% since 22:29:05 UTC; diagnosed in 32 s: this service, confidence 0.93; no PR: no code fix proposed"
    pr = inc.pr(NO_TRACE, plain_item(incident_item(db, NO_TRACE)), inc.hypothesis(plain_item(incident_item(db, NO_TRACE))), "answered", list, docs._clean, when)  # noqa: SLF001
    assert pr is not None and (pr.state, pr.blockers, pr.number, pr.diff) == ("none", ["no_patch"], None, None)


def test_an_incident_without_a_trace_is_neither_listed_nor_served() -> None:
    db = FakeDynamoDB(recorded())
    refused = copy.deepcopy(incident_item(db, NO_TRACE))
    refused |= {
        "sk": s("incident#checkout-api-20261128T100000Z"),
        "incident": s("checkout-api-20261128T100000Z"),
        "opened_at": s("2026-11-28T10:00:00.000Z"),
        "status": s("busy"),
    }
    del refused["hypothesis"]
    db.put(TABLES.incidents, refused)
    docs = documents(db, AFTER)

    assert [i.id for i in docs.incidents().incidents] == [BREAK_1130, RECORDED_RUN]
    assert docs.incident("checkout-api-20261128T100000Z") is None
    assert docs.incident("checkout-api-20990101T000000Z") is None


def test_an_expired_trace_drops_its_incident_and_the_recorded_run_stays() -> None:
    later = at("2026-12-09T00:00:00Z")  # 12-01's trace expires on 12-08; DynamoDB may not have deleted it yet
    docs = documents(FakeDynamoDB(recorded()), later)

    assert [i.id for i in docs.incidents().incidents] == [RECORDED_RUN]
    assert docs.incident(BREAK_1130) is None
    assert docs.incident(RECORDED_RUN) is not None


def test_the_list_stops_at_twenty_and_reads_no_further_than_it_needs() -> None:
    db = FakeDynamoDB(recorded())
    template = incident_item(db, BREAK_1130)
    trace = [t for t in db.items[TABLES.trace] if t["pk"]["S"] == BREAK_1130]
    for minute in range(30):
        opened = AFTER - timedelta(hours=1, minutes=minute * 70)
        incident_id = f"checkout-api-{opened:%Y%m%dT%H%M%S}Z"
        db.put(TABLES.incidents, template | {"sk": s(f"incident#{incident_id}"), "incident": s(incident_id), "opened_at": s(f"{opened:%Y-%m-%dT%H:%M:%S}.000Z")})
        for t in trace:
            db.put(TABLES.trace, t | {"pk": s(incident_id)})
    listed = documents(db, AFTER).incidents().incidents

    assert len(listed) == 20
    assert [i.opened_at for i in listed] == sorted((i.opened_at for i in listed), reverse=True)
    pages = [c for c in db.calls if c == ("Query", TABLES.incidents)]
    # One page of 25 incidents found 20 with a trace, then one alarm-changes query each.
    assert len(pages) == 1 + 20


# --- the live view over the 2026-11-30 break --------------------------------------------------


def as_of(t: datetime) -> FakeDynamoDB:
    """The tables as they stood at t during the 2026-11-30 break, from the recorded items.

    The incident's answer lands at its trace's answered event (the trigger's
    finished_at, which isn't recorded, is 0.3 s later), its handoff at
    handoff_at, the flow's result at its finished_at; triage's state is rebuilt
    from the changes. The fault is a synthesized break 34 s before the alarm.
    """
    db = FakeDynamoDB(recorded())
    trace = [i for i in db.items[TABLES.trace] if at(i["at"]["S"]) <= t]
    db.items[TABLES.trace] = trace
    answered = next(at(i["at"]["S"]) for i in recorded()[TABLES.trace] if i["pk"]["S"] == BREAK_1130 and i["kind"]["S"] == "answered")
    kept = []
    for item in db.items[TABLES.incidents]:
        sk = item["sk"]["S"]
        if sk == "state" or (sk.startswith("change#") and at(item["at"]["S"]) > t):
            continue
        if sk.startswith("incident#") and at(item["opened_at"]["S"]) > t:
            continue
        if sk == f"incident#{BREAK_1130}":
            item = copy.deepcopy(item)
            if t < at(item["invoked_at"]["S"]):
                item = {k: item[k] for k in ("pk", "sk", "incident", "opened_at", "opened_by")} | {"status": s("opened")}
            elif t < answered:
                item = {k: item[k] for k in ("pk", "sk", "incident", "opened_at", "opened_by", "invoked_at")} | {"status": s("investigating")}
            else:
                if t < at(item["handoff_at"]["S"]):
                    del item["handoff"], item["handoff_at"]
                if t < at(item["remediation"]["M"]["finished_at"]["S"]):
                    del item["remediation"]
        kept.append(item)
    db.items[TABLES.incidents] = kept
    ok = at("2026-12-01T01:56:14.321Z")
    opened = at("2026-12-01T01:49:54.322Z")
    if t >= opened:
        state = {
            "alarms": {"sentinelops-checkout-errors": {"state": "OK" if t >= ok else "ALARM", "at": "2026-12-01T01:56:14.321Z" if t >= ok else "2026-12-01T01:49:54.322Z"}},
            "incident": {"id": BREAK_1130, "opened_at": "2026-12-01T01:49:54.322Z", "opened_by": "sentinelops-checkout-errors", "alarmed": ["sentinelops-checkout-errors"]},
            "quiet_since": "2026-12-01T01:56:14.321Z" if t >= ok else None,
        }
        db.put(TABLES.incidents, {"pk": s("checkout-api"), "sk": s("state"), "state": s(json.dumps(state)), "version": n(3)})
    started = opened - timedelta(seconds=34)
    if t >= started:
        db.put(TABLES.flags, {"flag": s("active"), "mode": s("bad_deploy"), "set_at": n(int(started.timestamp())), "expires_at": n(int(started.timestamp()) + 390), "overrides": {"M": {}}})
        db.put(TABLES.demo, break_item("bad_deploy", f"{started:%Y-%m-%dT%H:%M:%S}.000Z", f"{started + timedelta(seconds=390):%Y-%m-%dT%H:%M:%S}.000Z"))
        db.put(TABLES.demo, {"pk": s("count"), "sk": s("day#2026-12-01"), "n": n(1)})
        db.put(TABLES.demo, {"pk": s("count"), "sk": s("month#2026-12"), "n": n(1)})
    return db


def checkpoint(t: str) -> tuple[Any, bool]:
    return documents(as_of(at(t)), at(t), FakeCloudWatch({"error": {}})).live()


def flow_time(kind: str) -> datetime:
    return next(at(i["at"]["S"]) for i in recorded()[TABLES.trace] if i["pk"]["S"] == BREAK_1130 and i["kind"]["S"] == kind)


def test_before_the_alarm_the_fault_is_live_and_the_recorded_run_is_shown() -> None:
    live, is_live = checkpoint("2026-12-01T01:49:40Z")

    assert is_live
    assert (live.demo.phase, live.demo.blocked, live.demo.retry_at) == ("fault_active", "busy", None)
    assert live.demo.injected.model_dump() == {  # type: ignore[union-attr]
        "mode": "bad_deploy",
        "at": "2026-12-01T01:49:20.000Z",
        "fault_ends_at": "2026-12-01T01:55:50.000Z",
    }
    assert live.demo.today.model_dump() == {"used": 1, "limit": DAILY_LIMIT}
    assert live.incident.id == RECORDED_RUN  # type: ignore[union-attr]
    assert live.metrics is not None


def test_from_the_alarm_the_open_incident_is_shown_before_its_run_starts() -> None:
    live, _ = checkpoint("2026-12-01T01:49:55Z")

    assert live.demo.phase == "investigating"
    assert live.incident.id == BREAK_1130  # type: ignore[union-attr]
    assert (live.incident.status, live.incident.trace, live.incident.pr, live.incident.answer) == ("investigating", [], None, None)  # type: ignore[union-attr]
    assert live.incident.summary == "Errors over 5% since 01:49:54 UTC; investigating"  # type: ignore[union-attr]
    assert live.incident.injected.runbook_matches is None  # type: ignore[union-attr]


def test_during_the_run_its_trace_grows_and_after_it_the_pr_opens_then_the_same_fix_lands() -> None:
    during, _ = checkpoint("2026-12-01T01:50:30Z")
    answered, _ = checkpoint("2026-12-01T01:50:51.700Z")
    same_fix = flow_time("pr_same_fix")
    commented, _ = checkpoint(f"{same_fix + timedelta(milliseconds=1):%Y-%m-%dT%H:%M:%S.%f}"[:-3] + "Z")

    assert during.demo.phase == "investigating" and 0 < len(during.incident.trace) < 32  # type: ignore[union-attr]
    assert answered.demo.phase == "remediating"
    assert answered.incident.pr.state == "opening"  # type: ignore[union-attr]
    assert answered.incident.summary.endswith("; diagnosed in 51 s: this service, bad-deploy.md, confidence 0.93; fix PR opening")  # type: ignore[union-attr]
    assert answered.incident.injected.runbook_matches is True  # type: ignore[union-attr]
    assert commented.demo.phase == "settling"
    assert commented.incident.pr.state == "same_fix_open" and commented.incident.pr.number == 2  # type: ignore[union-attr]
    assert commented.incident.summary.endswith("; the same fix is already open (PR #2)")  # type: ignore[union-attr]


def test_once_quiet_the_button_reopens_when_the_incident_closes() -> None:
    quiet, is_live = checkpoint("2026-12-01T02:00:00Z")
    closed, was_live = checkpoint("2026-12-01T02:06:15Z")

    assert is_live and (quiet.demo.phase, quiet.demo.blocked) == ("settling", "busy")
    assert quiet.demo.retry_at == "2026-12-01T02:06:14.321Z"
    assert quiet.metrics is not None  # the incident is still open
    assert not was_live and (closed.demo.phase, closed.demo.blocked, closed.metrics) == ("ready", None, None)
    assert closed.incident.closed_at == "2026-12-01T02:06:14.321Z"  # type: ignore[union-attr]


def test_a_metrics_failure_leaves_the_live_view_without_its_chart() -> None:
    cw = FakeCloudWatch({})
    cw.fail = True
    live, is_live = documents(as_of(at("2026-12-01T01:49:40Z")), at("2026-12-01T01:49:40Z"), cw).live()

    assert is_live and live.demo.phase == "fault_active" and live.metrics is None


# --- the button's global limits -------------------------------------------------------------


@pytest.mark.parametrize(
    ("items", "blocked", "retry_at"),
    [
        ([{"pk": s("pause"), "sk": s("manual")}], "paused", None),
        ([{"pk": s("pause"), "sk": s("deploy"), "expires_at": n(int(AFTER.timestamp()) + 600)}], "paused", "2026-12-01T03:10:00.000Z"),
        # An expired deploy pause the TTL hasn't deleted yet: not paused.
        ([{"pk": s("pause"), "sk": s("deploy"), "expires_at": n(int(AFTER.timestamp()) - 1)}], None, None),
        ([{"pk": s("count"), "sk": s("day#2026-12-01"), "n": n(DAILY_LIMIT)}], "daily", "2026-12-02T00:00:00.000Z"),
        ([{"pk": s("count"), "sk": s("month#2026-12"), "n": n(MONTHLY_LIMIT)}], "monthly", "2027-01-01T00:00:00.000Z"),
        ([{"pk": s("count"), "sk": s("day#2026-11-30"), "n": n(DAILY_LIMIT)}], None, None),
    ],
)
def test_the_global_limits_block_the_button_and_say_when_it_reopens(items: list[dict[str, Any]], blocked: str | None, retry_at: str | None) -> None:
    db = FakeDynamoDB(recorded())
    for item in items:
        db.put(TABLES.demo, item)
    live, is_live = documents(db, AFTER).live()

    assert not is_live
    assert (live.demo.phase, live.demo.blocked, live.demo.retry_at) == ("paused" if blocked == "paused" else "ready", blocked, retry_at)


def test_a_held_lock_is_busy_and_a_lapsed_one_is_not() -> None:
    db = FakeDynamoDB(recorded())
    db.put(TABLES.incidents, {"pk": s("global"), "sk": s("lock"), "holder": s("x"), "acquired_at": n(0), "expires_at": n(int(AFTER.timestamp()) + 100)})
    assert documents(db, AFTER).live()[0].demo.blocked == "busy"
    db.put(TABLES.incidents, {"pk": s("global"), "sk": s("lock"), "holder": s("x"), "acquired_at": n(0), "expires_at": n(int(AFTER.timestamp()) - 1)})
    assert documents(db, AFTER).live()[0].demo.blocked is None


# --- the demo's break, joined by time ------------------------------------------------------


@pytest.mark.parametrize(
    ("mode", "started", "ends", "expected"),
    [
        ("bad_deploy", "2026-11-26T18:35:50.391Z", "2026-11-26T18:42:20.391Z", True),
        ("db_pool_exhaustion", "2026-11-26T18:35:50.391Z", "2026-11-26T18:42:20.391Z", False),  # not that fault's runbook
        # An alarm can fire up to a minute after its fault ends.
        ("bad_deploy", "2026-11-26T18:29:00.000Z", "2026-11-26T18:35:30.000Z", True),
        ("bad_deploy", "2026-11-26T18:28:00.000Z", "2026-11-26T18:34:30.000Z", None),
        ("bad_deploy", "2026-11-26T18:36:30.000Z", "2026-11-26T18:43:00.000Z", None),  # after the alarm
    ],
)
def test_a_break_is_joined_to_the_incident_its_fault_was_live_for(mode: str, started: str, ends: str, expected: bool | None) -> None:
    db = FakeDynamoDB(recorded())
    db.put(TABLES.demo, break_item(mode, started, ends))
    injected = documents(db, AFTER).incidents().incidents[1].injected

    if expected is None:
        assert injected is None
    else:
        assert injected is not None and (injected.mode, injected.runbook_matches) == (mode, expected)
