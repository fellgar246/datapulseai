variable "name_prefix" {
  type = string
}

resource "aws_s3_bucket" "landing" {
  bucket = "${var.name_prefix}-landing"
}

resource "aws_s3_bucket" "warehouse" {
  bucket = "${var.name_prefix}-warehouse"
}

resource "aws_s3_bucket_public_access_block" "landing" {
  bucket                  = aws_s3_bucket.landing.id
  block_public_acls       = true
  block_public_policy     = true
  ignore_public_acls      = true
  restrict_public_buckets = true
}

resource "aws_s3_bucket_public_access_block" "warehouse" {
  bucket                  = aws_s3_bucket.warehouse.id
  block_public_acls       = true
  block_public_policy     = true
  ignore_public_acls      = true
  restrict_public_buckets = true
}

resource "aws_glue_catalog_database" "datapulse" {
  name = replace("${var.name_prefix}_warehouse", "-", "_")
}

resource "aws_athena_workgroup" "datapulse" {
  name = "${var.name_prefix}-wg"
  configuration {
    result_configuration {
      output_location = "s3://${aws_s3_bucket.warehouse.bucket}/athena-results/"
    }
  }
}

output "landing_bucket_arn" {
  value = aws_s3_bucket.landing.arn
}

output "warehouse_bucket_arn" {
  value = aws_s3_bucket.warehouse.arn
}

output "athena_workgroup_name" {
  value = aws_athena_workgroup.datapulse.name
}
