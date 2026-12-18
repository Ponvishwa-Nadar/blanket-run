resource "aws_apigatewayv2_api" "http" {
  name          = "${var.project_name}-http"
  protocol_type = "HTTP"

  cors_configuration {
    allow_origins = [
      "https://blanket-run.amplify.app",
      "http://localhost:8000",
    ]
    allow_methods = ["GET", "POST", "OPTIONS"]
    allow_headers = ["Authorization", "Content-Type", "Idempotency-Key"]
  }
}

resource "aws_apigatewayv2_integration" "http_api" {
  api_id                 = aws_apigatewayv2_api.http.id
  integration_type       = "AWS_PROXY"
  integration_uri        = aws_lambda_function.api.invoke_arn
  payload_format_version = "2.0"
}

resource "aws_apigatewayv2_authorizer" "jwt" {
  api_id                            = aws_apigatewayv2_api.http.id
  authorizer_type                   = "REQUEST"
  authorizer_uri                    = aws_lambda_function.api.invoke_arn
  authorizer_payload_format_version = "2.0"
  enable_simple_responses           = true
  identity_sources                  = ["$request.header.Authorization"]
  authorizer_result_ttl_in_seconds  = 0
  name                              = "${var.project_name}-authorizer"
}

locals {
  protected_routes = toset([
    "GET /available",
    "GET /my-claims",
    "POST /claims",
    "POST /claims/{id}/cancel",
    "POST /claims/{id}/picked-up",
    "POST /claims/{id}/eta/retry",
    "POST /claims/{id}/delivered",
    "GET /claims/{id}/reroute-options",
    "GET /claims/{id}/route",
    "POST /claims/{id}/reroute",
    "POST /claims/{id}/return",
    "POST /claims/{id}/confirm-return",
    "POST /claims/{id}/reject",
    "GET /point",
    "POST /stock",
    "GET /shelter",
    "POST /needs",
    "POST /needs/{id}/quantity",
    "POST /needs/{id}/cancel",
  ])
}

resource "aws_apigatewayv2_route" "login" {
  api_id             = aws_apigatewayv2_api.http.id
  route_key          = "POST /auth/login"
  target             = "integrations/${aws_apigatewayv2_integration.http_api.id}"
  authorization_type = "NONE"
}

resource "aws_apigatewayv2_route" "protected" {
  for_each           = local.protected_routes
  api_id             = aws_apigatewayv2_api.http.id
  route_key          = each.value
  target             = "integrations/${aws_apigatewayv2_integration.http_api.id}"
  authorization_type = "CUSTOM"
  authorizer_id      = aws_apigatewayv2_authorizer.jwt.id
}

resource "aws_apigatewayv2_stage" "http_default" {
  api_id      = aws_apigatewayv2_api.http.id
  name        = "$default"
  auto_deploy = true

  default_route_settings {
    throttling_rate_limit  = 20
    throttling_burst_limit = 40
  }
}

resource "aws_lambda_permission" "http_routes" {
  statement_id  = "AllowExecutionFromHTTPAPI"
  action        = "lambda:InvokeFunction"
  function_name = aws_lambda_function.api.function_name
  principal     = "apigateway.amazonaws.com"
  source_arn    = "${aws_apigatewayv2_api.http.execution_arn}/*/*"
}

resource "aws_lambda_permission" "http_authorizer" {
  statement_id  = "AllowExecutionFromHTTPAuthorizer"
  action        = "lambda:InvokeFunction"
  function_name = aws_lambda_function.api.function_name
  principal     = "apigateway.amazonaws.com"
  source_arn    = "${aws_apigatewayv2_api.http.execution_arn}/authorizers/${aws_apigatewayv2_authorizer.jwt.id}"
}

