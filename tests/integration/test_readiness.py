import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text

from serviceflow.api.main import create_app
from serviceflow.settings import Settings

pytestmark = pytest.mark.integration


def test_database_connection_without_schema_is_not_ready(postgres):
    with TestClient(create_app(Settings(database_url=postgres[0], _env_file=None))) as client:
        assert client.get("/health/live").status_code == 200
        assert client.get("/health/ready").status_code == 503


def test_migrated_database_is_ready(migrated_postgres):
    with TestClient(
        create_app(Settings(database_url=migrated_postgres[0], _env_file=None))
    ) as client:
        response = client.get("/health/ready")
        assert response.status_code == 200
        assert response.json() == {"status": "ready", "database": "up"}


def test_wrong_migration_revision_is_not_ready(migrated_postgres):
    url, engine, _ = migrated_postgres
    with engine.begin() as connection:
        connection.execute(text("UPDATE alembic_version SET version_num = 'future_revision'"))
    with TestClient(create_app(Settings(database_url=url, _env_file=None))) as client:
        assert client.get("/health/ready").status_code == 503


def test_missing_application_table_is_not_ready(migrated_postgres):
    url, engine, _ = migrated_postgres
    with engine.begin() as connection:
        connection.execute(text("DROP TABLE dev_records"))
    with TestClient(create_app(Settings(database_url=url, _env_file=None))) as client:
        assert client.get("/health/ready").status_code == 503


def test_missing_required_record_column_is_not_ready(migrated_postgres):
    url, engine, _ = migrated_postgres
    with engine.begin() as connection:
        connection.execute(text("ALTER TABLE dev_records DROP COLUMN note"))
    with TestClient(create_app(Settings(database_url=url, _env_file=None))) as client:
        assert client.get("/health/ready").status_code == 503
