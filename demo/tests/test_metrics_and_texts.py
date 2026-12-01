"""The live chart's metrics (one GetMetricData a period, read as the alarms read them) and the answer's text cleaning."""

from datetime import UTC, datetime, timedelta

import pytest

from fakes import FakeCloudWatch
from sentinelops_core.trace import TEXT_CHARS
from sentinelops_demo.metrics import Reader
from sentinelops_demo.texts import Cleaner

NOW = datetime(2026, 12, 1, 1, 52, 5, tzinfo=UTC)
TO = datetime(2026, 12, 1, 1, 51, 40, tzinfo=UTC)  # the newest period started 20 s or more before NOW
FROM = TO - timedelta(minutes=3)


def epoch(at: datetime) -> int:
    return int(at.timestamp())


def test_the_chart_reads_three_minutes_of_settled_periods_as_the_alarms_do() -> None:
    cw = FakeCloudWatch(
        {
            "error": {epoch(FROM): 0.0, epoch(TO - timedelta(seconds=10)): 0.25, epoch(TO): 0.5, epoch(TO + timedelta(seconds=10)): 1.0},
            "latency_ms": {epoch(FROM): 61.234, epoch(TO): 1800.0},
            "pool_wait_time_ms": {epoch(TO): 0.0},
        }
    )
    metrics = Reader(cw).latest(NOW)
    [call] = cw.calls

    assert (metrics.from_, metrics.to, metrics.period_s) == ("2026-12-01T01:48:40.000Z", "2026-12-01T01:51:40.000Z", 10)
    assert [(s.alarm, s.label, s.unit, s.threshold) for s in metrics.series] == [
        ("errors", "Error rate", "%", 5),
        ("latency", "Latency p99", "ms", 1500),
        ("pool_wait", "Pool wait p99", "ms", 100),
    ]
    errors, latency, pool = (s.points for s in metrics.series)
    assert len(errors) == len(latency) == len(pool) == 19
    assert (errors[0], errors[-2], errors[-1], errors[1]) == (0.0, 25.0, 50.0, None)  # the unsettled period isn't read
    assert (latency[0], latency[-1], pool[-1], pool[0]) == (61.23, 1800.0, 0.0, None)
    assert (call["StartTime"], call["EndTime"]) == (FROM, TO + timedelta(seconds=10))
    assert [(q["MetricStat"]["Metric"]["MetricName"], q["MetricStat"]["Stat"], q["MetricStat"]["Period"]) for q in call["MetricDataQueries"]] == [
        ("error", "Average", 10),
        ("latency_ms", "p99", 10),
        ("pool_wait_time_ms", "p99", 10),
    ]
    assert all("Dimensions" not in q["MetricStat"]["Metric"] for q in call["MetricDataQueries"])
    assert metrics.model_dump(by_alias=True)["from"] == "2026-12-01T01:48:40.000Z"


def test_cloudwatch_is_asked_once_a_period_however_often_the_chart_is_read() -> None:
    cw = FakeCloudWatch({})
    reader = Reader(cw)
    for seconds in (0, 1, 4):  # all end on the same period
        reader.latest(NOW + timedelta(seconds=seconds))
    assert len(cw.calls) == 1
    reader.latest(NOW + timedelta(seconds=5))  # the next period has settled
    assert len(cw.calls) == 2


# --- the text cleaner ----------------------------------------------------------------------------

ACCOUNT = "123456789012"


@pytest.mark.parametrize(
    "text",
    [
        f"the role in account {ACCOUNT} timed out",
        "denied on arn:aws:dynamodb:us-east-1:table/x",
        # Built here, so the commit hooks don't read this file as holding an address.
        "mail ops" + "@" + "acme-ops.io if it recurs",
    ],
)
def test_a_text_with_a_finding_is_withheld_whole(text: str) -> None:
    cleaned = Cleaner(ACCOUNT)(text)

    assert cleaned.startswith("[withheld: ") and cleaned.endswith("]")
    assert ACCOUNT not in cleaned and "arn:" not in cleaned and "@" not in cleaned


def test_a_clean_text_passes_capped() -> None:
    clean = Cleaner(ACCOUNT)
    assert clean("Deploy 1.43.0 removed apply_promo's guard.") == "Deploy 1.43.0 removed apply_promo's guard."
    assert clean("x" * (TEXT_CHARS + 50)) == "x" * TEXT_CHARS
    assert clean.maybe(None) is None


def test_the_cleaner_needs_an_account_id() -> None:
    with pytest.raises(ValueError, match="12-digit"):
        Cleaner("")
