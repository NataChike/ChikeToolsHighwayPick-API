
CREATE TABLE IF NOT EXISTS ic_jct_master (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    osm_name TEXT NOT NULL UNIQUE,
    ic_jct_name TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS ic_jct_master_canonical_v2 ON ic_jct_master(ic_jct_name);
CREATE TABLE IF NOT EXISTS not_found_ic_jct (
    id TEXT PRIMARY KEY NOT NULL,
    osm_name TEXT NOT NULL UNIQUE,
    first_seen TEXT NOT NULL,
    last_seen TEXT NOT NULL,
    occurrences INTEGER NOT NULL DEFAULT 1 CHECK(occurrences >= 1),
    status TEXT NOT NULL DEFAULT 'open' CHECK(status IN ('open','resolved','ignored')),
    master_id INTEGER REFERENCES ic_jct_master(id) ON DELETE SET NULL
);
CREATE INDEX IF NOT EXISTS not_found_ic_jct_status_v2 ON not_found_ic_jct(status,last_seen);
