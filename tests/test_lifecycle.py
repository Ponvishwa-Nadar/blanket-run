import api
from conftest import (
    POINT,
    SHELTER,
    TABLE_NAMES,
    VOLUNTEER,
    event_for,
    make_claim,
    make_lot,
    make_need,
    queue_conflict,
    queue_success,
)


def test_cancel_before_pickup_atomically_restores_stock_and_demand(db):
    db.tables[TABLE_NAMES["claims"]].put(make_claim(version=4))
    db.tables[TABLE_NAMES["lots"]].put(make_lot(available=1, version=7))
    db.tables[TABLE_NAMES["needs"]].put(make_need(requested=6, committed=2, version=9))
    queue_success(db)

    result = api.handle_cancel_claim(event_for(VOLUNTEER, path_id="claim-1"))

    assert result["statusCode"] == 200
    tx = db.tx_spy.call_args.args[0]
    assert len(tx) == 3
    assert tx[0]["Update"]["ExpressionAttributeValues"][":new_st"] == {"S": "RELEASED"}
    assert tx[1]["Update"]["UpdateExpression"] == "SET available = available + :d, version = version + :one"
    assert tx[1]["Update"]["ExpressionAttributeValues"][":d"] == {"N": "2"}
    assert tx[2]["Update"]["UpdateExpression"] == "SET committed = committed - :q, version = version + :one"
    assert tx[2]["Update"]["ConditionExpression"] == "version = :old_v AND committed >= :q"
    assert tx[2]["Update"]["ExpressionAttributeValues"][":q"] == {"N": "2"}


def test_cancel_after_pickup_does_not_restore_stock(db):
    db.tables[TABLE_NAMES["claims"]].put(make_claim(status="PICKED_UP"))
    db.tables[TABLE_NAMES["lots"]].put(make_lot(available=4))
    db.tables[TABLE_NAMES["needs"]].put(make_need(committed=2))

    result = api.handle_cancel_claim(event_for(VOLUNTEER, path_id="claim-1"))

    assert result["statusCode"] == 409
    assert db.tx_spy.call_count == 0


def test_pickup_changes_only_claim_status(db):
    db.tables[TABLE_NAMES["claims"]].put(make_claim())
    db.tables[TABLE_NAMES["lots"]].put(make_lot())
    queue_success(db)

    result = api.handle_mark_picked_up(event_for(POINT, path_id="claim-1"))

    assert result["statusCode"] == 200
    tx = db.tx_spy.call_args.args[0]
    assert len(tx) == 1
    assert tx[0]["Update"]["ExpressionAttributeValues"][":picked_up"] == {"S": "PICKED_UP"}
    assert tx[0]["Update"]["ExpressionAttributeValues"][":claimed"] == {"S": "CLAIMED"}
    assert "#expires > :now" in tx[0]["Update"]["ConditionExpression"]


def test_delivery_preserves_need_commitment(db):
    db.tables[TABLE_NAMES["claims"]].put(make_claim(status="PICKED_UP"))
    db.tables[TABLE_NAMES["needs"]].put(make_need(committed=2))
    queue_success(db)

    result = api.handle_mark_delivered(event_for(SHELTER, path_id="claim-1"))

    assert result["statusCode"] == 200
    tx = db.tx_spy.call_args.args[0]
    assert len(tx) == 1
    assert tx[0]["Update"]["ExpressionAttributeValues"][":new_st"] == {"S": "DELIVERED"}
    assert tx[0]["Update"]["ExpressionAttributeValues"][":old_st"] == {"S": "PICKED_UP"}
    assert all(action["Update"]["TableName"] != TABLE_NAMES["needs"] for action in tx)


def test_reroute_reserves_new_need_without_restoring_lot(db):
    db.tables[TABLE_NAMES["claims"]].put(make_claim(status="NEEDS_REROUTE", version=3))
    db.tables[TABLE_NAMES["lots"]].put(make_lot(available=0, version=2))
    db.tables[TABLE_NAMES["needs"]].put(
        make_need(id="need-new", requested=8, committed=3, version=5)
    )
    queue_success(db)

    result = api.handle_reroute_claim(
        event_for(VOLUNTEER, {"newNeedId": "need-new"}, path_id="claim-1")
    )

    assert result["statusCode"] == 200
    tx = db.tx_spy.call_args.args[0]
    assert len(tx) == 2
    claim_update, need_update = (action["Update"] for action in tx)
    assert claim_update["UpdateExpression"].startswith("SET needId = :new_need")
    assert claim_update["ExpressionAttributeValues"][":new_need"] == {"S": "need-new"}
    assert claim_update["ExpressionAttributeValues"][":picked"] == {"S": "PICKED_UP"}
    assert need_update["UpdateExpression"] == "SET committed = committed + :q, version = version + :one"
    assert need_update["ExpressionAttributeValues"][":q"] == {"N": "2"}
    assert need_update["ConditionExpression"] == "version = :old_v AND #st = :open"
    assert all(action["Update"]["TableName"] != TABLE_NAMES["lots"] for action in tx)


def test_return_keeps_items_unavailable_until_point_confirms_receipt(db):
    claim_table = db.tables[TABLE_NAMES["claims"]]
    lot_table = db.tables[TABLE_NAMES["lots"]]
    claim_table.put(make_claim(status="NEEDS_REROUTE", version=4))
    lot_table.put(make_lot(available=0, version=2))
    queue_success(db)

    started = api.handle_start_return(event_for(VOLUNTEER, path_id="claim-1"))

    assert started["statusCode"] == 200
    start_tx = db.tx_spy.call_args.args[0]
    assert len(start_tx) == 1
    assert start_tx[0]["Update"]["ExpressionAttributeValues"][":new_st"] == {"S": "RETURNING"}
    assert all(action["Update"]["TableName"] != TABLE_NAMES["lots"] for action in start_tx)

    claim_table.put(make_claim(status="RETURNING", version=5))
    queue_success(db)
    confirmed = api.handle_confirm_return(event_for(POINT, path_id="claim-1"))

    assert confirmed["statusCode"] == 200
    confirm_tx = db.tx_spy.call_args.args[0]
    assert len(confirm_tx) == 2
    assert confirm_tx[0]["Update"]["ExpressionAttributeValues"][":new_st"] == {"S": "RETURNED"}
    assert confirm_tx[1]["Update"]["ExpressionAttributeValues"][":d"] == {"N": "2"}


def test_duplicate_cancellation_cannot_refund_twice(db):
    claim_table = db.tables[TABLE_NAMES["claims"]]
    claim_table.put(make_claim())
    db.tables[TABLE_NAMES["lots"]].put(make_lot())
    db.tables[TABLE_NAMES["needs"]].put(make_need(committed=2))
    queue_success(db)

    first = api.handle_cancel_claim(event_for(VOLUNTEER, path_id="claim-1"))
    claim_table.put(make_claim(status="RELEASED", version=2))
    second = api.handle_cancel_claim(event_for(VOLUNTEER, path_id="claim-1"))

    assert first["statusCode"] == 200
    assert second["statusCode"] == 409
    assert db.tx_spy.call_count == 1


def test_duplicate_return_confirmation_cannot_refund_twice(db):
    claim_table = db.tables[TABLE_NAMES["claims"]]
    claim_table.put(make_claim(status="RETURNING", version=2))
    db.tables[TABLE_NAMES["lots"]].put(make_lot(available=0))
    queue_success(db)

    first = api.handle_confirm_return(event_for(POINT, path_id="claim-1"))
    claim_table.put(make_claim(status="RETURNED", version=3))
    second = api.handle_confirm_return(event_for(POINT, path_id="claim-1"))

    assert first["statusCode"] == 200
    assert second["statusCode"] == 409
    assert db.tx_spy.call_count == 1


def test_cancel_transaction_conflict_does_not_report_success(db):
    db.tables[TABLE_NAMES["claims"]].put(make_claim())
    db.tables[TABLE_NAMES["lots"]].put(make_lot())
    db.tables[TABLE_NAMES["needs"]].put(make_need(committed=2))
    queue_conflict(db)

    result = api.handle_cancel_claim(event_for(VOLUNTEER, path_id="claim-1"))

    assert result["statusCode"] == 409
    assert len(db.tx_spy.call_args.args[0]) == 3
