from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.config import Settings


def database(settings: Settings):
    engine = create_async_engine(settings.database_url.get_secret_value(), pool_pre_ping=True)
    return engine, async_sessionmaker(engine, expire_on_commit=False)


def status_database(settings: Settings):
    """Bound expensive GET work independently of collector ingestion connections."""
    engine = create_async_engine(
        settings.database_url.get_secret_value(),
        pool_pre_ping=True,
        pool_size=5,
        max_overflow=0,
        pool_timeout=2,
        connect_args={
            "server_settings": {
                "default_transaction_read_only": "on",
                "max_parallel_workers_per_gather": "0",
            }
        },
    )
    return engine, async_sessionmaker(engine, expire_on_commit=False)
