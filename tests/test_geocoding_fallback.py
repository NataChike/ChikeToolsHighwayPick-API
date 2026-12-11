import unittest
from unittest.mock import patch, AsyncMock
import httpx
from fastapi.testclient import TestClient
from app.services import geocoding_service
from app.config import settings

MESSAGE='施設名、住所がヒットしませんでした。住所の番地を無くすなどして、より抽象的なキーワードで再度検索してみてください。'
STATION=[{'name':'東京駅','lat':'35.681236','lon':'139.767125',
          'class':'railway','type':'station','address':{'country_code':'jp'}}]
ABR={'features':[{'properties':{'score':1,'match_level':'rsdtdsp_rsdt',
     'coordinates_level':'rsdtdsp_rsdt','unmatched_address':[]},
     'geometry':{'type':'Point','coordinates':[139.767125,35.681236]}}]}


class FallbackTests(unittest.IsolatedAsyncioTestCase):
    async def run_lookup(self,abr,nominatim,query='東京駅'):
        seen=[]
        def handler(req):
            seen.append(req)
            payload=abr if req.url.path.endswith('/geocode') else nominatim
            if isinstance(payload,Exception): raise payload
            if isinstance(payload,int): return httpx.Response(payload)
            return httpx.Response(200,json=payload)
        original=httpx.AsyncClient
        def client(**kw):
            kw['transport']=httpx.MockTransport(handler)
            return original(**kw)
        with patch('app.services.geocoding.httpx.AsyncClient',side_effect=client):
            try:result=await geocoding_service.geocode(query)
            except geocoding_service.GeocodingError as exc: result=exc
        return result,seen

    async def test_station_fallback_order_and_parameters(self):
        result,seen=await self.run_lookup({'features':[]},STATION)
        self.assertEqual(result.source,'nominatim')
        self.assertEqual(result.coordinates,(35.681236,139.767125))
        self.assertEqual([r.url.path for r in seen],['/geocode','/search'])
        self.assertTrue(str(seen[1].url).startswith(settings.nominatim_url))
        for k,v in {'q':'東京駅','countrycodes':'jp','addressdetails':'1','namedetails':'1','format':'jsonv2'}.items():
            self.assertEqual(seen[1].url.params[k],v)

    async def test_abr_success_does_not_call_nominatim(self):
        result,seen=await self.run_lookup(ABR,500)
        self.assertEqual(result.source,'abr');self.assertEqual(len(seen),1)

    async def test_abr_transport_timeout_or_invalid_response_fallback(self):
        for bad in [httpx.ConnectError('offline'),httpx.ReadTimeout('slow'),503,{'features':[{}]},None]:
            result,seen=await self.run_lookup(bad,STATION)
            self.assertEqual(result.source,'nominatim');self.assertEqual(len(seen),2)

    async def test_abr_partial_match_falls_back(self):
        partial={'features':[dict(ABR['features'][0],properties=dict(ABR['features'][0]['properties'],unmatched_address=['-1']))]}
        result,seen=await self.run_lookup(partial,STATION)
        self.assertEqual(result.source,'nominatim')

    async def test_nominatim_receives_original_query(self):
        _,seen=await self.run_lookup({'features':[]},STATION,'東京都千代田区丸の内1-9-1')
        self.assertEqual(seen[0].url.params['address'],'東京都千代田区丸の内1丁目9番1号')
        self.assertEqual(seen[1].url.params['q'],'東京都千代田区丸の内1-9-1')

    async def test_both_no_match_exact_message(self):
        result,seen=await self.run_lookup({'features':[]},[])
        self.assertEqual(str(result),MESSAGE);self.assertEqual(result.status_code,422)

    async def test_backend_failure_still_returns_requested_message(self):
        for abr,nom in [(503,503),({'features':[]},httpx.ReadTimeout('slow'))]:
            result,seen=await self.run_lookup(abr,nom)
            self.assertEqual(str(result),MESSAGE);self.assertEqual(result.status_code,503)

    async def test_reject_foreign_and_invalid_coordinates(self):
        for nom in [[dict(STATION[0],address={'country_code':'us'})],
                    [dict(STATION[0],lat='nan')],[dict(STATION[0],lon=999)],
                    [dict(STATION[0],lat=True)],['invalid']]:
            result,_=await self.run_lookup({'features':[]},nom)
            self.assertIsInstance(result,geocoding_service.GeocodingError)

    async def test_less_specific_address_results_are_supported(self):
        result,_=await self.run_lookup({'features':[]},[dict(STATION[0],name='丸の内',**{'class':'place','type':'suburb'})])
        self.assertEqual(result.source,'nominatim')


class ErrorResponseTests(unittest.TestCase):
    def test_api_returns_exact_user_message_and_stops_before_routing(self):
        from main import app
        with TestClient(app) as client, \
             patch('app.services.geocoding._abr_geocode',AsyncMock(return_value=None)), \
             patch('app.services.geocoding._nominatim_geocode',AsyncMock(return_value=None)), \
             patch('app.services.route_service.reference_routes.get_reference_route',AsyncMock()) as route:
            result=client.post('/api/highway-pick/route/',json={'origin':'見つからない駅','destination':'宇都宮駅'})
        self.assertEqual(result.status_code,422)
        self.assertEqual(result.json(),{'detail':MESSAGE})
        route.assert_not_called()

    def test_api_unavailable_status_keeps_same_message(self):
        from main import app
        with TestClient(app) as client, \
             patch('app.services.geocoding._abr_geocode',AsyncMock(side_effect=httpx.ConnectError('offline'))), \
             patch('app.services.geocoding._nominatim_geocode',AsyncMock(side_effect=httpx.ConnectError('offline'))):
            result=client.post('/api/highway-pick/route/',json={'origin':'東京駅','destination':'宇都宮駅'})
        self.assertEqual(result.status_code,503)
        self.assertEqual(result.json()['detail'],MESSAGE)


if __name__=='__main__':unittest.main()
