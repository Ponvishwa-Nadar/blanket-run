output "http_api_url" {
  description = "Base HTTPS URL for the HTTP API"
  value       = trimsuffix(aws_apigatewayv2_stage.http_default.invoke_url, "/")
}

output "ws_api_url" {
  description = "WSS URL for the WebSocket API"
  value       = aws_apigatewayv2_stage.ws_prod.invoke_url
}

output "table_names" {
  description = "DynamoDB table names"
  value = {
    users       = aws_dynamodb_table.users.name
    lots        = aws_dynamodb_table.lots.name
    needs       = aws_dynamodb_table.needs.name
    claims      = aws_dynamodb_table.claims.name
    connections = aws_dynamodb_table.connections.name
  }
}

resource "local_file" "frontend_config" {
  filename = "${path.module}/../frontend/js/config.js"
  content  = <<-EOT
    export const API_URL = "${trimsuffix(aws_apigatewayv2_stage.http_default.invoke_url, "/")}";
    export const WS_URL = "${aws_apigatewayv2_stage.ws_prod.invoke_url}";
  EOT
}

