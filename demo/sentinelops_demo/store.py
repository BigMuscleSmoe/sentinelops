"""The tables the demo reads, as plain Python: every read here is read-only.

sentinelops-incidents, the trigger's (trigger/store.py):
    checkout-api  state                  triage's state (JSON): the latest incident, quiet_since
    checkout-api  change#<at>#<alarm>    one alarm change, its verdict, and the incident it fell in
    checkout-api  incident#<id>          one incident, its investigation, the flow's remediation map
    global        lock                   the investigation running, until it ends or expires
sentinelops-trace, the agent's and the flow's (sentinelops_core.trace): pk the incident, sk the step
sentinelops-checkout-flags, the fault controller's: flag=active, the live fault (mode, set_at,
    expires_at only: never its overrides, which are the fault's details)
sentinelops-demo, the break function's (evening 4 writes it; this layout is the two functions'
contract), pk and sk, TTL on expires_at:
    pause    manual            the kill switch: on while it's there
    pause    deploy            a deploy's pause: on until its expires_at (15 minutes)
    count    day#YYYY-MM-DD    n: the breaks started that UTC day
    count    month#YYYY-MM     n: that UTC month's
    break    <at>              mode, at, fault_ends_at: each break the demo started

The agent never reads the flags or demo tables (they hold the answer); this
function does, and shows it: the visitor sees what was injected.

Every read names its fields (a ProjectionExpression from the lists below), so
none can fetch an incident's record (record_gz) or anything else the page
doesn't show; demo/tests/test_projections.py pins each list. On the incidents
table IAM enforces it too: the read role may read only these fields there, and
only as a projection (infra/demo.tf, dynamodb:Attributes and dynamodb:Select).
"""

import json
import os
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from sentinelops_core import trace as fmt

SERVICE = "checkout-api"
# Each read's fields. The incidents table's are the read role's whole allowance there (infra/demo.tf).
STATE_FIELDS = ("state",)  # triage's state, as JSON; not its version
LOCK_FIELDS = ("expires_at",)
CHANGE_FIELDS = ("alarm", "state", "at", "incident")  # not the verdict
# What an incident's list and detail need: everything but the record (record_gz, up to ~30 KB each).
INCIDENT_FIELDS = (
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
TRACE_FIELDS = ("sk", "at", "event", "expires_at")  # an event, its key and time (sentinelops_core.trace.read)
TRACE_CHECK_FIELDS = ("pk", "expires_at")  # whether a first step is there and live
FAULT_FIELDS = ("mode", "set_at", "expires_at")  # never the flag's overrides, the fault's details
DEMO_FIELDS = ("sk", "n", "expires_at")  # a pause by its key, a count's n, the deploy pause's end
BREAK_FIELDS = ("mode", "at", "fault_ends_at")
BATCH_TRIES = 3


@dataclass(frozen=True)
class Tables:
    incidents: str
    trace: str
    flags: str
    demo: str

    @classmethod
    def from_env(cls, environ: Mapping[str, str] = os.environ) -> "Tables":
        return cls(
            incidents=environ["INCIDENTS_TABLE"],
            trace=environ[fmt.TABLE_ENV],
            flags=environ["FLAGS_TABLE"],
            demo=environ["DEMO_TABLE"],
        )


class Store:
    def __init__(self, client: Any, tables: Tables) -> None:
        self._db = client
        self._t = tables

    # --- the trigger's ---------------------------------------------------------------

    def service_state(self) -> dict[str, Any] | None:
        item = self._get(self._t.incidents, {"pk": SERVICE, "sk": "state"}, STATE_FIELDS)
        return None if item is None or "state" not in item else json.loads(item["state"])

    def lock(self) -> dict[str, Any] | None:
        return self._get(self._t.incidents, {"pk": "global", "sk": "lock"}, LOCK_FIELDS)

    def incident(self, incident_id: str) -> dict[str, Any] | None:
        return self._get(self._t.incidents, {"pk": SERVICE, "sk": f"incident#{incident_id}"}, INCIDENT_FIELDS)

    def incidents_since(self, since: datetime, page: int = 25) -> Iterable[dict[str, Any]]:
        """Each incident opened since then, newest first, a page at a time (read only as far as asked)."""
        request: dict[str, Any] = {
            "TableName": self._t.incidents,
            "KeyConditionExpression": "pk = :pk AND sk BETWEEN :lo AND :hi",
            "ExpressionAttributeValues": {
                ":pk": {"S": SERVICE},
                ":lo": {"S": f"incident#{SERVICE}-{since.astimezone(UTC):%Y%m%dT%H%M%SZ}"},
                ":hi": {"S": f"incident#{SERVICE}-~"},
            },
            **projection(INCIDENT_FIELDS),
            "ScanIndexForward": False,
            "Limit": page,
        }
        while True:
            found = self._db.query(**request)
            yield from (plain_item(item) for item in found.get("Items", []))
            if "LastEvaluatedKey" not in found:
                return
            request["ExclusiveStartKey"] = found["LastEvaluatedKey"]

    def changes(self, start: datetime, end: datetime) -> list[dict[str, Any]]:
        """The service's alarm changes from start to end, oldest first."""
        return self._query(
            self._t.incidents,
            "pk = :pk AND sk BETWEEN :lo AND :hi",
            {":pk": {"S": SERVICE}, ":lo": {"S": f"change#{fmt.iso(start)}"}, ":hi": {"S": f"change#{fmt.iso(end)}~"}},
            CHANGE_FIELDS,
        )

    # --- the trace ---------------------------------------------------------------------

    def with_trace(self, incident_ids: Iterable[str], now: datetime) -> set[str]:
        """Which of these incidents have a trace: a first agent step not yet expired (a BatchGetItem per 100).

        The agent's first step is a trace's oldest item, so it's the first the
        table's TTL deletes, and a read can still return an item past its
        expires_at until then.
        """
        ids = list(dict.fromkeys(incident_ids))
        found: set[str] = set()
        for start in range(0, len(ids), 100):
            keys = [{"pk": {"S": i}, "sk": {"S": fmt.agent_key(1)}} for i in ids[start : start + 100]]
            for item in self._batch(self._t.trace, keys, TRACE_CHECK_FIELDS):
                if _live(item, now):
                    found.add(item["pk"])
        return found

    def trace(self, incident_id: str, now: datetime) -> list[tuple[str, str, Any]]:
        """The incident's events in key order, (sk, at, event), each checked against its model; none if its first expired."""
        items = self._query(self._t.trace, "pk = :pk", {":pk": {"S": incident_id}}, TRACE_FIELDS, raw=True)
        kept = [item for item in items if _live(plain_item(item), now)]
        if not kept or kept[0]["sk"]["S"] != fmt.agent_key(1):
            return []
        return [fmt.read(item) for item in kept]

    # --- the fault and the demo's own --------------------------------------------------

    def fault(self) -> dict[str, Any] | None:
        """The controller's live fault: its mode and times only."""
        return self._get(self._t.flags, {"flag": "active"}, FAULT_FIELDS)

    def demo(self, day: str, month: str) -> dict[str, dict[str, Any]]:
        """The pause items and the day's and month's counts, by sk."""
        keys = [
            {"pk": {"S": pk}, "sk": {"S": sk}}
            for pk, sk in (("pause", "manual"), ("pause", "deploy"), ("count", f"day#{day}"), ("count", f"month#{month}"))
        ]
        return {item["sk"]: item for item in self._batch(self._t.demo, keys, DEMO_FIELDS)}

    def breaks(self, start: datetime, end: datetime) -> list[dict[str, Any]]:
        """The demo's breaks started from start to end, oldest first."""
        return self._query(
            self._t.demo,
            "pk = :pk AND sk BETWEEN :lo AND :hi",
            {":pk": {"S": "break"}, ":lo": {"S": fmt.iso(start)}, ":hi": {"S": fmt.iso(end)}},
            BREAK_FIELDS,
        )

    # --- DynamoDB: every read with its fields named --------------------------------------

    def _get(self, table: str, key: Mapping[str, str], fields: tuple[str, ...]) -> dict[str, Any] | None:
        request: dict[str, Any] = {"TableName": table, "Key": {k: {"S": v} for k, v in key.items()}, **projection(fields)}
        item = self._db.get_item(**request).get("Item")
        return None if item is None else plain_item(item)

    def _query(
        self, table: str, condition: str, values: dict[str, Any], fields: tuple[str, ...], raw: bool = False
    ) -> list[dict[str, Any]]:
        request: dict[str, Any] = {
            "TableName": table,
            "KeyConditionExpression": condition,
            "ExpressionAttributeValues": values,
            **projection(fields),
        }
        items: list[dict[str, Any]] = []
        while True:
            found = self._db.query(**request)
            items += found.get("Items", [])
            if "LastEvaluatedKey" not in found:
                return items if raw else [plain_item(item) for item in items]
            request["ExclusiveStartKey"] = found["LastEvaluatedKey"]

    def _batch(self, table: str, keys: list[dict[str, Any]], fields: tuple[str, ...]) -> list[dict[str, Any]]:
        request: dict[str, Any] = {"Keys": keys, **projection(fields)}
        items: list[dict[str, Any]] = []
        for _ in range(BATCH_TRIES):
            found = self._db.batch_get_item(RequestItems={table: request})
            items += found.get("Responses", {}).get(table, [])
            left = found.get("UnprocessedKeys", {}).get(table)
            if not left:
                return [plain_item(item) for item in items]
            request = left  # its Keys, with the projection and names DynamoDB hands back as sent
        raise RuntimeError("BatchGetItem left keys unprocessed")


def projection(fields: tuple[str, ...]) -> dict[str, Any]:
    """A read's ProjectionExpression: these fields only, each by a placeholder (some, like state, are reserved words)."""
    if not fields:
        raise ValueError("a read names its fields")
    names = {f"#f{i}": name for i, name in enumerate(fields)}
    return {"ProjectionExpression": ", ".join(names), "ExpressionAttributeNames": names}


def _live(item: Mapping[str, Any], now: datetime) -> bool:
    """Not past its TTL: the backfill's items have none."""
    expires = item.get("expires_at")
    return expires is None or expires > now.timestamp()


def plain_item(item: Mapping[str, Any]) -> dict[str, Any]:
    return {name: plain(value) for name, value in item.items()}


def plain(value: Mapping[str, Any]) -> Any:
    """A DynamoDB value as Python: numbers as int when whole, else float."""
    [(kind, inner)] = value.items()
    if kind == "N":
        number = float(inner)
        return int(number) if number.is_integer() and "." not in inner else number
    if kind in ("S", "BOOL", "B"):
        return inner
    if kind == "NULL":
        return None
    if kind == "L":
        return [plain(v) for v in inner]
    if kind == "M":
        return {k: plain(v) for k, v in inner.items()}
    if kind in ("SS", "NS"):
        return [plain({kind[0]: v}) for v in inner]
    raise ValueError(f"an attribute of type {kind}")
