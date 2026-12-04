"""Database engine and session helpers (SQLAlchemy 2.0, MySQL via PyMySQL)."""
from contextlib import contextmanager

from sqlalchemy import create_engine, event
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker

from app.config import get_settings


# Every table is utf8mb4 so Bangla text and emoji are stored correctly, even when the
# database itself was created with an older default (e.g. by CyberPanel / cPanel).
MYSQL_TABLE_OPTS = {"mysql_charset": "utf8mb4", "mysql_collate": "utf8mb4_unicode_ci"}


class Base(DeclarativeBase):
    __table_args__ = MYSQL_TABLE_OPTS


_settings = get_settings()
_engine_kwargs = {"pool_pre_ping": True, "future": True}
if _settings.database_url.startswith("mysql"):
    _engine_kwargs.update(pool_recycle=1800, isolation_level="READ COMMITTED")

engine = create_engine(_settings.database_url, **_engine_kwargs)
if _settings.database_url.startswith("sqlite"):
    @event.listens_for(engine, "connect")
    def _sqlite_fk(dbapi_conn, _):  # enforce ON DELETE CASCADE like MySQL does
        dbapi_conn.execute("PRAGMA foreign_keys=ON")

SessionLocal = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)


def get_db():
    """FastAPI dependency: one session per request."""
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


@contextmanager
def session_scope() -> Session:
    """Session for background work (webhook processing)."""
    db = SessionLocal()
    try:
        yield db
        db.commit()
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()
