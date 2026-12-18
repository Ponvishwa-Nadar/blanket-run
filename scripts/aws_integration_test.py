"""Explicitly gated live API checks for a disposable, freshly seeded deployment."""

import argparse
import concurrent.futures
import json
import os
import re
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from typing import Any


class LiveTestFailure(Exception):
    pass


class ApiClient:
    def __init__(self, base_url: str):
        self.base_url = base_url.rstrip("/")

    def request(
        self,
        method: str,
        path: str,
        token: str | None = None,
        payload: dict | None = None,
        idempotency_key: str | None = None,
    ) -> tuple[int, Any]:
        headers = {"Accept": "application/json"}
        if token:
            headers["Authorization"] = f"Bearer {token}"
        if idempotency_key:
            headers["Idempotency-Key"] = idempotency_key
        data = None
        if payload is not None:
            headers["Content-Type"] = "application/json"
            data = json.dumps(payload).encode("utf-8")

        request = urllib.request.Request(
            f"{self.base_url}{path}",
            data=data,
            headers=headers,
            method=method,
        )
        try:
            with urllib.request.urlopen(request, timeout=20) as response:
                status = response.status
                raw = response.read()
        except urllib.error.HTTPError as error:
            status = error.code
            raw = error.read()
        except (urllib.error.URLError, TimeoutError, OSError) as error:
            raise LiveTestFailure(
                f"{method} {path} failed to reach the configured API."
            ) from error

        if not raw:
            return status, None
        try:
            return status, json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            return status, None


EMAIL_ENV = {
    "volunteer_a": "AWS_TEST_VOLUNTEER_A_EMAIL",
    "volunteer_b": "AWS_TEST_VOLUNTEER_B_EMAIL",
    "point_a": "AWS_TEST_POINT_A_EMAIL",
    "point_b": "AWS_TEST_POINT_B_EMAIL",
    "shelter_a": "AWS_TEST_SHELTER_A_EMAIL",
    "shelter_b": "AWS_TEST_SHELTER_B_EMAIL",
    "shelter_c": "AWS_TEST_SHELTER_C_EMAIL",
}

ROLE_BY_ACCOUNT = {
    "volunteer_a": "volunteer",
    "volunteer_b": "volunteer",
    "point_a": "point",
    "point_b": "point",
    "shelter_a": "shelter",
    "shelter_b": "shelter",
    "shelter_c": "shelter",
}

FIXTURE_DEFAULTS = {
    "jacket_lot": ("AWS_TEST_JACKET_LOT_ID", "lot-2"),
    "jacket_need": ("AWS_TEST_JACKET_NEED_ID", "need-3"),
    "blanket_lot_a": ("AWS_TEST_BLANKET_LOT_A_ID", "lot-1"),
    "blanket_lot_b": ("AWS_TEST_BLANKET_LOT_B_ID", "lot-3"),
    "shared_blanket_need": ("AWS_TEST_SHARED_BLANKET_NEED_ID", "need-2"),
    "reroute_source_need": ("AWS_TEST_REROUTE_SOURCE_NEED_ID", "need-4"),
    "return_source_need": ("AWS_TEST_RETURN_SOURCE_NEED_ID", "need-5"),
}


def require(condition: bool, message: str) -> None:
    if not condition:
        raise LiveTestFailure(message)


def require_status(result: tuple[int, Any], expected: int, operation: str) -> Any:
    status, body = result
    require(status == expected, f"{operation}: expected HTTP {expected}, got {status}.")
    return body


def parse_target_url(value: str) -> str:
    parsed = urllib.parse.urlsplit(value)
    require(
        parsed.scheme == "https"
        or (parsed.scheme == "http" and parsed.hostname in ("localhost", "127.0.0.1")),
        "The API target must use HTTPS (HTTP is allowed only for localhost).",
    )
    require(
        bool(parsed.hostname) and not parsed.username and not parsed.password
        and not parsed.query and not parsed.fragment,
        "The API target must be a base URL without embedded credentials or query data.",
    )
    return value.rstrip("/")


def load_fixtures() -> dict[str, str]:
    return {
        key: os.environ.get(variable, default).strip()
        for key, (variable, default) in FIXTURE_DEFAULTS.items()
    }


class IntegrationSuite:
    def __init__(self, client: ApiClient, password: str, fixture_ids: dict[str, str]):
        self.client = client
        self.password = password
        self.fixture_ids = fixture_ids
        self.accounts: dict[str, dict] = {}

    def login(self, account_name: str, password: str | None = None) -> dict:
        email = os.environ[EMAIL_ENV[account_name]].strip()
        status, body = self.client.request(
            "POST",
            "/auth/login",
            payload={"email": email, "password": password or self.password},
        )
        require_status((status, body), 200, f"Login for {account_name}")
        require(isinstance(body, dict), f"Login for {account_name} returned invalid JSON.")
        user = body.get("user")
        token = body.get("token")
        require(
            isinstance(user, dict)
            and user.get("role") == ROLE_BY_ACCOUNT[account_name]
            and isinstance(token, str)
            and bool(token),
            f"Login for {account_name} returned an unexpected role or token.",
        )
        account = {"email": email, "user": user, "token": token}
        self.accounts[account_name] = account
        return account

    def run_authentication(self, full: bool) -> None:
        account_names = list(EMAIL_ENV) if full else [
            "volunteer_a",
            "point_a",
            "shelter_a",
        ]
        for account_name in account_names:
            self.login(account_name)
        status, _ = self.client.request(
            "POST",
            "/auth/login",
            payload={
                "email": self.accounts["volunteer_a"]["email"],
                "password": self.password + "-invalid",
            },
        )
        require(status == 401, f"Invalid credentials should return HTTP 401, got {status}.")
        print("PASS: role logins and invalid credentials")

    def get_point(self, account_name: str) -> dict:
        status, body = self.client.request(
            "GET", "/point", token=self.accounts[account_name]["token"]
        )
        require_status((status, body), 200, f"Collection point dashboard ({account_name})")
        require(isinstance(body, dict), "Collection point dashboard returned invalid JSON.")
        return body

    def get_shelter(self, account_name: str) -> dict:
        status, body = self.client.request(
            "GET", "/shelter", token=self.accounts[account_name]["token"]
        )
        require_status((status, body), 200, f"Shelter dashboard ({account_name})")
        require(isinstance(body, dict), "Shelter dashboard returned invalid JSON.")
        return body

    @staticmethod
    def find(items: list[dict], item_id: str, kind: str) -> dict:
        found = next((item for item in items if item.get("id") == item_id), None)
        require(found is not None, f"Prepared {kind} {item_id!r} is missing from its dashboard.")
        return found

    def preflight(self) -> None:
        point_a = self.get_point("point_a")
        point_b = self.get_point("point_b")
        shelter_a = self.get_shelter("shelter_a")
        shelter_b = self.get_shelter("shelter_b")
        shelter_c = self.get_shelter("shelter_c")
        require(
            point_a["point"]["id"] != point_b["point"]["id"],
            "The two collection-point accounts must represent different points.",
        )
        require(
            len({shelter_a["shelter"]["id"], shelter_b["shelter"]["id"], shelter_c["shelter"]["id"]}) == 3,
            "The three shelter accounts must represent different shelters.",
        )

        jacket_lot = self.find(point_a["lots"], self.fixture_ids["jacket_lot"], "jacket lot")
        jacket_need = self.find(shelter_b["needs"], self.fixture_ids["jacket_need"], "jacket need")
        blanket_lot_a = self.find(
            point_a["lots"], self.fixture_ids["blanket_lot_a"], "first blanket lot"
        )
        blanket_lot_b = self.find(
            point_b["lots"], self.fixture_ids["blanket_lot_b"], "second blanket lot"
        )
        shared_need = self.find(
            shelter_a["needs"], self.fixture_ids["shared_blanket_need"], "shared blanket need"
        )
        reroute_need = self.find(
            shelter_b["needs"], self.fixture_ids["reroute_source_need"], "reroute source need"
        )
        return_need = self.find(
            shelter_c["needs"], self.fixture_ids["return_source_need"], "return source need"
        )

        require(
            jacket_lot.get("item") == "jacket"
            and jacket_lot.get("size") == "adult-M"
            and int(jacket_lot.get("available", 0)) == 6
            and jacket_need.get("item") == "jacket"
            and jacket_need.get("size") == "adult-M"
            and int(jacket_need.get("requested", 0)) == 6
            and int(jacket_need.get("committed", 0)) == 0
            and jacket_need.get("status") == "OPEN",
            "Jacket race fixtures are not pristine; use freshly prepared isolated test data.",
        )
        require(
            blanket_lot_a.get("item") == "blanket"
            and blanket_lot_a.get("size") == "one-size"
            and int(blanket_lot_a.get("available", 0)) >= 8
            and blanket_lot_b.get("item") == "blanket"
            and blanket_lot_b.get("size") == "one-size"
            and int(blanket_lot_b.get("available", 0)) >= 8,
            "Blanket race fixtures need at least eight available items at each point.",
        )
        for need, label in (
            (shared_need, "shared blanket"),
            (reroute_need, "reroute source"),
            (return_need, "return source"),
        ):
            require(
                need.get("item") == "blanket"
                and need.get("size") == "one-size"
                and need.get("status") == "OPEN"
                and int(need.get("committed", 0)) == 0,
                f"The {label} fixture must be an open, uncommitted blanket need.",
            )
        require(
            int(shared_need.get("requested", 0)) >= 4
            and int(reroute_need.get("requested", 0)) >= 2
            and int(return_need.get("requested", 0)) >= 2,
            "Prepared blanket needs do not have sufficient requested quantity.",
        )

        target_lot_ids = {
            self.fixture_ids["jacket_lot"],
            self.fixture_ids["blanket_lot_a"],
            self.fixture_ids["blanket_lot_b"],
        }
        existing_claims = point_a.get("claims", []) + point_b.get("claims", [])
        require(
            not any(claim.get("lotId") in target_lot_ids for claim in existing_claims),
            "Test lots already have claim history; use a fresh isolated fixture.",
        )
        require(
            len(
                {
                    point_a["point"]["id"],
                    point_b["point"]["id"],
                    shelter_a["shelter"]["id"],
                    shelter_b["shelter"]["id"],
                    shelter_c["shelter"]["id"],
                }
            ) == 5,
            "Prepared role accounts do not map to five distinct entities.",
        )
        print("PASS: fresh isolated fixture preflight")

    def run_creation_paths(self) -> None:
        point = self.get_point("point_a")
        shelter = self.get_shelter("shelter_c")
        stock_cases = (("jacket", "child", 5), ("jacket", "adult-S", 4))
        need_cases = (("jacket", "child", 5), ("jacket", "adult-S", 4))

        for item, size, _ in stock_cases:
            require(
                not any(
                    lot.get("item") == item and lot.get("size") == size
                    for lot in point.get("lots", [])
                ),
                f"New-stock fixture {item}/{size} already exists at the test point.",
            )
        for item, size, _ in need_cases:
            require(
                not any(
                    need.get("item") == item and need.get("size") == size
                    for need in shelter.get("needs", [])
                ),
                f"New-need fixture {item}/{size} already exists at the test shelter.",
            )

        for item, size, qty in stock_cases:
            status, body = self.client.request(
                "POST",
                "/stock",
                token=self.accounts["point_a"]["token"],
                payload={"item": item, "size": size, "qty": qty},
            )
            result = require_status((status, body), 200, f"Create {item}/{size} stock")
            require(
                isinstance(result, dict)
                and isinstance(result.get("id"), str)
                and result.get("available") == qty,
                f"Create {item}/{size} stock returned an unexpected response.",
            )
            persisted = self.find(
                self.get_point("point_a")["lots"], result["id"], "new stock lot"
            )
            require(
                persisted.get("item") == item
                and persisted.get("size") == size
                and int(persisted.get("available", 0)) == qty,
                f"Created {item}/{size} stock did not persist its expected values.",
            )

        for item, size, qty in need_cases:
            status, body = self.client.request(
                "POST",
                "/needs",
                token=self.accounts["shelter_c"]["token"],
                payload={"item": item, "size": size, "qty": qty},
            )
            result = require_status((status, body), 200, f"Create {item}/{size} need")
            require(
                isinstance(result, dict)
                and isinstance(result.get("id"), str)
                and result.get("requested") == qty
                and result.get("committed") == 0
                and result.get("status") == "OPEN",
                f"Create {item}/{size} need returned an unexpected response.",
            )
            persisted = self.find(
                self.get_shelter("shelter_c")["needs"], result["id"], "new need"
            )
            require(
                persisted.get("item") == item
                and persisted.get("size") == size
                and int(persisted.get("requested", 0)) == qty
                and int(persisted.get("committed", 0)) == 0
                and persisted.get("status") == "OPEN",
                f"Created {item}/{size} need did not persist its expected values.",
            )

        print("PASS: new jacket/blanket stock lots and shelter needs persist")

    def counters(self, lot_id: str, need_id: str, point_account: str, shelter_account: str) -> dict:
        point = self.get_point(point_account)
        shelter = self.get_shelter(shelter_account)
        lot = self.find(point["lots"], lot_id, "lot")
        need = self.find(shelter["needs"], need_id, "need")
        return {
            "available": int(lot["available"]),
            "requested": int(need["requested"]),
            "committed": int(need["committed"]),
            "need_status": need["status"],
        }

    def expect_counters(self, actual: dict, available: int, committed: int, message: str) -> None:
        require(
            actual["available"] == available and actual["committed"] == committed,
            f"{message}: expected available={available}, committed={committed}; "
            f"got available={actual['available']}, committed={actual['committed']}.",
        )

    def post_claim(
        self,
        account_name: str,
        lot_id: str,
        need_id: str,
        qty: int,
        key: str | None = None,
    ) -> tuple[int, object]:
        return self.client.request(
            "POST",
            "/claims",
            token=self.accounts[account_name]["token"],
            payload={"lotId": lot_id, "needId": need_id, "qty": qty},
            idempotency_key=key,
        )

    def cancel_claim(self, account_name: str, claim_id: str) -> tuple[int, object]:
        return self.client.request(
            "POST",
            f"/claims/{urllib.parse.quote(claim_id, safe='')}/cancel",
            token=self.accounts[account_name]["token"],
        )

    def claim_history(self, account_name: str) -> list[dict]:
        status, history = self.client.request(
            "GET", "/my-claims", token=self.accounts[account_name]["token"]
        )
        require_status((status, history), 200, f"Claim history ({account_name})")
        require(isinstance(history, list), "Volunteer claim history returned invalid JSON.")
        return history

    def concurrent_claims(
        self, requests: list[tuple[str, str, str, int, str]]
    ) -> list[tuple[str, str, int, Any]]:
        barrier = threading.Barrier(len(requests))

        def send(account_name: str, lot_id: str, need_id: str, qty: int, key: str):
            barrier.wait(timeout=15)
            status, body = self.post_claim(account_name, lot_id, need_id, qty, key)
            return account_name, key, status, body

        with concurrent.futures.ThreadPoolExecutor(max_workers=len(requests)) as pool:
            futures = [
                pool.submit(send, account, lot, need, qty, key)
                for account, lot, need, qty, key in requests
            ]
            return [future.result() for future in futures]

    def run_stock_race(self, keep_and_deliver: bool) -> None:
        lot_id = self.fixture_ids["jacket_lot"]
        need_id = self.fixture_ids["jacket_need"]
        baseline = self.counters(lot_id, need_id, "point_a", "shelter_b")
        require(
            baseline["available"] == 6
            and baseline["requested"] == 6
            and baseline["committed"] == 0
            and baseline["need_status"] == "OPEN",
            "The jacket race no longer has exactly six free units and six open demand.",
        )
        prior_claim_ids = {
            account: {item["id"] for item in self.claim_history(account)}
            for account in ("volunteer_a", "volunteer_b")
        }
        key_a, key_b = uuid.uuid4().hex, uuid.uuid4().hex
        results = self.concurrent_claims(
            [
                ("volunteer_a", lot_id, need_id, 6, key_a),
                ("volunteer_b", lot_id, need_id, 6, key_b),
            ]
        )
        winners = [result for result in results if result[2] == 200]
        losers = [result for result in results if result[2] == 409]
        require(
            len(winners) == 1 and len(losers) == 1,
            "The jacket race must produce exactly one HTTP 200 and one HTTP 409.",
        )
        winner = winners[0]
        require(isinstance(winner[3], dict), "Winning claim returned invalid JSON.")
        claim_id = winner[3].get("id")
        require(isinstance(claim_id, str) and bool(claim_id), "Winning claim omitted its ID.")
        require(
            winner[3].get("lotId") == lot_id
            and winner[3].get("needId") == need_id
            and winner[3].get("qty") == 6
            and winner[3].get("status") == "CLAIMED",
            "Winning response does not match the reserved jacket quantity and resources.",
        )
        winner_history = self.claim_history(winner[0])
        winner_record = self.find(winner_history, claim_id, "race claim")
        require(
            winner_record.get("qty") == 6
            and winner_record.get("lotId") == lot_id
            and winner_record.get("needId") == need_id
            and winner_record.get("status") == "CLAIMED",
            "Stored race claim quantity or resource IDs do not match the request.",
        )
        loser_name = losers[0][0]
        loser_history = self.claim_history(loser_name)
        require(
            {item["id"] for item in loser_history} == prior_claim_ids[loser_name],
            "The losing stock request unexpectedly persisted a claim record.",
        )
        state = self.counters(lot_id, need_id, "point_a", "shelter_b")
        self.expect_counters(
            state,
            baseline["available"] - 6,
            baseline["committed"] + 6,
            "Stock race transaction",
        )

        if keep_and_deliver:
            replay = require_status(
                self.post_claim(winner[0], lot_id, need_id, 6, winner[1]),
                200,
                "Retry after successful reservation",
            )
            require(
                isinstance(replay, dict)
                and replay.get("id") == claim_id
                and replay.get("idempotentReplay") is True,
                "A successful claim retry must return the same idempotent result.",
            )

            for changed in (
                {"lotId": self.fixture_ids["blanket_lot_a"], "needId": need_id, "qty": 6},
                {"lotId": lot_id, "needId": self.fixture_ids["reroute_source_need"], "qty": 6},
                {"lotId": lot_id, "needId": need_id, "qty": 5},
            ):
                status, _ = self.client.request(
                    "POST",
                    "/claims",
                    token=self.accounts[winner[0]]["token"],
                    payload=changed,
                    idempotency_key=winner[1],
                )
                require(status == 409, "Reusing a key with a changed payload must return HTTP 409.")

            unauthorized = self.cancel_claim("volunteer_b" if winner[0] == "volunteer_a" else "volunteer_a", claim_id)
            require(unauthorized[0] == 403, "Cross-volunteer claim cancellation must return HTTP 403.")
            point_other = self.client.request(
                "POST",
                f"/claims/{urllib.parse.quote(claim_id, safe='')}/picked-up",
                token=self.accounts["point_b"]["token"],
            )
            require(point_other[0] == 403, "Cross-point pickup must return HTTP 403.")
            shelter_other = self.client.request(
                "POST",
                f"/claims/{urllib.parse.quote(claim_id, safe='')}/delivered",
                token=self.accounts["shelter_a"]["token"],
            )
            require(shelter_other[0] == 403, "Cross-shelter delivery must return HTTP 403.")

            pickup = self.client.request(
                "POST",
                f"/claims/{urllib.parse.quote(claim_id, safe='')}/picked-up",
                token=self.accounts["point_a"]["token"],
            )
            require_status(pickup, 200, "Pickup before expiration")
            delivery = self.client.request(
                "POST",
                f"/claims/{urllib.parse.quote(claim_id, safe='')}/delivered",
                token=self.accounts["shelter_b"]["token"],
            )
            require_status(delivery, 200, "Normal delivery")
            final = self.counters(lot_id, need_id, "point_a", "shelter_b")
            self.expect_counters(
                final,
                baseline["available"] - 6,
                baseline["committed"] + 6,
                "Delivered reservation",
            )
            print("PASS: competing stock claims, replay, authorization, pickup, and delivery")
        else:
            require_status(self.cancel_claim(winner[0], claim_id), 200, "Restore race fixture")
            restored = self.counters(lot_id, need_id, "point_a", "shelter_b")
            self.expect_counters(
                restored,
                baseline["available"],
                baseline["committed"],
                "Cancelled race fixture",
            )
            print("PASS: competing stock claims; winning reservation cancelled and counters restored")

    def run_demand_race(self) -> None:
        lot_a = self.fixture_ids["blanket_lot_a"]
        lot_b = self.fixture_ids["blanket_lot_b"]
        need_id = self.fixture_ids["shared_blanket_need"]
        before_a = self.counters(lot_a, need_id, "point_a", "shelter_a")
        before_b = self.counters(lot_b, need_id, "point_b", "shelter_a")
        remaining = before_a["requested"] - before_a["committed"]
        qty = remaining // 2 + 1
        require(
            qty <= remaining
            and qty <= before_a["available"]
            and qty <= before_b["available"]
            and qty * 2 > remaining,
            "The two-lot demand race needs enough stock at both points and shared demand "
            "smaller than the combined requests.",
        )
        prior_claim_ids = {
            account: {item["id"] for item in self.claim_history(account)}
            for account in ("volunteer_a", "volunteer_b")
        }
        results = self.concurrent_claims(
            [
                ("volunteer_a", lot_a, need_id, qty, uuid.uuid4().hex),
                ("volunteer_b", lot_b, need_id, qty, uuid.uuid4().hex),
            ]
        )
        winners = [result for result in results if result[2] == 200]
        losers = [result for result in results if result[2] == 409]
        require(
            len(winners) == 1 and len(losers) == 1,
            "Two lots competing for limited demand must produce one success and one conflict.",
        )
        winner = winners[0]
        require(isinstance(winner[3], dict), "Demand race winner returned invalid JSON.")
        claim_id = winner[3].get("id")
        require(
            isinstance(claim_id, str)
            and winner[3].get("lotId")
            == (lot_a if winner[0] == "volunteer_a" else lot_b)
            and winner[3].get("needId") == need_id
            and winner[3].get("qty") == qty,
            "Demand-race claim record does not match its winning request.",
        )
        winner_history = self.claim_history(winner[0])
        winner_record = self.find(winner_history, claim_id, "demand-race claim")
        require(
            winner_record.get("qty") == qty
            and winner_record.get("needId") == need_id
            and winner_record.get("lotId")
            == (lot_a if winner[0] == "volunteer_a" else lot_b),
            "Persisted demand-race claim quantity or resource IDs are incorrect.",
        )
        loser_name = losers[0][0]
        loser_history = self.claim_history(loser_name)
        require(
            {item["id"] for item in loser_history} == prior_claim_ids[loser_name],
            "The losing demand request unexpectedly persisted a claim record.",
        )
        state = self.counters(
            lot_a if winner[0] == "volunteer_a" else lot_b,
            need_id,
            "point_a" if winner[0] == "volunteer_a" else "point_b",
            "shelter_a",
        )
        self.expect_counters(
            state,
            (before_a if winner[0] == "volunteer_a" else before_b)["available"] - qty,
            before_a["committed"] + qty,
            "Demand race transaction",
        )
        require_status(self.cancel_claim(winner[0], claim_id), 200, "Cancel demand race winner")
        after_a = self.counters(lot_a, need_id, "point_a", "shelter_a")
        after_b = self.counters(lot_b, need_id, "point_b", "shelter_a")
        self.expect_counters(after_a, before_a["available"], before_a["committed"], "First lot restoration")
        self.expect_counters(after_b, before_b["available"], before_b["committed"], "Second lot restoration")
        print("PASS: two different lots compete for limited shared demand")

    def run_need_reduction(self) -> None:
        lot_id = self.fixture_ids["blanket_lot_a"]
        need_id = self.fixture_ids["shared_blanket_need"]
        before = self.counters(lot_id, need_id, "point_a", "shelter_a")
        qty = 3
        require(before["requested"] - before["committed"] >= qty, "Need lacks room for reduction fixture.")
        claim = require_status(
            self.post_claim("volunteer_a", lot_id, need_id, qty, uuid.uuid4().hex),
            200,
            "Create reservation for need reduction",
        )
        after_claim = self.counters(lot_id, need_id, "point_a", "shelter_a")
        self.expect_counters(
            after_claim,
            before["available"] - qty,
            before["committed"] + qty,
            "Pre-reduction reservation",
        )
        new_requested = before["committed"] + 1
        require(
            new_requested >= 1 and new_requested < after_claim["committed"],
            "Prepared need cannot exercise a reduction below uncollected commitment.",
        )
        status, _ = self.client.request(
            "POST",
            f"/needs/{urllib.parse.quote(need_id, safe='')}/quantity",
            token=self.accounts["shelter_a"]["token"],
            payload={"qty": new_requested},
        )
        require_status((status, _), 200, "Reduce need with an uncollected reservation")
        history_status, history = self.client.request(
            "GET", "/my-claims", token=self.accounts["volunteer_a"]["token"]
        )
        require_status((history_status, history), 200, "Read reduced claim history")
        current_claim = self.find(history, claim["id"], "reduced claim")
        require(current_claim.get("status") == "RELEASED", "Need reduction must release the uncollected claim.")
        reduced = self.counters(lot_id, need_id, "point_a", "shelter_a")
        self.expect_counters(
            reduced,
            before["available"],
            before["committed"],
            "Need reduction refund",
        )
        status, body = self.client.request(
            "POST",
            f"/needs/{urllib.parse.quote(need_id, safe='')}/quantity",
            token=self.accounts["shelter_a"]["token"],
            payload={"qty": before["requested"]},
        )
        require_status((status, body), 200, "Restore shared need quantity")
        print("PASS: need reduction releases an uncollected reservation atomically")

    def run_idempotency(self) -> None:
        lot_id = self.fixture_ids["blanket_lot_a"]
        need_id = self.fixture_ids["shared_blanket_need"]
        baseline = self.counters(lot_id, need_id, "point_a", "shelter_a")

        shared_key = uuid.uuid4().hex
        duplicates = self.concurrent_claims(
            [
                ("volunteer_a", lot_id, need_id, 1, shared_key),
                ("volunteer_a", lot_id, need_id, 1, shared_key),
            ]
        )
        require(
            all(result[2] == 200 for result in duplicates)
            and all(isinstance(result[3], dict) for result in duplicates)
            and len({result[3].get("id") for result in duplicates if isinstance(result[3], dict)}) == 1
            and any(result[3].get("idempotentReplay") is True for result in duplicates),
            "Concurrent identical keyed requests must resolve to one replayable claim.",
        )
        claim_id = duplicates[0][3]["id"]
        history = self.claim_history("volunteer_a")
        require(
            sum(item.get("id") == claim_id for item in history) == 1,
            "Concurrent same-key requests must persist exactly one claim record.",
        )
        after_one = self.counters(lot_id, need_id, "point_a", "shelter_a")
        self.expect_counters(after_one, baseline["available"] - 1, baseline["committed"] + 1, "Identical keyed requests")

        for changed in (
            {"lotId": self.fixture_ids["blanket_lot_b"], "needId": need_id, "qty": 1},
            {"lotId": lot_id, "needId": self.fixture_ids["reroute_source_need"], "qty": 1},
            {"lotId": lot_id, "needId": need_id, "qty": 2},
        ):
            status, _ = self.client.request(
                "POST",
                "/claims",
                token=self.accounts["volunteer_a"]["token"],
                payload=changed,
                idempotency_key=shared_key,
            )
            require(status == 409, "A changed idempotency payload must return HTTP 409.")

        other_volunteer = require_status(
            self.post_claim("volunteer_b", lot_id, need_id, 1, shared_key),
            200,
            "Same key under a different volunteer",
        )
        require(
            other_volunteer.get("id") != claim_id,
            "The same key must be scoped independently to each volunteer.",
        )
        require_status(self.cancel_claim("volunteer_a", claim_id), 200, "Cancel volunteer A claim")
        require_status(
            self.cancel_claim("volunteer_b", other_volunteer["id"]),
            200,
            "Cancel volunteer B claim",
        )

        key_one, key_two = uuid.uuid4().hex, uuid.uuid4().hex
        first = require_status(
            self.post_claim("volunteer_a", lot_id, need_id, 1, key_one), 200, "First distinct key"
        )
        second = require_status(
            self.post_claim("volunteer_a", lot_id, need_id, 1, key_two), 200, "Second distinct key"
        )
        require(first.get("id") != second.get("id"), "Distinct keys must create distinct claims.")
        require_status(self.cancel_claim("volunteer_a", first["id"]), 200, "Cancel first distinct-key claim")
        require_status(self.cancel_claim("volunteer_a", second["id"]), 200, "Cancel second distinct-key claim")

        lost_response_key = uuid.uuid4().hex
        first_response = require_status(
            self.post_claim("volunteer_a", lot_id, need_id, 1, lost_response_key),
            200,
            "Initial request before simulated lost response",
        )
        retry = require_status(
            self.post_claim("volunteer_a", lot_id, need_id, 1, lost_response_key),
            200,
            "Retry after simulated lost response",
        )
        require(
            retry.get("id") == first_response.get("id") and retry.get("idempotentReplay") is True,
            "Retry must return the original claim after an ambiguous response.",
        )
        require_status(
            self.cancel_claim("volunteer_a", first_response["id"]),
            200,
            "Cancel simulated lost-response claim",
        )

        cancelled_key = uuid.uuid4().hex
        cancelled = require_status(
            self.post_claim("volunteer_a", lot_id, need_id, 1, cancelled_key),
            200,
            "Create reservation for cancellation replay",
        )
        require_status(self.cancel_claim("volunteer_a", cancelled["id"]), 200, "Cancel idempotent reservation")
        cancelled_replay = require_status(
            self.post_claim("volunteer_a", lot_id, need_id, 1, cancelled_key),
            200,
            "Retry cancelled idempotent reservation",
        )
        require(
            cancelled_replay.get("id") == cancelled["id"]
            and cancelled_replay.get("status") == "RELEASED"
            and cancelled_replay.get("idempotentReplay") is True,
            "A retry after cancellation must return the original released claim.",
        )
        final = self.counters(lot_id, need_id, "point_a", "shelter_a")
        self.expect_counters(final, baseline["available"], baseline["committed"], "Idempotency retries")
        print("PASS: keyed concurrency, payload conflicts, scoping, cancellation, and retry safety")

    def run_reroute(self) -> None:
        lot_id = self.fixture_ids["blanket_lot_a"]
        source_need = self.fixture_ids["reroute_source_need"]
        target_need = self.fixture_ids["shared_blanket_need"]
        target_before = self.counters(lot_id, target_need, "point_a", "shelter_a")
        key = uuid.uuid4().hex
        claim = require_status(
            self.post_claim("volunteer_a", lot_id, source_need, 2, key),
            200,
            "Create claim for recipient reassignment",
        )
        claim_id = claim["id"]
        require_status(
            self.client.request(
                "POST",
                f"/claims/{urllib.parse.quote(claim_id, safe='')}/picked-up",
                token=self.accounts["point_a"]["token"],
            ),
            200,
            "Pick up reassignment claim",
        )
        require_status(
            self.client.request(
                "POST",
                f"/needs/{urllib.parse.quote(source_need, safe='')}/cancel",
                token=self.accounts["shelter_b"]["token"],
            ),
            200,
            "Cancel recipient need during route",
        )
        history_status, history = self.client.request(
            "GET", "/my-claims", token=self.accounts["volunteer_a"]["token"]
        )
        require_status((history_status, history), 200, "Read reroute claim")
        current = self.find(history, claim_id, "reroute claim")
        require(current.get("status") == "NEEDS_REROUTE", "Picked-up claim should require rerouting.")
        options_status, options = self.client.request(
            "GET",
            f"/claims/{urllib.parse.quote(claim_id, safe='')}/reroute-options",
            token=self.accounts["volunteer_a"]["token"],
        )
        require_status((options_status, options), 200, "Read reroute options")
        require(
            any(option.get("needId") == target_need for option in options),
            "The prepared alternative recipient must be offered as a reroute.",
        )
        require_status(
            self.client.request(
                "POST",
                f"/claims/{urllib.parse.quote(claim_id, safe='')}/reroute",
                token=self.accounts["volunteer_a"]["token"],
                payload={"newNeedId": target_need},
            ),
            200,
            "Reroute to alternative recipient",
        )
        replay = require_status(
            self.post_claim("volunteer_a", lot_id, source_need, 2, key),
            200,
            "Retry after recipient reassignment",
        )
        require(
            replay.get("id") == claim_id
            and replay.get("needId") == target_need
            and replay.get("status") == "PICKED_UP"
            and replay.get("idempotentReplay") is True,
            "Reroute retry must return the existing claim's current recipient and status.",
        )
        target_after_reroute = self.counters(lot_id, target_need, "point_a", "shelter_a")
        self.expect_counters(
            target_after_reroute,
            target_before["available"] - 2,
            target_before["committed"] + 2,
            "Recipient reassignment",
        )
        source_after_reroute = self.get_shelter("shelter_b")
        source_state = self.find(source_after_reroute["needs"], source_need, "cancelled source need")
        require(
            source_state.get("status") == "CANCELLED" and int(source_state.get("committed", -1)) == 0,
            "Cancelled source need must not retain committed demand.",
        )
        require_status(
            self.client.request(
                "POST",
                f"/claims/{urllib.parse.quote(claim_id, safe='')}/delivered",
                token=self.accounts["shelter_a"]["token"],
            ),
            200,
            "Confirm delivery to alternative recipient",
        )
        target = self.counters(lot_id, target_need, "point_a", "shelter_a")
        require(target["committed"] >= 2, "Alternative recipient commitment was not increased.")
        print("PASS: need cancellation, rerouting, and idempotent retry after reassignment")

    def run_physical_return(self) -> None:
        lot_id = self.fixture_ids["blanket_lot_b"]
        need_id = self.fixture_ids["return_source_need"]
        before = self.counters(lot_id, need_id, "point_b", "shelter_c")
        claim = require_status(
            self.post_claim("volunteer_b", lot_id, need_id, 2, uuid.uuid4().hex),
            200,
            "Create physical-return claim",
        )
        claim_id = claim["id"]
        held = self.counters(lot_id, need_id, "point_b", "shelter_c")
        self.expect_counters(held, before["available"] - 2, before["committed"] + 2, "Before pickup")
        require_status(
            self.client.request(
                "POST",
                f"/claims/{urllib.parse.quote(claim_id, safe='')}/picked-up",
                token=self.accounts["point_b"]["token"],
            ),
            200,
            "Pick up return claim",
        )
        require_status(
            self.client.request(
                "POST",
                f"/needs/{urllib.parse.quote(need_id, safe='')}/cancel",
                token=self.accounts["shelter_c"]["token"],
            ),
            200,
            "Cancel return recipient need",
        )
        require_status(
            self.client.request(
                "POST",
                f"/claims/{urllib.parse.quote(claim_id, safe='')}/return",
                token=self.accounts["volunteer_b"]["token"],
            ),
            200,
            "Start physical return",
        )
        returning = self.counters(lot_id, need_id, "point_b", "shelter_c")
        self.expect_counters(
            returning,
            before["available"] - 2,
            before["committed"],
            "Stock must remain reserved until physical receipt",
        )
        require_status(
            self.client.request(
                "POST",
                f"/claims/{urllib.parse.quote(claim_id, safe='')}/confirm-return",
                token=self.accounts["point_b"]["token"],
            ),
            200,
            "Confirm physical return",
        )
        duplicate = self.client.request(
            "POST",
            f"/claims/{urllib.parse.quote(claim_id, safe='')}/confirm-return",
            token=self.accounts["point_b"]["token"],
        )
        require(duplicate[0] == 409, "Duplicate return confirmation must return HTTP 409.")
        returned = self.counters(lot_id, need_id, "point_b", "shelter_c")
        self.expect_counters(
            returned,
            before["available"],
            before["committed"],
            "Physical return restoration",
        )
        returned_claim = self.my_claim("volunteer_b", claim_id)
        require(returned_claim.get("status") == "RETURNED", "Confirmed return must retain RETURNED history.")
        print("PASS: physical return restores inventory exactly once")

    def wait_for_deadline(self, expires_at: int) -> None:
        wait_seconds = max(0, expires_at + 2 - int(time.time()))
        if wait_seconds:
            print(f"Waiting {wait_seconds}s for the configured reservation deadline.")
            time.sleep(wait_seconds)

    def my_claim(self, account_name: str, claim_id: str) -> dict:
        history = self.claim_history(account_name)
        return self.find(history, claim_id, "claim history record")

    def run_expiration(self) -> None:
        lot_id = self.fixture_ids["blanket_lot_a"]
        need_id = self.fixture_ids["shared_blanket_need"]
        before = self.counters(lot_id, need_id, "point_a", "shelter_a")
        key = uuid.uuid4().hex
        claim = require_status(
            self.post_claim("volunteer_a", lot_id, need_id, 1, key),
            200,
            "Create claim for lazy expiration",
        )
        claim_id = claim["id"]
        expires_at = claim.get("expiresAt")
        require(isinstance(expires_at, int), "New claim did not return integer expiresAt.")
        after_claim = self.counters(lot_id, need_id, "point_a", "shelter_a")
        self.expect_counters(
            after_claim,
            before["available"] - 1,
            before["committed"] + 1,
            "Before lazy expiration",
        )
        self.wait_for_deadline(expires_at)
        require_status(
            self.client.request("GET", "/available", token=self.accounts["volunteer_a"]["token"]),
            200,
            "Trigger lazy expiration from available feed",
        )
        expired = self.my_claim("volunteer_a", claim_id)
        require(expired.get("status") == "EXPIRED", "Expired reservation did not reach EXPIRED status.")
        replay = require_status(
            self.post_claim("volunteer_a", lot_id, need_id, 1, key),
            200,
            "Retry after expiration",
        )
        require(
            replay.get("id") == claim_id
            and replay.get("status") == "EXPIRED"
            and replay.get("idempotentReplay") is True,
            "Expired idempotent retry must return the original expired claim.",
        )
        pickup = self.client.request(
            "POST",
            f"/claims/{urllib.parse.quote(claim_id, safe='')}/picked-up",
            token=self.accounts["point_a"]["token"],
        )
        require(pickup[0] == 409, "Pickup after expiration must be rejected with HTTP 409.")
        require_status(
            self.client.request("GET", "/available", token=self.accounts["volunteer_a"]["token"]),
            200,
            "Repeat lazy expiration request",
        )
        final = self.counters(lot_id, need_id, "point_a", "shelter_a")
        self.expect_counters(final, before["available"], before["committed"], "Repeated expiration")
        print("PASS: lazy expiration, counter restoration, repeated processing, and expired retry")

    def run_pickup_expiration_race(self) -> None:
        lot_id = self.fixture_ids["blanket_lot_a"]
        need_id = self.fixture_ids["shared_blanket_need"]
        before = self.counters(lot_id, need_id, "point_a", "shelter_a")
        claim = require_status(
            self.post_claim("volunteer_a", lot_id, need_id, 1, uuid.uuid4().hex),
            200,
            "Create claim for pickup/expiration race",
        )
        claim_id = claim["id"]
        expires_at = claim.get("expiresAt")
        require(isinstance(expires_at, int), "Race claim did not return integer expiresAt.")
        self.wait_for_deadline(expires_at)

        def trigger_expiration():
            return self.client.request(
                "GET", "/available", token=self.accounts["volunteer_a"]["token"]
            )

        def attempt_pickup():
            return self.client.request(
                "POST",
                f"/claims/{urllib.parse.quote(claim_id, safe='')}/picked-up",
                token=self.accounts["point_a"]["token"],
            )

        barrier = threading.Barrier(2)

        def simultaneous(operation):
            barrier.wait(timeout=15)
            return operation()

        with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
            expiration_future = pool.submit(simultaneous, trigger_expiration)
            pickup_future = pool.submit(simultaneous, attempt_pickup)
            expiration_result = expiration_future.result()
            pickup_result = pickup_future.result()

        require(
            expiration_result[0] in (200, 409) and pickup_result[0] in (200, 409),
            "Pickup/expiration race returned an unexpected HTTP status.",
        )
        final_claim = self.my_claim("volunteer_a", claim_id)
        require(
            final_claim.get("status") == "EXPIRED",
            "After the captured deadline, the competing pickup must not win.",
        )
        final = self.counters(lot_id, need_id, "point_a", "shelter_a")
        self.expect_counters(final, before["available"], before["committed"], "Pickup/expiration race")
        print("PASS: concurrent pickup and lazy expiration preserve one-time counter restoration")

    def run_all(self) -> None:
        self.preflight()
        self.run_creation_paths()
        self.run_stock_race(keep_and_deliver=True)
        self.run_demand_race()
        self.run_need_reduction()
        self.run_idempotency()
        self.run_reroute()
        self.run_physical_return()
        self.run_expiration()
        self.run_pickup_expiration_race()
        print("All live API checks passed. The isolated fixture is now mutated and is not reusable as-is.")


def main(argv: list[str] | None = None, default_suite: str | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Live API integration checks; requires an explicitly named isolated target."
    )
    parser.add_argument("--api-url", default=os.environ.get("AWS_TEST_API_URL"))
    parser.add_argument("--environment", default=os.environ.get("AWS_TEST_ENVIRONMENT"))
    parser.add_argument(
        "--suite",
        choices=("auth", "race", "all"),
        default=default_suite,
        required=default_suite is None,
    )
    parser.add_argument(
        "--allow-data-mutations",
        action="store_true",
        help="Required for race/all; these suites create inventory/needs and write claim data.",
    )
    args = parser.parse_args(argv)

    if not args.api_url:
        parser.error("Set AWS_TEST_API_URL or pass --api-url explicitly.")
    if not args.environment or not re.fullmatch(r"isolated-[A-Za-z0-9._-]{3,80}", args.environment):
        parser.error("Set AWS_TEST_ENVIRONMENT to an isolated-<identifier> target name.")
    if args.suite in ("race", "all") and not args.allow_data_mutations:
        parser.error("The selected suite writes data; pass --allow-data-mutations explicitly.")

    try:
        api_url = parse_target_url(args.api_url)
    except LiveTestFailure as error:
        parser.error(str(error))

    password = os.environ.get("AWS_TEST_PASSWORD")
    if not password:
        parser.error("Set AWS_TEST_PASSWORD in the environment; the script never accepts it as an argument.")
    required_accounts = (
        ("volunteer_a", "point_a", "shelter_a")
        if args.suite == "auth"
        else tuple(EMAIL_ENV)
    )
    missing = [EMAIL_ENV[name] for name in required_accounts if not os.environ.get(EMAIL_ENV[name])]
    if missing:
        parser.error("Missing account environment variables: " + ", ".join(missing))

    fixture_ids = load_fixtures()
    if any(not value for value in fixture_ids.values()):
        parser.error("Fixture IDs must be non-empty.")

    print(f"Target environment: {args.environment}")
    print(f"API host: {urllib.parse.urlsplit(api_url).hostname}")
    suite = IntegrationSuite(ApiClient(api_url), password, fixture_ids)
    try:
        suite.run_authentication(full=args.suite != "auth")
        if args.suite == "auth":
            return 0
        if args.suite == "race":
            suite.preflight()
            suite.run_creation_paths()
            suite.run_stock_race(keep_and_deliver=False)
            return 0
        suite.run_all()
        return 0
    except LiveTestFailure as error:
        print(f"FAIL: {error}", file=sys.stderr)
        print(
            "The selected isolated environment may now contain partial test writes; "
            "inspect it before reuse.",
            file=sys.stderr,
        )
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
