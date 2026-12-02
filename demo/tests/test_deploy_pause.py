"""deploy_pause.py: the deploy pauses breaks and waits out any live fault before its apply, then clears its pause.

On the fake tables with the real break function and the real controller
(test_breaks.World), so a pause is refused by the very code that refuses it
live, and a fault is the controller's own flag.
"""

import os
import re
import subprocess
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path

import deploy_pause
from fakes import TABLES, n, s
from policies import INFRA, block
from sentinelops_demo import documents
from test_breaks import BOB, NOW, World


class Clock:
    """The script's clock and sleep: a sleep moves the world's time on."""

    def __init__(self, world: World, during_sleep=None) -> None:  # type: ignore[no-untyped-def]
        self.world = world
        self.slept: list[float] = []
        self.during_sleep = during_sleep  # run once, at the first sleep's start

    def now(self) -> datetime:
        return self.world.now

    def sleep(self, seconds: float) -> None:
        if self.during_sleep is not None:
            hook, self.during_sleep = self.during_sleep, None
            hook()
        self.slept.append(seconds)
        self.world.now += timedelta(seconds=seconds)


def run(w: World, command: str, clock: Clock | None = None) -> tuple[int, list[str]]:
    clock = clock or Clock(w)
    said: list[str] = []
    code = deploy_pause.main([command], db=w.db, clock=clock.now, sleep=clock.sleep, say=said.append)
    return code, said


def pause_ends(w: World) -> datetime | None:
    item = w.db.get(TABLES.demo, pk="pause", sk="deploy")
    return None if item is None else datetime.fromtimestamp(float(item["expires_at"]["N"]), UTC)


def test_with_no_fault_it_waits_out_a_break_in_flight_then_pauses_15_minutes_from_the_apply() -> None:
    w = World()
    clock = Clock(w)
    code, said = run(w, "pause", clock)

    assert code == 0
    assert clock.slept == [25.0]
    after = NOW + timedelta(seconds=25)
    assert pause_ends(w) == after + timedelta(minutes=15)
    assert said == ["breaks paused until 12:15:00Z", "no fault live", "breaks paused until 12:15:25Z"]
    # The break function itself refuses, saying when it reopens.
    refused = w.start(viewer=BOB).answer
    assert (refused.ok, refused.reason, refused.retry_at) == (False, "paused", "2026-12-01T12:15:25.000Z")
    assert w.payloads == []


def test_a_live_fault_is_waited_out_to_its_end_and_its_mode_is_never_read_or_printed() -> None:
    w = World()
    assert w.start().answer.reason == "started"  # a visitor's bad_deploy at 12:00:00, ending 12:06:30
    w.now = NOW + timedelta(seconds=60)
    clock = Clock(w)
    reads: list[dict] = []  # type: ignore[type-arg]
    get_item = w.db.get_item
    w.db.get_item = lambda **p: reads.append(p) or get_item(**p)  # type: ignore[method-assign]

    code, said = run(w, "pause", clock)

    assert code == 0
    # The grace, then to the fault's end plus the flag cache's margin.
    assert clock.slept == [25.0, 310.0]
    assert said == [
        "breaks paused until 12:16:00Z",
        "a fault is live until 12:06:30Z: waiting",
        "no fault live",
        "breaks paused until 12:21:35Z",
    ]
    assert not any("bad_deploy" in line for line in said)
    flag_reads = [p for p in reads if p["TableName"] == TABLES.flags]
    assert flag_reads and all(p["ConsistentRead"] and list(p["ExpressionAttributeNames"].values()) == ["expires_at"] for p in flag_reads)


def test_a_break_that_claimed_just_before_the_pause_sets_its_fault_during_the_grace_and_is_waited_out() -> None:
    w = World()

    def late_fault() -> None:  # a break past its claim when the pause was written: its controller call lands now
        w.now += timedelta(seconds=3)
        w.ctrl.handle({"action": "break", "mode": "bad_deploy"})
        w.now -= timedelta(seconds=3)

    clock = Clock(w, during_sleep=late_fault)
    code, said = run(w, "pause", clock)

    assert code == 0
    assert clock.slept == [25.0, 393.0 - 25.0 + 5.0]
    assert said[1] == "a fault is live until 12:06:33Z: waiting"
    assert pause_ends(w) == NOW + timedelta(seconds=398, minutes=15)


def test_a_flag_past_its_end_not_yet_deleted_by_ttl_isnt_waited_for() -> None:
    w = World()
    w.put(TABLES.flags, {"flag": s("active"), "mode": s("bad_deploy"), "set_at": n(1), "expires_at": n(NOW.timestamp() - 1)})
    clock = Clock(w)
    assert run(w, "pause", clock)[0] == 0
    assert clock.slept == [25.0]


def test_a_fault_no_break_could_have_set_stops_the_deploy_before_the_apply_and_the_pause_ends_by_itself() -> None:
    for flag in (
        {"flag": s("active"), "mode": s("bad_deploy"), "set_at": n(1), "expires_at": n(NOW.timestamp() + 7200)},
        {"flag": s("active"), "mode": s("bad_deploy"), "set_at": n(1)},
    ):
        w = World()
        w.put(TABLES.flags, flag)
        clock = Clock(w)
        code, said = run(w, "pause", clock)

        assert code == 1
        assert said[-1].startswith("::error::") and "stopping before the apply" in said[-1]
        assert not any("bad_deploy" in line for line in said)
        # Written once, before the wait: no second write, so it ends 15 minutes after the first.
        assert pause_ends(w) == NOW + timedelta(minutes=15)
        assert clock.slept == [25.0]


def test_clear_lifts_the_deploys_pause_and_never_the_kill_switch() -> None:
    w = World()
    assert run(w, "pause")[0] == 0
    assert run(w, "clear") == (0, ["the deploy's pause cleared"])
    assert pause_ends(w) is None
    assert w.start().answer.reason == "started"

    w = World()
    w.put(TABLES.demo, {"pk": s("pause"), "sk": s("manual")})
    assert run(w, "pause")[0] == 0
    assert run(w, "clear")[0] == 0
    assert w.db.get(TABLES.demo, pk="pause", sk="manual") is not None
    assert w.start().answer.reason == "paused"
    # A second clear, or one with nothing to clear, is no error.
    assert run(w, "clear")[0] == 0


def test_an_aws_error_is_its_code_alone_and_fails_the_step() -> None:
    for operation, command in (("PutItem", "pause"), ("GetItem", "pause"), ("DeleteItem", "clear")):
        w = World()
        w.db.fail = operation
        code, said = run(w, command)
        assert code == 1
        assert said[-1] == "::error::DynamoDB ProvisionedThroughputExceededException"


def test_a_wrong_command_does_nothing() -> None:
    w = World()
    for argv in ([], ["pause", "clear"], ["unpause"]):
        said: list[str] = []
        assert deploy_pause.main(argv, db=w.db, say=said.append) == 2
        assert said == [deploy_pause.USAGE]
    assert w.db.calls == []


def test_its_numbers_and_names_are_the_stacks() -> None:
    assert (deploy_pause.DEMO_TABLE, deploy_pause.FLAGS_TABLE) == (TABLES.demo, TABLES.flags)
    flags = (INFRA / "checkout_data.tf").read_text(encoding="utf-8")
    assert f'"{TABLES.flags}"' in flags
    # The grace is the break function's timeout, so a call past its claim has ended.
    timeout = int(re.search(r"^  timeout = (\d+)$", block('resource "aws_lambda_function" "demo_break"'), re.M).group(1))  # type: ignore[union-attr]
    assert deploy_pause.IN_FLIGHT == timedelta(seconds=timeout)
    # The longest fault is the controller's: the read function's and the break function's own figure.
    assert deploy_pause.FAULT == documents.FAULT
    # The pause the script writes is the one both functions read.
    assert deploy_pause.PAUSE_KEY == {"pk": {"S": "pause"}, "sk": {"S": "deploy"}}


def test_it_runs_as_the_deploy_runs_it_a_plain_python_in_demo_with_no_test_paths() -> None:
    # pytest's pythonpath (., ../.githooks) is in this process, not the child's: an import only
    # the tests can see fails here, as it failed CI #60's pause step.
    env = {k: v for k, v in os.environ.items() if k != "PYTHONPATH"}
    done = subprocess.run([sys.executable, "deploy_pause.py"], cwd=Path(deploy_pause.__file__).parent, env=env, capture_output=True, text=True, timeout=60)
    assert (done.returncode, done.stdout.strip(), done.stderr) == (2, deploy_pause.USAGE, "")
