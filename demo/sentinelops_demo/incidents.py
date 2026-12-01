"""An incident as the page reads it, from stored items only: its status, alarms, closing time, answer, and PR.

No GitHub call and no model call: the trigger's incident item (its answer and the
flow's remediation map), triage's alarm changes, and the trace. Whether a PR may
be opened, and why not, is Hypothesis.pr_blockers()'s alone (CLAUDE.md).
"""

from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import PurePosixPath
from typing import Any

from pydantic import ValidationError

from sentinelops_core import trace as fmt
from sentinelops_core.code import SERVICE_ROOT
from sentinelops_core.models import Hypothesis, PrBlocker
from sentinelops_core.releases import RELEASES

from . import alarms as al
from . import runbooks
from .contract import (
    AlarmMark,
    Answer,
    Check,
    Evidence,
    Inference,
    Pr,
    PrState,
    Runbook,
    RunStats,
    Status,
)
from .texts import Cleaner

# trigger/triage.py's: an incident closes after 10 quiet minutes, or 60 after it opened.
QUIET = timedelta(minutes=10)
MAX_OPEN = timedelta(minutes=60)
# trigger/store.py's LOCK_TTL_S: a run still "investigating" past its lock has died with its trigger.
LOCK_TTL = timedelta(seconds=430)
# remediation body.CHECK: the one job the flow waits on.
CHECK = "test (services/checkout-api)"
REPO_URL = "https://github.com/BigMuscleSmoe/sentinelops"
# infra/remediation.tf's execution_timeout, and a minute for its record: a flow
# handed off longer ago that recorded nothing has stopped (timed out, or dropped
# at concurrency 0 by the kill switch).
FLOW_MAX = timedelta(seconds=1800 + 60)
IN_FLIGHT: frozenset[PrState] = frozenset({"opening", "draft", "checks_running"})
FLOW_KINDS = frozenset(
    {"handed_off", "pr_opened", "pr_same_fix", "pr_checks", "pr_ready", "pr_rejected", "flow_failed"}
)
LIST_CHARS = 200  # an item of a list the model wrote (inferences' rests_on)
GAP_SOURCE = "(gap)"  # a gap spans two sources' times, so it cites no one source (the user's call, 2026-11-30)


def parse_time(text: str) -> datetime:
    return datetime.fromisoformat(text).astimezone(UTC)


def iso(at: datetime) -> str:
    return fmt.iso(at)


def closing(opened: datetime, quiet_since: datetime | None) -> datetime:
    """When triage closes an incident: 10 quiet minutes, or 60 after it opened, whichever comes first."""
    end = opened + MAX_OPEN
    return end if quiet_since is None else min(end, quiet_since + QUIET)


def alarm_marks(changes: Iterable[Mapping[str, Any]], item: Mapping[str, Any]) -> tuple[list[AlarmMark], datetime | None]:
    """Each alarm that fired in the incident, in firing order, and since when all of them were OK (None while one isn't).

    From the changes triage filed under the incident: each mark's at is the
    alarm's first ALARM, its ok_at the OK after its last ALARM. Only these alarms
    count toward quiet here; triage's own state, read for the latest incident,
    counts every alarm.
    """
    marks: dict[str, dict[str, Any]] = {}
    states: dict[str, str] = {}
    quiet: datetime | None = None
    for change in sorted(changes, key=lambda c: c["at"]):
        alarm = al.BY_NAME.get(change.get("alarm", ""))
        if alarm is None or change.get("incident") != item["incident"]:
            continue
        if change["state"] == "ALARM":
            marks.setdefault(alarm.name, {"alarm": alarm.key, "label": alarm.label, "at": change["at"]})["ok_at"] = None
            states[alarm.name] = "ALARM"
            quiet = None
        elif change["state"] == "OK" and alarm.name in marks:
            marks[alarm.name]["ok_at"] = change["at"]
            states[alarm.name] = "OK"
            if quiet is None and all(s == "OK" for s in states.values()):
                quiet = parse_time(change["at"])
    opener = al.BY_NAME.get(item.get("opened_by", ""))
    if opener is not None and opener.name not in marks:
        # Its change isn't there to read: the incident's own record still names it.
        marks = {opener.name: {"alarm": opener.key, "label": opener.label, "at": item["opened_at"], "ok_at": None}, **marks}
    return [AlarmMark(**m) for m in sorted(marks.values(), key=lambda m: m["at"])], quiet


def hypothesis(item: Mapping[str, Any]) -> Hypothesis | None:
    """The stored answer, or None: none stored, or one from before today's Hypothesis (answers before 2026-11-14)."""
    stored = item.get("hypothesis")
    if not isinstance(stored, str):
        return None
    try:
        return Hypothesis.model_validate_json(stored)
    except ValidationError:
        return None


def status(item: Mapping[str, Any], answer: Hypothesis | None, closed: bool, now: datetime) -> Status:
    """The trigger's status, as the page names it."""
    stored = item.get("status")
    if stored == "done":
        if answer is None:
            return "failed"  # nothing to show for it
        # A halt is the gate's first blocker: the gate's own reading of it (CLAUDE.md).
        return "halted" if PrBlocker.HALTED in answer.pr_blockers() else "answered"
    if stored == "investigating":
        invoked = item.get("invoked_at")
        if isinstance(invoked, str) and now - parse_time(invoked) > LOCK_TTL:
            return "failed"
        return "investigating"
    if stored == "opened":
        # Between triage and the invoke, under a second; still so once closed, no run started.
        return "refused" if closed else "investigating"
    if stored in ("failed", "error", "invalid"):
        return "failed"
    return "refused"  # refused, busy, capped


def run_stats(item: Mapping[str, Any]) -> RunStats | None:
    tool_calls = item.get("tool_calls")
    numbers = [item.get(name) for name in ("seconds", "model_calls", "input_tokens", "cost_usd")]
    if not isinstance(tool_calls, list) or any(not isinstance(n, int | float) or isinstance(n, bool) for n in numbers):
        return None
    seconds, model_calls, input_tokens, cost_usd = numbers
    return RunStats(
        seconds=float(seconds),  # type: ignore[arg-type]
        tool_calls=len(tool_calls),
        model_calls=int(model_calls),  # type: ignore[arg-type]
        input_tokens=int(input_tokens),  # type: ignore[arg-type]
        cost_usd=float(cost_usd),  # type: ignore[arg-type]
    )


def answer(h: Hypothesis, clean: Cleaner) -> Answer:
    """The answer as shown: every text the model wrote capped and scanned (texts.py)."""
    cited = h.runbook_cited
    runbook = None
    if cited is not None:
        runbook = Runbook(file=clean(cited, "runbook"), title=runbooks.TITLES.get(cited) or clean(cited, "runbook"))
    evidence = [
        Evidence(
            id=f"e{n}",
            kind=e.kind.value,
            source=GAP_SOURCE if e.source is None else clean(e.source, "evidence"),
            column=clean.maybe(e.column, "evidence"),
            at=e.at,
            start=e.start,
            end=e.end,
            lines=e.lines,
            value=clean.maybe(e.value, "evidence"),
            low=e.low,
            high=e.high,
            count=e.count,
            seconds=e.seconds,
            note=clean(e.note, "evidence"),
        )
        for n, e in enumerate(h.evidence, start=1)
    ]
    return Answer(
        root_cause=clean(h.root_cause, "root_cause"),
        confidence=h.confidence,
        fault_location=h.fault_location.value,
        affected_component=clean(h.affected_component, "affected_component"),
        running_version=h.running_version,
        runbook=runbook,
        evidence=evidence,
        inferences=[
            Inference(claim=clean(i.claim, "inference"), rests_on=[clean(r, "inference", LIST_CHARS) for r in i.rests_on])
            for i in h.inferences
        ],
        not_checked=[clean(text, "not_checked") for text in h.not_checked],
    )


@dataclass(frozen=True)
class FlowView:
    """The flow's progress as the page sees it: from its result once recorded, else from its trace events."""

    state: PrState
    number: int | None
    conclusion: str | None  # the check's: pending, success, failure
    finished_at: str | None


def flow_view(item: Mapping[str, Any], events: Callable[[], Sequence[fmt.EventModel]], now: datetime) -> FlowView:
    """For an answer that may open a PR. events is called only while the flow has recorded nothing."""
    recorded = item.get("remediation")
    if isinstance(recorded, Mapping) and isinstance(recorded.get("status"), str):
        number = recorded.get("pr_number")
        number = number if isinstance(number, int) and not isinstance(number, bool) and number > 0 else None
        checks = recorded.get("checks")
        conclusion = checks if checks in ("success", "failure") else ("pending" if number is not None else None)
        finished = recorded.get("finished_at")
        finished = iso(parse_time(finished)) if isinstance(finished, str) else None
        state: PrState = {
            "ready": "same_fix_open" if recorded.get("pr") == "commented" else "ready",
            "checks_failed": "checks_failed",
            "checks_timeout": "checks_failed",
            "rejected": "rejected",
            "no_pr": "none",
        }.get(recorded["status"], "failed")  # type: ignore[assignment]
        return FlowView(state, number, conclusion, finished)
    if item.get("handoff") == "handoff_failed":
        return FlowView("failed", None, None, None)
    state: PrState = "opening"
    number = None
    conclusion = None
    for event in events():
        kind = getattr(event, "kind", None)
        if kind == "pr_opened":
            state, number = "draft", event.number  # type: ignore[attr-defined]
        elif kind == "pr_same_fix":
            state, number = "same_fix_open", event.number  # type: ignore[attr-defined]
        elif kind == "pr_checks":
            conclusion = event.state  # type: ignore[attr-defined]
            if state != "same_fix_open":
                state = "checks_failed" if conclusion == "failure" else "checks_running"
        elif kind == "pr_ready":
            number = event.number  # type: ignore[attr-defined]
            if state != "same_fix_open":
                state = "ready"
        elif kind == "pr_rejected":
            state = "rejected"
        elif kind == "flow_failed":
            state = "failed"
    if number is not None and conclusion is None:
        conclusion = "pending"
    handed = item.get("handoff_at")
    if state in IN_FLIGHT and isinstance(handed, str) and now - parse_time(handed) > FLOW_MAX:
        state = "failed"
    return FlowView(state, number, conclusion, None)


def _same_fix_title(events: Callable[[], Iterable[Any]]) -> str | None:
    """The open PR's title, as the flow's pr_same_fix event recorded it (null if it didn't)."""
    return next((e.title for e in events() if getattr(e, "kind", None) == "pr_same_fix"), None)


def pr(
    incident_id: str,
    item: Mapping[str, Any],
    h: Hypothesis | None,
    answer_status: Status,
    events: Callable[[], Sequence[fmt.EventModel]],
    clean: Cleaner,
    now: datetime,
) -> Pr | None:
    """The PR card: null until there's an answer; "none" with its blockers when the gate refuses it."""
    if h is None or answer_status not in ("answered", "halted"):
        return None
    empty: dict[str, Any] = {
        "number": None,
        "url": None,
        "title": None,
        "branch": None,
        "base": None,
        "check": None,
        "file": None,
        "release": None,
        "diff": None,
        "additions": 0,
        "deletions": 0,
        "rationale": None,
        "as_of": None,
    }
    blockers = h.pr_blockers()
    if blockers:
        return Pr(state="none", blockers=[b.value for b in blockers], **empty)
    view = flow_view(item, events, now)
    patch = h.remediation
    if view.number is None or patch is None or patch.version is None or patch.diff is None:
        return Pr(state=view.state, blockers=[], **{**empty, "as_of": view.finished_at})
    release = RELEASES.get(patch.version)
    lines = patch.diff.splitlines()
    return Pr(
        state=view.state,
        blockers=[],
        number=view.number,
        url=f"{REPO_URL}/pull/{view.number}",
        # A same fix's PR was opened by an earlier incident, whose ID its title names: the
        # flow recorded that title when it found the PR, so no GitHub call is made here.
        title=clean.maybe(_same_fix_title(events), "title")
        if view.state == "same_fix_open"
        else clean(f"Fix {patch.file_path} on release {patch.version} (incident {incident_id})", "title"),
        branch=clean(f"sentinelops/fix-{patch.version}-{PurePosixPath(patch.file_path).stem}", "branch"),
        base=None if release is None else release.branch,
        check=Check(name=CHECK, conclusion=view.conclusion or "pending"),  # type: ignore[arg-type]
        file=clean(f"{SERVICE_ROOT}/{patch.file_path}", "file"),
        release=patch.version,
        diff=clean(patch.diff, "diff"),
        additions=sum(1 for line in lines if line.startswith("+") and not line.startswith("+++")),
        deletions=sum(1 for line in lines if line.startswith("-") and not line.startswith("---")),
        rationale=clean(patch.rationale, "rationale"),
        as_of=view.finished_at,
    )

