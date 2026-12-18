import api
import pytest
from conftest import (
    OTHER_POINT,
    OTHER_SHELTER,
    OTHER_VOLUNTEER,
    POINT,
    TABLE_NAMES,
    VOLUNTEER,
    event_for,
    make_claim,
    make_lot,
    make_need,
    queue_success,
)


@pytest.mark.parametrize(
    ("handler", "claim_status"),
    [
        (api.handle_cancel_claim, "CLAIMED"),
        (api.handle_reroute_claim, "NEEDS_REROUTE"),
        (api.handle_start_return, "NEEDS_REROUTE"),
    ],
)
def test_volunteer_cannot_modify_another_volunteers_claim(db, handler, claim_status):
    db.tables[TABLE_NAMES["claims"]].put(
        make_claim(volunteerId="vol-1", status=claim_status)
    )
    db.tables[TABLE_NAMES["lots"]].put(make_lot())
    db.tables[TABLE_NAMES["needs"]].put(make_need())

    result = handler(
        event_for(OTHER_VOLUNTEER, {"newNeedId": "need-other"}, path_id="claim-1")
    )

    assert result["statusCode"] == 403
    assert db.tx_spy.call_count == 0


@pytest.mark.parametrize(
    ("handler", "claim_status"),
    [
        (api.handle_cancel_claim, "CLAIMED"),
        (api.handle_mark_picked_up, "CLAIMED"),
        (api.handle_confirm_return, "RETURNING"),
    ],
)
def test_point_coordinator_cannot_modify_another_points_claim(db, handler, claim_status):
    db.tables[TABLE_NAMES["claims"]].put(make_claim(status=claim_status))
    db.tables[TABLE_NAMES["lots"]].put(make_lot(pointId="point-1"))
    db.tables[TABLE_NAMES["needs"]].put(make_need(committed=2))

    result = handler(event_for(OTHER_POINT, path_id="claim-1"))

    assert result["statusCode"] == 403
    assert db.tx_spy.call_count == 0


def test_point_stock_write_is_scoped_to_authenticated_point(db):
    db.tables[TABLE_NAMES["lots"]].put(make_lot(pointId="point-2"))
    queue_success(db)

    result = api.handle_post_stock(
        event_for(POINT, {"pointId": "point-2", "item": "jacket", "size": "adult-M", "qty": 3})
    )

    assert result["statusCode"] == 200
    tx = db.tx_spy.call_args.args[0]
    assert len(tx) == 1
    put_item = tx[0]["Put"]["Item"]
    assert put_item["pointId"] == {"S": POINT["entityId"]}
    assert put_item["available"] == {"N": "3"}
    assert db.tables[TABLE_NAMES["lots"]].rows["lot-1"]["pointId"] == "point-2"


@pytest.mark.parametrize(
    ("handler", "claim_status", "body"),
    [
        (api.handle_change_need_qty, None, {"qty": 4}),
        (api.handle_cancel_need, None, None),
        (api.handle_mark_delivered, "PICKED_UP", None),
    ],
)
def test_shelter_cannot_modify_another_shelters_needs_or_deliveries(
    db, handler, claim_status, body
):
    db.tables[TABLE_NAMES["needs"]].put(make_need(shelterId="shelter-1", committed=2))
    path_id = "claim-1" if handler is api.handle_mark_delivered else "need-1"
    if claim_status:
        db.tables[TABLE_NAMES["claims"]].put(
            make_claim(status=claim_status, needId="need-1")
        )

    result = handler(event_for(OTHER_SHELTER, body, path_id=path_id))

    assert result["statusCode"] == 403
    assert db.tx_spy.call_count == 0


@pytest.mark.parametrize(
    ("handler", "user", "body"),
    [
        (api.handle_post_claim, POINT, {"lotId": "lot-1", "needId": "need-1", "qty": 1}),
        (api.handle_post_stock, VOLUNTEER, {"item": "jacket", "size": "adult-M", "qty": 1}),
        (api.handle_post_need, POINT, {"item": "jacket", "size": "adult-M", "qty": 1}),
        (api.handle_cancel_need, VOLUNTEER, None),
    ],
)
def test_write_routes_reject_incorrect_roles_without_writing(db, handler, user, body):
    result = handler(event_for(user, body, path_id="need-1"))

    assert result["statusCode"] == 403
    assert db.tx_spy.call_count == 0
