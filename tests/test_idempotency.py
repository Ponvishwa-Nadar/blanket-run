import api
import pytest
from conftest import (
    OTHER_VOLUNTEER,
    TABLE_NAMES,
    VOLUNTEER,
    apply_transaction_state,
    event_for,
    make_lot,
    make_need,
    queue_conflict,
    queue_success,
    response_body,
)

NOW = 1_800_000_000


def claim_event(
    key="request-1",
    user=VOLUNTEER,
    lot_id="lot-1",
    need_id="need-1",
    qty=2,
):
    return event_for(
        user,
        {"lotId": lot_id, "needId": need_id, "qty": qty},
        headers={"Idempotency-Key": key},
    )


def prepare_claim(db, lot_available=6, need_requested=6):
    db.tables[TABLE_NAMES["lots"]].put(make_lot(available=lot_available))
    db.tables[TABLE_NAMES["needs"]].put(make_need(requested=need_requested))
    db.transaction_hooks.append(lambda items: apply_transaction_state(db, items))


def send_claim(db, event=None):
    queue_success(db)
    return api.handle_post_claim(event or claim_event())


def test_first_idempotent_claim_stores_fingerprint_and_reserves_once(db):
    prepare_claim(db)

    result = send_claim(db)

    assert result["statusCode"] == 200
    body = response_body(result)
    assert body["idempotentReplay"] is False
    assert body["status"] == "CLAIMED"
    assert body["id"].startswith("claim-")
    claim = db.tables[TABLE_NAMES["claims"]].rows[body["id"]]
    assert claim["requestFingerprint"] == api._claim_request_fingerprint(
        VOLUNTEER["entityId"], "lot-1", "need-1", 2
    )
    assert db.tables[TABLE_NAMES["lots"]].rows["lot-1"]["available"] == 4
    assert db.tables[TABLE_NAMES["needs"]].rows["need-1"]["committed"] == 2


def test_same_key_and_payload_returns_existing_claim_without_another_write(db):
    prepare_claim(db)
    first = send_claim(db)

    second = api.handle_post_claim(claim_event())

    assert first["statusCode"] == second["statusCode"] == 200
    assert response_body(second)["id"] == response_body(first)["id"]
    assert response_body(second)["idempotentReplay"] is True
    assert db.tx_spy.call_count == 1
    assert db.tables[TABLE_NAMES["lots"]].rows["lot-1"]["available"] == 4
    assert db.tables[TABLE_NAMES["needs"]].rows["need-1"]["committed"] == 2
    assert any(
        operation[1] == "get_item"
        and operation[2] == {"id": response_body(first)["id"]}
        and operation[3] is True
        for operation in db.operation_log
    )


@pytest.mark.parametrize(
    "changes",
    [
        {"qty": 3},
        {"lot_id": "different-lot"},
        {"need_id": "different-need"},
    ],
)
def test_same_key_with_changed_payload_is_rejected(db, changes):
    prepare_claim(db)
    send_claim(db)

    result = api.handle_post_claim(claim_event(**changes))

    assert result["statusCode"] == 409
    assert "different claim request" in response_body(result)["error"]
    assert db.tx_spy.call_count == 1


def test_same_key_is_scoped_to_authenticated_volunteer(db):
    prepare_claim(db)
    first = send_claim(db)

    second = send_claim(db, claim_event(user=OTHER_VOLUNTEER))

    first_body = response_body(first)
    second_body = response_body(second)
    assert first_body["id"] != second_body["id"]
    assert second_body["volunteerId"] == OTHER_VOLUNTEER["entityId"]
    assert db.tx_spy.call_count == 2
    assert db.tables[TABLE_NAMES["lots"]].rows["lot-1"]["available"] == 2
    assert db.tables[TABLE_NAMES["needs"]].rows["need-1"]["committed"] == 4


def test_distinct_keys_create_separate_claims(db):
    prepare_claim(db)
    first = send_claim(db)

    second = send_claim(db, claim_event(key="request-2"))

    assert response_body(first)["id"] != response_body(second)["id"]
    assert db.tx_spy.call_count == 2
    assert db.tables[TABLE_NAMES["lots"]].rows["lot-1"]["available"] == 2
    assert db.tables[TABLE_NAMES["needs"]].rows["need-1"]["committed"] == 4


def test_simultaneous_identical_request_conflict_resolves_to_winning_claim(db):
    prepare_claim(db)

    def competing_request_commits(items):
        apply_transaction_state(db, items)
        raise api.TransactionConflictError()

    db.tx_spy.side_effect = competing_request_commits

    result = api.handle_post_claim(claim_event())

    assert result["statusCode"] == 200
    assert response_body(result)["idempotentReplay"] is True
    assert db.tx_spy.call_count == 1
    assert db.tables[TABLE_NAMES["lots"]].rows["lot-1"]["available"] == 4
    assert db.tables[TABLE_NAMES["needs"]].rows["need-1"]["committed"] == 2


def test_retry_after_committed_response_was_lost_returns_original_claim(db):
    prepare_claim(db)
    committed_response = send_claim(db)
    original_id = response_body(committed_response)["id"]

    retry_response = api.handle_post_claim(claim_event())

    assert response_body(retry_response)["id"] == original_id
    assert response_body(retry_response)["idempotentReplay"] is True
    assert db.tx_spy.call_count == 1


def test_retry_after_deadline_expires_original_claim_without_replacement(
    db, monkeypatch
):
    monkeypatch.setattr(api.time, "time", lambda: NOW)
    monkeypatch.setenv("CLAIM_TTL_SECONDS", "1")
    prepare_claim(db)
    created = send_claim(db)
    claim_id = response_body(created)["id"]
    monkeypatch.setattr(api.time, "time", lambda: NOW + 1)
    queue_success(db)

    retry = api.handle_post_claim(claim_event())

    assert retry["statusCode"] == 200
    assert response_body(retry)["id"] == claim_id
    assert response_body(retry)["status"] == "EXPIRED"
    assert response_body(retry)["idempotentReplay"] is True
    assert db.tx_spy.call_count == 2
    assert db.tables[TABLE_NAMES["lots"]].rows["lot-1"]["available"] == 6
    assert db.tables[TABLE_NAMES["needs"]].rows["need-1"]["committed"] == 0


def test_retry_after_recipient_reassignment_uses_immutable_fingerprint(db):
    prepare_claim(db)
    original = send_claim(db)
    claim_id = response_body(original)["id"]
    claim = db.tables[TABLE_NAMES["claims"]].rows[claim_id]
    fingerprint = claim["requestFingerprint"]
    claim["needId"] = "reassigned-need"
    claim["status"] = "PICKED_UP"

    retry = api.handle_post_claim(claim_event())

    assert retry["statusCode"] == 200
    assert response_body(retry)["id"] == claim_id
    assert response_body(retry)["needId"] == "reassigned-need"
    assert response_body(retry)["status"] == "PICKED_UP"
    assert db.tables[TABLE_NAMES["claims"]].rows[claim_id]["requestFingerprint"] == fingerprint
    assert db.tx_spy.call_count == 1


@pytest.mark.parametrize("status", ["EXPIRED", "RELEASED", "DELIVERED"])
def test_retry_after_terminal_transition_does_not_replace_claim(db, status):
    prepare_claim(db)
    original = send_claim(db)
    claim_id = response_body(original)["id"]
    claim = db.tables[TABLE_NAMES["claims"]].rows[claim_id]
    fingerprint = claim["requestFingerprint"]
    claim["status"] = status

    retry = api.handle_post_claim(claim_event())

    assert retry["statusCode"] == 200
    assert response_body(retry)["id"] == claim_id
    assert response_body(retry)["status"] == status
    assert response_body(retry)["idempotentReplay"] is True
    assert claim["requestFingerprint"] == fingerprint


def test_retry_after_real_cancellation_returns_released_claim(db):
    prepare_claim(db)
    original = send_claim(db)
    claim_id = response_body(original)["id"]
    fingerprint = db.tables[TABLE_NAMES["claims"]].rows[claim_id]["requestFingerprint"]
    queue_success(db)

    cancelled = api.handle_cancel_claim(event_for(VOLUNTEER, path_id=claim_id))
    retry = api.handle_post_claim(claim_event())

    assert cancelled["statusCode"] == 200
    assert retry["statusCode"] == 200
    assert response_body(retry)["id"] == claim_id
    assert response_body(retry)["status"] == "RELEASED"
    assert db.tables[TABLE_NAMES["claims"]].rows[claim_id]["requestFingerprint"] == fingerprint
    assert db.tx_spy.call_count == 2
    assert db.tables[TABLE_NAMES["lots"]].rows["lot-1"]["available"] == 6
    assert db.tables[TABLE_NAMES["needs"]].rows["need-1"]["committed"] == 0


def test_duplicate_is_checked_before_stock_already_reserved_by_original(db):
    prepare_claim(db, lot_available=2, need_requested=2)
    original = send_claim(db)
    operation_count = len(db.operation_log)

    retry = api.handle_post_claim(claim_event())

    assert retry["statusCode"] == 200
    assert response_body(retry)["id"] == response_body(original)["id"]
    assert db.tx_spy.call_count == 1
    retry_operations = db.operation_log[operation_count:]
    assert not any(operation[0] == TABLE_NAMES["lots"] for operation in retry_operations)


@pytest.mark.parametrize(
    "key",
    [
        123,
        None,
        "",
        "contains spaces",
        "invalid/slash",
        "non-ascii-é",
        "x" * 129,
    ],
)
def test_invalid_or_excessively_long_idempotency_keys_are_rejected(db, key):
    prepare_claim(db)

    result = api.handle_post_claim(
        event_for(
            VOLUNTEER,
            {"lotId": "lot-1", "needId": "need-1", "qty": 1},
            headers={"Idempotency-Key": key},
        )
    )

    assert result["statusCode"] == 400
    assert db.tx_spy.call_count == 0


def test_transaction_conflicts_without_matching_record_return_retryable_conflict(db):
    prepare_claim(db)
    for _ in range(api.CLAIM_TRANSACTION_RETRY_ATTEMPTS):
        queue_conflict(db)

    result = api.handle_post_claim(claim_event())

    assert result["statusCode"] == 409
    assert response_body(result)["retryable"] is True
    assert db.tx_spy.call_count == api.CLAIM_TRANSACTION_RETRY_ATTEMPTS
    assert db.tables[TABLE_NAMES["lots"]].rows["lot-1"]["available"] == 6
    assert db.tables[TABLE_NAMES["needs"]].rows["need-1"]["committed"] == 0
