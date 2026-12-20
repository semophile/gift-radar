import asyncio

from alembic import context
from sqlalchemy.ext.asyncio import create_async_engine

from app.alerts import repository as alert_indexes  # noqa: F401
from app.config import Settings
from app.flip.storage import FlipArtifact  # noqa: F401
from app.identity.models import IdentityEvidence  # noqa: F401
from app.models import Base
from app.value_info.state import WatchState, WatchStateEvent  # noqa: F401


def migrate(connection):
    context.configure(connection=connection, target_metadata=Base.metadata, compare_type=True)
    with context.begin_transaction():
        context.run_migrations()


async def online():
    engine = create_async_engine(Settings().database_url.get_secret_value())
    async with engine.connect() as connection:
        await connection.run_sync(migrate)
    await engine.dispose()


if context.is_offline_mode():
    context.configure(
        url=Settings().database_url.get_secret_value(),
        target_metadata=Base.metadata,
        literal_binds=True,
    )
    with context.begin_transaction():
        context.run_migrations()
else:
    asyncio.run(online())
