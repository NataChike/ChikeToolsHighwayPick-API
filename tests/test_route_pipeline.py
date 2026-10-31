"""Check a complete route-pattern response with real tariffs and mocked route services."""
import asyncio
import unittest
from collections import Counter
from unittest.mock import patch, AsyncMock
from types import SimpleNamespace
from app.services.osrm_routes import Endpoint, Route
from app.services.route_service import RouteService
from app.models.route_request import RouteRequest


class FakeOsrm:
    def __init__(self):
        self.calls=0; self.metrics=Counter(); self.timings=Counter()
    async def __aenter__(self): return self
    async def __aexit__(self,*args): pass
    async def durations(self,sources,destinations): return {}
    async def route(self,mode,origin,destination,**kw):
        self.calls+=1
        return Route(1000,60,(origin,destination),(origin,destination),False)


class PipelineTests(unittest.TestCase):
    def test_real_tariff_reaches_pattern_and_times_remain_osrm(self):
        # Real DB row: 恵庭 -> 八雲, etc_toll=4900, DB normal_minutes=150.
        entries={'恵庭':{'entrances':(Endpoint('en',35.71,139.85),),'exits':()},
                 '八雲':{'entrances':(),'exits':(Endpoint('ex',35.72,139.86),)}}
        rows=[{'name':name,'type':'IC','order':i,'anchor_lat':35.71+i*.01,'anchor_lng':139.85+i*.01}
              for i,name in enumerate(entries)]
        reference={'geometry':[(35.70,139.84),(35.73,139.87)],'distance_km':10,'duration_min':10}
        svc='app.services.route_service.'
        with patch(svc+'geocoding.geocode',AsyncMock(return_value=SimpleNamespace(coordinates=(35.73,139.87),source='abr'))), \
             patch(svc+'reference_routes.get_reference_route',AsyncMock(return_value=reference)), \
             patch(svc+'extract_interchanges_along_route',AsyncMock(return_value=rows)), \
             patch(svc+'for_interchange',side_effect=lambda name,**kw: entries[name]), \
             patch(svc+'highway_pricing.record_route_names',AsyncMock(return_value={})), \
             patch(svc+'record_access'),patch(svc+'OsrmClient',FakeOsrm), \
             patch(svc+'Corridor') as corridor:
            corridor.return_value.accepts.return_value=True
            result=asyncio.run(RouteService().compute_route_patterns(RouteRequest(
                origin='起点',destination='終点',origin_lat=35.70,origin_lng=139.84)))
        pattern=result.patterns[0]
        self.assertEqual(pattern.total_toll_yen,4900)
        self.assertEqual(pattern.total_distance_km,3)
        self.assertEqual(pattern.total_duration_min,3)
        self.assertNotIn('here_matched',result.model_dump_json())

    def test_explicit_destination_coordinates_bypass_abr(self):
        # No candidate ICs needed to verify the coordinate/reference boundary.
        with patch('app.services.route_service.geocoding.geocode',AsyncMock()) as abr, \
             patch('app.services.route_service.reference_routes.get_reference_route',AsyncMock(return_value={
                'geometry':[(35.7,139.8),(35.8,139.9)],'distance_km':10,'duration_min':10})) as ref, \
             patch('app.services.route_service.extract_interchanges_along_route',AsyncMock(return_value=[])), \
             patch('app.services.route_service.highway_pricing.record_route_names',AsyncMock(return_value={})), \
             patch('app.services.route_service.OsrmClient',FakeOsrm):
            result=asyncio.run(RouteService().compute_route_patterns(RouteRequest(
                origin='小岩駅',destination='守谷SA',origin_lat=35.7,origin_lng=139.8,
                destination_lat=35.8,destination_lng=139.9)))
        abr.assert_not_called()
        ref.assert_awaited_once_with((35.7,139.8),(35.8,139.9))
        self.assertEqual(result.destination.lat,35.8)


if __name__=='__main__':unittest.main()
