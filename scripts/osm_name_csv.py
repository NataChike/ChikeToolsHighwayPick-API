#!/usr/bin/env python3
"""Export unresolved OSM names and transactionally import reviewed CSV mappings."""
import argparse
import csv
import json
import sqlite3
import sys
import tempfile
from datetime import datetime
from contextlib import closing
from pathlib import Path
from uuid import UUID

if __package__:
    from .osm_name_csv_support import existing_db, snapshot, backup_name, load_schema
else:
    from osm_name_csv_support import existing_db, snapshot, backup_name, load_schema

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_DB = ROOT / 'data/highway_pick.db'

FIELDS = ['id', 'osm_name', 'ic_jct_name', 'action', 'status',
          'occurrences', 'first_seen', 'last_seen']


class CsvError(RuntimeError):
    pass


def connect(db, writing=False):
    conn = sqlite3.connect(db.as_uri() + ('?mode=rw' if writing else '?mode=ro'),
                           uri=True, timeout=15, isolation_level=None)
    conn.execute('PRAGMA foreign_keys=ON')
    return conn


def write_csv(path, fields, rows):
    path = Path(path).expanduser().resolve()
    path.parent.mkdir(parents=True, exist_ok=True)
    # A fresh output name avoids accidentally replacing an edited review file.
    with path.open('x', encoding='utf-8-sig', newline='') as stream:
        writer = csv.DictWriter(stream, fieldnames=fields)
        writer.writeheader()
        writer.writerows(rows)
    return str(path)


def export_csv(db, out, names_out=None, include_all=False):
    db = existing_db(db)
    schema = load_schema()
    outputs = [Path(p).expanduser().resolve() for p in (out, names_out) if p]
    if len(set(outputs)) != len(outputs) or db in outputs:
        raise CsvError('DBと出力先、2つのCSV出力先には別のパスを指定してください。')
    for path in outputs:
        if path.exists():
            raise CsvError(f'出力先が既に存在します。別名を指定してください: {path}')
    with closing(connect(db)) as conn:
        conn.execute('BEGIN')
        schema.check_schema(conn)
        observations = schema.list_observations(conn, schema.tariff_key)
        rows = [{key: ('' if key in ('action', 'ic_jct_name') else entry[key]) for key in FIELDS}
                for entry in observations if include_all or entry['status'] == 'open']
        known = sorted(schema.NameIndex(conn, schema.tariff_key).known)
    result = {'mode': 'export', 'database': str(db), 'rows': len(rows),
              'csv': write_csv(out, FIELDS, rows)}
    if names_out:
        result['toll_names_csv'] = write_csv(names_out, ['ic_jct_name'],
                                            ({'ic_jct_name': name} for name in known))
        result['toll_names_count'] = len(known)
    return result


def read_actions(path):
    actions, errors, seen_names, seen_ids = [], [], set(), set()
    with Path(path).expanduser().open(encoding='utf-8-sig', newline='') as stream:
        reader = csv.DictReader(stream)
        fields = reader.fieldnames or []
        if len(set(fields)) != len(fields) or not {'id', 'osm_name', 'ic_jct_name', 'action'} <= set(fields):
            raise CsvError('CSVヘッダーには重複のないid,osm_name,ic_jct_name,actionが必要です。')
        for line, row in enumerate(reader, 2):
            try:
                if None in row or any(value is None for value in row.values()):
                    raise CsvError('列数がヘッダーと一致しません。')
                action = row['action'].strip().lower()
                if action == '料金表に存在しない' or (not action and row.get('status', '').strip() == '料金表に存在しない'):
                    action = 'no_tariff'
                if not action:
                    continue
                if action not in ('resolve', 'ignore', 'no_tariff', 'reopen'):
                    raise CsvError('actionはresolve、ignore、no_tariff（料金表に存在しない）、reopen、または空欄にしてください。')
                identity, raw = row['id'], row['osm_name']
                try:
                    UUID(identity)
                except ValueError:
                    raise CsvError('idは出力されたUUIDを変更せず指定してください。') from None
                if not raw or raw != raw.strip():
                    raise CsvError('osm_nameは空欄不可です。出力された値を変更しないでください。')
                if raw in seen_names or identity in seen_ids:
                    raise CsvError('同じUUIDまたはOSM名に複数の操作が指定されています。')
                canonical = row['ic_jct_name'].strip()
                if action == 'resolve' and not canonical:
                    raise CsvError('resolveにはic_jct_nameが必要です。')
                if action in ('ignore', 'no_tariff', 'reopen') and canonical:
                    raise CsvError('ignore/no_tariff/reopenのic_jct_nameは空欄にしてください。')
                seen_names.add(raw)
                seen_ids.add(identity)
                actions.append({'line': line, 'id': identity, 'osm_name': raw,
                                'ic_jct_name': canonical, 'action': action})
            except CsvError as exc:
                errors.append(f'{line}行目: {exc}')
    if errors:
        raise CsvError('\n'.join(errors))
    return actions


def apply_actions(conn, schema, actions, match_by_name=False):
    schema.check_schema(conn)
    if not schema.table_exists(conn, 'ic_jct_pricing_exclusions'):
        raise CsvError('新しい状態に対応するDB移行が必要です。osm_name_csv_support.py --db 対象DB を実行してください。')
    results, errors = [], []
    for item in actions:
        conn.execute('SAVEPOINT csv_row')
        try:
            identity, raw, canonical = item['id'], item['osm_name'], item['ic_jct_name']
            row = conn.execute('SELECT id,osm_name,status FROM not_found_ic_jct WHERE id=?',
                               (identity,)).fetchone()
            if row and row[1] != raw:
                raise CsvError('UUIDに対応するOSM名が一致しません。')
            if row is None:
                if not match_by_name:
                    raise CsvError('UUIDが対象DBにありません。別DBへの反映時だけ--match-by-nameを指定できます。')
                row = conn.execute('SELECT id,osm_name,status FROM not_found_ic_jct WHERE osm_name=?',
                                   (raw,)).fetchone()
            if item['action'] == 'no_tariff':
                schema.set_no_tariff(conn, schema.tariff_key, raw)
                outcome = '料金表に存在しない'
            elif item['action'] == 'reopen':
                schema.clear_no_tariff(conn, schema.tariff_key, raw)
                if row:
                    conn.execute("UPDATE not_found_ic_jct SET status='open',master_id=NULL WHERE id=?", (row[0],))
                schema.refresh_records(conn, schema.tariff_key)
                outcome = 'reopened'
            elif item['action'] == 'resolve':
                known = schema.NameIndex(conn, schema.tariff_key).known
                if canonical not in known:
                    raise CsvError('ic_jct_nameがtollsの正式名と完全一致しません。料金名称一覧を確認してください。')
                existing = conn.execute('SELECT ic_jct_name FROM ic_jct_master WHERE osm_name=?',
                                        (raw,)).fetchone()
                master_id = schema.register_alias(conn, schema.tariff_key, raw, canonical)
                if row:
                    # Explicit resolution takes precedence over a previous ignored state.
                    conn.execute("UPDATE not_found_ic_jct SET status='resolved',master_id=? WHERE id=?",
                                 (master_id, row[0]))
                outcome = 'existing_mapping' if existing else 'mapping_added'
            else:
                # Ignoring a queue record must not leave an active alias for that name.
                index = schema.NameIndex(conn, schema.tariff_key)
                if index.resolve(raw)[0] is not None or conn.execute(
                        'SELECT 1 FROM ic_jct_master WHERE osm_name=?', (raw,)).fetchone():
                    raise CsvError('既に解決可能な名称です。ignoreで既存対応を削除することはできません。')
                schema.clear_no_tariff(conn, schema.tariff_key, raw)
                if row:
                    conn.execute("UPDATE not_found_ic_jct SET status='ignored',master_id=NULL WHERE id=?",
                                 (row[0],))
                outcome = 'ignored' if row else 'no_local_queue'
            conn.execute('RELEASE csv_row')
            results.append(dict(item, target_id=row[0] if row else None, result=outcome))
        except (CsvError, schema.NameMasterError, sqlite3.Error) as exc:
            conn.execute('ROLLBACK TO csv_row')
            conn.execute('RELEASE csv_row')
            errors.append(f"{item['line']}行目 ({item['osm_name']}): {exc}")
    # A later normalized alias must not silently undo an earlier ignore action.
    final_index = schema.NameIndex(conn, schema.tariff_key)
    for item in actions:
        if item['action'] == 'ignore' and final_index.resolve(item['osm_name'])[0] is not None:
            errors.append(f"{item['line']}行目 ({item['osm_name']}): CSV内の対応登録とignoreが競合しています。")
    if errors:
        raise CsvError('\n'.join(errors) + '\nCSV全体を取り消しました。DBへの反映はありません。')
    if conn.execute('PRAGMA foreign_key_check').fetchone():
        raise CsvError('外部キー整合性検査に失敗しました。')
    return results


def import_csv(db, csv_path, dry_run=False, match_by_name=False, backup_to=None):
    db = existing_db(db)
    actions = read_actions(csv_path)
    schema = load_schema()
    if dry_run:
        with tempfile.TemporaryDirectory(prefix='osm-csv-check-') as directory:
            copy = snapshot(db, Path(directory) / 'check.db')
            with closing(connect(copy, writing=True)) as conn:
                conn.execute('BEGIN IMMEDIATE')
                try:
                    results = apply_actions(conn, schema, actions, match_by_name)
                finally:
                    if conn.in_transaction:
                        conn.execute('ROLLBACK')
        backup = None
    else:
        with closing(connect(db, writing=True)) as conn:
            conn.execute('BEGIN IMMEDIATE')
            try:
                # Validate the entire file first within the same write lock.
                conn.execute('SAVEPOINT preview')
                results = apply_actions(conn, schema, actions, match_by_name)
                conn.execute('ROLLBACK TO preview')
                conn.execute('RELEASE preview')
                backup = str(snapshot(db, backup_to or backup_name(db, 'name-csv'))) if actions else None
                results = apply_actions(conn, schema, actions, match_by_name)
                conn.execute('COMMIT')
            except BaseException:
                if conn.in_transaction:
                    conn.execute('ROLLBACK')
                raise
    return {'mode': 'dry-run' if dry_run else 'imported', 'database': str(db),
            'processed': len(results), 'backup': backup, 'rows': results}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    subs = parser.add_subparsers(dest='command', required=True)
    export = subs.add_parser('export', help='未解決名をCSV出力')
    export.add_argument('--db', type=Path, default=DEFAULT_DB)
    export.add_argument('--out', type=Path, help='既定はAPIのdata/osm-name-review-日時/pending.csv')
    export.add_argument('--names-out', type=Path, help='tollsに存在する正式名一覧も出力')
    export.add_argument('--all', action='store_true', help='解決済み・対象外の記録も出力')
    importer = subs.add_parser('import', help='確認済みCSVの検証・取り込み')
    importer.add_argument('--db', type=Path, default=DEFAULT_DB)
    importer.add_argument('--csv', required=True, type=Path)
    importer.add_argument('--dry-run', action='store_true')
    importer.add_argument('--match-by-name', action='store_true', help='別DBへOSM名で反映。存在しない不足履歴は作らない')
    importer.add_argument('--backup-to', type=Path)
    args = parser.parse_args(argv)
    try:
        if args.command == 'export':
            out = args.out or ROOT / 'data' / datetime.now().strftime('osm-name-review-%Y%m%d-%H%M%S-%f') / 'pending.csv'
            names_out = args.names_out or out.parent / 'toll_names.csv'
            result = export_csv(args.db, out, names_out, args.all)
        else:
            result = import_csv(args.db, args.csv, args.dry_run, args.match_by_name, args.backup_to)
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0
    except (OSError, ValueError, csv.Error, sqlite3.Error, RuntimeError) as exc:
        print('CSV操作を中止しました: ' + str(exc), file=sys.stderr)
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
