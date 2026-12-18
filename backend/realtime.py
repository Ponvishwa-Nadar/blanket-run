import os
import time

from api import get_jwt_secret, get_table, verify_token

CONNECTION_TTL_SECONDS = 12 * 3600
REFRESH_PAYLOAD = b'{"type":"refresh"}'

_APIGW_MGMT = None


def get_ws_client():
    global _APIGW_MGMT
    if _APIGW_MGMT is None:
        import boto3
        _APIGW_MGMT = boto3.client(
            "apigatewaymanagementapi",
            endpoint_url=os.environ["WS_ENDPOINT"],
        )
    return _APIGW_MGMT


def _scan_connections(table) -> list[dict]:
    items = []
    res = table.scan(ProjectionExpression="connectionId")
    items.extend(res.get("Items", []))
    while "LastEvaluatedKey" in res:
        res = table.scan(
            ProjectionExpression="connectionId",
            ExclusiveStartKey=res["LastEvaluatedKey"],
        )
        items.extend(res.get("Items", []))
    return items


def handle_connect(event: dict) -> dict:
    params = event.get("queryStringParameters") or {}
    token = params.get("token")
    if not isinstance(token, str) or not token.strip():
        return {"statusCode": 401, "body": "Unauthorized"}

    try:
        verify_token(token.strip(), get_jwt_secret())
    except ValueError:
        return {"statusCode": 401, "body": "Unauthorized"}

    connection_id = (event.get("requestContext") or {}).get("connectionId")
    if not connection_id:
        return {"statusCode": 400, "body": "Missing connectionId"}

    table = get_table(os.environ["CONNECTIONS_TABLE"])
    table.put_item(
        Item={
            "connectionId": connection_id,
            "expiresAt": int(time.time()) + CONNECTION_TTL_SECONDS,
        }
    )
    return {"statusCode": 200, "body": "Connected"}


def handle_disconnect(event: dict) -> dict:
    connection_id = (event.get("requestContext") or {}).get("connectionId")
    if connection_id:
        table = get_table(os.environ["CONNECTIONS_TABLE"])
        table.delete_item(Key={"connectionId": connection_id})
    return {"statusCode": 200, "body": "Disconnected"}


def handle_stream_broadcast() -> dict:
    table = get_table(os.environ["CONNECTIONS_TABLE"])
    connections = _scan_connections(table)
    if not connections:
        return {"statusCode": 200, "sent": 0}

    mgmt = get_ws_client()
    sent = 0

    for item in connections:
        conn_id = item.get("connectionId")
        if not conn_id:
            continue
        try:
            mgmt.post_to_connection(ConnectionId=conn_id, Data=REFRESH_PAYLOAD)
            sent += 1
        except Exception as exc:
            code = getattr(exc, "response", {}).get("Error", {}).get("Code")
            if code == "GoneException" or type(exc).__name__ == "GoneException":
                try:
                    table.delete_item(Key={"connectionId": conn_id})
                except Exception:
                    pass
            # Do not let one failed send stop the remaining connections.

    return {"statusCode": 200, "sent": sent}


def handler(event: dict, _context) -> dict:
    if "Records" in event:
        return handle_stream_broadcast()

    route_key = (event.get("requestContext") or {}).get("routeKey")
    if route_key == "$connect":
        return handle_connect(event)
    if route_key == "$disconnect":
        return handle_disconnect(event)

    return {"statusCode": 400, "body": "Unsupported event"}

