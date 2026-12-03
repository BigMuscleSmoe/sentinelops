# The demo's page and its API behind one CloudFront distribution (BUILD_PLAN.md,
# Phase 5 plan, "Hosting" and "The shape"; "Phase 5, evening 5"), on the
# site's own domain, the sentinelops subdomain of var.apex_domain, once that's
# set (domain.tf), else on the default *.cloudfront.net name:
#
#   /              the page: a private bucket, read through OAC
#   /api/break     the break function's URL, through OAC, never cached
#   /api/*         the read function's URL, through OAC, cached by the answer's
#                  Cache-Control (2 or 15 s; 300 for a closed incident)
#
# The browser holds no credential and talks to one origin; the bucket and both
# URLs answer only this distribution's signed requests. A viewer-request
# function (web/edge/viewer-request.js) answers unknown paths and methods at
# the edge and sets x-sentinelops-viewer; a viewer-response function
# (web/edge/viewer-response.js) adds the security headers.
#
# Cost: $0 a month on CloudFront's flat-rate Free plan: 1M requests and 100 GB,
# no overage charge ever (past it, delivery may slow); the web ACL, its rule,
# and its requests are the plan's. Requests the rate rule blocks never count.
# The bucket holds under 1 MB: under $0.01. Without the plan the web ACL alone
# would be about $6 a month (COSTS.md).
#
# While subscribed, CloudFront refuses to delete the distribution or to remove
# or replace its web ACL; destroying the subscription cancels a Free plan at
# once (the provider's docs).

locals {
  site                = "sentinelops-site"
  read_url_host       = trimsuffix(trimprefix(aws_lambda_function_url.demo_read.function_url, "https://"), "/")
  break_url_host      = trimsuffix(trimprefix(aws_lambda_function_url.demo_break.function_url, "https://"), "/")
  every_method        = ["GET", "HEAD", "OPTIONS", "PUT", "POST", "PATCH", "DELETE"]
  edge_functions_path = "${path.module}/../web/edge"
}

# --- the bucket ----------------------------------------------------------------
#
# The build (web/dist/), synced by the deploy job after each apply: hashed
# assets cached a year, index.html revalidated each time. Nothing reads it but
# this distribution.

resource "aws_s3_bucket" "site" {
  bucket_prefix = "${local.site}-"
  # Rebuilt from git on every deploy: nothing in it to keep.
  force_destroy = true
}

resource "aws_s3_bucket_public_access_block" "site" {
  bucket                  = aws_s3_bucket.site.id
  block_public_acls       = true
  block_public_policy     = true
  ignore_public_acls      = true
  restrict_public_buckets = true
}

resource "aws_s3_bucket_ownership_controls" "site" {
  bucket = aws_s3_bucket.site.id

  rule {
    object_ownership = "BucketOwnerEnforced"
  }
}

resource "aws_s3_bucket_server_side_encryption_configuration" "site" {
  bucket = aws_s3_bucket.site.id

  rule {
    apply_server_side_encryption_by_default {
      sse_algorithm = "AES256"
    }
  }
}

# This distribution may read objects, nothing else may read anything, and no
# request without TLS is served. No s3:ListBucket: a missing key is 403 at
# the bucket, and the edge answers every path it doesn't serve with 404 first.
data "aws_iam_policy_document" "site_bucket" {
  statement {
    sid       = "ThisDistributionReads"
    actions   = ["s3:GetObject"]
    resources = ["${aws_s3_bucket.site.arn}/*"]

    principals {
      type        = "Service"
      identifiers = ["cloudfront.amazonaws.com"]
    }

    condition {
      test     = "StringEquals"
      variable = "AWS:SourceArn"
      values   = [aws_cloudfront_distribution.site.arn]
    }
  }

  statement {
    sid       = "TlsOnly"
    effect    = "Deny"
    actions   = ["s3:*"]
    resources = [aws_s3_bucket.site.arn, "${aws_s3_bucket.site.arn}/*"]

    principals {
      type        = "*"
      identifiers = ["*"]
    }

    condition {
      test     = "Bool"
      variable = "aws:SecureTransport"
      values   = ["false"]
    }
  }
}

resource "aws_s3_bucket_policy" "site" {
  bucket = aws_s3_bucket.site.id
  policy = data.aws_iam_policy_document.site_bucket.json

  depends_on = [aws_s3_bucket_public_access_block.site]
}

# --- origin access ---------------------------------------------------------------

resource "aws_cloudfront_origin_access_control" "site_bucket" {
  name                              = "${local.site}-bucket"
  description                       = "The demo page's bucket: signed reads from the site's distribution only"
  origin_access_control_origin_type = "s3"
  signing_behavior                  = "always"
  signing_protocol                  = "sigv4"
}

# Both function URLs. A POST's body must be signed too, so the page sends its
# SHA-256 in x-amz-content-sha256 (Lambda takes no unsigned payload); the edge
# refuses a break without one.
resource "aws_cloudfront_origin_access_control" "demo_functions" {
  name                              = "${local.site}-functions"
  description                       = "The demo's read and break function URLs: signed calls from the site's distribution only"
  origin_access_control_origin_type = "lambda"
  signing_behavior                  = "always"
  signing_protocol                  = "sigv4"
}

# Since October 2025 a URL call needs both InvokeFunctionUrl and
# InvokeFunction (Lambda Developer Guide, "Control access to Lambda function
# URLs"). Each is granted to CloudFront for this distribution only, and
# InvokeFunction only by way of the URL (lambda:InvokedViaFunctionUrl).
resource "aws_lambda_permission" "site_read_url" {
  statement_id           = "site-invoke-url"
  action                 = "lambda:InvokeFunctionUrl"
  function_name          = module.demo_read.function_name
  principal              = "cloudfront.amazonaws.com"
  source_arn             = aws_cloudfront_distribution.site.arn
  function_url_auth_type = "AWS_IAM"
}

resource "aws_lambda_permission" "site_read_invoke" {
  statement_id             = "site-invoke"
  action                   = "lambda:InvokeFunction"
  function_name            = module.demo_read.function_name
  principal                = "cloudfront.amazonaws.com"
  source_arn               = aws_cloudfront_distribution.site.arn
  invoked_via_function_url = true
}

resource "aws_lambda_permission" "site_break_url" {
  statement_id           = "site-invoke-url"
  action                 = "lambda:InvokeFunctionUrl"
  function_name          = aws_lambda_function.demo_break.function_name
  principal              = "cloudfront.amazonaws.com"
  source_arn             = aws_cloudfront_distribution.site.arn
  function_url_auth_type = "AWS_IAM"
}

resource "aws_lambda_permission" "site_break_invoke" {
  statement_id             = "site-invoke"
  action                   = "lambda:InvokeFunction"
  function_name            = aws_lambda_function.demo_break.function_name
  principal                = "cloudfront.amazonaws.com"
  source_arn               = aws_cloudfront_distribution.site.arn
  invoked_via_function_url = true
}

# --- the edge functions ------------------------------------------------------------
#
# CloudFront Functions (not Lambda@Edge, which the plan bills): their
# invocations are the plan's, and they log nothing, so no log group exists.

resource "aws_cloudfront_function" "viewer_request" {
  name    = "${local.site}-viewer-request"
  comment = "The edge rules: 404 and 405, no query or cookies, x-sentinelops-viewer from the viewer's IP"
  runtime = "cloudfront-js-2.0"
  publish = true
  # The site's domain written into the file's SITE_DOMAIN line (empty, the
  # file as tested, unchanged): a page asked for by any other name is sent
  # there. apex_domain's validation keeps it a plain domain name.
  code = replace(
    file("${local.edge_functions_path}/viewer-request.js"),
    "var SITE_DOMAIN = '';",
    "var SITE_DOMAIN = '${local.site_domain}';",
  )
}

resource "aws_cloudfront_function" "viewer_response" {
  name    = "${local.site}-viewer-response"
  comment = "The security headers on every response"
  runtime = "cloudfront-js-2.0"
  publish = true
  code    = file("${local.edge_functions_path}/viewer-response.js")
}

# --- the rate rule -----------------------------------------------------------------
#
# The plan's per-IP limit (decision (c), the user's, 2026-11-26): an address
# past 1,000 requests in 5 minutes is blocked (WAF's own 403) until it falls
# back under. A watcher polling every 2 s sends 150; two viewers behind one
# address during a live run stay under it. The plan's web ACL must stay
# attached while subscribed. No sampled requests: they would keep viewers'
# addresses and headers. Its CloudWatch metrics are free.

resource "aws_wafv2_web_acl" "site" {
  name        = local.site
  description = "The demo page: one per-IP rate rule"
  scope       = "CLOUDFRONT"

  default_action {
    allow {}
  }

  rule {
    name     = "per-ip-rate"
    priority = 0

    action {
      block {}
    }

    statement {
      rate_based_statement {
        limit                 = 1000
        evaluation_window_sec = 300
        aggregate_key_type    = "IP"
      }
    }

    visibility_config {
      cloudwatch_metrics_enabled = true
      metric_name                = "${local.site}-per-ip-rate"
      sampled_requests_enabled   = false
    }
  }

  visibility_config {
    cloudwatch_metrics_enabled = true
    metric_name                = local.site
    sampled_requests_enabled   = false
  }
}

# --- the distribution ----------------------------------------------------------------
#
# Only AWS's managed cache and origin request policies (custom ones need the
# Business plan) and no legacy forwarded_values (the plan refuses it).
# CachingOptimized keys on the path and the normalized Accept-Encoding only,
# so no query string, cookie, or header can make a request miss the cache;
# its 1 s minimum TTL honors the read function's max-age of 2. Every
# behavior allows every method so the edge function answers 405 with an
# ErrorBody, not CloudFront's 403. No access logs (Free has none, and they
# hold URIs and user agents).

data "aws_cloudfront_cache_policy" "caching_optimized" {
  name = "Managed-CachingOptimized"
}

data "aws_cloudfront_cache_policy" "caching_disabled" {
  name = "Managed-CachingDisabled"
}

# Every viewer header but Host (OAC signs for the URL's own host), so the
# break function gets content-type, x-amz-content-sha256, and the edge's
# x-sentinelops-viewer. Not part of any cache key.
data "aws_cloudfront_origin_request_policy" "all_viewer_except_host" {
  name = "Managed-AllViewerExceptHostHeader"
}

resource "aws_cloudfront_distribution" "site" {
  enabled             = true
  comment             = "SentinelOps: the demo page and its API"
  default_root_object = "index.html"
  http_version        = "http2and3"
  is_ipv6_enabled     = true
  web_acl_id          = aws_wafv2_web_acl.site.arn
  aliases             = local.site_domain_on ? [local.site_domain] : []

  origin {
    origin_id                = "bucket"
    domain_name              = aws_s3_bucket.site.bucket_regional_domain_name
    origin_access_control_id = aws_cloudfront_origin_access_control.site_bucket.id
  }

  origin {
    origin_id                = "read"
    domain_name              = local.read_url_host
    origin_access_control_id = aws_cloudfront_origin_access_control.demo_functions.id

    custom_origin_config {
      http_port              = 80
      https_port             = 443
      origin_protocol_policy = "https-only"
      origin_ssl_protocols   = ["TLSv1.2"]
    }
  }

  origin {
    origin_id                = "break"
    domain_name              = local.break_url_host
    origin_access_control_id = aws_cloudfront_origin_access_control.demo_functions.id

    custom_origin_config {
      http_port              = 80
      https_port             = 443
      origin_protocol_policy = "https-only"
      origin_ssl_protocols   = ["TLSv1.2"]
      # The break function's 25 s timeout, inside CloudFront's 30.
      origin_read_timeout = 30
    }
  }

  # The page.
  default_cache_behavior {
    target_origin_id       = "bucket"
    viewer_protocol_policy = "redirect-to-https"
    allowed_methods        = local.every_method
    cached_methods         = ["GET", "HEAD"]
    cache_policy_id        = data.aws_cloudfront_cache_policy.caching_optimized.id
    compress               = true

    function_association {
      event_type   = "viewer-request"
      function_arn = aws_cloudfront_function.viewer_request.arn
    }

    function_association {
      event_type   = "viewer-response"
      function_arn = aws_cloudfront_function.viewer_response.arn
    }
  }

  # A break: never cached, every request to the function.
  ordered_cache_behavior {
    path_pattern             = "/api/break"
    target_origin_id         = "break"
    viewer_protocol_policy   = "https-only"
    allowed_methods          = local.every_method
    cached_methods           = ["GET", "HEAD"]
    cache_policy_id          = data.aws_cloudfront_cache_policy.caching_disabled.id
    origin_request_policy_id = data.aws_cloudfront_origin_request_policy.all_viewer_except_host.id
    compress                 = true

    function_association {
      event_type   = "viewer-request"
      function_arn = aws_cloudfront_function.viewer_request.arn
    }

    function_association {
      event_type   = "viewer-response"
      function_arn = aws_cloudfront_function.viewer_response.arn
    }
  }

  # The reads: cached for whatever max-age the read function answers with.
  ordered_cache_behavior {
    path_pattern             = "/api/*"
    target_origin_id         = "read"
    viewer_protocol_policy   = "https-only"
    allowed_methods          = local.every_method
    cached_methods           = ["GET", "HEAD"]
    cache_policy_id          = data.aws_cloudfront_cache_policy.caching_optimized.id
    origin_request_policy_id = data.aws_cloudfront_origin_request_policy.all_viewer_except_host.id
    compress                 = true

    function_association {
      event_type   = "viewer-request"
      function_arn = aws_cloudfront_function.viewer_request.arn
    }

    function_association {
      event_type   = "viewer-response"
      function_arn = aws_cloudfront_function.viewer_response.arn
    }
  }

  restrictions {
    geo_restriction {
      restriction_type = "none"
    }
  }

  # The domain's certificate once validated (domain.tf), SNI only (a
  # dedicated IP is $600 a month), TLS 1.2 or later; without a domain,
  # CloudFront's own *.cloudfront.net certificate.
  viewer_certificate {
    cloudfront_default_certificate = !local.site_domain_on
    acm_certificate_arn            = one(aws_acm_certificate_validation.site[*].certificate_arn)
    ssl_support_method             = local.site_domain_on ? "sni-only" : null
    minimum_protocol_version       = local.site_domain_on ? "TLSv1.2_2021" : null
  }
}

# --- the plan ----------------------------------------------------------------------
#
# CloudFront's flat-rate Free plan: exactly one distribution and one web ACL,
# and the domain's hosted zone once there is one (domain.tf), so the plan
# covers the zone, its records, and its queries. A change to resource_arns
# is an in-place associate or disassociate (the provider's source), never a
# new subscription.
# Never a paid tier: FREE is pinned by demo/tests/test_site.py, and a paid
# tier would need approval anyway. An account that isn't eligible fails here
# with a ValidationException, after the distribution and web ACL exist.

resource "aws_pricingplanmanager_subscription" "site" {
  plan_family = "CloudFront"
  plan_tier   = "FREE"
  resource_arns = concat(
    [aws_cloudfront_distribution.site.arn, aws_wafv2_web_acl.site.arn],
    data.aws_route53_zone.site[*].arn,
  )
}
