variable "region" {
  type        = string
  description = "AWS region to deploy into"
  default     = "ap-south-1"
}

variable "project_name" {
  type        = string
  description = "Prefix and Project tag for all resources"
  default     = "blanket-run"
}

variable "claim_ttl_seconds" {
  type        = number
  description = "Reservation duration before uncollected claims expire, in seconds"
  default     = 1800

  validation {
    condition     = var.claim_ttl_seconds > 0 && floor(var.claim_ttl_seconds) == var.claim_ttl_seconds
    error_message = "claim_ttl_seconds must be a positive whole number."
  }
}

