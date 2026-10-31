#!/usr/bin/env python3
"""Standard-library-only DB migration; no API settings, server or .env required."""
import argparse
import importlib.util
import json
import os
import sqlite3
import sys
import tempfile
from contextlib import closing
from datetime import datetime
from pathlib import Path
from uuid import uuid4


class MigrationError(RuntimeError):
    pass


def load_schema():
    path=Path(__file__).resolve().parents[1]/'app/services/ic_jct_names.py'
    if not path.is_file():raise MigrationError('同梱app/services/ic_jct_names.pyが必要です。ZIPのフォルダー構成を保持してください。')
    spec=importlib.util.spec_from_file_location('_osm_name_schema',path)
    module=importlib.util.module_from_spec(spec);spec.loader.exec_module(module)
    return module


def existing_db(path):
    path=Path(path).expanduser().resolve()
    if not path.is_file():raise MigrationError(f'DBが見つかりません: {path}')
    return path


def snapshot(source,target):
    """Consistent SQLite backup including WAL; never replace an existing backup."""
    source=existing_db(source);target=Path(target).expanduser().resolve()
    if source==target:raise MigrationError('DBとバックアップに同じパスは指定できません。')
    target.parent.mkdir(parents=True,exist_ok=True)
    # Reserve the final name to prevent two invocations overwriting one backup.
    try:fd=os.open(target,os.O_CREAT|os.O_EXCL|os.O_WRONLY,0o600)
    except FileExistsError:raise MigrationError(f'バックアップ先が既に存在します: {target}') from None
    os.close(fd)
    temporary=None
    try:
        fd,tempname=tempfile.mkstemp(prefix='.'+target.name+'.',suffix='.tmp',dir=target.parent)
        os.close(fd);temporary=Path(tempname)
        with closing(sqlite3.connect(source.as_uri()+'?mode=ro',uri=True,timeout=15)) as src:
            with closing(sqlite3.connect(temporary)) as dst:
                src.backup(dst)
                if dst.execute('PRAGMA quick_check').fetchone()[0]!='ok':raise MigrationError('バックアップ整合性検査に失敗しました。')
        os.replace(temporary,target)
        return target
    except BaseException:
        target.unlink(missing_ok=True);raise
    finally:
        if temporary is not None:temporary.unlink(missing_ok=True)


def backup_name(db,label='backup'):
    return db.with_name(f'{db.stem}.{label}-{datetime.now():%Y%m%d-%H%M%S}-{uuid4().hex[:10]}.db')


def table_counts(conn,schema):
    result={}
    for name in ('tolls','ic_jct_master','not_found_ic_jct'):
        if schema.table_exists(conn,name):result[name]=conn.execute(f'SELECT count(*) FROM {name}').fetchone()[0]
    return result


def apply_schema(conn,schema):
    before=table_counts(conn,schema)
    result=schema.initialize(conn,schema.tariff_key)
    if conn.execute('PRAGMA quick_check').fetchone()[0]!='ok':raise MigrationError('移行後の整合性検査に失敗しました。')
    after=table_counts(conn,schema)
    if before.get('tolls')!=after.get('tolls'):raise MigrationError('料金行数が変わったため移行を取り消します。')
    return dict(result,before=before,after=after)


def migrate(db,*,dry_run=False,backup_to=None):
    db=existing_db(db);schema=load_schema()
    if dry_run:
        # Simulate ALTER/CREATE on a temporary snapshot, leaving the input DB untouched.
        with tempfile.TemporaryDirectory(prefix='osm-name-check-') as directory:
            copy=snapshot(db,Path(directory)/'check.db')
            with closing(sqlite3.connect(copy,isolation_level=None)) as conn:
                conn.execute('PRAGMA foreign_keys=ON');conn.execute('BEGIN IMMEDIATE')
                try:result=apply_schema(conn,schema)
                finally:
                    if conn.in_transaction:conn.execute('ROLLBACK')
        return dict(mode='dry-run',database=str(db),backup=None,**result)
    backup_to=Path(backup_to).expanduser().resolve() if backup_to else backup_name(db)
    with closing(sqlite3.connect(db.as_uri()+'?mode=rw',uri=True,timeout=15,isolation_level=None)) as conn:
        conn.execute('PRAGMA foreign_keys=ON');conn.execute('BEGIN IMMEDIATE')
        try:
            # No DB writes yet. Reserved write lock prevents concurrent writers.
            backup=snapshot(db,backup_to)
            result=apply_schema(conn,schema)
            conn.execute('COMMIT')
        except BaseException:
            if conn.in_transaction:conn.execute('ROLLBACK')
            raise
    return dict(mode='applied',database=str(db),backup=str(backup),**result)


def restore(db,source,*,backup_to=None):
    db=existing_db(db);source=existing_db(source)
    if db==source:raise MigrationError('復元元と復元先に同じDBは指定できません。')
    with closing(sqlite3.connect(source.as_uri()+'?mode=ro',uri=True)) as src:
        if src.execute('PRAGMA quick_check').fetchone()[0]!='ok':raise MigrationError('復元元DBの整合性検査に失敗しました。')
    safety=snapshot(db,Path(backup_to) if backup_to else backup_name(db,'before-restore'))
    with closing(sqlite3.connect(source.as_uri()+'?mode=ro',uri=True)) as src:
        with closing(sqlite3.connect(db.as_uri()+'?mode=rw',uri=True,timeout=15)) as dst:
            src.backup(dst)
            if dst.execute('PRAGMA quick_check').fetchone()[0]!='ok':raise MigrationError('復元後の整合性検査に失敗しました。')
    return dict(mode='restored',database=str(db),restored_from=str(source),backup=str(safety))


def main(argv=None):
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--db',type=Path,required=True,help='更新する既存highway_pick.db')
    actions=parser.add_mutually_exclusive_group()
    actions.add_argument('--dry-run',action='store_true',help='一時コピーで検証し、元DBを変更しない')
    actions.add_argument('--backup-only',action='store_true',help='バックアップのみ')
    actions.add_argument('--restore-from',type=Path,help='指定バックアップから復元（API停止中に実行）')
    parser.add_argument('--backup-to',type=Path,help='バックアップ先。既存ファイルは上書きしない')
    args=parser.parse_args(argv)
    try:
        if args.backup_only:
            db=existing_db(args.db);target=snapshot(db,args.backup_to or backup_name(db))
            result=dict(mode='backup-only',database=str(db),backup=str(target))
        elif args.restore_from:result=restore(args.db,args.restore_from,backup_to=args.backup_to)
        else:result=migrate(args.db,dry_run=args.dry_run,backup_to=args.backup_to)
    except (OSError,ValueError,sqlite3.Error,MigrationError,RuntimeError) as exc:
        print('DB操作を中止しました: '+str(exc),file=sys.stderr);return 1
    print(json.dumps(result,ensure_ascii=False,indent=2));return 0


if __name__=='__main__':raise SystemExit(main())
