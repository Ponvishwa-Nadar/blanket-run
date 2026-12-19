import argparse
import os
import sys
from datetime import UTC, datetime
from decimal import Decimal

import boto3
from api import hash_password

DEMO_USERS = [
    {
        "email": "rahul@blanketrun.demo",
        "name": "Rahul",
        "phone": "98000-00301",
        "role": "volunteer",
        "entityId": "vol-rahul",
    },
    {
        "email": "priya@blanketrun.demo",
        "name": "Priya",
        "phone": "98000-00302",
        "role": "volunteer",
        "entityId": "vol-priya",
    },
    {
        "email": "amit@blanketrun.demo",
        "name": "Amit",
        "phone": "98000-00303",
        "role": "volunteer",
        "entityId": "vol-amit",
    },
    {
        "email": "neha@blanketrun.demo",
        "name": "Neha",
        "phone": "98000-00304",
        "role": "volunteer",
        "entityId": "vol-neha",
    },
    {
        "email": "rohan@blanketrun.demo",
        "name": "Rohan",
        "phone": "98000-00305",
        "role": "volunteer",
        "entityId": "vol-rohan",
    },
    {
        "email": "kavita@blanketrun.demo",
        "name": "Kavita",
        "phone": "98000-00306",
        "role": "volunteer",
        "entityId": "vol-kavita",
    },
    {
        "email": "vikram@blanketrun.demo",
        "name": "Vikram",
        "phone": "98000-00307",
        "role": "volunteer",
        "entityId": "vol-vikram",
    },
    {
        "email": "college@blanketrun.demo",
        "name": "College Hall",
        "phone": "98000-00101",
        "role": "point",
        "entityId": "pt-college",
        "organisationLocation": {"latitude": Decimal("18.5225"), "longitude": Decimal("73.8415")},
    },
    {
        "email": "greenpark@blanketrun.demo",
        "name": "Green Park Society",
        "phone": "98000-00102",
        "role": "point",
        "entityId": "pt-greenpark",
        "organisationLocation": {"latitude": Decimal("18.5074"), "longitude": Decimal("73.8077")},
    },
    {
        "email": "asha@blanketrun.demo",
        "name": "Asha Children's Home",
        "phone": "98000-00201",
        "role": "shelter",
        "entityId": "sh-asha",
        "organisationLocation": {"latitude": Decimal("18.5018"), "longitude": Decimal("73.8636")},
    },
    {
        "email": "sneha@blanketrun.demo",
        "name": "Sneha Old Age Home",
        "phone": "98000-00202",
        "role": "shelter",
        "entityId": "sh-sneha",
        "organisationLocation": {"latitude": Decimal("18.5289"), "longitude": Decimal("73.8744")},
    },
    {
        "email": "aadhar@blanketrun.demo",
        "name": "Aadhar Night Shelter",
        "phone": "98000-00203",
        "role": "shelter",
        "entityId": "sh-aadhar",
        "organisationLocation": {"latitude": Decimal("18.5167"), "longitude": Decimal("73.8419")},
    },
    {
        "email": "navjeevan@blanketrun.demo",
        "name": "Navjeevan Shelter",
        "phone": "98000-00204",
        "role": "shelter",
        "entityId": "sh-navjeevan",
        "organisationLocation": {"latitude": Decimal("18.5529"), "longitude": Decimal("73.8797")},
    },
    {
        "email": "sahara@blanketrun.demo",
        "name": "Sahara Community Hall",
        "phone": "98000-00205",
        "role": "shelter",
        "entityId": "sh-sahara",
        "organisationLocation": {"latitude": Decimal("18.5987"), "longitude": Decimal("73.7688")},
    },
    {
        "email": "umeed@blanketrun.demo",
        "name": "Umeed Relief Center",
        "phone": "98000-00206",
        "role": "shelter",
        "entityId": "sh-umeed",
        "organisationLocation": {"latitude": Decimal("18.5596"), "longitude": Decimal("73.7868")},
    },
    {
        "email": "karuna@blanketrun.demo",
        "name": "Karuna Ashram",
        "phone": "98000-00207",
        "role": "shelter",
        "entityId": "sh-karuna",
        "organisationLocation": {"latitude": Decimal("18.4774"), "longitude": Decimal("73.8659")},
    },
]


DEMO_LOTS = [
    {
        "id": "lot-1",
        "pointId": "pt-college",
        "pointName": "College Hall",
        "address": "Fergusson College Road, Shivajinagar, Pune 411004",
        "lat": Decimal("18.5225"),
        "lng": Decimal("73.8415"),
        "phone": "98000-00101",
        "item": "blanket",
        "size": "one-size",
        "available": 30,
        "version": 1,
    },
    {
        "id": "lot-2",
        "pointId": "pt-college",
        "pointName": "College Hall",
        "address": "Fergusson College Road, Shivajinagar, Pune 411004",
        "lat": Decimal("18.5225"),
        "lng": Decimal("73.8415"),
        "phone": "98000-00101",
        "item": "jacket",
        "size": "adult-M",
        "available": 6,
        "version": 1,
    },
    {
        "id": "lot-3",
        "pointId": "pt-greenpark",
        "pointName": "Green Park Society",
        "address": "Paud Road, Kothrud, Pune 411038",
        "lat": Decimal("18.5074"),
        "lng": Decimal("73.8077"),
        "phone": "98000-00102",
        "item": "blanket",
        "size": "one-size",
        "available": 15,
        "version": 1,
    },
    {
        "id": "lot-4",
        "pointId": "pt-greenpark",
        "pointName": "Green Park Society",
        "address": "Paud Road, Kothrud, Pune 411038",
        "lat": Decimal("18.5074"),
        "lng": Decimal("73.8077"),
        "phone": "98000-00102",
        "item": "jacket",
        "size": "child",
        "available": 10,
        "version": 1,
    },
]

DEMO_NEEDS = [
    {
        "id": "need-1",
        "shelterId": "sh-asha",
        "shelterName": "Asha Children's Home",
        "area": "Kothrud",
        "address": "Swargate Chowk, Satara Road, Pune 411042",
        "lat": Decimal("18.5018"),
        "lng": Decimal("73.8636"),
        "phone": "98000-00201",
        "item": "jacket",
        "size": "child",
        "requested": 10,
        "committed": 0,
        "status": "OPEN",
        "version": 1,
    },
    {
        "id": "need-2",
        "shelterId": "sh-asha",
        "shelterName": "Asha Children's Home",
        "area": "Kothrud",
        "address": "Swargate Chowk, Satara Road, Pune 411042",
        "lat": Decimal("18.5018"),
        "lng": Decimal("73.8636"),
        "phone": "98000-00201",
        "item": "blanket",
        "size": "one-size",
        "requested": 12,
        "committed": 0,
        "status": "OPEN",
        "version": 1,
    },
    {
        "id": "need-3",
        "shelterId": "sh-sneha",
        "shelterName": "Sneha Old Age Home",
        "area": "Shivajinagar",
        "address": "Station Road, Camp, Pune 411001",
        "lat": Decimal("18.5289"),
        "lng": Decimal("73.8744"),
        "phone": "98000-00202",
        "item": "jacket",
        "size": "adult-M",
        "requested": 6,
        "committed": 0,
        "status": "OPEN",
        "version": 1,
    },
    {
        "id": "need-4",
        "shelterId": "sh-sneha",
        "shelterName": "Sneha Old Age Home",
        "area": "Shivajinagar",
        "address": "Station Road, Camp, Pune 411001",
        "lat": Decimal("18.5289"),
        "lng": Decimal("73.8744"),
        "phone": "98000-00202",
        "item": "blanket",
        "size": "one-size",
        "requested": 20,
        "committed": 0,
        "status": "OPEN",
        "version": 1,
    },
    {
        "id": "need-5",
        "shelterId": "sh-aadhar",
        "shelterName": "Aadhar Night Shelter",
        "area": "Station Area",
        "address": "JM Road, Deccan Gymkhana, Pune 411004",
        "lat": Decimal("18.5167"),
        "lng": Decimal("73.8419"),
        "phone": "98000-00203",
        "item": "blanket",
        "size": "one-size",
        "requested": 15,
        "committed": 0,
        "status": "OPEN",
        "version": 1,
    },
]


def clear_table(table, key_name: str) -> None:
    scan_kwargs = {
        "ProjectionExpression": "#pk",
        "ExpressionAttributeNames": {"#pk": key_name},
    }
    res = table.scan(**scan_kwargs)
    items = res.get("Items", [])
    while "LastEvaluatedKey" in res:
        res = table.scan(ExclusiveStartKey=res["LastEvaluatedKey"], **scan_kwargs)
        items.extend(res.get("Items", []))

    if not items:
        return

    with table.batch_writer() as batch:
        for item in items:
            batch.delete_item(Key={key_name: item[key_name]})


def seed_all(password: str, prefix: str, region: str) -> None:
    dynamodb = boto3.resource("dynamodb", region_name=region)

    users_table = dynamodb.Table(os.environ.get("USERS_TABLE", f"{prefix}-users"))
    lots_table = dynamodb.Table(os.environ.get("LOTS_TABLE", f"{prefix}-lots"))
    needs_table = dynamodb.Table(os.environ.get("NEEDS_TABLE", f"{prefix}-needs"))
    claims_table = dynamodb.Table(os.environ.get("CLAIMS_TABLE", f"{prefix}-claims"))
    connections_table = dynamodb.Table(
        os.environ.get("CONNECTIONS_TABLE", f"{prefix}-connections")
    )

    clear_table(claims_table, "id")
    clear_table(lots_table, "id")
    clear_table(needs_table, "id")
    clear_table(connections_table, "connectionId")
    clear_table(users_table, "email")

    for u in DEMO_USERS:
        salt, password_hash = hash_password(password)
        users_table.put_item(
            Item={
                "email": u["email"],
                "name": u["name"],
                "phone": u["phone"],
                "role": u["role"],
                "entityId": u["entityId"],
                "salt": salt,
                "passwordHash": password_hash,
                **({"organisationLocation": u["organisationLocation"]} if "organisationLocation" in u else {}),
            }
        )
        print(f"Seeded user: {u['email']} ({u['role']} -> {u['entityId']})")

    seeded_at = datetime.now(UTC).isoformat()
    for lot in DEMO_LOTS:
        lots_table.put_item(Item={**lot, "createdAt": lot.get("createdAt") or seeded_at})
        print(f"Seeded lot: {lot['id']} ({lot['item']} {lot['size']} x{lot['available']})")

    for need in DEMO_NEEDS:
        needs_table.put_item(Item={**need, "createdAt": need.get("createdAt") or seeded_at})
        print(f"Seeded need: {need['id']} ({need['shelterName']} - {need['item']} {need['size']} x{need['requested']})")


def main() -> int:
    parser = argparse.ArgumentParser(description="Reset and seed Blanket Run DynamoDB tables.")
    parser.add_argument("password", help="Demo password assigned to all demo users.")
    parser.add_argument(
        "--prefix",
        default=os.environ.get("PROJECT_NAME", "blanket-run"),
        help="Table name prefix (default: PROJECT_NAME env or blanket-run).",
    )
    parser.add_argument(
        "--region",
        default=os.environ.get("AWS_REGION", "ap-south-1"),
        help="AWS region (default: ap-south-1).",
    )
    args = parser.parse_args()

    if not args.password:
        print("Password cannot be empty.", file=sys.stderr)
        return 1

    seed_all(args.password, args.prefix, args.region)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

