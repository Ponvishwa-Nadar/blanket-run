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
    queue_success,
    response_body,
)


def test_post_stock_and_post_need_record_created_at(db):
    queue_success(db)
    queue_success(db)

    stock_res = api.handle_post_stock(event_for(POINT, {"item": "jacket", "size": "adult-M", "qty": 4}))
    need_res = api.handle_post_need(event_for(SHELTER, {"item": "jacket", "size": "adult-M", "qty": 4}))

    assert stock_res["statusCode"] == 200
    assert need_res["statusCode"] == 200
    lot_put = db.tx_spy.call_args_list[0].args[0][0]["Put"]["Item"]
    need_put = db.tx_spy.call_args_list[1].args[0][0]["Put"]["Item"]
    assert "createdAt" in lot_put and lot_put["createdAt"]["S"]
    assert "createdAt" in need_put and need_put["createdAt"]["S"]


def test_shelter_needs_sorted_strictly_chronologically_and_exposes_created_at(db):
    db.tables[TABLE_NAMES["needs"]].put(
        make_need(id="n-old-open", status="OPEN", createdAt="2026-12-17T10:00:00+00:00")
    )
    db.tables[TABLE_NAMES["needs"]].put(
        make_need(id="n-mid-cancelled", status="CANCELLED", createdAt="2026-12-18T10:00:00+00:00")
    )
    db.tables[TABLE_NAMES["needs"]].put(
        make_need(id="n-new-open", status="OPEN", createdAt="2026-12-19T10:00:00+00:00")
    )
    db.tables[TABLE_NAMES["lots"]].put(make_lot())
    db.tables[TABLE_NAMES["claims"]].put(
        make_claim(id="c-1", needId="n-new-open", createdAt="2026-12-19T11:00:00+00:00")
    )

    res = api.handle_get_shelter(event_for(SHELTER))
    assert res["statusCode"] == 200
    body = response_body(res)
    assert [n["id"] for n in body["needs"]] == ["n-new-open", "n-mid-cancelled", "n-old-open"]
    assert body["needs"][0]["createdAt"] == "2026-12-19T10:00:00+00:00"
    assert body["deliveries"][0]["createdAt"] == "2026-12-19T11:00:00+00:00"


def test_point_and_volunteer_responses_include_created_at_and_ordered_lots(db):
    db.tables[TABLE_NAMES["lots"]].put(
        make_lot(id="l-j-m", item="jacket", size="adult-M", createdAt="2026-12-18T09:00:00+00:00")
    )
    db.tables[TABLE_NAMES["lots"]].put(
        make_lot(id="l-b-os", item="blanket", size="one-size", createdAt="2026-12-19T09:00:00+00:00")
    )
    db.tables[TABLE_NAMES["needs"]].put(make_need(id="need-1"))
    db.tables[TABLE_NAMES["claims"]].put(
        make_claim(id="c-1", lotId="l-b-os", createdAt="2026-12-19T12:00:00+00:00")
    )

    pt_res = api.handle_get_point(event_for(POINT))
    vol_res = api.handle_get_my_claims(event_for(VOLUNTEER))

    assert pt_res["statusCode"] == 200
    assert vol_res["statusCode"] == 200
    pt_body = response_body(pt_res)
    vol_body = response_body(vol_res)
    assert [l["id"] for l in pt_body["lots"]] == ["l-b-os", "l-j-m"]
    assert pt_body["lots"][0]["createdAt"] == "2026-12-19T09:00:00+00:00"
    assert pt_body["claims"][0]["createdAt"] == "2026-12-19T12:00:00+00:00"
    assert vol_body[0]["createdAt"] == "2026-12-19T12:00:00+00:00"

