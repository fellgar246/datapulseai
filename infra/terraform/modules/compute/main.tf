variable "name_prefix" {
  type = string
}

variable "private_subnet_ids" {
  type = list(string)
}

variable "desired_count" {
  type        = number
  default     = 0
  description = "Set to 0 in demo to scale ECS services down when idle."
}

variable "execution_role_arn" {
  type = string
}

variable "agent_task_role_arn" {
  type = string
}

variable "executor_task_role_arn" {
  type = string
}

resource "aws_ecs_cluster" "main" {
  name = "${var.name_prefix}-cluster"
}

locals {
  services = {
    api      = { cpu = 512, memory = 1024, role = var.agent_task_role_arn }
    worker   = { cpu = 512, memory = 1024, role = var.agent_task_role_arn }
    executor = { cpu = 256, memory = 512, role = var.executor_task_role_arn }
    dagster  = { cpu = 512, memory = 1024, role = var.agent_task_role_arn }
  }
}

resource "aws_ecs_task_definition" "service" {
  for_each                 = local.services
  family                   = "${var.name_prefix}-${each.key}"
  requires_compatibilities = ["FARGATE"]
  network_mode             = "awsvpc"
  cpu                      = tostring(each.value.cpu)
  memory                   = tostring(each.value.memory)
  execution_role_arn       = var.execution_role_arn
  task_role_arn            = each.value.role

  container_definitions = jsonencode([
    {
      name      = each.key
      image     = "public.ecr.aws/docker/library/python:3.12-slim"
      essential = true
    }
  ])
}

resource "aws_ecs_service" "service" {
  for_each        = local.services
  name            = "${var.name_prefix}-${each.key}"
  cluster         = aws_ecs_cluster.main.id
  task_definition = aws_ecs_task_definition.service[each.key].arn
  desired_count   = var.desired_count
  launch_type     = "FARGATE"

  network_configuration {
    subnets          = var.private_subnet_ids
    assign_public_ip = false
  }
}

output "cluster_name" {
  value = aws_ecs_cluster.main.name
}
