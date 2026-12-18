import api
import pytest
from conftest import (
    TABLE_NAMES,
    VOLUNTEER,
    event_for,
    make_lot,
    make_need,
    queue_conflict,
    queue_success,
    response_body,
)


@pytest.mark.parametrize("qty", [2, 6])
def test_claim_creates_atomic_inventory_demand_and_claim_updates(db, qty):
    db.tables[TABLE_NAMES["lots"]].put(make_lot())
    db.tables[TABLE_NAMES["needs"]].put(make_need())
    queue_success(db)

    result = api.handle_post_claim(
        event_for(VOLUNTEER, {"lotId": "lot-1", "needId": "need-1", "qty": qty})
    )

    assert result["statusCode"] == 200
    body = response_body(result)
    assert body["qty"] == qty
    assert body["status"] == "CLAIMED"
    assert body["idempotentReplay"] is False

    tx = db.tx_spy.call_args.args[0]
    assert len(tx) == 3
    lot_update = tx[0]["Update"]
    need_update = tx[1]["Update"]
    claim_put = tx[2]["Put"]

    assert lot_update["TableName"] == TABLE_NAMES["lots"]
    assert lot_update["UpdateExpression"] == "SET available = available - :q, version = version + :one"
    assert lot_update["ConditionExpression"] == "version = :old_v AND available >= :q"
    assert lot_update["ExpressionAttributeValues"] == {
        ":q": {"N": str(qty)},
        ":one": {"N": "1"},
        ":old_v": {"N": "1"},
    }
    assert need_update["TableName"] == TABLE_NAMES["needs"]
    assert need_update["UpdateExpression"] == "SET committed = committed + :q, version = version + :one"
    assert need_update["ConditionExpression"] == "version = :old_v AND #st = :open"
    assert need_update["ExpressionAttributeNames"] == {"#st": "status"}
    assert need_update["ExpressionAttributeValues"] == {
        ":q": {"N": str(qty)},
        ":one": {"N": "1"},
        ":old_v": {"N": "1"},
        ":open": {"S": "OPEN"},
    }
    assert claim_put["TableName"] == TABLE_NAMES["claims"]
    assert claim_put["ConditionExpression"] == "attribute_not_exists(id)"
    assert claim_put["Item"]["lotId"] == {"S": "lot-1"}
    assert claim_put["Item"]["needId"] == {"S": "need-1"}
    assert claim_put["Item"]["volunteerId"] == {"S": VOLUNTEER["entityId"]}
    assert claim_put["Item"]["qty"] == {"N": str(qty)}
    assert claim_put["Item"]["status"] == {"S": "CLAIMED"}
    assert "requestFingerprint" not in claim_put["Item"]


@pytest.mark.parametrize(
    ("lot_available", "need_requested", "need_committed", "qty"),
    [
        (5, 6, 0, 6),
        (6, 5, 0, 6),
        (6, 6, 5, 2),
    ],
)
def test_claim_rejects_insufficient_stock_or_remaining_demand(
    db, lot_available, need_requested, need_committed, qty
):
    db.tables[TABLE_NAMES["lots"]].put(make_lot(available=lot_available))
    db.tables[TABLE_NAMES["needs"]].put(
        make_need(requested=need_requested, committed=need_committed)
    )

    result = api.handle_post_claim(
        event_for(VOLUNTEER, {"lotId": "lot-1", "needId": "need-1", "qty": qty})
    )

    assert result["statusCode"] == 409
    assert db.tx_spy.call_count == 0


@pytest.mark.parametrize("qty", [0, -1, True, 1.5, "2", None, [], {}, 1.0])
def test_claim_rejects_invalid_quantities_without_writing(db, qty):
    db.tables[TABLE_NAMES["lots"]].put(make_lot())
    db.tables[TABLE_NAMES["needs"]].put(make_need())

    result = api.handle_post_claim(
        event_for(VOLUNTEER, {"lotId": "lot-1", "needId": "need-1", "qty": qty})
    )

    assert result["statusCode"] == 400
    assert db.tx_spy.call_count == 0


@pytest.mark.parametrize(
    ("lot_id", "need_id", "expected_status"),
    [("missing-lot", "need-1", 404), ("lot-1", "missing-need", 404)],
)
def test_claim_requires_existing_lot_and_need(db, lot_id, need_id, expected_status):
    db.tables[TABLE_NAMES["lots"]].put(make_lot())
    db.tables[TABLE_NAMES["needs"]].put(make_need())

    result = api.handle_post_claim(
        event_for(VOLUNTEER, {"lotId": lot_id, "needId": need_id, "qty": 1})
    )

    assert result["statusCode"] == expected_status
    assert db.tx_spy.call_count == 0


@pytest.mark.parametrize(
    ("lot_changes", "need_changes"),
    [
        ({"item": "blanket"}, {}),
        ({"size": "adult-L"}, {}),
    ],
)
def test_claim_rejects_incompatible_item_or_size(db, lot_changes, need_changes):
    db.tables[TABLE_NAMES["lots"]].put(make_lot(**lot_changes))
    db.tables[TABLE_NAMES["needs"]].put(make_need(**need_changes))

    result = api.handle_post_claim(
        event_for(VOLUNTEER, {"lotId": "lot-1", "needId": "need-1", "qty": 1})
    )

    assert result["statusCode"] == 400
    assert db.tx_spy.call_count == 0


def test_claim_rejects_cancelled_need_without_writing(db):
    db.tables[TABLE_NAMES["lots"]].put(make_lot())
    db.tables[TABLE_NAMES["needs"]].put(make_need(status="CANCELLED"))

    result = api.handle_post_claim(
        event_for(VOLUNTEER, {"lotId": "lot-1", "needId": "need-1", "qty": 1})
    )

    assert result["statusCode"] == 409
    assert db.tx_spy.call_count == 0


def test_claim_rejects_missing_or_incorrect_role_without_writing(db):
    db.tables[TABLE_NAMES["lots"]].put(make_lot())
    db.tables[TABLE_NAMES["needs"]].put(make_need())
    body = {"lotId": "lot-1", "needId": "need-1", "qty": 1}

    assert api.handle_post_claim(event_for({}, body))["statusCode"] == 403
    assert api.handle_post_claim(event_for({"role": "point", "entityId": "point-1"}, body))[
        "statusCode"
    ] == 403
    assert db.tx_spy.call_count == 0


def test_claim_transaction_conflict_returns_conflict_without_partial_write(db):
    db.tables[TABLE_NAMES["lots"]].put(make_lot())
    db.tables[TABLE_NAMES["needs"]].put(make_need())
    queue_conflict(db)

    result = api.handle_post_claim(
        event_for(VOLUNTEER, {"lotId": "lot-1", "needId": "need-1", "qty": 3})
    )

    assert result["statusCode"] == 409
    assert len(db.tx_spy.call_args.args[0]) == 3
