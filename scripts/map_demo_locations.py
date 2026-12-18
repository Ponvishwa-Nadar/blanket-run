"""Map illustrative fixtures to existing users; dry-run unless --apply is supplied."""

import argparse
import json
import sys
from decimal import Decimal
from pathlib import Path

import boto3

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))
from location import coordinates


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--mapping", required=True, help="JSON object of fixture ID to entityId")
    parser.add_argument("--table", required=True)
    parser.add_argument("--region", required=True)
    parser.add_argument("--apply", action="store_true", help="Perform conditional updates")
    args = parser.parse_args()
    fixtures = json.loads((ROOT / "fixtures" / "pune_locations.json").read_text(encoding="utf-8"), parse_float=Decimal)
    by_id = {row["id"]: row for row in fixtures}
    mapping = json.loads(Path(args.mapping).read_text(encoding="utf-8"))
    if not isinstance(mapping, dict) or not mapping or any(not isinstance(k, str) or not isinstance(v, str) or not v.strip() for k, v in mapping.items()):
        parser.error("Mapping must be a nonempty object of fixture IDs to entity IDs")
    if len(set(mapping.values())) != len(mapping) or any(k not in by_id for k in mapping):
        parser.error("Fixture IDs must exist and entity IDs must be unique")
    table = boto3.resource("dynamodb", region_name=args.region).Table(args.table)
    rows, kwargs = [], {"ProjectionExpression": "email, #r, entityId, organisationLocation", "ExpressionAttributeNames": {"#r": "role"}}
    while True:
        page = table.scan(**kwargs)
        rows.extend(page.get("Items", []))
        if "LastEvaluatedKey" not in page:
            break
        kwargs["ExclusiveStartKey"] = page["LastEvaluatedKey"]
    updates = []
    for fixture_id, entity_id in mapping.items():
        fixture = by_id[fixture_id]
        matches = [row for row in rows if row.get("entityId") == entity_id and row.get("role") in ("point", "shelter")]
        if len(matches) != 1 or matches[0].get("role") != fixture["role"] or "organisationLocation" in matches[0] or coordinates(fixture) is None:
            raise ValueError(f"Invalid, ambiguous, mismatched or already populated mapping: {fixture_id}")
        value = {key: fixture[key] for key in ("area", "latitude", "longitude", "source")}
        updates.append((matches[0]["email"], entity_id, fixture["role"], value))
        print(f"{'UPDATE' if args.apply else 'DRY RUN'} {fixture_id} -> {entity_id}: "
              f"area={value['area']!r}, latitude={value['latitude']}, "
              f"longitude={value['longitude']}, source={value['source']}")
    if args.apply:
        for email, entity_id, role, value in updates:
            table.update_item(Key={"email": email}, UpdateExpression="SET organisationLocation = :location", ConditionExpression="attribute_exists(email) AND attribute_not_exists(organisationLocation) AND entityId = :entity AND #r = :role", ExpressionAttributeNames={"#r": "role"}, ExpressionAttributeValues={":location": value, ":entity": entity_id, ":role": role})


if __name__ == "__main__":
    main()
