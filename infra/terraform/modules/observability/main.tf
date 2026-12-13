variable "name_prefix" {
  type = string
}

variable "monthly_budget_usd" {
  type    = string
  default = "50"
}

variable "alert_email" {
  type    = string
  default = "alerts@datapulse.local"
}

resource "aws_cloudwatch_log_group" "datapulse" {
  name              = "/datapulse/${var.name_prefix}"
  retention_in_days = 14
}

resource "aws_ssm_parameter" "adot_config" {
  name = "/datapulse/${var.name_prefix}/adot-collector-config"
  type = "String"
  value = yamlencode({
    receivers = { otlp = { protocols = { grpc = {}, http = {} } } }
    exporters = { awsxray = {}, awsemf = {} }
    service = {
      pipelines = {
        traces  = { receivers = ["otlp"], exporters = ["awsxray"] }
        metrics = { receivers = ["otlp"], exporters = ["awsemf"] }
      }
    }
  })
}
