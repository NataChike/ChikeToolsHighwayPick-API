"""Maintain confirmed OSM aliases and inspect the separate missing-name queue."""
import argparse
import json
import sqlite3
import sys
from contextlib import closing
from pathlib import Path

from app.config import settings
from app.services import ic_jct_names, toll_rates
ROOT=Path(__file__).resolve().parents[1]


def main(argv=None):
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--db',type=Path,default=ROOT/settings.toll_rates_db_path)
    actions=parser.add_mutually_exclusive_group()
    actions.add_argument('--init',action='store_true',help='作成または前版からの移行')
    actions.add_argument('--add',action='store_true',help='確認済みの対応を登録')
    actions.add_argument('--resolve',metavar='UUID',help='不足レコードを正式名へ対応付け')
    actions.add_argument('--set',type=int,dest='master_id',help='既存マスターIDの対応を修正')
    actions.add_argument('--no-tariff',metavar='UUID',help='料金表に存在しない地点として料金計算から除外')
    actions.add_argument('--ignore',metavar='UUID',help='ICでない地点などを対象外にする')
    actions.add_argument('--reopen',metavar='UUID',help='対象外の不足レコードを再確認する')
    actions.add_argument('--refresh',action='store_true',help='直接編集後の解決状態を再判定')
    actions.add_argument('--list-master',action='store_true',help='確認済み対応の一覧')
    parser.add_argument('--osm-name',help='元のOSM名（--addで指定）')
    parser.add_argument('--name',help='tollsに存在する正式名称')
    parser.add_argument('--all',action='store_true',help='解決済み・対象外の不足記録も表示')
    args=parser.parse_args(argv)
    if (args.add or args.resolve or args.master_id is not None) and not args.name:
        parser.error('--nameを指定してください。')
    if args.add and not args.osm_name:parser.error('--addには--osm-nameが必要です。')
    writing=any((args.init,args.add,args.resolve,args.master_id is not None,args.ignore,args.reopen,args.no_tariff,args.refresh))
    try:
        with closing(sqlite3.connect(args.db.expanduser().resolve().as_uri()+('?mode=rw' if writing else '?mode=ro'),
                                     uri=True,timeout=3,isolation_level=None)) as conn:
            conn.execute('PRAGMA foreign_keys=ON')
            if writing:
                conn.execute('BEGIN IMMEDIATE')
                try:
                    if args.init:
                        result=ic_jct_names.initialize(conn,toll_rates._key)
                    else:
                        ic_jct_names.check_schema(conn)
                        if args.refresh:
                            ic_jct_names.refresh_records(conn,toll_rates._key);result={'refreshed':True}
                        elif args.add:
                            result={'master_id':ic_jct_names.register_alias(conn,toll_rates._key,args.osm_name,args.name)}
                        elif args.resolve:
                            row=conn.execute('SELECT osm_name FROM not_found_ic_jct WHERE id=?',(args.resolve,)).fetchone()
                            if not row:raise ic_jct_names.NameMasterError('不足レコードのUUIDが見つかりません。')
                            result={'master_id':ic_jct_names.register_alias(conn,toll_rates._key,row[0],args.name,replace=True)}
                        elif args.master_id is not None:
                            row=conn.execute('SELECT osm_name FROM ic_jct_master WHERE id=?',(args.master_id,)).fetchone()
                            if not row:raise ic_jct_names.NameMasterError('指定したマスターIDが見つかりません。')
                            result={'master_id':ic_jct_names.register_alias(conn,toll_rates._key,row[0],args.name,replace=True)}
                        else:
                            identity=args.ignore or args.reopen or args.no_tariff
                            row=conn.execute('SELECT osm_name FROM not_found_ic_jct WHERE id=?',(identity,)).fetchone()
                            if not row:raise ic_jct_names.NameMasterError('不足レコードのUUIDが見つかりません。')
                            if args.no_tariff:
                                ic_jct_names.set_no_tariff(conn,toll_rates._key,row[0])
                            else:
                                ic_jct_names.clear_no_tariff(conn,toll_rates._key,row[0])
                            status=ic_jct_names.NO_TARIFF if args.no_tariff else ('ignored' if args.ignore else 'open')
                            changed=conn.execute('UPDATE not_found_ic_jct SET status=?,master_id=NULL WHERE id=?',(status,identity))
                            if changed.rowcount!=1:raise ic_jct_names.NameMasterError('不足レコードのUUIDが見つかりません。')
                            result={'id':identity,'status':status}
                    conn.execute('COMMIT')
                except BaseException:
                    conn.execute('ROLLBACK');raise
                print(json.dumps(result,ensure_ascii=False,indent=2))
                return
            ic_jct_names.check_schema(conn)
            if args.list_master:
                rows=[dict(id=r[0],osm_name=r[1],ic_jct_name=r[2]) for r in conn.execute(
                    'SELECT id,osm_name,ic_jct_name FROM ic_jct_master ORDER BY id')]
            else:
                rows=ic_jct_names.list_observations(conn,toll_rates._key)
                if not args.all:rows=[r for r in rows if r['status']=='open']
            print(json.dumps(rows,ensure_ascii=False,indent=2))
    except (sqlite3.Error,OSError,ValueError,ic_jct_names.NameMasterError) as exc:
        print('名称マスター操作に失敗しました: '+str(exc),file=sys.stderr)
        raise SystemExit(1) from None


if __name__=='__main__':main()
