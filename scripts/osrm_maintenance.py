"""Inspect/triage missing IC access points. Does not modify the tariff DB."""
import argparse
import datetime
import json
from pathlib import Path
import sqlite3


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--db', type=Path, default=Path(__file__).resolve().parents[1]/'data/osrm_runtime.sqlite3')
    parser.add_argument('--status', choices=['open', 'resolved', 'not_applicable', 'all'], default='open')
    parser.add_argument('--limit', type=int, default=100)
    parser.add_argument('--resolve', metavar='KEY', help='mark reviewed issue resolved; recurrence reopens it')
    parser.add_argument('--note', default='')
    args = parser.parse_args()
    if not args.db.is_file():
        parser.error('記録DBがまだありません。APIで検索してから実行してください。')
    if not 1 <= args.limit <= 10000:
        parser.error('limit must be 1..10000')
    with sqlite3.connect(args.db) as conn:
        if args.resolve:
            result = conn.execute("UPDATE access_issues SET status='resolved',note=? WHERE key=?",
                                  (args.note, args.resolve))
            if result.rowcount != 1:
                parser.error('該当する記録がありません。完全なkeyを指定してください。')
        conn.row_factory = sqlite3.Row
        where = '' if args.status == 'all' else ' WHERE status=?'
        params = [] if args.status == 'all' else [args.status]
        rows = conn.execute('SELECT * FROM access_issues' + where +
                            ' ORDER BY occurrences DESC,last_seen DESC LIMIT ?', params + [args.limit]).fetchall()
        output = []
        for row in rows:
            value = dict(row)
            for field in ('first_seen', 'last_seen'):
                value[field] = datetime.datetime.fromtimestamp(value[field], datetime.timezone.utc).isoformat()
            output.append(value)
        print(json.dumps(output, ensure_ascii=False, indent=2))


if __name__ == '__main__':
    main()
