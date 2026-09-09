from fastapi.testclient import TestClient

from serviceflow.api.main import create_app
from serviceflow.settings import Settings


def test_database_failure_preserves_liveness_but_fails_readiness():
    settings = Settings(
        database_url="postgresql+psycopg://nobody:private-password@127.0.0.1:1/missing",
        _env_file=None,
    )
    with TestClient(create_app(settings)) as client:
        assert client.get("/health/live").json() == {"status": "alive"}
        response = client.get("/health/ready")
        assert response.status_code == 503
        assert response.json() == {"status": "not_ready", "database": "unavailable"}
        assert "private-password" not in response.text
        assert client.post("/api/dev/records", json={"note": "test"}).status_code == 503


def test_development_routes_absent_when_synthetic_identity_disabled():
    settings = Settings(environment="production", synthetic_auth=False, _env_file=None)
    with TestClient(create_app(settings)) as client:
        assert client.post("/api/dev/records", json={"note": "test"}).status_code == 404
        assert client.get("/api/dev/records").status_code == 404
