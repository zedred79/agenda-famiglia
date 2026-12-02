from logging.config import fileConfig

from alembic import context
from sqlalchemy import create_engine, text

from app import models  # noqa: F401  (registra le tabelle)
from app.db import Base, engine as app_engine

config = context.config
if config.config_file_name is not None:
    fileConfig(config.config_file_name, disable_existing_loggers=False)

target_metadata = Base.metadata


def run_migrations_offline() -> None:
    context.configure(url=str(app_engine.url), target_metadata=target_metadata, render_as_batch=True,
                      literal_binds=True)
    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    # Connessione dedicata SENZA foreign key: su SQLite le migrazioni "batch" ricreano le tabelle
    # (copia, DROP, rinomina) e con le foreign key attive il DROP cancellerebbe a cascata i dati
    # collegati (compiti, regole, eccezioni...).
    url = config.attributes.get("url") or app_engine.url
    engine = create_engine(url)
    with engine.connect() as connection:
        if connection.dialect.name == "sqlite":
            connection.exec_driver_sql("PRAGMA foreign_keys=OFF")
            connection.commit()  # il PRAGMA apre una transazione implicita: va chiusa prima di migrare
        context.configure(connection=connection, target_metadata=target_metadata, render_as_batch=True)
        with context.begin_transaction():
            context.run_migrations()
        if connection.dialect.name == "sqlite":
            problems = connection.execute(text("PRAGMA foreign_key_check")).fetchall()
            if problems:
                raise RuntimeError(f"Migrazione: riferimenti non validi dopo l'aggiornamento: {problems[:5]}")
    engine.dispose()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
