# Deploying DataPulse AI on AWS

DataPulse AI runs locally on DuckDB + Docker Compose and deploys to AWS using **Amazon Athena (+ Iceberg)**, **Amazon Bedrock (Claude)**, **S3**, **SNS**, **RDS PostgreSQL 16 (pgvector)**, **ECS Fargate**, and **ADOT (X-Ray + CloudWatch)**.

## Cost-controlled architecture

- **No NAT Gateway by default** (`enable_nat_gateway = false` in `infra/terraform/modules/network`): private ECS tasks reach S3, ECR, and Bedrock via VPC endpoints.
- **Scale-to-zero `demo` environment:** ECS services (`api`, `worker`, `executor`, `dagster`) default to `desired_count = 0`.
  - Start the demo environment: `make aws-up`
  - Stop idle compute immediately: `make aws-down`
- **AWS Budgets:** `infra/terraform/modules/observability/budgets.tf` configures a \$50/month budget with alerts at 80% actual and 100% forecasted spend.

## Least-privilege IAM boundaries

- `datapulse-*-agent-role`:
  - Read-only S3 access to the warehouse bucket.
  - Explicit `Deny` on all S3 writes (`s3:PutObject`, `s3:DeleteObject*`).
  - Explicit `Deny` on `sim/*` simulator ground-truth prefixes.
  - `bedrock:InvokeModel` / `bedrock:Converse` restricted strictly to allowlisted Claude model ARNs.
- `datapulse-*-executor-role`:
  - Sole role permitted to write approved remediation patches to the warehouse bucket.

## CI/CD with GitHub OIDC

[`.github/workflows/deploy-aws.yml`](../.github/workflows/deploy-aws.yml) uses GitHub OIDC (`id-token: write`, `aws-actions/configure-aws-credentials`) with zero long-lived access keys:
- Pull requests run `terraform fmt -check`, `terraform validate`, and `terraform plan`.
- Production/demo `terraform apply` requires manual approval on the `demo` GitHub Environment.
