import asyncio
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

import httpx

from app.config import settings
from app.services import route_preview as preview
from app.services.osrm_routes import Endpoint, OsrmClient, OsrmError, Route
from app.services.toll_rates import LookupResult, TollQuote


class PreviewTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        setting = patch.object(settings, "osrm_runtime_db_path", str(Path(tmp.name) / "runtime.db"))
        setting.start()
        self.addCleanup(setting.stop)
        self.a = Endpoint("a", 35.71, 139.81, (45, 20), (46, 20))
        self.b = Endpoint("b", 35.72, 139.82, (47, 20), (48, 20))
        self.origin = (35.70, 139.80)
        self.end = (35.73, 139.83)
        self.requests = []
        self.fares = {("入口", "出口"): LookupResult(TollQuote(800, 8), "matched")}
        self.args = dict(origin=self.origin, destination=self.end,
            fastest=dict(distance_km=8, duration_min=5, geometry=[self.origin, self.end]),
            endpoints=[(dict(name="入口", type="IC", order=0), dict(entrances=(self.a,), exits=())),
                       (dict(name="出口", type="IC", order=1), dict(entrances=(), exits=(self.b,)))],
            eligible=[(0, 1)], quotes=self.fares, route_names=["入口", "分岐JCT", "出口"], response_fields={})

    def respond(self, req):
        self.requests.append(req)
        points = req.url.path.rsplit("/", 1)[-1].split(";")
        def waypoint(i):
            return {"location": [float(p) for p in points[int(i)].split(",")]}
        q = req.url.params
        a, b = q["sources"].split(";"), q["destinations"].split(";")
        return httpx.Response(200, json={"code": "Ok", "sources": list(map(waypoint, a)),
            "destinations": list(map(waypoint, b)), "durations": [[60 for _ in b] for _ in a],
            "distances": [[2000 for _ in b] for _ in a]})

    async def summary(self, handler=None):
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler or self.respond)) as http:
            return await preview.build_preview(OsrmClient(http), **self.args)

    async def test_summary_only_uses_three_tables_and_keeps_fee(self):
        result = await self.summary()
        p = result.patterns[0]
        self.assertEqual((p.entry, p.exit, p.total_duration_min, p.total_distance_km, p.total_toll_yen),
                         ("入口", "出口", 3, 6, 800))
        self.assertIsNone(p.map_paths)
        self.assertEqual(len(self.requests), 3)
        self.assertTrue(all("/table/v1/" in r.url.path for r in self.requests))
        self.assertEqual(self.requests[0].url.params["bearings"], ";45,20")
        self.assertEqual(self.requests[1].url.params["bearings"], "46,20;48,20")
        self.assertEqual(self.requests[2].url.params["bearings"], "47,20;")
        token, index = p.detail_token.split(".")
        self.assertEqual(int(index), 0)
        self.assertEqual(preview.load_preview(token)["route_names"], self.args["route_names"])

    async def test_missing_table_distance_falls_back(self):
        def no_distance(req):
            response = self.respond(req).json()
            del response["distances"]
            return httpx.Response(200, json=response)
        self.assertIsNone(await self.summary(no_distance))

    async def test_unsupported_table_falls_back(self):
        self.assertIsNone(await self.summary(lambda _: httpx.Response(400, json={"code":"NotImplemented"})))

    async def test_detail_has_three_shapes_and_rechecks_price(self):
        token, index = (await self.summary()).patterns[0].detail_token.split(".")
        calls = []
        class Client:
            async def __aenter__(self): return self
            async def __aexit__(self, *args): pass
            async def route(self, mode, a, b, **kwargs):
                calls.append((mode, kwargs))
                a, b = tuple(a), tuple(b)
                return Route(2100, 70, (a, b), (a, b), False)
        with patch.object(preview, "OsrmClient", Client), patch.object(
                preview.highway_pricing, "get_quotes", AsyncMock(return_value=self.fares)):
            result = await preview.get_detail(token, int(index))
        self.assertEqual([c[0] for c in calls], ["surface", "highway", "surface"])
        self.assertEqual(len(result["paths"]), 3)
        self.assertEqual(result["total_distance_km"], 6.3)
        with patch.object(preview.highway_pricing, "get_quotes", AsyncMock(return_value={})):
            with self.assertRaises(OsrmError) as error:
                await preview.get_detail(token, int(index))
        self.assertEqual(error.exception.status_code, 409)

    async def test_expired_token_rejected(self):
        token, index = (await self.summary()).patterns[0].detail_token.split(".")
        with patch.object(preview, "time", wraps=preview.time) as clock:
            clock.time.return_value = 10**12
            with self.assertRaises(OsrmError) as error:
                await preview.get_detail(token, int(index))
        self.assertEqual(error.exception.status_code, 404)
