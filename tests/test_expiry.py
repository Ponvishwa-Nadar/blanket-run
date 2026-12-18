from datetime import UTC, datetime

import api
import pytest
from conftest import (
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
    response_body,
)

NOW = 1_800_000_000


def freeze_time(monkeypatch, now=NOW):
    monkeypatch.setattr(api.time, "time", lambda: now)


def apply_successful_transactions(db):
    db.transaction_hooks.append(lambda items: apply_transaction_state(db, items))


def seed_expired_claim(db, **claim_changes):
    db.tables[TABLE_NAMES["claims"]].put(
        make_claim(expiresAt=NOW, **claim_changes)
    )
    db.tables[TABLE_NAMES["lots"]].put(make_lot(available=0, version=3))
    db.tables[TABLE_NAMES["needs"]].put(
        make_need(requested=6, committed=2, version=4)
    )


def test_new_claim_includes_integer_expiry_and_returns_timestamp(db, monkeypatch):
    freeze_time(monkeypatch)
    monkeypatch.setenv("CLAIM_TTL_SECONDS", "120")
    db.tables[TABLE_NAMES["lots"]].put(make_lot())
    db.tables[TABLE_NAMES["needs"]].put(make_need())
    queue_success(db)

    result = api.handle_post_claim(
        event_for(VOLUNTEER, {"lotId": "lot-1", "needId": "need-1", "qty": 2})
    )

    assert result["statusCode"] == 200
    body = response_body(result)
    assert body["expiresAt"] == NOW + 120
    assert isinstance(body["expiresAt"], int)
    put_item = db.tx_spy.call_args.args[0][2]["Put"]["Item"]
    assert put_item["expiresAt"] == {"N": str(NOW + 120)}
    assert put_item["createdAt"] == {
        "S": datetime.fromtimestamp(NOW, UTC).isoformat()
    }


def test_unexpired_claim_is_not_modified(db, monkeypatch):
    freeze_time(monkeypatch)
    db.tables[TABLE_NAMES["claims"]].put(make_claim(expiresAt=NOW + 1))

    claims, expired_needs, error = api._expire_claims(now=NOW)

    assert error is None
    assert claims[0]["status"] == "CLAIMED"
    assert expired_needs == {}
    assert db.tx_spy.call_count == 0


def test_expired_claim_releases_stock_and_need_in_one_conditional_transaction(
    db, monkeypatch
):
    freeze_time(monkeypatch)
    seed_expired_claim(db)
    queue_success(db)

    claims, expired_needs, error = api._expire_claims(now=NOW)

    assert error is None
    assert claims[0]["status"] == "EXPIRED"
    assert claims[0]["version"] == 2
    assert expired_needs == {"need-1": (1, 2)}

    tx = db.tx_spy.call_args.args[0]
    assert len(tx) == 3
    claim_update, lot_update, need_update = (action["Update"] for action in tx)
    assert claim_update["UpdateExpression"] == "SET #st = :expired, version = version + :one"
    assert claim_update["ConditionExpression"] == (
        "version = :claim_v AND #st = :claimed "
        "AND #expires = :expiry AND #expires <= :now"
    )
    assert claim_update["ExpressionAttributeValues"][":claimed"] == {"S": "CLAIMED"}
    assert claim_update["ExpressionAttributeValues"][":expired"] == {"S": "EXPIRED"}
    assert claim_update["ExpressionAttributeValues"][":now"] == {"N": str(NOW)}
    assert lot_update["UpdateExpression"] == "SET available = available + :d, version = version + :one"
    assert lot_update["ConditionExpression"] == "version = :old_v"
    assert lot_update["ExpressionAttributeValues"][":old_v"] == {"N": "3"}
    assert need_update["UpdateExpression"] == "SET committed = committed - :q, version = version + :one"
    assert need_update["ConditionExpression"] == "version = :need_v AND committed >= :q"
    assert need_update["ExpressionAttributeValues"][":need_v"] == {"N": "4"}
    assert need_update["ExpressionAttributeValues"][":q"] == {"N": "2"}


def test_expiration_uses_fresh_claim_values_after_a_stale_scan(db, monkeypatch):
    freeze_time(monkeypatch)
    seed_expired_claim(db)
    claim_table = db.tables[TABLE_NAMES["claims"]]
    need = db.tables[TABLE_NAMES["needs"]].rows["need-1"]
    need["committed"] = 3

    def return_stale_snapshot(_kwargs, _call_number):
        claim_table.rows["claim-1"]["qty"] = 3
        claim_table.rows["claim-1"]["version"] = 2
        return {
            "Items": [make_claim(qty=2, version=1, expiresAt=NOW)],
        }

    claim_table.scan_hook = return_stale_snapshot
    queue_success(db)

    _, expired_needs, error = api._expire_claims(now=NOW)

    assert error is None
    assert expired_needs == {"need-1": (1, 3)}
    tx = db.tx_spy.call_args.args[0]
    assert tx[2]["Update"]["ExpressionAttributeValues"][":q"] == {"N": "3"}


def test_repeated_expiration_does_not_refund_twice(db, monkeypatch):
    freeze_time(monkeypatch)
    seed_expired_claim(db)
    apply_successful_transactions(db)
    queue_success(db)

    first = api._expire_claims(now=NOW)
    second = api._expire_claims(now=NOW)

    assert first[2] is None
    assert second[2] is None
    assert db.tx_spy.call_count == 1
    assert db.tables[TABLE_NAMES["lots"]].rows["lot-1"]["available"] == 2
    assert db.tables[TABLE_NAMES["needs"]].rows["need-1"]["committed"] == 0
    assert db.tables[TABLE_NAMES["claims"]].rows["claim-1"]["status"] == "EXPIRED"


@pytest.mark.parametrize(
    "status", ["PICKED_UP", "DELIVERED", "RETURNING", "NEEDS_REROUTE", "RETURNED"]
)
def test_non_claimed_lifecycle_states_never_expire(db, monkeypatch, status):
    freeze_time(monkeypatch)
    db.tables[TABLE_NAMES["claims"]].put(
        make_claim(status=status, expiresAt=NOW - 10)
    )

    claims, expired_needs, error = api._expire_claims(now=NOW)

    assert error is None
    assert claims[0]["status"] == status
    assert expired_needs == {}
    assert db.tx_spy.call_count == 0


def test_expired_pickup_is_rejected_after_stock_is_released(db, monkeypatch):
    freeze_time(monkeypatch)
    seed_expired_claim(db)
    apply_successful_transactions(db)
    queue_success(db)

    result = api.handle_mark_picked_up(event_for(POINT, path_id="claim-1"))

    assert result["statusCode"] == 409
    assert "expired" in response_body(result)["error"].lower()
    assert db.tx_spy.call_count == 1
    assert db.tables[TABLE_NAMES["claims"]].rows["claim-1"]["status"] == "EXPIRED"
    assert db.tables[TABLE_NAMES["lots"]].rows["lot-1"]["available"] == 2


def test_pickup_and_expiration_have_mutually_exclusive_deadline_conditions(
    db, monkeypatch
):
    freeze_time(monkeypatch)
    claim = make_claim(expiresAt=NOW, version=6)
    pickup_tx = api._claim_pickup_tx(claim, NOW)["Update"]
    seed_expired_claim(db, version=6)
    queue_success(db)

    _, error, expired = api._expire_claim("claim-1", NOW)

    assert error is None
    assert expired is True
    expiry_tx = db.tx_spy.call_args.args[0][0]["Update"]
    assert ":now" in pickup_tx["ExpressionAttributeValues"]
    assert ":now" in expiry_tx["ExpressionAttributeValues"]
    assert NOW == int(pickup_tx["ExpressionAttributeValues"][":now"]["N"])
    assert NOW == int(expiry_tx["ExpressionAttributeValues"][":now"]["N"])
    assert "#expires > :now" in pickup_tx["ConditionExpression"]
    assert "#expires <= :now" in expiry_tx["ConditionExpression"]
    assert pickup_tx["ExpressionAttributeValues"][":old_v"] == {"N": "6"}
    assert expiry_tx["ExpressionAttributeValues"][":claim_v"] == {"N": "6"}


def test_expired_cancellation_is_processed_once_not_refunded_again(db, monkeypatch):
    freeze_time(monkeypatch)
    seed_expired_claim(db)
    apply_successful_transactions(db)
    queue_success(db)

    result = api.handle_cancel_claim(event_for(VOLUNTEER, path_id="claim-1"))

    assert result["statusCode"] == 409
    assert db.tx_spy.call_count == 1
    assert db.tables[TABLE_NAMES["claims"]].rows["claim-1"]["status"] == "EXPIRED"
    assert db.tables[TABLE_NAMES["lots"]].rows["lot-1"]["available"] == 2
    assert db.tables[TABLE_NAMES["needs"]].rows["need-1"]["committed"] == 0


def test_need_reduction_uses_post_expiration_counters_without_releasing_twice(
    db, monkeypatch
):
    freeze_time(monkeypatch)
    seed_expired_claim(db)
    apply_successful_transactions(db)
    queue_success(db)
    queue_success(db)

    result = api.handle_change_need_qty(
        event_for(SHELTER, {"qty": 4}, path_id="need-1")
    )

    assert result["statusCode"] == 200
    assert db.tx_spy.call_count == 2
    expiration_need_update = db.tx_spy.call_args_list[0].args[0][2]["Update"]
    reduction_need_update = db.tx_spy.call_args_list[1].args[0][0]["Update"]
    assert expiration_need_update["ExpressionAttributeValues"][":q"] == {"N": "2"}
    assert reduction_need_update["ExpressionAttributeValues"][":old_v"] == {"N": "5"}
    assert ":drop" not in reduction_need_update["ExpressionAttributeValues"]
    assert db.tables[TABLE_NAMES["needs"]].rows["need-1"]["committed"] == 0
    assert db.tables[TABLE_NAMES["lots"]].rows["lot-1"]["available"] == 2


def test_multiple_expired_claims_on_one_lot_use_separate_atomic_transactions(
    db, monkeypatch
):
    freeze_time(monkeypatch)
    db.tables[TABLE_NAMES["claims"]].put(
        make_claim(id="claim-a", qty=2, expiresAt=NOW)
    )
    db.tables[TABLE_NAMES["claims"]].put(
        make_claim(id="claim-b", qty=3, expiresAt=NOW)
    )
    db.tables[TABLE_NAMES["lots"]].put(make_lot(available=1, version=1))
    db.tables[TABLE_NAMES["needs"]].put(make_need(committed=5, version=1))
    apply_successful_transactions(db)
    queue_success(db)
    queue_success(db)

    claims, expired_needs, error = api._expire_claims(now=NOW)

    assert error is None
    assert expired_needs == {"need-1": (2, 5)}
    assert len(claims) == 2
    assert all(claim["status"] == "EXPIRED" for claim in claims)
    assert db.tx_spy.call_count == 2
    for call in db.tx_spy.call_args_list:
        lot_updates = [
            action["Update"]
            for action in call.args[0]
            if action["Update"]["TableName"] == TABLE_NAMES["lots"]
        ]
        assert len(lot_updates) == 1
    assert db.tables[TABLE_NAMES["lots"]].rows["lot-1"]["available"] == 6
    assert db.tables[TABLE_NAMES["needs"]].rows["need-1"]["committed"] == 0


def test_expiration_conflicts_retry_a_bounded_number_of_times(db, monkeypatch):
    freeze_time(monkeypatch)
    seed_expired_claim(db)
    for _ in range(api.EXPIRATION_RETRY_ATTEMPTS):
        queue_conflict(db)

    claims, _, error = api._expire_claims(now=NOW)

    assert claims is None
    assert error["statusCode"] == 409
    assert db.tx_spy.call_count == api.EXPIRATION_RETRY_ATTEMPTS
    assert db.tables[TABLE_NAMES["lots"]].rows["lot-1"]["available"] == 0
    assert db.tables[TABLE_NAMES["needs"]].rows["need-1"]["committed"] == 2


def test_expired_claims_are_applied_before_available_feed_is_built(db, monkeypatch):
    freeze_time(monkeypatch)
    seed_expired_claim(db)
    apply_successful_transactions(db)
    queue_success(db)

    result = api.handle_get_available(event_for(VOLUNTEER))

    assert result["statusCode"] == 200
    cards = response_body(result)
    assert len(cards) == 1
    assert cards[0]["stillNeeded"] == 6
    assert cards[0]["lotAvailable"] == 2
    assert cards[0]["maxClaim"] == 2


def test_legacy_expired_claim_derives_deadline_from_created_at(db, monkeypatch):
    freeze_time(monkeypatch)
    monkeypatch.setenv("CLAIM_TTL_SECONDS", "1800")
    created_at = datetime.fromtimestamp(NOW - 1800, UTC).isoformat()
    db.tables[TABLE_NAMES["claims"]].put(make_claim(createdAt=created_at, expiresAt=None))
    db.tables[TABLE_NAMES["claims"]].rows["claim-1"].pop("expiresAt")
    db.tables[TABLE_NAMES["lots"]].put(make_lot())
    db.tables[TABLE_NAMES["needs"]].put(make_need(committed=2))
    queue_success(db)

    claims, _, error = api._expire_claims(now=NOW)

    assert error is None
    assert claims[0]["status"] == "EXPIRED"
    claim_update = db.tx_spy.call_args.args[0][0]["Update"]
    assert claim_update["ConditionExpression"].endswith(
        "attribute_not_exists(#expires) AND #created = :created_at"
    )
    assert claim_update["ExpressionAttributeValues"][":created_at"] == {"S": created_at}
    assert ":now" not in claim_update["ExpressionAttributeValues"]


def test_legacy_created_at_accepts_utc_z_suffix():
    assert api._created_at_epoch("2026-01-01T00:00:00Z") == 1_767_225_600


@pytest.mark.parametrize(
    "legacy_timestamp",
    [
        None,
        "not-an-iso-timestamp",
        "2026-01-01T00:00:00",
    ],
)
def test_missing_or_invalid_legacy_timestamps_expire_immediately(
    db, monkeypatch, legacy_timestamp
):
    freeze_time(monkeypatch)
    claim = make_claim()
    claim.pop("expiresAt")
    if legacy_timestamp is None:
        claim.pop("createdAt")
    else:
        claim["createdAt"] = legacy_timestamp
    db.tables[TABLE_NAMES["claims"]].put(claim)
    db.tables[TABLE_NAMES["lots"]].put(make_lot())
    db.tables[TABLE_NAMES["needs"]].put(make_need(committed=2))
    queue_success(db)

    claims, _, error = api._expire_claims(now=NOW)

    assert error is None
    assert claims[0]["status"] == "EXPIRED"
    claim_update = db.tx_spy.call_args.args[0][0]["Update"]
    if legacy_timestamp is None:
        assert "attribute_not_exists(#created)" in claim_update["ConditionExpression"]
    else:
        assert "#created = :created_at" in claim_update["ConditionExpression"]
        assert claim_update["ExpressionAttributeValues"][":created_at"] == {
            "S": legacy_timestamp
        }


def test_legacy_unexpired_claim_is_backfilled_before_pickup(db, monkeypatch):
    freeze_time(monkeypatch)
    monkeypatch.setenv("CLAIM_TTL_SECONDS", "300")
    created_at = datetime.fromtimestamp(NOW - 60, UTC).isoformat()
    claim = make_claim(createdAt=created_at)
    claim.pop("expiresAt")
    db.tables[TABLE_NAMES["claims"]].put(claim)
    db.tables[TABLE_NAMES["lots"]].put(make_lot())
    apply_successful_transactions(db)
    queue_success(db)
    queue_success(db)

    result = api.handle_mark_picked_up(event_for(POINT, path_id="claim-1"))

    assert result["statusCode"] == 200
    backfill = db.tx_spy.call_args_list[0].args[0][0]["Update"]
    pickup = db.tx_spy.call_args_list[1].args[0][0]["Update"]
    assert backfill["ExpressionAttributeValues"][":expiry"] == {"N": str(NOW + 240)}
    assert "attribute_not_exists(#expires)" in backfill["ConditionExpression"]
    assert "#expires > :now" in pickup["ConditionExpression"]
    assert pickup["ExpressionAttributeValues"][":old_v"] == {"N": "2"}
    assert db.tables[TABLE_NAMES["claims"]].rows["claim-1"]["status"] == "PICKED_UP"


def test_expired_transaction_conflict_does_not_continue_dashboard_request(
    db, monkeypatch
):
    freeze_time(monkeypatch)
    seed_expired_claim(db)
    for _ in range(api.EXPIRATION_RETRY_ATTEMPTS):
        queue_conflict(db)

    result = api.handle_get_point(event_for(POINT))

    assert result["statusCode"] == 409
    assert db.tx_spy.call_count == api.EXPIRATION_RETRY_ATTEMPTS
    assert db.tables[TABLE_NAMES["lots"]].rows["lot-1"]["available"] == 0
