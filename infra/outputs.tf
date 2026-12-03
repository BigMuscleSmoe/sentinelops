output "checkout_api_url" {
  value = aws_apigatewayv2_api.checkout.api_endpoint
}

output "checkout_api_function_name" {
  value = module.checkout_api.function_name
}

output "fault_controller_function_name" {
  value = module.fault_controller.function_name
}

output "traffic_generator_function_name" {
  value = module.traffic_generator.function_name
}

output "traffic_burst_function_name" {
  value = module.traffic_burst.function_name
}

output "tools_gateway_url" {
  value = aws_bedrockagentcore_gateway.tools.gateway_url
}

output "agent_runtime_arn" {
  value = aws_bedrockagentcore_agent_runtime.agent.agent_runtime_arn
}

output "trigger_function_name" {
  value = module.trigger.function_name
}

# The Console rule's subject for local runs, and SENTINELOPS_ANTHROPIC_ROLE_ARN.
output "local_sign_in_role_arn" {
  value = aws_iam_role.local_sign_in.arn
}

# For the deploy's ingestion step and the runbook search's checks.
output "runbooks_knowledge_base_id" {
  value = aws_bedrockagent_knowledge_base.runbooks.id
}

output "runbooks_data_source_id" {
  value = aws_bedrockagent_data_source.runbooks.data_source_id
}

output "remediation_function_name" {
  value = aws_lambda_function.remediation.function_name
}

# What the trigger invokes; the kill switch's commands name the function.
output "remediation_alias_arn" {
  value = aws_lambda_alias.remediation_live.arn
}

# The demo's function URLs: SigV4 only, for the deploy's direct smoke test;
# the site's distribution reaches them through OAC (site.tf).
output "demo_read_url" {
  value = aws_lambda_function_url.demo_read.function_url
}

output "demo_break_url" {
  value = aws_lambda_function_url.demo_break.function_url
}

# The site (site.tf): what the deploy job syncs to and invalidates, and where
# its edge smoke test sends requests. The URL is no secret, but it stays out of
# the public Actions logs until Phase 6 links it.
output "site_bucket" {
  value = aws_s3_bucket.site.id
}

output "site_distribution_id" {
  value = aws_cloudfront_distribution.site.id
}

output "site_url" {
  value     = local.site_domain_on ? "https://${local.site_domain}/" : "https://${aws_cloudfront_distribution.site.domain_name}/"
  sensitive = true
}

# The distribution's own name, which sends a page to site_url once the site
# has a domain (the deploy's smoke test checks it).
output "site_default_url" {
  value     = "https://${aws_cloudfront_distribution.site.domain_name}/"
  sensitive = true
}
