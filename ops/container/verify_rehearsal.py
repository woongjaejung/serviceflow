"""Exercise only the fixed local fake-model Docker rehearsal, including a cold restart."""

import argparse
import json
import subprocess
import time
from pathlib import Path
from uuid import uuid4

import httpx

COMPOSE = ["docker", "compose", "-f", "ops/container/compose.rehearsal.yaml"]


def verify() -> dict:
    with httpx.Client(base_url="http://127.0.0.1:8180", timeout=10, trust_env=False) as client:

        def request(method, path, *, expected=200, **kwargs):
            response = client.request(method, path, **kwargs)
            if response.status_code != expected:
                raise RuntimeError("UNEXPECTED_HTTP_STATUS")
            return response.json()

        accounts = request("GET", "/api/demo/accounts")
        client.headers["Authorization"] = f"Bearer {accounts[0]['token']}"
        budget_before = request("GET", "/api/llm/status")
        if budget_before["mode"] != "fake" or budget_before["max_calls"] != 0:
            raise RuntimeError("FAKE_ZERO_BUDGET_REQUIRED")
        for account in accounts:
            client.headers["Authorization"] = f"Bearer {account['token']}"
            if (
                not any(b["status"] == "ACTIVE" for b in request("GET", "/api/bookings"))
                and not request("GET", "/api/replacements")
                and any(
                    row["part"] == "filter" and row["available"] > 0
                    for row in request("GET", "/api/inventory")
                )
            ):
                break
        else:
            raise RuntimeError("NO_FREE_TEST_ACCOUNT")
        asset = request("GET", "/api/assets")[0]
        slot = request("GET", "/api/slots")[0]

        def confirm(card):
            return request(
                "POST",
                f"/api/actions/{card['id']}/confirm",
                json={
                    "confirmation_id": card["confirmation"]["id"],
                    "payload_hash": card["payload_hash"],
                },
            )

        card = request(
            "POST",
            "/api/actions",
            expected=201,
            json={
                "kind": "BOOKING_CREATE",
                "asset_id": asset["id"],
                "slot_id": slot["id"],
                "idempotency_key": str(uuid4()),
            },
        )
        result = confirm(card)
        assert result["status"] == "SUCCEEDED" and confirm(card) == result
        booking = next(
            b
            for b in request("GET", "/api/bookings")
            if b["id"] == result["result"]["booking_id"] and b["status"] == "ACTIVE"
        )
        replacement = request(
            "POST",
            "/api/replacements",
            expected=201,
            json={
                "asset_id": asset["id"],
                "part": "filter",
                "destination": "demo-home",
                "idempotency_key": str(uuid4()),
            },
        )
        confirm(replacement)
        for _ in range(60):
            records = request("GET", "/api/replacements")
            record = next(r for r in records if r["action_id"] == replacement["id"])
            if record["status"] == "SUCCEEDED":
                break
            time.sleep(0.5)
        else:
            raise RuntimeError("SHIPPING_NOT_COMPLETED")
        receipt = record["external_id"]
        if not receipt:
            raise RuntimeError("RECEIPT_MISSING")
        # Preserve both named volumes. Restart only this fixed rehearsal project.
        subprocess.run(
            COMPOSE + ["stop", "worker", "shipping", "api", "web", "db"],
            check=True,
            capture_output=True,
        )
        subprocess.run(
            COMPOSE + ["up", "-d", "--wait"], check=True, capture_output=True, timeout=120
        )
        for _ in range(30):
            try:
                if client.get("/health/ready").status_code == 200:
                    break
            except httpx.HTTPError:
                pass
            time.sleep(0.5)
        restored_bookings = request("GET", "/api/bookings")
        assert any(b["id"] == booking["id"] and b["status"] == "ACTIVE" for b in restored_bookings)
        confirm(replacement)
        restored = [
            r for r in request("GET", "/api/replacements") if r["action_id"] == replacement["id"]
        ]
        assert len(restored) == 1 and restored[0]["external_id"] == receipt
        assert restored[0]["status"] == "SUCCEEDED"
        # Return the test's slot after proving restart persistence.
        cancel = request(
            "POST",
            "/api/actions",
            expected=201,
            json={
                "kind": "BOOKING_CANCEL",
                "asset_id": asset["id"],
                "booking_id": booking["id"],
                "idempotency_key": str(uuid4()),
            },
        )
        assert confirm(cancel)["status"] == "SUCCEEDED"
        budget_after = request("GET", "/api/llm/status")
        assert budget_before == budget_after
        return {
            "passed": True,
            "actual_http": True,
            "booking_confirm_and_replay": True,
            "booking_survived_restart": True,
            "shipping_receipt_survived_restart": True,
            "duplicate_replacement_records": 0,
            "test_booking_cancelled": True,
            "budget_unchanged": True,
            "paid_calls": 0,
            "project": "serviceflow-container-rehearsal",
        }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--restart", action="store_true", required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    args.output.parent.mkdir(parents=True, exist_ok=True)
    # Exclusive claim happens before mutations; failed attempts are retained too.
    with args.output.open("x") as output:
        output.write(json.dumps({"passed": False, "status": "started"}) + "\n")
    try:
        report = verify()
    except Exception as exc:
        args.output.write_text(
            json.dumps({"passed": False, "error_type": type(exc).__name__}) + "\n"
        )
        raise SystemExit(
            "Container rehearsal failed; inspect service state and saved report."
        ) from None
    args.output.write_text(json.dumps(report, indent=2) + "\n")
    print(json.dumps(report))


if __name__ == "__main__":
    main()
