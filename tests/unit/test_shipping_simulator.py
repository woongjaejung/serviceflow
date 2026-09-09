from fastapi.testclient import TestClient

from serviceflow.simulators.shipping import create_app

BODY = {
    "key": "test-key",
    "tenant_id": "tenant",
    "asset_id": "asset",
    "part": "filter",
    "destination": "demo-home",
}


def test_acceptance_survives_lost_response_and_process_restart(tmp_path):
    path = tmp_path / "shipping.sqlite3"
    with TestClient(create_app(path=path, mode="after_accept_once")) as client:
        assert client.post("/requests", json=BODY).status_code == 503
    with TestClient(create_app(path=path)) as client:
        lookup = client.get("/requests/test-key", params={"tenant_id": "tenant"})
        assert lookup.status_code == 200
        assert lookup.json()["status"] == "ACCEPTED"
        assert client.post("/requests", json=BODY).json() == lookup.json()
        assert client.post("/requests", json={**BODY, "part": "motor"}).status_code == 409
        assert client.get("/requests/test-key", params={"tenant_id": "foreign"}).status_code == 404


def test_before_accept_can_retry_and_definitive_rejection_is_durable(tmp_path):
    with TestClient(create_app(path=tmp_path / "before.db", mode="before_accept_once")) as client:
        assert client.post("/requests", json=BODY).status_code == 503
        assert client.get("/requests/test-key", params={"tenant_id": "tenant"}).status_code == 404
        assert client.post("/requests", json=BODY).json()["status"] == "ACCEPTED"
    with TestClient(create_app(path=tmp_path / "reject.db", mode="reject")) as client:
        assert client.post("/requests", json=BODY).json()["status"] == "REJECTED"
        assert (
            client.get("/requests/test-key", params={"tenant_id": "tenant"}).json()["status"]
            == "REJECTED"
        )
