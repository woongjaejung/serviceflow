"""Verify the project-owned local DB outage/restart against a running API.

This stops only the db service in ops/compose.yaml. It always attempts to
bring that service back up, does not delete volumes, and leaves one synthetic record.
"""

import json
import subprocess
import time
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

import httpx

ROOT = Path(__file__).resolve().parents[1]
COMPOSE = ["docker", "compose", "-f", str(ROOT / "ops/compose.yaml")]


def main() -> None:
    evidence: dict[str, object] = {"started_at": datetime.now(UTC).isoformat()}
    with httpx.Client(base_url="http://127.0.0.1:8000", timeout=10) as client:
        response = client.get("/health/ready")
        response.raise_for_status()
        note = f"P0 restart verification {uuid4().hex[:12]}"
        response = client.post("/api/dev/records", json={"note": note})
        response.raise_for_status()
        saved = response.json()
        evidence["record_before_restart"] = saved
        existing = client.get("/api/dev/records")
        existing.raise_for_status()
        records_before = existing.json()
        before = subprocess.check_output(COMPOSE + ["ps", "-q", "db"], text=True).strip()
        if not before:
            raise RuntimeError("Project-owned Compose database must be running")
        started_before = subprocess.check_output(
            ["docker", "inspect", "--format", "{{.State.StartedAt}}", before], text=True
        ).strip()
        try:
            subprocess.run(COMPOSE + ["stop", "db"], check=True, timeout=40)
            live = client.get("/health/live")
            ready = client.get("/health/ready")
            failed_write = client.post("/api/dev/records", json={"note": "outage probe"})
            assert live.status_code == 200, live.text
            assert ready.status_code == 503, ready.text
            assert failed_write.status_code == 503, failed_write.text
            evidence["during_outage"] = {
                "live_status": live.status_code,
                "ready_status": ready.status_code,
                "write_status": failed_write.status_code,
            }
        finally:
            subprocess.run(COMPOSE + ["up", "-d", "--wait", "db"], check=True, timeout=90)
        started_after = subprocess.check_output(
            ["docker", "inspect", "--format", "{{.State.StartedAt}}", before], text=True
        ).strip()
        assert started_before != started_after, "Container start time did not change"
        for _attempt in range(20):
            if client.get("/health/ready").status_code == 200:
                break
            time.sleep(0.5)
        else:
            raise AssertionError("API did not recover after database restart")
        response = client.get(f"/api/dev/records/{saved['id']}")
        response.raise_for_status()
        assert response.json() == saved, "Stored record changed after DB restart"
        for record in records_before:
            reread = client.get(f"/api/dev/records/{record['id']}")
            assert reread.status_code == 200 and reread.json() == record
        evidence["existing_records_preserved"] = records_before
        evidence.update(
            {
                "container_started_before": started_before,
                "container_started_after": started_after,
                "record_after_restart": response.json(),
                "result": "passed",
                "finished_at": datetime.now(UTC).isoformat(),
            }
        )
    output = ROOT / "evidence/p0-persistence.json"
    output.write_text(json.dumps(evidence, ensure_ascii=False, indent=2) + "\n")
    print(json.dumps(evidence, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
