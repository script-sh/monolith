import asyncio
from logging.config import fileConfig

from alembic import context
from sqlalchemy import Connection, pool
from sqlalchemy.ext.asyncio import async_engine_from_config

import src.app.infrastructure.persistence.sqlalchemy.models  # noqa: F401
from src.app.core.config.settings import DatabaseSettings
from src.app.infrastructure.persistence.sqlalchemy.database import Base
from src.app.infrastructure.persistence.sqlalchemy.partitions import include_object

config = context.config
# Only derive the URL when a caller has not supplied one, so tests can migrate a
# throwaway database. DatabaseSettings alone, not Settings: a migration runner has no
# use for the signing key and must not require it.
if not config.get_main_option("sqlalchemy.url", None):
    # migrator_url, not url: DDL belongs to the schema owner, and the runtime role is
    # granted DML only. Falls back to the runtime role when no migrator is configured.
    config.set_main_option("sqlalchemy.url", DatabaseSettings().migrator_url)

if config.config_file_name is not None:
    # disable_existing_loggers stays False: the default True switches off every logger that
    # already exists, so running a migration in-process silences the application's own
    # logging for the rest of the run.
    fileConfig(config.config_file_name, disable_existing_loggers=False)

target_metadata = Base.metadata


def run_migrations_offline() -> None:
    context.configure(
        url=config.get_main_option("sqlalchemy.url"),
        target_metadata=target_metadata,
        include_object=include_object,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
    )
    with context.begin_transaction():
        context.run_migrations()


def do_run_migrations(connection: Connection) -> None:
    context.configure(
        connection=connection,
        target_metadata=target_metadata,
        include_object=include_object,
        include_schemas=True,
        compare_type=True,
    )
    with context.begin_transaction():
        context.run_migrations()


async def run_migrations_online() -> None:
    connectable = async_engine_from_config(
        config.get_section(config.config_ini_section, {}),
        prefix="sqlalchemy.",
        poolclass=pool.NullPool,
    )
    async with connectable.connect() as connection:
        await connection.run_sync(do_run_migrations)
    await connectable.dispose()


if context.is_offline_mode():
    run_migrations_offline()
else:
    asyncio.run(run_migrations_online())
