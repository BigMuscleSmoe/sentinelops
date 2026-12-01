"""The demo's limits, in one place for both functions (the Phase 5 plan's decision 12, the user's, 2026-11-26).

The read function shows the global ones on /api/live (the document is cached and
the same for everyone, so it holds no visitor's); the break function enforces all
of them, in this order, the first that applies giving the refusal:

    paused        the kill switch, or a deploy's pause until its end
    busy          one at a time: a fault live, an incident open, or an investigation's lock
    cooldown      this visitor's last break under 20 minutes ago
    visitor_day   this visitor's 3 today used
    daily         today's 20 used (UTC)
    monthly       this month's 200 used

Each refusal says when it reopens, when that's known: a deploy's pause its end,
busy the open incident's closing once it's quiet, a visitor's cooldown its end,
a day's limits the next UTC midnight, the month's the next month.
"""

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Literal

DAILY_LIMIT = 20
MONTHLY_LIMIT = 200
VISITOR_DAILY_LIMIT = 3
COOLDOWN = timedelta(minutes=20)

Refusal = Literal["paused", "busy", "cooldown", "visitor_day", "daily", "monthly"]


@dataclass(frozen=True)
class Demo:
    """What both functions read of the demo's global state, as of now."""

    manual_pause: bool
    deploy_pause_ends: datetime | None  # a deploy's pause item's expiry, if there is one
    fault_ends: datetime | None  # the controller's flag's expiry, if there is one
    open_incident: bool
    open_closes: datetime | None  # the open incident's closing time, once it's quiet
    lock_ends: datetime | None  # the investigation lock's expiry, if there is one
    used_today: int
    used_month: int

    def paused(self, now: datetime) -> bool:
        return self.manual_pause or (self.deploy_pause_ends is not None and now < self.deploy_pause_ends)

    def fault_active(self, now: datetime) -> bool:
        return self.fault_ends is not None and now < self.fault_ends

    def locked(self, now: datetime) -> bool:
        return self.lock_ends is not None and now < self.lock_ends

    def busy(self, now: datetime) -> bool:
        return self.fault_active(now) or self.open_incident or self.locked(now)


@dataclass(frozen=True)
class Visitor:
    """One visitor's breaks today: their count and the last one's start."""

    used_today: int
    last_at: datetime | None


def refusal(demo: Demo, now: datetime, visitor: Visitor | None = None) -> tuple[Refusal, datetime | None] | None:
    """The first limit that refuses a break now, and when it reopens if that's known; None if none does."""
    if demo.paused(now):
        return "paused", None if demo.manual_pause else demo.deploy_pause_ends
    if demo.busy(now):
        return "busy", demo.open_closes if demo.open_incident else None
    if visitor is not None:
        if visitor.last_at is not None and now < visitor.last_at + COOLDOWN:
            return "cooldown", visitor.last_at + COOLDOWN
        if visitor.used_today >= VISITOR_DAILY_LIMIT:
            return "visitor_day", next_midnight(now)
    if demo.used_today >= DAILY_LIMIT:
        return "daily", next_midnight(now)
    if demo.used_month >= MONTHLY_LIMIT:
        return "monthly", next_month(now)
    return None


def next_midnight(now: datetime) -> datetime:
    return datetime(now.year, now.month, now.day, tzinfo=UTC) + timedelta(days=1)


def next_month(now: datetime) -> datetime:
    return datetime(now.year + now.month // 12, now.month % 12 + 1, 1, tzinfo=UTC)
