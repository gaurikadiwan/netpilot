from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager

from pydantic_settings import BaseSettings, SettingsConfigDict
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session, sessionmaker

from network_sim.models import Base, NetworkNode


class DatabaseSettings(BaseSettings):
    """The simulator's own config, so it doesn't depend on the server."""

    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    database_url: str = "sqlite:///./netpilot.db"


settings = DatabaseSettings()


def _connect_args(database_url: str) -> dict:
    if database_url.startswith("postgresql"):
        return {"connect_timeout": 5}  # seconds; the default is to wait indefinitely
    # SQLite needs this flag when used from multiple threads (the MCP server
    # and tests each open their own connections); other backends don't.
    return {"check_same_thread": False} if database_url.startswith("sqlite") else {}


engine = create_engine(
    settings.database_url,
    connect_args=_connect_args(settings.database_url),
    pool_pre_ping=True,  # replace connections that died, e.g. in a database restart
)
SessionLocal = sessionmaker(bind=engine, expire_on_commit=False)


def init_db() -> None:
    Base.metadata.create_all(bind=engine)


def check_db() -> None:
    """Raise SQLAlchemyError if the database is unreachable or has no tables."""
    with engine.connect() as connection:
        connection.execute(select(NetworkNode.id).limit(1))


@contextmanager
def get_session() -> Iterator[Session]:
    session = SessionLocal()
    try:
        yield session
        session.commit()
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()
