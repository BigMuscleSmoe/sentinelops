"""An incident's one line for the timeline, built in code at read time from typed fields only: no model writes it.

    Errors over 5% since 18:36:24 UTC; diagnosed in 54 s: this service, bad-deploy.md, confidence 0.95; fix PR #2 ready for review

First its alarms, so a new incident has its line at once (each alarm's words
from its Terraform threshold, alarms.py), then the outcome as it lands. Nothing
here is model text but the cited runbook's file name, which the run's citation
check kept only if a search showed it in full, and which is checked against the
runbooks' names before it's used.
"""

from collections.abc import Sequence

from sentinelops_core.models import Hypothesis, PrBlocker, StopReason

from . import runbooks
from .contract import AlarmMark, Pr, Status

WHERE = {"this_service": "this service", "upstream": "upstream", "undetermined": "undetermined"}
HALTED = {
    StopReason.STEP_LIMIT: "the tool-call limit",
    StopReason.TOKEN_LIMIT: "the token limit",
    StopReason.COST_LIMIT: "the cost limit",
    StopReason.WALL_CLOCK: "the time limit",
    StopReason.RESEND_LIMIT: "the resend limit",
}
# The first blocker's words (pr_blockers' order); the PR card lists them all.
NO_PR = {
    PrBlocker.HALTED: "the run halted",
    PrBlocker.FAULT_ELSEWHERE: "the fault is outside this service",
    PrBlocker.LOW_CONFIDENCE: "confidence under 0.7",  # models.py's threshold, which a test ties this to
    PrBlocker.NO_PATCH: "no code fix proposed",
    PrBlocker.PATCH_UNCHECKED: "the patch failed the run's check",
    PrBlocker.WRONG_RELEASE: "the patch is for a release that wasn't running",
}


def clock(at: str) -> str:
    """HH:MM:SS of an ISO time in UTC."""
    return at[11:19]


def alarms_part(marks: Sequence[AlarmMark]) -> str:
    first, *rest = marks
    parts = [f"{first.label} since {clock(first.at)} UTC"]
    parts += [f"then {m.label[0].lower()}{m.label[1:]} at {clock(m.at)}" for m in rest]
    return "; ".join(parts)


def pr_part(pr: Pr) -> str:
    n = pr.number
    match pr.state:
        case "none":
            return f"no PR: {NO_PR[PrBlocker(pr.blockers[0])]}" if pr.blockers else "no PR"
        case "opening":
            return "fix PR opening"
        case "draft":
            return f"fix PR #{n} opened, waiting on CI"
        case "checks_running":
            return f"fix PR #{n} opened, CI running"
        case "ready":
            return f"fix PR #{n} ready for review"
        case "checks_failed":
            return f"fix PR #{n}: CI failed" if n is not None else "fix PR: CI failed"
        case "rejected":
            return "no PR: the flow's check refused the patch"
        case "same_fix_open":
            return f"the same fix is already open (PR #{n})"
        case "failed":
            return "the PR flow failed"


def line(marks: Sequence[AlarmMark], status: Status, h: Hypothesis | None, seconds: float | None, pr: Pr | None) -> str:
    head = alarms_part(marks)
    if status == "investigating":
        return f"{head}; investigating"
    if status == "refused":
        return f"{head}; not investigated"
    if status == "failed" or h is None:
        return f"{head}; the investigation failed"
    if status == "halted":
        limit = HALTED.get(h.halted_by)  # type: ignore[arg-type]
        return f"{head}; halted at {limit}" if limit else f"{head}; halted"
    took = "diagnosed" if seconds is None else f"diagnosed in {round(seconds)} s"
    found = [WHERE[h.fault_location.value]]
    if h.runbook_cited in runbooks.TITLES:
        found.append(h.runbook_cited)  # type: ignore[arg-type]
    found.append(f"confidence {h.confidence:.2f}")
    outcome = f"{took}: {', '.join(found)}"
    return f"{head}; {outcome}; {pr_part(pr)}" if pr is not None else f"{head}; {outcome}"
