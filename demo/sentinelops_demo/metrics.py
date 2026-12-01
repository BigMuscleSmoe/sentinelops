"""The three alarms' metrics over the last 3 minutes at 10 s, while a break is live: one GetMetricData a period.

Each series reads its metric as its alarm does (alarms.py). A period counts once
it has settled: checkout-api's metrics land 2 to 17 s after a request, so the
newest shown period started at least SETTLE_S ago. The answer is kept for the
period it ends on, so a warm function asks CloudWatch at most once per 10 s
however often it's read: 3 metrics a call, about $0.003 a break.
"""

from datetime import UTC, datetime, timedelta
from typing import Any

from . import alarms as al
from .contract import Metrics, Series

SETTLE_S = 20
WINDOW = timedelta(minutes=3)
PERIOD = timedelta(seconds=al.PERIOD_S)


def newest_period(now: datetime) -> datetime:
    """The start of the newest settled period."""
    settled = int(now.timestamp()) - SETTLE_S
    return datetime.fromtimestamp(settled - settled % al.PERIOD_S, UTC)


class Reader:
    def __init__(self, client: Any) -> None:
        self._cw = client
        self._kept: tuple[datetime, Metrics] | None = None

    def latest(self, now: datetime) -> Metrics:
        to = newest_period(now)
        if self._kept is not None and self._kept[0] == to:
            return self._kept[1]
        start = to - WINDOW
        values = self._read(start, to + PERIOD)
        periods = [start + PERIOD * i for i in range(int(WINDOW / PERIOD) + 1)]
        metrics = Metrics(
            period_s=al.PERIOD_S,
            from_=_iso(start),
            to=_iso(to),
            series=[
                Series(
                    alarm=alarm.key,
                    label=alarm.series,
                    unit=alarm.unit,
                    threshold=alarm.chart_threshold,
                    points=[
                        None if (v := values[alarm.key].get(at)) is None else round(v * alarm.scale, 2) for at in periods
                    ],
                )
                for alarm in al.ALARMS
            ],
        )
        self._kept = (to, metrics)
        return metrics

    def _read(self, start: datetime, end: datetime) -> dict[str, dict[datetime, float]]:
        request: dict[str, Any] = {
            "MetricDataQueries": [
                {
                    "Id": alarm.key,
                    "MetricStat": {
                        "Metric": {"Namespace": al.NAMESPACE, "MetricName": alarm.metric},
                        "Period": al.PERIOD_S,
                        "Stat": alarm.statistic,
                    },
                    "ReturnData": True,
                }
                for alarm in al.ALARMS
            ],
            # Both on period boundaries: a period running past an unaligned end is dropped.
            "StartTime": start,
            "EndTime": end,
            "ScanBy": "TimestampAscending",
        }
        values: dict[str, dict[datetime, float]] = {alarm.key: {} for alarm in al.ALARMS}
        while True:
            found = self._cw.get_metric_data(**request)
            for result in found.get("MetricDataResults", []):
                kept = values.get(result.get("Id"))
                if kept is None:
                    continue
                for at, value in zip(result.get("Timestamps", []), result.get("Values", []), strict=False):
                    # boto3 here gives CloudWatch's times in local time.
                    kept[at.astimezone(UTC)] = float(value)
            if not found.get("NextToken"):
                return values
            request["NextToken"] = found["NextToken"]


def _iso(at: datetime) -> str:
    return at.strftime("%Y-%m-%dT%H:%M:%S.000Z")
