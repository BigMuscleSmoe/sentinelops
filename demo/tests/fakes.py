"""In-memory DynamoDB and CloudWatch for the read function's tests: every call checked against botocore's model of the API."""

import copy
import json
import re
from collections.abc import Iterable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import botocore.session
from botocore.exceptions import ClientError
from botocore.validate import validate_parameters

from sentinelops_demo.store import Tables

FIXTURE = Path(__file__).parent / "fixtures" / "items.json"
TABLES = Tables(incidents="sentinelops-incidents", trace="sentinelops-trace", flags="sentinelops-checkout-flags", demo="sentinelops-demo")
KEYS = {TABLES.incidents: ("pk", "sk"), TABLES.trace: ("pk", "sk"), TABLES.demo: ("pk", "sk"), TABLES.flags: ("flag",)}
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
