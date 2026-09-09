from fastapi.testclient import TestClient

from serviceflow.api.main import create_app
from serviceflow.settings import Settings


def test_customer_api_requires_identity():
    with TestClient(create_app(Settings(_env_file=None))) as client:
        assert client.get("/api/me").status_code == 401


def test_customer_api_not_exposed_when_demo_mode_disabled():
    with TestClient(create_app(Settings(synthetic_auth=False, _env_file=None))) as client:
        assert client.get("/api/me").status_code == 404
        assert client.get("/api/demo/accounts").status_code == 404


def test_database_errors_have_structured_code_without_internal_details():
    from sqlalchemy.exc import SQLAlchemyError

    from serviceflow.db.session import get_session

    app = create_app(Settings(_env_file=None))

    def unavailable_session():
        raise SQLAlchemyError("private SQL parameters must not escape")

    app.dependency_overrides[get_session] = unavailable_session
    with TestClient(app) as client:
        response = client.get("/api/demo/accounts")
        assert response.status_code == 503
        assert response.json() == {
            "detail": {
                "code": "DATABASE_UNAVAILABLE",
                "message": "데이터베이스에 연결할 수 없습니다.",
            }
        }
