import asyncio
import unittest
from unittest.mock import AsyncMock, patch
from pydantic import ValidationError
from fastapi import FastAPI
from fastapi.testclient import TestClient
from app.models.route_request import RouteRequest
from app.services.search_scope import select_endpoint_indices, directional_pair_count
from app.services.route_service import RouteService
from app.services.toll_rates import LookupResult, TollQuote
from app.services.osrm_routes import Endpoint
from test_route_pipeline import FakeOsrm


class SearchScopeTests(unittest.TestCase):
    def test_default_and_validation(self):
        self.assertEqual(RouteRequest(origin='a',destination='b').search_level,'standard')
        for level in ('fast','standard','detailed','all'):
            self.assertEqual(RouteRequest(origin='a',destination='b',search_level=level).search_level,level)
        for value in ('maximum','',None,2):
            with self.assertRaises(ValidationError):RouteRequest(origin='a',destination='b',search_level=value)

    def test_invalid_level_http_422_without_calculation(self):
        app=FastAPI()
        @app.post('/test')
        def route(req:RouteRequest):return {'search_level':req.search_level}
        client=TestClient(app)
        self.assertEqual(client.post('/test',json={'origin':'a','destination':'b','search_level':'bad'}).status_code,422)
        self.assertEqual(client.post('/test',json={'origin':'a','destination':'b'}).json(),{'search_level':'standard'})

    def test_nested_sets_and_edge_retention_for_various_lengths(self):
        for count in range(81):
            previous=set()
            for level in ('fast','standard','detailed','all'):
                result=select_endpoint_indices(count,level,range(count),range(count))
                selected=set(result)
                self.assertEqual(result,sorted(selected))
                self.assertTrue(previous <= selected <= set(range(count)))
                if count:self.assertTrue({0,count-1} <= selected)
                previous=selected
            self.assertEqual(previous,set(range(count)))

    def test_twenty_ic_example(self):
        counts=[len(select_endpoint_indices(20,l,range(20),range(20))) for l in ('fast','standard','detailed','all')]
        self.assertEqual(counts,[8,12,15,20])
        self.assertEqual([n*(n-1)//2 for n in counts],[28,66,105,190])

    def test_first_usable_entries_last_usable_exits_retained(self):
        result=select_endpoint_indices(30,'fast',[5,7,10,17],[2,15,22,25])
        self.assertTrue({5,7,22,25} <= set(result))

    def test_pair_count_uses_direction_and_route_order(self):
        endpoints=[({},dict(entrances=(),exits=(1,))),({},dict(entrances=(1,),exits=())),
                   ({},dict(entrances=(1,),exits=(1,))),({},dict(entrances=(),exits=(1,)))]
        self.assertEqual(directional_pair_count(endpoints),3)

    def test_short_route_is_not_sampled_out(self):
        for count in range(5):
            self.assertEqual(select_endpoint_indices(count,'fast',range(count),range(count)),list(range(count)))

    def run_pipeline(self,level,missing_tariffs=False):
        entries={}
        raw=[]
        for i in range(20):
            name=f'IC{i}'
            raw.append(dict(name=name,type='IC',order=len(raw)))
            if i==7:raw.append(dict(name='重要JCT',type='JCT',order=len(raw)))
            point=Endpoint(name,35.71+i*.0001,139.85+i*.0001)
            entries[name]={'entrances':(point,),'exits':(point,)}
        async def quotes(interchanges,pairs,*,route_names):
            return {(interchanges[i]['name'],interchanges[j]['name']):LookupResult(
                None if missing_tariffs else TollQuote(1000,10), 'not_found' if missing_tariffs else 'matched') for i,j in pairs}
        request=RouteRequest(origin='a',destination='b',origin_lat=35.70,origin_lng=139.84,
                             destination_lat=35.73,destination_lng=139.87,search_level=level)
        service='app.services.route_service.'
        client=FakeOsrm()
        with patch(service+'reference_routes.get_reference_route',AsyncMock(return_value=dict(
                 geometry=[(35.7,139.84),(35.73,139.87)],distance_km=10,duration_min=10))), \
             patch(service+'extract_interchanges_along_route',AsyncMock(return_value=raw)), \
             patch(service+'highway_pricing.record_route_names',AsyncMock(return_value={})), \
             patch(service+'for_interchange',side_effect=lambda name,**kw:entries[name]), \
             patch(service+'highway_pricing.get_quotes',AsyncMock(side_effect=quotes)) as quote_mock, \
             patch(service+'record_access'),patch(service+'OsrmClient',return_value=client),patch(service+'Corridor') as corridor:
            corridor.return_value.accepts.return_value=True
            result=asyncio.run(RouteService().compute_route_patterns(request))
        return result,quote_mock,client

    def test_full_pipeline_nesting_jct_preservation_and_call_reduction(self):
        previous=set();calls=[]
        for level, count in zip(('fast','standard','detailed','all'),(8,12,15,20)):
            result,quotes,client=self.run_pipeline(level)
            pairs={(p.entry,p.exit) for p in result.patterns}
            self.assertTrue(previous <= pairs)
            self.assertEqual(result.search_summary.selected_ic_count,count)
            self.assertEqual(result.search_summary.all_candidate_pairs,190)
            self.assertEqual(result.search_summary.candidate_pairs,len(pairs))
            self.assertEqual(len(result.interchanges),20)
            self.assertIn('重要JCT',quotes.call_args.kwargs['route_names'])
            self.assertEqual(len(quotes.call_args.kwargs['route_names']),21)
            self.assertEqual(result.search_level,level)
            calls.append(client.calls);previous=pairs
        self.assertEqual(calls,[42,88,133,228])

    def test_no_tariff_candidates_do_not_make_osrm_detail_calls(self):
        result,_,client=self.run_pipeline('standard',missing_tariffs=True)
        self.assertEqual(result.patterns,[])
        self.assertEqual(client.calls,0)
        self.assertEqual(result.search_summary.selected_ic_count,12)
