"""Check the new ABR and reference OSRM before switching the running API."""
import argparse
import asyncio
from app.services.geocoding_service import geocode
from app.services.reference_route_provider import get_reference_route


async def check(address):
    if address:
        result = await geocode(address)
        print('Geocoding: OK, source=' + result.source)
    # Land-road reference must be able to cross the existing Hirai/Moriya test area.
    route = await get_reference_route((35.732337,139.8818),(35.9388965,139.967674))
    print('Reference OSRM: OK,',route['distance_km'],'km,',route['duration_min'],'min')


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--address',help='ABRの検索を検証する番地を含む住所')
    args=parser.parse_args()
    asyncio.run(check(args.address))
