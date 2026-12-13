variable "region" {
  type    = string
  default = "us-east-1"
}

variable "allowed_model_ids" {
  type = list(string)
  default = [
    "anthropic.claude-sonnet-4-6-20250514-v1:0",
    "anthropic.claude-haiku-4-5-20251001-v1:0",
  ]
}

output "allowed_model_arns" {
  value = [
    for id in var.allowed_model_ids :
    "arn:aws:bedrock:${var.region}::foundation-model/${id}"
  ]
}
