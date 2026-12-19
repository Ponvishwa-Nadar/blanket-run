import json
from copy import deepcopy

import api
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
    queue_success,
)
from test_delivery_eta import org, retry_claim, valid_estimate


def setup_cart(db):
    db.tables["users"].put(org("point@example.test", "point-1", "point", "18.5"))
    db.tables["users"].put(org("shelter@example.test", "shelter-1", "shelter", "18.6"))
    for suffix, item, size in (("b", "blanket", "one-size"), ("c", "jacket", "child"), ("m", "jacket", "adult-M")):
        db.tables["needs"].put(make_need(id=f"need-{suffix}", item=item, size=size,
                                         requested=10, committed=2, requestGroupId="cart-1"))
        db.tables["lots"].put(make_lot(id=f"lot-{suffix}", item=item, size=size))
        db.tables["claims"].put(make_claim(id=f"claim-{suffix}", lotId=f"lot-{suffix}",
                                            needId=f"need-{suffix}", tripId="trip-1"))


def test_cart_partial_fulfilment_and_claim_specific_delivery_visibility(db):
    setup_cart(db)
    body = json.loads(api.handle_get_shelter(event_for(SHELTER))["body"])
    assert {(n["item"], n["size"], n["stillNeeded"]) for n in body["needs"]} == {
        ("blanket", "one-size", 8), ("jacket", "child", 8), ("jacket", "adult-M", 8)
    }
    assert all(n["requestGroupId"] == "cart-1" for n in body["needs"])
    assert len(body["deliveries"]) == 3
    assert all(c["tripId"] == "trip-1" and c["deliveryEstimate"] is None for c in body["deliveries"])
    assert json.loads(api.handle_get_shelter(event_for(OTHER_SHELTER))["body"])["deliveries"] == []


def test_bundle_claim_pickups_use_eta_per_confirmed_claim(db, monkeypatch):
    setup_cart(db)
    calls = []
    monkeypatch.setattr(api, "_calculate_delivery_estimate", lambda claim, lot, now: calls.append((claim["id"], lot["id"], now)))
    queue_success(db)
    assert api.handle_mark_picked_up(event_for(POINT, path_id="claim-b"))["statusCode"] == 200
    assert [(claim, lot) for claim, lot, _ in calls] == [("claim-b", "lot-b")]
    update = db.tx_spy.call_args.args[0][0]["Update"]
    assert "pickedUpAt = :now" in update["UpdateExpression"]
    assert db.tables["claims"].rows["claim-c"]["status"] == "CLAIMED"


def test_bundle_pickup_routing_failure_does_not_fail_pickup(db, monkeypatch):
    setup_cart(db)
    monkeypatch.setattr(api, "_calculate_delivery_estimate", lambda *_: (_ for _ in ()).throw(api.LocationUnavailable()))
    queue_success(db)
    assert api.handle_mark_picked_up(event_for(POINT, path_id="claim-b"))["statusCode"] == 200
    assert db.tx_spy.call_count == 1


def test_cart_delivery_retry_and_unrelated_shelter_authorization(db, monkeypatch):
    setup_cart(db)
    claim = retry_claim(id="claim-b", lotId="lot-b", needId="need-b", tripId="trip-1", pickupNeedId="need-b")
    db.tables["claims"].put(claim)
    assert api.handle_retry_delivery_eta(event_for(OTHER_SHELTER, path_id="claim-b"))["statusCode"] == 403
    monkeypatch.setattr(api, "_calculate_delivery_estimate", lambda *_: True)
    queue_success(db)
    assert api.handle_retry_delivery_eta(event_for(SHELTER, path_id="claim-b"))["statusCode"] == 200


def test_two_trips_have_independent_estimates(db):
    setup_cart(db)
    for suffix, arrival in (("b", 1600), ("c", 2200)):
        estimate = {**valid_estimate(), "needId": f"need-{suffix}", "estimatedArrivalAt": arrival}
        db.tables["claims"].put(retry_claim(id=f"claim-{suffix}", lotId=f"lot-{suffix}",
            needId=f"need-{suffix}", pickupNeedId=f"need-{suffix}", version=3,
            tripId=f"trip-{suffix}", deliveryEstimate=estimate))
    deliveries = json.loads(api.handle_get_shelter(event_for(SHELTER))["body"])["deliveries"]
    assert {d["id"]: d["deliveryEstimate"]["estimatedArrivalAt"] for d in deliveries if d["deliveryEstimate"]} == {
        "claim-b": 1600, "claim-c": 2200
    }


def test_cart_delivery_confirmation_targets_only_one_claim(db):
    setup_cart(db)
    db.tables["claims"].put(make_claim(id="claim-b", lotId="lot-b", needId="need-b", status="PICKED_UP", tripId="trip-1"))
    queue_success(db)
    assert api.handle_mark_delivered(event_for(SHELTER, path_id="claim-b"))["statusCode"] == 200
    operations = db.tx_spy.call_args.args[0]
    assert len(operations) == 1
    assert operations[0]["Update"]["Key"]["id"] == {"S": "claim-b"}
    assert db.tables["claims"].rows["claim-c"]["status"] == "CLAIMED"


def test_cart_released_claim_does_not_change_other_claim(db):
    setup_cart(db)
    queue_success(db)
    assert api.handle_cancel_claim(event_for(POINT, path_id="claim-b"))["statusCode"] == 200
    actions = db.tx_spy.call_args.args[0]
    assert {action["Update"]["Key"]["id"]["S"] for action in actions} == {"claim-b", "lot-b", "need-b"}
    assert db.tables["claims"].rows["claim-c"]["status"] == "CLAIMED"


def test_expired_bundle_line_releases_only_its_stock_and_cart_demand(db, monkeypatch):
    setup_cart(db)
    now = 1_800_000_000
    monkeypatch.setattr(api.time, "time", lambda: now)
    db.tables["claims"].rows["claim-b"]["expiresAt"] = now
    db.tables["lots"].rows["lot-b"]["available"] = 3
    db.transaction_hooks.append(lambda items: apply_transaction_state(db, items))
    queue_success(db)

    claims, expired_needs, error = api._expire_claims(now=now)

    assert error is None
    assert expired_needs == {"need-b": (1, 2)}
    assert next(c for c in claims if c["id"] == "claim-b")["status"] == "EXPIRED"
    assert db.tables["lots"].rows["lot-b"]["available"] == 5
    assert db.tables["needs"].rows["need-b"]["committed"] == 0
    assert db.tables["claims"].rows["claim-c"]["status"] == "CLAIMED"
    assert db.tables["needs"].rows["need-c"]["committed"] == 2
    body = json.loads(api.handle_get_shelter(event_for(SHELTER))["body"])
    remaining = {need["id"]: need["stillNeeded"] for need in body["needs"]}
    assert remaining == {"need-b": 10, "need-c": 8, "need-m": 8}
    assert {c["id"] for c in body["deliveries"]} == {"claim-c", "claim-m"}


def test_rerouting_one_bundle_claim_preserves_other_claim_and_eta(db):
    setup_cart(db)
    for suffix in ("b", "c"):
        estimate = {**valid_estimate(), "needId": f"need-{suffix}"}
        db.tables["claims"].put(retry_claim(
            id=f"claim-{suffix}", lotId=f"lot-{suffix}", needId=f"need-{suffix}",
            pickupNeedId=f"need-{suffix}", tripId="trip-1", version=3,
            deliveryEstimate=estimate, status="NEEDS_REROUTE" if suffix == "b" else "PICKED_UP",
        ))
    db.tables["needs"].put(make_need(id="need-new", shelterId="new-shelter", requested=8,
                                      committed=0, item="blanket", size="one-size"))
    other_before = deepcopy(db.tables["claims"].rows["claim-c"])
    queue_success(db)
    result = api.handle_reroute_claim(event_for(VOLUNTEER, {"newNeedId": "need-new"}, path_id="claim-b"))
    assert result["statusCode"] == 200
    actions = db.tx_spy.call_args.args[0]
    assert {a["Update"]["Key"]["id"]["S"] for a in actions} == {"claim-b", "need-new"}
    assert "REMOVE pickupNeedId, pickupPointId, pickupShelterId, deliveryEstimate" in actions[0]["Update"]["UpdateExpression"]
    assert db.tables["claims"].rows["claim-c"] == other_before
    visible = json.loads(api.handle_get_shelter(event_for(SHELTER))["body"])["deliveries"]
    assert next(c for c in visible if c["id"] == "claim-c")["deliveryEstimate"]["estimatedArrivalAt"] == 1600
    assert not any(c["id"] == "claim-b" for c in visible)
