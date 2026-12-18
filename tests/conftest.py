import copy
import json
import socket
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import boto3
import pytest
from botocore.config import Config
from botocore.stub import Stubber

BACKEND_DIR = Path(__file__).resolve().parents[1] / "backend"
sys.path.insert(0, str(BACKEND_DIR))

import api  # noqa: I001


TABLE_NAMES = {
    "lots": "lots",
    "needs": "needs",
    "claims": "claims",
    "users": "users",
}

VOLUNTEER = {
    "role": "volunteer",
    "entityId": "vol-1",
    "name": "Volunteer One",
    "phone": "9000000001",
}
OTHER_VOLUNTEER = {**VOLUNTEER, "entityId": "vol-2"}
POINT = {"role": "point", "entityId": "point-1", "name": "Point One"}
OTHER_POINT = {"role": "point", "entityId": "point-2", "name": "Point Two"}
SHELTER = {"role": "shelter", "entityId": "shelter-1", "name": "Shelter One"}
OTHER_SHELTER = {"role": "shelter", "entityId": "shelter-2", "name": "Shelter Two"}


class FakeTable:
    def __init__(self, name: str, operation_log: list[tuple], rows: list[dict] | None = None):
        self.name = name
        self.operation_log = operation_log
        self.rows = {row["id"]: copy.deepcopy(row) for row in rows or []}
        self.scan_calls: list[dict] = []
        self.scan_hook = None

    def put(self, row: dict) -> None:
        self.rows[row["id"]] = copy.deepcopy(row)

    def get_item(self, Key: dict, ConsistentRead: bool = False) -> dict:
        self.operation_log.append((self.name, "get_item", copy.deepcopy(Key), ConsistentRead))
        key_value = next(iter(Key.values()))
        item = self.rows.get(key_value)
        return {"Item": copy.deepcopy(item)} if item is not None else {}

    def scan(self, **kwargs) -> dict:
        self.scan_calls.append(copy.deepcopy(kwargs))
        self.operation_log.append((self.name, "scan", copy.deepcopy(kwargs), None))
        if self.scan_hook:
            result = self.scan_hook(kwargs, len(self.scan_calls))
            if result is not None:
                return copy.deepcopy(result)
        return {"Items": copy.deepcopy(list(self.rows.values()))}

    def query(self, **kwargs) -> dict:
        self.operation_log.append((self.name, "query", copy.deepcopy(kwargs), None))
        return {"Items": copy.deepcopy(list(self.rows.values()))}


@pytest.fixture(autouse=True)
def forbid_network(monkeypatch):
    def fail_network(*_args, **_kwargs):
        raise AssertionError("Unexpected network access in an offline backend test")

    monkeypatch.setattr(socket.socket, "connect", fail_network)
    monkeypatch.setattr(socket.socket, "connect_ex", fail_network)
    monkeypatch.setattr(socket, "create_connection", fail_network)


@pytest.fixture
def db(monkeypatch):
    operation_log: list[tuple] = []
    tables = {
        table_name: FakeTable(table_name, operation_log)
        for table_name in TABLE_NAMES.values()
    }

    monkeypatch.setenv("LOTS_TABLE", TABLE_NAMES["lots"])
    monkeypatch.setenv("NEEDS_TABLE", TABLE_NAMES["needs"])
    monkeypatch.setenv("CLAIMS_TABLE", TABLE_NAMES["claims"])
    monkeypatch.setenv("USERS_TABLE", TABLE_NAMES["users"])

    client = boto3.client(
        "dynamodb",
        region_name="us-east-1",
        aws_access_key_id="offline-test",
        aws_secret_access_key="offline-test",
        config=Config(retries={"max_attempts": 0}),
    )
    stubber = Stubber(client)
    stubber.activate()

    transaction_hooks = []
    original_transact_write = api.transact_write
    database = SimpleNamespace(
        tables=tables,
        operation_log=operation_log,
        client=client,
        stubber=stubber,
        transaction_hooks=transaction_hooks,
    )

    def transact_with_hooks(items):
        result = original_transact_write(items)
        for hook in transaction_hooks:
            hook(items)
        return result

    tx_spy = Mock(side_effect=transact_with_hooks)
    database.tx_spy = tx_spy
    monkeypatch.setattr(api, "get_table", lambda name: tables[name])
    monkeypatch.setattr(api, "_get_dynamodb_client", lambda: client)
    monkeypatch.setattr(api, "transact_write", tx_spy)

    try:
        yield database
        stubber.assert_no_pending_responses()
    finally:
        stubber.deactivate()
        client.close()


def event_for(
    user: dict,
    body: dict | None = None,
    path_id: str | None = None,
    headers: dict | None = None,
) -> dict:
    event = {
        "requestContext": {"authorizer": {"lambda": copy.deepcopy(user)}},
        "body": json.dumps(body) if body is not None else "",
    }
    if path_id is not None:
        event["pathParameters"] = {"id": path_id}
    if headers is not None:
        event["headers"] = copy.deepcopy(headers)
    return event


def response_body(response: dict) -> dict | list:
    return json.loads(response["body"])


def make_lot(**changes) -> dict:
    row = {
        "id": "lot-1",
        "pointId": "point-1",
        "pointName": "Point One",
        "address": "1 Sample Road",
        "phone": "9000000002",
        "item": "jacket",
        "size": "adult-M",
        "available": 6,
        "version": 1,
    }
    row.update(changes)
    return row


def make_need(**changes) -> dict:
    row = {
        "id": "need-1",
        "shelterId": "shelter-1",
        "shelterName": "Shelter One",
        "item": "jacket",
        "size": "adult-M",
        "requested": 6,
        "committed": 0,
        "status": "OPEN",
        "version": 1,
    }
    row.update(changes)
    return row


def make_claim(**changes) -> dict:
    row = {
        "id": "claim-1",
        "lotId": "lot-1",
        "needId": "need-1",
        "volunteerId": "vol-1",
        "volunteerName": "Volunteer One",
        "volunteerPhone": "9000000001",
        "qty": 2,
        "status": "CLAIMED",
        "createdAt": "2026-01-01T00:00:00+00:00",
        "expiresAt": 2_000_000_000,
        "version": 1,
    }
    row.update(changes)
    return row


def queue_success(db) -> None:
    db.stubber.add_response("transact_write_items", {})


def queue_conflict(db) -> None:
    db.stubber.add_client_error(
        "transact_write_items",
        service_error_code="TransactionCanceledException",
        service_message="Conditional transaction failed",
        http_status_code=400,
    )


def apply_transaction_state(db, items: list[dict]) -> None:
    for action in items:
        update = action.get("Update")
        put = action.get("Put")
        if not update and not put:
            continue
        if put:
            row = {}
            for name, value in put["Item"].items():
                if "S" in value:
                    row[name] = value["S"]
                elif "N" in value:
                    row[name] = int(value["N"])
            db.tables[put["TableName"]].put(row)
            continue
        table = db.tables[update["TableName"]]
        claim_id = update["Key"]["id"]["S"]
        row = table.rows[claim_id]
        values = update.get("ExpressionAttributeValues", {})
        expression = update["UpdateExpression"]

        for status_key in (":expired", ":picked_up", ":new_st"):
            if status_key in values and "status" in str(update.get("ExpressionAttributeNames", {})):
                row["status"] = values[status_key]["S"]
                break

        if "needId = :new_need" in expression:
            row["needId"] = values[":new_need"]["S"]
        if "#expires = :expiry" in expression:
            row["expiresAt"] = int(values[":expiry"]["N"])
        if "available = available + :d" in expression:
            row["available"] += int(values[":d"]["N"])
        if "available = available - :q" in expression:
            row["available"] -= int(values[":q"]["N"])
        if "committed = committed - :q" in expression:
            row["committed"] -= int(values[":q"]["N"])
        if "committed = committed + :q" in expression:
            row["committed"] += int(values[":q"]["N"])
        if "requested = :new_req" in expression:
            row["requested"] = int(values[":new_req"]["N"])
        row["version"] = int(row.get("version", 1)) + 1
