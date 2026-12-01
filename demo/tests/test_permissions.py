"""Each function's role allows exactly the calls its code makes, item kind by item kind.

The functions run over the fake tables through a recorder that notes every
call as IAM evaluates it: the action (a transaction's items each as the
ConditionCheckItem, UpdateItem, or PutItem they are), the table, and the
partition key values (dynamodb:LeadingKeys). Every call must be allowed by a
statement of infra/demo.tf's policy for that function, and every statement's
actions and leading keys must be used: no grant the code doesn't need.
"""

from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any

import pytest

from fakes import KEYS, TABLES, FakeCloudWatch, FakeDynamoDB, recorded, s
from policies import Statement, policy, table_name
from sentinelops_demo import handler
from sentinelops_demo.breaks import Breaker, Salts
from sentinelops_demo.documents import RECORDED_RUN, Documents
from sentinelops_demo.metrics import Reader
from sentinelops_demo.store import Store
from sentinelops_demo.texts import Cleaner
from test_breaks import ALICE, BOB, NOW, SALT, World

Call = tuple[str, str, tuple[str, ...]]  # action, resource, partition key values
REFS = {
    TABLES.incidents: "aws_dynamodb_table.incidents.arn",
    TABLES.trace: "aws_dynamodb_table.trace.arn",
    TABLES.flags: "aws_dynamodb_table.checkout_flags.arn",
    TABLES.demo: "aws_dynamodb_table.demo.arn",
}
OPEN_1130 = "checkout-api-20261201T014954Z"  # open until 02:06:14Z: 10 quiet minutes from 01:56:14Z


class Recorder:
    """A DynamoDB client that notes each call as IAM sees it, then makes it. Any other call fails."""

    def __init__(self, db: FakeDynamoDB) -> None:
        self._db = db
        self.calls: list[Call] = []

    def _note(self, action: str, table: str, keys: list[dict[str, Any]]) -> None:
        name = KEYS[table][0]
        self.calls.append((f"dynamodb:{action}", REFS[table], tuple(sorted({k[name]["S"] for k in keys}))))

    def get_item(self, **params: Any) -> dict[str, Any]:
        self._note("GetItem", params["TableName"], [params["Key"]])
        return self._db.get_item(**params)

    def batch_get_item(self, **params: Any) -> dict[str, Any]:
        for table, request in params["RequestItems"].items():
            self._note("BatchGetItem", table, request["Keys"])
        return self._db.batch_get_item(**params)

    def query(self, **params: Any) -> dict[str, Any]:
        table = params["TableName"]
        assert params["KeyConditionExpression"].startswith(f"{KEYS[table][0]} = :pk")
        self._note("Query", table, [{KEYS[table][0]: params["ExpressionAttributeValues"][":pk"]}])
        return self._db.query(**params)

    def put_item(self, **params: Any) -> dict[str, Any]:
        self._note("PutItem", params["TableName"], [params["Item"]])
        return self._db.put_item(**params)

    def transact_write_items(self, **params: Any) -> dict[str, Any]:
        for entry in params["TransactItems"]:
            [(kind, body)] = entry.items()
            action = {"ConditionCheck": "ConditionCheckItem", "Update": "UpdateItem", "Put": "PutItem", "Delete": "DeleteItem"}[kind]
            self._note(action, body["TableName"], [body["Item"] if kind == "Put" else body["Key"]])
        return self._db.transact_write_items(**params)


class Metrics:
    def __init__(self, calls: list[Call]) -> None:
        self._cw = FakeCloudWatch({})
        self._calls = calls

    def get_metric_data(self, **params: Any) -> dict[str, Any]:
        self._calls.append(("cloudwatch:GetMetricData", '"*"', ()))
        return self._cw.get_metric_data(**params)


def disallowed(calls: list[Call], statements: list[Statement]) -> list[Call]:
    return sorted({c for c in calls if not any(st.allows(*c) for st in statements)})


def unused(calls: list[Call], statements: list[Statement], skip: set[str]) -> list[str]:
    """Each statement's action, and each leading key it names, that no call it allows uses."""
    found = []
    for st in statements:
        if st.sid in skip:
            continue
        mine = [c for c in calls if st.allows(*c)]
        found += [f"{st.sid}: {a}" for a in st.actions if not any(c[0] == a for c in mine)]
        used = {k for c in mine for k in c[2]}
        found += [f"{st.sid}: {k}" for k in st.leading_keys() if "*" not in k and k not in used]
    return found


# --- the read function ---------------------------------------------------------------------------


def read_calls() -> list[Call]:
    """Every route, while the 11-30 incident is open (so the metrics are read) and once it's long closed."""
    db = FakeDynamoDB(recorded())
    db.put(TABLES.demo, {"pk": s("break"), "sk": s("2026-11-26T18:35:50.391Z"), "mode": s("bad_deploy"),
                         "at": s("2026-11-26T18:35:50.391Z"), "fault_ends_at": s("2026-11-26T18:42:20.391Z")})  # fmt: skip
    rec = Recorder(db)
    calls = rec.calls
    for now in (datetime(2026, 12, 1, 2, 0, tzinfo=UTC), datetime(2026, 12, 20, 0, 0, tzinfo=UTC)):
        docs = Documents(Store(rec, TABLES), Reader(Metrics(calls)), Cleaner("000011112222"), lambda now=now: now)  # type: ignore[misc]
        for path in ("/api/live", "/api/incidents", f"/api/incidents/{RECORDED_RUN}", f"/api/incidents/{OPEN_1130}"):
            reply = handler.serve({"rawPath": path, "headers": {}, "requestContext": {"http": {"method": "GET"}}}, lambda docs=docs: docs)  # type: ignore[misc]
            assert reply["statusCode"] in (200, 404), (path, reply["statusCode"])
    return calls


def test_the_read_function_is_allowed_every_call_it_makes_and_granted_nothing_it_doesnt() -> None:
    calls = read_calls()
    statements = policy("demo_read")
    assert {c[0] for c in calls} == {
        "dynamodb:GetItem",
        "dynamodb:Query",
        "dynamodb:BatchGetItem",
        "cloudwatch:GetMetricData",
    }
    assert disallowed(calls, statements) == []
    assert unused(calls, statements, skip=set()) == []


def test_the_read_function_can_never_read_a_salt_or_a_visitor_or_write_anything() -> None:
    statements = policy("demo_read")
    demo = REFS[TABLES.demo]
    for kind in ("salt", "visitor"):
        for action in ("dynamodb:GetItem", "dynamodb:BatchGetItem", "dynamodb:Query"):
            assert not any(st.allows(action, demo, (kind,)) for st in statements), (action, kind)
        assert not any(st.allows("dynamodb:BatchGetItem", demo, ("pause", kind)) for st in statements)
    actions = {a for st in statements for a in st.actions}
    assert actions == {"dynamodb:GetItem", "dynamodb:Query", "dynamodb:BatchGetItem", "cloudwatch:GetMetricData"}
    # No key at all is refused too: the Null test.
    assert not any(st.allows("dynamodb:Query", demo, ()) for st in statements)


# --- the break function --------------------------------------------------------------------------


def recording(w: World) -> Recorder:
    """The world's breaker, made again over a recorder. The controller keeps the tables itself: its role's, not this one's."""
    rec = Recorder(w.db)
    w.salts = Salts(rec, TABLES.demo, lambda size: SALT)
    w.breaker = Breaker(rec, TABLES, Store(rec, TABLES), w.salts, w._controller, lambda: w.now)
    return rec


def started(w: World) -> None:
    assert w.start("bad_deploy", ALICE).answer.reason == "started"


def raced(w: World) -> None:
    w.race = lambda: w.ctrl.handle({"action": "break", "mode": "db_pool_exhaustion"})
    out = w.start("bad_deploy", BOB)
    assert (out.answer.reason, out.notes) == ("busy", ["controller_refused", "released"])


def burst_failed(w: World) -> None:
    w.burst_fails = True
    assert w.start().notes == ["controller_refused", "burst_failed", "released"]


def lost_claim(w: World) -> None:
    w.db.before_transaction = lambda: w.put(TABLES.demo, {"pk": s("count"), "sk": s(f"day#{NOW:%Y-%m-%d}"), "n": {"N": "20"}})
    assert w.start().answer.reason == "daily"


def paused(w: World) -> None:
    w.put(TABLES.demo, {"pk": s("pause"), "sk": s("manual")})
    assert w.start().answer.reason == "paused"


def salt_kept(w: World) -> None:
    w.put(TABLES.demo, {"pk": s("salt"), "sk": s(f"day#{NOW:%Y-%m-%d}"), "v": {"B": SALT}})
    assert w.start().answer.reason == "started"


SCENARIOS: list[Callable[[World], None]] = [started, raced, burst_failed, lost_claim, paused, salt_kept]


def break_calls() -> list[Call]:
    calls: list[Call] = []
    for scenario in SCENARIOS:
        w = World()
        rec = recording(w)
        scenario(w)
        calls += rec.calls
    return calls


def test_the_break_function_is_allowed_every_call_it_makes_and_granted_nothing_it_doesnt() -> None:
    calls = break_calls()
    statements = policy("demo_break")
    assert disallowed(calls, statements) == []
    assert unused(calls, statements, skip={"WriteOwnLogs", "AskTheController"}) == []


@pytest.mark.parametrize("scenario", SCENARIOS, ids=lambda f: f.__name__)
def test_each_break_path_is_allowed_on_its_own(scenario: Callable[[World], None]) -> None:
    w = World()
    rec = recording(w)
    scenario(w)
    assert rec.calls and disallowed(rec.calls, policy("demo_break")) == []


def test_the_break_function_writes_only_its_own_items_and_checks_the_rest() -> None:
    statements = policy("demo_break")
    writes = ("dynamodb:PutItem", "dynamodb:UpdateItem", "dynamodb:DeleteItem", "dynamodb:BatchWriteItem")
    refs = {REFS[TABLES.incidents]: ("checkout-api", "global"), REFS[TABLES.flags]: ("active",), REFS[TABLES.demo]: ("pause",)}
    for ref, keys in refs.items():
        for action in writes:
            for key in keys:
                assert not any(st.allows(action, ref, (key,)) for st in statements), (action, ref, key)
    # The trace and the deploy history are no business of its: nothing names them.
    assert not any(REFS[TABLES.trace] in st.resources for st in statements)
    assert {r for st in statements for r in st.resources} >= {"module.fault_controller.function_arn"}
    controller = next(st for st in statements if st.sid == "AskTheController")
    assert controller.actions == ("lambda:InvokeFunction",) and controller.resources == ("module.fault_controller.function_arn",)


def test_each_policy_names_the_tables_the_functions_read() -> None:
    assert {ref: table_name(ref) for ref in REFS.values()} == {
        REFS[TABLES.incidents]: TABLES.incidents,
        REFS[TABLES.trace]: TABLES.trace,
        REFS[TABLES.flags]: TABLES.flags,
        REFS[TABLES.demo]: TABLES.demo,
    }


def test_every_dynamodb_statement_names_its_leading_keys_and_requires_one() -> None:
    for name in ("demo_read", "demo_break"):
        for st in policy(name):
            if not any(a.startswith("dynamodb:") for a in st.actions):
                assert st.conditions == (), (name, st.sid)
                continue
            # A trace's key is an incident's ID: a prefix, not a fixed value.
            match = "ForAllValues:StringLike" if st.sid == "Traces" else "ForAllValues:StringEquals"
            assert [c.test for c in st.conditions] == [match, "Null"], (name, st.sid)
            assert st.conditions[1].values == ("false",), (name, st.sid)
            assert len(st.resources) == 1 and st.resources[0] in REFS.values(), (name, st.sid)
    # The one wildcard resource: GetMetricData, which takes no narrower one.
    wild = [st.sid for name in ("demo_read", "demo_break") for st in policy(name) if '"*"' in st.resources]
    assert wild == ["AlarmMetrics"]


def test_the_checker_refuses_a_call_outside_a_statements_keys_actions_or_tables() -> None:
    statements = policy("demo_break")
    demo = REFS[TABLES.demo]
    assert any(st.allows("dynamodb:UpdateItem", demo, ("count", "visitor")) for st in statements)
    assert not any(st.allows("dynamodb:UpdateItem", demo, ("count", "pause")) for st in statements)
    assert not any(st.allows("dynamodb:UpdateItem", REFS[TABLES.incidents], ("global",)) for st in statements)
    assert not any(st.allows("dynamodb:GetItem", demo, ("break",)) for st in statements)
    assert {c[0] for c in break_calls()} == {
        "dynamodb:BatchGetItem",
        "dynamodb:ConditionCheckItem",
        "dynamodb:GetItem",
        "dynamodb:PutItem",
        "dynamodb:UpdateItem",
    }
