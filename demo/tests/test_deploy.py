"""The deploy job builds the demo functions' package before its apply, and smoke-tests both functions after it."""

import json
import re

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


# --- the site (infra/site.tf), evening 5 -------------------------------------------------------


def step(name: str) -> str:
    """A deploy step's lines, to the next step or the file's end (a step's script can hold blank lines)."""
    start = DEPLOY.index(f"      - name: {name}")
    end = next((i for i in range(start + 1, len(DEPLOY)) if DEPLOY[i].startswith("      - ")), len(DEPLOY))
    return "\n".join(DEPLOY[start:end])


def test_the_page_is_built_before_the_apply_and_published_after_it() -> None:
    apply = DEPLOY.index("      - run: terraform apply -input=false -auto-approve")
    assert DEPLOY.index("      - name: Build the page") < apply < DEPLOY.index("      - name: Publish the page")
    publish = step("Publish the page")
    # Assets first, so a published index.html never names a missing one; the mockup's review page never.
    assert publish.index('"s3://${bucket}/assets"') < publish.index('"s3://${bucket}" --delete')
    assert '--exclude "assets/*" --exclude "review.html"' in publish
    assert '--cache-control "public, max-age=31536000, immutable"' in publish and '--cache-control "no-cache"' in publish
    assert publish.count("--only-show-errors") == 2


def test_the_site_smoke_test_masks_the_url_prints_statuses_only_and_fails_on_any_check() -> None:
    smoke = step("Smoke test the site")
    assert smoke.index('echo "::add-mask::${site}"') < smoke.index("call GET /")
    assert "cat body.out" not in smoke and "cat head.out" not in smoke and "--verbose" not in smoke and " -v " not in smoke
    # bash -e ignores a false test on the left of &&: each check stands alone (a retry's "&& break" is no check).
    assert not re.search(r"\] && (?!break$)", smoke, re.M)
    for status in ("200", "400", "404", "405"):
        assert f'[ "$status" = {status} ]' in smoke, status
    assert '-H "x-amz-content-sha256: ${sha}"' in smoke
    assert "frame-ancestors 'none'" in smoke and '"x-sentinelops-viewer"].value == "198.51.100.7"' in smoke
    # The site's check comes after everything else the deploy does, so a failure there holds up nothing.
    assert DEPLOY.index("      - name: Smoke test the site") > DEPLOY.index("      - name: Ingest the runbooks")


def test_the_deploy_pauses_breaks_just_before_the_apply_and_reopens_them_last() -> None:
    init = DEPLOY.index('      - run: terraform init -input=false -backend-config="bucket=${{ vars.TF_STATE_BUCKET }}"')
    pause = DEPLOY.index("      - name: Pause breaks and wait out any fault")
    apply = DEPLOY.index("      - run: terraform apply -input=false -auto-approve")
    assert init < pause < apply < DEPLOY.index("      - name: Smoke test checkout-api")
    assert DEPLOY[pause + 1 : pause + 3] == ["        working-directory: demo", "        run: uv run --locked python deploy_pause.py pause"]
    # Nothing runs between the wait and the apply: no time for a fault to start unwatched.
    assert [line for line in DEPLOY[pause + 3 : apply] if line.strip() and not line.strip().startswith("#")] == []
    # The last step, run only when every earlier one passed: a failed deploy leaves the pause to end by itself.
    last = max(i for i, line in enumerate(DEPLOY) if line.startswith("      - "))
    assert DEPLOY[last:] == ["      - name: Reopen breaks", "        working-directory: demo", "        run: uv run --locked python deploy_pause.py clear"]


def test_the_deploy_waits_for_the_web_tests() -> None:
    text = "\n".join(DEPLOY)
    assert "    needs: [test, test-web]" in text
    web = text[text.index("  test-web:") : text.index("  # PRs get no AWS credentials")]
    assert "name: test (web)" in web and 'node-version: "26"' in web
    for command in ("npm ci", "npm run typecheck", "npm run test:edge", "npm run build"):
        assert f"      - run: {command}" in web, command
