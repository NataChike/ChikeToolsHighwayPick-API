import asyncio
import concurrent.futures
import contextlib
import io
import sqlite3
import tempfile
import unittest
from pathlib import Path
from uuid import UUID
from unittest.mock import patch,AsyncMock
from app.services import ic_jct_names as names,toll_rates

SCHEMA='''CREATE TABLE tolls(query_key TEXT NOT NULL,from_name TEXT,to_name TEXT,
vehicle_type TEXT,route_no INTEGER,normal_toll INTEGER,etc_toll INTEGER,
distance_km REAL,normal_minutes INTEGER,searched_at TEXT,PRIMARY KEY(query_key,route_no))'''
LEGACY='''CREATE TABLE ic_jct_master(id INTEGER PRIMARY KEY,ic_jct_name TEXT,nominatim_name TEXT,abr_name TEXT);
CREATE TABLE ic_jct_name_observations(id INTEGER PRIMARY KEY,source TEXT,observed_name TEXT,
master_id INTEGER REFERENCES ic_jct_master(id),first_seen TEXT,last_seen TEXT,occurrences INTEGER);'''


class MasterTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.addCleanup(self.temp.cleanup)
        self.path=Path(self.temp.name)/'highway_pick.db'
        with sqlite3.connect(self.path) as c:
            c.execute(SCHEMA)
            c.executemany('INSERT INTO tolls VALUES(?,?,?,?,?,?,?,?,?,?)',[
                ('a','与野','堤通','普通車',1,5300,1830,38.2,34,'2026-10-01T00:00:00'),
                ('b','A','M JCT','普通車',1,200,200,10,10,'2026-10-01T00:00:00'),
                ('c','M JCT','B','普通車',1,300,300,20,20,'2026-10-01T00:00:00')])
            names.initialize(c,toll_rates._key)
    def observe(self,rows):return toll_rates.record_route_names(self.path,rows)
    def master_rows(self):
        with sqlite3.connect(self.path) as c:return c.execute('SELECT id,osm_name,ic_jct_name FROM ic_jct_master ORDER BY id').fetchall()
    def alias(self,osm,canonical,replace=False):
        with sqlite3.connect(self.path) as c:return names.register_alias(c,toll_rates._key,osm,canonical,replace=replace)
    def lookup(self,a,b,**kw):return toll_rates.lookup_many(self.path,[(a,b)],**kw)[(a,b)]
    def listings(self):
        with sqlite3.connect(self.path) as c:return names.list_observations(c,toll_rates._key)
    def cli(self,*args):
        from scripts.initializa.ic_jct_master import main
        with contextlib.redirect_stdout(io.StringIO()):main(['--db',str(self.path),*args])

    def test_master_has_exactly_three_columns(self):
        with sqlite3.connect(self.path) as c:self.assertEqual([r[1] for r in c.execute('pragma table_info(ic_jct_master)')],['id','osm_name','ic_jct_name'])

    def test_missing_name_only_enters_queue_with_random_uuid(self):
        result=self.observe(['本町三丁目','未解決JCT'])
        self.assertEqual(result['new_names'],2);self.assertEqual(self.master_rows(),[])
        rows=self.listings();self.assertEqual(len({r['id'] for r in rows}),2)
        for row in rows:
            self.assertEqual(UUID(row['id']).version,4);self.assertEqual(row['status'],'open')
            self.assertIsNone(row['master_id']);self.assertEqual(row['reason'],'not_in_tolls')

    def test_repeat_keeps_id_and_counts_once_per_search(self):
        self.observe(['未知IC','未知IC']);first=self.listings()[0]
        self.observe(['未知IC']);second=self.listings()[0]
        self.assertEqual(first['id'],second['id']);self.assertEqual(second['occurrences'],2)
        self.assertEqual(self.master_rows(),[])

    def test_missing_pair_is_not_missing_name(self):
        self.assertEqual(self.observe(['A','B'])['new_names'],0)
        self.assertEqual(self.listings(),[])
        self.assertEqual(self.lookup('A','B',route_names=['A','B']).reason,'not_found')

    def test_builtin_name_normalization_is_preserved(self):
        self.observe(['与野IC','堤通 IC']);self.assertEqual(self.listings(),[])

    def test_resolve_queue_then_fare_and_history_preserved(self):
        self.observe(['与野入口','堤通出口'])
        before={r['osm_name']:r['id'] for r in self.listings()}
        self.alias('与野入口','与野');self.alias('堤通出口','堤通')
        self.assertEqual(self.lookup('与野入口','堤通出口').quote.toll_yen,1830)
        for row in self.listings():
            self.assertEqual(row['status'],'resolved');self.assertIsNotNone(row['master_id'])
            self.assertEqual(row['id'],before[row['osm_name']])
        self.observe(['与野入口']);self.assertEqual(len(self.listings()),2)

    def test_unconfirmed_queue_never_acts_as_alias(self):
        self.observe(['与野入口']);self.assertIsNone(self.lookup('与野入口','堤通').quote)

    def test_confirmed_aliases_work_in_registered_names(self):
        self.alias('与野入口','与野');self.alias('堤通ランプ','堤通')
        self.assertEqual(toll_rates.registered_names(self.path,['与野入口','堤通ランプ','unknown']),{'与野入口','堤通ランプ'})

    def test_jct_alias_used_for_route_ordered_aggregation(self):
        self.alias('分岐点M','M JCT')
        result=self.lookup('A','B',route_names=['A','分岐点M','B'])
        self.assertEqual(result.reason,'aggregated_route_segments');self.assertEqual(result.quote.toll_yen,500)

    def test_conflicting_normalized_alias_registration_rejected(self):
        self.alias('同名IC','与野')
        with self.assertRaises(names.NameMasterError):self.alias('同名 IC','A')
        self.assertEqual(len(self.master_rows()),1)

    def test_manual_conflicting_alias_is_not_guessed(self):
        self.alias('同名IC','与野')
        with sqlite3.connect(self.path) as c:c.execute("INSERT INTO ic_jct_master(osm_name,ic_jct_name) VALUES('同名 IC','A')")
        self.assertIsNone(self.lookup('同名IC','堤通').quote)
        self.assertEqual(self.observe(['同名IC'])['ambiguous'],1)
        self.assertEqual(self.listings()[0]['reason'],'ambiguous_alias')

    def test_missing_canonical_rejected(self):
        with self.assertRaises(names.NameMasterError):self.alias('別名','料金DBに存在しない')
        self.assertEqual(self.master_rows(),[])

    def test_known_direct_name_cannot_be_repointed(self):
        with self.assertRaises(names.NameMasterError):self.alias('与野','A')

    def test_ignore_survives_reobservation_and_can_reopen(self):
        self.observe(['誤検出']);identity=self.listings()[0]['id'];self.cli('--ignore',identity)
        self.assertEqual(self.observe(['誤検出'])['ignored'],1)
        self.assertEqual(self.listings()[0]['status'],'ignored')
        self.cli('--reopen',identity);self.assertEqual(self.listings()[0]['status'],'open')

    def test_removed_mapping_reopens_resolved_record(self):
        self.observe(['与野入口']);self.alias('与野入口','与野')
        with sqlite3.connect(self.path) as c:
            c.execute('PRAGMA foreign_keys=ON');c.execute('DELETE FROM ic_jct_master')
        self.observe(['与野入口'])
        self.assertEqual(self.listings()[0]['status'],'open');self.assertIsNone(self.listings()[0]['master_id'])

    def test_new_tariff_name_resolves_without_master(self):
        self.observe(['料金未収録IC'])
        with sqlite3.connect(self.path) as c:c.execute("INSERT INTO tolls VALUES('new','料金未収録IC','A','普通車',1,10,10,1,1,'2026-10-01T00:00:00')")
        self.observe(['料金未収録IC']);row=self.listings()[0]
        self.assertEqual(row['status'],'resolved');self.assertIsNone(row['master_id']);self.assertEqual(self.master_rows(),[])

    def test_cli_resolve_uses_uuid_and_preserves_queue_id(self):
        self.observe(['与野入口']);identity=self.listings()[0]['id']
        self.cli('--resolve',identity,'--name','与野')
        self.assertEqual(self.listings()[0]['id'],identity);self.assertEqual(self.listings()[0]['status'],'resolved')
        self.assertEqual(self.lookup('与野入口','堤通').quote.toll_yen,1830)

    def test_cli_failed_resolution_leaves_open(self):
        self.observe(['与野入口']);identity=self.listings()[0]['id']
        with contextlib.redirect_stderr(io.StringIO()),self.assertRaises(SystemExit):self.cli('--resolve',identity,'--name','存在しない')
        self.assertEqual(self.listings()[0]['status'],'open');self.assertEqual(self.master_rows(),[])

    def test_alias_update_visible_without_restart(self):
        identity=self.alias('変更対象','与野')
        self.assertEqual(self.lookup('変更対象','堤通').quote.toll_yen,1830)
        self.cli('--set',str(identity),'--name','A')
        self.assertEqual(self.lookup('変更対象','M JCT').quote.toll_yen,200)

    def test_recording_does_not_change_tariffs(self):
        with sqlite3.connect(self.path) as c:before=c.execute('select * from tolls order by query_key').fetchall()
        self.observe(['未知のIC','未知のJCT'])
        with sqlite3.connect(self.path) as c:self.assertEqual(before,c.execute('select * from tolls order by query_key').fetchall())

    def test_read_only_lookup_does_not_change_database(self):
        self.alias('別名入口','与野');before=self.path.read_bytes()
        self.lookup('別名入口','堤通');self.assertEqual(before,self.path.read_bytes())

    def test_lookup_compatible_without_tables_but_record_requires_migration(self):
        with sqlite3.connect(self.path) as c:c.execute('drop table not_found_ic_jct');c.execute('drop table ic_jct_master')
        self.assertEqual(self.lookup('与野','堤通').quote.toll_yen,1830)
        with self.assertRaises(toll_rates.TollRatesError):self.observe(['未知'])

    def test_other_vehicle_route_still_counts_as_registered_name(self):
        with sqlite3.connect(self.path) as c:c.execute("INSERT INTO tolls VALUES('other','別車種IC','候補2IC','大型車',2,10,10,1,1,'2026-10-01T00:00:00')")
        self.observe(['別車種IC','候補2IC']);self.assertEqual(self.listings(),[])

    def test_concurrent_detection_deduplicates_queue(self):
        with concurrent.futures.ThreadPoolExecutor(2) as pool:list(pool.map(lambda _:self.observe(['同時検出IC']),range(2)))
        self.assertEqual(len(self.listings()),1);self.assertEqual(self.listings()[0]['occurrences'],2)
        self.assertEqual(self.master_rows(),[])

    def test_invalid_input_rolls_back_all_records(self):
        with self.assertRaises(toll_rates.TollRatesError):self.observe(['未知',('nominatim','別名')])
        self.assertEqual(self.listings(),[])

    def test_init_is_idempotent(self):
        self.observe(['未知']);self.alias('与野入口','与野');before=self.listings();master=self.master_rows()
        with sqlite3.connect(self.path) as c:names.initialize(c,toll_rates._key)
        self.assertEqual(before,self.listings());self.assertEqual(master,self.master_rows())

    def setup_legacy(self):
        with sqlite3.connect(self.path) as c:
            c.execute('DROP TABLE not_found_ic_jct');c.execute('DROP TABLE ic_jct_master');c.executescript(LEGACY)
            c.executemany('INSERT INTO ic_jct_master VALUES(?,?,?,?)',[(1,'与野',None,None),(2,'未解決IC',None,None),(3,'A','Nom由来',None)])
            c.executemany('INSERT INTO ic_jct_name_observations VALUES(?,?,?,?,?,?,?)',[
                (1,'osm','与野入口',1,'2026-10-01','2026-10-02',5),
                (2,'osm','未解決IC',2,'2026-10-01','2026-10-03',3),
                (3,'nominatim','Nom由来',3,'2026-10-01','2026-10-04',2)])

    def test_legacy_migration_preserves_osm_history_and_archives_other_sources(self):
        self.setup_legacy();self.cli('--init')
        rows={r['osm_name']:r for r in self.listings()}
        self.assertEqual(set(rows),{'与野入口','未解決IC'})
        self.assertEqual(rows['与野入口']['status'],'resolved');self.assertEqual(rows['与野入口']['occurrences'],5)
        self.assertEqual(rows['未解決IC']['status'],'open');self.assertEqual(rows['未解決IC']['occurrences'],3)
        self.assertEqual(len(self.master_rows()),1)
        self.assertEqual(self.lookup('与野入口','堤通').quote.toll_yen,1830)
        with sqlite3.connect(self.path) as c:
            self.assertEqual(c.execute('SELECT count(*) FROM ic_jct_master_legacy').fetchone()[0],3)
            self.assertEqual(c.execute('SELECT count(*) FROM ic_jct_name_observations_legacy').fetchone()[0],3)

    def test_legacy_migration_repeat_does_not_duplicate(self):
        self.setup_legacy();self.cli('--init');before=self.listings();self.cli('--init')
        self.assertEqual(before,self.listings())

    def test_archive_collision_rolls_back_migration(self):
        self.setup_legacy()
        with sqlite3.connect(self.path) as c:c.execute('CREATE TABLE ic_jct_master_legacy(keep TEXT)')
        with contextlib.redirect_stderr(io.StringIO()),self.assertRaises(SystemExit):self.cli('--init')
        with sqlite3.connect(self.path) as c:
            self.assertIn('nominatim_name',names.columns(c,'ic_jct_master'))
            self.assertFalse(names.table_exists(c,'not_found_ic_jct'))

    def test_full_pipeline_records_then_resolves_after_registration(self):
        from app.config import settings
        from app.services.route_service import RouteService
        from app.services.osrm_routes import Endpoint
        from app.models.route_request import RouteRequest
        from test_route_pipeline import FakeOsrm
        raw=[dict(name='与野入口',type='IC',order=0,anchor_lat=35.71,anchor_lng=139.85,name_source='osm'),
             dict(name='堤通出口',type='IC',order=1,anchor_lat=35.72,anchor_lng=139.86,name_source='osm')]
        endpoints={'与野入口':dict(entrances=(Endpoint('en',35.71,139.85),),exits=()),
                   '堤通出口':dict(entrances=(),exits=(Endpoint('ex',35.72,139.86),))}
        req=RouteRequest(origin='出発',destination='到着',origin_lat=35.7,origin_lng=139.84,
                         destination_lat=35.73,destination_lng=139.87)
        svc='app.services.route_service.'
        with patch.object(settings,'toll_rates_db_path',str(self.path)), \
             patch(svc+'reference_routes.get_reference_route',AsyncMock(return_value=dict(
                geometry=[(35.7,139.84),(35.73,139.87)],distance_km=3,duration_min=3))), \
             patch(svc+'extract_interchanges_along_route',AsyncMock(return_value=raw)), \
             patch(svc+'for_interchange',side_effect=lambda name,**kw:endpoints[name]), \
             patch(svc+'record_access'),patch(svc+'OsrmClient',FakeOsrm),patch(svc+'Corridor') as corridor:
            corridor.return_value.accepts.return_value=True
            first=asyncio.run(RouteService().compute_route_patterns(req))
            self.assertEqual(first.patterns,[]);self.assertEqual(len(self.listings()),2);self.assertEqual(self.master_rows(),[])
            self.alias('与野入口','与野');self.alias('堤通出口','堤通')
            second=asyncio.run(RouteService().compute_route_patterns(req))
        self.assertEqual(second.patterns[0].total_toll_yen,1830)
        self.assertEqual(second.patterns[0].entry,'与野入口');self.assertEqual(second.patterns[0].exit,'堤通出口')


if __name__=='__main__':unittest.main()
