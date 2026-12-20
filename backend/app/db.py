"""数据库连接与基类。

金额一律以「分」为单位存整数，避免浮点误差导致借贷不平。
"""
import os
import sqlite3
import time
from pathlib import Path

from sqlalchemy import create_engine, event
from sqlalchemy.orm import DeclarativeBase, sessionmaker

BASE_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = Path(os.environ.get("ACCUCOUNT_DATA") or os.environ.get("CNERP_DATA") or BASE_DIR / "data")
DATA_DIR.mkdir(parents=True, exist_ok=True)
DB_PATH = DATA_DIR / "cnerp.db"
DB_URL = os.environ.get("ACCUCOUNT_DB_URL") or os.environ.get("CNERP_DB_URL") or f"sqlite:///{DB_PATH}"

engine = create_engine(
    DB_URL,
    connect_args={"check_same_thread": False, "timeout": 15} if DB_URL.startswith("sqlite") else {},
    future=True,
)


@event.listens_for(engine, "connect")
def _sqlite_pragma(dbapi_conn, _rec):
    if not DB_URL.startswith("sqlite"):
        return
    cur = dbapi_conn.cursor()
    try:
        # busy_timeout 必须最先设置；journal_mode=WAL 是持久化设置，
        # 改由启动时 enable_wal() 单连接开启，避免并发新连接同时切日志模式导致报错。
        cur.execute("PRAGMA busy_timeout=15000")
        cur.execute("PRAGMA foreign_keys=ON")
        cur.execute("PRAGMA synchronous=NORMAL")
    finally:
        cur.close()


def enable_wal() -> None:
    """启动时一次性把文件库切到 WAL 模式（幂等）。"""
    if not DB_URL.startswith("sqlite") or ":memory:" in DB_URL:
        return
    last_err = None
    for attempt in range(5):
        conn = None
        try:
            conn = engine.raw_connection()
            cur = conn.cursor()
            try:
                cur.execute("PRAGMA journal_mode=WAL")
            finally:
                cur.close()
            return
        except sqlite3.OperationalError as exc:
            last_err = exc
            time.sleep(0.2 * (attempt + 1))
        finally:
            if conn is not None:
                conn.close()
    raise last_err


SessionLocal = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)


class Base(DeclarativeBase):
    pass


def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()
