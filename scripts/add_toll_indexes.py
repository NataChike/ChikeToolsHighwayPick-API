"""Add tariff lookup indexes to a local DB while the API/importer is stopped."""
import sqlite3
from pathlib import Path
from app.config import settings


def main():
    path = (Path(__file__).resolve().parents[1] / settings.toll_rates_db_path).resolve()
    # mode=rw refuses to create a missing database.
    with sqlite3.connect(path.as_uri()+'?mode=rw',uri=True) as conn:
        conn.execute('CREATE INDEX IF NOT EXISTS tolls_lookup_from ON tolls '
                     '(vehicle_type,route_no,from_name,to_name)')
        conn.execute('CREATE INDEX IF NOT EXISTS tolls_lookup_to ON tolls '
                     '(vehicle_type,route_no,to_name,from_name)')
    print('料金検索用索引: OK')


if __name__=='__main__': main()
