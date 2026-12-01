"""infra/demo.tf read as text: its blocks, and its IAM policy documents as statements IAM would evaluate.

Only the forms demo.tf writes are understood (an action list, a resource list,
and conditions on dynamodb:LeadingKeys); anything else fails to parse, so a new
form can't be silently read as a grant.
"""

import re
from dataclasses import dataclass
from fnmatch import fnmatchcase
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
INFRA = REPO / "infra"
TF = (INFRA / "demo.tf").read_text(encoding="utf-8")
# Each table a policy may name, by its Terraform reference.
TABLE_REFS = {
    "aws_dynamodb_table.incidents.arn": ("trigger.tf", "incidents"),
    "aws_dynamodb_table.trace.arn": ("trace.tf", "trace"),
    "aws_dynamodb_table.checkout_flags.arn": ("checkout_data.tf", "checkout_flags"),
    "aws_dynamodb_table.demo.arn": ("demo.tf", "demo"),
}


def block(header: str, text: str = TF) -> str:
    """A top-level block, from its header to its closing brace."""
    start = text.index(header + " {\n")
    return text[start : text.index("\n}\n", start)]


def table_name(ref: str) -> str:
    """The table's name in Terraform, by its ARN's reference."""
    path, resource = TABLE_REFS[ref]
    found = re.search(r'^  name\s+= "([^"]+)"$', block(f'resource "aws_dynamodb_table" "{resource}"', (INFRA / path).read_text(encoding="utf-8")), re.M)
    assert found is not None, ref
    return found.group(1)


@dataclass(frozen=True)
class Condition:
    test: str
    variable: str
    values: tuple[str, ...]


@dataclass(frozen=True)
class Statement:
    sid: str
    actions: tuple[str, ...]
    resources: tuple[str, ...]
    conditions: tuple[Condition, ...]

    def allows(self, action: str, resource: str, keys: tuple[str, ...]) -> bool:
        """Whether IAM would allow this call by this statement: keys are its items' partition key values."""
        if action not in self.actions or resource not in self.resources:
            return False
        for c in self.conditions:
            if c.variable != "dynamodb:LeadingKeys":
                raise AssertionError(f"{self.sid}: a condition on {c.variable}")
            if c.test == "Null":
                ok = (len(keys) == 0) == (c.values == ("true",))
            elif c.test == "ForAllValues:StringEquals":
                ok = all(k in c.values for k in keys)
            elif c.test == "ForAllValues:StringLike":
                ok = all(any(fnmatchcase(k, v) for v in c.values) for k in keys)
            else:
                raise AssertionError(f"{self.sid}: a {c.test} condition")
            if not ok:
                return False
        return True

    def leading_keys(self) -> tuple[str, ...]:
        return next((c.values for c in self.conditions if c.test.startswith("ForAllValues:")), ())


_QUOTED = re.compile(r'"([^"]+)"')
_CONDITION = re.compile(
    r'\n    condition \{\n      test     = "([^"]+)"\n      variable = "([^"]+)"\n      values   = \[([^\]]*)\]\n    \}\n'
)


def statements(policy: str) -> list[Statement]:
    """A policy document's statements, in order."""
    found = []
    for part in policy.split("\n  statement {\n")[1:]:
        part = part[: part.index("\n  }")] + "\n"
        sid = re.search(r'^    sid\s+= "(\w+)"$', part, re.M)
        actions = re.search(r"^    actions\s+= \[([^\]]*)\]$", part, re.M)
        resources = re.search(r"^    resources = \[([^\]]*)\]$", part, re.M)
        assert sid and actions and resources, part
        conditions = tuple(Condition(t, v, tuple(_QUOTED.findall(vals))) for t, v, vals in _CONDITION.findall(part))
        assert part.count("condition {") == len(conditions), f"{sid.group(1)}: a condition in another form"
        found.append(
            Statement(
                sid=sid.group(1),
                actions=tuple(_QUOTED.findall(actions.group(1))),
                resources=tuple(r.strip() for r in resources.group(1).split(",") if r.strip()),
                conditions=conditions,
            )
        )
    return found


def policy(name: str) -> list[Statement]:
    return statements(block(f'data "aws_iam_policy_document" "{name}"'))
