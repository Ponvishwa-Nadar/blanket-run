import base64
import json
import os
import sys

BACKEND_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "backend"))
if BACKEND_DIR not in sys.path:
    sys.path.insert(0, BACKEND_DIR)

import api  # noqa: E402


def test_password_hashing() -> None:
    salt1, hash1 = api.hash_password("winter-demo-123")
    salt2, hash2 = api.hash_password("winter-demo-123")

    assert salt1 != salt2, "Salts should be unique per call"
    assert hash1 != hash2, "Hashes should differ with different salts"
    assert api.verify_password("winter-demo-123", salt1, hash1) is True
    assert api.verify_password("wrong-password", salt1, hash1) is False
    assert api.verify_password("winter-demo-123", "", hash1) is False
    print("PASS: password hashing and verification")


def test_jwt_sign_and_verify() -> None:
    secret = "test-secret-key-for-local-runs-only"
    claims = {
        "email": "rahul@blanketrun.demo",
        "name": "Rahul",
        "phone": "98000-00301",
        "role": "volunteer",
        "entityId": "vol-rahul",
    }
    token = api.sign_token(claims, secret)
    decoded = api.verify_token(token, secret)
    assert decoded["email"] == claims["email"]
    assert decoded["role"] == "volunteer"
    assert decoded["entityId"] == "vol-rahul"
    assert decoded["exp"] > 0

    # Wrong secret must fail
    try:
        api.verify_token(token, "wrong-secret")
        raise AssertionError("Expected wrong secret to fail")
    except ValueError:
        pass

    # Tampered payload must fail
    h, p, s = token.split(".")
    tampered_payload = base64.urlsafe_b64encode(
        json.dumps({**decoded, "role": "point"}).encode("utf-8")
    ).rstrip(b"=").decode("ascii")
    try:
        api.verify_token(f"{h}.{tampered_payload}.{s}", secret)
        raise AssertionError("Expected tampered token to fail")
    except ValueError:
        pass

    # alg=none must fail
    none_header = base64.urlsafe_b64encode(
        json.dumps({"alg": "none", "typ": "JWT"}).encode("utf-8")
    ).rstrip(b"=").decode("ascii")
    try:
        api.verify_token(f"{none_header}.{p}.", secret)
        raise AssertionError("Expected alg=none token to fail")
    except ValueError:
        pass

    # Expired token must fail
    expired = api.sign_token(claims, secret, ttl_seconds=-5)
    try:
        api.verify_token(expired, secret)
        raise AssertionError("Expected expired token to fail")
    except ValueError:
        pass

    print("PASS: JWT sign, verify, tamper, alg check, and expiry")


def test_authorizer_and_login() -> None:
    secret = "test-secret-key-for-local-runs-only"
    salt, password_hash = api.hash_password("demo-pass")
    fake_users = {
        "rahul@blanketrun.demo": {
            "email": "rahul@blanketrun.demo",
            "name": "Rahul",
            "phone": "98000-00301",
            "role": "volunteer",
            "entityId": "vol-rahul",
            "salt": salt,
            "passwordHash": password_hash,
        }
    }

    class FakeTable:
        def get_item(self, Key, ConsistentRead=False):
            return {"Item": fake_users.get(Key["email"])}

    orig_secret = api.get_jwt_secret
    orig_get_table = api.get_table
    orig_users_env = os.environ.get("USERS_TABLE")

    try:
        api.get_jwt_secret = lambda: secret
        api.get_table = lambda _name: FakeTable()
        os.environ["USERS_TABLE"] = "fake-users"

        # Valid login
        login_res = api.handler(
            {
                "routeKey": "POST /auth/login",
                "body": json.dumps({"email": "rahul@blanketrun.demo", "password": "demo-pass"}),
            },
            None,
        )
        assert login_res["statusCode"] == 200
        login_body = json.loads(login_res["body"])
        assert login_body["user"]["entityId"] == "vol-rahul"
        token = login_body["token"]

        # Bad password
        bad_login = api.handler(
            {
                "routeKey": "POST /auth/login",
                "body": json.dumps({"email": "rahul@blanketrun.demo", "password": "nope"}),
            },
            None,
        )
        assert bad_login["statusCode"] == 401

        # Valid authorizer
        auth_ok = api.handler(
            {
                "type": "REQUEST",
                "headers": {"authorization": f"Bearer {token}"},
            },
            None,
        )
        assert auth_ok["isAuthorized"] is True
        assert auth_ok["context"]["role"] == "volunteer"
        assert auth_ok["context"]["entityId"] == "vol-rahul"

        # Missing token authorizer
        auth_fail = api.handler({"type": "REQUEST", "headers": {}}, None)
        assert auth_fail == {"isAuthorized": False}

        # Missing authorizer context on protected route -> 403
        no_ctx = api.handler({"routeKey": "GET /available"}, None)
        assert no_ctx["statusCode"] == 403

        # Unknown route -> 404
        not_found = api.handler({"routeKey": "GET /does-not-exist"}, None)
        assert not_found["statusCode"] == 404

        print("PASS: login route and REQUEST authorizer")
    finally:
        api.get_jwt_secret = orig_secret
        api.get_table = orig_get_table
        if orig_users_env is None:
            os.environ.pop("USERS_TABLE", None)
        else:
            os.environ["USERS_TABLE"] = orig_users_env


if __name__ == "__main__":
    test_password_hashing()
    test_jwt_sign_and_verify()
    test_authorizer_and_login()
    print("ALL LOCAL AUTH TESTS PASSED")

