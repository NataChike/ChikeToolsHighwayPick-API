"""Confirmed OSM-to-tariff aliases and a separate unresolved-name queue."""
from collections import defaultdict
from datetime import datetime, timezone
from uuid import uuid4
import unicodedata

from app.models.name_stats import NameStats

NO_TARIFF = '料金表に存在しない'

SCHEMA = '''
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
    status TEXT NOT NULL DEFAULT 'open' CHECK(status IN ('open','resolved','ignored','料金表に存在しない')),
    master_id INTEGER REFERENCES ic_jct_master(id) ON DELETE SET NULL
);
CREATE INDEX IF NOT EXISTS not_found_ic_jct_status_v2 ON not_found_ic_jct(status,last_seen);
CREATE TABLE IF NOT EXISTS ic_jct_pricing_exclusions (
    osm_name TEXT PRIMARY KEY NOT NULL,
    reason TEXT NOT NULL CHECK(reason='料金表に存在しない')
);
'''


def tariff_key(value):
    value="".join(unicodedata.normalize("NFKC",value).casefold().split())
    if value=="川口jct(浦和本線)":value="川口jct"
    for suffix in ("インターチェンジ","ジャンクション","jct","ic"):
        if value.endswith(suffix):return value[:-len(suffix)]
    return value


class NameMasterError(RuntimeError):
    pass


def table_exists(conn, table):
    return conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",(table,)).fetchone() is not None


def columns(conn, table):
    return {row[1]:row for row in conn.execute(f'PRAGMA table_info({table})')}


def check_schema(conn):
    for table, required in (
        ('ic_jct_master',{'id','osm_name','ic_jct_name'}),
        ('not_found_ic_jct',{'id','osm_name','first_seen','last_seen','occurrences','status','master_id'}),
    ):
        info=columns(conn,table)
        if not required <= set(info) or not info['id'][5]:
            raise NameMasterError(f'{table}が未作成または構成が不正です。scripts.ic_jct_master --initを実行してください。')


class NameIndex:
    def __init__(self, conn, key):
        self.key=key
        self.excluded_names=pricing_excluded_names(conn)
        self.known={row[0] for row in conn.execute('SELECT from_name FROM tolls UNION SELECT to_name FROM tolls')
                    if isinstance(row[0],str) and row[0].strip()}
        self.known_keys=defaultdict(set)
        for name in self.known:self.known_keys[key(name)].add(name)
        self.aliases=defaultdict(set)
        self.master_ids=defaultdict(set)
        if not table_exists(conn,'ic_jct_master'):return
        if not {'id','osm_name','ic_jct_name'} <= set(columns(conn,'ic_jct_master')):
            raise NameMasterError('旧名称マスターを移行するためscripts.ic_jct_master --initを実行してください。')
        for identity,osm,canonical in conn.execute('SELECT id,osm_name,ic_jct_name FROM ic_jct_master'):
            if not isinstance(osm,str) or not osm.strip():continue
            targets=self.targets(canonical)
            self.aliases[key(osm)].update(targets)
            for target in targets:self.master_ids[(key(osm),target)].add(identity)

    def targets(self, name):
        if not isinstance(name,str) or not name.strip():return set()
        if name in self.known:return {name}
        return self.known_keys.get(self.key(name),set())

    def resolve(self, name):
        if name in self.excluded_names:return None,"not_in_tariff"
        if name in self.known:return name,None
        explicit=self.aliases.get(self.key(name),set())
        if len(explicit)==1:return next(iter(explicit)),None
        if len(explicit)>1:return None,'ambiguous_alias'
        direct=self.targets(name)
        if len(direct)==1:return next(iter(direct)),None
        return None,'ambiguous_name' if direct else 'not_in_tolls'

    def master_id(self, name, canonical):
        if name in self.known:return None
        ids=self.master_ids.get((self.key(name),canonical),set())
        return next(iter(ids)) if len(ids)==1 else None


def pricing_excluded_names(conn):
    names=set()
    if table_exists(conn,'ic_jct_pricing_exclusions'):
        names.update(row[0] for row in conn.execute('SELECT osm_name FROM ic_jct_pricing_exclusions'))
    if {'osm_name','status'} <= set(columns(conn,'not_found_ic_jct')):
        names.update(row[0] for row in conn.execute('SELECT osm_name FROM not_found_ic_jct WHERE status=?',(NO_TARIFF,)))
    return names


def migrate_queue_status(conn):
    row=conn.execute("SELECT sql FROM sqlite_master WHERE type='table' AND name='not_found_ic_jct'").fetchone()
    if not row or NO_TARIFF in row[0]:return False
    expected={'id','osm_name','first_seen','last_seen','occurrences','status','master_id'}
    if set(columns(conn,'not_found_ic_jct')) != expected:
        raise NameMasterError('不足テーブルに未対応の列があるため、状態の移行を中止します。')
    if table_exists(conn,'not_found_ic_jct_status_upgrade'):
        raise NameMasterError('状態移行用の一時テーブルが既に存在します。')
    create=next(statement for statement in SCHEMA.split(';') if 'CREATE TABLE IF NOT EXISTS not_found_ic_jct (' in statement)
    conn.execute(create.replace('IF NOT EXISTS not_found_ic_jct (','not_found_ic_jct_status_upgrade ('))
    fields='id,osm_name,first_seen,last_seen,occurrences,status,master_id'
    conn.execute(f'INSERT INTO not_found_ic_jct_status_upgrade({fields}) SELECT {fields} FROM not_found_ic_jct')
    conn.execute('DROP TABLE not_found_ic_jct')
    conn.execute('ALTER TABLE not_found_ic_jct_status_upgrade RENAME TO not_found_ic_jct')
    return True


def set_no_tariff(conn, key, raw):
    check_schema(conn)
    conn.execute('INSERT INTO ic_jct_pricing_exclusions(osm_name,reason) VALUES(?,?) '
                 'ON CONFLICT(osm_name) DO UPDATE SET reason=excluded.reason',(raw,NO_TARIFF))
    conn.execute('UPDATE not_found_ic_jct SET status=?,master_id=NULL WHERE osm_name=?',(NO_TARIFF,raw))


def clear_no_tariff(conn, key, raw):
    if table_exists(conn,'ic_jct_pricing_exclusions'):
        conn.execute('DELETE FROM ic_jct_pricing_exclusions WHERE osm_name=?',(raw,))
    conn.execute("UPDATE not_found_ic_jct SET status='open',master_id=NULL WHERE osm_name=? AND status=?",(raw,NO_TARIFF))


def initialize(conn, key):
    """Transactional, repeatable migration; caller owns BEGIN/COMMIT/ROLLBACK."""
    if not {'from_name','to_name'} <= set(columns(conn,'tolls')):
        raise NameMasterError('既存tollsを確認できないため、名称テーブルを作成しません。')
    legacy=[]
    old_columns=columns(conn,'ic_jct_master')
    migrated=False
    if old_columns and 'osm_name' not in old_columns:
        if not {'id','ic_jct_name','nominatim_name','abr_name'} <= set(old_columns):
            raise NameMasterError('未対応の旧マスター構成です。データを変更せず中止します。')
        if table_exists(conn,'ic_jct_master_legacy') or table_exists(conn,'ic_jct_name_observations_legacy'):
            raise NameMasterError('旧テーブル退避先が既にあります。上書きせず中止します。')
        if table_exists(conn,'ic_jct_name_observations'):
            legacy=conn.execute('SELECT o.observed_name,o.first_seen,o.last_seen,o.occurrences,m.ic_jct_name '
                                'FROM ic_jct_name_observations o LEFT JOIN ic_jct_master m ON m.id=o.master_id '
                                "WHERE o.source='osm' ORDER BY o.id").fetchall()
        # SQLite updates the old observation FK to the archived master on rename.
        conn.execute('ALTER TABLE ic_jct_master RENAME TO ic_jct_master_legacy')
        if table_exists(conn,'ic_jct_name_observations'):
            conn.execute('ALTER TABLE ic_jct_name_observations RENAME TO ic_jct_name_observations_legacy')
        migrated=True
    status_upgraded=migrate_queue_status(conn)
    for statement in SCHEMA.split(';'):
        if statement.strip():conn.execute(statement)
    check_schema(conn)
    if legacy:
        index=NameIndex(conn,key)
        for raw,first,last,count,old_canonical in legacy:
            if not isinstance(raw,str) or not raw.strip():continue
            raw=raw.strip()
            targets=index.targets(old_canonical)
            if len(targets)==1 and raw not in index.known and isinstance(old_canonical,str) and old_canonical.strip()!=raw:
                canonical=next(iter(targets))
                conn.execute('INSERT OR IGNORE INTO ic_jct_master(osm_name,ic_jct_name) VALUES(?,?)',(raw,canonical))
            conn.execute('INSERT INTO not_found_ic_jct(id,osm_name,first_seen,last_seen,occurrences,status) '
                         "VALUES(?,?,?,?,?,'open') ON CONFLICT(osm_name) DO NOTHING",
                         (str(uuid4()),raw,first,last,max(1,int(count))))
        refresh_records(conn,key)
    return {'legacy_archived':migrated,'osm_observations_migrated':len(legacy),'status_upgraded':status_upgraded}


def refresh_records(conn,key):
    check_schema(conn)
    index=NameIndex(conn,key)
    for identity,raw,status in conn.execute('SELECT id,osm_name,status FROM not_found_ic_jct').fetchall():
        resolved,_=index.resolve(raw)
        new_status=NO_TARIFF if raw in index.excluded_names else ('resolved' if resolved else ('ignored' if status=='ignored' else 'open'))
        master_id=index.master_id(raw,resolved) if resolved else None
        conn.execute('UPDATE not_found_ic_jct SET status=?,master_id=? WHERE id=?',(new_status,master_id,identity))


def observe(conn, osm_names, key) -> NameStats:
    """Only unresolved names enter the queue; search never auto-creates a master."""
    check_schema(conn)
    index = NameIndex(conn, key)
    now = datetime.now(timezone.utc).isoformat(timespec='seconds')

    stats = NameStats(
        observed=0,
        new_names=0,
        unresolved=0,
        ambiguous=0,
        ignored=0,
        excluded_names=[],
    )
    seen = set()

    for raw in osm_names:
        if not isinstance(raw, str) or not raw.strip():
            raise NameMasterError(
                '経路上のOSM名は空でない文字列で指定してください。'
            )

        raw = raw.strip()

        if raw in seen:
            continue

        seen.add(raw)
        stats.observed += 1

        resolved, reason = index.resolve(raw)

        old = conn.execute(
            'SELECT id,status FROM not_found_ic_jct WHERE osm_name=?',
            (raw,)
        ).fetchone()

        if raw in index.excluded_names:
            stats.excluded_names.append(raw)

            if old:
                conn.execute(
                    'UPDATE not_found_ic_jct '
                    'SET last_seen=?,occurrences=occurrences+1,status=?,master_id=NULL '
                    'WHERE id=?',
                    (now, NO_TARIFF, old[0])
                )
            else:
                conn.execute(
                    'INSERT INTO not_found_ic_jct '
                    '(id,osm_name,first_seen,last_seen,occurrences,status) '
                    'VALUES(?,?,?,?,1,?)',
                    (str(uuid4()), raw, now, now, NO_TARIFF)
                )
                stats.new_names += 1

            continue

        if resolved is not None:
            if old:
                conn.execute(
                    "UPDATE not_found_ic_jct "
                    "SET last_seen=?,occurrences=occurrences+1,status='resolved',master_id=? "
                    "WHERE id=?",
                    (now, index.master_id(raw, resolved), old[0])
                )
            continue

        if old and old[1] == 'ignored':
            conn.execute(
                'UPDATE not_found_ic_jct '
                'SET last_seen=?,occurrences=occurrences+1 WHERE id=?',
                (now, old[0])
            )
            stats.ignored += 1
            continue

        stats.unresolved += 1
        stats.ambiguous += reason in {
            'ambiguous_alias',
            'ambiguous_name'
        }

        if old:
            conn.execute(
                "UPDATE not_found_ic_jct "
                "SET last_seen=?,occurrences=occurrences+1,status='open',master_id=NULL "
                "WHERE id=?",
                (now, old[0])
            )
        else:
            conn.execute(
                'INSERT INTO not_found_ic_jct '
                '(id,osm_name,first_seen,last_seen,occurrences,status) '
                "VALUES(?,?,?,?,1,'open')",
                (str(uuid4()), raw, now, now)
            )
            stats.new_names += 1

    return stats


def register_alias(conn,key,osm_name,canonical_name,*,replace=False):
    check_schema(conn)
    if not isinstance(osm_name,str) or not osm_name.strip():raise NameMasterError('OSM名を指定してください。')
    osm_name=osm_name.strip()
    index=NameIndex(conn,key)
    targets=index.targets(canonical_name)
    if len(targets)!=1:raise NameMasterError('正式名称がtollsに存在しないか複数候補があります。')
    canonical=next(iter(targets))
    if osm_name in index.known and osm_name!=canonical:
        raise NameMasterError('料金DBと直接一致する名称を、別のICへ付け替えることはできません。')
    # Whitespace/case/IC suffix normalization must not create conflicting aliases.
    existing=index.aliases.get(key(osm_name),set())
    exact=conn.execute('SELECT id,ic_jct_name FROM ic_jct_master WHERE osm_name=?',(osm_name,)).fetchone()
    other_targets=set(existing)
    if exact and replace:
        other_targets=set()
        for raw,target in conn.execute('SELECT osm_name,ic_jct_name FROM ic_jct_master WHERE id<>?',(exact[0],)):
            if key(raw)==key(osm_name):other_targets.update(index.targets(target))
    if other_targets-{canonical}:raise NameMasterError('このOSM名は別の正式名称と競合しています。')
    if exact:
        if exact[1]!=canonical and not replace:raise NameMasterError('既存対応を変更する場合は--setを使ってください。')
        conn.execute('UPDATE ic_jct_master SET ic_jct_name=? WHERE id=?',(canonical,exact[0]))
        master_id=exact[0]
    else:
        master_id=conn.execute('INSERT INTO ic_jct_master(osm_name,ic_jct_name) VALUES(?,?)',(osm_name,canonical)).lastrowid
    clear_no_tariff(conn,key,osm_name)
    refresh_records(conn,key)
    return master_id


def list_observations(conn,key):
    check_schema(conn)
    index=NameIndex(conn,key)
    result=[]
    for row in conn.execute('SELECT id,osm_name,first_seen,last_seen,occurrences,status,master_id '
                            'FROM not_found_ic_jct ORDER BY last_seen DESC,id'):
        entry=dict(zip(('id','osm_name','first_seen','last_seen','occurrences','status','master_id'),row))
        entry['resolved_name'],entry['reason']=index.resolve(entry['osm_name'])
        result.append(entry)
    return result
