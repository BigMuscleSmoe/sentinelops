"""The one-line summary and the PR card, case by case: the approved mockup's lines, and every flow state."""

import json
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from fakes import TABLES, recorded
from sentinelops_core import trace as fmt
from sentinelops_core.models import Hypothesis, StopReason
from sentinelops_demo import incidents as inc
from sentinelops_demo import summary
from sentinelops_demo.contract import AlarmMark
from sentinelops_demo.store import plain_item
from sentinelops_demo.texts import Cleaner
from test_documents import MOCK, RECORDED_RUN

NOW = datetime(2026, 11, 26, 19, 0, tzinfo=UTC)
CLEAN = Cleaner("000011112222")
ITEM = plain_item(next(i for i in recorded()[TABLES.incidents] if i["sk"]["S"] == f"incident#{RECORDED_RUN}"))
ANSWER = json.loads(ITEM["hypothesis"])
ERRORS = AlarmMark(alarm="errors", label="Errors over 5%", at="2026-11-26T18:36:24.319Z", ok_at=None)
POOL = AlarmMark(alarm="pool_wait", label="Pool wait p99 over 100 ms", at="2026-11-26T18:36:24.319Z", ok_at=None)
LATENCY = AlarmMark(alarm="latency", label="Latency p99 over 1.5 s", at="2026-11-26T18:36:31.000Z", ok_at=None)


def hypothesis(**changes: Any) -> Hypothesis:
    return Hypothesis.model_validate({**ANSWER, **changes})


def line(marks: list[AlarmMark], status: str, h: Hypothesis | None, remediation: dict[str, Any] | None = None) -> str:
    item = {**ITEM, "remediation": remediation} if remediation else {k: v for k, v in ITEM.items() if k != "remediation"}
    pr = inc.pr(RECORDED_RUN, item, h, status, list, CLEAN, NOW)  # type: ignore[arg-type]
    return summary.line(marks, status, h, 61.2, pr)  # type: ignore[arg-type]


VARIANTS = {v["case"]: v["summary"] for v in MOCK["variants"]}


def test_the_mockups_lines_are_what_the_code_writes() -> None:
    assert line([ERRORS], "investigating", None) == VARIANTS["still investigating"]
    assert line([ERRORS], "refused", None) == VARIANTS["not investigated"]
    assert line([ERRORS], "halted", hypothesis(halted_by=StopReason.STEP_LIMIT, confidence=0.0)) == VARIANTS["halted"]
    assert (
        line([POOL, LATENCY], "answered", hypothesis(runbook_cited="db-pool-exhaustion.md", confidence=0.9, remediation=None))
        == VARIANTS["pool exhaustion: no code fix"]
    )
    assert (
        line(
            [LATENCY],
            "answered",
            hypothesis(runbook_cited="downstream-timeout.md", confidence=0.85, fault_location="upstream", remediation=None),
        )
        == VARIANTS["slow downstream: upstream"]
    )
    assert line([ERRORS], "answered", hypothesis(), {"status": "ready", "pr": "commented", "pr_number": 2}) == VARIANTS["a repeat bad deploy"]
    assert (
        line([ERRORS], "answered", hypothesis(confidence=0.9), {"status": "checks_failed", "pr": "opened", "pr_number": 3, "checks": "failure"})
        == VARIANTS["CI failed"]
    )


def test_the_recorded_runs_checkpoints_end_as_the_mockup_says_with_the_runs_own_seconds() -> None:
    final = MOCK["checkpoints"][-1]["summary"]
    built = summary.line([ERRORS], "answered", hypothesis(), 54.3, inc.pr(RECORDED_RUN, ITEM, hypothesis(), "answered", list, CLEAN, NOW))

    assert built == final


@pytest.mark.parametrize(
    ("changes", "words"),
    [
        ({"halted_by": StopReason.COST_LIMIT}, "halted at the cost limit"),
        ({"halted_by": StopReason.TOKEN_LIMIT}, "halted at the token limit"),
        ({"halted_by": StopReason.WALL_CLOCK}, "halted at the time limit"),
        ({"halted_by": StopReason.RESEND_LIMIT}, "halted at the resend limit"),
    ],
)
def test_a_halt_names_its_limit(changes: dict[str, Any], words: str) -> None:
    assert line([ERRORS], "halted", hypothesis(**changes)).endswith(f"; {words}")


@pytest.mark.parametrize(
    ("changes", "words"),
    [
        ({"confidence": 0.5}, "no PR: confidence under 0.7"),
        ({"remediation": {**ANSWER["remediation"], "diff": None}}, "no PR: the patch failed the run's check"),
        ({"running_version": "1.42.0"}, "no PR: the patch is for a release that wasn't running"),
        # An unknown file isn't named: only the runbooks' own names reach the line.
        ({"runbook_cited": "made-up.md", "confidence": 0.5}, "this service, confidence 0.50; no PR: confidence under 0.7"),
    ],
)
def test_no_pr_names_the_first_blocker(changes: dict[str, Any], words: str) -> None:
    assert line([ERRORS], "answered", hypothesis(**changes)).endswith(words)


def test_a_failed_run_says_so() -> None:
    assert line([ERRORS], "failed", None) == "Errors over 5% since 18:36:24 UTC; the investigation failed"


# --- the flow's state, from its record or, while it runs, its trace --------------------------


def events(*kinds: fmt.EventModel) -> Any:
    return lambda: list(kinds)


HANDED = fmt.HandedOff()
OPENED = fmt.PrOpened(number=3)
PENDING = fmt.PrChecks(check=inc.CHECK, state="pending", poll=1)
PASSED = fmt.PrChecks(check=inc.CHECK, state="success", poll=2)
FAILED = fmt.PrChecks(check=inc.CHECK, state="failure", poll=2)
READY = fmt.PrReady(number=3)
SAME = fmt.PrSameFix(number=2, commented=False)


@pytest.mark.parametrize(
    ("trace", "state", "number", "conclusion"),
    [
        ((), "opening", None, None),
        ((HANDED,), "opening", None, None),
        ((HANDED, OPENED), "draft", 3, "pending"),
        ((HANDED, OPENED, PENDING), "checks_running", 3, "pending"),
        ((HANDED, OPENED, PENDING, PASSED), "checks_running", 3, "success"),
        ((HANDED, OPENED, PENDING, PASSED, READY), "ready", 3, "success"),
        ((HANDED, OPENED, PENDING, FAILED), "checks_failed", 3, "failure"),
        ((HANDED, SAME, PENDING), "same_fix_open", 2, "pending"),
        ((HANDED, SAME, PASSED, fmt.PrReady(number=2)), "same_fix_open", 2, "success"),
        ((HANDED, fmt.PrRejected(check="scan")), "rejected", None, None),
        ((HANDED, fmt.FlowFailed(error="load: no such incident")), "failed", None, None),
        ((HANDED, OPENED, fmt.FlowFailed(error="HTTP 502")), "failed", 3, "pending"),
    ],
)
def test_while_the_flow_runs_its_trace_gives_the_state(trace: tuple, state: str, number: int | None, conclusion: str | None) -> None:
    item = {k: v for k, v in ITEM.items() if k != "remediation"}
    view = inc.flow_view(item, events(*trace), NOW)

    assert (view.state, view.number, view.conclusion, view.finished_at) == (state, number, conclusion, None)


def test_a_flow_that_recorded_nothing_past_its_execution_timeout_has_failed() -> None:
    item = {k: v for k, v in ITEM.items() if k != "remediation"}
    handed = datetime.fromisoformat(item["handoff_at"])

    assert inc.flow_view(item, events(HANDED, OPENED, PENDING), handed + inc.FLOW_MAX).state == "checks_running"
    assert inc.flow_view(item, events(HANDED, OPENED, PENDING), handed + inc.FLOW_MAX + timedelta(seconds=1)).state == "failed"
    assert inc.flow_view({**item, "handoff": "handoff_failed"}, events(), NOW).state == "failed"


@pytest.mark.parametrize(
    ("recorded_map", "state", "number", "conclusion"),
    [
        ({"status": "ready", "pr": "opened", "pr_number": 2, "checks": "success"}, "ready", 2, "success"),
        ({"status": "ready", "pr": "commented", "pr_number": 2, "checks": "success", "commented": True}, "same_fix_open", 2, "success"),
        ({"status": "checks_failed", "pr": "opened", "pr_number": 3, "checks": "failure"}, "checks_failed", 3, "failure"),
        ({"status": "checks_timeout", "pr": "opened", "pr_number": 3, "checks": "pending"}, "checks_failed", 3, "pending"),
        ({"status": "rejected", "rejected_check": "scan"}, "rejected", None, None),
        ({"status": "failed", "error": "HTTP 502"}, "failed", None, None),
        ({"status": "no_pr"}, "none", None, None),
    ],
)
def test_once_recorded_the_flows_result_gives_the_state(recorded_map: dict[str, Any], state: str, number: int | None, conclusion: str | None) -> None:
    item = {**ITEM, "remediation": {**recorded_map, "finished_at": "2026-11-26T18:38:31Z"}}
    view = inc.flow_view(item, events(fmt.FlowFailed(error="never read")), NOW)

    assert (view.state, view.number, view.conclusion, view.finished_at) == (state, number, conclusion, "2026-11-26T18:38:31.000Z")


OPEN_TITLE = "Fix checkout/pricing.py on release 1.43.0 (incident checkout-api-20261124T010000Z)"


def test_a_same_fixs_card_shows_the_title_the_flow_recorded_running_or_finished() -> None:
    h = hypothesis()
    running = {k: v for k, v in ITEM.items() if k != "remediation"}
    finished = {**ITEM, "remediation": {"status": "ready", "pr": "commented", "pr_number": 2, "checks": "success", "commented": True, "finished_at": "2026-11-26T18:38:31Z"}}
    titled = events(HANDED, fmt.PrSameFix(number=2, commented=True, title=OPEN_TITLE), PENDING)
    untitled = events(HANDED, SAME, PENDING)  # an event written before the flow recorded titles

    for item in (running, finished):
        card = inc.pr(RECORDED_RUN, item, h, "answered", titled, CLEAN, NOW)
        assert card is not None and (card.state, card.number, card.title) == ("same_fix_open", 2, OPEN_TITLE)
        bare = inc.pr(RECORDED_RUN, item, h, "answered", untitled, CLEAN, NOW)
        assert bare is not None and (bare.state, bare.title) == ("same_fix_open", None)


def test_a_gap_shows_its_source_as_gap_and_every_other_item_its_own() -> None:
    gap = {"kind": "gap", "start": "18:35:40", "end": "18:36:20", "seconds": 40.0, "note": "No log line between the deploy and the first 500."}
    shown = inc.answer(hypothesis(evidence=[*ANSWER["evidence"], gap]), CLEAN)

    assert [e.source for e in shown.evidence][-2:] == [ANSWER["evidence"][-1]["source"], "(gap)"]
    assert shown.evidence[-1].id == f"e{len(ANSWER['evidence']) + 1}"


def test_the_pr_card_shows_a_patch_only_once_a_pr_exists() -> None:
    h = hypothesis()
    item = {k: v for k, v in ITEM.items() if k != "remediation"}
    opening = inc.pr(RECORDED_RUN, item, h, "answered", events(HANDED), CLEAN, NOW)
    rejected = inc.pr(RECORDED_RUN, {**item, "remediation": {"status": "rejected", "rejected_check": "scan", "finished_at": "2026-11-26T18:38:31Z"}}, h, "answered", list, CLEAN, NOW)
    draft = inc.pr(RECORDED_RUN, item, h, "answered", events(HANDED, OPENED), CLEAN, NOW)

    assert opening is not None and (opening.state, opening.number, opening.diff, opening.file) == ("opening", None, None, None)
    assert rejected is not None and (rejected.state, rejected.diff, rejected.as_of) == ("rejected", None, "2026-11-26T18:38:31.000Z")
    assert draft is not None and (draft.state, draft.number, draft.url, draft.as_of) == (
        "draft",
        3,
        "https://github.com/BigMuscleSmoe/sentinelops/pull/3",
        None,
    )
    assert draft.title == f"Fix checkout/pricing.py on release 1.43.0 (incident {RECORDED_RUN})"
    assert (draft.additions, draft.deletions) == (2, 0)
    # No answer yet, or one still running: no card.
    assert inc.pr(RECORDED_RUN, item, None, "investigating", list, CLEAN, NOW) is None
    assert inc.pr(RECORDED_RUN, item, h, "failed", list, CLEAN, NOW) is None


# --- status and closing -----------------------------------------------------------------------


@pytest.mark.parametrize(
    ("stored", "closed", "expected"),
    [
        ("opened", False, "investigating"),
        ("opened", True, "refused"),
        ("investigating", False, "investigating"),
        ("failed", False, "failed"),
        ("error", False, "failed"),
        ("invalid", False, "failed"),
        ("refused", False, "refused"),
        ("busy", True, "refused"),
        ("capped", True, "refused"),
    ],
)
def test_the_triggers_statuses_as_the_page_names_them(stored: str, closed: bool, expected: str) -> None:
    item = {"status": stored, "invoked_at": "2026-11-26T18:58:00.000Z"}
    assert inc.status(item, None, closed, NOW) == expected


def test_a_run_still_investigating_past_its_lock_has_failed_and_a_halt_is_its_own_status() -> None:
    item = {"status": "investigating", "invoked_at": "2026-11-26T18:52:50.000Z"}  # the lock's 430 s before NOW
    assert inc.status(item, None, False, NOW) == "investigating"
    assert inc.status(item, None, False, NOW + timedelta(milliseconds=1)) == "failed"
    assert inc.status({"status": "done"}, hypothesis(halted_by=StopReason.STEP_LIMIT), False, NOW) == "halted"
    assert inc.status({"status": "done"}, None, False, NOW) == "failed"


def test_closing_is_ten_quiet_minutes_or_sixty_from_opening() -> None:
    opened = datetime(2026, 11, 26, 18, 0, tzinfo=UTC)
    assert inc.closing(opened, None) == opened + timedelta(minutes=60)
    assert inc.closing(opened, opened + timedelta(minutes=5)) == opened + timedelta(minutes=15)
    assert inc.closing(opened, opened + timedelta(minutes=55)) == opened + timedelta(minutes=60)


def test_alarm_marks_follow_each_alarm_and_flapping_resets_quiet() -> None:
    item = {"incident": "i", "opened_at": "2026-11-26T18:00:00.000Z", "opened_by": "sentinelops-checkout-pool-wait"}

    def change(alarm: str, state: str, at: str, incident: str | None = "i") -> dict[str, Any]:
        return {"alarm": f"sentinelops-checkout-{alarm}", "state": state, "at": f"2026-11-26T18:{at}.000Z", "incident": incident}

    marks, quiet = inc.alarm_marks(
        [
            change("pool-wait", "ALARM", "00:00"),
            change("latency", "ALARM", "00:07"),
            change("pool-wait", "OK", "03:00"),
            change("latency", "OK", "04:00"),
            change("latency", "ALARM", "04:30"),  # flapping: no longer quiet
            change("errors", "ALARM", "05:00", incident="another"),  # another incident's
            change("latency", "OK", "06:00"),
        ],
        item,
    )

    assert [(m.alarm, m.at[11:19], None if m.ok_at is None else m.ok_at[11:19]) for m in marks] == [
        ("pool_wait", "18:00:00", "18:03:00"),
        ("latency", "18:00:07", "18:06:00"),
    ]
    assert quiet == datetime(2026, 11, 26, 18, 6, tzinfo=UTC)


def test_an_incident_whose_changes_are_missing_still_names_its_opening_alarm() -> None:
    item = {"incident": "i", "opened_at": "2026-11-26T18:00:00.000Z", "opened_by": "sentinelops-checkout-errors"}
    marks, quiet = inc.alarm_marks([], item)

    assert [(m.alarm, m.label, m.at, m.ok_at) for m in marks] == [("errors", "Errors over 5%", "2026-11-26T18:00:00.000Z", None)]
    assert quiet is None
