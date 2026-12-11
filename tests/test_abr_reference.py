import unittest
from unittest.mock import patch, AsyncMock
import httpx
from pydantic import ValidationError
from app.config import settings
from app.services import geocoding_service, reference_route_provider
from app.services.osrm_routes import OsrmClient, OsrmError, _base_url
from app.services.osm_junctions import _extract_interchanges_along_route
from app.models.route_request import RouteRequest


def feature(level='rsdtdsp_rsdt',score=1,unmatched=None):
    if unmatched is None: unmatched=[]
    return {'features':[{'properties':{'score':score,'match_level':level,
            'coordinates_level':level,'unmatched_address':unmatched},
            'geometry':{'type':'Point','coordinates':[139.85,35.71]}}]}


class AbrTests(unittest.IsolatedAsyncioTestCase):
    async def request(self, result=None, error=None):
        requests=[]
        def handler(req):
            requests.append(req)
            if req.url.path.endswith("/search"):
                return httpx.Response(200,json=[])
            if error: raise error
            return httpx.Response(200,json=result)
        original=httpx.AsyncClient
        def client(**kw):
            kw['transport']=httpx.MockTransport(handler)
            return original(**kw)
        with patch('app.services.geocoding.httpx.AsyncClient',side_effect=client):
            try: value=await geocoding_service.geocode('東京都千代田区丸の内1-9-1')
            except geocoding_service.GeocodingError as exc: value=exc
        return value, requests

    async def test_abr_only_and_address_normalization(self):
        value,requests=await self.request(feature())
        self.assertEqual(value.source,'abr')
        self.assertEqual(value.coordinates,(35.71,139.85))
        self.assertEqual(len(requests),1)
        self.assertEqual(str(requests[0].url).split('/geocode')[0],settings.abr_geocoder_url)
        self.assertEqual(requests[0].url.params['address'],'東京都千代田区丸の内1丁目9番1号')

    async def test_no_centroid_or_partial_abr_match(self):
        for response in [feature(level='town'), feature(score=.5), feature(unmatched='小岩駅'),
                         {'features':[]}, {'features':[{},{}]}, {'features':[{}]}]:
            result,requests=await self.request(response)
            self.assertIsInstance(result,geocoding_service.GeocodingError)
            self.assertEqual(len(requests),2)

    async def test_actual_abr_array_unmatched_format(self):
        # ABR 3.0.51 returns unmatched_address as an array, even with score=1.
        data=feature(level='rsdtdsp_blk',unmatched=['-1'])
        data['features'][0]['properties']['matched_address']='東京都千代田区丸の内一丁目9'
        data['features'][0]['geometry']['coordinates']=[139.767242,35.681252]
        result,requests=await self.request(data)
        self.assertIsInstance(result,geocoding_service.GeocodingError)
        self.assertEqual(len(requests),2)
        data['features'][0]['properties']['unmatched_address']=[]
        result,requests=await self.request(data)
        self.assertEqual(result.coordinates,(35.681252,139.767242))
        self.assertEqual(result.source,'abr')

    async def test_connection_error_attempts_nominatim(self):
        value,requests=await self.request(error=httpx.ConnectError('offline'))
        self.assertIsInstance(value,geocoding_service.GeocodingError)
        self.assertEqual(len(requests),2)

    async def test_blank_address(self):
        with self.assertRaises(geocoding_service.GeocodingError): await geocoding_service.geocode('  ')


class ReferenceTests(unittest.IsolatedAsyncioTestCase):
    async def test_reference_url_geometry_and_metrics(self):
        seen=[]
        def handler(req):
            seen.append(req)
            return httpx.Response(200,json={'code':'Ok','routes':[{'distance':1000,'duration':120,
                'geometry':{'type':'LineString','coordinates':[[139.85,35.71],[139.86,35.72]]},
                'legs':[]}],'waypoints':[{'location':[139.85,35.71],'distance':0},
                                        {'location':[139.86,35.72],'distance':0}]})
        original=httpx.AsyncClient
        def client(**kw):
            kw['transport']=httpx.MockTransport(handler)
            return original(**kw)
        with patch('app.services.osrm_routes.httpx.AsyncClient',side_effect=client):
            result=await reference_route_provider.get_reference_route((35.71,139.85),(35.72,139.86))
        self.assertEqual(result['distance_km'],1)
        self.assertEqual(result['duration_min'],2)
        self.assertEqual(result['geometry'],((35.71,139.85),(35.72,139.86)))
        self.assertEqual(len(seen),1)
        self.assertTrue(str(seen[0].url).startswith(settings.osrm_reference_url+'/route/'))
        self.assertEqual([float(x) for x in seen[0].url.params['radiuses'].split(';')],[200,200])

    async def test_no_route_never_uses_another_graph(self):
        with patch.object(OsrmClient,'route',AsyncMock(return_value=None)) as route:
            with self.assertRaises(OsrmError) as error:
                await reference_route_provider.get_reference_route((35.71,139.85),(35.72,139.86))
        self.assertEqual(error.exception.status_code,404)
        self.assertEqual(route.await_count,1)
        self.assertEqual(route.call_args.args[0],'reference')

    async def test_reject_reusing_surface_or_highway_url(self):
        old=settings.osrm_reference_url
        try:
            for url in (settings.osrm_surface_url,settings.osrm_highway_url):
                settings.osrm_reference_url=url
                with self.assertRaises(OsrmError):_base_url('reference')
        finally: settings.osrm_reference_url=old


class CoordinatesAndExtractionTests(unittest.TestCase):
    def test_both_endpoint_pairs_required(self):
        for fields in [dict(destination_lat=35),dict(destination_lng=139),dict(origin_lat=35),
                       dict(destination_lat=float('nan'),destination_lng=139)]:
            with self.assertRaises(ValidationError):RouteRequest(origin='a',destination='b',**fields)
        req=RouteRequest(origin='a',destination='b',destination_lat=35,destination_lng=139)
        self.assertEqual(req.destination_lat,35)

    def test_osrm_geometry_is_used_for_ic_jct_order(self):
        rows=[{'name':'B JCT','lat':35.715,'lng':139.855,'type':'JCT'},
              {'name':'A','lat':35.71,'lng':139.85,'type':'IC'},
              {'name':'遠方IC','lat':36.7,'lng':140.7,'type':'IC'}]
        with patch('app.services.osm_junctions._junctions_in_bbox',return_value=rows):
            got=_extract_interchanges_along_route([(35.71,139.85),(35.715,139.855),(35.72,139.86)])
        self.assertEqual([r['name'] for r in got],['A','B JCT'])


if __name__=='__main__':unittest.main()
