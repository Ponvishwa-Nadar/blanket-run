import json
from decimal import Decimal

import api
from conftest import (
    POINT,
    SHELTER,
    TABLE_NAMES,
    VOLUNTEER,
    apply_transaction_state,
    event_for,
    make_lot,
    make_need,
    queue_success,
    response_body,
)


def _add_org(db, entity_id: str, role: str, name: str, lat: float, lon: float) -> None:
    db.tables[TABLE_NAMES["users"]].put(
        {
            "email": f"{entity_id}@blanketrun.demo",
            "id": entity_id,
            "entityId": entity_id,
            "role": role,
            "name": name,
            "organisationLocation": {
                "latitude": Decimal(str(lat)),
                "longitude": Decimal(str(lon)),
            },
        }
    )


def test_stock_cart_merges_duplicates_and_writes_single_transaction(db):
    db.tables[TABLE_NAMES["lots"]].put(
        make_lot(id="lot-existing", item="jacket", size="adult-M", available=4, version=2)
    )
    queue_success(db)

    res = api.handle_post_stock(
        event_for(
            POINT,
            {
                "items": [
                    {"item": "jacket", "size": "adult-M", "qty": 3},
                    {"item": "jacket", "size": "adult-M", "qty": 2},
                    {"item": "blanket", "size": "one-size", "qty": 8},
                ]
            },
        )
    )

    assert res["statusCode"] == 200
    body = response_body(res)
    assert len(body["items"]) == 2
    assert db.tx_spy.call_count == 1
    tx = db.tx_spy.call_args.args[0]
    assert len(tx) == 2
    assert "Update" in tx[0]
    assert tx[0]["Update"]["ExpressionAttributeValues"][":d"] == {"N": "5"}
    assert "Put" in tx[1]
    assert tx[1]["Put"]["Item"]["available"] == {"N": "8"}


def test_stock_and_need_carts_reject_invalid_item_size_pairs(db):
    bad_stock = api.handle_post_stock(
        event_for(
            POINT,
            {"items": [{"item": "blanket", "size": "adult-M", "qty": 2}]},
        )
    )
    bad_need = api.handle_post_need(
        event_for(
            SHELTER,
            {"items": [{"item": "jacket", "size": "one-size", "qty": 2}]},
        )
    )

    assert bad_stock["statusCode"] == 400
    assert bad_need["statusCode"] == 400
    assert db.tx_spy.call_count == 0


def test_need_cart_creates_multiple_open_needs_in_one_transaction(db):
    queue_success(db)

    res = api.handle_post_need(
        event_for(
            SHELTER,
            {
                "items": [
                    {"item": "blanket", "size": "one-size", "qty": 10},
                    {"item": "jacket", "size": "child", "qty": 4},
                    {"item": "jacket", "size": "child", "qty": 2},
                ]
            },
        )
    )

    assert res["statusCode"] == 200
    body = response_body(res)
    assert body["requestGroupId"].startswith("grp-")
    assert len(body["needs"]) == 2
    by_item = {n["item"]: n["requested"] for n in body["needs"]}
    assert by_item == {"blanket": 10, "jacket": 6}
    assert db.tx_spy.call_count == 1
    assert len(db.tx_spy.call_args.args[0]) == 2


def test_minimum_trips_beats_closer_partial_point_and_breaks_ties_by_distance(db):
    _add_org(db, "sh-1", "shelter", "Asha Home", 18.5000, 73.8000)
    _add_org(db, "pt-near-partial", "point", "Near Partial", 18.5050, 73.8000)
    _add_org(db, "pt-far-full", "point", "Far Full", 18.5500, 73.8000)
    _add_org(db, "pt-closer-full", "point", "Closer Full", 18.5200, 73.8000)

    db.tables[TABLE_NAMES["needs"]].put(
        make_need(id="n-j", shelterId="sh-1", shelterName="Asha Home", item="jacket", size="child", requested=5, committed=0)
    )
    db.tables[TABLE_NAMES["needs"]].put(
        make_need(id="n-b", shelterId="sh-1", shelterName="Asha Home", item="blanket", size="one-size", requested=8, committed=0)
    )

    db.tables[TABLE_NAMES["lots"]].put(
        make_lot(id="l-near-b", pointId="pt-near-partial", pointName="Near Partial", item="blanket", size="one-size", available=8)
    )
    db.tables[TABLE_NAMES["lots"]].put(
        make_lot(id="l-far-j", pointId="pt-far-full", pointName="Far Full", item="jacket", size="child", available=5)
    )
    db.tables[TABLE_NAMES["lots"]].put(
        make_lot(id="l-far-b", pointId="pt-far-full", pointName="Far Full", item="blanket", size="one-size", available=8)
    )
    db.tables[TABLE_NAMES["lots"]].put(
        make_lot(id="l-close-j", pointId="pt-closer-full", pointName="Closer Full", item="jacket", size="child", available=5)
    )
    db.tables[TABLE_NAMES["lots"]].put(
        make_lot(id="l-close-b", pointId="pt-closer-full", pointName="Closer Full", item="blanket", size="one-size", available=8)
    )

    res = api.handle_get_available(
        {**event_for(VOLUNTEER), "queryStringParameters": {"view": "trips"}}
    )
    assert res["statusCode"] == 200
    bundles = json.loads(res["body"])
    assert len(bundles) == 1
    assert bundles[0]["pointId"] == "pt-closer-full"
    assert bundles[0]["totalTripsForShelter"] == 1
    assert bundles[0]["totalQty"] == 13
    assert len(bundles[0]["items"]) == 2
    assert not ({"address", "phone", "latitude", "longitude"} & bundles[0].keys())


def test_bundle_claim_commits_all_items_atomically_and_recomputes_available(db):
    _add_org(db, "sh-1", "shelter", "Asha Home", 18.5000, 73.8000)
    _add_org(db, "pt-1", "point", "College Hall", 18.5200, 73.8000)

    db.tables[TABLE_NAMES["needs"]].put(
        make_need(id="n-j", shelterId="sh-1", shelterName="Asha Home", item="jacket", size="child", requested=5, committed=0)
    )
    db.tables[TABLE_NAMES["needs"]].put(
        make_need(id="n-b", shelterId="sh-1", shelterName="Asha Home", item="blanket", size="one-size", requested=8, committed=0)
    )
    db.tables[TABLE_NAMES["lots"]].put(
        make_lot(id="l-j", pointId="pt-1", pointName="College Hall", item="jacket", size="child", available=5)
    )
    db.tables[TABLE_NAMES["lots"]].put(
        make_lot(id="l-b", pointId="pt-1", pointName="College Hall", item="blanket", size="one-size", available=8)
    )

    queue_success(db)
    claim_res = api.handle_post_claim(
        event_for(
            VOLUNTEER,
            {
                "items": [
                    {"lotId": "l-j", "needId": "n-j", "qty": 5},
                    {"lotId": "l-b", "needId": "n-b", "qty": 8},
                ]
            },
            headers={"Idempotency-Key": "bundle-key-1"},
        )
    )

    assert claim_res["statusCode"] == 200
    body = response_body(claim_res)
    assert body["tripId"].startswith("trip-")
    assert body["idempotentReplay"] is False
    assert len(body["claims"]) == 2
    apply_transaction_state(db, db.tx_spy.call_args.args[0])

    replay_res = api.handle_post_claim(
        event_for(
            VOLUNTEER,
            {
                "items": [
                    {"lotId": "l-b", "needId": "n-b", "qty": 8},
                    {"lotId": "l-j", "needId": "n-j", "qty": 5},
                ]
            },
            headers={"Idempotency-Key": "bundle-key-1"},
        )
    )
    assert replay_res["statusCode"] == 200
    assert response_body(replay_res)["idempotentReplay"] is True
    assert db.tx_spy.call_count == 1

    avail_after = json.loads(
        api.handle_get_available(
            {**event_for(VOLUNTEER), "queryStringParameters": {"view": "trips"}}
        )["body"]
    )
    assert avail_after == []


def test_get_point_returns_other_points_locations_and_inventories(db):
    _add_org(db, "point-1", "point", "College Hall", 18.5225, 73.8415)
    _add_org(db, "point-2", "point", "Green Park Society", 18.5074, 73.8077)
    db.tables[TABLE_NAMES["lots"]].put(
        make_lot(id="lot-1", pointId="point-1", pointName="College Hall", available=5)
    )
    db.tables[TABLE_NAMES["lots"]].put(
        make_lot(id="lot-2", pointId="point-2", pointName="Green Park Society", item="blanket", size="one-size", available=12)
    )
    db.tables[TABLE_NAMES["lots"]].put(
        make_lot(id="lot-empty", pointId="point-2", pointName="Green Park Society", item="jacket", size="child", available=0)
    )

    res = api.handle_get_point(event_for(POINT))
    assert res["statusCode"] == 200
    body = response_body(res)
    assert len(body["otherPoints"]) == 1
    other = body["otherPoints"][0]
    assert other["id"] == "point-2"
    assert other["name"] == "Green Park Society"
    assert other["location"] == {"latitude": 18.5074, "longitude": 73.8077}
    assert other["lots"] == [
        {"id": "lot-2", "item": "blanket", "size": "one-size", "available": 12}
    ]

