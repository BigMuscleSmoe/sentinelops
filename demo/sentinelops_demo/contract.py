"""The page's API, version 1, as Pydantic models: web/src/api/contract.ts, which a test compares them with.

Every model forbids extra fields, so nothing reaches a response that the
contract doesn't name. A trace event is checked against sentinelops_core.trace,
which core's own test ties to the contract's TraceEvent.
"""

import re
from typing import Annotated, Any, Literal

from pydantic import AfterValidator, BaseModel, ConfigDict, Field

from sentinelops_core import trace as fmt

API_VERSION = 1
MAX_INCIDENTS = 20
MAX_BREAK_BODY_BYTES = 64
REPO_PR_URL = re.compile(r"https://github\.com/BigMuscleSmoe/sentinelops/pull/[1-9][0-9]{0,5}", re.ASCII)
INCIDENT_ID = re.compile(r"checkout-api-[0-9]{8}T[0-9]{6}Z", re.ASCII)
# The edge's security headers, web/edge/viewer-response.js's (a test keeps them equal). Both
# functions set them on every answer: a viewer-response function doesn't run when the origin
# answers 400 or above, so the edge's reach only the functions' 200s (measured 2026-12-02).
SECURITY_HEADERS: dict[str, str] = {
    "content-security-policy": (
        "default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self'; connect-src 'self'; "
        "base-uri 'none'; form-action 'none'; object-src 'none'; require-trusted-types-for 'script'; "
        "trusted-types 'none'; frame-ancestors 'none'"
    ),
    "x-content-type-options": "nosniff",
    "x-frame-options": "DENY",
    "referrer-policy": "no-referrer",
    "strict-transport-security": "max-age=31536000",
}

Iso = str  # ISO 8601 in UTC with milliseconds, ending in Z (sentinelops_core.trace.iso)
Mode = Literal["bad_deploy", "db_pool_exhaustion", "downstream_timeout"]
AlarmKey = fmt.AlarmKey
Phase = Literal["ready", "fault_active", "investigating", "remediating", "settling", "paused"]
Status = Literal["investigating", "answered", "halted", "failed", "refused"]
PrState = Literal[
    "none", "opening", "draft", "checks_running", "ready", "checks_failed", "rejected", "same_fix_open", "failed"
]
Blocker = Literal["halted", "fault_elsewhere", "low_confidence", "no_patch", "patch_unchecked", "wrong_release"]
BreakReason = Literal["started", "busy", "cooldown", "visitor_day", "daily", "monthly", "paused", "unavailable"]


def _pr_url(url: str | None) -> str | None:
    if url is not None and not REPO_PR_URL.fullmatch(url):
        raise ValueError("not this repository's PR")
    return url


def _event(item: dict[str, Any]) -> dict[str, Any]:
    """A trace item as the page reads it: seq and at, then one of sentinelops_core.trace's events."""
    event = {k: v for k, v in item.items() if k not in ("seq", "at")}
    fmt.EVENT.validate_python(event)
    if type(item.get("seq")) is not int or item["seq"] < 1 or not isinstance(item.get("at"), str):
        raise ValueError("a trace item needs seq and at")
    return item


class Model(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Injected(Model):
    mode: Mode
    at: Iso
    fault_ends_at: Iso


class Today(Model):
    used: int
    limit: int


class Demo(Model):
    phase: Phase
    blocked: Literal["busy", "daily", "monthly", "paused"] | None
    retry_at: Iso | None
    injected: Injected | None
    today: Today


class AlarmMark(Model):
    alarm: AlarmKey
    label: str
    at: Iso
    ok_at: Iso | None


class RunStats(Model):
    seconds: float
    tool_calls: int
    model_calls: int
    input_tokens: int
    cost_usd: float


class InjectedMatch(Injected):
    runbook_matches: bool | None


class IncidentSummary(Model):
    id: str
    service: Literal["checkout-api"]
    opened_at: Iso
    closed_at: Iso | None
    alarms: list[AlarmMark]
    status: Status
    summary: str
    run: RunStats | None
    injected: InjectedMatch | None
    pr_state: PrState


class Runbook(Model):
    file: str
    title: str


class Inference(Model):
    claim: str
    rests_on: list[str]


class Evidence(Model):
    id: str
    kind: Literal["value", "range", "all", "count", "first", "last", "none", "gap"]
    source: str
    column: str | None
    at: str | None
    start: str | None
    end: str | None
    lines: list[int] | None
    value: str | None
    low: float | None
    high: float | None
    count: int | None
    seconds: float | None
    note: str


class Answer(Model):
    root_cause: str
    confidence: float
    fault_location: Literal["this_service", "upstream", "undetermined"]
    affected_component: str
    running_version: str | None
    runbook: Runbook | None
    evidence: list[Evidence]
    inferences: list[Inference]
    not_checked: list[str]


class Check(Model):
    name: str
    conclusion: Literal["pending", "success", "failure"]


class Pr(Model):
    state: PrState
    blockers: list[Blocker]
    number: int | None
    url: Annotated[str | None, AfterValidator(_pr_url)]
    title: str | None
    branch: str | None
    base: str | None
    check: Check | None
    file: str | None
    release: str | None
    diff: str | None
    additions: int
    deletions: int
    rationale: str | None
    as_of: Iso | None


class IncidentDetail(IncidentSummary):
    trace: list[Annotated[dict[str, Any], AfterValidator(_event)]]
    answer: Answer | None
    pr: Pr | None


class Series(Model):
    alarm: AlarmKey
    label: str
    unit: Literal["%", "ms"]
    threshold: float
    points: list[float | None]


class Metrics(Model):
    period_s: Literal[10]
    from_: Iso = Field(alias="from")  # "from" is a keyword here
    to: Iso
    series: list[Series]

    model_config = ConfigDict(extra="forbid", populate_by_name=True, serialize_by_alias=True)


class Live(Model):
    v: Literal[1]
    as_of: Iso
    demo: Demo
    incident: IncidentDetail | None
    metrics: Metrics | None


class Incidents(Model):
    v: Literal[1]
    as_of: Iso
    incidents: Annotated[list[IncidentSummary], Field(max_length=MAX_INCIDENTS)]


class BreakRequest(Model):
    mode: Mode


class BreakAnswer(Model):
    ok: bool
    reason: BreakReason
    retry_at: Iso | None
    injected: Injected | None


class ErrorBody(Model):
    error: Literal["invalid", "not_found", "method", "too_large", "unavailable"]
