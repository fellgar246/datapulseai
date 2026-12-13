variable "name_prefix" {
  type = string
}

variable "warehouse_bucket_arn" {
  type = string
}

variable "landing_bucket_arn" {
  type = string
}

variable "allowed_bedrock_model_arns" {
  type = list(string)
}

data "aws_iam_policy_document" "ecs_assume_role" {
  statement {
    actions = ["sts:AssumeRole"]
    principals {
      type        = "Service"
      identifiers = ["ecs-tasks.amazonaws.com"]
    }
  }
}

resource "aws_iam_role" "ecs_execution" {
  name               = "${var.name_prefix}-ecs-execution"
  assume_role_policy = data.aws_iam_policy_document.ecs_assume_role.json
}

resource "aws_iam_role" "agent" {
  name               = "${var.name_prefix}-agent-role"
  assume_role_policy = data.aws_iam_policy_document.ecs_assume_role.json
}

resource "aws_iam_role_policy" "agent_least_privilege" {
  name = "${var.name_prefix}-agent-policy"
  role = aws_iam_role.agent.id
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      {
        Sid      = "AllowReadWarehouseDataOnly"
        Effect   = "Allow"
        Action   = ["s3:GetObject", "s3:ListBucket"]
        Resource = [var.warehouse_bucket_arn, "${var.warehouse_bucket_arn}/*"]
      },
      {
        Sid      = "DenyAllS3WritesForAgents"
        Effect   = "Deny"
        Action   = ["s3:PutObject", "s3:DeleteObject", "s3:DeleteObjectVersion"]
        Resource = ["*"]
      },
      {
        Sid      = "DenyReadingSimulatorGroundTruth"
        Effect   = "Deny"
        Action   = ["s3:GetObject", "s3:ListBucket"]
        Resource = ["${var.warehouse_bucket_arn}/sim/*", "${var.landing_bucket_arn}/sim/*"]
      },
      {
        Sid      = "AllowOnlyApprovedBedrockModels"
        Effect   = "Allow"
        Action   = ["bedrock:InvokeModel", "bedrock:Converse"]
        Resource = var.allowed_bedrock_model_arns
      }
    ]
  })
}

resource "aws_iam_role" "executor" {
  name               = "${var.name_prefix}-executor-role"
  assume_role_policy = data.aws_iam_policy_document.ecs_assume_role.json
}

resource "aws_iam_role_policy" "executor_warehouse_write" {
  name = "${var.name_prefix}-executor-policy"
  role = aws_iam_role.executor.id
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      {
        Sid      = "AllowExecutorWarehouseWrite"
        Effect   = "Allow"
        Action   = ["s3:GetObject", "s3:PutObject", "s3:DeleteObject", "s3:ListBucket"]
        Resource = [var.warehouse_bucket_arn, "${var.warehouse_bucket_arn}/*"]
      }
    ]
  })
}

output "ecs_execution_role_arn" {
  value = aws_iam_role.ecs_execution.arn
}

output "agent_role_arn" {
  value = aws_iam_role.agent.arn
}

output "executor_role_arn" {
  value = aws_iam_role.executor.arn
}
