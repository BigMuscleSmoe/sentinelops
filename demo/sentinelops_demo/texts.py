"""The answer's text, capped and scanned before it's sent: the agent's trace writer's rules (agent/run_trace.py).

The trace is stored already capped and scanned; the answer and its patch are
stored as the agent returned them, so they're cleaned here, at read time. The
rules are the remediation flow's: the commit hooks' (.githooks/commit_scan.py,
one copy, bundled with the function) plus no ARN. A text with a finding is sent
as "[withheld: <rules>]", never what matched.
"""

import re

import commit_scan  # .githooks/commit_scan.py: on pytest's pythonpath here, bundled in the function's package

from sentinelops_core.trace import TEXT_CHARS

ARN = re.compile(r"\barn:aws[a-z-]*:", re.ASCII)


class Cleaner:
    def __init__(self, account_id: str) -> None:
        if not re.fullmatch(r"[0-9]{12}", account_id):
            raise ValueError("not a 12-digit account ID")
        self._account_id = account_id

    def __call__(self, text: str, name: str = "text", cap: int = TEXT_CHARS) -> str:
        text = text[:cap]
        rules = sorted({f.rule for f in commit_scan.scan_text(name, text, self._account_id)})
        if ARN.search(text):
            rules.append("arn")
        return f"[withheld: {', '.join(rules)}]" if rules else text

    def maybe(self, text: str | None, name: str = "text", cap: int = TEXT_CHARS) -> str | None:
        return None if text is None else self(text, name, cap)
