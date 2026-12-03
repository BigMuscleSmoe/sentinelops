# The site's own domain (Phase 6; BUILD_PLAN.md, "Phase 6 plan"): the
# sentinelops subdomain of the domain registered in infra/bootstrap, only
# while var.apex_domain is set (the APEX_DOMAIN repo variable). Empty,
# nothing here exists and the site keeps its *.cloudfront.net name.
#
# The apex itself is left free for another site (the user's call,
# 2026-12-03): no record here names it, only the site's name and its
# certificate's validation record, both under sentinelops.
#
# The domain is registered in infra/bootstrap, applied locally, so its
# contacts never reach CI. Registering it makes Route 53 create the domain's
# public hosted zone and point the registration at that zone's name servers
# (RegisterDomain). The registration's resource owns the zone and deletes it
# with the domain, so the zone is read here, never created or imported: this
# stack writes only the site's records into it, and attaches it to the site's
# Free plan (site.tf), which then covers the zone, its records (50 at most,
# another site's on the apex included), and its queries. A plan takes one
# apex domain and a zone that covers the distribution's name, as the apex's
# zone covers its subdomains.
#
# The certificate is ACM's, free on the plan, in us-east-1 as CloudFront
# requires (this provider's region), for the site's name alone, validated by
# DNS and renewed by ACM while its validation record stays.

locals {
  site_domain_on = var.apex_domain != ""

  # The site's name. Empty without a domain, which leaves the request
  # function's SITE_DOMAIN line as tested (site.tf).
  site_domain = local.site_domain_on ? "sentinelops.${var.apex_domain}" : ""
}

data "aws_route53_zone" "site" {
  count        = local.site_domain_on ? 1 : 0
  name         = var.apex_domain
  private_zone = false
}

resource "aws_acm_certificate" "site" {
  count             = local.site_domain_on ? 1 : 0
  domain_name       = local.site_domain
  validation_method = "DNS"

  lifecycle {
    create_before_destroy = true
  }
}

resource "aws_route53_record" "site_certificate" {
  count   = local.site_domain_on ? 1 : 0
  zone_id = data.aws_route53_zone.site[0].zone_id
  name    = one(aws_acm_certificate.site[0].domain_validation_options).resource_record_name
  type    = one(aws_acm_certificate.site[0].domain_validation_options).resource_record_type
  records = [one(aws_acm_certificate.site[0].domain_validation_options).resource_record_value]
  ttl     = 300
}

resource "aws_acm_certificate_validation" "site" {
  count                   = local.site_domain_on ? 1 : 0
  certificate_arn         = aws_acm_certificate.site[0].arn
  validation_record_fqdns = [aws_route53_record.site_certificate[0].fqdn]
}

# The site's name to the distribution, over IPv4 and IPv6 (the distribution
# has both). Alias queries to CloudFront are free, on the plan or off it.
resource "aws_route53_record" "site" {
  for_each = local.site_domain_on ? toset(["A", "AAAA"]) : toset([])
  zone_id  = data.aws_route53_zone.site[0].zone_id
  name     = local.site_domain
  type     = each.key

  alias {
    name                   = aws_cloudfront_distribution.site.domain_name
    zone_id                = aws_cloudfront_distribution.site.hosted_zone_id
    evaluate_target_health = false
  }
}
