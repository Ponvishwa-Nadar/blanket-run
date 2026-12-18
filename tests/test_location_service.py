from unittest.mock import Mock

import api
import pytest
from botocore.exceptions import ClientError, EndpointConnectionError
from conftest import VOLUNTEER, event_for, make_claim, make_lot, make_need
from location_service import (
    GeocodeAmbiguous,
    LocationUnavailable,
    calculate_road_route,
    geocode_address,
)


def leg(points, distance=1000, duration=120):
    return {"Geometry": {"LineString": points}, "VehicleLegDetails": {"Summary": {"Overview": {"Distance": distance, "Duration": duration}}}}


def test_geocode_storage_and_order():
    client = Mock()
    client.geocode.return_value = {"ResultItems": [{"Position": [73.8, 18.5], "Address": {"Label": "Pune, India", "Country": {"Code3": "IND"}}}]}
    result = geocode_address("Pune", store=True, client=client)
    assert result["longitude"] == 73.8 and result["latitude"] == 18.5
    assert result["requiresReview"] is True
    assert client.geocode.call_args.kwargs["IntendedUse"] == "Storage"
    assert client.geocode.call_args.kwargs["BiasPosition"] == [73.8567, 18.5204]


@pytest.mark.parametrize("items", [[], [{}, {}], [{"Position": [73.8, 18.5]}]])
def test_geocode_ambiguous(items):
    client = Mock()
    client.geocode.return_value = {"ResultItems": items}
    with pytest.raises(GeocodeAmbiguous):
        geocode_address("Pune", client=client)


def test_multileg_route_and_request():
    client = Mock()
    client.calculate_routes.return_value = {"Routes": [{"Legs": [leg([[73.8, 18.5], [73.9, 18.6]]), leg([[73.9, 18.6], [74.0, 18.7]], 2000, 180)]}]}
    result = calculate_road_route({"latitude": 18.5, "longitude": 73.8}, {"latitude": 18.7, "longitude": 74}, client=client)
    assert result["distanceMeters"] == 3000 and result["durationSeconds"] == 300
    assert len(result["geometry"]["coordinates"]) == 3
    assert client.calculate_routes.call_args.kwargs == {"Origin": [73.8, 18.5], "Destination": [74.0, 18.7], "TravelMode": "Car", "LegGeometryFormat": "Simple"}


@pytest.mark.parametrize("result", [{}, {"Routes": []}, {"Routes": [{"Legs": []}]}, {"Routes": [{"Legs": [leg([[73.8, 18.5]])]}]}])
def test_bad_route(result):
    client = Mock()
    client.calculate_routes.return_value = result
    with pytest.raises(LocationUnavailable):
        calculate_road_route({"latitude": 0, "longitude": 0}, {"latitude": 1, "longitude": 1}, client=client)


def test_service_failure():
    client = Mock()
    client.calculate_routes.side_effect = EndpointConnectionError(endpoint_url="https://example.invalid")
    with pytest.raises(LocationUnavailable):
        calculate_road_route({"latitude": 0, "longitude": 0}, {"latitude": 1, "longitude": 1}, client=client)


def test_throttled_geocode_and_route():
    error = ClientError({"Error": {"Code": "ThrottlingException", "Message": "rate"}}, "Geocode")
    client = Mock()
    client.geocode.side_effect = error
    client.calculate_routes.side_effect = error
    with pytest.raises(LocationUnavailable):
        geocode_address("Pune", client=client)
    with pytest.raises(LocationUnavailable):
        calculate_road_route({"latitude": 0, "longitude": 0}, {"latitude": 1, "longitude": 1}, client=client)


def setup_claim(db):
    db.tables["lots"].put(make_lot())
    db.tables["needs"].put(make_need())
    db.tables["claims"].put(make_claim())
    db.tables["users"].put({"id": "p", "role": "point", "entityId": "point-1", "organisationLocation": {"latitude": 18.5, "longitude": 73.8}})
    db.tables["users"].put({"id": "s", "role": "shelter", "entityId": "shelter-1", "organisationLocation": {"latitude": 18.6, "longitude": 73.9}})


def test_route_endpoint_ownership_state_and_stale(db, monkeypatch):
    setup_claim(db)
    event = event_for(VOLUNTEER, path_id="claim-1")
    assert api.handle_get_claim_route(event_for({**VOLUNTEER, "entityId": "other"}, path_id="claim-1"))["statusCode"] == 403
    monkeypatch.setattr(api, "calculate_road_route", lambda *_: {"distanceMeters": 10, "durationSeconds": 5, "geometry": {"type": "LineString", "coordinates": [[73.8, 18.5], [73.9, 18.6]]}})
    assert api.handle_get_claim_route(event)["statusCode"] == 200
    def stale(*_):
        db.tables["claims"].put(make_claim(version=2))
        return {}
    monkeypatch.setattr(api, "calculate_road_route", stale)
    assert api.handle_get_claim_route(event)["statusCode"] == 409
    db.tables["claims"].put(make_claim(status="RETURNING"))
    assert api.handle_get_claim_route(event)["statusCode"] == 409


def test_route_missing_locations(db, monkeypatch):
    setup_claim(db)
    db.tables["users"].rows.clear()
    route = Mock()
    monkeypatch.setattr(api, "calculate_road_route", route)
    assert api.handle_get_claim_route(event_for(VOLUNTEER, path_id="claim-1"))["statusCode"] == 409
    route.assert_not_called()


def test_route_current_recipient_and_service_failure(db, monkeypatch):
    setup_claim(db)
    db.tables["claims"].put(make_claim(needId="new-need", status="PICKED_UP", version=2))
    db.tables["needs"].put(make_need(id="new-need", shelterId="new-shelter"))
    db.tables["users"].put({"id": "new", "role": "shelter", "entityId": "new-shelter", "organisationLocation": {"latitude": 18.7, "longitude": 74.0}})
    route = Mock(return_value={"distanceMeters": 1, "durationSeconds": 1, "geometry": {"type": "LineString", "coordinates": [[73.8, 18.5], [74, 18.7]]}})
    monkeypatch.setattr(api, "calculate_road_route", route)
    event = event_for(VOLUNTEER, path_id="claim-1")
    result = api.handle_get_claim_route(event)
    assert '"destinationId": "new-shelter"' in result["body"]
    assert route.call_args.args[1] == {"latitude": 18.7, "longitude": 74.0}
    route.side_effect = LocationUnavailable("secret detail")
    result = api.handle_get_claim_route(event)
    assert result["statusCode"] == 503 and "secret detail" not in result["body"]
