"""The Pydantic models (contract.py) against web/src/api/contract.ts: the same fields, the same values, the same constants."""

import re
from pathlib import Path
from typing import Any, Literal, Union, get_args, get_origin

import pytest
from pydantic import BaseModel

from sentinelops_core import trace as fmt
from sentinelops_core.models import EvidenceKind
from sentinelops_demo import contract as c

TS = (Path(__file__).resolve().parents[2] / "web" / "src" / "api" / "contract.ts").read_text(encoding="utf-8")
CODE = re.sub(r"/\*.*?\*/|//[^\n]*", "", TS, flags=re.DOTALL)


def _top_level_fields(body: str) -> dict[str, str]:
    """An object type's fields, name to type text, ignoring nested braces' contents."""
    fields: dict[str, str] = {}
    depth = 0
    current = ""
    for ch in body:
        if ch in "{(":
            depth += 1
        elif ch in "})":
            depth -= 1
        if depth == 0 and ch in ";\n":
            found = re.fullmatch(r"\s*(\w+)\??:\s*(.+?)\s*", current, re.DOTALL)
            if found:
                fields[found[1]] = found[2]
            current = ""
        else:
            current += ch
    found = re.fullmatch(r"\s*(\w+)\??:\s*(.+?)\s*", current, re.DOTALL)
    if found:
        fields[found[1]] = found[2]
    return fields


def _block(text: str, start: int) -> str:
    """The text inside the braces opening at or after start."""
    opened = text.index("{", start)
    depth = 0
    for i in range(opened, len(text)):
        depth += {"{": 1, "}": -1}.get(text[i], 0)
        if depth == 0:
            return text[opened + 1 : i]
    raise AssertionError("unbalanced")


def interface(name: str) -> dict[str, str]:
    found = re.search(rf"export interface {name}(?: extends (\w+))? \{{", CODE)
    assert found, name
    own = _top_level_fields(_block(CODE, found.start()))
    return {**(interface(found[1]) if found[1] else {}), **own}


def union(name: str) -> list[str]:
    found = re.search(rf"export type {name} =([^;]+);", CODE)
    assert found, name
    return re.findall(r'"(\w+)"', found[1])


def inline(type_text: str) -> dict[str, str]:
    return _top_level_fields(_block(type_text, 0))


def fields(model: type[BaseModel]) -> set[str]:
    return {f.alias or name for name, f in model.model_fields.items()}


def literal_values(annotation: Any) -> list[str]:
    if get_origin(annotation) is Literal:
        return list(get_args(annotation))
    if get_origin(annotation) in (Union, type(int | None)):
        return [v for arg in get_args(annotation) for v in literal_values(arg)]
    return []


@pytest.mark.parametrize(
    "model",
    [
        c.Live,
        c.Demo,
        c.Injected,
        c.Incidents,
        c.IncidentSummary,
        c.AlarmMark,
        c.RunStats,
        c.IncidentDetail,
        c.Answer,
        c.Evidence,
        c.Pr,
        c.Metrics,
        c.Series,
        c.BreakRequest,
        c.BreakAnswer,
        c.ErrorBody,
    ],
)
def test_each_interface_has_the_contracts_fields(model: type[BaseModel]) -> None:
    assert fields(model) == set(interface(model.__name__))


def test_the_inline_objects_have_the_contracts_fields() -> None:
    assert fields(c.Today) == set(inline(interface("Demo")["today"]))
    assert fields(c.Check) == set(inline(interface("Pr")["check"]))
    assert fields(c.Runbook) == set(inline(interface("Answer")["runbook"]))
    assert fields(c.Inference) == set(inline(interface("Answer")["inferences"]))
    injected = interface("IncidentSummary")["injected"]
    assert "Injected &" in injected
    assert fields(c.InjectedMatch) == fields(c.Injected) | set(inline(injected[injected.index("&") + 1 :]))


@pytest.mark.parametrize(
    ("name", "annotation"),
    [
        ("Mode", c.Mode),
        ("AlarmKey", c.AlarmKey),
        ("Phase", c.Phase),
        ("Status", c.Status),
        ("PrState", c.PrState),
        ("Blocker", c.Blocker),
        ("BreakReason", c.BreakReason),
        ("ToolName", fmt.ToolName),
        ("HaltReason", fmt.HaltReason),
    ],
)
def test_each_union_has_the_contracts_values_in_order(name: str, annotation: Any) -> None:
    assert literal_values(annotation) == union(name)


def test_the_inline_unions_have_the_contracts_values() -> None:
    def quoted(text: str) -> list[str]:
        return re.findall(r'"([^"]+)"', text)

    assert literal_values(c.Demo.model_fields["blocked"].annotation) == quoted(interface("Demo")["blocked"])
    assert literal_values(c.Check.model_fields["conclusion"].annotation) == quoted(inline(interface("Pr")["check"])["conclusion"])
    assert literal_values(c.Evidence.model_fields["kind"].annotation) == quoted(interface("Evidence")["kind"]) == [k.value for k in EvidenceKind]
    assert literal_values(c.Answer.model_fields["fault_location"].annotation) == quoted(interface("Answer")["fault_location"])
    assert literal_values(c.ErrorBody.model_fields["error"].annotation) == quoted(interface("ErrorBody")["error"])
    assert literal_values(c.IncidentSummary.model_fields["service"].annotation) == quoted(interface("IncidentSummary")["service"])


def test_the_constants_are_the_contracts() -> None:
    def const(name: str) -> str:
        found = re.search(rf"export const {name} = (.+);", CODE)
        assert found, name
        return found[1]

    assert int(const("API_VERSION")) == c.API_VERSION
    assert int(const("MAX_INCIDENTS").replace("_", "")) == c.MAX_INCIDENTS
    assert int(const("MAX_BREAK_BODY_BYTES").replace("_", "")) == c.MAX_BREAK_BODY_BYTES
    assert int(const("TEXT_CHARS").replace("_", "")) == fmt.TEXT_CHARS
    assert const("REPO_PR_URL") == f"/^{c.REPO_PR_URL.pattern.replace('/', chr(92) + '/')}$/"
    assert const("INCIDENT_ID") == f"/^{c.INCIDENT_ID.pattern}$/"
