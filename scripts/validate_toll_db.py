"""Validate the configured read-only tolls database without contacting routing APIs."""
import sqlite3
from contextlib import closing
from pathlib import Path
from app.config import settings
from app.services.toll_rates import TollRatesError, _prepare_source, _vehicle_type, lookup_many

ROOT = Path(__file__).resolve().parents[1]


def validate():
    path = (ROOT / settings.toll_rates_db_path).resolve()
    try:
        with closing(sqlite3.connect(path.as_uri() + '?mode=ro', uri=True)) as conn:
            _prepare_source(conn, settings.toll_rates_route_no)
            if conn.execute('PRAGMA quick_check').fetchone()[0] != 'ok':
                raise TollRatesError('料金DBの整合性検査に失敗しました。')
            row = conn.execute(
                'SELECT from_name,to_name,etc_toll,normal_toll FROM selected_tolls '
                'WHERE vehicle_type=? AND (etc_toll IS NOT NULL OR normal_toll IS NOT NULL) LIMIT 1',
                (_vehicle_type(settings.toll_rates_vehicle_type),)).fetchone()
            if row is None:
                raise TollRatesError('指定した車種・候補番号の料金がありません。')
        quote = lookup_many(path, [(row[0], row[1])],
                            vehicle_type=settings.toll_rates_vehicle_type,
                            route_no=settings.toll_rates_route_no,
                            fare=settings.toll_rates_fare,
                            allow_normal_fallback=settings.toll_rates_allow_normal_fallback)[(row[0], row[1])]
        if quote.quote is None or quote.quote.toll_yen is None:
            raise TollRatesError('料金の読み出し検査に失敗しました。')
        return path
    except sqlite3.Error as exc:
        raise TollRatesError('料金DBを検証できません。配置先と構成を確認してください。') from exc


if __name__ == '__main__':
    print('料金DB検証: OK', validate())
