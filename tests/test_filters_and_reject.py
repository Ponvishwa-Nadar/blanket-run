import json
import time

import api
import pytest
from conftest import (
    OTHER_SHELTER,
    OTHER_VOLUNTEER,
    POINT,
    SHELTER,
    TABLE_NAMES,
    VOLUNTEER,
    apply_transaction_state,
    event_for,
    make_claim,
    make_lot,
    make_need,
    queue_conflict,
    queue_success,
)


def _with_query(event: dict, params: dict) -> dict:
    return {**event, "queryStringParameters": params}


def test_available_filters_by_item_size_location_and_quantity(db):
    db.tables[TABLE_NAMES["needs"]].put(
        make_need(
            id="need-kothrud-jacket",
            area="Kothrud",
            shelterName="Asha Home",
            item="jacket",
            size="adult-M",
            requested=6,
            committed=0,
        )
    )
    db.tables[TABLE_NAMES["needs"]].put(
        make_need(
            id="need-wakad-blanket",
            area="Wakad",
            shelterName="Sneha Home",
            item="blanket",
            size="one-size",
            requested=10,
            committed=0,
        )
    )
    db.tables[TABLE_NAMES["lots"]].put(
        make_lot(id="lot-jacket", pointName="College Hall", item="jacket", size="adult-M", available=4)
    )
    db.tables[TABLE_NAMES["lots"]].put(
        make_lot(id="lot-blanket", pointName="Green Park", item="blanket", size="one-size", available=12)
    )

    by_location = api.handle_get_available(
        _with_query(event_for(VOLUNTEER), {"location": "kothrud"})
    )
    assert by_location["statusCode"] == 200
    cards = json.loads(by_location["body"])
    assert len(cards) == 1
    assert cards[0]["needId"] == "need-kothrud-jacket"
    assert "address" not in cards[0] and "phone" not in cards[0]

    by_qty = api.handle_get_available(
        _with_query(event_for(VOLUNTEER), {"minQty": "5", "maxQty": "10"})
    )
    assert by_qty["statusCode"] == 200
    qty_cards = json.loads(by_qty["body"])
    assert [c["needId"] for c in qty_cards] == ["need-wakad-blanket"]

    bad_range = api.handle_get_available(
        _with_query(event_for(VOLUNTEER), {"minQty": "8", "maxQty": "3"})
    )
    assert bad_range["statusCode"] == 400


def test_my_claims_filters_by_status_item_location_and_qty(db):
    db.tables[TABLE_NAMES["lots"]].put(
        make_lot(id="lot-1", pointName="College Hall", item="jacket", size="adult-M")
    )
    db.tables[TABLE_NAMES["lots"]].put(
        make_lot(id="lot-2", pointName="Green Park", item="blanket", size="one-size")
    )
    db.tables[TABLE_NAMES["needs"]].put(
        make_need(id="need-1", shelterName="Sneha Home", area="Shivajinagar", item="jacket", size="adult-M")
    )
    db.tables[TABLE_NAMES["needs"]].put(
        make_need(id="need-2", shelterName="Asha Home", area="Kothrud", item="blanket", size="one-size")
    )
    db.tables[TABLE_NAMES["claims"]].put(
        make_claim(id="c-1", lotId="lot-1", needId="need-1", qty=2, status="PICKED_UP")
    )
    db.tables[TABLE_NAMES["claims"]].put(
        make_claim(id="c-2", lotId="lot-2", needId="need-2", qty=6, status="CLAIMED")
    )

    res = api.handle_get_my_claims(
        _with_query(event_for(VOLUNTEER), {"status": "PICKED_UP", "location": "college", "maxQty": "3"})
    )
    assert res["statusCode"] == 200
    items = json.loads(res["body"])
    assert [c["id"] for c in items] == ["c-1"]


@pytest.mark.parametrize("actor", [VOLUNTEER, SHELTER])
def test_reject_picked_up_reroutes_to_pickup_point_and_frees_need_commitment(db, actor):
    db.tables[TABLE_NAMES["claims"]].put(make_claim(status="PICKED_UP", qty=2, version=3))
    db.tables[TABLE_NAMES["lots"]].put(make_lot(available=4, version=5))
    db.tables[TABLE_NAMES["needs"]].put(make_need(requested=6, committed=2, version=7))
    queue_success(db)

    res = api.handle_reject_claim(event_for(actor, path_id="claim-1"))

    assert res["statusCode"] == 200
    assert json.loads(res["body"])["status"] == "RETURNING"
    tx = db.tx_spy.call_args.args[0]
    assert len(tx) == 2
    assert tx[0]["Update"]["ExpressionAttributeValues"][":new_st"] == {"S": "RETURNING"}
    assert tx[1]["Update"]["TableName"] == TABLE_NAMES["needs"]
    assert tx[1]["Update"]["ExpressionAttributeValues"][":q"] == {"N": "2"}
    assert all(action["Update"]["TableName"] != TABLE_NAMES["lots"] for action in tx)


@pytest.mark.parametrize("actor", [VOLUNTEER, SHELTER])
def test_reject_claimed_releases_directly_to_pickup_lot_and_need(db, actor):
    db.tables[TABLE_NAMES["claims"]].put(make_claim(status="CLAIMED", qty=2, version=2))
    db.tables[TABLE_NAMES["lots"]].put(make_lot(available=4, version=3))
    db.tables[TABLE_NAMES["needs"]].put(make_need(requested=6, committed=2, version=4))
    queue_success(db)

    res = api.handle_reject_claim(event_for(actor, path_id="claim-1"))

    assert res["statusCode"] == 200
    assert json.loads(res["body"])["status"] == "RELEASED"
    tx = db.tx_spy.call_args.args[0]
    assert len(tx) == 3
    assert tx[0]["Update"]["ExpressionAttributeValues"][":new_st"] == {"S": "RELEASED"}
    assert tx[1]["Update"]["TableName"] == TABLE_NAMES["lots"]
    assert tx[1]["Update"]["ExpressionAttributeValues"][":d"] == {"N": "2"}
    assert tx[2]["Update"]["TableName"] == TABLE_NAMES["needs"]
    assert tx[2]["Update"]["ExpressionAttributeValues"][":q"] == {"N": "2"}


def test_volunteer_reject_needs_reroute_transitions_to_returning_only(db):
    db.tables[TABLE_NAMES["claims"]].put(make_claim(status="NEEDS_REROUTE", qty=2, version=4))
    db.tables[TABLE_NAMES["lots"]].put(make_lot(available=0))
    db.tables[TABLE_NAMES["needs"]].put(make_need(status="CANCELLED", committed=0))
    queue_success(db)

    res = api.handle_reject_claim(event_for(VOLUNTEER, path_id="claim-1"))

    assert res["statusCode"] == 200
    assert json.loads(res["body"])["status"] == "RETURNING"
    tx = db.tx_spy.call_args.args[0]
    assert len(tx) == 1


def test_reject_authorization_and_invalid_states(db):
    db.tables[TABLE_NAMES["claims"]].put(make_claim(status="PICKED_UP"))
    db.tables[TABLE_NAMES["lots"]].put(make_lot())
    db.tables[TABLE_NAMES["needs"]].put(make_need(committed=2))

    assert api.handle_reject_claim(event_for(POINT, path_id="claim-1"))["statusCode"] == 403
    assert api.handle_reject_claim(event_for(OTHER_VOLUNTEER, path_id="claim-1"))["statusCode"] == 403
    assert api.handle_reject_claim(event_for(OTHER_SHELTER, path_id="claim-1"))["statusCode"] == 403

    db.tables[TABLE_NAMES["claims"]].put(make_claim(status="DELIVERED"))
    assert api.handle_reject_claim(event_for(SHELTER, path_id="claim-1"))["statusCode"] == 409
    assert api.handle_reject_claim(event_for(VOLUNTEER, path_id="claim-1"))["statusCode"] == 409


def test_reject_expired_claimed_reservation_returns_409_and_conflict(db):
    now = int(time.time())
    db.transaction_hooks.append(lambda items: apply_transaction_state(db, items))
    db.tables[TABLE_NAMES["claims"]].put(
        make_claim(status="CLAIMED", expiresAt=now - 60, version=1)
    )
    db.tables[TABLE_NAMES["lots"]].put(make_lot(available=4))
    db.tables[TABLE_NAMES["needs"]].put(make_need(committed=2))
    queue_success(db)

    expired_res = api.handle_reject_claim(event_for(SHELTER, path_id="claim-1"))
    assert expired_res["statusCode"] == 409
    assert db.tables[TABLE_NAMES["claims"]].rows["claim-1"]["status"] == "EXPIRED"

    db.tables[TABLE_NAMES["claims"]].put(
        make_claim(status="PICKED_UP", expiresAt=now + 600, version=2)
    )
    queue_conflict(db)
    conflict_res = api.handle_reject_claim(event_for(VOLUNTEER, path_id="claim-1"))
    assert conflict_res["statusCode"] == 409


def test_shelter_view_includes_claimed_and_returning_for_rejection_visibility(db):
    db.tables[TABLE_NAMES["needs"]].put(make_need(id="need-1", committed=4))
    db.tables[TABLE_NAMES["lots"]].put(make_lot(id="lot-1"))
    db.tables[TABLE_NAMES["claims"]].put(make_claim(id="c-claimed", status="CLAIMED", qty=2))
    db.tables[TABLE_NAMES["claims"]].put(make_claim(id="c-picked", status="PICKED_UP", qty=2))
    db.tables[TABLE_NAMES["claims"]].put(make_claim(id="c-returning", status="RETURNING", qty=1))

    res = api.handle_get_shelter(event_for(SHELTER))
    assert res["statusCode"] == 200
    statuses = {d["id"]: d["status"] for d in json.loads(res["body"])["deliveries"]}
    assert statuses == {
        "c-claimed": "CLAIMED",
        "c-picked": "PICKED_UP",
        "c-returning": "RETURNING",
    }
