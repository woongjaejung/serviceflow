from collections.abc import Iterator

from fastapi import Request
from sqlalchemy import Engine, create_engine
from sqlalchemy.engine import make_url
from sqlalchemy.orm import Session

from serviceflow.settings import Settings

SCHEMA_REVISION = "0009_s9_displayed_slots"


def build_engine(settings: Settings) -> Engine:
    url = make_url(settings.database_url.get_secret_value())
    options = str(url.query.get("options", "")) + " -c statement_timeout=3000"
    return create_engine(
        url,
        pool_pre_ping=True,
        pool_size=5,
        max_overflow=5,
        pool_timeout=3,
        connect_args={"connect_timeout": 3, "options": options},
        hide_parameters=True,
    )


def get_session(request: Request) -> Iterator[Session]:
    with Session(request.app.state.engine) as session:
        yield session
