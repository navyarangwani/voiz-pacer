variable "oncall_topic_arn" {
  type        = string
  description = "SNS topic with a confirmed on-call subscription in the deployment region."
}

locals {
  pacer_alarms = {
    DemandWithoutStarts = { threshold = 1, periods = 5, statistic = "Maximum", comparison = "GreaterThanOrEqualToThreshold", missing = "notBreaching" }
    Vendor429           = { threshold = 5, periods = 1, statistic = "Sum", comparison = "GreaterThanOrEqualToThreshold", missing = "notBreaching" }
    OutsideWindow       = { threshold = 1, periods = 1, statistic = "Sum", comparison = "GreaterThanOrEqualToThreshold", missing = "notBreaching" }
    Heartbeat           = { threshold = 1, periods = 3, statistic = "Minimum", comparison = "LessThanThreshold", missing = "breaching" }
  }
}

resource "aws_cloudwatch_metric_alarm" "pacer" {
  for_each            = local.pacer_alarms
  alarm_name          = "voiz-lender-a-${each.key}"
  metric_name         = each.key
  namespace           = "VOIZ/Pacer"
  dimensions          = { Lender = "LENDER_A" }
  period              = 60
  statistic           = each.value.statistic
  evaluation_periods  = each.value.periods
  threshold           = each.value.threshold
  comparison_operator = each.value.comparison
  treat_missing_data  = each.value.missing
  alarm_actions       = [var.oncall_topic_arn]
}
