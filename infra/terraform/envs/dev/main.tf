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

module "network" {
  source      = "../../modules/network"
  name_prefix = "datapulse-dev"
  region      = var.region
}

module "data_lake" {
  source      = "../../modules/data_lake"
  name_prefix = "datapulse-dev"
}

module "ai" {
  source = "../../modules/ai"
  region = var.region
}

module "iam" {
  source                     = "../../modules/iam"
  name_prefix                = "datapulse-dev"
  warehouse_bucket_arn       = module.data_lake.warehouse_bucket_arn
  landing_bucket_arn         = module.data_lake.landing_bucket_arn
  allowed_bedrock_model_arns = module.ai.allowed_model_arns
}

module "database" {
  source             = "../../modules/database"
  name_prefix        = "datapulse-dev"
  vpc_id             = module.network.vpc_id
  private_subnet_ids = module.network.private_subnet_ids
}

module "compute" {
  source                 = "../../modules/compute"
  name_prefix            = "datapulse-dev"
  private_subnet_ids     = module.network.private_subnet_ids
  desired_count          = 1
  execution_role_arn     = module.iam.ecs_execution_role_arn
  agent_task_role_arn    = module.iam.agent_role_arn
  executor_task_role_arn = module.iam.executor_role_arn
}

module "observability" {
  source             = "../../modules/observability"
  name_prefix        = "datapulse-dev"
  monthly_budget_usd = "50"
}
