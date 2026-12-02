"""The deploy's pause (BUILD_PLAN.md, Phase 5 plan, "Deploys"): no visitor's break during a deploy.

A visitor's bad_deploy makes checkout-api's /health report 1.43.0 while its
fault lasts, which fails the deploy's smoke test. The deploy job runs, from
demo/, with its own credentials:

    uv run --locked python deploy_pause.py pause    just before the apply
    uv run --locked python deploy_pause.py clear    as its last step

pause writes the demo table's pause/deploy item. The break function refuses
while it's live ("paused": limits.py, and the claim's transaction checks it),
so no claim succeeds once it's written. A break that claimed just before may
still be calling the controller, so pause waits the break function's timeout
for any such call to end, then reads the controller's flag (consistently) and
waits out a live fault: to its end, plus checkout-api's flag cache. Any fault
a break set by then ends within 390 s of the wait's start; one ending later
isn't a visitor's, so the step fails, before the apply. Once no fault is live
it writes the pause again, ending 15 minutes on, so the apply and the smoke
tests fit inside it. A failed or cancelled job leaves the pause to end by
itself.

clear deletes pause/deploy alone; the kill switch (pause/manual) is never
touched. Both print times only, never the fault's mode (the Actions log is
public), and an AWS error by its code alone.
"""

import math
import os
import sys
import time
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Any

from botocore.exceptions import ClientError

# Only the store, not documents: the deploy runs this with a plain python, and
# documents imports the commit hooks' commit_scan, which only pytest's path and
# the functions' package hold (a test runs it as the deploy does).
from sentinelops_demo.store import projection

DEMO_TABLE = "sentinelops-demo"
FLAGS_TABLE = "sentinelops-checkout-flags"
PAUSE_KEY = {"pk": {"S": "pause"}, "sk": {"S": "deploy"}}
FLAG_KEY = {"flag": {"S": "active"}}

FAULT = timedelta(seconds=390)  # the controller's fault life: documents.FAULT (a test pins them equal)
LENGTH = timedelta(minutes=15)  # a pause's life from each write
IN_FLIGHT = timedelta(seconds=25)  # the break function's timeout (infra/demo.tf): a call past its claim has ended by then
FLAG_CACHE = timedelta(seconds=5)  # checkout-api reads the flag through a 2 s cache
SKEW = timedelta(seconds=10)  # the controller's clock against the runner's

USAGE = "usage: deploy_pause.py pause|clear"


class Stop(Exception):
    """A reason to stop the deploy before its apply."""


def _t(at: datetime) -> str:
    return f"{at:%H:%M:%S}Z"


def write_pause(db: Any, now: datetime) -> datetime:
    """Pause breaks until LENGTH from now (whole seconds, as TTL wants); the end."""
    ends = math.ceil((now + LENGTH).timestamp())
    db.put_item(TableName=DEMO_TABLE, Item={**PAUSE_KEY, "expires_at": {"N": str(ends)}})
    return datetime.fromtimestamp(ends, UTC)


def fault_ends(db: Any) -> datetime | None:
    """The controller's fault's end, read consistently; None if there's no flag. Its mode is never read."""
    item = db.get_item(TableName=FLAGS_TABLE, Key=FLAG_KEY, ConsistentRead=True, **projection(("expires_at",))).get("Item")
    if item is None:
        return None
    value = item.get("expires_at", {}).get("N")
    if value is None:
        raise Stop("the fault flag has no end: not a visitor's; stopping before the apply")
    return datetime.fromtimestamp(float(value), UTC)


def pause(db: Any, clock: Callable[[], datetime], sleep: Callable[[float], None], say: Callable[[str], None]) -> None:
    say(f"breaks paused until {_t(write_pause(db, clock()))}")
    sleep(IN_FLIGHT.total_seconds())
    limit = clock() + FAULT + SKEW
    while True:
        now = clock()
        ends = fault_ends(db)
        if ends is None or ends <= now:
            break
        if ends > limit:
            raise Stop(f"a fault lasts until {_t(ends)}, past any break's: not a visitor's; stopping before the apply")
        say(f"a fault is live until {_t(ends)}: waiting")
        sleep(max(0.0, (ends + FLAG_CACHE - now).total_seconds()))
    say("no fault live")
    say(f"breaks paused until {_t(write_pause(db, clock()))}")


def clear(db: Any, say: Callable[[str], None]) -> None:
    db.delete_item(TableName=DEMO_TABLE, Key=PAUSE_KEY)
    say("the deploy's pause cleared")


def main(
    argv: list[str] | None = None,
    db: Any = None,
    clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    sleep: Callable[[float], None] = time.sleep,
    say: Callable[[str], None] = lambda line: print(line, flush=True),
) -> int:
    args = sys.argv[1:] if argv is None else argv
    if args not in (["pause"], ["clear"]):
        say(USAGE)
        return 2
    if db is None:
        import boto3

        db = boto3.client("dynamodb", region_name=os.environ.get("AWS_REGION", "us-east-1"))
    failure = None
    try:
        if args == ["pause"]:
            pause(db, clock, sleep, say)
        else:
            clear(db, say)
    except Stop as e:
        failure = str(e)
    except ClientError as e:
        # The code alone: a message can name an ARN.
        failure = f"DynamoDB {e.response.get('Error', {}).get('Code', 'error')}"
    if failure is not None:
        say(f"::error::{failure}")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
