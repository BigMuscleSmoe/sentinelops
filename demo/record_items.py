"""Record the read function's test items from the live tables: tests/fixtures/items.json.

    cd demo && uv run python record_items.py            # writes the fixture

Reads (never writes) three incidents: the recorded run (2026-11-26, PR #2 opened
and ready), the 2026-11-30 live break (the same fix, commented), and an earlier
answer with no trace (2026-11-14, no PR). For each: the incident item with the
fields the read function reads (never record_gz or the session ID), the alarm
changes in its hour, and its trace items as stored; and triage's state item.
Saves nothing if the commit hooks' scan finds anything in it (the account ID
comes from the profile's caller identity, never printed).
"""

import json
import sys
from datetime import timedelta
from pathlib import Path

import boto3

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / ".githooks"))
import commit_scan  # noqa: E402

from sentinelops_demo.incidents import MAX_OPEN, parse_time  # noqa: E402
from sentinelops_demo.store import INCIDENT_FIELDS, SERVICE  # noqa: E402

INCIDENTS = ("checkout-api-20261126T183624Z", "checkout-api-20261201T014954Z", "checkout-api-20261114T222905Z")
FIXTURE = Path(__file__).parent / "tests" / "fixtures" / "items.json"


def main() -> int:
    session = boto3.Session(profile_name="sentinelops", region_name="us-east-1")
    db = session.client("dynamodb")
    account = session.client("sts").get_caller_identity()["Account"]
    names = {f"#f{i}": name for i, name in enumerate(INCIDENT_FIELDS)}
    incidents: list[dict] = [
        db.get_item(
            TableName="sentinelops-incidents",
            Key={"pk": {"S": SERVICE}, "sk": {"S": "state"}},
        )["Item"]
    ]
    trace: list[dict] = []
    for incident_id in INCIDENTS:
        item = db.get_item(
            TableName="sentinelops-incidents",
            Key={"pk": {"S": SERVICE}, "sk": {"S": f"incident#{incident_id}"}},
            ProjectionExpression=", ".join(["pk", "sk", *names]),
            ExpressionAttributeNames=names,
        )["Item"]
        incidents.append(item)
        opened = parse_time(item["opened_at"]["S"])
        incidents += _query(
            db,
            "sentinelops-incidents",
            "pk = :pk AND sk BETWEEN :lo AND :hi",
            {
                ":pk": {"S": SERVICE},
                ":lo": {"S": f"change#{(opened - timedelta(minutes=1)).isoformat()[:19]}"},
                ":hi": {"S": f"change#{(opened + MAX_OPEN).isoformat()[:19]}~"},
            },
        )
        trace += _query(db, "sentinelops-trace", "pk = :pk", {":pk": {"S": incident_id}})
    text = json.dumps({"incidents": incidents, "trace": trace}, indent=1, sort_keys=True) + "\n"
    findings = commit_scan.scan_text("items.json", text, account)
    if findings:
        print(f"not saved: {len(findings)} findings, rules {sorted({f.rule for f in findings})}")
        return 1
    FIXTURE.parent.mkdir(parents=True, exist_ok=True)
    FIXTURE.write_text(text, encoding="utf-8", newline="\n")
    print(f"saved {FIXTURE.name}: {len(incidents)} incident-table items, {len(trace)} trace items, {len(text)} chars")
    return 0


def _query(db, table: str, condition: str, values: dict) -> list[dict]:
    request = {"TableName": table, "KeyConditionExpression": condition, "ExpressionAttributeValues": values}
    items: list[dict] = []
    while True:
        found = db.query(**request)
        items += found["Items"]
        if "LastEvaluatedKey" not in found:
            return items
        request["ExclusiveStartKey"] = found["LastEvaluatedKey"]


if __name__ == "__main__":
    raise SystemExit(main())
