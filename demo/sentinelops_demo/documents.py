"""The read function's three documents (web/src/api/contract.ts): the live view, the timeline, one incident.

Each is built per request from the tables (store.py) and, while a break is live,
the alarms' metrics (metrics.py). The incident list is bounded by the trace's
TTL: only incidents of the last TRACE_DAYS can have a trace, plus the recorded
run, whose backfilled trace has no TTL. Reads stop at MAX_INCIDENTS found.
"""

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any, get_args

from botocore.exceptions import BotoCoreError, ClientError

from sentinelops_core.models import PrBlocker

from . import incidents as inc
from . import limits, runbooks, summary
from .contract import (
    MAX_INCIDENTS,
    Demo,
    IncidentDetail,
    IncidentSummary,
    Incidents,
    Injected,
    InjectedMatch,
    Live,
    Metrics,
    Mode,
    Phase,
    Today,
)
from .metrics import Reader as MetricsReader
from .store import Store
from .texts import Cleaner

RECORDED_RUN = "checkout-api-20261126T183624Z"  # the demo's recorded run (PR #2), backfilled, kept
TRACE_DAYS = 9  # the trace's 7-day TTL, plus the up to 2 days DynamoDB can take to delete an expired item
DAILY_LIMIT = limits.DAILY_LIMIT
MONTHLY_LIMIT = limits.MONTHLY_LIMIT
FAULT = timedelta(seconds=390)  # the controller's: a fault ends with its burst
JOIN_AFTER_END = timedelta(seconds=60)  # an alarm can fire this long after a fault ends
MODES: frozenset[str] = frozenset(get_args(Mode))


def _when(value: Any) -> datetime | None:
    if isinstance(value, int | float) and not isinstance(value, bool):
        return datetime.fromtimestamp(value, UTC)
    return None


@dataclass(frozen=True)
class Global:
    """The demo's global state, as both functions read it: the limits' inputs, and what the live view adds."""

    demo: limits.Demo
    state: dict[str, Any] | None  # triage's state item
    open_id: str | None  # the open incident's ID
    fault: dict[str, Any] | None  # the controller's flag: mode and times only


def read_global(store: Store, now: datetime) -> Global:
    """Triage's state, the controller's flag, the lock, and the demo's pause and count items."""
    state = store.service_state()
    latest = None if state is None else state.get("incident")
    quiet = None if state is None or state.get("quiet_since") is None else inc.parse_time(state["quiet_since"])
    open_id = None
    closes = None
    if latest is not None:
        closes = inc.closing(inc.parse_time(latest["opened_at"]), quiet)
        if now < closes:
            open_id = latest["id"]
    fault = store.fault()
    lock = store.lock()
    demo = store.demo(f"{now:%Y-%m-%d}", f"{now:%Y-%m}")
    return Global(
        limits.Demo(
            manual_pause="manual" in demo,
            deploy_pause_ends=_when(demo.get("deploy", {}).get("expires_at")),
            fault_ends=None if fault is None else _when(fault.get("expires_at")),
            open_incident=open_id is not None,
            # Once it's quiet its closing is known: 10 quiet minutes on, or 60 from opening.
            open_closes=closes if open_id is not None and quiet is not None else None,
            lock_ends=None if lock is None else _when(lock.get("expires_at")),
            used_today=int(demo.get(f"day#{now:%Y-%m-%d}", {}).get("n", 0)),
            used_month=int(demo.get(f"month#{now:%Y-%m}", {}).get("n", 0)),
        ),
        state,
        open_id,
        fault,
    )


class Documents:
    def __init__(self, store: Store, metrics: MetricsReader, clean: Cleaner, clock: Callable[[], datetime]) -> None:
        self._store = store
        self._metrics = metrics
        self._clean = clean
        self._clock = clock

    # --- the routes ----------------------------------------------------------------------

    def live(self) -> tuple[Live, bool]:
        """The live view, and whether a break or run is live (the edge keeps it 2 s then, else 15)."""
        now = self._clock()
        found = read_global(self._store, now)
        state, open_id, demo = found.state, found.open_id, found.demo

        shown: IncidentDetail | None = None
        if open_id is not None:
            item = self._store.incident(open_id)
            if item is not None:
                shown = self._detail(item, now, state)
        if shown is None:
            newest = next(iter(self._listed(now, 1)), None)
            if newest is not None:
                shown = self._detail(newest, now, state)

        fault = found.fault
        fault_at = None if fault is None else _when(fault.get("set_at"))
        fault_active = demo.fault_active(now)
        injected = None
        if fault is not None and fault_active and demo.fault_ends is not None:
            mode = fault.get("mode")
            if mode in MODES and fault_at is not None:
                injected = Injected(mode=mode, at=inc.iso(fault_at), fault_ends_at=inc.iso(demo.fault_ends))
        paused = demo.paused(now)

        is_open = shown is not None and shown.id == open_id
        phase: Phase
        if is_open and shown.status == "investigating":  # type: ignore[union-attr]
            phase = "investigating"
        elif shown is not None and shown.pr_state in inc.IN_FLIGHT:
            phase = "remediating"
        elif is_open:
            phase = "settling"
        elif fault_active:
            phase = "fault_active"
        elif paused:
            phase = "paused"
        else:
            phase = "ready"
        live = phase not in ("ready", "paused")

        # The global limits only: this document is the same for every visitor (limits.py).
        blocked, retry = limits.refusal(demo, now) or (None, None)

        metrics: Metrics | None = None
        if fault_active or open_id is not None:
            try:
                metrics = self._metrics.latest(now)
            except (BotoCoreError, ClientError):
                metrics = None  # the page shows the run without its chart
        document = Live(
            v=1,
            as_of=inc.iso(now),
            demo=Demo(
                phase=phase,
                blocked=blocked,
                retry_at=None if retry is None else inc.iso(retry),
                injected=injected,
                today=Today(used=demo.used_today, limit=DAILY_LIMIT),
            ),
            incident=shown,
            metrics=metrics,
        )
        return document, live

    def incidents(self) -> Incidents:
        now = self._clock()
        state = self._store.service_state()
        items = self._listed(now, MAX_INCIDENTS)
        breaks = self._breaks(items, now)
        return Incidents(v=1, as_of=inc.iso(now), incidents=[self._summary(item, now, state, breaks) for item in items])

    def incident(self, incident_id: str) -> tuple[IncidentDetail, bool] | None:
        """One incident with its trace, and whether it's settled (the edge keeps it 300 s then, else 2); None without a trace."""
        now = self._clock()
        item = self._store.incident(incident_id)
        if item is None or item.get("incident") != incident_id:
            return None
        detail = self._detail(item, now, self._store.service_state())
        if not detail.trace:
            return None
        settled = detail.closed_at is not None and detail.pr_state not in inc.IN_FLIGHT
        return detail, settled

    # --- building -------------------------------------------------------------------------

    def _listed(self, now: datetime, limit: int) -> list[dict[str, Any]]:
        """The newest incidents with a trace, newest first, at most limit; the recorded run last if room is left."""
        found: list[dict[str, Any]] = []
        page: list[dict[str, Any]] = []

        def keep(items: list[dict[str, Any]]) -> None:
            traced = self._store.with_trace([i["incident"] for i in items], now)
            found.extend(i for i in items if i["incident"] in traced)

        for item in self._store.incidents_since(now - timedelta(days=TRACE_DAYS), page=limit + 5):
            page.append(item)
            if len(page) == limit + 5:
                keep(page)
                page = []
                if len(found) >= limit:
                    return found[:limit]
        keep(page)
        if len(found) < limit and all(i["incident"] != RECORDED_RUN for i in found):
            recorded = self._store.incident(RECORDED_RUN)
            if recorded is not None:
                keep([recorded])
        return found[:limit]

    def _breaks(self, items: list[dict[str, Any]], now: datetime) -> list[dict[str, Any]]:
        if not items:
            return []
        oldest = min(inc.parse_time(i["opened_at"]) for i in items)
        return self._store.breaks(oldest - FAULT - JOIN_AFTER_END, now)

    def _base(
        self, item: Mapping[str, Any], now: datetime, state: Mapping[str, Any] | None, breaks: list[dict[str, Any]]
    ) -> tuple[dict[str, Any], Any, Any, list[tuple[str, str, Any]] | None]:
        incident_id = item["incident"]
        opened = inc.parse_time(item["opened_at"])
        changes = self._store.changes(opened, opened + inc.MAX_OPEN)
        marks, quiet = inc.alarm_marks(changes, item)
        latest = None if state is None else state.get("incident")
        if latest is not None and latest.get("id") == incident_id:
            # Triage's own state counts every alarm.
            quiet = None if state.get("quiet_since") is None else inc.parse_time(state["quiet_since"])  # type: ignore[union-attr]
        end = inc.closing(opened, quiet)
        closed_at = inc.iso(end) if end <= now else None
        h = inc.hypothesis(item)
        status = inc.status(item, h, closed_at is not None, now)
        trace: list[tuple[str, str, Any]] | None = None

        def events() -> list[Any]:
            nonlocal trace
            if trace is None:
                trace = self._store.trace(incident_id, now)
            return [event for _, _, event in trace]

        pr = inc.pr(incident_id, item, h, status, events, self._clean, now)
        base = {
            "id": incident_id,
            "service": "checkout-api",
            "opened_at": item["opened_at"],
            "closed_at": closed_at,
            "alarms": marks,
            "status": status,
            "summary": self._clean(summary.line(marks, status, h, _number(item.get("seconds")), pr), "summary"),
            "run": inc.run_stats(item),
            "injected": _injected(breaks, opened, h),
            "pr_state": "none" if pr is None else pr.state,
        }
        return base, h, pr, trace

    def _summary(
        self, item: Mapping[str, Any], now: datetime, state: Mapping[str, Any] | None, breaks: list[dict[str, Any]]
    ) -> IncidentSummary:
        base, _, _, _ = self._base(item, now, state, breaks)
        return IncidentSummary(**base)

    def _detail(self, item: Mapping[str, Any], now: datetime, state: Mapping[str, Any] | None) -> IncidentDetail:
        breaks = self._breaks([dict(item)], now)
        base, h, pr, trace = self._base(item, now, state, breaks)
        if trace is None:
            trace = self._store.trace(item["incident"], now)
        events = [{"seq": n, "at": at, **event.model_dump()} for n, (_, at, event) in enumerate(trace, start=1)]
        shown = None
        if h is not None and base["status"] in ("answered", "halted"):
            shown = inc.answer(h, self._clean)
        return IncidentDetail(**base, trace=events, answer=shown, pr=pr)


def _number(value: Any) -> float | None:
    return float(value) if isinstance(value, int | float) and not isinstance(value, bool) else None


def _injected(breaks: list[dict[str, Any]], opened: datetime, h: Any) -> InjectedMatch | None:
    """The demo break that caused the incident: the latest whose fault was live, or just ended, when it opened."""
    for found in sorted(breaks, key=lambda b: b.get("at", ""), reverse=True):
        mode = found.get("mode")
        try:
            at, ends = inc.parse_time(found["at"]), inc.parse_time(found["fault_ends_at"])
        except (KeyError, TypeError, ValueError):
            continue
        if mode in MODES and at <= opened <= ends + JOIN_AFTER_END:
            halted = h is None or PrBlocker.HALTED in h.pr_blockers()
            matches = None if halted else h.runbook_cited == runbooks.FOR_MODE[mode]
            return InjectedMatch(mode=mode, at=inc.iso(at), fault_ends_at=inc.iso(ends), runbook_matches=matches)
    return None
