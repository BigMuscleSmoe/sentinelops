"""infra/demo.tf: the table, the recorded run's break, both functions as the stack builds functions, and the deploy's steps.

Read as text, block by block, as remediation/tests/test_terraform.py reads the
flow's. What each role may do is test_permissions.py's.
"""

import re

import build_demo
from fakes import TABLES, FakeDynamoDB, recorded
from policies import INFRA, REPO, TF, block
from sentinelops_core import trace as fmt
from sentinelops_demo import break_handler, handler
from sentinelops_demo.documents import RECORDED_RUN
from sentinelops_demo.store import Tables
from test_documents import AFTER, MOCK, documents

READ = block('module "demo_read"')
BREAK = block('resource "aws_lambda_function" "demo_break"')


def env_names(text: str) -> set[str]:
    return set(re.findall(r"^\s+([A-Z_]+)\s+=", text, re.M))


# --- the table and the recorded run's break --------------------------------------------------


def test_the_demo_table_is_on_demand_keyed_pk_sk_with_ttl() -> None:
    table = block('resource "aws_dynamodb_table" "demo"')
    assert f'name         = "{TABLES.demo}"' in table and 'billing_mode = "PAY_PER_REQUEST"' in table
    assert 'hash_key     = "pk"' in table and 'range_key    = "sk"' in table
    assert table.count('type = "S"') == 2
    assert 'attribute_name = "expires_at"\n    enabled        = true' in table


def seeded_break() -> dict[str, dict[str, str]]:
    item = block('resource "aws_dynamodb_table_item" "recorded_break"')
    fields = dict(re.findall(r'^    (\w+)\s+= \{ S = "([^"]+)" \}$', item, re.M))
    return {name: {"S": value} for name, value in fields.items()}


def test_the_recorded_runs_break_is_the_mockups_and_keeps() -> None:
    item = seeded_break()
    assert set(item) == {"pk", "sk", "mode", "at", "fault_ends_at"}  # no expires_at: it keeps
    assert item["pk"] == {"S": "break"} and item["sk"] == item["at"]
    assert {k: item[k]["S"] for k in ("mode", "at", "fault_ends_at")} == MOCK["break"]


def test_the_read_function_joins_it_to_the_recorded_run_as_the_mockup_shows() -> None:
    db = FakeDynamoDB(recorded())
    db.put(TABLES.demo, seeded_break())
    detail, _ = documents(db, AFTER).incident(RECORDED_RUN)  # type: ignore[misc]
    assert detail.model_dump()["injected"] == MOCK["incident"]["injected"]
    assert detail.model_dump()["injected"]["runbook_matches"] is True


# --- both functions ----------------------------------------------------------------------------


def test_both_run_the_staged_package_with_their_own_handlers() -> None:
    assert 'demo_package = "${path.module}/.build/demo"' in TF and build_demo.OUT == INFRA / ".build" / "demo"
    assert "source_dir  = local.demo_package" in READ
    assert "source_dir  = local.demo_package" in block('data "archive_file" "demo_break"')
    assert 'handler     = "sentinelops_demo.handler.handler"' in READ and callable(handler.handler)
    assert 'handler          = "sentinelops_demo.break_handler.handler"' in BREAK and callable(break_handler.handler)
    assert build_demo.ENTRIES == ("sentinelops_demo/handler.py", "sentinelops_demo/break_handler.py")
    assert 'runtime          = "python3.12"' in BREAK and build_demo.PYTHON == "3.12"
    assert 'architectures    = ["arm64"]' in BREAK and build_demo.PLATFORM.startswith("aarch64-")
    module = (INFRA / "modules" / "python_lambda" / "main.tf").read_text(encoding="utf-8")
    assert 'runtime          = "python3.12"' in module and 'architectures    = ["arm64"]' in module


def test_each_gets_the_tables_its_code_reads_and_its_own_setting() -> None:
    tables = env_names(block("locals"))
    assert tables == {"INCIDENTS_TABLE", fmt.TABLE_ENV, "FLAGS_TABLE", "DEMO_TABLE"}
    assert Tables.from_env(dict.fromkeys(tables, "x")) == Tables("x", "x", "x", "x")
    assert "environment = merge(local.demo_tables, {" in READ and "variables = merge(local.demo_tables, {" in BREAK
    assert env_names(READ) == {"ACCOUNT_ID"} and "ACCOUNT_ID = data.aws_caller_identity.current.account_id" in READ
    assert env_names(BREAK) == {"CONTROLLER_FUNCTION"} and "CONTROLLER_FUNCTION = module.fault_controller.function_name" in BREAK
    # What the code reads from its environment, beyond the tables.
    source = "".join(p.read_text(encoding="utf-8") for p in (REPO / "demo" / "sentinelops_demo").glob("*.py"))
    assert set(re.findall(r'os\.environ\["(\w+)"\]', source)) == {"ACCOUNT_ID", "CONTROLLER_FUNCTION"}


def test_the_read_function_is_the_stacks_module_with_its_policy() -> None:
    assert 'source = "./modules/python_lambda"' in READ
    assert 'name        = "sentinelops-demo-read"' in READ
    assert "policy_json = data.aws_iam_policy_document.demo_read.json" in READ
    assert "log_retention_days       = var.log_retention_days" in READ
    assert "permissions_boundary_arn = data.aws_iam_policy.workload_boundary.arn" in READ
    assert "assume_role_policy_json  = data.aws_iam_policy_document.lambda_assume.json" in READ
    assert "reserved_concurrent_executions" not in READ


def test_the_break_function_keeps_the_modules_rules_by_hand() -> None:
    group = block('resource "aws_cloudwatch_log_group" "demo_break"')
    assert 'name              = "/aws/lambda/${local.demo_break}"' in group
    assert "retention_in_days = var.log_retention_days" in group
    assert '    log_format = "JSON"\n    log_group  = aws_cloudwatch_log_group.demo_break.name\n' in BREAK
    assert "depends_on = [aws_iam_role_policy.demo_break, aws_cloudwatch_log_group.demo_break]" in BREAK
    role = block('resource "aws_iam_role" "demo_break"')
    assert "permissions_boundary = data.aws_iam_policy.workload_boundary.arn" in role
    assert "assume_role_policy   = data.aws_iam_policy_document.lambda_assume.json" in role
    assert 'demo_break   = "sentinelops-demo-break"' in TF and "name                 = local.demo_break" in role
    archive = block('data "archive_file" "demo_break"')
    assert 'output_file_mode = "0644"' in archive
    logs = block('data "aws_iam_policy_document" "demo_break"')
    assert 'actions   = ["logs:CreateLogStream", "logs:PutLogEvents"]' in logs
    assert 'resources = ["${aws_cloudwatch_log_group.demo_break.arn}:*"]' in logs
    assert "CreateLogGroup" not in TF.replace("logs:CreateLogGroup lets", "")
    assert "managed_policy_arns" not in TF and "aws_iam_role_policy_attachment" not in TF
    assert re.findall(r'^resource "aws_iam_role" "(\w+)"', TF, re.M) == ["demo_break"]


def test_a_deploy_never_lifts_the_break_functions_kill_switch() -> None:
    assert "  lifecycle {\n    ignore_changes = [reserved_concurrent_executions]\n  }" in BREAK
    assert "reserved_concurrent_executions =" not in BREAK


def test_the_break_function_outlasts_its_controller_call_inside_cloudfronts_wait() -> None:
    timeout = int(re.search(r"^  timeout = (\d+)$", BREAK, re.M).group(1))  # type: ignore[union-attr]
    controller = int(re.search(r"^  timeout     = (\d+)$", block('module "fault_controller"', (INFRA / "fault_controller.tf").read_text(encoding="utf-8")), re.M).group(1))  # type: ignore[union-attr]
    source = (REPO / "demo" / "sentinelops_demo" / "break_handler.py").read_text(encoding="utf-8")
    connect, read = (int(x) for x in re.search(r"connect_timeout=(\d+), read_timeout=(\d+)", source).groups())  # type: ignore[union-attr]
    assert controller < read  # a controller that runs out of time answers before the call gives up
    assert connect + read + 5 <= timeout <= 30  # 5 s for the reads and two transactions; CloudFront waits 30 s


def test_both_urls_take_sigv4_only_and_grant_an_invoke_only_to_the_sites_distribution() -> None:
    for name in ("demo_read", "demo_break"):
        url = block(f'resource "aws_lambda_function_url" "{name}"')
        assert 'authorization_type = "AWS_IAM"' in url and "cors" not in url
    # Every grant naming either function is site.tf's four: test_site.py pins them.
    for path in INFRA.glob("*.tf"):
        text = path.read_text(encoding="utf-8")
        grants = re.findall(r'^resource "aws_lambda_permission" "(\w+)" \{\n(.*?)\n\}$', text, re.M | re.S)
        for name, body in grants:
            if re.search(r"demo_(read|break)", body):
                assert path.name == "site.tf" and name.startswith("site_"), (path.name, name)
    outputs = (INFRA / "outputs.tf").read_text(encoding="utf-8")
    assert "aws_lambda_function_url.demo_read.function_url" in outputs
    assert "aws_lambda_function_url.demo_break.function_url" in outputs
