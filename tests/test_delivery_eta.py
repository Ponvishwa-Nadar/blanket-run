import json
from decimal import Decimal

import api
import pytest
from botocore.exceptions import ReadTimeoutError
from conftest import (
    OTHER_SHELTER,
    POINT,
    SHELTER,
    VOLUNTEER,
    apply_transaction_state,
    event_for,
    make_claim,
    make_lot,
    make_need,
    queue_conflict,
    queue_success,
)


def org(email, entity, role, lat):
    return {"id": email, "email": email, "entityId": entity, "role": role,
            "organisationLocation": {"latitude": Decimal(lat), "longitude": Decimal("73.8")}}


def setup_route(db):
    db.tables["needs"].put(make_need())
    db.tables["users"].put(org("point@example.test", "point-1", "point", "18.5"))
    db.tables["users"].put(org("shelter@example.test", "shelter-1", "shelter", "18.6"))


def test_pickup_records_timestamp_in_conditional_transaction(db):
    tx = api._claim_pickup_tx(make_claim(), 100)["Update"]
    assert "pickedUpAt = :now" in tx["UpdateExpression"]
    assert tx["ExpressionAttributeValues"][":now"] == {"N": "100"}
    assert "#expires > :now" in tx["ConditionExpression"]


def test_estimate_route_and_atomic_conditions(db, monkeypatch):
    setup_route(db)
    monkeypatch.setattr(api, "calculate_road_route", lambda *_: {"distanceMeters": 4000, "durationSeconds": 600})
    queue_success(db)
    api._calculate_delivery_estimate(make_claim(), make_lot(), 1000)
    items = db.tx_spy.call_args.args[0]
    assert len(items) == 5
    update = items[-1]["Update"]
    estimate = update["ExpressionAttributeValues"][":estimate"]["M"]
    assert estimate["estimatedArrivalAt"] == {"N": "1600"}
    assert estimate["distanceMeters"] == {"N": "4000"}
    assert "version = :version" in update["ConditionExpression"]
    assert all("organisationLocation = :location" in x["ConditionCheck"]["ConditionExpression"] for x in items[:2])


def test_missing_coordinates_skips_route(db, monkeypatch):
    db.tables["needs"].put(make_need())
    monkeypatch.setattr(api, "calculate_road_route", lambda *_: (_ for _ in ()).throw(AssertionError()))
    api._calculate_delivery_estimate(make_claim(), make_lot(), 1000)
    assert not db.tx_spy.called


def test_pickup_survives_route_failure(db, monkeypatch):
    db.tables["claims"].put(make_claim())
    db.tables["lots"].put(make_lot())
    db.tables["needs"].put(make_need())
    monkeypatch.setattr(api, "_calculate_delivery_estimate", lambda *_: (_ for _ in ()).throw(api.LocationUnavailable()))
    queue_success(db)
    assert api.handle_mark_picked_up(event_for(POINT, path_id="claim-1"))["statusCode"] == 200


def valid_estimate():
    return {"source": "pickup-based-estimate", "needId": "need-1", "pointId": "point-1",
            "destinationId": "shelter-1", "pickupClaimVersion": 2,
            "originLocation": {"latitude": Decimal("18.5"), "longitude": Decimal("73.8")},
            "destinationLocation": {"latitude": Decimal("18.6"), "longitude": Decimal("73.8")},
            "distanceMeters": 4000, "durationSeconds": 600, "estimatedArrivalAt": 1600, "calculatedAt": 1001}


def test_dashboard_authorization_and_no_recalculation(db, monkeypatch):
    setup_retry(db, retry_claim(version=3, deliveryEstimate=valid_estimate()))
    monkeypatch.setattr(api, "calculate_road_route", lambda *_: pytest.fail("unexpected route"))
    own = json.loads(api.handle_get_shelter(event_for(SHELTER))["body"])["deliveries"]
    other = json.loads(api.handle_get_shelter(event_for(OTHER_SHELTER))["body"])["deliveries"]
    assert own[0]["deliveryEstimate"]["estimatedArrivalAt"] == 1600
    assert other == []
    assert api.handle_retry_delivery_eta(event_for(SHELTER, path_id="claim-1"))["statusCode"] == 200
    assert not db.tx_spy.called


@pytest.mark.parametrize("changes", [
    {"version": 4}, {"status": "RETURNING"}, {"status": "DELIVERED"},
    {"needId": "different-need"},
])
def test_old_estimate_never_shown_after_claim_changes(changes):
    claim = retry_claim(version=3, deliveryEstimate=valid_estimate(), **changes) if "version" not in changes else retry_claim(deliveryEstimate=valid_estimate(), **changes)
    locations = {"point-1": {"latitude": 18.5, "longitude": 73.8},
                 "shelter-1": {"latitude": 18.6, "longitude": 73.8}}
    assert api._valid_delivery_estimate(claim, make_lot(), "shelter-1", locations) is None


def test_changed_location_invalidates_estimate():
    claim = retry_claim(version=3, deliveryEstimate=valid_estimate())
    locations = {"point-1": {"latitude": 18.7, "longitude": 73.8},
                 "shelter-1": {"latitude": 18.6, "longitude": 73.8}}
    assert api._valid_delivery_estimate(claim, make_lot(), "shelter-1", locations) is None


def test_legacy_shelter_delivery_is_nullable_without_routing(db, monkeypatch):
    db.tables["claims"].put(make_claim(status="PICKED_UP"))
    db.tables["needs"].put(make_need())
    db.tables["lots"].put(make_lot())
    monkeypatch.setattr(api, "calculate_road_route", lambda *_: (_ for _ in ()).throw(AssertionError()))
    body = json.loads(api.handle_get_shelter(event_for(SHELTER))["body"])
    assert body["deliveries"][0]["deliveryEstimate"] is None


def retry_claim(**changes):
    return make_claim(**{"status": "PICKED_UP", "pickedUpAt": 1000, "pickupNeedId": "need-1",
                         "pickupPointId": "point-1", "pickupShelterId": "shelter-1", **changes})


def setup_retry(db, claim=None):
    setup_route(db)
    db.tables["claims"].put(claim or retry_claim())
    db.tables["lots"].put(make_lot())


@pytest.mark.parametrize("actor", [OTHER_SHELTER, POINT, VOLUNTEER])
def test_retry_rejects_unauthorized_before_routing(db, monkeypatch, actor):
    setup_retry(db)
    monkeypatch.setattr(api, "calculate_road_route", lambda *_: pytest.fail("unexpected route"))
    assert api.handle_retry_delivery_eta(event_for(actor, path_id="claim-1"))["statusCode"] == 403
    assert not db.tx_spy.called


@pytest.mark.parametrize("status", ["EXPIRED", "CANCELLED", "DELIVERED", "RETURNING", "NEEDS_REROUTE"])
def test_retry_rejects_non_delivery_states(db, monkeypatch, status):
    setup_retry(db, make_claim(status=status, pickedUpAt=1000, pickupNeedId="need-1", pickupPointId="point-1"))
    monkeypatch.setattr(api, "calculate_road_route", lambda *_: pytest.fail("unexpected route"))
    assert api.handle_retry_delivery_eta(event_for(SHELTER, path_id="claim-1"))["statusCode"] == 409


@pytest.mark.parametrize("changes", [
    {"pickedUpAt": None}, {"pickupNeedId": "old-need"}, {"pickupPointId": "old-point"},
    {"pickupShelterId": "old-shelter"},
])
def test_retry_rejects_missing_or_stale_pickup_origin(db, changes):
    setup_retry(db, retry_claim(**changes))
    assert api.handle_retry_delivery_eta(event_for(SHELTER, path_id="claim-1"))["statusCode"] == 409


def test_retry_recovers_with_original_pickup_and_conditioned_reservation(db, monkeypatch):
    setup_retry(db)
    monkeypatch.setattr(api, "calculate_road_route", lambda *_: {"distanceMeters": 4000, "durationSeconds": 600})
    queue_success(db)
    queue_success(db)
    result = api.handle_retry_delivery_eta(event_for(SHELTER, path_id="claim-1"))
    assert result["statusCode"] == 200
    lock = db.tx_spy.call_args_list[0].args[0][-1]["Update"]
    assert "etaRetryAt <= :cutoff" in lock["ConditionExpression"]
    update = db.tx_spy.call_args_list[1].args[0][-1]["Update"]
    assert update["ExpressionAttributeValues"][":pickup"] == {"N": "1000"}
    assert update["ExpressionAttributeValues"][":estimate"]["M"]["estimatedArrivalAt"] == {"N": "1600"}


def test_retry_race_does_not_call_route(db, monkeypatch):
    setup_retry(db)
    monkeypatch.setattr(api, "transact_write", lambda _: (_ for _ in ()).throw(api.TransactionConflictError()))
    monkeypatch.setattr(api, "calculate_road_route", lambda *_: pytest.fail("unexpected route"))
    assert api.handle_retry_delivery_eta(event_for(SHELTER, path_id="claim-1"))["statusCode"] == 409


def test_retry_routing_failure_is_sanitized(db, monkeypatch):
    setup_retry(db)
    queue_success(db)
    monkeypatch.setattr(api, "calculate_road_route", lambda *_: (_ for _ in ()).throw(api.LocationUnavailable("secret")))
    result = api.handle_retry_delivery_eta(event_for(SHELTER, path_id="claim-1"))
    assert result["statusCode"] == 503
    assert "secret" not in result["body"]


def test_retry_throttled_before_route(db, monkeypatch):
    setup_retry(db, retry_claim(etaRetryAt=1000))
    monkeypatch.setattr(api.time, "time", lambda: 1020)
    monkeypatch.setattr(api, "calculate_road_route", lambda *_: pytest.fail("unexpected route"))
    assert api.handle_retry_delivery_eta(event_for(SHELTER, path_id="claim-1"))["statusCode"] == 429


def test_reroute_clears_pickup_provenance(db):
    setup_retry(db, retry_claim(status="NEEDS_REROUTE"))
    db.tables["needs"].put(make_need(id="new-need", shelterId="other"))
    queue_success(db)
    result = api.handle_reroute_claim(event_for(VOLUNTEER, body={"newNeedId": "new-need"}, path_id="claim-1"))
    assert result["statusCode"] == 200
    assert "REMOVE pickupNeedId, pickupPointId, pickupShelterId, deliveryEstimate" in db.tx_spy.call_args.args[0][0]["Update"]["UpdateExpression"]


def test_pickup_survives_actual_route_timeout(db, monkeypatch):
    setup_retry(db, make_claim())
    db.transaction_hooks.append(lambda items: apply_transaction_state(db, items))
    queue_success(db)
    client = type("Client", (), {"calculate_routes": lambda *a, **k: (_ for _ in ()).throw(
        ReadTimeoutError(endpoint_url="https://example.invalid", error="timeout"))})()
    from location_service import calculate_road_route
    monkeypatch.setattr(api, "calculate_road_route", lambda a, b: calculate_road_route(a, b, client=client))
    result = api.handle_mark_picked_up(event_for(POINT, path_id="claim-1"))
    assert result["statusCode"] == 200
    assert db.tables["claims"].rows["claim-1"]["status"] == "PICKED_UP"
    assert "deliveryEstimate" not in db.tables["claims"].rows["claim-1"]
    assert db.tx_spy.call_count == 1


@pytest.mark.parametrize("change", ["state", "version", "recipient", "location", "persistence"])
def test_pickup_remains_committed_when_estimate_transaction_conflicts(db, monkeypatch, change):
    setup_retry(db, make_claim())
    db.transaction_hooks.append(lambda items: apply_transaction_state(db, items))
    queue_success(db)
    queue_conflict(db)

    def route(*_):
        if change == "state":
            db.tables["claims"].rows["claim-1"]["status"] = "RETURNING"
        elif change == "version":
            db.tables["claims"].rows["claim-1"]["version"] += 1
        elif change == "recipient":
            db.tables["needs"].rows["need-1"]["shelterId"] = "different-shelter"
        elif change == "location":
            db.tables["users"].rows["shelter@example.test"]["organisationLocation"]["latitude"] = Decimal(19)
        return {"distanceMeters": 4000, "durationSeconds": 600}

    monkeypatch.setattr(api, "calculate_road_route", route)
    result = api.handle_mark_picked_up(event_for(POINT, path_id="claim-1"))
    assert result["statusCode"] == 200
    assert db.tx_spy.call_count == 2
    assert "deliveryEstimate" not in db.tables["claims"].rows["claim-1"]
    checks = db.tx_spy.call_args_list[1].args[0]
    assert "version = :version" in checks[-1]["Update"]["ConditionExpression"]
    assert "shelterId = :destination" in checks[2]["ConditionCheck"]["ConditionExpression"]
    assert "organisationLocation = :location" in checks[1]["ConditionCheck"]["ConditionExpression"]


def test_retry_reservation_conflict_does_not_replace_existing_estimate(db, monkeypatch):
    setup_retry(db)
    queue_conflict(db)
    monkeypatch.setattr(api, "calculate_road_route", lambda *_: pytest.fail("duplicate route"))
    result = api.handle_retry_delivery_eta(event_for(SHELTER, path_id="claim-1"))
    assert result["statusCode"] == 409
    assert db.tx_spy.call_count == 1
