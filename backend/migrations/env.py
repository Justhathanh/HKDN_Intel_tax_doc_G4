from alembic import context

from app import models  # noqa: F401
from app import domain_models  # noqa: F401
from app import system_settings  # noqa: F401
from app.db import Base, engine

with engine.connect() as connection:
    context.configure(connection=connection, target_metadata=Base.metadata)
    with context.begin_transaction():
        context.run_migrations()
    connection.commit()
