import os
import sqlite3
from pathlib import Path
from datetime import datetime, timedelta, timezone

BASE_DIR = Path(__file__).resolve().parent
DB_PATH = Path(os.getenv("TRADING_BOT_DB_PATH", BASE_DIR / "signals.db"))


def get_connection():
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(DB_PATH), timeout=30)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA busy_timeout=30000")
    return conn


def init_db():
    with get_connection() as conn:
        conn.execute("""
            CREATE TABLE IF NOT EXISTS signals (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                ticker TEXT NOT NULL,
                timeframe TEXT NOT NULL,
                direction TEXT NOT NULL,
                score REAL NOT NULL,
                price REAL,
                stop_loss REAL,
                take_profit REAL,
                created_at TEXT NOT NULL
            )
        """)
        conn.execute("""
            CREATE INDEX IF NOT EXISTS idx_signals_lookup
            ON signals(ticker, timeframe, direction, created_at)
        """)
        conn.commit()


def has_recent_signal(ticker, timeframe, direction, hours=24):
    since = (
        datetime.now(timezone.utc) - timedelta(hours=hours)
    ).isoformat()

    with get_connection() as conn:
        row = conn.execute("""
            SELECT 1
            FROM signals
            WHERE ticker = ?
              AND timeframe = ?
              AND direction = ?
              AND created_at >= ?
            LIMIT 1
        """, (ticker, timeframe, direction, since)).fetchone()

    return row is not None


def save_signal(
    ticker,
    timeframe,
    direction,
    score,
    price=None,
    stop_loss=None,
    take_profit=None
):
    created_at = datetime.now(timezone.utc).isoformat()

    with get_connection() as conn:
        cursor = conn.execute("""
            INSERT INTO signals (
                ticker, timeframe, direction, score,
                price, stop_loss, take_profit, created_at
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        """, (
            ticker,
            timeframe,
            direction,
            float(score),
            price,
            stop_loss,
            take_profit,
            created_at
        ))
        conn.commit()
        return cursor.lastrowid


def get_recent_signals(limit=100):
    with get_connection() as conn:
        rows = conn.execute("""
            SELECT *
            FROM signals
            ORDER BY id DESC
            LIMIT ?
        """, (int(limit),)).fetchall()

    return [dict(row) for row in rows]
