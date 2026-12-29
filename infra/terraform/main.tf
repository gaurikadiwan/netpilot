# Sample module for tf_plan_analyze. Targets LocalStack only: the endpoints
# below point at localhost and the credentials are LocalStack placeholders.
#
# Some of these settings are bad on purpose, so the tool has risks to find.

terraform {
  required_version = ">= 1.5"
  required_providers {
    aws = {
      source  = "hashicorp/aws"
      version = "~> 6.0"
    }
  }
}

provider "aws" {
  region                      = "ap-southeast-2"
  access_key                  = "test"
  secret_key                  = "test"
  s3_use_path_style           = true
  skip_credentials_validation = true
  skip_metadata_api_check     = true
  skip_requesting_account_id  = true

  endpoints {
    ec2 = "http://localhost:4566"
    iam = "http://localhost:4566"
    s3  = "http://localhost:4566"
    sts = "http://localhost:4566"
  }
}

resource "aws_s3_bucket" "config_backups" {
  bucket = "netpilot-config-backups"
}

# Bad on purpose: SSH open to the internet.
resource "aws_security_group" "mgmt" {
  name        = "netpilot-mgmt"
  description = "Management access to simulated network nodes"

  ingress {
    description = "SSH"
    from_port   = 22
    to_port     = 22
    protocol    = "tcp"
    cidr_blocks = ["0.0.0.0/0"]
  }
}

# Bad on purpose: allows everything.
resource "aws_iam_policy" "automation" {
  name = "netpilot-automation"
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect   = "Allow"
      Action   = "*"
      Resource = "*"
    }]
  })
}
