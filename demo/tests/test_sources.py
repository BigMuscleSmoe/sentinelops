"""What the read function copies from elsewhere, tied to its source: change one, and a test here fails until both match."""

import re
from datetime import timedelta
from pathlib import Path

import pytest

from fakes import TABLES, recorded
from sentinelops_core import trace as fmt
from sentinelops_core.models import PR_CONFIDENCE_THRESHOLD, PrBlocker, StopReason
from sentinelops_demo import alarms as al
from sentinelops_demo import documents, incidents, runbooks, summary
from sentinelops_demo.contract import Mode

REPO = Path(__file__).resolve().parents[2]


def source(path: str) -> str:
    return (REPO / path).read_text(encoding="utf-8")


def assigned(path: str, name: str) -> str:
    found = re.search(rf"^\s*{name}\s*=\s*(.+?)\s*(#.*)?$", source(path), re.MULTILINE)
    assert found, f"{name} in {path}"
    return found[1]


# --- the alarms: infra/checkout_alarms.tf ------------------------------------------------------


def terraform_alarms() -> dict[str, dict[str, str]]:
    text = source("infra/checkout_alarms.tf")
    found = {}
    for key, body in re.findall(r"^\s{4}([\w-]+) = \{\n(.*?)^\s{4}\}", text, re.MULTILINE | re.DOTALL):
        found[f"sentinelops-checkout-{key}"] = dict(re.findall(r'(\w+)\s*=\s*"?([^"\n]+?)"?\s*$', body, re.MULTILINE))
    return found


def test_the_alarms_are_terraforms() -> None:
    tf = terraform_alarms()

    assert set(al.BY_NAME) == set(tf)
    for alarm in al.ALARMS:
        assert (alarm.metric, alarm.statistic, alarm.threshold) == (
            tf[alarm.name]["metric"],
            tf[alarm.name]["statistic"],
            float(tf[alarm.name]["threshold"]),
        ), alarm.name
    assert 'namespace           = "checkout-api"' in source("infra/checkout_alarms.tf")
    assert "period              = 10" in source("infra/checkout_alarms.tf")
    assert al.NAMESPACE == assigned("services/checkout-api/checkout/telemetry.py", "NAMESPACE").strip('"')


def shown(alarm: al.Alarm) -> str:
    """The threshold in the chart's unit, as a person writes it."""
    value = alarm.chart_threshold
    if alarm.unit == "%":
        return f"{value:g}%"
    return f"{value / 1000:g} s" if value >= 1000 else f"{value:g} ms"


@pytest.mark.parametrize("alarm", al.ALARMS, ids=lambda a: a.key)
def test_each_label_states_its_terraform_threshold(alarm: al.Alarm) -> None:
    words = f"over {shown(alarm)}"

    assert alarm.label.endswith(words)
    assert words in terraform_alarms()[alarm.name]["description"].lower()


def test_the_errors_chart_is_a_percentage_of_the_metric_the_alarm_averages() -> None:
    errors = al.BY_KEY["errors"]
    assert (errors.statistic, errors.scale, errors.chart_threshold) == ("Average", 100, 5)
    assert al.REQUESTS_METRIC == errors.metric


# --- the runbooks ---------------------------------------------------------------------------------


def test_the_runbook_titles_are_the_runbooks_own() -> None:
    files = {path.name: path.read_text(encoding="utf-8").splitlines()[0] for path in (REPO / "runbooks").glob("*.md")}

    assert {name: f"# Runbook: {title}" for name, title in runbooks.TITLES.items()} == files


def test_each_demo_fault_has_its_own_runbook() -> None:
    assert set(runbooks.FOR_MODE) == set(Mode.__args__)  # type: ignore[attr-defined]
    assert set(runbooks.FOR_MODE.values()) <= set(runbooks.TITLES)


# --- the trigger, the flow, the controller, core -------------------------------------------------


def test_closing_and_the_lock_are_the_triggers() -> None:
    assert assigned("trigger/triage.py", "QUIET") == "timedelta(minutes=10)" and incidents.QUIET == timedelta(minutes=10)
    assert assigned("trigger/triage.py", "MAX_OPEN") == "timedelta(minutes=60)" and incidents.MAX_OPEN == timedelta(minutes=60)
    assert incidents.LOCK_TTL == timedelta(seconds=int(assigned("trigger/store.py", "LOCK_TTL_S")))


def test_the_flows_check_and_timeout_are_its_own() -> None:
    assert incidents.CHECK == assigned("remediation/sentinelops_remediation/body.py", "CHECK").strip('"')
    assert incidents.FLOW_MAX == timedelta(seconds=int(assigned("infra/remediation.tf", "execution_timeout")) + 60)


def test_a_fault_lasts_the_controllers_390_s() -> None:
    assert documents.FAULT == timedelta(seconds=int(assigned("services/checkout-api/controller/faults.py", "DURATION_S")))


def test_the_list_looks_back_past_the_traces_ttl() -> None:
    assert timedelta(days=documents.TRACE_DAYS) >= timedelta(seconds=fmt.TTL_S) + timedelta(days=2)


def test_every_halt_and_blocker_has_its_words() -> None:
    assert set(summary.HALTED) == set(StopReason)
    assert set(summary.NO_PR) == set(PrBlocker)
    # The words name the gate's threshold; the gate itself stays in models.py.
    assert summary.NO_PR[PrBlocker.LOW_CONFIDENCE] == f"confidence under {PR_CONFIDENCE_THRESHOLD:g}"


def test_the_recorded_run_is_the_backfilled_one_whose_trace_never_expires() -> None:
    trace = recorded()[TABLES.trace]
    kept = [i for i in trace if i["pk"]["S"] == documents.RECORDED_RUN]

    assert kept and all("expires_at" not in i for i in kept)
    assert all("expires_at" in i for i in trace if i["pk"]["S"] != documents.RECORDED_RUN)
