import asyncio

from alembic import context
from sqlalchemy import Connection, pool
from sqlalchemy.ext.asyncio import create_async_engine

from conveyor.core.config import Settings
from conveyor.infra.db.models import Base


def run_migrations(connection: Connection) -> None:
    context.configure(connection=connection, target_metadata=Base.metadata)
    with context.begin_transaction():
        context.run_migrations()


async def run_with_own_engine() -> None:
    engine = create_async_engine(Settings().database_url(), poolclass=pool.NullPool)
    async with engine.begin() as connection:
        await connection.run_sync(run_migrations)
    await engine.dispose()


shared_connection = context.config.attributes.get("connection")
if shared_connection is None:
    asyncio.run(run_with_own_engine())
else:
    run_migrations(shared_connection)
