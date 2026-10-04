"""Add HERE columns and persist directed results without altering source fields."""
import sqlite3
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path

from app.services.toll_rates import TollRatesError, _alias_name, _key, _name, _number

HERE_COLUMNS = {"here_etc_toll": "INTEGER", "here_distance": "REAL",
                "here_time": "REAL", "here_search_date": "TEXT"}
FIELD_COLUMNS = {"toll_yen": "here_etc_toll", "distance_km": "here_distance", "duration_min": "here_time"}


def connect(path):
    return sqlite3.connect(Path(path).resolve().as_uri() + "?mode=rw", uri=True, timeout=1)


def migrate(path):
    try:
        with closing(connect(path)) as conn:
            conn.execute("BEGIN IMMEDIATE")
            columns = {row[1] for row in conn.execute("PRAGMA table_info(toll_rates)")}
            if not columns:
                raise TollRatesError("toll_ratesテーブルがありません。")
            for name, sql_type in HERE_COLUMNS.items():
                if name not in columns:
                    conn.execute(f"ALTER TABLE toll_rates ADD COLUMN {name} {sql_type}")
            conn.commit()
    except sqlite3.Error as exc:
        raise TollRatesError(f"HERE列の追加に失敗しました: {exc}") from exc


def save_many(path, records, *, vehicle_type="normal"):
    if not records:
        return 0
    now = datetime.now(timezone(timedelta(hours=9))).strftime("%Y/%m/%d %H:%M:%S")
    saved = 0
    try:
        with closing(connect(path)) as conn:
            conn.row_factory = sqlite3.Row
            conn.execute("BEGIN IMMEDIATE")
            columns = {row[1] for row in conn.execute("PRAGMA table_info(toll_rates)")}
            if not HERE_COLUMNS.keys() <= columns:
                raise TollRatesError("HERE列がありません。移行スクリプトを実行してください。")
            endpoints = conn.execute("SELECT rowid AS rid, from_ic_jct_name, to_ic_jct_name "
                                     "FROM toll_rates WHERE vehicle_type = ?", (vehicle_type,))
            requested = {(_key(a), _key(b)) for (a, b), _ in records}
            matches = {}
            for row in endpoints:
                a, b = row["from_ic_jct_name"], row["to_ic_jct_name"]
                if isinstance(a, str) and isinstance(b, str) and (_key(a), _key(b)) in requested:
                    matches.setdefault((_key(a), _key(b)), []).append((row["rid"], a, b))
            next_source_row = (conn.execute("SELECT COALESCE(MAX(source_row), 0) + 1 FROM toll_rates "
                                           "WHERE source_csv = 'here_api'").fetchone()[0]
                               if {"source_csv", "source_row"} <= columns else 1)
            for (a, b), info in records:
                values = {FIELD_COLUMNS[field]: _number(value, integer=field == "toll_yen")
                          for field, value in info.items() if field in FIELD_COLUMNS}
                values = {key: value for key, value in values.items() if value is not None}
                if not values:
                    continue
                values["here_search_date"] = now
                rows = matches.get((_key(a), _key(b)), [])
                exact = [r for r in rows if (_name(r[1]), _name(r[2])) == (_name(a), _name(b))]
                if exact:
                    rows = exact
                # Never update several distinct locations that share a stripped name.
                if len({(_alias_name(r[1]), _alias_name(r[2])) for r in rows}) != 1 and rows:
                    rows = []
                if rows:
                    for rid, _, _ in rows:
                        conn.execute("UPDATE toll_rates SET " + ",".join(f"{k} = ?" for k in values)
                                     + " WHERE rowid = ?", [*values.values(), rid])
                else:
                    new_row = dict(from_ic_jct_name=a, to_ic_jct_name=b, vehicle_type=vehicle_type,
                                   time=0, search_date=now[:10], **values)
                    if "source_csv" in columns:
                        new_row["source_csv"] = "here_api"
                    if "source_row" in columns:
                        new_row["source_row"] = next_source_row
                        next_source_row += 1
                    selected = {k: v for k, v in new_row.items() if k in columns}
                    cursor = conn.execute("INSERT INTO toll_rates (" + ",".join(selected) + ") VALUES ("
                                          + ",".join("?" for _ in selected) + ")", list(selected.values()))
                    matches.setdefault((_key(a), _key(b)), []).append((cursor.lastrowid, a, b))
                saved += 1
            conn.commit()
    except sqlite3.Error as exc:
        raise TollRatesError(f"HERE取得結果の保存に失敗しました: {exc}") from exc
    return saved
