from alembic import context
from sqlalchemy import create_engine, pool

from serviceflow.db import auth_models, handoff_models  # noqa: F401
from serviceflow.db.models import Base
from serviceflow.settings import Settings

config = context.config
database_url = config.attributes.get("database_url") or Settings().database_url.get_secret_value()

if context.is_offline_mode():
    context.configure(url=database_url, target_metadata=Base.metadata, literal_binds=True)
    with context.begin_transaction():
        context.run_migrations()
else:
    engine = create_engine(database_url, poolclass=pool.NullPool)
    try:
        with engine.connect() as connection:
            context.configure(connection=connection, target_metadata=Base.metadata)
            with context.begin_transaction():
                context.run_migrations()
    finally:
        engine.dispose()
