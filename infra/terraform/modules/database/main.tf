variable "name_prefix" {
  type = string
}

variable "vpc_id" {
  type = string
}

variable "private_subnet_ids" {
  type = list(string)
}

variable "instance_class" {
  type    = string
  default = "db.t4g.micro"
}

resource "aws_db_subnet_group" "metadata" {
  name       = "${var.name_prefix}-pg-subnets"
  subnet_ids = var.private_subnet_ids
}

resource "aws_security_group" "metadata" {
  name        = "${var.name_prefix}-pg-sg"
  description = "PostgreSQL metadata store access from VPC"
  vpc_id      = var.vpc_id
}

resource "aws_db_instance" "metadata" {
  identifier                  = "${var.name_prefix}-metadata"
  engine                      = "postgres"
  engine_version              = "16.4"
  instance_class              = var.instance_class
  allocated_storage           = 20
  db_name                     = "datapulse"
  username                    = "datapulse_admin"
  manage_master_user_password = true
  db_subnet_group_name        = aws_db_subnet_group.metadata.name
  vpc_security_group_ids      = [aws_security_group.metadata.id]
  publicly_accessible         = false
  skip_final_snapshot         = true
}

output "db_endpoint" {
  value = aws_db_instance.metadata.endpoint
}
