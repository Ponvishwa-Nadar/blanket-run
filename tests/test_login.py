import json

import api
import pytest
from conftest import response_body

LOGIN_ROUTE = "POST /auth/login"
PASSWORD = "offline-login-test-password"
JWT_SECRET = "offline-login-test-secret"


class LoginTable:
    def __init__(self, users):
        self.users = users
        self.lookups = []

    def get_item(self, Key, ConsistentRead=False):
        self.lookups.append((Key, ConsistentRead))
        user = self.users.get(Key["email"])
        return {"Item": user} if user else {}


def make_user(email, role, entity_id):
    salt, password_hash = api.hash_password(PASSWORD)
    return {
        "email": email,
        "name": "Offline Test User",
        "phone": "9000000000",
        "role": role,
        "entityId": entity_id,
        "salt": salt,
        "passwordHash": password_hash,
    }


def configure_login(monkeypatch, users):
    table = LoginTable(users)
    monkeypatch.setenv("USERS_TABLE", "offline-users")
    monkeypatch.setattr(api, "get_table", lambda _name: table)
    monkeypatch.setattr(api, "get_jwt_secret", lambda: JWT_SECRET)
    return table


def login_event(email, password):
    return {
        "routeKey": LOGIN_ROUTE,
        "body": json.dumps({"email": email, "password": password}),
    }


@pytest.mark.parametrize(
    ("email", "role", "entity_id"),
    [
        ("volunteer@example.test", "volunteer", "volunteer-1"),
        ("point@example.test", "point", "point-1"),
        ("shelter@example.test", "shelter", "shelter-1"),
    ],
)
def test_login_returns_role_session_contract(monkeypatch, email, role, entity_id):
    table = configure_login(monkeypatch, {email: make_user(email, role, entity_id)})

    result = api.handler(login_event(f"  {email.upper()}  ", PASSWORD), None)

    assert result["statusCode"] == 200
    body = response_body(result)
    assert set(body) == {"token", "user"}
    assert body["user"] == {
        "email": email,
        "name": "Offline Test User",
        "phone": "9000000000",
        "role": role,
        "entityId": entity_id,
    }
    assert api.verify_token(body["token"], JWT_SECRET)["role"] == role
    assert table.lookups == [({"email": email}, True)]


@pytest.mark.parametrize(
    ("email", "password"),
    [
        ("volunteer@example.test", "wrong-password"),
        ("unknown@example.test", PASSWORD),
    ],
)
def test_login_rejects_bad_credentials_without_disclosing_user_existence(
    monkeypatch, email, password
):
    known_email = "volunteer@example.test"
    configure_login(
        monkeypatch, {known_email: make_user(known_email, "volunteer", "volunteer-1")}
    )

    result = api.handler(login_event(email, password), None)

    assert result["statusCode"] == 401
    assert response_body(result) == {"error": "Invalid email or password."}


@pytest.mark.parametrize(
    "credentials",
    [
        {"email": "", "password": ""},
        {"email": "volunteer@example.test", "password": ""},
        {"password": PASSWORD},
    ],
)
def test_login_rejects_empty_or_incomplete_credentials(monkeypatch, credentials):
    configure_login(monkeypatch, {})
    event = {"routeKey": LOGIN_ROUTE, "body": json.dumps(credentials)}

    result = api.handler(event, None)

    assert result["statusCode"] == 400
    assert response_body(result) == {"error": "Email and password are required."}


def test_login_rejects_malformed_json(monkeypatch):
    configure_login(monkeypatch, {})

    result = api.handler({"routeKey": LOGIN_ROUTE, "body": "not-json"}, None)

    assert result["statusCode"] == 400
    assert response_body(result) == {"error": "Invalid JSON body."}
