from alembic import context
from sqlalchemy import create_engine

import fitness.models  # noqa: F401  (registers all tables)
from fitness.config import get_settings
from fitness.infrastructure.database.base import Base

# Tests pass the test database URL via `-x url=...` / config attributes.
url = context.config.attributes.get("url") or get_settings().database_url

engine = create_engine(url)
with engine.connect() as connection:
    context.configure(connection=connection, target_metadata=Base.metadata)
    with context.begin_transaction():
        context.run_migrations()
engine.dispose()
