import json

import pytest

from ops.recovery import run_drill


@pytest.mark.integration
def test_real_pg_dump_restore_drill_reconciles_receipt_outbox_stock_and_budget(tmp_path):
    output = tmp_path / "recovery.json"
    report = run_drill(output)
    saved = json.loads(output.read_text(encoding="utf-8"))

    assert report == saved
    assert report["budget_review_required"] is True
    assert report["passed"] is True
    assert report["external_receipts"] == 1
    assert report["receipt_reconciled"] is True
    assert report["outbox_status"] == "DONE"
    assert report["active_bookings"] == 1
    assert report["consumed_confirmations"] == 2
    assert report["invalidated_auth_sessions"] == 1
    assert report["snapshot_age_seconds"] >= 0
    assert report["stock"] == {"available": 9, "reserved": 0}
    assert report["budget"] == {"calls": 2, "reserved_micro_usd": 777}
    assert report["snapshot_table_counts"] == report["restored_table_counts"]
    assert report["restore_elapsed_seconds"] >= 0
    assert "serviceflow_local_only" not in output.read_text(encoding="utf-8")


def test_reconciliation_accepts_definitive_rejection_but_refuses_missing_receipt(
    booking_env, queue_replacement, tmp_path
):
    import sqlite3

    from ops.recovery import _restored_reconciliation
    from serviceflow.adapters.shipping import ShippingResult
    from serviceflow.worker import jobs

    env = booking_env
    queue_replacement()
    claim = jobs.claim(env.engine, lambda: env.now[0])
    assert claim is not None
    assert jobs.finish(env.engine, claim, ShippingResult("REJECTED"), lambda: env.now[0])
    shipping = tmp_path / "shipping.sqlite3"
    with sqlite3.connect(shipping) as db:
        db.execute("CREATE TABLE receipts (key TEXT PRIMARY KEY, result TEXT)")
    assert _restored_reconciliation(env.engine, shipping)["final_replacements_reconciled"] is False
    with sqlite3.connect(shipping) as db:
        db.execute(
            "INSERT INTO receipts VALUES (?,?)",
            (claim.request.key, json.dumps({"status": "REJECTED", "external_id": None})),
        )
    result = _restored_reconciliation(env.engine, shipping)
    assert result["final_replacements_reconciled"] is True
    assert result["outstanding_outbox"] == 0
