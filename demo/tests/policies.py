"""infra/demo.tf read as text: its blocks, and its IAM policy documents as statements IAM would evaluate.

Only the forms demo.tf writes are understood (an action list, a resource list,
and conditions on dynamodb:LeadingKeys, dynamodb:Attributes, and
dynamodb:Select); anything else fails to parse, so a new form can't be silently
read as a grant.

A read's context is modeled as DynamoDB filled it, measured 2026-12-01 on
real calls (BUILD_LOG.md): dynamodb:Attributes is present on every read, and
dynamodb:Select is SPECIFIC_ATTRIBUTES with a projection, else ALL_ATTRIBUTES
(GetItem and BatchGetItem too, which have no Select parameter).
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

    def allows(
        self, action: str, resource: str, keys: tuple[str, ...], attributes: tuple[str, ...] = (), select: str = ""
    ) -> bool:
        """Whether IAM would allow this call by this statement.

        keys are its items' partition key values (dynamodb:LeadingKeys);
        attributes the fields it names (dynamodb:Attributes); select its
        dynamodb:Select, empty for a write, which carries neither.
        """
        if action not in self.actions or resource not in self.resources:
            return False
        for c in self.conditions:
            if c.variable == "dynamodb:LeadingKeys":
                values: tuple[str, ...] | None = keys if keys else None
            elif c.variable == "dynamodb:Attributes":
                values = attributes if select else None
            elif c.variable == "dynamodb:Select":
                values = (select,) if select else None
            else:
                raise AssertionError(f"{self.sid}: a condition on {c.variable}")
            if c.test == "Null":
                ok = (values is None) == (c.values == ("true",))
            elif c.test == "ForAllValues:StringEquals":
                ok = all(v in c.values for v in values or ())
            elif c.test == "ForAllValues:StringLike":
                ok = all(any(fnmatchcase(v, pattern) for pattern in c.values) for v in values or ())
            elif c.test == "StringEquals":
                ok = values is not None and len(values) == 1 and values[0] in c.values
            else:
                raise AssertionError(f"{self.sid}: a {c.test} condition")
            if not ok:
                return False
        return True

    def condition(self, variable: str, test_prefix: str = "ForAllValues:") -> tuple[str, ...]:
        """The values of this statement's condition on that key, by a test starting so; none if it has none."""
        return next((c.values for c in self.conditions if c.variable == variable and c.test.startswith(test_prefix)), ())

    def leading_keys(self) -> tuple[str, ...]:
        return self.condition("dynamodb:LeadingKeys")


_QUOTED = re.compile(r'"([^"]+)"')
_CONDITION = re.compile(
    r'\n    condition \{\n      test     = "([^"]+)"\n      variable = "([^"]+)"\n      values\s+= \[([^\]]*)\]\n    \}\n'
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
