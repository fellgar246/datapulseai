"""Security tests for AWS IAM least-privilege policies, VPC endpoints, and OIDC CI/CD."""

from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]


def test_agent_iam_role_forbids_s3_writes_sim_reads_and_restricts_bedrock_models() -> None:
    iam_tf = (REPO_ROOT / "infra/terraform/modules/iam/main.tf").read_text(encoding="utf-8")

    # Explicit Deny on S3 writes for agents
    assert "DenyAllS3WritesForAgents" in iam_tf
    assert "s3:PutObject" in iam_tf
    assert "s3:DeleteObject" in iam_tf

    # Explicit Deny on simulator ground-truth prefix
    assert "DenyReadingSimulatorGroundTruth" in iam_tf
    assert "/sim/*" in iam_tf

    # Bedrock restricted strictly to allowlisted model ARNs (never wildcard "*")
    assert "AllowOnlyApprovedBedrockModels" in iam_tf
    assert "var.allowed_bedrock_model_arns" in iam_tf


def test_network_module_uses_vpc_endpoints_and_disables_nat_gateway_by_default() -> None:
    net_tf = (REPO_ROOT / "infra/terraform/modules/network/main.tf").read_text(encoding="utf-8")
    assert 'variable "enable_nat_gateway"' in net_tf
    assert "default     = false" in net_tf
    assert "com.amazonaws.${var.region}.s3" in net_tf
    assert "com.amazonaws.${var.region}.ecr.api" in net_tf
    assert "com.amazonaws.${var.region}.bedrock-runtime" in net_tf


def test_deploy_workflow_uses_oidc_with_no_static_access_keys() -> None:
    wf = (REPO_ROOT / ".github/workflows/deploy-aws.yml").read_text(encoding="utf-8")
    assert "id-token: write" in wf
    assert "role-to-assume:" in wf
    assert "environment: demo" in wf
    assert "AWS_ACCESS_KEY_ID" not in wf
    assert "AWS_SECRET_ACCESS_KEY" not in wf
