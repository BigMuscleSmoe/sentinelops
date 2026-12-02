# The demo's two functions, behind the page (BUILD_PLAN.md, Phase 5 plan and
# "Phase 5, evening 4"): the read function serves GET /api/live and
# /api/incidents from stored items only; the break function serves POST
# /api/break, checks the limits, claims them in one transaction, and asks the
# fault controller for the break. One package for both (demo/build_demo.py),
# each with its own handler, role, log group, and URL.
#
# The URLs take only SigV4 (AWS_IAM). Their resource policies grant only
# CloudFront, for the site's distribution alone (site.tf, through OAC); besides
# that, only this account's principals whose own policies allow it can call
# them (the deploy role's smoke test).
#
# KILL SWITCH (the plan's): the pause item (pk "pause", sk "manual") refuses
# every break with "paused", and the page shows it; behind it, reserved
# concurrency 0 on the break function stops every invocation. Terraform
# ignores that function's concurrency, so a deploy never lifts it.
#
# Cost: both on demand, invoked only through CloudFront's cache (the read
# function) or the limits (the break function, at most 200 breaks a month):
# cents.

locals {
  # Staged by demo/build_demo.py.
  demo_package = "${path.module}/.build/demo"
  demo_break   = "sentinelops-demo-break"
  # The tables both functions read (demo/sentinelops_demo/store.py, Tables.from_env).
  demo_tables = {
    INCIDENTS_TABLE         = aws_dynamodb_table.incidents.name
    SENTINELOPS_TRACE_TABLE = aws_dynamodb_table.trace.name
    FLAGS_TABLE             = aws_dynamodb_table.checkout_flags.name
    DEMO_TABLE              = aws_dynamodb_table.demo.name
  }
}

# The demo's own items (layout: demo/sentinelops_demo/store.py and breaks.py):
# the pause switches, the day's and month's counts, each break's record, the
# day's salt, and each visitor's day, under its HMAC. Everything the break
# function writes expires (counts and visitors 2 days on, the month's count a
# month past its end, a break's record 30 days). Nothing the agent, the
# trigger, or the flow can read: it holds the answer.
resource "aws_dynamodb_table" "demo" {
  name         = "sentinelops-demo"
  billing_mode = "PAY_PER_REQUEST"
  hash_key     = "pk"
  range_key    = "sk"

  attribute {
    name = "pk"
    type = "S"
  }

  attribute {
    name = "sk"
    type = "S"
  }

  ttl {
    attribute_name = "expires_at"
    enabled        = true
  }
}

# The recorded run's break (the user's decision 2, 2026-12-01): live_run.sh
# started it, not the break function, so it had no record. Its time is the
# fault controller's 1.43.0 deploy record, its end 390 s on, as the
# controller's are; no expires_at, so it keeps, as the run's backfilled trace
# does. The read function joins it to checkout-api-20261126T183624Z.
resource "aws_dynamodb_table_item" "recorded_break" {
  table_name = aws_dynamodb_table.demo.name
  hash_key   = aws_dynamodb_table.demo.hash_key
  range_key  = aws_dynamodb_table.demo.range_key
  item = jsonencode({
    pk            = { S = "break" }
    sk            = { S = "2026-11-26T18:35:50.391Z" }
    mode          = { S = "bad_deploy" }
    at            = { S = "2026-11-26T18:35:50.391Z" }
    fault_ends_at = { S = "2026-11-26T18:42:20.391Z" }
  })
}

# --- the read function ---------------------------------------------------------

module "demo_read" {
  source = "./modules/python_lambda"

  name        = "sentinelops-demo-read"
  description = "The demo page's GET /api/live and /api/incidents, from stored items only"
  source_dir  = local.demo_package
  handler     = "sentinelops_demo.handler.handler"
  # pydantic's import is most of a cold start; 256 MB gets twice 128's CPU.
  memory_size = 256
  # A few DynamoDB reads and at most one GetMetricData.
  timeout = 10

  environment = merge(local.demo_tables, {
    # For the commit hooks' account rule, which the read-time scan applies to all it shows.
    ACCOUNT_ID = data.aws_caller_identity.current.account_id
  })
  policy_json = data.aws_iam_policy_document.demo_read.json

  build_dir                = "${path.module}/.build"
  log_retention_days       = var.log_retention_days
  permissions_boundary_arn = data.aws_iam_policy.workload_boundary.arn
  assume_role_policy_json  = data.aws_iam_policy_document.lambda_assume.json
}

# Read only, and only what the page shows. ForAllValues passes a request with
# no key at all, so each Null test requires one.
data "aws_iam_policy_document" "demo_read" {
  # Triage's state, the incidents and their alarm changes, and the lock: only
  # the fields the code's reads name (demo/sentinelops_demo/store.py), never
  # an incident's record (record_gz), and only as a projection.
  # dynamodb:Select is what refuses a whole item: measured 2026-12-01, a
  # GetItem or Query with no projection carries ALL_ATTRIBUTES (GetItem too,
  # which has no Select parameter) and one with a projection
  # SPECIFIC_ATTRIBUTES; dynamodb:Attributes alone passes a whole item. The
  # key attributes must be listed (the DynamoDB guide). A filter's fields
  # count as read.
  statement {
    sid       = "TriageAndIncidents"
    actions   = ["dynamodb:GetItem", "dynamodb:Query"]
    resources = [aws_dynamodb_table.incidents.arn]

    condition {
      test     = "ForAllValues:StringEquals"
      variable = "dynamodb:LeadingKeys"
      values   = ["checkout-api", "global"]
    }

    condition {
      test     = "Null"
      variable = "dynamodb:LeadingKeys"
      values   = ["false"]
    }

    condition {
      test     = "ForAllValues:StringEquals"
      variable = "dynamodb:Attributes"
      values = [
        "pk",
        "sk",
        "state",
        "expires_at",
        "alarm",
        "at",
        "incident",
        "opened_at",
        "opened_by",
        "status",
        "hypothesis",
        "invoked_at",
        "seconds",
        "tool_calls",
        "model_calls",
        "input_tokens",
        "cost_usd",
        "handoff",
        "handoff_at",
        "remediation",
      ]
    }

    condition {
      test     = "Null"
      variable = "dynamodb:Attributes"
      values   = ["false"]
    }

    condition {
      test     = "StringEquals"
      variable = "dynamodb:Select"
      values   = ["SPECIFIC_ATTRIBUTES"]
    }
  }

  # checkout-api's incidents' traces.
  statement {
    sid       = "Traces"
    actions   = ["dynamodb:BatchGetItem", "dynamodb:Query"]
    resources = [aws_dynamodb_table.trace.arn]

    condition {
      test     = "ForAllValues:StringLike"
      variable = "dynamodb:LeadingKeys"
      values   = ["checkout-api-*"]
    }

    condition {
      test     = "Null"
      variable = "dynamodb:LeadingKeys"
      values   = ["false"]
    }
  }

  # The live fault, if any.
  statement {
    sid       = "FaultFlag"
    actions   = ["dynamodb:GetItem"]
    resources = [aws_dynamodb_table.checkout_flags.arn]

    condition {
      test     = "ForAllValues:StringEquals"
      variable = "dynamodb:LeadingKeys"
      values   = ["active"]
    }

    condition {
      test     = "Null"
      variable = "dynamodb:LeadingKeys"
      values   = ["false"]
    }
  }

  # The pauses, the counts, and the breaks: never a salt or a visitor's item.
  statement {
    sid       = "DemoPublicItems"
    actions   = ["dynamodb:BatchGetItem", "dynamodb:Query"]
    resources = [aws_dynamodb_table.demo.arn]

    condition {
      test     = "ForAllValues:StringEquals"
      variable = "dynamodb:LeadingKeys"
      values   = ["pause", "count", "break"]
    }

    condition {
      test     = "Null"
      variable = "dynamodb:LeadingKeys"
      values   = ["false"]
    }
  }

  # The three alarms' metrics while a break is live. GetMetricData takes no
  # resource or condition that narrows it.
  statement {
    sid       = "AlarmMetrics"
    actions   = ["cloudwatch:GetMetricData"]
    resources = ["*"]
  }
}

resource "aws_lambda_function_url" "demo_read" {
  function_name      = module.demo_read.function_name
  authorization_type = "AWS_IAM"
}

# --- the break function --------------------------------------------------------
#
# Its own resources, not modules/python_lambda, for the kill switch's sake: the
# module sets reserved concurrency, so a deploy would lift a hand-set 0. The
# module's rules are copied here and pinned by demo/tests/test_terraform.py,
# as the remediation flow's are (remediation.tf).

data "archive_file" "demo_break" {
  type        = "zip"
  source_dir  = local.demo_package
  output_path = "${path.module}/.build/${local.demo_break}.zip"
  # Same permissions on every OS, so a plan from Windows and an apply from CI
  # hash the same zip.
  output_file_mode = "0644"
}

resource "aws_cloudwatch_log_group" "demo_break" {
  name              = "/aws/lambda/${local.demo_break}"
  retention_in_days = var.log_retention_days
}

resource "aws_iam_role" "demo_break" {
  name                 = local.demo_break
  assume_role_policy   = data.aws_iam_policy_document.lambda_assume.json
  permissions_boundary = data.aws_iam_policy.workload_boundary.arn
}

# Each item kind for exactly the calls the break makes (demo/sentinelops_demo/
# breaks.py). A transaction's items are authorized as the ConditionCheckItem,
# UpdateItem, or PutItem each is. ForAllValues passes a request with no key at
# all, so each Null test requires one.
data "aws_iam_policy_document" "demo_break" {
  # Not AWSLambdaBasicExecutionRole: its logs:CreateLogGroup lets Lambda make
  # a log group with no retention behind Terraform's back.
  statement {
    sid       = "WriteOwnLogs"
    actions   = ["logs:CreateLogStream", "logs:PutLogEvents"]
    resources = ["${aws_cloudwatch_log_group.demo_break.arn}:*"]
  }

  # Triage's state and the lock, read before the claim: those fields only, as
  # a projection, so never an incident (checkout-api is its partition too).
  # As the read role's (above).
  statement {
    sid       = "TriageAndLock"
    actions   = ["dynamodb:GetItem"]
    resources = [aws_dynamodb_table.incidents.arn]

    condition {
      test     = "ForAllValues:StringEquals"
      variable = "dynamodb:LeadingKeys"
      values   = ["checkout-api", "global"]
    }

    condition {
      test     = "Null"
      variable = "dynamodb:LeadingKeys"
      values   = ["false"]
    }

    condition {
      test     = "ForAllValues:StringEquals"
      variable = "dynamodb:Attributes"
      values   = ["pk", "sk", "state", "expires_at"]
    }

    condition {
      test     = "Null"
      variable = "dynamodb:Attributes"
      values   = ["false"]
    }

    condition {
      test     = "StringEquals"
      variable = "dynamodb:Select"
      values   = ["SPECIFIC_ATTRIBUTES"]
    }
  }

  # The lock, checked inside the claim.
  statement {
    sid       = "LockInTheClaim"
    actions   = ["dynamodb:ConditionCheckItem"]
    resources = [aws_dynamodb_table.incidents.arn]

    condition {
      test     = "ForAllValues:StringEquals"
      variable = "dynamodb:LeadingKeys"
      values   = ["global"]
    }

    condition {
      test     = "Null"
      variable = "dynamodb:LeadingKeys"
      values   = ["false"]
    }
  }

  # The live fault, read before the claim and checked inside it. Only the
  # controller writes it.
  statement {
    sid       = "FaultFlag"
    actions   = ["dynamodb:GetItem", "dynamodb:ConditionCheckItem"]
    resources = [aws_dynamodb_table.checkout_flags.arn]

    condition {
      test     = "ForAllValues:StringEquals"
      variable = "dynamodb:LeadingKeys"
      values   = ["active"]
    }

    condition {
      test     = "Null"
      variable = "dynamodb:LeadingKeys"
      values   = ["false"]
    }
  }

  # The pauses and counts, read before the claim.
  statement {
    sid       = "DemoLimits"
    actions   = ["dynamodb:BatchGetItem"]
    resources = [aws_dynamodb_table.demo.arn]

    condition {
      test     = "ForAllValues:StringEquals"
      variable = "dynamodb:LeadingKeys"
      values   = ["pause", "count"]
    }

    condition {
      test     = "Null"
      variable = "dynamodb:LeadingKeys"
      values   = ["false"]
    }
  }

  # The pauses, checked inside the claim; never written here.
  statement {
    sid       = "DemoPausesInTheClaim"
    actions   = ["dynamodb:ConditionCheckItem"]
    resources = [aws_dynamodb_table.demo.arn]

    condition {
      test     = "ForAllValues:StringEquals"
      variable = "dynamodb:LeadingKeys"
      values   = ["pause"]
    }

    condition {
      test     = "Null"
      variable = "dynamodb:LeadingKeys"
      values   = ["false"]
    }
  }

  # The counts and the visitor's day, raised by the claim and lowered by a release.
  statement {
    sid       = "DemoClaims"
    actions   = ["dynamodb:UpdateItem"]
    resources = [aws_dynamodb_table.demo.arn]

    condition {
      test     = "ForAllValues:StringEquals"
      variable = "dynamodb:LeadingKeys"
      values   = ["count", "visitor"]
    }

    condition {
      test     = "Null"
      variable = "dynamodb:LeadingKeys"
      values   = ["false"]
    }
  }

  # The visitor's day and the day's salt, read consistently.
  statement {
    sid       = "DemoVisitorAndSalt"
    actions   = ["dynamodb:GetItem"]
    resources = [aws_dynamodb_table.demo.arn]

    condition {
      test     = "ForAllValues:StringEquals"
      variable = "dynamodb:LeadingKeys"
      values   = ["visitor", "salt"]
    }

    condition {
      test     = "Null"
      variable = "dynamodb:LeadingKeys"
      values   = ["false"]
    }
  }

  # The day's salt, made by its first break, and each break's record.
  statement {
    sid       = "DemoSaltAndRecords"
    actions   = ["dynamodb:PutItem"]
    resources = [aws_dynamodb_table.demo.arn]

    condition {
      test     = "ForAllValues:StringEquals"
      variable = "dynamodb:LeadingKeys"
      values   = ["salt", "break"]
    }

    condition {
      test     = "Null"
      variable = "dynamodb:LeadingKeys"
      values   = ["false"]
    }
  }

  # The break itself, and the clear of a fault whose burst didn't start: the
  # controller's own role does the work.
  statement {
    sid       = "AskTheController"
    actions   = ["lambda:InvokeFunction"]
    resources = [module.fault_controller.function_arn]
  }
}

resource "aws_iam_role_policy" "demo_break" {
  name   = "permissions"
  role   = aws_iam_role.demo_break.id
  policy = data.aws_iam_policy_document.demo_break.json
}

resource "aws_lambda_function" "demo_break" {
  function_name    = local.demo_break
  description      = "The demo page's POST /api/break: the limits, one claim, then the fault controller's break"
  role             = aws_iam_role.demo_break.arn
  runtime          = "python3.12"
  architectures    = ["arm64"]
  handler          = "sentinelops_demo.break_handler.handler"
  filename         = data.archive_file.demo_break.output_path
  source_code_hash = data.archive_file.demo_break.output_base64sha256
  # pydantic's import is most of a cold start; 256 MB gets twice 128's CPU.
  memory_size = 256
  # The controller's call gets 2 s to connect and 15 to answer (its own
  # timeout is 10), around a few reads and two transactions; under the 30 s
  # CloudFront waits for an origin.
  timeout = 25

  environment {
    variables = merge(local.demo_tables, {
      CONTROLLER_FUNCTION = module.fault_controller.function_name
    })
  }

  logging_config {
    log_format = "JSON"
    log_group  = aws_cloudwatch_log_group.demo_break.name
  }

  # The kill switch's concurrency 0 is set by hand and stays until lifted by hand.
  lifecycle {
    ignore_changes = [reserved_concurrent_executions]
  }

  depends_on = [aws_iam_role_policy.demo_break, aws_cloudwatch_log_group.demo_break]
}

resource "aws_lambda_function_url" "demo_break" {
  function_name      = aws_lambda_function.demo_break.function_name
  authorization_type = "AWS_IAM"
}
