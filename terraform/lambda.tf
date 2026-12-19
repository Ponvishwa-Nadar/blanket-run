locals {
  backend_package = "${path.module}/../build/backend.zip"
}

data "aws_iam_policy_document" "lambda_assume_role" {
  statement {
    actions = ["sts:AssumeRole"]

    principals {
      type        = "Service"
      identifiers = ["lambda.amazonaws.com"]
    }
  }
}

resource "aws_cloudwatch_log_group" "api" {
  name              = "/aws/lambda/${var.project_name}-api"
  retention_in_days = 7
}

resource "aws_cloudwatch_log_group" "realtime" {
  name              = "/aws/lambda/${var.project_name}-realtime"
  retention_in_days = 7
}

resource "aws_iam_role" "api_role" {
  name               = "${var.project_name}-api-role"
  assume_role_policy = data.aws_iam_policy_document.lambda_assume_role.json
}

data "aws_iam_policy_document" "api_policy" {
  statement {
    actions = [
      "logs:CreateLogStream",
      "logs:PutLogEvents",
    ]
    resources = ["${aws_cloudwatch_log_group.api.arn}:*"]
  }

  statement {
    actions   = ["dynamodb:GetItem"]
    resources = [
      aws_dynamodb_table.users.arn,
      aws_dynamodb_table.lots.arn,
      aws_dynamodb_table.needs.arn,
      aws_dynamodb_table.claims.arn,
    ]
  }

  statement {
    actions = ["dynamodb:ConditionCheckItem"]
    resources = [
      aws_dynamodb_table.users.arn,
      aws_dynamodb_table.lots.arn,
      aws_dynamodb_table.needs.arn,
    ]
  }

  statement {
    actions = ["dynamodb:Scan"]
    resources = [
      aws_dynamodb_table.users.arn,
      aws_dynamodb_table.lots.arn,
      aws_dynamodb_table.needs.arn,
      aws_dynamodb_table.claims.arn,
    ]
  }

  statement {
    actions   = ["dynamodb:Query"]
    resources = [
      aws_dynamodb_table.needs.arn,
      "${aws_dynamodb_table.needs.arn}/index/StatusIndex",
    ]
  }

  statement {
    actions   = ["dynamodb:PutItem"]
    resources = [
      aws_dynamodb_table.lots.arn,
      aws_dynamodb_table.needs.arn,
      aws_dynamodb_table.claims.arn,
    ]
  }

  statement {
    actions   = ["dynamodb:UpdateItem"]
    resources = [
      aws_dynamodb_table.lots.arn,
      aws_dynamodb_table.needs.arn,
      aws_dynamodb_table.claims.arn,
    ]
  }

  statement {
    actions   = ["ssm:GetParameter"]
    resources = [aws_ssm_parameter.jwt_secret.arn]
  }

  statement {
    actions   = ["geo-places:Geocode"]
    resources = ["arn:${data.aws_partition.current.partition}:geo-places:${var.region}::provider/default"]
  }

  statement {
    actions   = ["geo-routes:CalculateRoutes"]
    resources = ["arn:${data.aws_partition.current.partition}:geo-routes:${var.region}::provider/default"]
  }
}

resource "aws_iam_role_policy" "api_policy" {
  name   = "${var.project_name}-api-policy"
  role   = aws_iam_role.api_role.id
  policy = data.aws_iam_policy_document.api_policy.json
}

resource "aws_iam_role" "realtime_role" {
  name               = "${var.project_name}-realtime-role"
  assume_role_policy = data.aws_iam_policy_document.lambda_assume_role.json
}

data "aws_iam_policy_document" "realtime_policy" {
  statement {
    actions = [
      "logs:CreateLogStream",
      "logs:PutLogEvents",
    ]
    resources = ["${aws_cloudwatch_log_group.realtime.arn}:*"]
  }

  statement {
    actions = [
      "dynamodb:GetItem",
      "dynamodb:PutItem",
      "dynamodb:DeleteItem",
      "dynamodb:Scan",
    ]
    resources = [aws_dynamodb_table.connections.arn]
  }

  statement {
    actions = [
      "dynamodb:GetRecords",
      "dynamodb:GetShardIterator",
      "dynamodb:DescribeStream",
    ]
    resources = [
      aws_dynamodb_table.lots.stream_arn,
      aws_dynamodb_table.needs.stream_arn,
      aws_dynamodb_table.claims.stream_arn,
    ]
  }

  statement {
    actions   = ["dynamodb:ListStreams"]
    resources = ["*"]
  }

  statement {
    actions   = ["execute-api:ManageConnections"]
    resources = ["${aws_apigatewayv2_api.ws.execution_arn}/prod/POST/@connections/*"]
  }

  statement {
    actions   = ["ssm:GetParameter"]
    resources = [aws_ssm_parameter.jwt_secret.arn]
  }
}

resource "aws_iam_role_policy" "realtime_policy" {
  name   = "${var.project_name}-realtime-policy"
  role   = aws_iam_role.realtime_role.id
  policy = data.aws_iam_policy_document.realtime_policy.json
}

locals {
  lambda_env = {
    USERS_TABLE       = aws_dynamodb_table.users.name
    LOTS_TABLE        = aws_dynamodb_table.lots.name
    NEEDS_TABLE       = aws_dynamodb_table.needs.name
    CLAIMS_TABLE      = aws_dynamodb_table.claims.name
    CONNECTIONS_TABLE = aws_dynamodb_table.connections.name
    JWT_PARAM_NAME    = aws_ssm_parameter.jwt_secret.name
    WS_ENDPOINT       = replace(aws_apigatewayv2_stage.ws_prod.invoke_url, "wss://", "https://")
  }
}

resource "aws_lambda_function" "api" {
  function_name    = "${var.project_name}-api"
  role             = aws_iam_role.api_role.arn
  handler          = "api.handler"
  runtime          = "python3.12"
  architectures    = ["x86_64"]
  memory_size      = 512
  timeout          = 15
  filename         = local.backend_package
  source_code_hash = filebase64sha256(local.backend_package)

  environment {
    variables = merge(
      local.lambda_env,
      { CLAIM_TTL_SECONDS = tostring(var.claim_ttl_seconds) }
    )
  }

  depends_on = [
    aws_cloudwatch_log_group.api,
    aws_iam_role_policy.api_policy,
  ]
}

resource "aws_lambda_function" "realtime" {
  function_name    = "${var.project_name}-realtime"
  role             = aws_iam_role.realtime_role.arn
  handler          = "realtime.handler"
  runtime          = "python3.12"
  architectures    = ["x86_64"]
  memory_size      = 256
  timeout          = 30
  filename         = local.backend_package
  source_code_hash = filebase64sha256(local.backend_package)

  environment {
    variables = local.lambda_env
  }

  depends_on = [
    aws_cloudwatch_log_group.realtime,
    aws_iam_role_policy.realtime_policy,
  ]
}

resource "aws_lambda_event_source_mapping" "lots_stream" {
  event_source_arn       = aws_dynamodb_table.lots.stream_arn
  function_name          = aws_lambda_function.realtime.arn
  starting_position      = "LATEST"
  batch_size             = 100
  maximum_retry_attempts = 2
}

resource "aws_lambda_event_source_mapping" "needs_stream" {
  event_source_arn       = aws_dynamodb_table.needs.stream_arn
  function_name          = aws_lambda_function.realtime.arn
  starting_position      = "LATEST"
  batch_size             = 100
  maximum_retry_attempts = 2
}

resource "aws_lambda_event_source_mapping" "claims_stream" {
  event_source_arn       = aws_dynamodb_table.claims.stream_arn
  function_name          = aws_lambda_function.realtime.arn
  starting_position      = "LATEST"
  batch_size             = 100
  maximum_retry_attempts = 2
}

