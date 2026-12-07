from pathlib import Path
import sqlite3
from datetime import datetime
from zoneinfo import ZoneInfo
from app.config import settings

BACKEND_ROOT = Path(__file__).resolve().parents[2]


def can_call_api() -> bool:
    current_month = datetime.now(
        ZoneInfo("Asia/Tokyo")
    ).strftime("%Y-%m")

    conn = sqlite3.connect(BACKEND_ROOT / settings.toll_rates_db_path, timeout=30)

    try:
        conn.execute("""
            CREATE TABLE IF NOT EXISTS api_usage (
                month TEXT PRIMARY KEY,
                call_count INTEGER NOT NULL
            )
        """)

        conn.execute("BEGIN IMMEDIATE")

        conn.execute("""
            INSERT OR IGNORE INTO api_usage
            (month, call_count)
            VALUES (?, 0)
        """, (current_month,))

        count = conn.execute("""
            SELECT call_count
            FROM api_usage
            WHERE month = ?
        """, (current_month,)).fetchone()[0]

        if count >= settings.max_api_calls:
            conn.commit()
            return False

        conn.execute("""
            UPDATE api_usage
            SET call_count = call_count + 1
            WHERE month = ?
        """, (current_month,))

        conn.commit()
        return True

    finally:
        conn.close()