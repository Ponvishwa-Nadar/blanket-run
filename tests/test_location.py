import json
from decimal import Decimal

import api
import pytest
from conftest import (
    POINT,
    SHELTER,
    TABLE_NAMES,
    VOLUNTEER,
    event_for,
    make_claim,
    make_lot,
    make_need,
)
from location import coordinates, haversine_km


@pytest.mark.parametrize("value", [None, {}, {"latitude": True, "longitude": 1}, {"latitude": "1", "longitude": 2}, {"latitude": float("nan"), "longitude": 1}, {"latitude": 1, "longitude": float("inf")}, {"latitude": 91, "longitude": 0}, {"latitude": 0, "longitude": -181}])
def test_invalid_coordinates(value):
    assert coordinates(value) is None


def test_decimal_and_distance():
    location = {"latitude": Decimal("18.5225"), "longitude": Decimal("73.8415")}
    assert json.loads(json.dumps(coordinates(location))) == {"latitude": 18.5225, "longitude": 73.8415}
    assert haversine_km(location, location) == 0
    assert haversine_km({"latitude": 0, "longitude": 0}, {"latitude": 0, "longitude": 1}) == pytest.approx(111.195, abs=0.01)


def add_org(db, entity, role, lat, lon):
    db.tables[TABLE_NAMES["users"]].put({"id": entity, "entityId": entity, "role": role, "organisationLocation": {"latitude": Decimal(str(lat)), "longitude": Decimal(str(lon))}})


def test_lookup_pagination_and_duplicates(db):
    table = db.tables[TABLE_NAMES["users"]]
    table.scan_hook = lambda kwargs, count: ({"Items": [{"entityId": "p", "role": "point", "organisationLocation": {"latitude": 1, "longitude": 2}}], "LastEvaluatedKey": {"email": "next"}} if count == 1 else {"Items": [{"entityId": "p", "role": "shelter"}]})
    assert api._organisation_locations() == {}
    assert table.scan_calls[1]["ExclusiveStartKey"] == {"email": "next"}
    assert "password" not in table.scan_calls[0]["ProjectionExpression"]


def test_availability_sort_privacy_and_filters(db):
    add_org(db, "point-1", "point", 18.5, 73.8)
    add_org(db, "near", "shelter", 18.51, 73.8)
    add_org(db, "far", "shelter", 18.7, 73.8)
    db.tables["lots"].put(make_lot())
    for ident, shelter in (("z", "near"), ("a", "near"), ("far", "far"), ("unknown", "missing")):
        db.tables["needs"].put(make_need(id=ident, shelterId=shelter))
    event = {**event_for(VOLUNTEER), "queryStringParameters": {"sort": "distance", "item": "jacket"}}
    rows = json.loads(api.handle_get_available(event)["body"])
    assert [row["needId"] for row in rows] == ["a", "z", "far", "unknown"]
    assert rows[-1]["straightLineKm"] is None
    assert not ({"latitude", "longitude", "address", "phone"} & rows[0].keys())
    assert len(db.tables["users"].scan_calls) == 1


def test_claim_and_dashboard_location_visibility(db):
    add_org(db, "point-1", "point", 18.5, 73.8)
    add_org(db, "shelter-1", "shelter", 18.6, 73.9)
    db.tables["lots"].put(make_lot())
    db.tables["needs"].put(make_need())
    db.tables["claims"].put(make_claim(status="PICKED_UP"))
    claim = json.loads(api.handle_get_my_claims(event_for(VOLUNTEER))["body"])[0]
    assert claim["claimVersion"] == 1
    assert claim["destinationId"] == "shelter-1"
    assert claim["pickupLocation"]["latitude"] == 18.5
    assert claim["pointAddress"] == "1 Sample Road"
    assert json.loads(api.handle_get_point(event_for(POINT))["body"])["point"]["location"]["latitude"] == 18.5
    assert json.loads(api.handle_get_shelter(event_for(SHELTER))["body"])["shelter"]["location"]["latitude"] == 18.6
    db.tables["claims"].put(make_claim(status="RELEASED"))
    claim = json.loads(api.handle_get_my_claims(event_for(VOLUNTEER))["body"])[0]
    assert claim["pickupLocation"] is None and claim["destinationLocation"] is None


def test_reroute_ranking_and_ownership(db):
    add_org(db, "point-1", "point", 18.5, 73.8)
    add_org(db, "near", "shelter", 18.51, 73.8)
    db.tables["lots"].put(make_lot())
    db.tables["claims"].put(make_claim(status="NEEDS_REROUTE"))
    db.tables["needs"].put(make_need(id="unknown", shelterId="missing"))
    db.tables["needs"].put(make_need(id="near", shelterId="near"))
    event = event_for(VOLUNTEER, path_id="claim-1")
    result = json.loads(api.handle_get_reroute_options(event)["body"])
    assert [row["needId"] for row in result] == ["near", "unknown"]
    assert api.handle_get_reroute_options(event_for({**VOLUNTEER, "entityId": "other"}, path_id="claim-1"))["statusCode"] == 403
