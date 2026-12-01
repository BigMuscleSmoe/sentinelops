"""The deploy job builds the demo functions' package before its apply, and smoke-tests both functions after it."""

import json

from policies import REPO
from sentinelops_demo import break_handler

DEPLOY = (REPO / ".github" / "workflows" / "deploy.yml").read_text(encoding="utf-8").splitlines()


def test_the_deploy_builds_the_package_before_the_apply() -> None:
    build = DEPLOY.index("      - name: Build the demo functions' package")
    assert DEPLOY[build + 1 : build + 3] == ["        working-directory: demo", "        run: python3 build_demo.py"]
    assert build < DEPLOY.index("      - run: terraform apply -input=false -auto-approve")


def test_the_deploy_smoke_tests_both_functions_after_it_printing_statuses_only() -> None:
    start = DEPLOY.index("      - name: Smoke test the demo's functions")
    assert DEPLOY.index("      - run: terraform apply -input=false -auto-approve") < start
    step = "\n".join(DEPLOY[start : DEPLOY.index("", start)])
    assert '"${read_url}api/live"' in step and '"${break_url}api/break"' in step
    assert '--aws-sigv4 "aws:amz:${AWS_REGION}:lambda"' in step
    assert "--data '{\"mode\":\"none\"}'" in step and '[ "$status" = 400 ]' in step
    assert "cat " not in step and "--verbose" not in step and " -v " not in step
    assert json.loads('{"mode":"none"}')["mode"] not in break_handler.MODES
