"""Alembic's environment: the database of the settings, never one written in a file."""

from alembic import context

import tirocinio_smart.models  # noqa: F401  (registers the tables)
from tirocinio_smart.db import Base, engine

if context.is_offline_mode():
    # The SQL of the migrations for MySQL, without connecting.
    context.configure(dialect_name="mysql", target_metadata=Base.metadata, literal_binds=True)
    with context.begin_transaction():
        context.run_migrations()
else:
    with engine().connect() as connection:
        context.configure(connection=connection, target_metadata=Base.metadata)
        with context.begin_transaction():
            context.run_migrations()
