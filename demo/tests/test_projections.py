"""Every DynamoDB read the read function makes names its fields, and on the incidents table IAM allows no others.

The user's addition (2026-12-01; BUILD_PLAN.md, "Phase 5, evening 5"): each
GetItem, Query, and BatchGetItem, through store.Store, carries a
ProjectionExpression with a fixed list, pinned here read by read, so none can
fetch an incident's record (record_gz) or any field not on its list. Run over
test_permissions.py's recorder, on every route, while an incident is open and
once it's long closed.

The lists are written out here, not imported, so changing one in store.py
fails until it's changed here on purpose. The read role's incidents fields in
infra/demo.tf must be exactly the keys and what these reads name there, so a
read of record_gz is refused by IAM too, even from changed code; the same for
the break function's reads of triage's state and the lock.
"""

from typing import Any

import pytest

from fakes import TABLES
from policies import policy
from sentinelops_demo import store
from test_permissions import REFS, Call, break_calls, read_calls, read_fields, read_recorder

INCIDENT = (
    "incident",
    "opened_at",
    "opened_by",
    "status",
    "hypothesis",
    "invoked_at",
    "seconds",
    "tool_calls",
    "model_calls",
    "input_tokens",
    "cost_usd",
    "handoff",
    "handoff_at",
    "remediation",
)
# (operation, table, which read): the fields it names, in order.
PINNED: dict[tuple[str, str, str], tuple[str, ...]] = {
    ("GetItem", TABLES.incidents, "state"): ("state",),
    ("GetItem", TABLES.incidents, "lock"): ("expires_at",),
    ("GetItem", TABLES.incidents, "incident"): INCIDENT,
    ("Query", TABLES.incidents, "incident"): INCIDENT,
    ("Query", TABLES.incidents, "change"): ("alarm", "state", "at", "incident"),
    ("Query", TABLES.trace, "events"): ("sk", "at", "event", "expires_at"),
    ("BatchGetItem", TABLES.trace, "first step"): ("pk", "expires_at"),
    ("GetItem", TABLES.flags, "flag"): ("mode", "set_at", "expires_at"),
    ("BatchGetItem", TABLES.demo, "pauses and counts"): ("sk", "n", "expires_at"),
    ("Query", TABLES.demo, "breaks"): ("mode", "at", "fault_ends_at"),
}
KEY_FIELDS = {"pk", "sk"}


def which(operation: str, table: str, params: dict[str, Any]) -> str:
    """Which of the store's reads this is, by its table and keys."""
    if table == TABLES.incidents:
        if operation == "GetItem":
            return str(params["Key"]["sk"]["S"]).split("#")[0]
        return str(params["ExpressionAttributeValues"][":lo"]["S"]).split("#")[0]
    if table == TABLES.trace:
        return "events" if operation == "Query" else "first step"
    if table == TABLES.flags:
        return "flag"
    return "pauses and counts" if operation == "BatchGetItem" else "breaks"


def projected(params: dict[str, Any]) -> tuple[str, ...]:
    """The fields a ProjectionExpression names, in order, each placeholder resolved."""
    names = params["ExpressionAttributeNames"]
    return tuple(names.get(p.strip(), p.strip()) for p in params["ProjectionExpression"].split(","))


@pytest.fixture(scope="module")
def reads() -> list[tuple[str, str, dict[str, Any]]]:
    return read_recorder().reads


def test_every_read_names_its_fields_as_pinned(reads: list[tuple[str, str, dict[str, Any]]]) -> None:
    seen = set()
    for operation, table, params in reads:
        read = (operation, table, which(operation, table, params))
        assert read in PINNED, f"a read not pinned here: {read}"
        assert "ProjectionExpression" in params, f"{read} reads whole items"
        # No other way to widen a read: no Select, no legacy AttributesToGet.
        assert not {"Select", "AttributesToGet"} & set(params), read
        assert projected(params) == PINNED[read], read
        seen.add(read)
    # Every pinned read is made on some route, so none is pinned and never checked.
    assert seen == set(PINNED)


def test_no_read_names_an_incidents_record(reads: list[tuple[str, str, dict[str, Any]]]) -> None:
    assert all("record_gz" not in read_fields(params) for _, _, params in reads)
    assert all("record_gz" not in fields for fields in PINNED.values())
    with pytest.raises(ValueError):
        store.projection(())


def incident_fields(calls: list[Call]) -> set[str]:
    """What these calls' reads of the incidents table name, the keys their conditions use included."""
    return {a for c in calls if c.resource == REFS[TABLES.incidents] and c.select for a in c.attributes}


def statement(name: str, sid: str) -> Any:
    return next(st for st in policy(name) if st.sid == sid)


def test_the_read_roles_incident_fields_are_exactly_what_its_reads_name() -> None:
    allowed = statement("demo_read", "TriageAndIncidents").condition("dynamodb:Attributes")
    assert len(set(allowed)) == len(allowed)
    assert set(allowed) == KEY_FIELDS | incident_fields(read_calls())
    assert "record_gz" not in allowed


def test_the_break_roles_incident_fields_are_exactly_what_its_reads_name() -> None:
    allowed = statement("demo_break", "TriageAndLock").condition("dynamodb:Attributes")
    assert set(allowed) == KEY_FIELDS | incident_fields(break_calls()) == {"pk", "sk", "state", "expires_at"}


@pytest.mark.parametrize("name, sid", [("demo_read", "TriageAndIncidents"), ("demo_break", "TriageAndLock")])
def test_iam_refuses_an_incidents_record_whole_or_named(name: str, sid: str) -> None:
    """As measured live 2026-12-01 (BUILD_LOG.md): the reads the probe refused are refused here, and a projected read passes."""
    st = statement(name, sid)
    incidents = REFS[TABLES.incidents]
    incident = ("checkout-api",)
    allowed = st.condition("dynamodb:Attributes")
    assert st.allows("dynamodb:GetItem", incidents, incident, ("pk", "sk", "state"), "SPECIFIC_ATTRIBUTES")
    # Whole: no projection, so ALL_ATTRIBUTES, whatever the fields.
    assert not st.allows("dynamodb:GetItem", incidents, incident, ("pk", "sk"), "ALL_ATTRIBUTES")
    assert not st.allows("dynamodb:GetItem", incidents, incident, (), "ALL_ATTRIBUTES")
    # Named: alone, beside allowed fields, or in a filter.
    assert not st.allows("dynamodb:GetItem", incidents, incident, ("record_gz",), "SPECIFIC_ATTRIBUTES")
    assert not st.allows("dynamodb:GetItem", incidents, incident, (*allowed, "record_gz"), "SPECIFIC_ATTRIBUTES")
    # A count, or no Select at all.
    assert not st.allows("dynamodb:GetItem", incidents, incident, ("pk",), "COUNT")
    assert not st.allows("dynamodb:GetItem", incidents, incident, ("pk",), "")
    if "dynamodb:Query" in st.actions:
        assert st.allows("dynamodb:Query", incidents, incident, ("pk", "sk", *INCIDENT), "SPECIFIC_ATTRIBUTES")
        assert not st.allows("dynamodb:Query", incidents, incident, ("pk", "sk"), "ALL_ATTRIBUTES")
        assert not st.allows("dynamodb:Query", incidents, incident, ("pk", "sk", "record_gz", *INCIDENT), "SPECIFIC_ATTRIBUTES")


def test_the_recorder_reads_fields_as_iam_does() -> None:
    """Its parse of the forms the store writes: placeholders resolved, values and words dropped."""
    query = {
        "KeyConditionExpression": "pk = :pk AND sk BETWEEN :lo AND :hi",
        "ProjectionExpression": "#f0, #f1",
        "ExpressionAttributeNames": {"#f0": "state", "#f1": "at"},
        "FilterExpression": "attribute_exists(record_gz)",
    }
    assert read_fields(query) == ("at", "pk", "record_gz", "sk", "state")
    assert read_fields({"Key": {}}) == ()
