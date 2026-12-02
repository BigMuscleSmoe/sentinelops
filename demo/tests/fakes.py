"""In-memory DynamoDB and CloudWatch for the demo functions' tests: every call checked against botocore's model of the API."""

import copy
import json
import random
import re
import sys
from collections.abc import Callable, Iterable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import botocore.session
from botocore.exceptions import ClientError
from botocore.validate import validate_parameters

from sentinelops_demo.store import Tables

FIXTURE = Path(__file__).parent / "fixtures" / "items.json"
TABLES = Tables(incidents="sentinelops-incidents", trace="sentinelops-trace", flags="sentinelops-checkout-flags", demo="sentinelops-demo")
HISTORY = "sentinelops-deploy-history"  # the controller's other table (infra/checkout_data.tf)
KEYS = {
    TABLES.incidents: ("pk", "sk"),
    TABLES.trace: ("pk", "sk"),
    TABLES.demo: ("pk", "sk"),
    TABLES.flags: ("flag",),
    HISTORY: ("service", "ts"),
}
CHECKOUT_API = Path(__file__).resolve().parents[2] / "services" / "checkout-api"
_SESSION = botocore.session.get_session()


def recorded() -> dict[str, list[dict[str, Any]]]:
    """The recorded items (record_items.py), by table."""
    found = json.loads(FIXTURE.read_text(encoding="utf-8"))
    return {TABLES.incidents: found["incidents"], TABLES.trace: found["trace"]}


def s(value: str) -> dict[str, str]:
    return {"S": value}


def n(value: float) -> dict[str, str]:
    return {"N": str(value)}


class FakeDynamoDB:
    def __init__(self, tables: dict[str, Iterable[dict[str, Any]]]) -> None:
        self.items = {name: [copy.deepcopy(i) for i in tables.get(name, [])] for name in KEYS}
        self.calls: list[tuple[str, str]] = []
        self.fail: str | None = None  # an operation to fail with a throttle
        self._model = _SESSION.get_service_model("dynamodb")

    def put(self, table: str, item: dict[str, Any]) -> None:
        keys = KEYS[table]
        self.items[table] = [i for i in self.items[table] if any(i[k] != item[k] for k in keys)] + [item]

    def remove(self, table: str, **key: str) -> None:
        self.items[table] = [i for i in self.items[table] if any(i[k] != {"S": v} for k, v in key.items())]

    def _check(self, operation: str, params: dict[str, Any], table: str) -> None:
        validate_parameters(params, self._model.operation_model(operation).input_shape)
        self.calls.append((operation, table))
        if self.fail == operation:
            raise ClientError({"Error": {"Code": "ProvisionedThroughputExceededException", "Message": "x"}}, operation)

    def get_item(self, **params: Any) -> dict[str, Any]:
        self._check("GetItem", params, params["TableName"])
        for item in self.items[params["TableName"]]:
            if all(item.get(k) == v for k, v in params["Key"].items()):
                return {"Item": _project(item, params)}
        return {}

    def query(self, **params: Any) -> dict[str, Any]:
        self._check("Query", params, params["TableName"])
        values = params["ExpressionAttributeValues"]
        condition = params["KeyConditionExpression"]
        found = re.fullmatch(r"pk = :pk( AND sk BETWEEN :lo AND :hi)?", condition)
        assert found, condition
        items = [i for i in self.items[params["TableName"]] if i["pk"] == values[":pk"]]
        if found[1]:
            items = [i for i in items if values[":lo"]["S"] <= i["sk"]["S"] <= values[":hi"]["S"]]
        items.sort(key=lambda i: i["sk"]["S"], reverse=not params.get("ScanIndexForward", True))
        start = params.get("ExclusiveStartKey")
        if start is not None:
            at = next(n for n, i in enumerate(items) if i["sk"] == start["sk"])
            items = items[at + 1 :]
        answer: dict[str, Any] = {}
        limit = params.get("Limit")
        if limit is not None and len(items) >= limit:
            # As DynamoDB does: a page of exactly Limit has a LastEvaluatedKey, even with nothing after it.
            items = items[:limit]
            answer["LastEvaluatedKey"] = {"pk": items[-1]["pk"], "sk": items[-1]["sk"]}
        answer["Items"] = [_project(i, params) for i in items]
        return answer

    def batch_get_item(self, **params: Any) -> dict[str, Any]:
        [(table, request)] = params["RequestItems"].items()
        self._check("BatchGetItem", params, table)
        assert len(request["Keys"]) <= 100
        found = []
        for key in request["Keys"]:
            for item in self.items[table]:
                if all(item.get(k) == v for k, v in key.items()):
                    found.append(_project(item, request))
        return {"Responses": {table: found}, "UnprocessedKeys": {}}

    # --- writes: the break function's ------------------------------------------------------

    def put_item(self, **params: Any) -> dict[str, Any]:
        table = params["TableName"]
        self._check("PutItem", params, table)
        item = params["Item"]
        _all_used(params)
        if "ConditionExpression" in params and not _holds(params, self._find(table, item)):
            raise ClientError({"Error": {"Code": "ConditionalCheckFailedException", "Message": "x"}}, "PutItem")
        self.put(table, copy.deepcopy(item))
        return {}

    def delete_item(self, **params: Any) -> dict[str, Any]:
        """Unconditional, as the deploy's pause clears its own item; a missing item is no error, as in DynamoDB."""
        table = params["TableName"]
        self._check("DeleteItem", params, table)
        assert "ConditionExpression" not in params
        key = params["Key"]
        self.items[table] = [i for i in self.items[table] if any(i.get(k) != key.get(k) for k in KEYS[table])]
        return {}

    def transact_write_items(self, **params: Any) -> dict[str, Any]:
        """All or nothing, as DynamoDB: each action's condition read before any write; one reason per action."""
        self._check("TransactWriteItems", params, "*")
        if self.before_transaction is not None:
            hook, self.before_transaction = self.before_transaction, None
            hook()  # another request's write, landing between this one's reads and its claim
        actions = params["TransactItems"]
        assert len(actions) <= 100
        reasons, writes = [], []
        for action in actions:
            [(kind, body)] = action.items()
            table = body["TableName"]
            key = body["Item"] if kind == "Put" else body["Key"]
            current = self._find(table, key)
            _all_used(body)
            ok = "ConditionExpression" not in body or _holds(body, current)
            reasons.append({"Code": "None"} if ok else {"Code": "ConditionalCheckFailed", "Message": "x"})
            writes.append((kind, table, body, current))
        if any(r["Code"] != "None" for r in reasons):
            raise ClientError(
                {"Error": {"Code": "TransactionCanceledException", "Message": "x"}, "CancellationReasons": reasons},
                "TransactWriteItems",
            )
        for kind, table, body, current in writes:
            if kind == "Put":
                self.put(table, copy.deepcopy(body["Item"]))
            elif kind == "Update":
                self.put(table, _update(body, current))
            elif kind == "Delete":
                key = body["Key"]
                self.items[table] = [i for i in self.items[table] if any(i.get(k) != key.get(k) for k in KEYS[table])]
        return {}

    before_transaction: Any = None  # a callable run once, just before the next transaction

    def _find(self, table: str, key: dict[str, Any]) -> dict[str, Any] | None:
        names = KEYS[table]
        return next((i for i in self.items[table] if all(i.get(k) == key.get(k) for k in names)), None)

    def get(self, table: str, **key: str) -> dict[str, Any] | None:
        return self._find(table, {k: {"S": v} for k, v in key.items()})


# --- the condition and update expressions the break function writes -------------------------
#
# A small evaluator for exactly that grammar, so the claims' conditions are tested
# for what DynamoDB does with them, not assumed:
#   condition := and (OR and)* ; and := atom (AND atom)*
#   atom      := ( condition ) | attribute_not_exists(#a) | operand op operand
#   update    := SET #a = value (, #a = value)* ; value := operand ((+|-) operand)?
#   operand   := #a | :v | if_not_exists(#a, :v)
# A comparison with a missing attribute, or of an N with an S, is false, as in DynamoDB.

_TOKEN = re.compile(r"\s*(#\w+|:\w+|attribute_not_exists|if_not_exists|AND|OR|SET|<=|>=|<>|[=<>(),+-])")


def _tokens(expression: str) -> list[str]:
    found, at = [], 0
    while at < len(expression.rstrip()):
        match = _TOKEN.match(expression, at)
        assert match, f"the fake doesn't read {expression[at:]!r}"
        found.append(match[1])
        at = match.end()
    return found


class _Expr:
    def __init__(self, params: dict[str, Any], item: dict[str, Any] | None, expression: str) -> None:
        self.names = params.get("ExpressionAttributeNames", {})
        self.values = params.get("ExpressionAttributeValues", {})
        self.item = item or {}
        self.tokens = _tokens(expression)
        self.at = 0

    def peek(self) -> str | None:
        return self.tokens[self.at] if self.at < len(self.tokens) else None

    def take(self, expected: str | None = None) -> str:
        token = self.tokens[self.at]
        assert expected is None or token == expected, (token, expected)
        self.at += 1
        return token

    def condition(self) -> bool:
        result = self.conjunction()
        while self.peek() == "OR":
            self.take()
            result = self.conjunction() or result
        return result

    def conjunction(self) -> bool:
        result = self.atom()
        while self.peek() == "AND":
            self.take()
            result = self.atom() and result
        return result

    def atom(self) -> bool:
        if self.peek() == "(":
            self.take("(")
            result = self.condition()
            self.take(")")
            return result
        if self.peek() == "attribute_not_exists":
            self.take()
            self.take("(")
            name = self.names[self.take()]
            self.take(")")
            return name not in self.item
        left = self.operand()
        op = self.take()
        right = self.operand()
        return _compare(left, op, right)

    def operand(self) -> dict[str, Any] | None:
        token = self.take()
        if token == "if_not_exists":
            self.take("(")
            name = self.names[self.take()]
            self.take(",")
            default = self.values[self.take()]
            self.take(")")
            return self.item.get(name, default)
        if token.startswith("#"):
            return self.item.get(self.names[token])
        return self.values[token]

    def value(self) -> dict[str, Any]:
        left = self.operand()
        if self.peek() in ("+", "-"):
            sign = 1 if self.take() == "+" else -1
            right = self.operand()
            assert left is not None and right is not None and "N" in left and "N" in right
            total = float(left["N"]) + sign * float(right["N"])
            return {"N": str(int(total)) if total.is_integer() else str(total)}
        assert left is not None
        return left


def _compare(left: dict[str, Any] | None, op: str, right: dict[str, Any] | None) -> bool:
    if left is None or right is None or left.keys() != right.keys():
        return False
    [kind] = left
    a, b = (float(left["N"]), float(right["N"])) if kind == "N" else (left[kind], right[kind])
    return {"=": a == b, "<>": a != b, "<": a < b, "<=": a <= b, ">": a > b, ">=": a >= b}[op]


def _all_used(params: dict[str, Any]) -> None:
    """As DynamoDB refuses them (ValidationException): an empty map, or a name or value no expression uses."""
    used = set()
    for field in ("ConditionExpression", "UpdateExpression", "ProjectionExpression"):
        if field in params:
            used |= set(re.findall(r"[#:]\w+", params[field]))
    for field in ("ExpressionAttributeNames", "ExpressionAttributeValues"):
        if field in params:
            assert params[field], f"{field} is empty"
            unused = set(params[field]) - used
            assert not unused, f"{field} has unused {sorted(unused)}"


def _holds(params: dict[str, Any], item: dict[str, Any] | None) -> bool:
    expr = _Expr(params, item, params["ConditionExpression"])
    result = expr.condition()
    assert expr.peek() is None, "the condition wasn't read to its end"
    return result


def _update(params: dict[str, Any], item: dict[str, Any] | None) -> dict[str, Any]:
    updated = copy.deepcopy(item) if item is not None else copy.deepcopy(params["Key"])
    expr = _Expr(params, item, params["UpdateExpression"])
    expr.take("SET")
    while True:
        name = expr.names[expr.take()]
        expr.take("=")
        updated[name] = expr.value()
        if expr.peek() != ",":
            break
        expr.take(",")
    assert expr.peek() is None, "the update wasn't read to its end"
    return updated


def _project(item: dict[str, Any], params: dict[str, Any]) -> dict[str, Any]:
    expression = params.get("ProjectionExpression")
    if expression is None:
        return copy.deepcopy(item)
    names = params.get("ExpressionAttributeNames", {})
    wanted = {names.get(p.strip(), p.strip()) for p in expression.split(",")}
    return {k: copy.deepcopy(v) for k, v in item.items() if k in wanted}


class FakeCloudWatch:
    """GetMetricData over fixed values: {metric: {epoch second: value}}."""

    def __init__(self, values: dict[str, dict[int, float]]) -> None:
        self.values = values
        self.calls: list[dict[str, Any]] = []
        self.fail = False
        self._model = _SESSION.get_service_model("cloudwatch")

    def get_metric_data(self, **params: Any) -> dict[str, Any]:
        validate_parameters(params, self._model.operation_model("GetMetricData").input_shape)
        self.calls.append(params)
        if self.fail:
            raise ClientError({"Error": {"Code": "Throttling", "Message": "x"}}, "GetMetricData")
        start, end = params["StartTime"].timestamp(), params["EndTime"].timestamp()
        results = []
        for query in params["MetricDataQueries"]:
            metric = query["MetricStat"]["Metric"]["MetricName"]
            points = sorted((t, v) for t, v in self.values.get(metric, {}).items() if start <= t < end)
            results.append(
                {
                    "Id": query["Id"],
                    # As boto3 gives them here: aware datetimes, not in UTC.
                    "Timestamps": [datetime.fromtimestamp(t, UTC).astimezone() for t, _ in points],
                    "Values": [v for _, v in points],
                    "StatusCode": "Complete",
                }
            )
        return {"MetricDataResults": results}


def real_controller(db: FakeDynamoDB, clock: Callable[[], datetime], start_burst: Callable[[], None] = lambda: None) -> Any:
    """The fault controller itself (controller/actions.py) over the fake tables: the break function's other side."""
    sys.path.insert(0, str(CHECKOUT_API))
    try:
        from controller.actions import FaultController
    finally:
        sys.path.remove(str(CHECKOUT_API))
    return FaultController(db, TABLES.flags, HISTORY, lambda: clock().timestamp(), random.Random(7), start_burst)
