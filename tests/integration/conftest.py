import os
from uuid import uuid4

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine
from sqlalchemy.engine import make_url
from sqlalchemy.schema import CreateSchema, DropSchema


@pytest.fixture
def postgres():
    url = make_url(
        os.environ.get(
            "SERVICEFLOW_TEST_DATABASE_URL",
            "postgresql+psycopg://serviceflow:serviceflow_local_only@127.0.0.1:55432/serviceflow_test",
        )
    )
    if not url.database or not url.database.endswith("_test"):
        pytest.fail("Integration tests require a dedicated database ending in _test")
    admin = create_engine(url, connect_args={"connect_timeout": 3})
    schema = f"sf_test_{uuid4().hex}"
    with admin.begin() as connection:
        connection.execute(CreateSchema(schema))
    scoped_url = url.update_query_dict({"options": f"-csearch_path={schema}"})
    engine = create_engine(scoped_url)
    config = Config("alembic.ini")
    config.attributes["database_url"] = scoped_url.render_as_string(hide_password=False)
    try:
        yield scoped_url.render_as_string(hide_password=False), engine, config
    finally:
        engine.dispose()
        with admin.begin() as connection:
            connection.execute(DropSchema(schema, cascade=True))
        admin.dispose()


@pytest.fixture
def migrated_postgres(postgres):
    command.upgrade(postgres[2], "head")
    return postgres


@pytest.fixture
def booking_env(migrated_postgres):
    from datetime import UTC, datetime
    from types import SimpleNamespace

    from fastapi.testclient import TestClient
    from sqlalchemy.orm import Session

    from serviceflow.api.main import create_app
    from serviceflow.db.seed import seed_demo
    from serviceflow.settings import Settings

    url, engine, _ = migrated_postgres
    now = [datetime(2026, 9, 7, 0, 0, tzinfo=UTC)]
    with Session(engine) as session:
        accounts = sorted(
            seed_demo(session, now[0]), key=lambda a: (str(a["tenant_id"]), str(a["customer_id"]))
        )
        session.commit()
    app = create_app(
        Settings(database_url=url, environment="test", _env_file=None), clock=lambda: now[0]
    )
    with TestClient(app) as client:
        env = SimpleNamespace(client=client, engine=engine, now=now, accounts=accounts, app=app)
        env.headers = lambda index=0: {"Authorization": f"Bearer {accounts[index]['token']}"}
        env.assets = lambda index=0: client.get("/api/assets", headers=env.headers(index)).json()
        env.slots = lambda index=0: client.get("/api/slots", headers=env.headers(index)).json()
        env.bookings = lambda index=0: client.get(
            "/api/bookings", headers=env.headers(index)
        ).json()
        yield env


@pytest.fixture
def propose_booking(booking_env):
    def propose(
        *, customer=0, asset_id=None, slot_id=None, key=None, kind="BOOKING_CREATE", booking_id=None
    ):
        payload = {
            "kind": kind,
            "asset_id": asset_id or booking_env.assets(customer)[0]["id"],
            "idempotency_key": key or str(uuid4()),
        }
        if kind != "BOOKING_CANCEL":
            payload["slot_id"] = slot_id or booking_env.slots(customer)[0]["id"]
        if booking_id is not None:
            payload["booking_id"] = booking_id
        return booking_env.client.post(
            "/api/actions", json=payload, headers=booking_env.headers(customer)
        )

    return propose


@pytest.fixture
def confirm_booking(booking_env):
    def confirm(card, *, customer=0, **overrides):
        return booking_env.client.post(
            f"/api/actions/{card['id']}/confirm",
            headers=booking_env.headers(customer),
            json={
                "confirmation_id": card["confirmation"]["id"],
                "payload_hash": card["payload_hash"],
                **overrides,
            },
        )

    return confirm


@pytest.fixture
def queue_replacement(booking_env, confirm_booking):
    def queue(*, customer=0, part="filter"):
        response = booking_env.client.post(
            "/api/replacements",
            headers=booking_env.headers(customer),
            json={
                "asset_id": booking_env.assets(customer)[0]["id"],
                "part": part,
                "destination": "demo-home",
                "idempotency_key": str(uuid4()),
            },
        )
        assert response.status_code == 201, response.text
        queued = confirm_booking(response.json(), customer=customer)
        assert queued.status_code == 200, queued.text
        return queued.json()

    return queue
