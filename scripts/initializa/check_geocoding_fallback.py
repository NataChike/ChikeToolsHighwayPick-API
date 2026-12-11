"""Validate self-hosted Nominatim and the full ABR -> Nominatim lookup chain."""
import argparse
import asyncio
from app.services.geocoding_service import geocode, _nominatim_geocode


async def check(queries):
    for query in queries:
        result = await _nominatim_geocode(query)
        if result is None:
            raise SystemExit('Nominatimで試験キーワードの座標を取得できません。データ範囲・URLを確認してください。')
        result = await geocode(query)
        print('Geocoding: OK, source=' + result.source)


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('queries',nargs='*',default=['東京駅','宇都宮駅'])
    asyncio.run(check(parser.parse_args().queries))
