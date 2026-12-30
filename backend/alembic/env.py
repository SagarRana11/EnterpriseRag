import asyncio
from logging.config import fileConfig

from sqlalchemy.engine import Connection

from alembic import context
from app.core.config import load_settings
from app.core.db import Base, create_engine
from app.modules.auth import models as _auth_models  # noqa: F401  # registers tables
from app.modules.chunking import models as _chunking_models  # noqa: F401
from app.modules.conversation import models as _conversation_models  # noqa: F401
from app.modules.evaluation import models as _evaluation_models  # noqa: F401
from app.modules.graphrag import models as _graphrag_models  # noqa: F401
from app.modules.guardrails import models as _guardrails_models  # noqa: F401
from app.modules.ingestion import models as _ingestion_models  # noqa: F401
from app.modules.privacy import models as _privacy_models  # noqa: F401
from app.modules.tables import models as _tables_models  # noqa: F401

config = context.config
if config.config_file_name is not None:
    fileConfig(config.config_file_name, disable_existing_loggers=False)

# Modules register tables on the shared Base by being imported above.
target_metadata = Base.metadata


def _run(connection: Connection) -> None:
    context.configure(connection=connection, target_metadata=target_metadata)
    with context.begin_transaction():
        context.run_migrations()


async def _run_online() -> None:
    engine = create_engine(load_settings())
    try:
        async with engine.connect() as connection:
            await connection.run_sync(_run)
    finally:
        await engine.dispose()


if context.is_offline_mode():
    context.configure(url=load_settings().database_url, literal_binds=True)
    with context.begin_transaction():
        context.run_migrations()
else:
    asyncio.run(_run_online())
