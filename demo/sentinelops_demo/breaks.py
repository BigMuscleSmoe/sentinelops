"""POST /api/break's work: the limits (limits.py), claimed in one transaction, then the fault controller's break.

BUILD_PLAN.md, Phase 5 plan, "The button". The handler (break_handler.py) has
matched the mode against the three before anything here runs. Then:

1. Everything the limits need is read (documents.read_global, as /api/live reads
   it, and this visitor's item), so a refusal can say when it reopens.
2. One TransactWriteItems claims the break: the visitor's item and the day's and
   the month's counts, each raised only while under its limit, with the pause
   items, the controller's flag, and the trigger's lock checked in the same
   transaction. A claim that fails is read again and refused by what it finds.
3. The controller's break, as live_run.sh sends it. Two breaks racing past step
   2 both claim; the controller's own conditional write lets one fault through,
   and the other's claims are released, answering busy. A fault set without its
   burst (the controller says so) is cleared, its claims released: busy.
4. The break's record, which the read function joins to the incident it causes.
   If that write fails the answer is still started: the fault is live.

Not in any condition: triage's open incident, a JSON document no condition can
test. Step 1 reads it; an incident can open after that only from an alarm with
no fault behind it, which the next break's reads then see.

A failed controller call (an exception, or the function's own error) keeps the
claims and answers unavailable: the fault may have started, so its limits stay
counted (it fails closed).

The visitor (decision 14): an HMAC-SHA256 of the viewer's address (an IPv6
address by its /64) under a random salt made for each UTC day and kept 2 days by
TTL. The address is x-sentinelops-viewer, which the site's viewer-request
CloudFront Function sets to event.viewer.ip on every request, replacing any
value the client sent (web/edge/viewer-request.js). Never CloudFront-Viewer-
Address, whose handling of a client-sent value CloudFront's docs don't state,
nor X-Forwarded-For or any other header a client can fill (the user's call,
2026-12-01). No address, HMAC, or salt is ever logged or answered; only the
HMAC is stored. A
new day's salt starts a new key, so a visitor's cooldown doesn't cross midnight:
one-at-a-time still spaces breaks by the fault's 390 s and 10 quiet minutes.
"""

import hashlib
import hmac
import ipaddress
import secrets
import uuid
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

from botocore.exceptions import BotoCoreError, ClientError

from . import incidents as inc
from . import limits
from .contract import BreakAnswer, BreakReason, Injected, Mode
from .documents import FAULT, read_global
from .store import Store, Tables, plain

VIEWER_HEADER = "x-sentinelops-viewer"
MAX_ADDRESS_CHARS = 45  # the longest IPv6 text, IPv4 in its last 32 bits
SALT_BYTES = 32
VISITOR_KEEP = timedelta(days=2)  # a day's salt and its visitors' items: that day and the next
BREAK_KEEP = timedelta(days=30)  # a break's record: past the 9 days of incidents it can join
# The log line's notes: fixed words only.
NOTES = frozenset(
    {"no_viewer_address", "claim_refused", "controller_refused", "burst_failed", "released", "release_failed", "record_failed"}
)

Controller = Callable[[dict[str, str]], Mapping[str, Any]]


@dataclass
class Outcome:
    """The answer, and what the handler's log line may say of it: counts and fixed notes."""

    answer: BreakAnswer
    used_today: int | None = None
    used_month: int | None = None
    notes: list[str] = field(default_factory=list)


def answer(reason: BreakReason, retry_at: datetime | None = None) -> BreakAnswer:
    """A refusal, typed: when it reopens if that's known."""
    return BreakAnswer(ok=False, reason=reason, retry_at=None if retry_at is None else inc.iso(retry_at), injected=None)


def viewer_address(value: Any) -> bytes | None:
    """x-sentinelops-viewer, a bare address as the edge writes it, as the bytes a visitor is counted by: IPv4, or an IPv6 /64.

    Any other form (a port, brackets, a list, spaces) counts as none: not what
    the edge writes, so not trusted.
    """
    if not isinstance(value, str) or not 0 < len(value) <= MAX_ADDRESS_CHARS or not value.isascii():
        return None
    try:
        address = ipaddress.ip_address(value)
    except ValueError:
        return None  # its message repeats the input: dropped here, never raised or logged
    if isinstance(address, ipaddress.IPv6Address):
        if address.ipv4_mapped is not None:
            return b"4" + address.ipv4_mapped.packed
        return b"6" + address.packed[:8]
    return b"4" + address.packed


def visitor_id(salt: bytes, address: bytes) -> str:
    return hmac.new(salt, address, hashlib.sha256).hexdigest()[:32]


def day_start(now: datetime) -> datetime:
    return datetime(now.year, now.month, now.day, tzinfo=UTC)


class SaltUnavailable(Exception):
    """The day's salt could be neither read nor made."""


class Salts:
    """The UTC day's salt: made by that day's first break, kept 2 days by TTL, cached per instance."""

    def __init__(self, db: Any, table: str, random_bytes: Callable[[int], bytes] = secrets.token_bytes) -> None:
        self._db = db
        self._table = table
        self._random = random_bytes
        self._cache: dict[str, bytes] = {}

    def of(self, now: datetime) -> bytes:
        day = f"{now:%Y-%m-%d}"
        if day in self._cache:
            return self._cache[day]
        key = {"pk": {"S": "salt"}, "sk": {"S": f"day#{day}"}}
        value = self._read(key)
        if value is None:
            made = self._random(SALT_BYTES)
            value = made if self._make(key, made, day_start(now) + VISITOR_KEEP) else self._read(key)
        if value is None:
            raise SaltUnavailable("no salt for the day")
        self._cache = {day: value}
        return value

    def _read(self, key: dict[str, Any]) -> bytes | None:
        item = self._db.get_item(TableName=self._table, Key=key, ConsistentRead=True).get("Item")
        value = None if item is None else item.get("v", {}).get("B")
        return value if isinstance(value, bytes) and len(value) == SALT_BYTES else None

    def _make(self, key: dict[str, Any], value: bytes, expires: datetime) -> bool:
        """Whether this request made it; False if another one did first."""
        try:
            self._db.put_item(
                TableName=self._table,
                Item={**key, "v": {"B": value}, "expires_at": {"N": str(int(expires.timestamp()))}},
                ConditionExpression="attribute_not_exists(#pk)",
                ExpressionAttributeNames={"#pk": "pk"},
            )
        except ClientError as error:
            if error.response.get("Error", {}).get("Code") == "ConditionalCheckFailedException":
                return False
            raise
        return True


class Breaker:
    def __init__(
        self, db: Any, tables: Tables, store: Store, salts: Salts, controller: Controller, clock: Callable[[], datetime]
    ) -> None:
        self._db = db
        self._t = tables
        self._store = store
        self._salts = salts
        self._controller = controller
        self._clock = clock

    def start(self, mode: Mode, viewer: Any) -> Outcome:
        address = viewer_address(viewer)
        if address is None:
            return Outcome(answer("unavailable"), notes=["no_viewer_address"])
        now = self._clock()
        visitor_key = {"pk": {"S": "visitor"}, "sk": {"S": f"day#{now:%Y-%m-%d}#{visitor_id(self._salts.of(now), address)}"}}

        demo, visitor = self._read(now, visitor_key)
        refused = limits.refusal(demo, now, visitor)
        if refused is not None:
            return Outcome(answer(*refused))
        if not self._claim(now, visitor_key):
            demo, visitor = self._read(now, visitor_key)
            reason, retry = limits.refusal(demo, now, visitor) or ("busy", None)
            return Outcome(answer(reason, retry), notes=["claim_refused"])

        result = self._controller({"action": "break", "mode": mode})
        if result.get("ok") is not True:
            notes = ["controller_refused"]
            if result.get("active") is True and result.get("burst") is False:
                notes.append("burst_failed")  # the fault is set, but without its burst it barely shows
                self._controller({"action": "clear"})
            notes.append("released" if self._release(now, visitor_key, visitor) else "release_failed")
            return Outcome(answer("busy"), notes=notes)

        ends = _parse(result.get("expires_at")) or now + FAULT
        injected = Injected(mode=mode, at=inc.iso(now), fault_ends_at=inc.iso(ends))
        notes = [] if self._record(now, mode, ends) else ["record_failed"]
        started = BreakAnswer(ok=True, reason="started", retry_at=inc.iso(now + limits.COOLDOWN), injected=injected)
        return Outcome(started, used_today=demo.used_today + 1, used_month=demo.used_month + 1, notes=notes)

    # --- the steps ---------------------------------------------------------------------------

    def _read(self, now: datetime, visitor_key: dict[str, Any]) -> tuple[limits.Demo, limits.Visitor]:
        demo = read_global(self._store, now).demo
        item = self._db.get_item(TableName=self._t.demo, Key=visitor_key, ConsistentRead=True).get("Item") or {}
        used = plain(item["n"]) if "n" in item else 0
        last = plain(item["last_at"]) if "last_at" in item else None
        last_at = datetime.fromtimestamp(last, UTC) if isinstance(last, int | float) and last > 0 else None
        return demo, limits.Visitor(used_today=int(used), last_at=last_at)

    def _claim(self, now: datetime, visitor_key: dict[str, Any]) -> bool:
        """The visitor's and both counts raised under their limits, if nothing global refuses: all or nothing."""
        ts = _n(now.timestamp())
        demo = self._t.demo
        day, month = _count_key(f"day#{now:%Y-%m-%d}"), _count_key(f"month#{now:%Y-%m}")
        counted = "SET #n = if_not_exists(#n, :zero) + :one, #expires_at = :keep"
        actions = [
            _check(demo, {"pk": {"S": "pause"}, "sk": {"S": "manual"}}, "attribute_not_exists(#pk)", {"#pk": "pk"}),
            _check(demo, {"pk": {"S": "pause"}, "sk": {"S": "deploy"}}, *_expired("pk", ts)),
            _check(self._t.flags, {"flag": {"S": "active"}}, *_expired("flag", ts)),
            _check(self._t.incidents, {"pk": {"S": "global"}, "sk": {"S": "lock"}}, *_expired("pk", ts)),
            _update(
                demo,
                visitor_key,
                "SET #n = if_not_exists(#n, :zero) + :one, #last_at = :now, #expires_at = :keep",
                "attribute_not_exists(#pk) OR (#n < :limit AND #last_at <= :cooled)",
                {"#pk": "pk", "#n": "n", "#last_at": "last_at", "#expires_at": "expires_at"},
                {
                    ":zero": _n(0),
                    ":one": _n(1),
                    ":now": ts,
                    ":keep": _n(int((day_start(now) + VISITOR_KEEP).timestamp())),
                    ":limit": _n(limits.VISITOR_DAILY_LIMIT),
                    ":cooled": _n((now - limits.COOLDOWN).timestamp()),
                },
            ),
            _update(
                demo,
                day,
                counted,
                "attribute_not_exists(#pk) OR #n < :limit",
                {"#pk": "pk", "#n": "n", "#expires_at": "expires_at"},
                {
                    ":zero": _n(0),
                    ":one": _n(1),
                    ":keep": _n(int((day_start(now) + VISITOR_KEEP).timestamp())),
                    ":limit": _n(limits.DAILY_LIMIT),
                },
            ),
            _update(
                demo,
                month,
                counted,
                "attribute_not_exists(#pk) OR #n < :limit",
                {"#pk": "pk", "#n": "n", "#expires_at": "expires_at"},
                {
                    ":zero": _n(0),
                    ":one": _n(1),
                    ":keep": _n(int((limits.next_month(now) + timedelta(days=31)).timestamp())),
                    ":limit": _n(limits.MONTHLY_LIMIT),
                },
            ),
        ]
        try:
            # The token makes a retry of a lost answer a no-op, not a second claim (10 minutes, DynamoDB's).
            self._db.transact_write_items(TransactItems=actions, ClientRequestToken=str(uuid.uuid4()))
        except ClientError as error:
            if error.response.get("Error", {}).get("Code") == "TransactionCanceledException":
                return False  # a condition failed, or another request's transaction held an item
            raise
        return True

    def _release(self, now: datetime, visitor_key: dict[str, Any], visitor: limits.Visitor) -> bool:
        """The claim undone: each count down by one, the visitor's last break back to what it was."""
        before = _n(0 if visitor.last_at is None else visitor.last_at.timestamp())
        down = "SET #n = #n - :one"
        actions = [
            _update(
                self._t.demo,
                visitor_key,
                "SET #n = #n - :one, #last_at = :before",
                "#last_at = :now",  # still this claim's
                {"#n": "n", "#last_at": "last_at"},
                {":one": _n(1), ":before": before, ":now": _n(now.timestamp())},
            ),
            _update(self._t.demo, _count_key(f"day#{now:%Y-%m-%d}"), down, "#n >= :one", {"#n": "n"}, {":one": _n(1)}),
            _update(self._t.demo, _count_key(f"month#{now:%Y-%m}"), down, "#n >= :one", {"#n": "n"}, {":one": _n(1)}),
        ]
        try:
            # The token makes a retry of a lost answer a no-op, not a second claim (10 minutes, DynamoDB's).
            self._db.transact_write_items(TransactItems=actions, ClientRequestToken=str(uuid.uuid4()))
        except (BotoCoreError, ClientError):
            return False  # the counts stay one over: it fails closed
        return True

    def _record(self, now: datetime, mode: Mode, ends: datetime) -> bool:
        at = inc.iso(now)
        try:
            self._db.put_item(
                TableName=self._t.demo,
                Item={
                    "pk": {"S": "break"},
                    "sk": {"S": at},
                    "mode": {"S": mode},
                    "at": {"S": at},
                    "fault_ends_at": {"S": inc.iso(ends)},
                    "expires_at": {"N": str(int((now + BREAK_KEEP).timestamp()))},
                },
            )
        except (BotoCoreError, ClientError):
            return False
        return True


def _n(value: float) -> dict[str, str]:
    return {"N": str(value)}


def _count_key(sk: str) -> dict[str, Any]:
    return {"pk": {"S": "count"}, "sk": {"S": sk}}


def _expired(key_name: str, ts: dict[str, str]) -> tuple[str, dict[str, str], dict[str, Any]]:
    """An item that's absent, or past its expires_at: a pause, the flag, or the lock no longer on."""
    return "attribute_not_exists(#k) OR #expires_at <= :now", {"#k": key_name, "#expires_at": "expires_at"}, {":now": ts}


def _check(table: str, key: dict[str, Any], condition: str, names: dict[str, str], values: dict[str, Any] | None = None) -> dict[str, Any]:
    body: dict[str, Any] = {"TableName": table, "Key": key, "ConditionExpression": condition, "ExpressionAttributeNames": names}
    if values:
        body["ExpressionAttributeValues"] = values
    return {"ConditionCheck": body}


def _update(
    table: str, key: dict[str, Any], update: str, condition: str, names: dict[str, str], values: dict[str, Any]
) -> dict[str, Any]:
    return {
        "Update": {
            "TableName": table,
            "Key": key,
            "UpdateExpression": update,
            "ConditionExpression": condition,
            "ExpressionAttributeNames": names,
            "ExpressionAttributeValues": values,
        }
    }


def _parse(value: Any) -> datetime | None:
    try:
        return inc.parse_time(value) if isinstance(value, str) else None
    except ValueError:
        return None
