"""infra/site.tf: the demo's page and API behind one CloudFront distribution, on the flat-rate Free plan.

Read as text, block by block, as test_terraform.py reads demo.tf. The edge
functions' own behavior is web/edge/edge.test.mjs's; this pins how the
distribution, the bucket, the grants, the rate rule, and the plan are wired.
"""

import re

from policies import INFRA, REPO, block
from sentinelops_demo import break_handler, handler

SITE = (INFRA / "site.tf").read_text(encoding="utf-8")
DOMAIN = (INFRA / "domain.tf").read_text(encoding="utf-8")
CODE = "\n".join(line for line in SITE.splitlines() if not line.lstrip().startswith("#"))  # the comments left out
DISTRIBUTION = block('resource "aws_cloudfront_distribution" "site"', SITE)
EVERY_METHOD = '["GET", "HEAD", "OPTIONS", "PUT", "POST", "PATCH", "DELETE"]'


def nested(text: str, header: str, indent: str = "  ") -> list[str]:
    """Each block opening with this header at this indent, to its closing brace at the same indent."""
    return re.findall(rf"^{indent}{re.escape(header)} \{{\n(.*?)\n{indent}\}}$", text, re.M | re.S)


def test_the_plan_is_free_and_covers_exactly_the_distribution_its_web_acl_and_the_domains_zone() -> None:
    plan = block('resource "aws_pricingplanmanager_subscription" "site"', SITE)
    assert 'plan_family = "CloudFront"' in plan
    # Never a paid tier: Pro is $15 a month and up.
    assert re.findall(r'plan_tier\s+= "(\w+)"', plan) == ["FREE"]
    assert "approval_mode" not in plan and "usage_level" not in plan
    # The zone only once there's a domain (domain.tf: none, an empty list).
    assert "  resource_arns = concat(\n    [aws_cloudfront_distribution.site.arn, aws_wafv2_web_acl.site.arn],\n    data.aws_route53_zone.site[*].arn,\n  )" in plan
    assert SITE.count('resource "aws_pricingplanmanager_subscription"') == 1
    assert "web_acl_id          = aws_wafv2_web_acl.site.arn" in DISTRIBUTION


def test_the_web_acl_is_one_per_ip_rate_rule_and_keeps_no_samples() -> None:
    acl = block('resource "aws_wafv2_web_acl" "site"', SITE)
    assert 'scope       = "CLOUDFRONT"' in acl
    assert nested(acl, "default_action") == ["    allow {}"]
    [rule] = nested(acl, "rule")
    # Decision (c), the user's: 1,000 per 5 minutes per address; a 2 s watcher sends 150.
    rate = nested(rule, "rate_based_statement", "      ")
    assert rate == ['        limit                 = 1000\n        evaluation_window_sec = 300\n        aggregate_key_type    = "IP"']
    assert nested(rule, "action", "    ") == ["      block {}"]
    # Samples would keep viewers' addresses and headers.
    assert acl.count("sampled_requests_enabled   = false") == 2 and "= true\n" not in acl.replace("cloudwatch_metrics_enabled = true\n", "")
    # The Free plan's limit is 5 rules; rule groups aren't allowed on any plan.
    assert "rule_group_reference_statement" not in acl and "managed_rule_group_statement" not in acl


def test_the_bucket_is_private_and_read_only_by_this_distribution_over_tls() -> None:
    access = block('resource "aws_s3_bucket_public_access_block" "site"', SITE)
    for setting in ("block_public_acls", "block_public_policy", "ignore_public_acls", "restrict_public_buckets"):
        assert re.search(rf"{setting}\s+= true", access), setting
    assert 'object_ownership = "BucketOwnerEnforced"' in block('resource "aws_s3_bucket_ownership_controls" "site"', SITE)
    policy = block('data "aws_iam_policy_document" "site_bucket"', SITE)
    [read, tls] = nested(policy, "statement")
    assert 'actions   = ["s3:GetObject"]' in read and 'identifiers = ["cloudfront.amazonaws.com"]' in read
    assert 'variable = "AWS:SourceArn"' in read and "values   = [aws_cloudfront_distribution.site.arn]" in read
    assert 'effect    = "Deny"' in tls and 'variable = "aws:SecureTransport"' in tls and 'values   = ["false"]' in tls
    assert "s3:ListBucket" not in CODE and "website" not in CODE


def test_each_origin_is_reached_only_through_oac() -> None:
    bucket = block('resource "aws_cloudfront_origin_access_control" "site_bucket"', SITE)
    functions = block('resource "aws_cloudfront_origin_access_control" "demo_functions"', SITE)
    for oac, kind in ((bucket, "s3"), (functions, "lambda")):
        assert f'origin_access_control_origin_type = "{kind}"' in oac
        assert 'signing_behavior                  = "always"' in oac and 'signing_protocol                  = "sigv4"' in oac
    origins = nested(DISTRIBUTION, "origin")
    assert [re.search(r'origin_id\s+= "(\w+)"', o).group(1) for o in origins] == ["bucket", "read", "break"]  # type: ignore[union-attr]
    assert "aws_cloudfront_origin_access_control.site_bucket.id" in origins[0]
    for origin in origins[1:]:
        assert "aws_cloudfront_origin_access_control.demo_functions.id" in origin
        assert 'origin_protocol_policy = "https-only"' in origin


def test_the_function_urls_grant_cloudfront_both_invokes_for_this_distribution_only() -> None:
    grants = dict(re.findall(r'^resource "aws_lambda_permission" "(\w+)" \{\n(.*?)\n\}$', SITE, re.M | re.S))
    assert sorted(grants) == ["site_break_invoke", "site_break_url", "site_read_invoke", "site_read_url"]
    functions = {"read": "module.demo_read.function_name", "break": "aws_lambda_function.demo_break.function_name"}
    for name, body in grants.items():
        target = name.split("_")[1]
        assert re.search(rf"function_name\s+= {re.escape(functions[target])}$", body, re.M), name
        assert re.search(r'principal\s+= "cloudfront.amazonaws.com"$', body, re.M), name
        assert re.search(r"source_arn\s+= aws_cloudfront_distribution.site.arn$", body, re.M), name
        if name.endswith("_url"):
            assert re.search(r'action\s+= "lambda:InvokeFunctionUrl"$', body, re.M), name
            assert re.search(r'function_url_auth_type = "AWS_IAM"$', body, re.M), name
        else:
            # Only by way of the URL: never a direct invoke.
            assert re.search(r'action\s+= "lambda:InvokeFunction"$', body, re.M), name
            assert re.search(r"invoked_via_function_url = true$", body, re.M), name


def behaviors() -> dict[str, str]:
    found = {"default": nested(DISTRIBUTION, "default_cache_behavior")[0]}
    for body in nested(DISTRIBUTION, "ordered_cache_behavior"):
        found[re.search(r'path_pattern\s+= "([^"]+)"', body).group(1)] = body  # type: ignore[union-attr]
    return found


def test_three_behaviors_the_break_first_each_with_both_edge_functions() -> None:
    found = behaviors()
    # Ordered: /api/break must take precedence over /api/*. The Free plan allows 5.
    assert list(found) == ["default", "/api/break", "/api/*"]
    want = {
        "default": ("bucket", "caching_optimized", None),
        "/api/break": ("break", "caching_disabled", "all_viewer_except_host"),
        "/api/*": ("read", "caching_optimized", "all_viewer_except_host"),
    }
    for path, (origin, cache, request_policy) in want.items():
        body = found[path]
        assert re.search(rf'target_origin_id\s+= "{origin}"', body), path
        assert re.search(rf"cache_policy_id\s+= data.aws_cloudfront_cache_policy.{cache}.id", body), path
        if request_policy is None:
            assert "origin_request_policy_id" not in body, path
        else:
            assert f"origin_request_policy_id = data.aws_cloudfront_origin_request_policy.{request_policy}.id" in body, path
        # Every method reaches the edge function, which answers 405 with an ErrorBody.
        assert re.search(r"allowed_methods\s+= local.every_method", body), path
        associations = nested(body, "function_association", "    ")
        assert [re.search(r'event_type\s+= "([\w-]+)"', a).group(1) for a in associations] == ["viewer-request", "viewer-response"]  # type: ignore[union-attr]
        assert "aws_cloudfront_function.viewer_request.arn" in associations[0] and "aws_cloudfront_function.viewer_response.arn" in associations[1]
    assert f"every_method        = {EVERY_METHOD}" in SITE


def test_only_managed_policies_no_legacy_settings_no_logs() -> None:
    assert re.findall(r'name = "(Managed-[\w-]+)"', SITE) == ["Managed-CachingOptimized", "Managed-CachingDisabled", "Managed-AllViewerExceptHostHeader"]
    for refused in ("forwarded_values", "aws_cloudfront_cache_policy\" \"", "aws_cloudfront_response_headers_policy", "logging_config", "lambda_function_association", "realtime_log"):
        assert refused not in CODE.replace('data "aws_cloudfront_cache_policy" "', ""), refused
    # CloudFront's own certificate, or the domain's (domain.tf) once validated,
    # SNI only (a dedicated IP is $600 a month), TLS 1.2 or later.
    assert nested(DISTRIBUTION, "viewer_certificate") == [
        "    cloudfront_default_certificate = !local.site_domain_on\n"
        "    acm_certificate_arn            = one(aws_acm_certificate_validation.site[*].certificate_arn)\n"
        "    ssl_support_method             = local.site_domain_on ? \"sni-only\" : null\n"
        "    minimum_protocol_version       = local.site_domain_on ? \"TLSv1.2_2021\" : null"
    ]
    assert "  aliases             = local.site_domain_on ? [local.site_domain] : []" in DISTRIBUTION


def test_the_edge_functions_are_the_tested_files() -> None:
    for name in ("viewer_request", "viewer_response"):
        fn = block(f'resource "aws_cloudfront_function" "{name}"', SITE)
        assert 'runtime = "cloudfront-js-2.0"' in fn and "publish = true" in fn
        assert (REPO / "web" / "edge" / f"{name.replace('_', '-')}.js").is_file()
    assert 'code    = file("${local.edge_functions_path}/viewer-response.js")' in block('resource "aws_cloudfront_function" "viewer_response"', SITE)
    # The request function's file, its one SITE_DOMAIN line (edge.test.mjs) given
    # the site's domain; empty, the file as tested.
    request = block('resource "aws_cloudfront_function" "viewer_request"', SITE)
    assert (
        "  code = replace(\n"
        '    file("${local.edge_functions_path}/viewer-request.js"),\n'
        "    \"var SITE_DOMAIN = '';\",\n"
        "    \"var SITE_DOMAIN = '${local.site_domain}';\",\n"
        "  )"
    ) in request
    edge = (REPO / "web" / "edge" / "viewer-request.js").read_text(encoding="utf-8")
    assert edge.count("var SITE_DOMAIN = '';") == 1
    assert 'edge_functions_path = "${path.module}/../web/edge"' in SITE


def test_the_breaks_origin_waits_for_the_break_function() -> None:
    timeout = int(re.search(r"^  timeout = (\d+)$", block('resource "aws_lambda_function" "demo_break"'), re.M).group(1))  # type: ignore[union-attr]
    origin = nested(DISTRIBUTION, "origin")[2]
    wait = int(re.search(r"origin_read_timeout = (\d+)", origin).group(1))  # type: ignore[union-attr]
    assert timeout < wait <= 30


def test_the_api_paths_the_edge_passes_are_the_ones_the_functions_serve() -> None:
    edge = (REPO / "web" / "edge" / "viewer-request.js").read_text(encoding="utf-8")
    assert "uri === '/api/live' || uri === '/api/incidents' || INCIDENT.test(uri)" in edge
    assert "if (uri === '/api/break') return POST;" in edge
    read = (REPO / "demo" / "sentinelops_demo" / "handler.py").read_text(encoding="utf-8")
    assert 'if path == "/api/live":' in read and 'if path == "/api/incidents":' in read
    assert handler.INCIDENT_PATH.fullmatch("/api/incidents/checkout-api-20261126T183624Z")
    assert break_handler.PATH == "/api/break"


def test_the_domain_exists_only_when_named_and_its_zone_is_read_never_managed() -> None:
    # Every resource and data source in domain.tf is off without a domain.
    headers = re.findall(r'^(resource|data) "(\w+)" "(\w+)" \{$', DOMAIN, re.M)
    assert sorted((kind, kind_name) for kind, kind_name, _ in headers) == [
        ("data", "aws_route53_zone"),
        ("resource", "aws_acm_certificate"),
        ("resource", "aws_acm_certificate_validation"),
        ("resource", "aws_route53_record"),
        ("resource", "aws_route53_record"),
    ]
    for kind, kind_name, name in headers:
        body = block(f'{kind} "{kind_name}" "{name}"', DOMAIN)
        assert re.search(r"^  (count +=|for_each +=) local\.site_domain_on \?", body, re.M), name
    assert "  site_domain_on = var.apex_domain != \"\"" in DOMAIN
    # The apex is left free (the user's call, 2026-12-03): only the zone's
    # lookup and the site's name use it, and nothing outside domain.tf does.
    code = [line.strip() for line in DOMAIN.splitlines() if not line.lstrip().startswith("#")]
    assert [line for line in code if "var.apex_domain" in line] == [
        'site_domain_on = var.apex_domain != ""',
        'site_domain = local.site_domain_on ? "sentinelops.${var.apex_domain}" : ""',
        "name         = var.apex_domain",
    ]
    for path in (INFRA / "site.tf", INFRA / "outputs.tf"):
        lines = path.read_text(encoding="utf-8").splitlines()
        assert not [line for line in lines if "var.apex_domain" in line and not line.lstrip().startswith("#")], path.name
    # The registration (infra/bootstrap) owns and deletes the zone: never one here,
    # created or imported.
    for owned in ('resource "aws_route53_zone"', "import {", "aws_route53domains"):
        assert owned not in DOMAIN, owned
    zone = block('data "aws_route53_zone" "site"', DOMAIN)
    assert "private_zone = false" in zone
    cert = block('resource "aws_acm_certificate" "site"', DOMAIN)
    assert 'validation_method = "DNS"' in cert and "domain_name       = local.site_domain" in cert
    records = block('resource "aws_route53_record" "site"', DOMAIN)
    assert 'toset(["A", "AAAA"])' in records and "  name     = local.site_domain\n" in records
    assert "aws_cloudfront_distribution.site.domain_name" in records and "aws_cloudfront_distribution.site.hosted_zone_id" in records


def test_the_apex_domain_is_a_plain_domain_name_in_both_stacks() -> None:
    # Written (as sentinelops.<it>) into the request function's code, so nothing
    # but a domain name.
    pattern = 'can(regex("^([a-z0-9]([a-z0-9-]*[a-z0-9])?\\\\.)+[a-z]{2,}$", var.apex_domain))'
    for path in (INFRA / "variables.tf", INFRA / "bootstrap" / "variables.tf"):
        variable = block('variable "apex_domain"', path.read_text(encoding="utf-8"))
        assert 'default     = ""' in variable, path
        assert pattern in variable, path


def test_the_registration_is_local_private_and_never_destroyed() -> None:
    main = (INFRA / "bootstrap" / "main.tf").read_text(encoding="utf-8")
    domain = block('resource "aws_route53domains_domain" "apex"', main)
    assert '  count = var.apex_domain == "" ? 0 : 1' in domain
    assert "  domain_name        = var.apex_domain\n" in domain
    for line in ("auto_renew         = true", "admin_privacy      = true", "registrant_privacy = true", "tech_privacy       = true", "billing_privacy    = true"):
        assert line in domain, line
    assert "prevent_destroy = true" in domain
    contact = block('variable "domain_contact"', (INFRA / "bootstrap" / "variables.tf").read_text(encoding="utf-8"))
    assert "sensitive = true" in contact and "default   = null" in contact
    # The registrant's contacts never reach CI: no stack CI applies registers anything.
    for path in INFRA.glob("*.tf"):
        assert "aws_route53domains" not in path.read_text(encoding="utf-8"), path.name

