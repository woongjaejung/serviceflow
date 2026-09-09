from datetime import datetime
from uuid import UUID, uuid4

import pytest
from alembic import command
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

from serviceflow.api.main import create_app
from serviceflow.settings import Settings

pytestmark = pytest.mark.integration


def test_record_committed_to_database_and_read_after_app_restart(migrated_postgres):
    url, engine, _ = migrated_postgres
    settings = Settings(database_url=url, _env_file=None)
    with TestClient(create_app(settings)) as client:
        response = client.post("/api/dev/records", json={"note": "  합성 데이터 저장 점검  "})
        assert response.status_code == 201
        saved = response.json()
        UUID(saved["id"])
        assert saved["note"] == "합성 데이터 저장 점검"
        assert datetime.fromisoformat(saved["created_at"]).utcoffset().total_seconds() == 0
    with engine.connect() as connection:
        assert (
            connection.execute(
                text("SELECT note FROM dev_records WHERE id = :id"), {"id": saved["id"]}
            ).scalar_one()
            == "합성 데이터 저장 점검"
        )
    with TestClient(create_app(settings)) as restarted:
        assert restarted.get(f"/api/dev/records/{saved['id']}").json() == saved
        assert restarted.get("/api/dev/records").json() == [saved]
        assert restarted.get(f"/api/dev/records/{uuid4()}").status_code == 404


@pytest.mark.parametrize(
    "payload",
    [
        {"note": ""},
        {"note": "  \n\t "},
        {"note": "x" * 501},
        {"note": "ok", "tenant_id": "other"},
        {"note": 42},
        {},
    ],
)
def test_invalid_record_does_not_write(payload, migrated_postgres):
    url, engine, _ = migrated_postgres
    with TestClient(create_app(Settings(database_url=url, _env_file=None))) as client:
        assert client.post("/api/dev/records", json=payload).status_code == 422
    with engine.connect() as connection:
        assert connection.execute(text("SELECT count(*) FROM dev_records")).scalar_one() == 0


def test_database_rejects_empty_record_even_without_api(migrated_postgres):
    with pytest.raises(IntegrityError):
        with migrated_postgres[1].begin() as connection:
            connection.execute(
                text("INSERT INTO dev_records(id, note) VALUES (:id, '  ')"), {"id": uuid4()}
            )


def test_migration_can_be_reversed_and_reapplied(postgres):
    _, engine, config = postgres
    command.upgrade(config, "head")
    with engine.connect() as connection:
        assert (
            connection.execute(text("SELECT to_regclass('dev_records')")).scalar_one() is not None
        )
    command.downgrade(config, "base")
    with engine.connect() as connection:
        assert connection.execute(text("SELECT to_regclass('dev_records')")).scalar_one() is None
    command.upgrade(config, "head")
    command.check(config)
