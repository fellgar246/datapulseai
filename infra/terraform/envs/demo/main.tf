terraform {
  required_version = ">= 1.6"
  required_providers {
    aws = {
      source  = "hashicorp/aws"
      version = "~> 5.70"
    }
  }
}

provider "aws" {
  region = var.region
}

variable "region" {
  type    = string
  default = "us-east-1"
}

variable "desired_count" {
  type        = number
  default     = 0
  description = "Demo environment scales to 0 when idle; toggle with `make aws-up` / `make aws-down`."
}

module "network" {
  source      = "../../modules/network"
  name_prefix = "datapulse-demo"
  region      = var.region
}

module "data_lake" {
  source      = "../../modules/data_lake"
  name_prefix = "datapulse-demo"
}

module "ai" {
  source = "../../modules/ai"
  region = var.region
}

module "iam" {
  source                     = "../../modules/iam"
  name_prefix                = "datapulse-demo"
  warehouse_bucket_arn       = module.data_lake.warehouse_bucket_arn
  landing_bucket_arn         = module.data_lake.landing_bucket_arn
  allowed_bedrock_model_arns = module.ai.allowed_model_arns
}

module "database" {
  source             = "../../modules/database"
  name_prefix        = "datapulse-demo"
  vpc_id             = module.network.vpc_id
  private_subnet_ids = module.network.private_subnet_ids
}

module "compute" {
  source                 = "../../modules/compute"
  name_prefix            = "datapulse-demo"
  private_subnet_ids     = module.network.private_subnet_ids
  desired_count          = var.desired_count
  execution_role_arn     = module.iam.ecs_execution_role_arn
  agent_task_role_arn    = module.iam.agent_role_arn
  executor_task_role_arn = module.iam.executor_role_arn
}

module "observability" {
  source             = "../../modules/observability"
  name_prefix        = "datapulse-demo"
  monthly_budget_usd = "50"
}
