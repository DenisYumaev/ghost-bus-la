# Offline tests for the deploy-on-merge role (ADR-030; infra spec, section 6): who may assume it,
# and the only things it may do. Mock provider: nothing is created. Run: make tf-test

mock_provider "aws" {

  # The provider validates ARNs, so the mocks must return real-looking ones.
  mock_resource "aws_sns_topic" {
    defaults = {
      arn = "arn:aws:sns:us-west-2:123456789012:ghost-bus-la-ops-alerts"
    }
  }

  mock_resource "aws_iam_openid_connect_provider" {
    defaults = {
      arn = "arn:aws:iam::123456789012:oidc-provider/token.actions.githubusercontent.com"
    }
  }

  mock_resource "aws_instance" {
    defaults = {
      arn = "arn:aws:ec2:us-west-2:123456789012:instance/i-0123456789abcdef0"
    }
  }

  mock_data "aws_caller_identity" {
    defaults = {
      account_id = "123456789012"
    }
  }

  mock_data "aws_ssm_parameter" {
    defaults = {
      value          = "ami-0123456789abcdef0"
      insecure_value = "ami-0123456789abcdef0"
    }
  }

  mock_data "aws_subnet" {
    defaults = {
      id     = "subnet-0123456789abcdef0"
      vpc_id = "vpc-0123456789abcdef0"
    }
  }
}

# The imported data-bucket resources need overrides here too (see data_bucket.tftest.hcl).
override_resource {
  target = aws_s3_bucket.data
  values = {
    arn = "arn:aws:s3:::la-ghost-bus-bronze-123456789012"
  }
}

override_resource {
  target = aws_s3_bucket_versioning.data
  values = {}
}

override_resource {
  target = aws_s3_bucket_public_access_block.data
  values = {}
}

override_resource {
  target = aws_s3_bucket_ownership_controls.data
  values = {}
}

override_resource {
  target = aws_s3_bucket_server_side_encryption_configuration.data
  values = {}
}

override_resource {
  target = aws_s3_bucket_policy.data
  values = {}
}

override_resource {
  target = aws_s3_bucket_lifecycle_configuration.data
  values = {}
}

override_resource {
  target = aws_budgets_budget.monthly
  values = {}
}

variables {
  budget_alert_email = "alerts@example.com"
}

run "only_this_repositorys_main_branch_may_assume_the_role" {
  command = apply

  assert {
    condition     = length(jsondecode(aws_iam_role.github_deploy.assume_role_policy).Statement) == 1
    error_message = "One trust statement: a second one is a second way in."
  }

  assert {
    condition = (
      jsondecode(aws_iam_role.github_deploy.assume_role_policy).Statement[0].Condition
      == {
        StringEquals = {
          "token.actions.githubusercontent.com:sub" = "repo:DenisYumaev@153458646/ghost-bus-la@1454848228:ref:refs/heads/main"
          "token.actions.githubusercontent.com:aud" = "sts.amazonaws.com"
        }
      }
    )
    error_message = "Trust must be an exact match on this repository's main branch and the STS audience: no StringLike, no wildcard, no pull requests."
  }

  # GitHub's immutable subject format (owner@owner-id/name@repository-id). The name-only
  # form is what AWS refused on the first run (2026-12-10), and it would also match a
  # different account that later took over the old name.
  assert {
    condition = can(regex(
      "^repo:[^@/:]+@[0-9]+/[^@/:]+@[0-9]+:ref:refs/heads/main$",
      jsondecode(aws_iam_role.github_deploy.assume_role_policy).Statement[0].Condition.StringEquals["token.actions.githubusercontent.com:sub"]
    ))
    error_message = "The subject must carry the owner and repository IDs, as GitHub writes it for this repository."
  }

  assert {
    condition = (
      jsondecode(aws_iam_role.github_deploy.assume_role_policy).Statement[0].Principal
      == { Federated = "arn:aws:iam::123456789012:oidc-provider/token.actions.githubusercontent.com" }
      && jsondecode(aws_iam_role.github_deploy.assume_role_policy).Statement[0].Action == "sts:AssumeRoleWithWebIdentity"
    )
    error_message = "Only GitHub's OIDC provider may be the principal, and only through web identity."
  }

  assert {
    condition     = aws_iam_openid_connect_provider.github.client_id_list == toset(["sts.amazonaws.com"])
    error_message = "The provider must accept only tokens minted for AWS STS."
  }
}

# The variable itself refuses anything but the ID-bearing form, so a wildcard or the
# name-only prefix can't be passed in from a tfvars file either.
run "a_wildcard_prefix_is_refused" {
  command = plan

  variables {
    github_sub_claim_prefix = "repo:DenisYumaev@153458646/*@1454848228"
  }

  expect_failures = [var.github_sub_claim_prefix]
}

run "a_name_only_prefix_is_refused" {
  command = plan

  variables {
    github_sub_claim_prefix = "repo:DenisYumaev/ghost-bus-la"
  }

  expect_failures = [var.github_sub_claim_prefix]
}

run "the_role_can_only_run_a_command_on_the_vm" {
  command = apply

  assert {
    condition = (
      toset(jsondecode(aws_iam_role_policy.github_deploy.policy).Statement[*].Action)
      == toset(["ssm:SendCommand", "ssm:GetCommandInvocation"])
    )
    error_message = "The deploy role runs one command and reads its result. No S3, no parameters, no IAM, no EC2."
  }

  assert {
    condition = (
      toset([for s in jsondecode(aws_iam_role_policy.github_deploy.policy).Statement : s.Resource if s.Action == "ssm:SendCommand"][0])
      == toset([
        "arn:aws:ec2:us-west-2:123456789012:instance/i-0123456789abcdef0",
        "arn:aws:ssm:us-west-2::document/AWS-RunShellScript",
      ])
    )
    error_message = "SendCommand must name the one instance and the one document, never a wildcard."
  }

  assert {
    condition = alltrue([
      for s in jsondecode(aws_iam_role_policy.github_deploy.policy).Statement : s.Effect == "Allow" && !can(s.NotAction) && !can(s.NotResource)
    ])
    error_message = "Plain allow statements only."
  }

  # Nothing else may grant this role anything: one inline policy, no managed policies.
  assert {
    condition = (
      aws_iam_role_policies_exclusive.github_deploy.policy_names == toset(["run-deploy-on-the-vm"])
      && length(aws_iam_role_policy_attachments_exclusive.github_deploy.policy_arns) == 0
      && aws_iam_role_policies_exclusive.github_deploy.role_name == "ghost-bus-la-github-deploy"
      && aws_iam_role_policy_attachments_exclusive.github_deploy.role_name == "ghost-bus-la-github-deploy"
    )
    error_message = "The deploy role's permissions are exactly the one inline policy; Terraform must own both lists exclusively."
  }
}
