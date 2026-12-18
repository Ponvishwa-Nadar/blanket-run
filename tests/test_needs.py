import api
import pytest
from conftest import (
    SHELTER,
    TABLE_NAMES,
    event_for,
    make_claim,
    make_lot,
    make_need,
    queue_conflict,
    queue_success,
)


def test_need_reduction_releases_newest_whole_claims_first(db):
    db.tables[TABLE_NAMES["needs"]].put(
        make_need(requested=10, committed=6)
    )
    db.tables[TABLE_NAMES["claims"]].put(
        make_claim(id="claim-old", qty=2, createdAt="2026-01-01T00:00:00+00:00")
    )
    db.tables[TABLE_NAMES["claims"]].put(
        make_claim(
            id="claim-middle",
            qty=2,
            status="PICKED_UP",
            createdAt="2026-01-02T00:00:00+00:00",
        )
    )
    db.tables[TABLE_NAMES["claims"]].put(
        make_claim(
            id="claim-new",
            qty=2,
            createdAt="2026-01-03T00:00:00+00:00",
        )
    )
    db.tables[TABLE_NAMES["lots"]].put(make_lot())
    queue_success(db)

    result = api.handle_change_need_qty(
        event_for(SHELTER, {"qty": 2}, path_id="need-1")
    )

    assert result["statusCode"] == 200
    tx = db.tx_spy.call_args.args[0]
    claim_updates = {
        action["Update"]["Key"]["id"]["S"]: action["Update"]["ExpressionAttributeValues"][
            ":new_st"
        ]["S"]
        for action in tx
        if action["Update"]["TableName"] == TABLE_NAMES["claims"]
    }
    assert claim_updates == {
        "claim-new": "RELEASED",
        "claim-middle": "NEEDS_REROUTE",
    }
    need_update = next(
        action["Update"]
        for action in tx
        if action["Update"]["TableName"] == TABLE_NAMES["needs"]
    )
    assert need_update["ExpressionAttributeValues"][":drop"] == {"N": "4"}


def test_need_cancellation_aggregates_multiple_refunds_to_one_lot_update(db):
    db.tables[TABLE_NAMES["needs"]].put(
        make_need(requested=10, committed=10)
    )
    db.tables[TABLE_NAMES["claims"]].put(
        make_claim(id="claimed-a", qty=2, createdAt="2026-01-01T00:00:00+00:00")
    )
    db.tables[TABLE_NAMES["claims"]].put(
        make_claim(id="claimed-b", qty=3, createdAt="2026-01-02T00:00:00+00:00")
    )
    db.tables[TABLE_NAMES["claims"]].put(
        make_claim(id="picked-up", qty=4, status="PICKED_UP")
    )
    db.tables[TABLE_NAMES["claims"]].put(
        make_claim(id="delivered", qty=1, status="DELIVERED")
    )
    db.tables[TABLE_NAMES["lots"]].put(make_lot(available=0))
    queue_success(db)

    result = api.handle_cancel_need(event_for(SHELTER, path_id="need-1"))

    assert result["statusCode"] == 200
    tx = db.tx_spy.call_args.args[0]
    lot_updates = [
        action["Update"]
        for action in tx
        if action["Update"]["TableName"] == TABLE_NAMES["lots"]
    ]
    assert len(lot_updates) == 1
    assert lot_updates[0]["Key"] == {"id": {"S": "lot-1"}}
    assert lot_updates[0]["ExpressionAttributeValues"][":d"] == {"N": "5"}

    claim_updates = {
        action["Update"]["Key"]["id"]["S"]: action["Update"]["ExpressionAttributeValues"][
            ":new_st"
        ]["S"]
        for action in tx
        if action["Update"]["TableName"] == TABLE_NAMES["claims"]
    }
    assert claim_updates == {
        "claimed-a": "RELEASED",
        "claimed-b": "RELEASED",
        "picked-up": "NEEDS_REROUTE",
    }
    assert "delivered" not in claim_updates

    need_update = next(
        action["Update"]
        for action in tx
        if action["Update"]["TableName"] == TABLE_NAMES["needs"]
    )
    assert need_update["ExpressionAttributeValues"][":drop"] == {"N": "9"}
    assert need_update["ExpressionAttributeValues"][":new_st"] == {"S": "CANCELLED"}


def test_need_reduction_cannot_lower_below_delivered_quantity(db):
    db.tables[TABLE_NAMES["needs"]].put(
        make_need(requested=5, committed=4)
    )
    db.tables[TABLE_NAMES["claims"]].put(
        make_claim(id="delivered", qty=2, status="DELIVERED")
    )

    result = api.handle_change_need_qty(
        event_for(SHELTER, {"qty": 1}, path_id="need-1")
    )

    assert result["statusCode"] == 409
    assert db.tx_spy.call_count == 0


@pytest.mark.parametrize("operation", ["change", "cancel"])
def test_need_change_conflicts_if_claim_scan_is_stale_or_incomplete(db, operation):
    need_table = db.tables[TABLE_NAMES["needs"]]
    claim_table = db.tables[TABLE_NAMES["claims"]]
    need_table.put(make_need(requested=6, committed=2, version=1))
    db.tables[TABLE_NAMES["lots"]].put(make_lot())
    original_claim = make_claim(id="claim-old", qty=2, version=1)
    claim_table.put(original_claim)

    def paginated_race(_kwargs, page_number):
        if page_number == 1:
            return {
                "Items": [original_claim],
                "LastEvaluatedKey": {"id": "claim-old"},
            }
        need_table.put(make_need(requested=6, committed=3, version=2))
        claim_table.put(make_claim(id="claim-new", qty=1, version=1))
        return {"Items": []}

    claim_table.scan_hook = paginated_race
    queue_conflict(db)
    event = (
        event_for(SHELTER, {"qty": 1}, path_id="need-1")
        if operation == "change"
        else event_for(SHELTER, path_id="need-1")
    )
    handler = api.handle_change_need_qty if operation == "change" else api.handle_cancel_need

    result = handler(event)

    assert result["statusCode"] == 409
    assert len(claim_table.scan_calls) == 2
    assert all(call["ConsistentRead"] is True for call in claim_table.scan_calls)
    need_read_index = next(
        i
        for i, operation_entry in enumerate(db.operation_log)
        if operation_entry[:2] == (TABLE_NAMES["needs"], "get_item")
    )
    first_claim_scan_index = next(
        i
        for i, operation_entry in enumerate(db.operation_log)
        if operation_entry[:2] == (TABLE_NAMES["claims"], "scan")
    )
    assert need_read_index < first_claim_scan_index

    tx = db.tx_spy.call_args.args[0]
    need_update = next(
        action["Update"]
        for action in tx
        if action["Update"]["TableName"] == TABLE_NAMES["needs"]
    )
    assert need_update["ExpressionAttributeValues"][":old_v"] == {"N": "1"}


def test_cancelled_need_cannot_be_cancelled_again(db):
    db.tables[TABLE_NAMES["needs"]].put(make_need(status="CANCELLED"))

    result = api.handle_cancel_need(event_for(SHELTER, path_id="need-1"))

    assert result["statusCode"] == 409
    assert db.tx_spy.call_count == 0


def test_need_reduction_transaction_conflict_returns_409(db):
    db.tables[TABLE_NAMES["needs"]].put(make_need(requested=8, committed=0))
    queue_conflict(db)

    result = api.handle_change_need_qty(
        event_for(SHELTER, {"qty": 5}, path_id="need-1")
    )

    assert result["statusCode"] == 409
    assert len(db.tx_spy.call_args.args[0]) == 1
