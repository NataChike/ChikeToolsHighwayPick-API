import hashlib
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from fastapi.testclient import TestClient
from app.services.toll_rates import lookup_many, registered_names, TollRatesError
from app.config import settings

ROOT = Path(__file__).resolve().parents[1]
SCHEMA = '''CREATE TABLE tolls (
 query_key TEXT, route_no INTEGER, from_name TEXT, to_name TEXT, vehicle_type TEXT,
 normal_toll INTEGER, etc_toll INTEGER, distance_km REAL, normal_minutes INTEGER,
 searched_at TEXT, PRIMARY KEY(query_key,route_no))'''


class TariffTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name) / 'highway_pick.db'
        with sqlite3.connect(self.path) as c:
            c.execute(SCHEMA)
        self.count = 0

    def add(self, a='A', b='B', toll=500, normal=700, route=1,
            vehicle='普通車', stamp='2026-10-24T12:00:00', distance=10, minutes=12):
        self.count += 1
        with sqlite3.connect(self.path) as c:
            c.execute('INSERT INTO tolls VALUES (?,?,?,?,?,?,?,?,?,?)',
                      (str(self.count),route,a,b,vehicle,normal,toll,distance,minutes,stamp))

    def result(self, a='A', b='B', **kw):
        return lookup_many(self.path, [(a,b)], **kw)[(a,b)]

    def test_schema_and_primary_route(self):
        self.add(); self.add(toll=900, route=2)
        q = self.result().quote
        self.assertEqual((q.toll_yen,q.distance_km,q.duration_min),(500,10,12))
        self.assertEqual(self.result(route_no=2).quote.toll_yen,900)

    def test_reverse_does_not_match(self):
        self.add()
        self.assertEqual(self.result('B','A').reason,'not_found')

    def test_legacy_vehicle_alias(self):
        self.add(); self.add(vehicle='軽自動車',toll=400)
        self.assertEqual(self.result(vehicle_type='normal').quote.toll_yen,500)
        self.assertEqual(self.result(vehicle_type='軽自動車').quote.toll_yen,400)

    def test_latest_timestamp_not_whole_day(self):
        self.add(toll=100,stamp='2026-10-24T01:00:00')
        self.add(toll=200,stamp='2026-10-24T13:00:00')
        self.assertEqual(self.result().quote.toll_yen,200)

    def test_same_timestamp_conflict_is_not_free_or_fallback(self):
        self.add(toll=100); self.add(toll=200)
        self.assertIsNone(self.result(allow_normal_fallback=True).quote.toll_yen)

    def test_missing_etc_explicit_fallback(self):
        self.add(toll=None)
        self.assertIsNone(self.result().quote.toll_yen)
        q=self.result(allow_normal_fallback=True).quote
        self.assertEqual(q.toll_yen,700); self.assertTrue(q.normal_fare)

    def test_zero_fare_valid(self):
        self.add(toll=0)
        self.assertEqual(self.result().quote.toll_yen,0)

    def test_invalid_and_missing_records(self):
        self.add(toll=-10,stamp='invalid')
        self.assertIsNone(self.result().quote)
        self.assertEqual(self.result('X','Y').reason,'not_found')

    def test_missing_db_never_created(self):
        missing=self.path.with_name('missing.db')
        with self.assertRaises(TollRatesError): lookup_many(missing,[('A','B')])
        self.assertFalse(missing.exists())

    def test_old_schema_rejected(self):
        with sqlite3.connect(self.path) as c: c.execute('DROP TABLE tolls')
        with self.assertRaisesRegex(TollRatesError,'必須列'): self.result()

    def test_route_number_validation(self):
        for v in [True,0,-1,'1 OR 1=1']:
            with self.assertRaises(TollRatesError): self.result(route_no=v)

    def test_name_normalization_and_registry(self):
        self.add(a='川口JCT(浦和本線)',b='館林')
        self.assertEqual(self.result('川口JCT','館林IC').quote.toll_yen,500)
        self.assertEqual(registered_names(self.path,['川口JCT','館林IC','X']),{'川口JCT','館林IC'})

    def test_jct_aggregation_in_route_order(self):
        self.add(a='A',b='M JCT',toll=200)
        self.add(a='M JCT',b='B',toll=300)
        r=self.result(route_names=['A','M JCT','B'])
        self.assertEqual(r.reason,'aggregated_route_segments')
        self.assertEqual(r.quote.toll_yen,500)
        self.assertEqual(r.quote.via_names,('M JCT',))
        self.assertEqual(self.result('B','A',route_names=['A','M JCT','B']).reason,'not_found')

    def test_ordinary_ic_not_tariff_junction(self):
        self.add(a='A',b='M',toll=200);self.add(a='M',b='B',toll=300)
        self.assertIsNone(self.result(route_names=['A','M','B']).quote)

    def test_read_only(self):
        self.add(); before=self.path.read_bytes();self.result()
        self.assertEqual(before,self.path.read_bytes())


class UploadedDatabaseTests(unittest.TestCase):
    def test_real_data_samples(self):
        db=ROOT/'data/highway_pick.db'
        before=hashlib.sha256(db.read_bytes()).hexdigest()
        with sqlite3.connect(db) as c:
            self.assertEqual(c.execute('PRAGMA integrity_check').fetchone()[0],'ok')
            self.assertEqual(c.execute('SELECT count(*) FROM tolls').fetchone()[0],89954)
            rows=c.execute('SELECT from_name,to_name,etc_toll,distance_km,normal_minutes FROM tolls '
                           "WHERE route_no=1 AND vehicle_type='普通車' ORDER BY query_key LIMIT 100").fetchall()
        results=lookup_many(db,[(a,b) for a,b,*_ in rows])
        for a,b,toll,distance,minutes in rows:
            with self.subTest(pair=(a,b)):
                q=results[(a,b)].quote
                self.assertIsNotNone(q)
                self.assertEqual((q.toll_yen,q.distance_km,q.duration_min),(toll,distance,minutes))
        self.assertEqual(before,hashlib.sha256(db.read_bytes()).hexdigest())

    def test_api_startup_and_osrm_proxy(self):
        from main import app
        # Exercise the endpoint with a mocked OSRM transport, not an external server.
        import httpx
        def respond(request):
            return httpx.Response(200,json={
                'code':'Ok','routes':[{'distance':1000,'duration':60,
                 'geometry':{'type':'LineString','coordinates':[[139.85,35.71],[139.86,35.72]]},
                 'legs':[{'steps':[]}]}],
                'waypoints':[{'location':[139.85,35.71],'distance':0},
                             {'location':[139.86,35.72],'distance':0}]})
        original=httpx.AsyncClient
        def client(**kw):
            kw['transport']=httpx.MockTransport(respond)
            return original(**kw)
        with TestClient(app) as c:
            self.assertEqual(c.get('/health').json(),{'status':'ok'})
            with patch('app.services.osrm_routes.httpx.AsyncClient',side_effect=client):
                r=c.post('/api/highway-pick/osrm/route',json={
                    'graph':'highway','origin':{'lat':35.71,'lng':139.85},
                    'destination':{'lat':35.72,'lng':139.86}})
            self.assertEqual(r.status_code,200,r.text)
            self.assertEqual(r.json()['distance_km'],1)
            self.assertNotIn('here_matched',str(c.get('/openapi.json').json()))


if __name__=='__main__': unittest.main()
