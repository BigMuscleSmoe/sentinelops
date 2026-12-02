"""The break function's limits, its claim, and the controller's break: on the fake tables, with the real controller.

The controller here is controller/actions.py's FaultController itself, over the
same fake tables, so a break sets the very flag the claim checks, and a race
ends in its own conditional write, as it does live.
"""

import json
import random
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from botocore.exceptions import ClientError

from fakes import TABLES, FakeCloudWatch, FakeDynamoDB, n, real_controller, s
from sentinelops_demo import documents, limits
from sentinelops_demo.breaks import Breaker, Outcome, Salts, viewer_address, visitor_id
from sentinelops_demo.documents import Documents
from sentinelops_demo.metrics import Reader
from sentinelops_demo.store import Store
from sentinelops_demo.texts import Cleaner

NOW = datetime(2026, 12, 1, 12, 0, 0, tzinfo=UTC)
ALICE = "203.0.113.7"  # documentation addresses (RFC 5737, RFC 3849), as the edge writes them
BOB = "198.51.100.20"
SALT = bytes(range(32))
DAY, MONTH = "day#2026-12-01", "month#2026-12"


class World:
    """The demo's tables, the real controller, and a breaker over them."""

    def __init__(self, now: datetime = NOW) -> None:
        self.now = now
        self.db = FakeDynamoDB({})
        self.bursts = 0
        self.burst_fails = False
        self.ctrl = real_controller(self.db, lambda: self.now, self._burst)
        self.payloads: list[dict[str, str]] = []
        self.race: Any = None  # another request's break, landing just before this one's controller call
        self.salts = Salts(self.db, TABLES.demo, lambda size: SALT)
        self.breaker = Breaker(self.db, TABLES, Store(self.db, TABLES), self.salts, self._controller, lambda: self.now)

    def _burst(self) -> None:
        if self.burst_fails:
            raise ConnectionError("the burst's invoke failed")
        self.bursts += 1

    def _controller(self, payload: dict[str, str]) -> dict[str, Any]:
        if self.race is not None:
            race, self.race = self.race, None
            race()
        self.payloads.append(payload)
        if payload["action"] == "clear":
            # A moment after the break: the controller's history records are keyed by their millisecond.
            self.now += timedelta(milliseconds=50)
        return json.loads(json.dumps(self.ctrl.handle(payload)))  # as the invoke hands it back

    def start(self, mode: str = "bad_deploy", viewer: str = ALICE) -> Outcome:
        return self.breaker.start(mode, viewer)  # type: ignore[arg-type]

    def n(self, sk: str) -> float | None:
        item = self.db.get(TABLES.demo, pk="count", sk=sk)
        return None if item is None else float(item["n"]["N"])

    def visitor(self, viewer: str = ALICE) -> dict[str, Any] | None:
        address = viewer_address(viewer)
        assert address is not None
        return self.db.get(TABLES.demo, pk="visitor", sk=f"{DAY}#{visitor_id(SALT, address)}")

    def put(self, table: str, item: dict[str, Any]) -> None:
        self.db.put(table, item)


def demo_writes(w: World) -> list[dict[str, Any]]:
    """The demo table's items but the salt: what a refusal must leave as it was."""
    return [i for i in w.db.items[TABLES.demo] if i["pk"] != {"S": "salt"}]


# --- a break ------------------------------------------------------------------------------------


def test_a_break_starts_once_counts_once_and_records_itself() -> None:
    w = World()
    out = w.start()

    assert out.answer.model_dump() == {
        "ok": True,
        "reason": "started",
        "retry_at": "2026-12-01T12:20:00.000Z",  # this visitor's cooldown, kept by the page
        "injected": {"mode": "bad_deploy", "at": "2026-12-01T12:00:00.000Z", "fault_ends_at": "2026-12-01T12:06:30.000Z"},
    }
    assert (out.used_today, out.used_month, out.notes) == (1, 1, [])
    assert w.payloads == [{"action": "break", "mode": "bad_deploy"}]  # the mode's value, nothing else
    assert w.bursts == 1
    assert (w.n(DAY), w.n(MONTH)) == (1, 1)
    visitor = w.visitor()
    assert visitor is not None and (visitor["n"], float(visitor["last_at"]["N"])) == ({"N": "1"}, NOW.timestamp())
    record = w.db.get(TABLES.demo, pk="break", sk="2026-12-01T12:00:00.000Z")
    assert record is not None and {k: record[k] for k in ("mode", "at", "fault_ends_at")} == {
        "mode": s("bad_deploy"),
        "at": s("2026-12-01T12:00:00.000Z"),
        "fault_ends_at": s("2026-12-01T12:06:30.000Z"),
    }
    flag = w.db.get(TABLES.flags, flag="active")
    assert flag is not None and flag["mode"] == s("bad_deploy")


def test_what_it_keeps_expires_and_never_holds_the_address() -> None:
    w = World()
    w.start()

    stored = json.dumps({t: items for t, items in w.db.items.items()}, default=lambda b: b.hex())
    assert "203.0.113.7" not in stored and viewer_address(ALICE).hex() not in stored  # type: ignore[union-attr]
    expiry = {(i["pk"]["S"], i["sk"]["S"].split("#")[0]): float(i["expires_at"]["N"]) for i in w.db.items[TABLES.demo]}
    day_end = datetime(2026, 12, 3, tzinfo=UTC).timestamp()  # its day and the next
    assert expiry == {
        ("salt", "day"): day_end,
        ("visitor", "day"): day_end,
        ("count", "day"): day_end,
        ("count", "month"): datetime(2027, 2, 1, tzinfo=UTC).timestamp(),  # a month past the month's end
        ("break", "2026-12-01T12:00:00.000Z"): (NOW + timedelta(days=30)).timestamp(),
    }


def test_the_read_function_sees_the_break_as_the_page_expects() -> None:
    w = World()
    w.start("db_pool_exhaustion")
    docs = Documents(Store(w.db, TABLES), Reader(FakeCloudWatch({})), Cleaner("000011112222"), lambda: NOW + timedelta(seconds=30))

    live, is_live = docs.live()
    assert is_live and live.demo.phase == "fault_active" and live.demo.blocked == "busy"
    assert live.demo.injected is not None and live.demo.injected.mode == "db_pool_exhaustion"
    assert live.demo.today.used == 1
    # The record joins the incident the fault causes, as the timeline shows it.
    store = Store(w.db, TABLES)
    joined = documents._injected(store.breaks(NOW - timedelta(minutes=10), NOW + timedelta(minutes=10)), NOW + timedelta(minutes=2), None)
    assert joined is not None and (joined.mode, joined.at, joined.fault_ends_at) == (
        "db_pool_exhaustion",
        "2026-12-01T12:00:00.000Z",
        "2026-12-01T12:06:30.000Z",
    )


# --- refusals: each limit, in order, nothing claimed -----------------------------------------------


def _state(quiet_since: str | None) -> dict[str, Any]:
    state = {"incident": {"id": "checkout-api-20261201T115500Z", "opened_at": "2026-12-01T11:55:00.000Z"}, "quiet_since": quiet_since}
    return {"pk": s("checkout-api"), "sk": s("state"), "state": s(json.dumps(state))}


def _visitor(w: World, used: int, last: datetime) -> None:
    address = viewer_address(ALICE)
    assert address is not None
    key = f"{DAY}#{visitor_id(SALT, address)}"
    w.put(TABLES.demo, {"pk": s("visitor"), "sk": s(key), "n": n(used), "last_at": n(last.timestamp()), "expires_at": n(2e9)})


REFUSALS = {
    "a manual pause": (lambda w: w.put(TABLES.demo, {"pk": s("pause"), "sk": s("manual")}), "paused", None),
    "a deploy's pause": (
        lambda w: w.put(TABLES.demo, {"pk": s("pause"), "sk": s("deploy"), "expires_at": n((NOW + timedelta(minutes=10)).timestamp())}),
        "paused",
        "2026-12-01T12:10:00.000Z",
    ),
    "a live fault": (
        lambda w: w.put(TABLES.flags, {"flag": s("active"), "mode": s("bad_deploy"), "set_at": n(1), "expires_at": n(NOW.timestamp() + 100)}),
        "busy",
        None,
    ),
    "the investigation lock": (
        lambda w: w.put(TABLES.incidents, {"pk": s("global"), "sk": s("lock"), "expires_at": n(NOW.timestamp() + 100)}),
        "busy",
        None,
    ),
    "an open incident, alarming": (lambda w: w.put(TABLES.incidents, _state(None)), "busy", None),
    "an open incident, quiet": (
        lambda w: w.put(TABLES.incidents, _state("2026-12-01T11:58:00.000Z")),
        "busy",
        "2026-12-01T12:08:00.000Z",  # 10 quiet minutes on
    ),
    "this visitor's cooldown": (lambda w: _visitor(w, 1, NOW - timedelta(minutes=5)), "cooldown", "2026-12-01T12:15:00.000Z"),
    "this visitor's 3 today": (lambda w: _visitor(w, 3, NOW - timedelta(hours=2)), "visitor_day", "2026-12-02T00:00:00.000Z"),
    "today's 20": (lambda w: w.put(TABLES.demo, {"pk": s("count"), "sk": s(DAY), "n": n(20)}), "daily", "2026-12-02T00:00:00.000Z"),
    "the month's 200": (
        lambda w: w.put(TABLES.demo, {"pk": s("count"), "sk": s(MONTH), "n": n(200)}),
        "monthly",
        "2027-01-01T00:00:00.000Z",
    ),
}


@pytest.mark.parametrize(("setup", "reason", "retry_at"), list(REFUSALS.values()), ids=list(REFUSALS))
def test_each_limit_refuses_with_when_it_reopens_and_claims_nothing(setup: Any, reason: str, retry_at: str | None) -> None:
    w = World()
    setup(w)
    before = demo_writes(w)

    out = w.start()

    assert out.answer.model_dump() == {"ok": False, "reason": reason, "retry_at": retry_at, "injected": None}
    assert (out.used_today, out.notes) == (None, [])
    assert w.payloads == [] and demo_writes(w) == before


def test_the_limits_refuse_in_the_plans_order() -> None:
    w = World()
    for name in REFUSALS:
        if name != "this visitor's 3 today":  # the same visitor item as the cooldown's
            REFUSALS[name][0](w)
    seen = []
    for name in ("a manual pause", "a live fault", "this visitor's cooldown", "today's 20", "the month's 200"):
        seen.append(w.start().answer.reason)
        # Lift that limit, and every other of its reason, before the next start.
        reason = REFUSALS[name][1]
        for other, (_, why, _) in REFUSALS.items():
            if why == reason:
                _lift(w, other)
    seen.append(w.start().answer.reason)
    assert seen == ["paused", "busy", "cooldown", "daily", "monthly", "started"]


def _lift(w: World, name: str) -> None:
    db = w.db
    match name:
        case "a manual pause":
            db.remove(TABLES.demo, pk="pause", sk="manual")
        case "a deploy's pause":
            db.remove(TABLES.demo, pk="pause", sk="deploy")
        case "a live fault":
            db.items[TABLES.flags] = []
        case "the investigation lock":
            db.remove(TABLES.incidents, pk="global", sk="lock")
        case "an open incident, alarming" | "an open incident, quiet":
            db.remove(TABLES.incidents, pk="checkout-api", sk="state")
        case "this visitor's cooldown" | "this visitor's 3 today":
            db.remove(TABLES.demo, pk="visitor")
        case "today's 20":
            db.remove(TABLES.demo, pk="count", sk=DAY)
        case "the month's 200":
            db.remove(TABLES.demo, pk="count", sk=MONTH)


def test_an_ended_pause_fault_or_lock_doesnt_refuse() -> None:
    w = World()
    past = n(NOW.timestamp() - 1)
    w.put(TABLES.demo, {"pk": s("pause"), "sk": s("deploy"), "expires_at": past})
    w.put(TABLES.flags, {"flag": s("active"), "mode": s("bad_deploy"), "set_at": n(1), "expires_at": past})
    w.put(TABLES.incidents, {"pk": s("global"), "sk": s("lock"), "expires_at": past})
    _visitor(w, 2, NOW - timedelta(minutes=20))  # exactly cooled down, one left today

    assert w.start().answer.reason == "started"


def test_a_visitor_is_counted_by_address_and_another_isnt_refused_by_their_cooldown() -> None:
    w = World()
    assert w.start(viewer=ALICE).answer.reason == "started"
    w.now = NOW + timedelta(minutes=10)  # the fault is over (the incident isn't modeled here)

    assert w.start(viewer=ALICE).answer.retry_at == "2026-12-01T12:20:00.000Z"
    assert w.start(viewer=BOB).answer.reason == "started"
    assert (w.n(DAY), w.n(MONTH)) == (2, 2)


# --- races, and what fails ---------------------------------------------------------------------------


def test_two_breaks_racing_past_the_claim_start_one_fault_and_release_the_other() -> None:
    w = World()
    w.race = lambda: (setattr(w, "_alice", w.start("db_pool_exhaustion", ALICE)))
    out = w.start("bad_deploy", BOB)

    assert w._alice.answer.reason == "started"  # type: ignore[attr-defined]
    assert out.answer.model_dump() == {"ok": False, "reason": "busy", "retry_at": None, "injected": None}
    assert out.notes == ["controller_refused", "released"]
    assert (w.n(DAY), w.n(MONTH)) == (1, 1)  # Alice's only
    assert w.visitor(BOB)["n"] == {"N": "0"} and float(w.visitor(BOB)["last_at"]["N"]) == 0  # type: ignore[index]
    assert w.db.get(TABLES.flags, flag="active")["mode"] == s("db_pool_exhaustion")  # type: ignore[index]
    assert [p["action"] for p in w.payloads] == ["break", "break"]  # never a clear of the other's fault


def test_a_claim_that_loses_to_a_write_after_its_reads_is_refused_by_what_it_finds() -> None:
    w = World()
    w.db.before_transaction = lambda: w.put(TABLES.demo, {"pk": s("count"), "sk": s(DAY), "n": n(20)})
    out = w.start()

    assert (out.answer.reason, out.answer.retry_at, out.notes) == ("daily", "2026-12-02T00:00:00.000Z", ["claim_refused"])
    assert w.payloads == []


def test_a_claim_cancelled_with_nothing_found_on_rereading_answers_busy() -> None:
    w = World()

    def conflict() -> None:
        reasons = [{"Code": "TransactionConflict"}] + [{"Code": "None"}] * 6
        error = {"Error": {"Code": "TransactionCanceledException", "Message": "x"}, "CancellationReasons": reasons}
        raise ClientError(error, "TransactWriteItems")  # type: ignore[arg-type]

    w.db.before_transaction = conflict
    out = w.start()

    assert (out.answer.reason, out.notes) == ("busy", ["claim_refused"])
    assert w.payloads == [] and w.n(DAY) is None


def test_a_fault_set_without_its_burst_is_cleared_and_its_claim_released() -> None:
    w = World()
    w.burst_fails = True
    out = w.start()

    assert (out.answer.reason, out.notes) == ("busy", ["controller_refused", "burst_failed", "released"])
    assert [p["action"] for p in w.payloads] == ["break", "clear"]
    assert w.db.get(TABLES.flags, flag="active") is None
    assert (w.n(DAY), w.n(MONTH)) == (0, 0)


def test_a_release_that_fails_keeps_the_counts_one_over() -> None:
    w = World()

    def refuses(payload: dict[str, str]) -> dict[str, Any]:
        w.db.fail = "TransactWriteItems"  # the release's transaction
        return {"ok": False, "active": True, "mode": "db_pool_exhaustion", "error": "a fault is already active"}

    w.breaker._controller = refuses
    out = w.start()

    assert (out.answer.reason, out.notes) == ("busy", ["controller_refused", "release_failed"])
    assert (w.n(DAY), w.n(MONTH)) == (1, 1)


def test_a_controller_that_fails_keeps_the_claim_and_raises_to_the_handler() -> None:
    w = World()

    def fails(payload: dict[str, str]) -> dict[str, Any]:
        raise TimeoutError("the invoke timed out")

    w.breaker._controller = fails
    with pytest.raises(TimeoutError):
        w.start()
    assert (w.n(DAY), w.n(MONTH)) == (1, 1)  # the fault may have started: counted


def test_a_break_whose_record_fails_still_answers_started() -> None:
    w = World()
    w.salts.of(NOW)  # the day's salt is made already
    w.db.fail = "PutItem"
    out = w.start()

    assert (out.answer.reason, out.notes) == ("started", ["record_failed"])
    assert w.db.get(TABLES.demo, pk="break", sk="2026-12-01T12:00:00.000Z") is None


def test_a_missing_or_unreadable_viewer_address_starts_nothing() -> None:
    w = World()
    for viewer in (None, "", "not an address", 7):
        out = w.breaker.start("bad_deploy", viewer)
        assert (out.answer.reason, out.notes) == ("unavailable", ["no_viewer_address"])
    assert w.payloads == [] and w.db.items[TABLES.demo] == []


# --- the visitor's key ---------------------------------------------------------------------------------


def test_the_viewer_address_counts_ipv4_whole_and_ipv6_by_its_64() -> None:
    v4 = viewer_address(ALICE)
    assert v4 == b"4" + bytes([203, 0, 113, 7])
    assert viewer_address("::ffff:203.0.113.7") == v4  # IPv4 carried in IPv6
    same = {viewer_address("2001:db8:1:2::1"), viewer_address("2001:db8:1:2:aaaa:bbbb:cccc:dddd")}
    assert len(same) == 1 and same != {None}
    assert viewer_address("2001:db8:1:3::1") not in same
    assert viewer_address("ffff:ffff:ffff:ffff:ffff:ffff:255.255.255.255") is not None  # the longest form


@pytest.mark.parametrize(
    "value",
    [
        None,
        7,
        "",
        "203.0.113.7:443",  # CloudFront-Viewer-Address's form: not what the edge writes
        "[2001:db8::1]:443",
        "[2001:db8::1]",
        "203.0.113.7, 192.0.2.1",  # a forwarded list
        " 203.0.113.7",
        "203.0.113.7 ",
        "203.0.113.7.5",
        "203.0.113." + chr(0x663),
        "host",
        "x" * 46,
    ],
)
def test_an_address_in_any_other_form_counts_as_none(value: Any) -> None:
    assert viewer_address(value) is None


def test_the_key_is_an_hmac_under_the_days_salt() -> None:
    address = viewer_address(ALICE)
    assert address is not None
    key = visitor_id(SALT, address)
    assert len(key) == 32 and int(key, 16) >= 0
    assert visitor_id(bytes(32), address) != key and visitor_id(SALT, viewer_address(BOB)) != key  # type: ignore[arg-type]


def test_a_days_salt_is_made_once_shared_kept_two_days_and_new_the_next_day() -> None:
    db = FakeDynamoDB({})
    rng = random.Random(3)
    a, b = (Salts(db, TABLES.demo, rng.randbytes) for _ in range(2))

    first = a.of(NOW)
    assert b.of(NOW + timedelta(hours=5)) == first  # another instance reads it
    item = db.get(TABLES.demo, pk="salt", sk="day#2026-12-01")
    assert item is not None and float(item["expires_at"]["N"]) == datetime(2026, 12, 3, tzinfo=UTC).timestamp()
    assert a.of(NOW + timedelta(days=1)) != first


def test_two_instances_making_the_salt_at_once_both_use_the_one_written_first() -> None:
    db = FakeDynamoDB({})
    a = Salts(db, TABLES.demo, lambda size: b"a" * size)

    def b_random(size: int) -> bytes:
        a.of(NOW)  # the other instance writes first, between this one's read and its write
        return b"b" * size

    b = Salts(db, TABLES.demo, b_random)
    assert b.of(NOW) == b"a" * 32


def test_a_visitors_limits_apply_only_when_there_is_a_visitor() -> None:
    demo = limits.Demo(False, None, None, False, None, None, 0, 0)
    tired = limits.Visitor(used_today=3, last_at=NOW - timedelta(minutes=1))
    assert limits.refusal(demo, NOW) is None
    assert limits.refusal(demo, NOW, tired) == ("cooldown", NOW + timedelta(minutes=19))
