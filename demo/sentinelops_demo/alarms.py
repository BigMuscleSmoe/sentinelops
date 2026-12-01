"""checkout-api's three alarms, as the page names them: infra/checkout_alarms.tf's, which a test ties these to."""

from dataclasses import dataclass
from typing import Literal

from sentinelops_core.trace import AlarmKey

NAMESPACE = "checkout-api"  # the EMF namespace, no dimensions
PERIOD_S = 10


@dataclass(frozen=True)
class Alarm:
    key: AlarmKey
    name: str  # the CloudWatch alarm's
    metric: str  # the EMF metric it watches
    statistic: str  # as the alarm reads it: "Average" or "p99"
    threshold: float  # the alarm's, in the metric's own unit
    label: str  # the timeline's: "Errors over 5%"
    series: str  # the live chart's: "Error rate"
    unit: Literal["%", "ms"]
    scale: float  # metric unit to the chart's: error is 0 or 1 a request, so 100 for %

    @property
    def chart_threshold(self) -> float:
        return self.threshold * self.scale


# In the chart's order (the contract's Metrics.series).
ALARMS = (
    Alarm("errors", "sentinelops-checkout-errors", "error", "Average", 0.05, "Errors over 5%", "Error rate", "%", 100),
    Alarm("latency", "sentinelops-checkout-latency", "latency_ms", "p99", 1500, "Latency p99 over 1.5 s", "Latency p99", "ms", 1),
    Alarm("pool_wait", "sentinelops-checkout-pool-wait", "pool_wait_time_ms", "p99", 100, "Pool wait p99 over 100 ms", "Pool wait p99", "ms", 1),
)
BY_NAME = {alarm.name: alarm for alarm in ALARMS}
BY_KEY = {alarm.key: alarm for alarm in ALARMS}
# Every request reports error, 0 or 1, so its sample count is the period's requests.
REQUESTS_METRIC = "error"
