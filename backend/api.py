import base64
from datetime import datetime, timezone
import hashlib
import hmac
import json
import os
import re
import time
import uuid
from decimal import Decimal

from location import advisory_km, coordinates
from location_service import LocationUnavailable, calculate_road_route

PBKDF2_ITERATIONS = 200_000
TOKEN_TTL_SECONDS = 12 * 3600
DEFAULT_CLAIM_TTL_SECONDS = 30 * 60
EXPIRATION_RETRY_ATTEMPTS = 3
CLAIM_TRANSACTION_RETRY_ATTEMPTS = 3
IDEMPOTENCY_KEY_PATTERN = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,127}\Z")
VALID_SIZES_BY_ITEM = {
    "blanket": ("one-size",),
    "jacket": ("child", "adult-S", "adult-M", "adult-L"),
}
VALID_ITEMS = set(VALID_SIZES_BY_ITEM)
VALID_SIZES = {size for sizes in VALID_SIZES_BY_ITEM.values() for size in sizes}


def _validate_item_size(item, size) -> dict | None:
    if item not in VALID_SIZES_BY_ITEM or size not in VALID_SIZES:
        return response(400, {"error": "Invalid item or size."})
    if size not in VALID_SIZES_BY_ITEM[item]:
        allowed = ", ".join(VALID_SIZES_BY_ITEM[item])
        return response(
            400,
            {"error": f"Invalid size '{size}' for {item}. Allowed sizes: {allowed}."},
        )
    return None

_JWT_SECRET = None
_DYNAMODB = None
_DYNAMODB_CLIENT = None


class TransactionConflictError(Exception):
    pass


def _get_dynamodb():
    global _DYNAMODB
    if _DYNAMODB is None:
        import boto3
        _DYNAMODB = boto3.resource("dynamodb")
    return _DYNAMODB


def _get_dynamodb_client():
    global _DYNAMODB_CLIENT
    if _DYNAMODB_CLIENT is None:
        import boto3
        _DYNAMODB_CLIENT = boto3.client("dynamodb")
    return _DYNAMODB_CLIENT


def get_table(table_name: str):
    return _get_dynamodb().Table(table_name)


def transact_write(items: list[dict]) -> None:
    if len(items) > 100:
        raise ValueError("Transaction exceeds DynamoDB limit of 100 items.")
    from botocore.exceptions import ClientError
    try:
        _get_dynamodb_client().transact_write_items(TransactItems=items)
    except ClientError as exc:
        if exc.response.get("Error", {}).get("Code") == "TransactionCanceledException":
            raise TransactionConflictError() from exc
        raise


def get_jwt_secret() -> str:
    global _JWT_SECRET
    if _JWT_SECRET is not None:
        return _JWT_SECRET
    import boto3
    param_name = os.environ["JWT_PARAM_NAME"]
    ssm = boto3.client("ssm")
    res = ssm.get_parameter(Name=param_name, WithDecryption=True)
    _JWT_SECRET = res["Parameter"]["Value"]
    return _JWT_SECRET


def hash_password(password: str, salt_hex: str | None = None) -> tuple[str, str]:
    if salt_hex is None:
        salt_bytes = os.urandom(16)
        salt_hex = salt_bytes.hex()
    else:
        salt_bytes = bytes.fromhex(salt_hex)
    digest = hashlib.pbkdf2_hmac(
        "sha256",
        password.encode("utf-8"),
        salt_bytes,
        PBKDF2_ITERATIONS,
    )
    return salt_hex, digest.hex()


def verify_password(password: str, salt_hex: str, expected_hash_hex: str) -> bool:
    if not salt_hex or not expected_hash_hex:
        return False
    _, actual_hash_hex = hash_password(password, salt_hex)
    return hmac.compare_digest(actual_hash_hex, expected_hash_hex)


def _b64url_encode(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def _b64url_decode(text: str) -> bytes:
    padding = "=" * (-len(text) % 4)
    return base64.urlsafe_b64decode(text + padding)


def sign_token(claims: dict, secret: str, ttl_seconds: int = TOKEN_TTL_SECONDS) -> str:
    header = {"alg": "HS256", "typ": "JWT"}
    payload = {
        "email": claims["email"],
        "name": claims["name"],
        "phone": claims["phone"],
        "role": claims["role"],
        "entityId": claims["entityId"],
        "exp": int(time.time()) + ttl_seconds,
    }
    header_b64 = _b64url_encode(json.dumps(header, separators=(",", ":")).encode("utf-8"))
    payload_b64 = _b64url_encode(json.dumps(payload, separators=(",", ":")).encode("utf-8"))
    signing_input = f"{header_b64}.{payload_b64}".encode("ascii")
    sig = hmac.new(secret.encode("utf-8"), signing_input, hashlib.sha256).digest()
    return f"{header_b64}.{payload_b64}.{_b64url_encode(sig)}"


def verify_token(token: str, secret: str) -> dict:
    parts = token.split(".")
    if len(parts) != 3:
        raise ValueError("Invalid token format")

    header_b64, payload_b64, sig_b64 = parts
    try:
        header = json.loads(_b64url_decode(header_b64))
        payload = json.loads(_b64url_decode(payload_b64))
        provided_sig = _b64url_decode(sig_b64)
    except Exception as exc:
        raise ValueError("Malformed token") from exc

    if not isinstance(header, dict) or header.get("alg") != "HS256":
        raise ValueError("Invalid token algorithm")

    signing_input = f"{header_b64}.{payload_b64}".encode("ascii")
    expected_sig = hmac.new(secret.encode("utf-8"), signing_input, hashlib.sha256).digest()
    if not hmac.compare_digest(provided_sig, expected_sig):
        raise ValueError("Invalid token signature")

    exp = payload.get("exp") if isinstance(payload, dict) else None
    if not isinstance(exp, (int, float)) or exp <= time.time():
        raise ValueError("Token expired")

    return payload


def _json_default(obj):
    if isinstance(obj, Decimal):
        return int(obj) if obj % 1 == 0 else float(obj)
    raise TypeError(f"Object of type {type(obj).__name__} is not JSON serializable")


def response(status_code: int, body: dict | list) -> dict:
    return {
        "statusCode": status_code,
        "headers": {"Content-Type": "application/json"},
        "body": json.dumps(body, default=_json_default),
    }


def _parse_body(event: dict) -> dict:
    raw = event.get("body") or ""
    if event.get("isBase64Encoded"):
        raw = base64.b64decode(raw).decode("utf-8")
    if not raw:
        return {}
    data = json.loads(raw)
    return data if isinstance(data, dict) else {}


def _extract_bearer_token(event: dict) -> str | None:
    headers = event.get("headers") or {}
    auth_header = None
    for key, value in headers.items():
        if key.lower() == "authorization":
            auth_header = value
            break

    if not auth_header:
        identity_source = event.get("identitySource") or []
        if identity_source:
            auth_header = identity_source[0]

    if not isinstance(auth_header, str):
        return None

    parts = auth_header.strip().split(" ", 1)
    if len(parts) != 2 or parts[0].lower() != "bearer":
        return None
    token = parts[1].strip()
    return token or None


def handle_authorizer(event: dict) -> dict:
    token = _extract_bearer_token(event)
    if not token:
        return {"isAuthorized": False}
    try:
        claims = verify_token(token, get_jwt_secret())
    except ValueError:
        return {"isAuthorized": False}

    return {
        "isAuthorized": True,
        "context": {
            "email": str(claims.get("email", "")),
            "name": str(claims.get("name", "")),
            "phone": str(claims.get("phone", "")),
            "role": str(claims.get("role", "")),
            "entityId": str(claims.get("entityId", "")),
        },
    }


def handle_login(event: dict) -> dict:
    try:
        body = _parse_body(event)
    except Exception:
        return response(400, {"error": "Invalid JSON body."})

    email = body.get("email")
    password = body.get("password")
    if not isinstance(email, str) or not isinstance(password, str):
        return response(400, {"error": "Email and password are required."})

    email = email.strip().lower()
    if not email or not password:
        return response(400, {"error": "Email and password are required."})

    table = get_table(os.environ["USERS_TABLE"])
    result = table.get_item(Key={"email": email}, ConsistentRead=True)
    user = result.get("Item")

    if not user or not verify_password(password, user.get("salt", ""), user.get("passwordHash", "")):
        return response(401, {"error": "Invalid email or password."})

    user_info = {
        "email": user["email"],
        "name": user["name"],
        "phone": user["phone"],
        "role": user["role"],
        "entityId": user["entityId"],
    }
    token = sign_token(user_info, get_jwt_secret())
    return response(200, {"token": token, "user": user_info})


def _get_user(event: dict) -> dict | None:
    auth = (event.get("requestContext") or {}).get("authorizer") or {}
    ctx = auth.get("lambda") if isinstance(auth.get("lambda"), dict) else auth
    if not isinstance(ctx, dict) or not ctx.get("role") or not ctx.get("entityId"):
        return None
    return ctx


def _scan_all(table, **kwargs) -> list[dict]:
    items = []
    res = table.scan(**kwargs)
    items.extend(res.get("Items", []))
    while "LastEvaluatedKey" in res:
        res = table.scan(ExclusiveStartKey=res["LastEvaluatedKey"], **kwargs)
        items.extend(res.get("Items", []))
    return items


def _organisation_locations():
    """Read only location attributes; ambiguous entity IDs never resolve."""
    table = get_table(os.environ["USERS_TABLE"])
    rows = _scan_all(
        table,
        ProjectionExpression="#role, entityId, organisationLocation",
        ExpressionAttributeNames={"#role": "role"},
    )
    locations, seen, ambiguous = {}, set(), set()
    for row in rows:
        entity_id = row.get("entityId")
        if row.get("role") not in ("point", "shelter") or not isinstance(entity_id, str) or not entity_id:
            continue
        if entity_id in seen:
            ambiguous.add(entity_id)
            locations.pop(entity_id, None)
        else:
            seen.add(entity_id)
            locations[entity_id] = coordinates(row.get("organisationLocation"))
    for entity_id in ambiguous:
        locations.pop(entity_id, None)
    return locations


def _distance_sort_key(distance, *ids):
    return (distance is None, distance if distance is not None else 0, *ids)


def _query_all(table, **kwargs) -> list[dict]:
    items = []
    res = table.query(**kwargs)
    items.extend(res.get("Items", []))
    while "LastEvaluatedKey" in res:
        res = table.query(ExclusiveStartKey=res["LastEvaluatedKey"], **kwargs)
        items.extend(res.get("Items", []))
    return items


def _parse_filter_params(event: dict, allow_status: bool = False) -> tuple[dict, dict | None]:
    params = event.get("queryStringParameters") or {}
    if not isinstance(params, dict):
        return {}, response(400, {"error": "Invalid query parameters."})

    item = (params.get("item") or "").strip()
    size = (params.get("size") or "").strip()
    location = (params.get("location") or "").strip().lower()
    status = (params.get("status") or "").strip().upper()
    min_raw = (params.get("minQty") or "").strip()
    max_raw = (params.get("maxQty") or "").strip()

    if item and item not in VALID_ITEMS:
        return {}, response(400, {"error": "Invalid item filter."})
    if size and size not in VALID_SIZES:
        return {}, response(400, {"error": "Invalid size filter."})

    min_qty = None
    if min_raw:
        try:
            min_qty = int(min_raw)
        except ValueError:
            return {}, response(400, {"error": "minQty must be a positive whole number."})
        if min_qty <= 0:
            return {}, response(400, {"error": "minQty must be a positive whole number."})

    max_qty = None
    if max_raw:
        try:
            max_qty = int(max_raw)
        except ValueError:
            return {}, response(400, {"error": "maxQty must be a positive whole number."})
        if max_qty <= 0:
            return {}, response(400, {"error": "maxQty must be a positive whole number."})

    if min_qty is not None and max_qty is not None and min_qty > max_qty:
        return {}, response(400, {"error": "minQty cannot be greater than maxQty."})

    return {
        "item": item,
        "size": size,
        "location": location,
        "status": status if allow_status else "",
        "minQty": min_qty,
        "maxQty": max_qty,
    }, None


def _matches_location(query: str, *fields: str) -> bool:
    if not query:
        return True
    return any(query in (f or "").lower() for f in fields)


def _point_directory(all_lots: list[dict], exclude_point_id: str) -> list[dict]:
    """Return other collection points' coordinates and available lots without user secrets."""
    table = get_table(os.environ["USERS_TABLE"])
    rows = _scan_all(
        table,
        ProjectionExpression="#role, entityId, #nm, organisationLocation",
        ExpressionAttributeNames={"#role": "role", "#nm": "name"},
    )
    users_by_point = {}
    seen, ambiguous = set(), set()
    for row in rows:
        entity_id = row.get("entityId")
        if row.get("role") != "point" or not isinstance(entity_id, str) or not entity_id:
            continue
        if entity_id in seen:
            ambiguous.add(entity_id)
            users_by_point.pop(entity_id, None)
        else:
            seen.add(entity_id)
            users_by_point[entity_id] = {
                "name": str(row.get("name") or entity_id),
                "location": coordinates(row.get("organisationLocation")),
            }

    points: dict[str, dict] = {}
    for pid, meta in users_by_point.items():
        if pid == exclude_point_id:
            continue
        points[pid] = {
            "id": pid,
            "name": meta["name"],
            "location": meta["location"],
            "lots": [],
        }

    for lot in all_lots:
        pid = lot.get("pointId")
        if not isinstance(pid, str) or not pid or pid == exclude_point_id or pid in ambiguous:
            continue
        available = int(lot.get("available", 0))
        if available <= 0:
            continue
        entry = points.setdefault(
            pid,
            {
                "id": pid,
                "name": str(lot.get("pointName") or pid),
                "location": None,
                "lots": [],
            },
        )
        if not entry["name"] and lot.get("pointName"):
            entry["name"] = str(lot["pointName"])
        entry["lots"].append(
            {
                "id": lot["id"],
                "item": lot.get("item", ""),
                "size": lot.get("size", ""),
                "available": available,
            }
        )

    for entry in points.values():
        entry["lots"].sort(key=lambda l: (l["item"], l["size"], l["id"]))
    return sorted(points.values(), key=lambda p: (p["name"], p["id"]))


def _plan_shelter_trips(
    open_needs: list[dict],
    lots: list[dict],
    locations: dict,
    filters: dict,
    sort: str,
) -> list[dict]:
    """Plan per-shelter bundles minimizing trip count first, then straight-line distance."""
    needs_by_shelter: dict[str, list[dict]] = {}
    for need in open_needs:
        still_needed = int(need.get("requested", 0)) - int(need.get("committed", 0))
        if still_needed <= 0:
            continue
        sid = str(need.get("shelterId") or need["id"])
        needs_by_shelter.setdefault(sid, []).append(need)

    lots_by_point: dict[str, list[dict]] = {}
    for lot in lots:
        if int(lot.get("available", 0)) <= 0:
            continue
        pid = str(lot.get("pointId") or lot["id"])
        lots_by_point.setdefault(pid, []).append(lot)

    for p_lots in lots_by_point.values():
        p_lots.sort(key=lambda l: (l.get("item", ""), l.get("size", ""), l["id"]))

    bundles: list[dict] = []
    for shelter_id in sorted(needs_by_shelter):
        shelter_needs = sorted(
            needs_by_shelter[shelter_id],
            key=lambda n: (n.get("item", ""), n.get("size", ""), n["id"]),
        )
        demand = {
            n["id"]: int(n.get("requested", 0)) - int(n.get("committed", 0))
            for n in shelter_needs
        }
        point_stock = {
            pid: {l["id"]: int(l.get("available", 0)) for l in p_lots}
            for pid, p_lots in lots_by_point.items()
        }
        shelter_trips: list[dict] = []

        while any(qty > 0 for qty in demand.values()):
            best = None
            for pid, p_lots in lots_by_point.items():
                sim_demand = dict(demand)
                sim_stock = dict(point_stock[pid])
                matched: list[dict] = []
                for need in shelter_needs:
                    need_id = need["id"]
                    need_left = sim_demand[need_id]
                    if need_left <= 0:
                        continue
                    for lot in p_lots:
                        if (
                            lot.get("item") != need.get("item")
                            or lot.get("size") != need.get("size")
                        ):
                            continue
                        lot_left = sim_stock[lot["id"]]
                        if lot_left <= 0:
                            continue
                        take = min(need_left, lot_left)
                        sim_stock[lot["id"]] -= take
                        sim_demand[need_id] -= take
                        need_left -= take
                        matched.append(
                            {
                                "lotId": lot["id"],
                                "needId": need_id,
                                "item": need["item"],
                                "size": need["size"],
                                "qty": take,
                                "lotAvailable": int(lot.get("available", 0)),
                                "stillNeeded": int(need.get("requested", 0))
                                - int(need.get("committed", 0)),
                            }
                        )
                        if need_left <= 0:
                            break
                if not matched:
                    continue
                total_units = sum(m["qty"] for m in matched)
                covers_all = sum(sim_demand.values()) == 0
                dist = advisory_km(locations.get(pid), locations.get(shelter_id))
                rank = (
                    0 if covers_all else 1,
                    -total_units,
                    -len(matched),
                    1 if dist is None else 0,
                    dist if dist is not None else 0.0,
                    pid,
                )
                if best is None or rank < best[0]:
                    best = (rank, pid, matched, dist, sim_demand, sim_stock)

            if best is None:
                break
            _, best_pid, matched, dist, demand, next_stock = best
            point_stock[best_pid] = next_stock
            sample_need = shelter_needs[0]
            sample_lot = lots_by_point[best_pid][0]
            shelter_trips.append(
                {
                    "pointId": best_pid,
                    "pointName": sample_lot.get("pointName", ""),
                    "shelterId": shelter_id,
                    "shelterName": sample_need.get("shelterName", ""),
                    "shelterArea": sample_need.get("area", ""),
                    "straightLineKm": dist,
                    "totalQty": sum(m["qty"] for m in matched),
                    "items": matched,
                }
            )

        total_trips = len(shelter_trips)
        for idx, trip in enumerate(shelter_trips, start=1):
            trip["tripNumber"] = idx
            trip["totalTripsForShelter"] = total_trips
            trip["bundleId"] = f"trip:{trip['pointId']}:{trip['shelterId']}:{idx}"
            bundles.append(trip)

    filtered: list[dict] = []
    for bundle in bundles:
        if filters["item"] and not any(it["item"] == filters["item"] for it in bundle["items"]):
            continue
        if filters["size"] and not any(it["size"] == filters["size"] for it in bundle["items"]):
            continue
        if filters["minQty"] is not None and bundle["totalQty"] < filters["minQty"]:
            continue
        if filters["maxQty"] is not None and bundle["totalQty"] > filters["maxQty"]:
            continue
        if not _matches_location(
            filters["location"],
            bundle["shelterArea"],
            bundle["shelterName"],
            bundle["pointName"],
        ):
            continue
        filtered.append(bundle)

    if sort == "distance":
        filtered.sort(
            key=lambda b: (
                1 if b["straightLineKm"] is None else 0,
                b["straightLineKm"] if b["straightLineKm"] is not None else 0.0,
                b["totalTripsForShelter"],
                b["tripNumber"],
                b["shelterId"],
                b["pointId"],
            )
        )
    else:
        filtered.sort(
            key=lambda b: (
                b["totalTripsForShelter"],
                b["tripNumber"],
                1 if b["straightLineKm"] is None else 0,
                b["straightLineKm"] if b["straightLineKm"] is not None else 0.0,
                -b["totalQty"],
                b["shelterId"],
                b["pointId"],
            )
        )
    return filtered


def handle_get_available(event: dict) -> dict:
    user = _get_user(event)
    if not user or user.get("role") != "volunteer":
        return response(403, {"error": "Volunteer role required."})

    filters, filter_err = _parse_filter_params(event)
    if filter_err:
        return filter_err

    params = event.get("queryStringParameters") or {}
    sort = params.get("sort", "")
    if sort not in ("", "distance"):
        return response(400, {"error": "Invalid sort parameter."})
    view = (params.get("view") or "").strip().lower()
    if view not in ("", "trips"):
        return response(400, {"error": "Invalid view parameter."})

    _, _, expiry_error = _expire_claims()
    if expiry_error:
        return expiry_error

    needs_table = get_table(os.environ["NEEDS_TABLE"])
    lots_table = get_table(os.environ["LOTS_TABLE"])

    open_needs = _query_all(
        needs_table,
        IndexName="StatusIndex",
        KeyConditionExpression="#st = :open",
        ExpressionAttributeNames={"#st": "status"},
        ExpressionAttributeValues={":open": "OPEN"},
    )
    lots = _scan_all(lots_table, ConsistentRead=True)

    locations = _organisation_locations()

    if view == "trips":
        return response(
            200,
            _plan_shelter_trips(open_needs, lots, locations, filters, sort),
        )

    cards = []
    for need in open_needs:
        still_needed = int(need.get("requested", 0)) - int(need.get("committed", 0))
        if still_needed <= 0:
            continue
        for lot in lots:
            lot_available = int(lot.get("available", 0))
            if (
                lot.get("item") != need.get("item")
                or lot.get("size") != need.get("size")
                or lot_available <= 0
            ):
                continue
            max_claim = min(lot_available, still_needed)
            if filters["item"] and need["item"] != filters["item"]:
                continue
            if filters["size"] and need["size"] != filters["size"]:
                continue
            if filters["minQty"] is not None and max_claim < filters["minQty"]:
                continue
            if filters["maxQty"] is not None and max_claim > filters["maxQty"]:
                continue
            if not _matches_location(
                filters["location"],
                need.get("area", ""),
                need.get("shelterName", ""),
                lot.get("pointName", ""),
            ):
                continue
            # Never return address or phone on GET /available.
            cards.append(
                {
                    "needId": need["id"],
                    "lotId": lot["id"],
                    "shelterName": need.get("shelterName", ""),
                    "shelterArea": need.get("area", ""),
                    "item": need["item"],
                    "size": need["size"],
                    "stillNeeded": still_needed,
                    "pointName": lot.get("pointName", ""),
                    "lotAvailable": lot_available,
                    "maxClaim": max_claim,
                    "straightLineKm": advisory_km(locations.get(lot.get("pointId")), locations.get(need.get("shelterId"))),
                }
            )

    if sort == "distance":
        cards.sort(key=lambda card: _distance_sort_key(card["straightLineKm"], card["needId"], card["lotId"]))
    return response(200, cards)


def handle_get_my_claims(event: dict) -> dict:
    user = _get_user(event)
    if not user or user.get("role") != "volunteer":
        return response(403, {"error": "Volunteer role required."})

    filters, filter_err = _parse_filter_params(event, allow_status=True)
    if filter_err:
        return filter_err

    all_claims, _, expiry_error = _expire_claims()
    if expiry_error:
        return expiry_error

    lots_table = get_table(os.environ["LOTS_TABLE"])
    needs_table = get_table(os.environ["NEEDS_TABLE"])

    my_claims = [c for c in all_claims if c.get("volunteerId") == user["entityId"]]
    my_claims.sort(key=lambda c: c.get("createdAt", ""), reverse=True)

    lots_by_id = {l["id"]: l for l in _scan_all(lots_table, ConsistentRead=True)}
    needs_by_id = {n["id"]: n for n in _scan_all(needs_table, ConsistentRead=True)}

    locations = _organisation_locations()

    result = []
    for c in my_claims:
        lot = lots_by_id.get(c.get("lotId"), {})
        need = needs_by_id.get(c.get("needId"), {})
        qty = int(c.get("qty", 0))
        status = c.get("status", "")
        item = lot.get("item", "")
        size = lot.get("size", "")
        if filters["status"] and status != filters["status"]:
            continue
        if filters["item"] and item != filters["item"]:
            continue
        if filters["size"] and size != filters["size"]:
            continue
        if filters["minQty"] is not None and qty < filters["minQty"]:
            continue
        if filters["maxQty"] is not None and qty > filters["maxQty"]:
            continue
        if not _matches_location(
            filters["location"],
            need.get("area", ""),
            need.get("shelterName", ""),
            lot.get("pointName", ""),
        ):
            continue
        result.append(
            {
                "id": c["id"],
                "lotId": c["lotId"],
                "needId": c["needId"],
                "tripId": c.get("tripId"),
                "destinationId": need.get("shelterId"),
                "volunteerId": c["volunteerId"],
                "claimVersion": int(c.get("version", 0)),
                "qty": qty,
                "status": status,
                "createdAt": c.get("createdAt", ""),
                "expiresAt": _claim_expires_at(c),
                "item": item,
                "size": size,
                "pointName": lot.get("pointName", ""),
                "pointAddress": lot.get("address", ""),
                "pointPhone": lot.get("phone", ""),
                "shelterName": need.get("shelterName", ""),
                "shelterArea": need.get("area", ""),
                "shelterAddress": need.get("address", ""),
                "shelterPhone": need.get("phone", ""),
                "pickupLocation": locations.get(lot.get("pointId")) if status in ("CLAIMED", "PICKED_UP", "NEEDS_REROUTE", "RETURNING") else None,
                "destinationLocation": locations.get(need.get("shelterId")) if status in ("CLAIMED", "PICKED_UP", "NEEDS_REROUTE", "RETURNING") else None,
            }
        )

    return response(200, result)


def handle_get_claim_route(event: dict) -> dict:
    user = _get_user(event)
    if not user:
        return response(401, {"error": "Authentication required."})
    if user.get("role") != "volunteer":
        return response(403, {"error": "Volunteer role required."})
    claim_id = (event.get("pathParameters") or {}).get("id")
    if not claim_id:
        return response(400, {"error": "Claim ID is required."})
    _, _, expiry_error = _expire_claims()
    if expiry_error:
        return expiry_error
    claims = get_table(os.environ["CLAIMS_TABLE"])
    claim = claims.get_item(Key={"id": claim_id}, ConsistentRead=True).get("Item")
    if not claim:
        return response(404, {"error": "Claim not found."})
    if claim.get("volunteerId") != user["entityId"]:
        return response(403, {"error": "Not your claim."})
    if claim.get("status") not in ("CLAIMED", "PICKED_UP") or (claim.get("status") == "CLAIMED" and _claim_expires_at(claim) <= int(time.time())):
        return response(409, {"error": "Route unavailable for this claim state."})
    lots = get_table(os.environ["LOTS_TABLE"])
    needs = get_table(os.environ["NEEDS_TABLE"])
    lot = lots.get_item(Key={"id": claim["lotId"]}, ConsistentRead=True).get("Item")
    need = needs.get_item(Key={"id": claim["needId"]}, ConsistentRead=True).get("Item")
    if not lot or not need:
        return response(404, {"error": "Claim location resource not found."})
    locations = _organisation_locations()
    pickup = locations.get(lot.get("pointId"))
    destination = locations.get(need.get("shelterId"))
    if not pickup or not destination:
        return response(409, {"error": "Claim locations are unavailable."})
    try:
        route = calculate_road_route(pickup, destination)
    except (LocationUnavailable, ValueError):
        return response(503, {"error": "Routing service unavailable."})
    latest = claims.get_item(Key={"id": claim_id}, ConsistentRead=True).get("Item")
    identity = ("volunteerId", "status", "version", "lotId", "needId", "expiresAt")
    if not latest or any(latest.get(key) != claim.get(key) for key in identity) or (latest.get("status") == "CLAIMED" and _claim_expires_at(latest) <= int(time.time())):
        return response(409, {"error": "Claim changed while calculating route."})
    current_locations = _organisation_locations()
    current_lot = lots.get_item(Key={"id": claim["lotId"]}, ConsistentRead=True).get("Item")
    current_need = needs.get_item(Key={"id": claim["needId"]}, ConsistentRead=True).get("Item")
    if not current_lot or not current_need or current_lot.get("pointId") != lot.get("pointId") or current_need.get("shelterId") != need.get("shelterId") or current_locations.get(lot.get("pointId")) != pickup or current_locations.get(need.get("shelterId")) != destination:
        return response(409, {"error": "Claim locations changed while calculating route."})
    return response(200, {"claimId": claim_id, "destinationId": need.get("shelterId"), "needId": claim["needId"], "claimVersion": int(claim["version"]), **route})


def handle_get_reroute_options(event: dict) -> dict:
    user = _get_user(event)
    if not user or user.get("role") != "volunteer":
        return response(403, {"error": "Volunteer role required."})

    claim_id = (event.get("pathParameters") or {}).get("id")
    if not claim_id:
        return response(400, {"error": "Claim ID is required."})

    _, _, expiry_error = _expire_claims()
    if expiry_error:
        return expiry_error

    claims_table = get_table(os.environ["CLAIMS_TABLE"])
    claim = claims_table.get_item(Key={"id": claim_id}, ConsistentRead=True).get("Item")
    if not claim:
        return response(404, {"error": "Claim not found."})
    if claim.get("volunteerId") != user["entityId"]:
        return response(403, {"error": "Not your claim."})
    if claim.get("status") != "NEEDS_REROUTE":
        return response(200, [])

    lots_table = get_table(os.environ["LOTS_TABLE"])
    lot = lots_table.get_item(Key={"id": claim["lotId"]}, ConsistentRead=True).get("Item")
    if not lot:
        return response(404, {"error": "Lot not found."})

    needs_table = get_table(os.environ["NEEDS_TABLE"])
    open_needs = _query_all(
        needs_table,
        IndexName="StatusIndex",
        KeyConditionExpression="#st = :open",
        ExpressionAttributeNames={"#st": "status"},
        ExpressionAttributeValues={":open": "OPEN"},
    )

    qty = int(claim.get("qty", 0))
    locations = _organisation_locations()
    pickup_location = locations.get(lot.get("pointId"))
    options = []
    for need in open_needs:
        still_needed = int(need.get("requested", 0)) - int(need.get("committed", 0))
        if (
            need["id"] == claim["needId"]
            or need.get("item") != lot.get("item")
            or need.get("size") != lot.get("size")
            or still_needed < qty
        ):
            continue
        options.append(
            {
                "needId": need["id"],
                "shelterName": need.get("shelterName", ""),
                "shelterArea": need.get("area", ""),
                "item": need["item"],
                "size": need["size"],
                "stillNeeded": still_needed,
                "straightLineKm": advisory_km(pickup_location, locations.get(need.get("shelterId"))),
            }
        )

    options.sort(key=lambda option: _distance_sort_key(option["straightLineKm"], option["needId"]))
    return response(200, options)


def handle_get_point(event: dict) -> dict:
    user = _get_user(event)
    if not user or user.get("role") != "point":
        return response(403, {"error": "Collection point role required."})

    point_id = user["entityId"]
    all_claims, _, expiry_error = _expire_claims()
    if expiry_error:
        return expiry_error

    lots_table = get_table(os.environ["LOTS_TABLE"])
    needs_table = get_table(os.environ["NEEDS_TABLE"])

    all_lots = _scan_all(lots_table, ConsistentRead=True)
    point_lots = sorted(
        (
            {
                "id": l["id"],
                "pointId": l["pointId"],
                "item": l["item"],
                "size": l["size"],
                "available": int(l.get("available", 0)),
                "createdAt": l.get("createdAt", ""),
            }
            for l in all_lots
            if l.get("pointId") == point_id
        ),
        key=lambda l: (l["item"], l["size"], l["id"]),
    )
    lots_by_id = {l["id"]: l for l in all_lots if l.get("pointId") == point_id}
    needs_by_id = {n["id"]: n for n in _scan_all(needs_table, ConsistentRead=True)}

    point_claims = [c for c in all_claims if c.get("lotId") in lots_by_id]
    point_claims.sort(key=lambda c: c.get("createdAt", ""), reverse=True)

    formatted_claims = []
    for c in point_claims:
        lot = lots_by_id.get(c["lotId"], {})
        need = needs_by_id.get(c.get("needId"), {})
        formatted_claims.append(
            {
                "id": c["id"],
                "lotId": c["lotId"],
                "qty": int(c.get("qty", 0)),
                "status": c.get("status", ""),
                "createdAt": c.get("createdAt", ""),
                "expiresAt": _claim_expires_at(c),
                "item": lot.get("item", ""),
                "size": lot.get("size", ""),
                "volunteerName": c.get("volunteerName", ""),
                "volunteerPhone": c.get("volunteerPhone", ""),
                "shelterName": need.get("shelterName", ""),
            }
        )

    return response(
        200,
        {
            "point": {"id": point_id, "name": user.get("name", point_id), "location": _organisation_locations().get(point_id)},
            "lots": point_lots,
            "claims": formatted_claims,
            "otherPoints": _point_directory(all_lots, point_id),
        },
    )


def _valid_delivery_estimate(claim, lot, shelter_id, locations):
    estimate = claim.get("deliveryEstimate")
    if not (isinstance(estimate, dict) and claim.get("status") == "PICKED_UP"
            and estimate.get("needId") == claim.get("needId")
            and estimate.get("destinationId") == shelter_id
            and estimate.get("pointId") == lot.get("pointId")
            and int(claim.get("version", 0)) == int(estimate.get("pickupClaimVersion", -2)) + 1
            and coordinates(estimate.get("originLocation")) == locations.get(lot.get("pointId"))
            and coordinates(estimate.get("destinationLocation")) == locations.get(shelter_id)
            and locations.get(shelter_id) is not None and locations.get(lot.get("pointId")) is not None):
        return None
    return estimate


def _eta_retry_eligible(claim, lot, shelter_id):
    return (claim.get("status") == "PICKED_UP"
            and _integer_epoch(claim.get("pickedUpAt")) is not None
            and claim.get("pickupNeedId") == claim.get("needId")
            and bool(claim.get("pickupNeedId"))
            and claim.get("pickupPointId") == lot.get("pointId")
            and bool(claim.get("pickupPointId"))
            and claim.get("pickupShelterId") == shelter_id
            and bool(shelter_id))


def handle_get_shelter(event: dict) -> dict:
    user = _get_user(event)
    if not user or user.get("role") != "shelter":
        return response(403, {"error": "Shelter role required."})

    shelter_id = user["entityId"]
    all_claims, _, expiry_error = _expire_claims()
    if expiry_error:
        return expiry_error

    needs_table = get_table(os.environ["NEEDS_TABLE"])
    lots_table = get_table(os.environ["LOTS_TABLE"])

    all_needs = _scan_all(needs_table, ConsistentRead=True)
    shelter_needs = []
    need_ids = set()
    for n in all_needs:
        if n.get("shelterId") != shelter_id:
            continue
        need_ids.add(n["id"])
        requested = int(n.get("requested", 0))
        committed = int(n.get("committed", 0))
        shelter_needs.append(
            {
                "id": n["id"],
                "shelterId": n["shelterId"],
                "requestGroupId": n.get("requestGroupId"),
                "item": n["item"],
                "size": n["size"],
                "requested": requested,
                "committed": committed,
                "stillNeeded": max(0, requested - committed),
                "status": n.get("status", "OPEN"),
                "createdAt": n.get("createdAt", ""),
            }
        )
    shelter_needs.sort(key=lambda n: (n.get("createdAt", ""), n["id"]), reverse=True)

    lots_by_id = {l["id"]: l for l in _scan_all(lots_table, ConsistentRead=True)}
    deliveries = [
        c
        for c in all_claims
        if c.get("needId") in need_ids
        and c.get("status") in ("CLAIMED", "PICKED_UP", "RETURNING", "DELIVERED")
    ]
    deliveries.sort(key=lambda c: c.get("createdAt", ""), reverse=True)

    locations = _organisation_locations()
    formatted_deliveries = []
    for c in deliveries:
        lot = lots_by_id.get(c.get("lotId"), {})
        estimate = _valid_delivery_estimate(c, lot, shelter_id, locations)
        public_estimate = ({k: estimate.get(k) for k in (
            "source", "destinationId", "distanceMeters", "durationSeconds", "estimatedArrivalAt", "calculatedAt"
        )} if estimate else None)
        formatted_deliveries.append(
            {
                "id": c["id"],
                "tripId": c.get("tripId"),
                "qty": int(c.get("qty", 0)),
                "status": c.get("status", ""),
                "createdAt": c.get("createdAt", ""),
                "expiresAt": _claim_expires_at(c),
                "item": lot.get("item", ""),
                "size": lot.get("size", ""),
                "volunteerName": c.get("volunteerName", ""),
                "volunteerPhone": c.get("volunteerPhone", ""),
                "collectionPointName": lot.get("pointName", ""),
                "pickedUpAt": c.get("pickedUpAt"),
                "deliveredAt": c.get("deliveredAt"),
                "deliveryEstimate": public_estimate,
                "etaRetryEligible": estimate is None and _eta_retry_eligible(c, lot, shelter_id),
            }
        )

    return response(
        200,
        {
            "shelter": {"id": shelter_id, "name": user.get("name", shelter_id), "location": locations.get(shelter_id)},
            "needs": shelter_needs,
            "deliveries": formatted_deliveries,
        },
    )


def _claim_idempotency_key(event: dict) -> tuple[str | None, dict | None]:
    headers = event.get("headers")
    if headers is None:
        return None, None
    if not isinstance(headers, dict):
        return None, response(400, {"error": "Invalid request headers."})

    values = [
        value
        for name, value in headers.items()
        if isinstance(name, str) and name.lower() == "idempotency-key"
    ]
    if not values:
        return None, None
    if len(values) != 1 or not isinstance(values[0], str):
        return None, response(400, {"error": "Idempotency-Key must be a single string."})

    key = values[0]
    if not IDEMPOTENCY_KEY_PATTERN.fullmatch(key):
        return None, response(
            400,
            {
                "error": (
                    "Idempotency-Key must be 1-128 ASCII letters, digits, "
                    "periods, underscores, colons, or hyphens."
                )
            },
        )
    return key, None


def _claim_request_fingerprint(
    volunteer_id: str, lot_id: str, need_id: str, qty: int
) -> str:
    payload = json.dumps(
        {
            "lotId": lot_id,
            "needId": need_id,
            "qty": qty,
            "volunteerId": volunteer_id,
        },
        sort_keys=True,
        separators=(",", ":"),
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _idempotent_claim_id(volunteer_id: str, key: str) -> str:
    scoped_key = json.dumps([volunteer_id, key], separators=(",", ":"))
    return f"claim-{hashlib.sha256(scoped_key.encode('utf-8')).hexdigest()}"


def _claim_response(claim: dict, idempotent_replay: bool) -> dict:
    return response(
        200,
        {
            "id": claim["id"],
            "lotId": claim["lotId"],
            "needId": claim["needId"],
            "volunteerId": claim["volunteerId"],
            "qty": int(claim["qty"]),
            "status": claim.get("status", ""),
            "createdAt": claim.get("createdAt", ""),
            "expiresAt": _claim_expires_at(claim),
            "idempotentReplay": idempotent_replay,
        },
    )


def _existing_idempotent_claim(
    claim_id: str, volunteer_id: str, fingerprint: str
) -> tuple[dict | None, dict | None]:
    claim = (
        get_table(os.environ["CLAIMS_TABLE"])
        .get_item(Key={"id": claim_id}, ConsistentRead=True)
        .get("Item")
    )
    if not claim:
        return None, None
    if (
        str(claim.get("volunteerId", "")) != volunteer_id
        or claim.get("requestFingerprint") != fingerprint
    ):
        return None, response(
            409,
            {"error": "Idempotency-Key was already used for a different claim request."},
        )

    now = int(time.time())
    if claim.get("status") == "CLAIMED" and _claim_expires_at(claim) <= now:
        fresh_claim, error, _ = _expire_claim(claim_id, now)
        if error:
            if error.get("statusCode") != 409:
                return None, error
            try:
                error_body = json.loads(error["body"])
            except (TypeError, ValueError):
                return None, error
            if isinstance(error_body, dict):
                error_body["retryable"] = True
                return None, response(409, error_body)
            return None, error
        if fresh_claim is None:
            return None, response(
                409,
                {
                    "error": "The original reservation could not be loaded; retry this request.",
                    "retryable": True,
                },
            )
        claim = fresh_claim

    return _claim_response(claim, True), None


def _bundle_request_fingerprint(volunteer_id: str, items: list[dict]) -> str:
    canonical = sorted(
        (
            {"lotId": entry["lotId"], "needId": entry["needId"], "qty": entry["qty"]}
            for entry in items
        ),
        key=lambda e: (e["lotId"], e["needId"]),
    )
    payload = json.dumps(
        {"items": canonical, "volunteerId": volunteer_id},
        sort_keys=True,
        separators=(",", ":"),
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _existing_idempotent_bundle(
    claim_ids: list[str], volunteer_id: str, fingerprint: str
) -> tuple[dict | None, dict | None]:
    claims_table = get_table(os.environ["CLAIMS_TABLE"])
    found: list[dict] = []
    for cid in claim_ids:
        item = claims_table.get_item(Key={"id": cid}, ConsistentRead=True).get("Item")
        if item:
            found.append(item)
    if not found:
        return None, None
    if len(found) != len(claim_ids) or any(
        str(c.get("volunteerId", "")) != volunteer_id
        or c.get("requestFingerprint") != fingerprint
        for c in found
    ):
        return None, response(
            409,
            {"error": "Idempotency-Key was already used for a different claim request."},
        )
    return (
        response(
            200,
            {
                "tripId": found[0].get("tripId", claim_ids[0]),
                "claims": [
                    {
                        "id": c["id"],
                        "lotId": c["lotId"],
                        "needId": c["needId"],
                        "volunteerId": c["volunteerId"],
                        "qty": int(c["qty"]),
                        "status": c.get("status", ""),
                        "createdAt": c.get("createdAt", ""),
                        "expiresAt": _claim_expires_at(c),
                    }
                    for c in found
                ],
                "idempotentReplay": True,
            },
        ),
        None,
    )


def _handle_post_bundle_claim(event: dict, user: dict, raw_items) -> dict:
    if not isinstance(raw_items, list) or not raw_items:
        return response(400, {"error": "items must be a non-empty list."})

    merged: dict[tuple[str, str], int] = {}
    for entry in raw_items:
        if not isinstance(entry, dict):
            return response(400, {"error": "Each bundle item must be an object."})
        lot_id = entry.get("lotId")
        need_id = entry.get("needId")
        qty = entry.get("qty")
        if not isinstance(lot_id, str) or not lot_id.strip():
            return response(400, {"error": "lotId is required for every bundle item."})
        if not isinstance(need_id, str) or not need_id.strip():
            return response(400, {"error": "needId is required for every bundle item."})
        if not isinstance(qty, int) or isinstance(qty, bool) or qty <= 0:
            return response(400, {"error": "qty must be a positive whole number."})
        key = (lot_id.strip(), need_id.strip())
        merged[key] = merged.get(key, 0) + qty

    items = [
        {"lotId": lid, "needId": nid, "qty": q}
        for (lid, nid), q in sorted(merged.items())
    ]

    volunteer_id = str(user["entityId"])
    idempotency_key, key_error = _claim_idempotency_key(event)
    if key_error:
        return key_error

    fingerprint = _bundle_request_fingerprint(volunteer_id, items)
    if idempotency_key is not None:
        base_id = _idempotent_claim_id(volunteer_id, idempotency_key)
        trip_id = f"trip-{base_id[6:22]}"
        claim_ids = [f"{base_id}-{idx}" for idx in range(len(items))]
        existing, lookup_error = _existing_idempotent_bundle(
            claim_ids, volunteer_id, fingerprint
        )
        if lookup_error:
            return lookup_error
        if existing:
            return existing
    else:
        trip_id = f"trip-{uuid.uuid4().hex[:12]}"
        claim_ids = [f"claim-{uuid.uuid4().hex[:12]}" for _ in items]

    ttl_seconds = _claim_ttl_seconds()
    _, _, expiry_error = _expire_claims()
    if expiry_error:
        return expiry_error

    lots_table = get_table(os.environ["LOTS_TABLE"])
    needs_table = get_table(os.environ["NEEDS_TABLE"])
    attempts = CLAIM_TRANSACTION_RETRY_ATTEMPTS if idempotency_key is not None else 1

    for attempt in range(attempts):
        if idempotency_key is not None:
            existing, lookup_error = _existing_idempotent_bundle(
                claim_ids, volunteer_id, fingerprint
            )
            if lookup_error:
                return lookup_error
            if existing:
                return existing

        lots_by_id = {}
        needs_by_id = {}
        for entry in items:
            lid, nid = entry["lotId"], entry["needId"]
            if lid not in lots_by_id:
                lots_by_id[lid] = lots_table.get_item(
                    Key={"id": lid}, ConsistentRead=True
                ).get("Item")
            if nid not in needs_by_id:
                needs_by_id[nid] = needs_table.get_item(
                    Key={"id": nid}, ConsistentRead=True
                ).get("Item")

        if any(v is None for v in lots_by_id.values()) or any(
            v is None for v in needs_by_id.values()
        ):
            return response(404, {"error": "Lot or need not found."})

        qty_by_lot: dict[str, int] = {}
        qty_by_need: dict[str, int] = {}
        for entry in items:
            lot = lots_by_id[entry["lotId"]]
            need = needs_by_id[entry["needId"]]
            if lot.get("item") != need.get("item") or lot.get("size") != need.get("size"):
                return response(400, {"error": "Item or size does not match."})
            qty_by_lot[entry["lotId"]] = qty_by_lot.get(entry["lotId"], 0) + entry["qty"]
            qty_by_need[entry["needId"]] = qty_by_need.get(entry["needId"], 0) + entry["qty"]

        for lid, needed_qty in qty_by_lot.items():
            if needed_qty > int(lots_by_id[lid].get("available", 0)):
                return response(
                    409,
                    {"error": "Just taken or changed by someone else. Refresh and try again."},
                )
        for nid, needed_qty in qty_by_need.items():
            need = needs_by_id[nid]
            still = int(need.get("requested", 0)) - int(need.get("committed", 0))
            if need.get("status") != "OPEN" or needed_qty > still:
                return response(
                    409,
                    {"error": "Just taken or changed by someone else. Refresh and try again."},
                )

        if len(qty_by_lot) + len(qty_by_need) + len(items) > 100:
            return response(409, {"error": "Too many items in one transaction."})

        created_epoch = int(time.time())
        expires_at = created_epoch + ttl_seconds
        created_at = datetime.fromtimestamp(created_epoch, timezone.utc).isoformat()
        tx_items: list[dict] = []

        for lid in sorted(qty_by_lot):
            lot = lots_by_id[lid]
            tx_items.append(
                {
                    "Update": {
                        "TableName": os.environ["LOTS_TABLE"],
                        "Key": {"id": {"S": lid}},
                        "UpdateExpression": "SET available = available - :q, version = version + :one",
                        "ConditionExpression": "version = :old_v AND available >= :q",
                        "ExpressionAttributeValues": {
                            ":q": {"N": str(qty_by_lot[lid])},
                            ":one": {"N": "1"},
                            ":old_v": {"N": str(int(lot.get("version", 1)))},
                        },
                    }
                }
            )

        for nid in sorted(qty_by_need):
            need = needs_by_id[nid]
            tx_items.append(
                {
                    "Update": {
                        "TableName": os.environ["NEEDS_TABLE"],
                        "Key": {"id": {"S": nid}},
                        "UpdateExpression": "SET committed = committed + :q, version = version + :one",
                        "ConditionExpression": "version = :old_v AND #st = :open",
                        "ExpressionAttributeNames": {"#st": "status"},
                        "ExpressionAttributeValues": {
                            ":q": {"N": str(qty_by_need[nid])},
                            ":one": {"N": "1"},
                            ":old_v": {"N": str(int(need.get("version", 1)))},
                            ":open": {"S": "OPEN"},
                        },
                    }
                }
            )

        claim_records: list[dict] = []
        for cid, entry in zip(claim_ids, items):
            claim_item = {
                "id": {"S": cid},
                "tripId": {"S": trip_id},
                "lotId": {"S": entry["lotId"]},
                "needId": {"S": entry["needId"]},
                "volunteerId": {"S": volunteer_id},
                "volunteerName": {"S": str(user["name"])},
                "volunteerPhone": {"S": str(user["phone"])},
                "qty": {"N": str(entry["qty"])},
                "status": {"S": "CLAIMED"},
                "createdAt": {"S": created_at},
                "expiresAt": {"N": str(expires_at)},
                "version": {"N": "1"},
            }
            if idempotency_key is not None:
                claim_item["requestFingerprint"] = {"S": fingerprint}
            tx_items.append(
                {
                    "Put": {
                        "TableName": os.environ["CLAIMS_TABLE"],
                        "Item": claim_item,
                        "ConditionExpression": "attribute_not_exists(id)",
                    }
                }
            )
            claim_records.append(
                {
                    "id": cid,
                    "tripId": trip_id,
                    "lotId": entry["lotId"],
                    "needId": entry["needId"],
                    "volunteerId": volunteer_id,
                    "qty": entry["qty"],
                    "status": "CLAIMED",
                    "createdAt": created_at,
                    "expiresAt": expires_at,
                }
            )

        try:
            transact_write(tx_items)
        except TransactionConflictError:
            if idempotency_key is not None:
                existing, lookup_error = _existing_idempotent_bundle(
                    claim_ids, volunteer_id, fingerprint
                )
                if lookup_error:
                    return lookup_error
                if existing:
                    return existing
                if attempt + 1 < attempts:
                    continue
            return response(
                409,
                {
                    "error": "Just taken or changed by someone else. Retry the same request.",
                    "retryable": idempotency_key is not None,
                },
            )

        return response(
            200,
            {
                "tripId": trip_id,
                "claims": claim_records,
                "idempotentReplay": False,
            },
        )

    return response(
        409,
        {
            "error": "Claim transaction conflicted repeatedly. Retry the same request.",
            "retryable": True,
        },
    )


def handle_post_claim(event: dict) -> dict:
    user = _get_user(event)
    if not user or user.get("role") != "volunteer":
        return response(403, {"error": "Volunteer role required."})

    try:
        body = _parse_body(event)
    except Exception:
        return response(400, {"error": "Invalid JSON body."})

    if isinstance(body, dict) and "items" in body:
        return _handle_post_bundle_claim(event, user, body.get("items"))

    lot_id = body.get("lotId")
    need_id = body.get("needId")
    qty = body.get("qty")

    if not isinstance(lot_id, str) or not lot_id.strip():
        return response(400, {"error": "lotId is required."})
    if not isinstance(need_id, str) or not need_id.strip():
        return response(400, {"error": "needId is required."})
    if not isinstance(qty, int) or isinstance(qty, bool) or qty <= 0:
        return response(400, {"error": "qty must be a positive whole number."})

    lot_id = lot_id.strip()
    need_id = need_id.strip()
    volunteer_id = str(user["entityId"])
    idempotency_key, key_error = _claim_idempotency_key(event)
    if key_error:
        return key_error

    fingerprint = _claim_request_fingerprint(
        volunteer_id, lot_id, need_id, qty
    )
    if idempotency_key is not None:
        claim_id = _idempotent_claim_id(volunteer_id, idempotency_key)
        existing, lookup_error = _existing_idempotent_claim(
            claim_id, volunteer_id, fingerprint
        )
        if lookup_error:
            return lookup_error
        if existing:
            return existing
    else:
        claim_id = f"claim-{uuid.uuid4().hex[:12]}"

    ttl_seconds = _claim_ttl_seconds()
    _, _, expiry_error = _expire_claims()
    if expiry_error:
        return expiry_error

    lots_table = get_table(os.environ["LOTS_TABLE"])
    needs_table = get_table(os.environ["NEEDS_TABLE"])

    attempts = (
        CLAIM_TRANSACTION_RETRY_ATTEMPTS if idempotency_key is not None else 1
    )
    for attempt in range(attempts):
        if idempotency_key is not None:
            existing, lookup_error = _existing_idempotent_claim(
                claim_id, volunteer_id, fingerprint
            )
            if lookup_error:
                return lookup_error
            if existing:
                return existing

        lot = lots_table.get_item(Key={"id": lot_id}, ConsistentRead=True).get("Item")
        need = needs_table.get_item(Key={"id": need_id}, ConsistentRead=True).get("Item")
        if not lot or not need:
            if idempotency_key is not None:
                existing, lookup_error = _existing_idempotent_claim(
                    claim_id, volunteer_id, fingerprint
                )
                if lookup_error or existing:
                    return lookup_error or existing
            return response(404, {"error": "Lot or need not found."})

        if lot.get("item") != need.get("item") or lot.get("size") != need.get("size"):
            if idempotency_key is not None:
                existing, lookup_error = _existing_idempotent_claim(
                    claim_id, volunteer_id, fingerprint
                )
                if lookup_error or existing:
                    return lookup_error or existing
            return response(400, {"error": "Item or size does not match."})

        lot_available = int(lot.get("available", 0))
        lot_version = int(lot.get("version", 1))
        need_requested = int(need.get("requested", 0))
        need_committed = int(need.get("committed", 0))
        need_version = int(need.get("version", 1))
        still_needed = need_requested - need_committed

        if need.get("status") != "OPEN" or qty > lot_available or qty > still_needed:
            if idempotency_key is not None:
                existing, lookup_error = _existing_idempotent_claim(
                    claim_id, volunteer_id, fingerprint
                )
                if lookup_error or existing:
                    return lookup_error or existing
            return response(
                409,
                {"error": "Just taken or changed by someone else. Refresh and try again."},
            )

        created_epoch = int(time.time())
        expires_at = created_epoch + ttl_seconds
        created_at = datetime.fromtimestamp(created_epoch, timezone.utc).isoformat()
        claim_item = {
            "id": {"S": claim_id},
            "lotId": {"S": lot_id},
            "needId": {"S": need_id},
            "volunteerId": {"S": volunteer_id},
            "volunteerName": {"S": str(user["name"])},
            "volunteerPhone": {"S": str(user["phone"])},
            "qty": {"N": str(qty)},
            "status": {"S": "CLAIMED"},
            "createdAt": {"S": created_at},
            "expiresAt": {"N": str(expires_at)},
            "version": {"N": "1"},
        }
        claim_record = {
            "id": claim_id,
            "lotId": lot_id,
            "needId": need_id,
            "volunteerId": volunteer_id,
            "qty": qty,
            "status": "CLAIMED",
            "createdAt": created_at,
            "expiresAt": expires_at,
        }
        if idempotency_key is not None:
            claim_item["requestFingerprint"] = {"S": fingerprint}
            claim_record["requestFingerprint"] = fingerprint

        tx_items = [
            {
                "Update": {
                    "TableName": os.environ["LOTS_TABLE"],
                    "Key": {"id": {"S": lot_id}},
                    "UpdateExpression": "SET available = available - :q, version = version + :one",
                    "ConditionExpression": "version = :old_v AND available >= :q",
                    "ExpressionAttributeValues": {
                        ":q": {"N": str(qty)},
                        ":one": {"N": "1"},
                        ":old_v": {"N": str(lot_version)},
                    },
                }
            },
            {
                "Update": {
                    "TableName": os.environ["NEEDS_TABLE"],
                    "Key": {"id": {"S": need_id}},
                    "UpdateExpression": "SET committed = committed + :q, version = version + :one",
                    "ConditionExpression": "version = :old_v AND #st = :open",
                    "ExpressionAttributeNames": {"#st": "status"},
                    "ExpressionAttributeValues": {
                        ":q": {"N": str(qty)},
                        ":one": {"N": "1"},
                        ":old_v": {"N": str(need_version)},
                        ":open": {"S": "OPEN"},
                    },
                }
            },
            {
                "Put": {
                    "TableName": os.environ["CLAIMS_TABLE"],
                    "Item": claim_item,
                    "ConditionExpression": "attribute_not_exists(id)",
                }
            },
        ]

        try:
            transact_write(tx_items)
        except TransactionConflictError:
            if idempotency_key is not None:
                existing, lookup_error = _existing_idempotent_claim(
                    claim_id, volunteer_id, fingerprint
                )
                if lookup_error:
                    return lookup_error
                if existing:
                    return existing
                if attempt + 1 < attempts:
                    continue
            return response(
                409,
                {
                    "error": "Just taken or changed by someone else. Retry the same request.",
                    "retryable": idempotency_key is not None,
                },
            )

        return _claim_response(claim_record, False)

    return response(
        409,
        {
            "error": "Claim transaction conflicted repeatedly. Retry the same request.",
            "retryable": True,
        },
    )


def _run_tx(tx_items: list[dict]) -> dict | None:
    if len(tx_items) > 100:
        return response(409, {"error": "Too many items in one transaction."})
    try:
        transact_write(tx_items)
    except TransactionConflictError:
        return response(409, {"error": "Just taken or changed by someone else. Refresh and try again."})
    return None


def _claim_status_tx(claim_id: str, old_version: int, old_status: str, new_status: str) -> dict:
    return {
        "Update": {
            "TableName": os.environ["CLAIMS_TABLE"],
            "Key": {"id": {"S": claim_id}},
            "UpdateExpression": "SET #st = :new_st, version = version + :one",
            "ConditionExpression": "version = :old_v AND #st = :old_st",
            "ExpressionAttributeNames": {"#st": "status"},
            "ExpressionAttributeValues": {
                ":new_st": {"S": new_status},
                ":old_st": {"S": old_status},
                ":old_v": {"N": str(old_version)},
                ":one": {"N": "1"},
            },
        }
    }


def _lot_add_tx(lot_id: str, old_version: int, delta: int) -> dict:
    return {
        "Update": {
            "TableName": os.environ["LOTS_TABLE"],
            "Key": {"id": {"S": lot_id}},
            "UpdateExpression": "SET available = available + :d, version = version + :one",
            "ConditionExpression": "version = :old_v",
            "ExpressionAttributeValues": {
                ":d": {"N": str(delta)},
                ":old_v": {"N": str(old_version)},
                ":one": {"N": "1"},
            },
        }
    }


def _claim_ttl_seconds() -> int:
    raw_ttl = os.environ.get("CLAIM_TTL_SECONDS", str(DEFAULT_CLAIM_TTL_SECONDS))
    try:
        ttl_seconds = int(raw_ttl)
    except ValueError as exc:
        raise ValueError("CLAIM_TTL_SECONDS must be a positive integer.") from exc
    if ttl_seconds <= 0:
        raise ValueError("CLAIM_TTL_SECONDS must be a positive integer.")
    return ttl_seconds


def _integer_epoch(value) -> int | None:
    if isinstance(value, int) and not isinstance(value, bool):
        return value
    if isinstance(value, Decimal) and value.is_finite() and value == value.to_integral_value():
        return int(value)
    return None


def _created_at_epoch(value) -> int | None:
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        parsed = datetime.fromisoformat(value.strip())
        if parsed.tzinfo is None or parsed.utcoffset() is None:
            return None
        return int(parsed.timestamp())
    except (OverflowError, OSError, ValueError):
        return None


def _claim_expires_at(claim: dict) -> int:
    if "expiresAt" in claim:
        expiry = _integer_epoch(claim["expiresAt"])
        return expiry if expiry is not None else 0

    created_at = _created_at_epoch(claim.get("createdAt"))
    if created_at is None:
        return 0
    return created_at + _claim_ttl_seconds()


def _dynamodb_value(value) -> dict:
    if value is None:
        return {"NULL": True}
    if isinstance(value, bool):
        return {"BOOL": value}
    if isinstance(value, str):
        return {"S": value}
    if isinstance(value, int):
        return {"N": str(value)}
    if isinstance(value, Decimal) and value.is_finite():
        return {"N": str(value)}
    if isinstance(value, (bytes, bytearray)):
        return {"B": bytes(value)}
    raise ValueError("Unsupported legacy claim timestamp value.")


def _claim_expiry_condition(claim: dict) -> tuple[str, dict, dict]:
    names = {"#expires": "expiresAt"}
    if "expiresAt" in claim:
        expiry = _integer_epoch(claim["expiresAt"])
        if expiry is not None:
            return (
                "#expires = :expiry AND #expires <= :now",
                names,
                {":expiry": {"N": str(expiry)}},
            )
        return (
            "#expires = :stored_expiry",
            names,
            {":stored_expiry": _dynamodb_value(claim["expiresAt"])},
        )

    names["#created"] = "createdAt"
    if "createdAt" in claim:
        return (
            "attribute_not_exists(#expires) AND #created = :created_at",
            names,
            {":created_at": _dynamodb_value(claim["createdAt"])},
        )
    return (
        "attribute_not_exists(#expires) AND attribute_not_exists(#created)",
        names,
        {},
    )


def _expire_claim(
    claim_id: str, now: int
) -> tuple[dict | None, dict | None, bool]:
    claims_table = get_table(os.environ["CLAIMS_TABLE"])
    lots_table = get_table(os.environ["LOTS_TABLE"])
    needs_table = get_table(os.environ["NEEDS_TABLE"])

    for attempt in range(EXPIRATION_RETRY_ATTEMPTS):
        claim = claims_table.get_item(
            Key={"id": claim_id}, ConsistentRead=True
        ).get("Item")
        if not claim or claim.get("status") != "CLAIMED":
            return claim, None, False

        deadline = _claim_expires_at(claim)
        if deadline > now:
            return claim, None, False

        try:
            expiry_condition, expiry_names, expiry_values = _claim_expiry_condition(claim)
        except ValueError as exc:
            return None, response(409, {"error": str(exc)}), False

        lot = lots_table.get_item(
            Key={"id": claim["lotId"]}, ConsistentRead=True
        ).get("Item")
        need = needs_table.get_item(
            Key={"id": claim["needId"]}, ConsistentRead=True
        ).get("Item")
        if not lot or not need:
            return (
                None,
                response(
                    409, {"error": "Cannot expire reservation with a missing lot or need."}
                ),
                False,
            )

        qty = int(claim["qty"])
        claim_values = {
            ":claim_v": {"N": str(int(claim.get("version", 1)))},
            ":claimed": {"S": "CLAIMED"},
            ":one": {"N": "1"},
            **expiry_values,
        }
        claim_condition = (
            "version = :claim_v AND #st = :claimed AND " + expiry_condition
        )
        if "#expires <= :now" in expiry_condition:
            claim_values[":now"] = {"N": str(now)}

        tx_items = [
            {
                "Update": {
                    "TableName": os.environ["CLAIMS_TABLE"],
                    "Key": {"id": {"S": claim_id}},
                    "UpdateExpression": "SET #st = :expired, version = version + :one",
                    "ConditionExpression": claim_condition,
                    "ExpressionAttributeNames": {"#st": "status", **expiry_names},
                    "ExpressionAttributeValues": {
                        **claim_values,
                        ":expired": {"S": "EXPIRED"},
                    },
                }
            },
            _lot_add_tx(lot["id"], int(lot.get("version", 1)), qty),
            {
                "Update": {
                    "TableName": os.environ["NEEDS_TABLE"],
                    "Key": {"id": {"S": need["id"]}},
                    "UpdateExpression": "SET committed = committed - :q, version = version + :one",
                    "ConditionExpression": "version = :need_v AND committed >= :q",
                    "ExpressionAttributeValues": {
                        ":q": {"N": str(qty)},
                        ":one": {"N": "1"},
                        ":need_v": {"N": str(int(need.get("version", 1)))},
                    },
                }
            },
        ]

        try:
            transact_write(tx_items)
        except TransactionConflictError:
            if attempt + 1 == EXPIRATION_RETRY_ATTEMPTS:
                return (
                    None,
                    response(
                        409,
                        {"error": "Reservation changed concurrently; retry this request."},
                    ),
                    False,
                )
            continue

        return (
            {
                **claim,
                "status": "EXPIRED",
                "version": int(claim.get("version", 1)) + 1,
            },
            None,
            True,
        )

    return (
        None,
        response(409, {"error": "Reservation changed concurrently; retry this request."}),
        False,
    )


def _expire_claims(
    claims: list[dict] | None = None, now: int | None = None
) -> tuple[list[dict] | None, dict[str, tuple[int, int]], dict | None]:
    if claims is None:
        claims = _scan_all(
            get_table(os.environ["CLAIMS_TABLE"]), ConsistentRead=True
        )
    fixed_now = now
    claims_by_id = {claim.get("id"): claim for claim in claims if claim.get("id")}
    expired_needs: dict[str, tuple[int, int]] = {}

    for claim in claims:
        if claim.get("status") != "CLAIMED":
            continue
        current_time = int(time.time()) if fixed_now is None else fixed_now
        claim_id = claim.get("id")
        if not claim_id:
            return (
                None,
                expired_needs,
                response(409, {"error": "Cannot expire a claim without an id."}),
            )
        if _claim_expires_at(claim) > current_time:
            continue

        fresh_claim, error, expired = _expire_claim(claim_id, current_time)
        if error:
            return None, expired_needs, error
        if expired:
            need_id = str(fresh_claim["needId"])
            count, qty = expired_needs.get(need_id, (0, 0))
            expired_needs[need_id] = (count + 1, qty + int(fresh_claim["qty"]))
        if fresh_claim is None:
            claims_by_id.pop(claim_id, None)
        else:
            claims_by_id[claim_id] = fresh_claim

    return list(claims_by_id.values()), expired_needs, None


def _backfill_legacy_claim_expiry(claim_id: str) -> tuple[dict | None, dict | None]:
    claims_table = get_table(os.environ["CLAIMS_TABLE"])
    for attempt in range(EXPIRATION_RETRY_ATTEMPTS):
        claim = claims_table.get_item(
            Key={"id": claim_id}, ConsistentRead=True
        ).get("Item")
        if not claim or claim.get("status") != "CLAIMED" or "expiresAt" in claim:
            return claim, None

        now = int(time.time())
        expires_at = _claim_expires_at(claim)
        if expires_at <= now:
            return claim, None
        try:
            condition, names, values = _claim_expiry_condition(claim)
        except ValueError as exc:
            return None, response(409, {"error": str(exc)})

        tx = [
            {
                "Update": {
                    "TableName": os.environ["CLAIMS_TABLE"],
                    "Key": {"id": {"S": claim_id}},
                    "UpdateExpression": "SET #expires = :expiry, version = version + :one",
                    "ConditionExpression": (
                        "version = :claim_v AND #st = :claimed AND " + condition
                    ),
                    "ExpressionAttributeNames": {
                        "#st": "status",
                        **names,
                    },
                    "ExpressionAttributeValues": {
                        ":claim_v": {"N": str(int(claim.get("version", 1)))},
                        ":claimed": {"S": "CLAIMED"},
                        ":expiry": {"N": str(expires_at)},
                        ":one": {"N": "1"},
                        **values,
                    },
                }
            }
        ]
        try:
            transact_write(tx)
        except TransactionConflictError:
            if attempt + 1 == EXPIRATION_RETRY_ATTEMPTS:
                return None, response(
                    409,
                    {"error": "Reservation changed concurrently; retry this request."},
                )
            continue

        return {
            **claim,
            "expiresAt": expires_at,
            "version": int(claim.get("version", 1)) + 1,
        }, None

    return None, response(
        409, {"error": "Reservation changed concurrently; retry this request."}
    )


def _claim_pickup_tx(claim: dict, now: int, point_id: str | None = None, shelter_id: str | None = None) -> dict:
    expires_at = _integer_epoch(claim.get("expiresAt"))
    if expires_at is None:
        raise ValueError("Claim expiration must be materialized before pickup.")
    tx = {
        "Update": {
            "TableName": os.environ["CLAIMS_TABLE"],
            "Key": {"id": {"S": claim["id"]}},
            "UpdateExpression": "SET #st = :picked_up, pickedUpAt = :now, version = version + :one",
            "ConditionExpression": (
                "version = :old_v AND #st = :claimed "
                "AND #expires = :expiry AND #expires > :now"
            ),
            "ExpressionAttributeNames": {
                "#st": "status",
                "#expires": "expiresAt",
            },
            "ExpressionAttributeValues": {
                ":old_v": {"N": str(int(claim.get("version", 1)))},
                ":claimed": {"S": "CLAIMED"},
                ":picked_up": {"S": "PICKED_UP"},
                ":expiry": {"N": str(expires_at)},
                ":now": {"N": str(now)},
                ":one": {"N": "1"},
            },
        }
    }
    if point_id and shelter_id:
        update = tx["Update"]
        update["UpdateExpression"] += ", pickupNeedId = :pickup_need, pickupPointId = :pickup_point, pickupShelterId = :pickup_shelter"
        update["ExpressionAttributeValues"].update({
            ":pickup_need": {"S": claim["needId"]}, ":pickup_point": {"S": point_id},
            ":pickup_shelter": {"S": shelter_id}
        })
    return tx


def _calculate_delivery_estimate(claim: dict, lot: dict, picked_up_at: int) -> bool:
    """Calculate once outside pickup and conditionally attach the result to the claim."""
    from boto3.dynamodb.types import TypeSerializer

    need = get_table(os.environ["NEEDS_TABLE"]).get_item(
        Key={"id": claim["needId"]}, ConsistentRead=True
    ).get("Item")
    if not need:
        return False
    origin_id, destination_id = lot.get("pointId"), need.get("shelterId")
    if claim.get("pickupShelterId") and claim["pickupShelterId"] != destination_id:
        return False
    users = _scan_all(get_table(os.environ["USERS_TABLE"]), ConsistentRead=True)
    relevant = [u for u in users if u.get("entityId") in (origin_id, destination_id)
                and u.get("role") in ("point", "shelter")]
    origins = [u for u in relevant if u.get("entityId") == origin_id]
    destinations = [u for u in relevant if u.get("entityId") == destination_id]
    if len(origins) != 1 or len(destinations) != 1:
        return False
    origin, destination = origins[0], destinations[0]
    if not origin.get("email") or not destination.get("email"):
        return False
    start, end = coordinates(origin.get("organisationLocation")), coordinates(destination.get("organisationLocation"))
    if not start or not end:
        return False
    route = calculate_road_route(start, end)
    serialize = TypeSerializer().serialize
    estimate = {
        "source": "pickup-based-estimate", "destinationId": destination_id,
        "needId": claim["needId"], "pointId": origin_id,
        "originLocation": origin["organisationLocation"],
        "destinationLocation": destination["organisationLocation"],
        "distanceMeters": route["distanceMeters"], "durationSeconds": route["durationSeconds"],
        "estimatedArrivalAt": picked_up_at + route["durationSeconds"],
        "calculatedAt": int(time.time()), "pickupClaimVersion": int(claim["version"]) + 1,
    }
    checks = []
    for row in (origin, destination):
        checks.append({"ConditionCheck": {
            "TableName": os.environ["USERS_TABLE"], "Key": {"email": {"S": row["email"]}},
            "ConditionExpression": "entityId = :entity AND #role = :role AND organisationLocation = :location",
            "ExpressionAttributeNames": {"#role": "role"},
            "ExpressionAttributeValues": {":entity": serialize(row["entityId"]),
                                          ":role": serialize(row["role"]),
                                          ":location": serialize(row["organisationLocation"])},
        }})
    checks.extend([
        {"ConditionCheck": {"TableName": os.environ["NEEDS_TABLE"], "Key": {"id": {"S": need["id"]}},
                            "ConditionExpression": "shelterId = :destination",
                            "ExpressionAttributeValues": {":destination": {"S": destination_id}}}},
        {"ConditionCheck": {"TableName": os.environ["LOTS_TABLE"], "Key": {"id": {"S": lot["id"]}},
                            "ConditionExpression": "pointId = :point",
                            "ExpressionAttributeValues": {":point": {"S": origin_id}}}},
        {"Update": {"TableName": os.environ["CLAIMS_TABLE"], "Key": {"id": {"S": claim["id"]}},
                    "UpdateExpression": "SET deliveryEstimate = :estimate, version = version + :one",
                    "ConditionExpression": "version = :version AND #st = :picked AND needId = :need AND lotId = :lot AND pickedUpAt = :pickup",
                    "ExpressionAttributeNames": {"#st": "status"},
                    "ExpressionAttributeValues": {":estimate": serialize(estimate), ":one": {"N": "1"},
                        ":version": {"N": str(int(claim["version"]) + 1)}, ":picked": {"S": "PICKED_UP"},
                        ":need": {"S": claim["needId"]}, ":lot": {"S": claim["lotId"]},
                        ":pickup": {"N": str(picked_up_at)}}}},
    ])
    transact_write(checks)
    return True


def handle_retry_delivery_eta(event: dict) -> dict:
    """Let the receiving shelter request a bounded, claim-scoped recovery."""
    user = _get_user(event)
    if not user or user.get("role") != "shelter":
        return response(403, {"error": "Shelter role required."})
    claim_id = (event.get("pathParameters") or {}).get("id")
    if not claim_id:
        return response(400, {"error": "Claim ID is required."})
    claim = get_table(os.environ["CLAIMS_TABLE"]).get_item(
        Key={"id": claim_id}, ConsistentRead=True
    ).get("Item")
    if not claim:
        return response(404, {"error": "Claim not found."})
    need = get_table(os.environ["NEEDS_TABLE"]).get_item(
        Key={"id": claim["needId"]}, ConsistentRead=True
    ).get("Item")
    lot = get_table(os.environ["LOTS_TABLE"]).get_item(
        Key={"id": claim["lotId"]}, ConsistentRead=True
    ).get("Item")
    if not need or need.get("shelterId") != user["entityId"]:
        return response(403, {"error": "Not your shelter delivery."})
    if not lot or not _eta_retry_eligible(claim, lot, user["entityId"]):
        return response(409, {"error": "An estimate cannot be calculated for this delivery."})
    if _valid_delivery_estimate(claim, lot, user["entityId"], _organisation_locations()):
        return response(200, {"id": claim_id, "status": "available"})
    now = int(time.time())
    last_attempt = _integer_epoch(claim.get("etaRetryAt"))
    if last_attempt is not None and now - last_attempt < 60:
        return response(429, {"error": "Please wait before retrying the estimate."})
    items = [
        {"ConditionCheck": {"TableName": os.environ["NEEDS_TABLE"], "Key": {"id": {"S": need["id"]}},
                            "ConditionExpression": "shelterId = :shelter",
                            "ExpressionAttributeValues": {":shelter": {"S": user["entityId"]}}}},
        {"ConditionCheck": {"TableName": os.environ["LOTS_TABLE"], "Key": {"id": {"S": lot["id"]}},
                            "ConditionExpression": "pointId = :point",
                            "ExpressionAttributeValues": {":point": {"S": lot["pointId"]}}}},
        {"Update": {"TableName": os.environ["CLAIMS_TABLE"], "Key": {"id": {"S": claim_id}},
                    "UpdateExpression": "SET etaRetryAt = :now, version = version + :one REMOVE deliveryEstimate",
                    "ConditionExpression": "version = :version AND #st = :picked AND needId = :need AND lotId = :lot AND pickedUpAt = :pickup AND pickupNeedId = :need AND pickupPointId = :point AND pickupShelterId = :shelter AND (attribute_not_exists(etaRetryAt) OR etaRetryAt <= :cutoff)",
                    "ExpressionAttributeNames": {"#st": "status"},
                    "ExpressionAttributeValues": {":now": {"N": str(now)}, ":cutoff": {"N": str(now - 60)},
                        ":one": {"N": "1"}, ":version": {"N": str(int(claim["version"]))},
                        ":picked": {"S": "PICKED_UP"}, ":need": {"S": claim["needId"]},
                        ":lot": {"S": claim["lotId"]}, ":pickup": {"N": str(int(claim["pickedUpAt"]))},
                        ":point": {"S": lot["pointId"]}, ":shelter": {"S": user["entityId"]}}}},
    ]
    try:
        transact_write(items)
    except TransactionConflictError:
        return response(409, {"error": "Delivery changed or an estimate is already being calculated. Refresh and try again."})
    try:
        if _calculate_delivery_estimate(claim, lot, int(claim["pickedUpAt"])):
            return response(200, {"id": claim_id, "status": "available"})
    except Exception:  # A committed retry reservation must return a sanitized error.
        import logging
        logging.getLogger(__name__).exception("Delivery ETA retry failed for claim %s", claim_id)
    return response(503, {"error": "Estimate unavailable. Check organisation locations and retry after one minute."})


def handle_cancel_claim(event: dict) -> dict:
    user = _get_user(event)
    if not user or user.get("role") not in ("volunteer", "point"):
        return response(403, {"error": "Volunteer or collection point role required."})

    claim_id = (event.get("pathParameters") or {}).get("id")
    if not claim_id:
        return response(400, {"error": "Claim ID is required."})

    _, _, expiry_error = _expire_claims()
    if expiry_error:
        return expiry_error

    claims_table = get_table(os.environ["CLAIMS_TABLE"])
    lots_table = get_table(os.environ["LOTS_TABLE"])
    needs_table = get_table(os.environ["NEEDS_TABLE"])

    claim = claims_table.get_item(Key={"id": claim_id}, ConsistentRead=True).get("Item")
    if not claim:
        return response(404, {"error": "Claim not found."})

    lot = lots_table.get_item(Key={"id": claim["lotId"]}, ConsistentRead=True).get("Item")
    need = needs_table.get_item(Key={"id": claim["needId"]}, ConsistentRead=True).get("Item")
    if not lot or not need:
        return response(404, {"error": "Linked lot or need not found."})

    if user["role"] == "volunteer" and claim.get("volunteerId") != user["entityId"]:
        return response(403, {"error": "Not your claim."})
    if user["role"] == "point" and lot.get("pointId") != user["entityId"]:
        return response(403, {"error": "Not your collection point."})

    if claim.get("status") != "CLAIMED":
        return response(409, {"error": "Only CLAIMED pickups can be cancelled or released."})

    qty = int(claim["qty"])
    tx_items = [
        _claim_status_tx(claim_id, int(claim["version"]), "CLAIMED", "RELEASED"),
        _lot_add_tx(lot["id"], int(lot["version"]), qty),
        {
            "Update": {
                "TableName": os.environ["NEEDS_TABLE"],
                "Key": {"id": {"S": need["id"]}},
                "UpdateExpression": "SET committed = committed - :q, version = version + :one",
                "ConditionExpression": "version = :old_v AND committed >= :q",
                "ExpressionAttributeValues": {
                    ":q": {"N": str(qty)},
                    ":old_v": {"N": str(int(need["version"]))},
                    ":one": {"N": "1"},
                },
            }
        },
    ]

    err = _run_tx(tx_items)
    if err:
        return err
    return response(200, {"id": claim_id, "status": "RELEASED"})


def handle_mark_picked_up(event: dict) -> dict:
    user = _get_user(event)
    if not user or user.get("role") != "point":
        return response(403, {"error": "Collection point role required."})

    claim_id = (event.get("pathParameters") or {}).get("id")
    if not claim_id:
        return response(400, {"error": "Claim ID is required."})

    _, _, expiry_error = _expire_claims()
    if expiry_error:
        return expiry_error

    claims_table = get_table(os.environ["CLAIMS_TABLE"])
    lots_table = get_table(os.environ["LOTS_TABLE"])

    claim = claims_table.get_item(Key={"id": claim_id}, ConsistentRead=True).get("Item")
    if not claim:
        return response(404, {"error": "Claim not found."})

    lot = lots_table.get_item(Key={"id": claim["lotId"]}, ConsistentRead=True).get("Item")
    if not lot:
        return response(404, {"error": "Lot not found."})
    if lot.get("pointId") != user["entityId"]:
        return response(403, {"error": "Not your collection point."})

    if claim.get("status") == "EXPIRED":
        return response(409, {"error": "This reservation has expired. The stock was released."})
    if claim.get("status") != "CLAIMED":
        return response(409, {"error": "Only CLAIMED pickups can be marked picked up."})

    now = int(time.time())
    if _claim_expires_at(claim) <= now:
        expired_claim, expiry_error, _ = _expire_claim(claim_id, now)
        if expiry_error:
            return expiry_error
        if expired_claim and expired_claim.get("status") != "EXPIRED":
            return response(409, {"error": "This reservation is no longer available."})
        return response(409, {"error": "This reservation has expired. The stock was released."})

    if "expiresAt" not in claim:
        claim, expiry_error = _backfill_legacy_claim_expiry(claim_id)
        if expiry_error:
            return expiry_error
        if not claim or claim.get("status") != "CLAIMED":
            return response(409, {"error": "This reservation is no longer available."})
        now = int(time.time())
        if _claim_expires_at(claim) <= now:
            expired_claim, expiry_error, _ = _expire_claim(claim_id, now)
            if expiry_error:
                return expiry_error
            if expired_claim and expired_claim.get("status") != "EXPIRED":
                return response(409, {"error": "This reservation is no longer available."})
            return response(
                409, {"error": "This reservation has expired. The stock was released."}
            )

    pickup_shelter = None
    try:
        pickup_need = get_table(os.environ["NEEDS_TABLE"]).get_item(
            Key={"id": claim["needId"]}, ConsistentRead=True
        ).get("Item")
        pickup_shelter = pickup_need.get("shelterId") if pickup_need else None
    except Exception:  # Missing provenance must not block pickup.
        import logging
        logging.getLogger(__name__).exception("Unable to resolve pickup destination for claim %s", claim_id)
    err = _run_tx([_claim_pickup_tx(claim, now, lot.get("pointId"), pickup_shelter)])
    if err:
        return err
    try:
        if pickup_shelter:
            _calculate_delivery_estimate({**claim, "pickupShelterId": pickup_shelter}, lot, now)
    except Exception:
        # The pickup is already committed; an estimate must never undo it.
        import logging
        logging.getLogger(__name__).exception("Delivery estimate unavailable for claim %s", claim_id)
    return response(200, {"id": claim_id, "status": "PICKED_UP"})


def handle_mark_delivered(event: dict) -> dict:
    user = _get_user(event)
    if not user or user.get("role") != "shelter":
        return response(403, {"error": "Shelter role required."})

    claim_id = (event.get("pathParameters") or {}).get("id")
    if not claim_id:
        return response(400, {"error": "Claim ID is required."})

    claims_table = get_table(os.environ["CLAIMS_TABLE"])
    needs_table = get_table(os.environ["NEEDS_TABLE"])

    claim = claims_table.get_item(Key={"id": claim_id}, ConsistentRead=True).get("Item")
    if not claim:
        return response(404, {"error": "Claim not found."})

    need = needs_table.get_item(Key={"id": claim["needId"]}, ConsistentRead=True).get("Item")
    if not need:
        return response(404, {"error": "Need not found."})
    if need.get("shelterId") != user["entityId"]:
        return response(403, {"error": "Not your shelter."})

    if claim.get("status") != "PICKED_UP":
        return response(409, {"error": "Only PICKED_UP deliveries can be marked received."})

    delivery_tx = _claim_status_tx(claim_id, int(claim["version"]), "PICKED_UP", "DELIVERED")
    delivery_tx["Update"]["UpdateExpression"] += ", deliveredAt = :delivered_at"
    delivery_tx["Update"]["ExpressionAttributeValues"][":delivered_at"] = {"N": str(int(time.time()))}
    err = _run_tx([delivery_tx])
    if err:
        return err
    return response(200, {"id": claim_id, "status": "DELIVERED"})


def _parse_cart_items(raw_items) -> tuple[dict[tuple[str, str], int] | None, dict | None]:
    if not isinstance(raw_items, list) or not raw_items:
        return None, response(400, {"error": "items must be a non-empty list."})
    grouped: dict[tuple[str, str], int] = {}
    for entry in raw_items:
        if not isinstance(entry, dict):
            return None, response(400, {"error": "Each item must be an object."})
        item = entry.get("item")
        size = entry.get("size")
        qty = entry.get("qty")
        item_err = _validate_item_size(item, size)
        if item_err:
            return None, item_err
        if not isinstance(qty, int) or isinstance(qty, bool) or qty <= 0:
            return None, response(400, {"error": "qty must be a positive whole number."})
        grouped[(item, size)] = grouped.get((item, size), 0) + qty
    return grouped, None


def handle_post_stock(event: dict) -> dict:
    user = _get_user(event)
    if not user or user.get("role") != "point":
        return response(403, {"error": "Collection point role required."})

    try:
        body = _parse_body(event)
    except Exception:
        return response(400, {"error": "Invalid JSON body."})

    is_batch = isinstance(body, dict) and "items" in body
    if is_batch:
        grouped, parse_err = _parse_cart_items(body.get("items"))
        if parse_err:
            return parse_err
    else:
        item = body.get("item")
        size = body.get("size")
        qty = body.get("qty")
        item_err = _validate_item_size(item, size)
        if item_err:
            return item_err
        if not isinstance(qty, int) or isinstance(qty, bool) or qty <= 0:
            return response(400, {"error": "qty must be a positive whole number."})
        grouped = {(item, size): qty}

    point_id = user["entityId"]
    lots_table = get_table(os.environ["LOTS_TABLE"])
    all_lots = _scan_all(lots_table, ConsistentRead=True)
    point_lots = [l for l in all_lots if l.get("pointId") == point_id]
    existing_by_key = {
        (l.get("item"), l.get("size")): l for l in point_lots
    }
    sample = point_lots[0] if point_lots else {}

    created_at = datetime.fromtimestamp(int(time.time()), timezone.utc).isoformat()
    tx_items: list[dict] = []
    results: list[dict] = []
    for (item, size), qty in grouped.items():
        existing = existing_by_key.get((item, size))
        if existing:
            tx_items.append(_lot_add_tx(existing["id"], int(existing["version"]), qty))
            results.append(
                {
                    "id": existing["id"],
                    "item": item,
                    "size": size,
                    "available": int(existing["available"]) + qty,
                }
            )
        else:
            lot_id = f"lot-{uuid.uuid4().hex[:12]}"
            tx_items.append(
                {
                    "Put": {
                        "TableName": os.environ["LOTS_TABLE"],
                        "Item": {
                            "id": {"S": lot_id},
                            "pointId": {"S": point_id},
                            "pointName": {"S": str(sample.get("pointName") or user.get("name", point_id))},
                            "address": {"S": str(sample.get("address") or "")},
                            "phone": {"S": str(sample.get("phone") or user.get("phone", ""))},
                            "item": {"S": item},
                            "size": {"S": size},
                            "available": {"N": str(qty)},
                            "createdAt": {"S": created_at},
                            "version": {"N": "1"},
                        },
                        "ConditionExpression": "attribute_not_exists(id)",
                    }
                }
            )
            results.append(
                {"id": lot_id, "item": item, "size": size, "available": qty}
            )

    err = _run_tx(tx_items)
    if err:
        return err
    if is_batch:
        return response(200, {"items": results})
    return response(200, {"id": results[0]["id"], "available": results[0]["available"]})


def handle_post_need(event: dict) -> dict:
    user = _get_user(event)
    if not user or user.get("role") != "shelter":
        return response(403, {"error": "Shelter role required."})

    try:
        body = _parse_body(event)
    except Exception:
        return response(400, {"error": "Invalid JSON body."})

    is_batch = isinstance(body, dict) and "items" in body
    if is_batch:
        grouped, parse_err = _parse_cart_items(body.get("items"))
        if parse_err:
            return parse_err
    else:
        item = body.get("item")
        size = body.get("size")
        qty = body.get("qty")
        item_err = _validate_item_size(item, size)
        if item_err:
            return item_err
        if not isinstance(qty, int) or isinstance(qty, bool) or qty <= 0:
            return response(400, {"error": "qty must be a positive whole number."})
        grouped = {(item, size): qty}

    shelter_id = user["entityId"]
    needs_table = get_table(os.environ["NEEDS_TABLE"])
    shelter_needs = [
        n for n in _scan_all(needs_table, ConsistentRead=True) if n.get("shelterId") == shelter_id
    ]
    sample = shelter_needs[0] if shelter_needs else {}
    group_id = f"grp-{uuid.uuid4().hex[:12]}" if is_batch else None
    created_at = datetime.fromtimestamp(int(time.time()), timezone.utc).isoformat()

    tx_items: list[dict] = []
    results: list[dict] = []
    for (item, size), qty in grouped.items():
        need_id = f"need-{uuid.uuid4().hex[:12]}"
        need_item = {
            "id": {"S": need_id},
            "shelterId": {"S": shelter_id},
            "shelterName": {"S": str(sample.get("shelterName") or user.get("name", shelter_id))},
            "area": {"S": str(sample.get("area") or "")},
            "address": {"S": str(sample.get("address") or "")},
            "phone": {"S": str(sample.get("phone") or user.get("phone", ""))},
            "item": {"S": item},
            "size": {"S": size},
            "requested": {"N": str(qty)},
            "committed": {"N": "0"},
            "status": {"S": "OPEN"},
            "createdAt": {"S": created_at},
            "version": {"N": "1"},
        }
        if group_id:
            need_item["requestGroupId"] = {"S": group_id}
        tx_items.append(
            {
                "Put": {
                    "TableName": os.environ["NEEDS_TABLE"],
                    "Item": need_item,
                    "ConditionExpression": "attribute_not_exists(id)",
                }
            }
        )
        results.append(
            {
                "id": need_id,
                "item": item,
                "size": size,
                "requested": qty,
                "committed": 0,
                "status": "OPEN",
            }
        )

    err = _run_tx(tx_items)
    if err:
        return err
    if is_batch:
        return response(200, {"requestGroupId": group_id, "needs": results})
    return response(
        200,
        {
            "id": results[0]["id"],
            "requested": results[0]["requested"],
            "committed": 0,
            "status": "OPEN",
        },
    )


def _build_need_reduction_tx(
    need: dict,
    claims_to_adjust: list[dict],
    new_requested: int | None,
    new_status: str | None,
) -> tuple[list[dict], dict | None]:
    lots_table = get_table(os.environ["LOTS_TABLE"])
    tx_items = []
    lot_refunds: dict[str, int] = {}
    committed_drop = 0

    for c in claims_to_adjust:
        qty = int(c["qty"])
        committed_drop += qty
        if c["status"] == "CLAIMED":
            tx_items.append(_claim_status_tx(c["id"], int(c["version"]), "CLAIMED", "RELEASED"))
            lot_refunds[c["lotId"]] = lot_refunds.get(c["lotId"], 0) + qty
        elif c["status"] == "PICKED_UP":
            tx_items.append(_claim_status_tx(c["id"], int(c["version"]), "PICKED_UP", "NEEDS_REROUTE"))

    # Group lot refunds so each lot is updated at most once per DynamoDB transaction.
    for lot_id, refund in lot_refunds.items():
        lot = lots_table.get_item(Key={"id": lot_id}, ConsistentRead=True).get("Item")
        if not lot:
            return [], response(404, {"error": f"Lot {lot_id} not found."})
        tx_items.append(_lot_add_tx(lot_id, int(lot["version"]), refund))

    set_parts = ["version = version + :one"]
    expr_names = {"#st": "status"}
    expr_vals: dict[str, dict] = {
        ":one": {"N": "1"},
        ":old_v": {"N": str(int(need["version"]))},
        ":open": {"S": "OPEN"},
    }
    if new_requested is not None:
        set_parts.append("requested = :new_req")
        expr_vals[":new_req"] = {"N": str(new_requested)}
    if new_status is not None:
        set_parts.append("#st = :new_st")
        expr_vals[":new_st"] = {"S": new_status}
    if committed_drop > 0:
        set_parts.append("committed = committed - :drop")
        expr_vals[":drop"] = {"N": str(committed_drop)}

    need_update = {
        "Update": {
            "TableName": os.environ["NEEDS_TABLE"],
            "Key": {"id": {"S": need["id"]}},
            "UpdateExpression": "SET " + ", ".join(set_parts),
            "ConditionExpression": "version = :old_v AND #st = :open",
            "ExpressionAttributeNames": expr_names,
            "ExpressionAttributeValues": expr_vals,
        }
    }
    if committed_drop > 0:
        need_update["Update"]["ConditionExpression"] += " AND committed >= :drop"

    tx_items.insert(0, need_update)
    return tx_items, None


def handle_change_need_qty(event: dict) -> dict:
    user = _get_user(event)
    if not user or user.get("role") != "shelter":
        return response(403, {"error": "Shelter role required."})

    need_id = (event.get("pathParameters") or {}).get("id")
    if not need_id:
        return response(400, {"error": "Need ID is required."})

    try:
        body = _parse_body(event)
    except Exception:
        return response(400, {"error": "Invalid JSON body."})

    new_qty = body.get("qty") if "qty" in body else body.get("newQty")
    if not isinstance(new_qty, int) or isinstance(new_qty, bool) or new_qty <= 0:
        return response(400, {"error": "qty must be a positive whole number."})

    needs_table = get_table(os.environ["NEEDS_TABLE"])

    # Read the need before reading its claims.
    need = needs_table.get_item(Key={"id": need_id}, ConsistentRead=True).get("Item")
    if not need:
        return response(404, {"error": "Need not found."})
    if need.get("shelterId") != user["entityId"]:
        return response(403, {"error": "Not your shelter."})
    if need.get("status") != "OPEN":
        return response(409, {"error": "Cancelled needs cannot be changed."})

    all_claims, expired_needs, expiry_error = _expire_claims()
    if expiry_error:
        return expiry_error

    expired_count, expired_qty = expired_needs.get(need_id, (0, 0))
    if expired_count:
        need = {
            **need,
            "committed": int(need.get("committed", 0)) - expired_qty,
            "version": int(need.get("version", 1)) + expired_count,
        }

    need_claims = [c for c in all_claims if c.get("needId") == need_id]
    delivered_qty = sum(int(c["qty"]) for c in need_claims if c.get("status") == "DELIVERED")
    if new_qty < delivered_qty:
        return response(
            409,
            {"error": f"Cannot lower below already delivered quantity ({delivered_qty})."},
        )

    committed = int(need.get("committed", 0))
    to_adjust = []
    if new_qty < committed:
        undelivered = [
            c for c in need_claims if c.get("status") in ("CLAIMED", "PICKED_UP")
        ]
        undelivered.sort(key=lambda c: c.get("createdAt", ""), reverse=True)
        remaining = committed
        for c in undelivered:
            if remaining <= new_qty:
                break
            to_adjust.append(c)
            remaining -= int(c["qty"])

    tx_items, prep_err = _build_need_reduction_tx(need, to_adjust, new_requested=new_qty, new_status=None)
    if prep_err:
        return prep_err

    err = _run_tx(tx_items)
    if err:
        return err
    return response(200, {"id": need_id, "requested": new_qty})


def handle_cancel_need(event: dict) -> dict:
    user = _get_user(event)
    if not user or user.get("role") != "shelter":
        return response(403, {"error": "Shelter role required."})

    need_id = (event.get("pathParameters") or {}).get("id")
    if not need_id:
        return response(400, {"error": "Need ID is required."})

    needs_table = get_table(os.environ["NEEDS_TABLE"])

    # Read the need before reading its claims.
    need = needs_table.get_item(Key={"id": need_id}, ConsistentRead=True).get("Item")
    if not need:
        return response(404, {"error": "Need not found."})
    if need.get("shelterId") != user["entityId"]:
        return response(403, {"error": "Not your shelter."})
    if need.get("status") != "OPEN":
        return response(409, {"error": "Need is already cancelled."})

    all_claims, expired_needs, expiry_error = _expire_claims()
    if expiry_error:
        return expiry_error

    expired_count, expired_qty = expired_needs.get(need_id, (0, 0))
    if expired_count:
        need = {
            **need,
            "committed": int(need.get("committed", 0)) - expired_qty,
            "version": int(need.get("version", 1)) + expired_count,
        }

    need_claims = [
        c
        for c in all_claims
        if c.get("needId") == need_id and c.get("status") in ("CLAIMED", "PICKED_UP")
    ]

    tx_items, prep_err = _build_need_reduction_tx(need, need_claims, new_requested=None, new_status="CANCELLED")
    if prep_err:
        return prep_err

    err = _run_tx(tx_items)
    if err:
        return err
    return response(200, {"id": need_id, "status": "CANCELLED"})


def handle_reroute_claim(event: dict) -> dict:
    user = _get_user(event)
    if not user or user.get("role") != "volunteer":
        return response(403, {"error": "Volunteer role required."})

    claim_id = (event.get("pathParameters") or {}).get("id")
    if not claim_id:
        return response(400, {"error": "Claim ID is required."})

    try:
        body = _parse_body(event)
    except Exception:
        return response(400, {"error": "Invalid JSON body."})

    new_need_id = body.get("newNeedId")
    if not isinstance(new_need_id, str) or not new_need_id.strip():
        return response(400, {"error": "newNeedId is required."})
    new_need_id = new_need_id.strip()

    _, _, expiry_error = _expire_claims()
    if expiry_error:
        return expiry_error

    claims_table = get_table(os.environ["CLAIMS_TABLE"])
    lots_table = get_table(os.environ["LOTS_TABLE"])
    needs_table = get_table(os.environ["NEEDS_TABLE"])

    claim = claims_table.get_item(Key={"id": claim_id}, ConsistentRead=True).get("Item")
    if not claim:
        return response(404, {"error": "Claim not found."})
    if claim.get("volunteerId") != user["entityId"]:
        return response(403, {"error": "Not your claim."})
    if claim.get("status") != "NEEDS_REROUTE":
        return response(409, {"error": "Only NEEDS_REROUTE claims can be delivered elsewhere."})
    if new_need_id == claim.get("needId"):
        return response(400, {"error": "Choose a different need."})

    lot = lots_table.get_item(Key={"id": claim["lotId"]}, ConsistentRead=True).get("Item")
    new_need = needs_table.get_item(Key={"id": new_need_id}, ConsistentRead=True).get("Item")
    if not lot or not new_need:
        return response(404, {"error": "Target need or lot not found."})

    qty = int(claim["qty"])
    still_needed = int(new_need.get("requested", 0)) - int(new_need.get("committed", 0))
    if (
        new_need.get("status") != "OPEN"
        or new_need.get("item") != lot.get("item")
        or new_need.get("size") != lot.get("size")
        or still_needed < qty
    ):
        return response(409, {"error": "That shelter no longer has enough open need."})

    tx_items = [
        {
            "Update": {
                "TableName": os.environ["CLAIMS_TABLE"],
                "Key": {"id": {"S": claim_id}},
                "UpdateExpression": "SET needId = :new_need, #st = :picked, version = version + :one REMOVE pickupNeedId, pickupPointId, pickupShelterId, deliveryEstimate",
                "ConditionExpression": "version = :old_v AND #st = :reroute",
                "ExpressionAttributeNames": {"#st": "status"},
                "ExpressionAttributeValues": {
                    ":new_need": {"S": new_need_id},
                    ":picked": {"S": "PICKED_UP"},
                    ":reroute": {"S": "NEEDS_REROUTE"},
                    ":old_v": {"N": str(int(claim["version"]))},
                    ":one": {"N": "1"},
                },
            }
        },
        {
            "Update": {
                "TableName": os.environ["NEEDS_TABLE"],
                "Key": {"id": {"S": new_need_id}},
                "UpdateExpression": "SET committed = committed + :q, version = version + :one",
                "ConditionExpression": "version = :old_v AND #st = :open",
                "ExpressionAttributeNames": {"#st": "status"},
                "ExpressionAttributeValues": {
                    ":q": {"N": str(qty)},
                    ":old_v": {"N": str(int(new_need["version"]))},
                    ":open": {"S": "OPEN"},
                    ":one": {"N": "1"},
                },
            }
        },
    ]

    err = _run_tx(tx_items)
    if err:
        return err
    return response(200, {"id": claim_id, "needId": new_need_id, "status": "PICKED_UP"})


def handle_start_return(event: dict) -> dict:
    user = _get_user(event)
    if not user or user.get("role") != "volunteer":
        return response(403, {"error": "Volunteer role required."})

    claim_id = (event.get("pathParameters") or {}).get("id")
    if not claim_id:
        return response(400, {"error": "Claim ID is required."})

    claims_table = get_table(os.environ["CLAIMS_TABLE"])
    claim = claims_table.get_item(Key={"id": claim_id}, ConsistentRead=True).get("Item")
    if not claim:
        return response(404, {"error": "Claim not found."})
    if claim.get("volunteerId") != user["entityId"]:
        return response(403, {"error": "Not your claim."})
    if claim.get("status") != "NEEDS_REROUTE":
        return response(409, {"error": "Only NEEDS_REROUTE claims can be returned."})

    err = _run_tx([_claim_status_tx(claim_id, int(claim["version"]), "NEEDS_REROUTE", "RETURNING")])
    if err:
        return err
    return response(200, {"id": claim_id, "status": "RETURNING"})


def handle_confirm_return(event: dict) -> dict:
    user = _get_user(event)
    if not user or user.get("role") != "point":
        return response(403, {"error": "Collection point role required."})

    claim_id = (event.get("pathParameters") or {}).get("id")
    if not claim_id:
        return response(400, {"error": "Claim ID is required."})

    claims_table = get_table(os.environ["CLAIMS_TABLE"])
    lots_table = get_table(os.environ["LOTS_TABLE"])

    claim = claims_table.get_item(Key={"id": claim_id}, ConsistentRead=True).get("Item")
    if not claim:
        return response(404, {"error": "Claim not found."})

    lot = lots_table.get_item(Key={"id": claim["lotId"]}, ConsistentRead=True).get("Item")
    if not lot:
        return response(404, {"error": "Lot not found."})
    if lot.get("pointId") != user["entityId"]:
        return response(403, {"error": "Not your collection point."})
    if claim.get("status") != "RETURNING":
        return response(409, {"error": "Only RETURNING claims can be confirmed returned."})

    qty = int(claim["qty"])
    tx_items = [
        _claim_status_tx(claim_id, int(claim["version"]), "RETURNING", "RETURNED"),
        _lot_add_tx(lot["id"], int(lot["version"]), qty),
    ]

    err = _run_tx(tx_items)
    if err:
        return err
    return response(200, {"id": claim_id, "status": "RETURNED"})


def handle_reject_claim(event: dict) -> dict:
    user = _get_user(event)
    if not user or user.get("role") not in ("volunteer", "shelter"):
        return response(403, {"error": "Volunteer or shelter role required."})

    claim_id = (event.get("pathParameters") or {}).get("id")
    if not claim_id:
        return response(400, {"error": "Claim ID is required."})

    _, _, expiry_error = _expire_claims()
    if expiry_error:
        return expiry_error

    claims_table = get_table(os.environ["CLAIMS_TABLE"])
    lots_table = get_table(os.environ["LOTS_TABLE"])
    needs_table = get_table(os.environ["NEEDS_TABLE"])

    claim = claims_table.get_item(Key={"id": claim_id}, ConsistentRead=True).get("Item")
    if not claim:
        return response(404, {"error": "Claim not found."})

    lot = lots_table.get_item(Key={"id": claim["lotId"]}, ConsistentRead=True).get("Item")
    need = needs_table.get_item(Key={"id": claim["needId"]}, ConsistentRead=True).get("Item")
    if not lot or not need:
        return response(404, {"error": "Linked lot or need not found."})

    if user["role"] == "volunteer" and claim.get("volunteerId") != user["entityId"]:
        return response(403, {"error": "Not your claim."})
    if user["role"] == "shelter" and need.get("shelterId") != user["entityId"]:
        return response(403, {"error": "Not your shelter."})

    status = claim.get("status")
    qty = int(claim["qty"])

    if status == "EXPIRED":
        return response(409, {"error": "This reservation has expired. The stock was released."})

    if status == "CLAIMED":
        if "expiresAt" in claim and _claim_expires_at(claim) <= int(time.time()):
            return response(409, {"error": "This reservation has expired. The stock was released."})
        # Items have not left the pickup point yet; release directly back to the lot.
        tx_items = [
            _claim_status_tx(claim_id, int(claim["version"]), "CLAIMED", "RELEASED"),
            _lot_add_tx(lot["id"], int(lot["version"]), qty),
            {
                "Update": {
                    "TableName": os.environ["NEEDS_TABLE"],
                    "Key": {"id": {"S": need["id"]}},
                    "UpdateExpression": "SET committed = committed - :q, version = version + :one",
                    "ConditionExpression": "version = :old_v AND committed >= :q",
                    "ExpressionAttributeValues": {
                        ":q": {"N": str(qty)},
                        ":old_v": {"N": str(int(need["version"]))},
                        ":one": {"N": "1"},
                    },
                }
            },
        ]
        err = _run_tx(tx_items)
        if err:
            return err
        return response(200, {"id": claim_id, "status": "RELEASED"})

    if status == "PICKED_UP":
        # Items are in transit; reroute back to pickup point until confirmed returned.
        tx_items = [
            _claim_status_tx(claim_id, int(claim["version"]), "PICKED_UP", "RETURNING"),
            {
                "Update": {
                    "TableName": os.environ["NEEDS_TABLE"],
                    "Key": {"id": {"S": need["id"]}},
                    "UpdateExpression": "SET committed = committed - :q, version = version + :one",
                    "ConditionExpression": "version = :old_v AND committed >= :q",
                    "ExpressionAttributeValues": {
                        ":q": {"N": str(qty)},
                        ":old_v": {"N": str(int(need["version"]))},
                        ":one": {"N": "1"},
                    },
                }
            },
        ]
        err = _run_tx(tx_items)
        if err:
            return err
        return response(200, {"id": claim_id, "status": "RETURNING"})

    if status == "NEEDS_REROUTE" and user["role"] == "volunteer":
        err = _run_tx([_claim_status_tx(claim_id, int(claim["version"]), "NEEDS_REROUTE", "RETURNING")])
        if err:
            return err
        return response(200, {"id": claim_id, "status": "RETURNING"})

    return response(409, {"error": f"Cannot reject claim in status {status}."})


def handler(event: dict, _context) -> dict:
    if event.get("type") == "REQUEST":
        return handle_authorizer(event)

    route_key = event.get("routeKey")
    routes = {
        "POST /auth/login": handle_login,
        "GET /available": handle_get_available,
        "GET /my-claims": handle_get_my_claims,
        "POST /claims": handle_post_claim,
        "POST /claims/{id}/cancel": handle_cancel_claim,
        "POST /claims/{id}/picked-up": handle_mark_picked_up,
        "POST /claims/{id}/eta/retry": handle_retry_delivery_eta,
        "POST /claims/{id}/delivered": handle_mark_delivered,
        "GET /claims/{id}/reroute-options": handle_get_reroute_options,
        "GET /claims/{id}/route": handle_get_claim_route,
        "POST /claims/{id}/reroute": handle_reroute_claim,
        "POST /claims/{id}/return": handle_start_return,
        "POST /claims/{id}/confirm-return": handle_confirm_return,
        "POST /claims/{id}/reject": handle_reject_claim,
        "GET /point": handle_get_point,
        "POST /stock": handle_post_stock,
        "GET /shelter": handle_get_shelter,
        "POST /needs": handle_post_need,
        "POST /needs/{id}/quantity": handle_change_need_qty,
        "POST /needs/{id}/cancel": handle_cancel_need,
    }
    fn = routes.get(route_key)
    if fn:
        return fn(event)

    return response(404, {"error": "Route not found."})

