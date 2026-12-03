variable "region" {
  type    = string
  default = "us-east-1"
}

variable "budget_email" {
  description = "Where budget alerts go. Set in terraform.tfvars (gitignored)."
  type        = string
}

variable "activate_cost_tag" {
  description = "Set true ~24h after the first apply, once AWS has seen the cost_center tag."
  type        = bool
  default     = false
}

variable "apex_domain" {
  description = "The domain registered here (Phase 6). The demo site lives at its sentinelops subdomain (infra/domain.tf); the apex is left free for another site. Empty: nothing is registered. Set in terraform.tfvars (gitignored); infra/ takes the same name from the APEX_DOMAIN repo variable."
  type        = string
  default     = ""

  validation {
    condition     = var.apex_domain == "" || can(regex("^([a-z0-9]([a-z0-9-]*[a-z0-9])?\\.)+[a-z]{2,}$", var.apex_domain))
    error_message = "apex_domain is a lowercase domain name, or empty."
  }
}

variable "domain_contact" {
  description = "The domain's registrant, used for all its contacts. Set only in terraform.tfvars (gitignored), never in the repo. Sensitive, but the provider copies it into billing_contact unmarked, so a plan here prints that copy: show plans redacted (2026-12-03). Privacy protection hides it from WHOIS. The email gets the registry's verification link: unverified within about 15 days, the domain is suspended."
  type = object({
    first_name     = string
    last_name      = string
    email          = string
    phone_number   = string # +<country code>.<number>, e.g. +1.2065550100
    address_line_1 = string
    address_line_2 = optional(string)
    city           = string
    state          = optional(string) # the state or province code, where the country has one
    country_code   = string           # ISO 3166 alpha-2, e.g. US
    zip_code       = string
  })
  default   = null
  sensitive = true

  validation {
    condition     = var.apex_domain == "" || var.domain_contact != null
    error_message = "Registering apex_domain needs domain_contact."
  }
}
