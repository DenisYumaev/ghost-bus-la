# Deploy on merge (ADR-030; infra spec, section 6). GitHub Actions proves who it is with a
# short-lived OIDC token (a signed statement from GitHub naming the repository and branch a
# job runs for); AWS trades it for credentials that last one deploy. There is no access key to
# store, leak, or rotate (hard rule 9).

variable "github_repository" {
  description = "owner/name of the repository allowed to deploy. Case-sensitive, as GitHub writes it in the token."
  type        = string
  default     = "DenisYumaev/ghost-bus-la"
}

# One per AWS account: it tells IAM to accept tokens signed by GitHub. On its own it grants
# nothing; each role's trust policy decides which repository and branch may assume it.
resource "aws_iam_openid_connect_provider" "github" {
  url            = "https://token.actions.githubusercontent.com"
  client_id_list = ["sts.amazonaws.com"]
}

resource "aws_iam_role" "github_deploy" {
  name                 = "ghost-bus-la-github-deploy"
  description          = "GitHub Actions on main: run the app deploy on the VM through SSM. Nothing else."
  max_session_duration = 3600

  assume_role_policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect    = "Allow"
      Principal = { Federated = aws_iam_openid_connect_provider.github.arn }
      Action    = "sts:AssumeRoleWithWebIdentity"
      Condition = {
        # Exact match, no wildcard: only a job running for this repository's main branch.
        # Pull requests (including from forks), other branches, tags and other repositories
        # carry a different subject and are refused.
        StringEquals = {
          "token.actions.githubusercontent.com:sub" = "repo:${var.github_repository}:ref:refs/heads/main"
          "token.actions.githubusercontent.com:aud" = "sts.amazonaws.com"
        }
      }
    }]
  })
}

resource "aws_iam_role_policy" "github_deploy" {
  name = "run-deploy-on-the-vm"
  role = aws_iam_role.github_deploy.id

  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      {
        # Run a shell script on this one instance. No S3, no parameters, no EC2 changes: the
        # VM reads its own secrets with its own role.
        Sid    = "RunCommandOnTheVm"
        Effect = "Allow"
        Action = "ssm:SendCommand"
        Resource = [
          aws_instance.app.arn,
          "arn:aws:ssm:us-west-2::document/AWS-RunShellScript",
        ]
      },
      {
        # Read the command's result. This action has no resource-level permissions in IAM, so
        # "*" is the only form it accepts; it can only read command output.
        Sid      = "ReadCommandResult"
        Effect   = "Allow"
        Action   = "ssm:GetCommandInvocation"
        Resource = "*"
      },
    ]
  })
}

# The inline policy above is the role's only permission, and Terraform enforces it: a policy
# added to this role by hand or by another resource shows up in the next plan as a removal.
resource "aws_iam_role_policies_exclusive" "github_deploy" {
  role_name    = aws_iam_role.github_deploy.name
  policy_names = [aws_iam_role_policy.github_deploy.name]
}

resource "aws_iam_role_policy_attachments_exclusive" "github_deploy" {
  role_name   = aws_iam_role.github_deploy.name
  policy_arns = []
}

output "github_deploy_role_arn" {
  description = "Set as the repository secret AWS_DEPLOY_ROLE_ARN (it contains the account ID)."
  value       = aws_iam_role.github_deploy.arn
}
