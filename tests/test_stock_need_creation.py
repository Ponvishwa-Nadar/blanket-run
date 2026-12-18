import re
from pathlib import Path

import api
import pytest
from conftest import (
    POINT,
    SHELTER,
    TABLE_NAMES,
    VOLUNTEER,
    event_for,
    make_lot,
    queue_success,
    response_body,
)


@pytest.mark.parametrize(
    ("item", "size"),
    [
        ("jacket", "child"),
        ("blanket", "one-size"),
    ],
)
def test_new_stock_creates_lot_with_requested_inventory(db, item, size):
    queue_success(db)

    result = api.handle_post_stock(
        event_for(POINT, {"item": item, "size": size, "qty": 5})
    )

    assert result["statusCode"] == 200
    body = response_body(result)
    assert body["available"] == 5
    assert body["id"].startswith("lot-")
    put = db.tx_spy.call_args.args[0][0]["Put"]
    assert put["TableName"] == TABLE_NAMES["lots"]
    assert put["ConditionExpression"] == "attribute_not_exists(id)"
    assert put["Item"]["item"] == {"S": item}
    assert put["Item"]["size"] == {"S": size}
    assert put["Item"]["available"] == {"N": "5"}
    assert put["Item"]["pointId"] == {"S": POINT["entityId"]}


def test_stock_addition_for_existing_lot_uses_update_transaction(db):
    db.tables[TABLE_NAMES["lots"]].put(
        make_lot(item="jacket", size="adult-M", available=3, version=4)
    )
    queue_success(db)

    result = api.handle_post_stock(
        event_for(POINT, {"item": "jacket", "size": "adult-M", "qty": 5})
    )

    assert result["statusCode"] == 200
    assert response_body(result) == {"id": "lot-1", "available": 8}
    update = db.tx_spy.call_args.args[0][0]["Update"]
    assert update["TableName"] == TABLE_NAMES["lots"]
    assert update["UpdateExpression"] == "SET available = available + :d, version = version + :one"
    assert update["ExpressionAttributeValues"][":d"] == {"N": "5"}
    assert db.tables[TABLE_NAMES["lots"]].rows["lot-1"]["version"] == 4


@pytest.mark.parametrize(
    ("item", "size"),
    [
        ("jacket", "child"),
        ("blanket", "one-size"),
    ],
)
def test_new_shelter_need_creates_open_need(db, item, size):
    queue_success(db)

    result = api.handle_post_need(
        event_for(SHELTER, {"item": item, "size": size, "qty": 5})
    )

    assert result["statusCode"] == 200
    body = response_body(result)
    assert body["requested"] == 5
    assert body["committed"] == 0
    assert body["status"] == "OPEN"
    assert body["id"].startswith("need-")
    put = db.tx_spy.call_args.args[0][0]["Put"]
    assert put["TableName"] == TABLE_NAMES["needs"]
    assert put["ConditionExpression"] == "attribute_not_exists(id)"
    assert put["Item"]["item"] == {"S": item}
    assert put["Item"]["size"] == {"S": size}
    assert put["Item"]["requested"] == {"N": "5"}
    assert put["Item"]["committed"] == {"N": "0"}
    assert put["Item"]["shelterId"] == {"S": SHELTER["entityId"]}


@pytest.mark.parametrize("size", api.VALID_SIZES_BY_ITEM["jacket"])
def test_all_supported_jacket_sizes_are_accepted_for_stock_and_needs(db, size):
    queue_success(db)
    queue_success(db)
    stock_result = api.handle_post_stock(
        event_for(POINT, {"item": "jacket", "size": size, "qty": 1})
    )
    need_result = api.handle_post_need(
        event_for(SHELTER, {"item": "jacket", "size": size, "qty": 1})
    )

    assert stock_result["statusCode"] == 200
    assert need_result["statusCode"] == 200
    assert db.tx_spy.call_count == 2
    assert db.tx_spy.call_args_list[0].args[0][0]["Put"]["Item"]["size"] == {
        "S": size
    }
    assert db.tx_spy.call_args_list[1].args[0][0]["Put"]["Item"]["size"] == {
        "S": size
    }


@pytest.mark.parametrize(
    ("item", "size"),
    [
        ("blanket", "child"),
        ("blanket", "adult-S"),
        ("blanket", "adult-M"),
        ("blanket", "adult-L"),
        ("jacket", "one-size"),
    ],
)
def test_invalid_item_size_combinations_are_rejected_with_400(db, item, size):
    stock_result = api.handle_post_stock(
        event_for(POINT, {"item": item, "size": size, "qty": 1})
    )
    need_result = api.handle_post_need(
        event_for(SHELTER, {"item": item, "size": size, "qty": 1})
    )

    assert stock_result["statusCode"] == 400
    assert need_result["statusCode"] == 400
    assert db.tx_spy.call_count == 0
    assert not db.operation_log


@pytest.mark.parametrize(
    ("handler", "user", "body"),
    [
        (api.handle_post_stock, VOLUNTEER, {"item": "jacket", "size": "child", "qty": 1}),
        (api.handle_post_need, POINT, {"item": "jacket", "size": "child", "qty": 1}),
    ],
)
def test_stock_and_need_creation_require_their_role(db, handler, user, body):
    result = handler(event_for(user, body))

    assert result["statusCode"] == 403
    assert db.tx_spy.call_count == 0
    assert not db.operation_log


def test_api_put_item_iam_is_limited_to_tables_that_receive_transactional_puts():
    lambda_tf = Path(__file__).resolve().parents[1] / "terraform" / "lambda.tf"
    source = lambda_tf.read_text(encoding="utf-8")
    match = re.search(
        r"statement\s*\{\s*actions\s*=\s*\[\s*\"dynamodb:PutItem\"\s*\]"
        r"\s*resources\s*=\s*\[(.*?)\]\s*\}",
        source,
        flags=re.DOTALL,
    )

    assert match is not None, "API Lambda PutItem permission statement is missing"
    permitted_tables = set(
        re.findall(r"aws_dynamodb_table\.(\w+)\.arn", match.group(1))
    )
    assert permitted_tables == {"claims", "lots", "needs"}
