"""Operational SQLite store, deliberately separate from the read-only tariff DB."""
import hashlib
import json
import logging
import sqlite3
import time
import zlib
from contextlib import contextmanager
from pathlib import Path

from app.config import settings
from app.services.access_names import access_key

logger = logging.getLogger('highway_route')
ROOT = Path(__file__).resolve().parents[2]


@contextmanager
def database():
    path = ROOT / settings.osrm_runtime_db_path
    if path.resolve() == (ROOT / settings.toll_rates_db_path).resolve():
        raise OSError('運用DBと料金DBには別のパスを指定してください。')
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path, timeout=0.2)
    try:
        conn.execute('PRAGMA journal_mode=WAL')
        conn.executescript('''
        CREATE TABLE IF NOT EXISTS route_cache (
            key TEXT PRIMARY KEY, expires REAL NOT NULL, created REAL NOT NULL,
            payload BLOB NOT NULL);
        CREATE TABLE IF NOT EXISTS access_issues (
            key TEXT PRIMARY KEY, name TEXT NOT NULL, lat REAL, lng REAL,
            role TEXT NOT NULL, reason TEXT NOT NULL, first_seen REAL NOT NULL,
            last_seen REAL NOT NULL, occurrences INTEGER NOT NULL,
            status TEXT NOT NULL, catalog_version TEXT NOT NULL, note TEXT NOT NULL DEFAULT '');
        ''')
        yield conn
        conn.commit()
    finally:
        conn.close()


def fingerprint(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False,
                                     separators=(',', ':')).encode()).hexdigest()


def cache_get(key):
    try:
        with database() as conn:
            row = conn.execute('SELECT payload FROM route_cache WHERE key=? AND expires>?',
                               (key, time.time())).fetchone()
        if row:
            return json.loads(zlib.decompress(row[0]))
    except (OSError, sqlite3.Error, ValueError, zlib.error):
        logger.warning('OSRM cache read failed; querying OSRM instead', exc_info=True)
    return None


def cache_put(key, payload):
    try:
        blob = zlib.compress(json.dumps(payload, separators=(',', ':')).encode())
        if len(blob) > settings.osrm_cache_max_bytes:
            return
        now = time.time()
        with database() as conn:
            conn.execute('DELETE FROM route_cache WHERE expires<=?', (now,))
            conn.execute('INSERT OR REPLACE INTO route_cache VALUES (?,?,?,?)',
                         (key, now + settings.osrm_cache_ttl_seconds, now, blob))
            sizes = conn.execute('SELECT key,length(payload) FROM route_cache ORDER BY created DESC').fetchall()
            total = 0
            remove = []
            for i, (identity, size) in enumerate(sizes):
                total += size
                if i >= settings.osrm_cache_max_entries or total > settings.osrm_cache_max_bytes:
                    remove.append((identity,))
            conn.executemany('DELETE FROM route_cache WHERE key=?', remove)
    except (OSError, sqlite3.Error):
        logger.warning('OSRM cache write failed; routing result is unaffected', exc_info=True)


def record_access(name, anchor, role, reason, catalog_version, *, status="open", note=""):
    """One row per local IC/role, reopen on recurrence; None reason resolves on observation."""
    if status not in {"open", "not_applicable"}:
        raise ValueError("invalid issue status")
    lat, lng = anchor or (None, None)
    identity = fingerprint([access_key(name), round(lat, 5) if lat is not None else None,
                            round(lng, 5) if lng is not None else None, role])
    now = time.time()
    try:
        with database() as conn:
            if reason is None:
                conn.execute("UPDATE access_issues SET status='resolved',catalog_version=? WHERE key=?",
                             (catalog_version, identity))
            else:
                conn.execute('''INSERT INTO access_issues
                    (key,name,lat,lng,role,reason,first_seen,last_seen,occurrences,status,catalog_version,note)
                    VALUES (?,?,?,?,?,?,?,?,1,?,?,?)
                    ON CONFLICT(key) DO UPDATE SET name=excluded.name,reason=excluded.reason,
                    last_seen=excluded.last_seen,occurrences=access_issues.occurrences+1,
                    status=excluded.status,catalog_version=excluded.catalog_version,
                    note=CASE WHEN excluded.note<>'' THEN excluded.note ELSE access_issues.note END''',
                    (identity, name, lat, lng, role, reason, now, now, status, catalog_version, note))
    except (OSError, sqlite3.Error):
        logger.warning('Access issue persistence failed name=%s role=%s', name, role, exc_info=True)
