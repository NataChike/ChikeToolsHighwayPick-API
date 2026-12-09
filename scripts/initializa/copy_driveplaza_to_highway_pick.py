#!/usr/bin/env python3
"""driveplaza_fetch_resultでtollsテーブルだけを更新する。ほかのテーブルを保持し、既存DBはバックアップする。"""
import argparse
from contextlib import closing
import hashlib
import json
import os
from pathlib import Path
import re
import sqlite3
from datetime import datetime

DEFAULT_SOURCE = r'D:\Programming\ChikeToolsHighwayPick\other\distance_parallel_4workers\scripts\ic_jct_master.db'


def digest(rows):
    result = hashlib.sha256()
    for row in rows:
        result.update((json.dumps(row, ensure_ascii=True, separators=(',', ':')) + '\n').encode('utf-8'))
    return result.digest()


def copy_table(source, target):
    source, target = Path(source).resolve(), Path(target).resolve()
    if not source.is_file():
        raise ValueError(f'コピー元DBがありません: {source}')
    if source == target:
        raise ValueError('コピー元と出力先は別ファイルにしてください。')
    if target.exists() and not target.is_file():
        raise ValueError(f'出力先がファイルではありません: {target}')
    if target.exists() and os.path.samefile(source, target):
        raise ValueError('コピー元と出力先は同じファイルです。')
    if not target.parent.is_dir():
        raise ValueError(f'出力先フォルダがありません: {target.parent}')
    try:
        with closing(sqlite3.connect(source.as_uri() + '?mode=ro', uri=True, timeout=30)) as src:
            # All source reads use one snapshot, including when the source uses WAL.
            src.execute('BEGIN')
            row = src.execute("SELECT sql FROM sqlite_master WHERE type='table' AND name='driveplaza_fetch_result'").fetchone()
            if not row:
                raise ValueError('driveplaza_fetch_resultテーブルがありません。')
            create_sql, replacements = re.subn(
                r'^(CREATE\s+TABLE\s+)(?:"driveplaza_fetch_result"|driveplaza_fetch_result)(?=\s|\()',
                r'\1"tolls"', row[0], count=1, flags=re.I)
            if replacements != 1:
                raise ValueError('テーブル定義の変換に失敗しました。')
            source_columns = [r[1:] for r in src.execute('PRAGMA table_info(driveplaza_fetch_result)')]
            columns = ','.join('"' + r[0].replace('"', '""') + '"' for r in source_columns)
            order = ' ORDER BY query_key,route_no'
            query = 'SELECT ' + columns + ' FROM driveplaza_fetch_result' + order
            source_hash = hashlib.sha256()
            count = 0
            existed = target.exists()
            with closing(sqlite3.connect(target, timeout=30)) as dst:
                # Keep FK-linked child tables unchanged when replacing their parent.
                # Validate all foreign keys before committing the replacement.
                dst.execute('PRAGMA foreign_keys=OFF')
                if existed:
                    backup = target.with_name(target.name + '.backup_' + datetime.now().strftime('%Y%m%d_%H%M%S_%f'))
                    with closing(sqlite3.connect(backup)) as bak:
                        dst.backup(bak)
                    print(f'バックアップ: {backup}', flush=True)
                dst.execute('BEGIN IMMEDIATE')
                table_type = dst.execute("SELECT type FROM sqlite_master WHERE name='tolls'").fetchone()
                if table_type and table_type[0] != 'table':
                    raise ValueError('tollsはテーブルではありません。更新を中止します。')
                # Restore user-created indexes/triggers only after loading, so INSERT
                # triggers cannot change other tables during this full refresh.
                extras = dst.execute("SELECT sql FROM sqlite_master WHERE tbl_name='tolls' "
                                     "AND type IN ('index','trigger') AND sql IS NOT NULL "
                                     "ORDER BY CASE type WHEN 'index' THEN 0 ELSE 1 END").fetchall()
                other_schema = dst.execute("SELECT type,name,tbl_name,sql FROM sqlite_master "
                                           "WHERE tbl_name!='tolls' ORDER BY type,name").fetchall()
                dst.execute('DROP TABLE IF EXISTS tolls')
                dst.execute(create_sql)
                cursor = src.execute(query)
                insert = 'INSERT INTO tolls (' + columns + ') VALUES (' + ','.join('?' for _ in source_columns) + ')'
                while True:
                    batch = cursor.fetchmany(5000)
                    if not batch:
                        break
                    dst.executemany(insert, batch)
                    for record in batch:
                        source_hash.update((json.dumps(record, ensure_ascii=True, separators=(',', ':')) + '\n').encode('utf-8'))
                    count += len(batch)
                copied_hash = digest(dst.execute('SELECT ' + columns + ' FROM tolls' + order))
                if copied_hash != source_hash.digest():
                    raise ValueError('コピー元とコピー先のデータが一致しません。')
                if [r[1:] for r in dst.execute('PRAGMA table_info(tolls)')] != source_columns:
                    raise ValueError('列構成が一致しません。')
                if dst.execute('SELECT COUNT(*) FROM tolls').fetchone()[0] != count:
                    raise ValueError('件数が一致しません。')
                if dst.execute('PRAGMA integrity_check').fetchall() != [('ok',)]:
                    raise ValueError('DBの整合性チェックに失敗しました。')
                for (extra_sql,) in extras:
                    dst.execute(extra_sql)
                if dst.execute("SELECT type,name,tbl_name,sql FROM sqlite_master "
                               "WHERE tbl_name!='tolls' ORDER BY type,name").fetchall() != other_schema:
                    raise ValueError('tolls以外のテーブル定義が変化したため中止します。')
                foreign_errors = dst.execute('PRAGMA foreign_key_check').fetchmany(10)
                if foreign_errors:
                    raise ValueError(f'外部キーの整合性に問題があるため更新を取り消します: {foreign_errors}')
                dst.commit()
            src.rollback()
        return count
    except BaseException:
        # Closing an uncommitted SQLite connection rolls back DROP/CREATE/INSERT.
        # The original target and unrelated tables are kept on failure.
        raise


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--source', default=DEFAULT_SOURCE, help='コピー元DB')
    parser.add_argument('--output', help='更新先DB（省略時はコピー元と同じフォルダのhighway_pick.db）')
    args = parser.parse_args()
    source = Path(args.source).resolve()
    target = Path(args.output).resolve() if args.output else source.with_name('highway_pick.db')
    try:
        count = copy_table(source, target)
    except (sqlite3.Error, OSError, ValueError) as exc:
        parser.exit(1, f'エラー: {exc}\n')
    print(f'更新完了: {target}\n更新テーブル: tolls（ほかのテーブルは保持）\nコピー件数: {count:,}件\n全データ一致・整合性チェック: OK')


if __name__ == '__main__':
    main()
