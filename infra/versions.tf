terraform {
  required_version = ">= 1.11"

  required_providers {
    # 6.69.0 or later for aws_pricingplanmanager_subscription (the site's
    # flat-rate plan); 6.73.0 the newest out 14 days on 2026-12-01. Patches
    # only: a minor upgrade is its own change, with a plan showing nothing else.
    aws = {
      source  = "hashicorp/aws"
      version = "~> 6.73.0"
    }
    archive = {
      source  = "hashicorp/archive"
      version = "~> 2.7"
    }
  }

  # Bucket is passed at init time so the account ID isn't committed:
  #   terraform init -backend-config="bucket=sentinelops-tfstate-<account_id>"
  backend "s3" {
    key          = "sentinelops/terraform.tfstate"
    region       = "us-east-1"
    encrypt      = true
    use_lockfile = true
  }
}

provider "aws" {
  region = var.region

  default_tags {
    tags = {
      cost_center = "sentinelops"
      managed_by  = "terraform"
    }
  }
}
