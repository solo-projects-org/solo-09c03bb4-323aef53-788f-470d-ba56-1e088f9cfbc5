"""SQLite 连接与表结构。

所有日期均为 UTC 日，文本格式 ``YYYY-MM-DD``，按字典序排序即时间序。
数据库文件路径由环境变量 ``INSPECTION_DB`` 指定，默认 ``./inspection.db``。
"""
from __future__ import annotations

import os
import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager

SCHEMA_VERSION = 2

SCHEMA = """
PRAGMA journal_mode=WAL;

-- 结构版本：一次性的旧库升级靠它判断，避免重启时把新封存日误判为旧封存日
CREATE TABLE IF NOT EXISTS app_meta (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS inspection_detail (
    id        INTEGER PRIMARY KEY,
    day       TEXT NOT NULL,
    machine   TEXT NOT NULL,
    fabric    TEXT NOT NULL,
    meters    REAL NOT NULL CHECK (meters >= 0),
    defects   INTEGER NOT NULL CHECK (defects >= 0),
    -- 1 = 试机布：生产口径下从米数与疵点数中扣除
    is_trial  INTEGER NOT NULL DEFAULT 0 CHECK (is_trial IN (0, 1))
);
CREATE INDEX IF NOT EXISTS ix_detail_day ON inspection_detail(day);

-- 每天只允许导入一份 CSV：该表每天最多一行
CREATE TABLE IF NOT EXISTS import_batch (
    day         TEXT PRIMARY KEY,
    row_count   INTEGER NOT NULL,
    imported_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS daily_summary (
    id        INTEGER PRIMARY KEY,
    day       TEXT NOT NULL,
    dimension TEXT NOT NULL CHECK (dimension IN ('machine','fabric')),
    key_name  TEXT NOT NULL,
    meters    REAL NOT NULL CHECK (meters >= 0),
    defects   INTEGER NOT NULL CHECK (defects >= 0),
    -- 生产口径（扣除试机布）的同组数值，与原始口径同表并存，供两种口径分别取数
    prod_meters  REAL NOT NULL DEFAULT 0 CHECK (prod_meters >= 0),
    prod_defects INTEGER NOT NULL DEFAULT 0 CHECK (prod_defects >= 0),
    UNIQUE (day, dimension, key_name)
);
CREATE INDEX IF NOT EXISTS ix_summary_day ON daily_summary(day);

CREATE TABLE IF NOT EXISTS sealed_day (
    day       TEXT PRIMARY KEY,
    dimension TEXT NOT NULL CHECK (dimension IN ('machine','fabric')),
    sealed_at TEXT NOT NULL
);
-- 封存先后于生产口径上线、且当天存在试机布时，封存汇总无法再拆出生产口径；
-- 该标记用于查询时列出“旧封存日没有生产口径”，生产口径不给这些日的区间合计。
CREATE TABLE IF NOT EXISTS legacy_seal_day (
    day              TEXT PRIMARY KEY,
    trial_marks_known INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS registered_report (
    id         INTEGER PRIMARY KEY,
    name       TEXT NOT NULL,
    start_day  TEXT NOT NULL,
    end_day    TEXT NOT NULL,
    machine    TEXT,
    fabric     TEXT,
    created_at TEXT NOT NULL
);
-- 封存供数校验按“区间覆盖某日”检索报表
CREATE INDEX IF NOT EXISTS ix_report_range
    ON registered_report(start_day, end_day);
"""


def db_path() -> str:
    return os.environ.get("INSPECTION_DB", os.path.join(os.getcwd(), "inspection.db"))


def connect() -> sqlite3.Connection:
    conn = sqlite3.connect(db_path(), timeout=5.0)
    conn.row_factory = sqlite3.Row
    # 多线程/并发写入时等待锁，而不是立刻报错
    conn.execute("PRAGMA busy_timeout=5000")
    conn.execute("PRAGMA foreign_keys=ON")
    return conn


def init_db() -> None:
    """初始化表结构（应用启动时调用一次），并升级旧档案库。"""
    conn = connect()
    try:
        conn.executescript(SCHEMA)
        migrate(conn)
        conn.commit()
    finally:
        conn.close()


def _table_columns(conn: sqlite3.Connection, table: str) -> set[str]:
    return {row[1] for row in conn.execute(f"PRAGMA table_info({table})")}


def migrate(conn: sqlite3.Connection) -> None:
    """把旧档案库升级到当前结构；由 ``app_meta.schema_version`` 保证只执行一次。

    * 明细表补 ``is_trial``：历史明细一律视为非试机布；
    * 日汇总表补生产口径两列：旧汇总没有试机标记可供扣除，只能令
      生产口径与原始口径相同，并把这些封存日登记为旧封存日，
      查询生产口径时明确列出这些日期且不把它们计入区间合计。
    """
    row = conn.execute(
        "SELECT value FROM app_meta WHERE key='schema_version'"
    ).fetchone()
    if row is not None and int(row[0]) >= SCHEMA_VERSION:
        return

    detail_cols = _table_columns(conn, "inspection_detail")
    if "is_trial" not in detail_cols:
        conn.execute(
            "ALTER TABLE inspection_detail ADD COLUMN is_trial INTEGER NOT NULL"
            " DEFAULT 0 CHECK (is_trial IN (0, 1))"
        )

    summary_cols = _table_columns(conn, "daily_summary")
    added_prod = False
    if "prod_meters" not in summary_cols:
        conn.execute(
            "ALTER TABLE daily_summary ADD COLUMN prod_meters REAL NOT NULL"
            " DEFAULT 0 CHECK (prod_meters >= 0)"
        )
        added_prod = True
    if "prod_defects" not in summary_cols:
        conn.execute(
            "ALTER TABLE daily_summary ADD COLUMN prod_defects INTEGER NOT NULL"
            " DEFAULT 0 CHECK (prod_defects >= 0)"
        )
        added_prod = True
    if added_prod:
        conn.execute(
            "UPDATE daily_summary SET prod_meters = meters, prod_defects = defects"
        )

    # 升级瞬间已存在的封存日都属于“旧封存日”：当时没有试机标记，生产口径给不出
    conn.execute(
        "INSERT OR IGNORE INTO legacy_seal_day(day, trial_marks_known)"
        " SELECT day, 0 FROM sealed_day"
    )
    conn.execute(
        "INSERT INTO app_meta(key, value) VALUES ('schema_version', ?)"
        " ON CONFLICT(key) DO UPDATE SET value=excluded.value",
        (str(SCHEMA_VERSION),),
    )


@contextmanager
def get_conn() -> Iterator[sqlite3.Connection]:
    """请求级连接，结束时统一关闭（WAL 下读写可并发，写自动排队）。"""
    conn = connect()
    try:
        yield conn
    finally:
        conn.close()
