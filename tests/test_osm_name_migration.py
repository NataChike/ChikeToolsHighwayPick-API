import hashlib
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from scripts.initializa import migrate_osm_name_master as migration


class MigrationTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root=Path(self.temp.name)
        self.db=self.root/'料金.db'
        with sqlite3.connect(self.db) as c:
            c.execute('CREATE TABLE tolls(from_name TEXT,to_name TEXT,etc_toll INTEGER)')
            c.execute("INSERT INTO tolls VALUES('与野','堤通',1830)")
        self.original=self.db.read_bytes()

    def tables(self,path=None):
        with sqlite3.connect(path or self.db) as c:
            return {r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type='table'")}

    def test_apply_preserves_fares_and_backup_is_original(self):
        result=migration.migrate(self.db)
        self.assertIn('ic_jct_master',self.tables())
        self.assertIn('not_found_ic_jct',self.tables())
        backup=Path(result['backup'])
        self.assertNotIn('ic_jct_master',self.tables(backup))
        with sqlite3.connect(self.db) as c:
            self.assertEqual(c.execute('SELECT * FROM tolls').fetchall(),[('与野','堤通',1830)])
        self.assertEqual(result['before']['tolls'],result['after']['tolls'])

    def test_dry_run_does_not_touch_input_or_leave_backup(self):
        result=migration.migrate(self.db,dry_run=True)
        self.assertEqual(result['mode'],'dry-run')
        self.assertEqual(self.db.read_bytes(),self.original)
        self.assertEqual(list(self.root.iterdir()),[self.db])
        self.assertIn('not_found_ic_jct',result['after'])

    def test_rerun_keeps_queue_id_and_history(self):
        migration.migrate(self.db)
        schema=migration.load_schema()
        with sqlite3.connect(self.db) as c:schema.observe(c,['未知入口'],schema.tariff_key)
        with sqlite3.connect(self.db) as c:before=c.execute('SELECT * FROM not_found_ic_jct').fetchall()
        migration.migrate(self.db)
        with sqlite3.connect(self.db) as c:self.assertEqual(c.execute('SELECT * FROM not_found_ic_jct').fetchall(),before)

    def test_missing_path_is_not_created(self):
        path=self.root/'typo.db'
        with self.assertRaises(migration.MigrationError):migration.migrate(path)
        self.assertFalse(path.exists())

    def test_existing_backup_is_not_overwritten(self):
        target=self.root/'backup.db';target.write_bytes(b'keep')
        with self.assertRaises(migration.MigrationError):migration.migrate(self.db,backup_to=target)
        self.assertEqual(target.read_bytes(),b'keep')
        self.assertEqual(self.db.read_bytes(),self.original)

    def test_failure_rolls_back_and_keeps_original_backup(self):
        original=migration.apply_schema
        def fail(conn,schema):
            original(conn,schema)
            raise RuntimeError('injected failure')
        with patch.object(migration,'apply_schema',side_effect=fail):
            with self.assertRaises(RuntimeError):migration.migrate(self.db,backup_to=self.root/'backup.db')
        self.assertEqual(self.tables(),{'tolls'})
        self.assertEqual(self.tables(self.root/'backup.db'),{'tolls'})

    def test_wal_backup_includes_committed_rows(self):
        with sqlite3.connect(self.db) as live:
            live.execute('PRAGMA journal_mode=WAL')
            live.execute("INSERT INTO tolls VALUES('A','B',200)");live.commit()
            migration.snapshot(self.db,self.root/'wal-backup.db')
            with sqlite3.connect(self.root/'wal-backup.db') as c:
                self.assertEqual(c.execute('SELECT count(*) FROM tolls').fetchone()[0],2)

    def test_restore_has_safety_backup_and_restores_old_schema(self):
        result=migration.migrate(self.db)
        restored=migration.restore(self.db,Path(result['backup']))
        self.assertEqual(self.tables(),{'tolls'})
        self.assertIn('not_found_ic_jct',self.tables(Path(restored['backup'])))

    def test_cli_works_without_site_packages_or_api_settings(self):
        result=subprocess.run([sys.executable,'-S',str(Path(migration.__file__).resolve()),
                               '--db',str(self.db),'--dry-run'],cwd=self.root,capture_output=True,text=True)
        self.assertEqual(result.returncode,0,result.stderr)
        self.assertIn('dry-run',result.stdout)
        self.assertEqual(self.db.read_bytes(),self.original)

    def test_rejects_db_without_tolls(self):
        other=self.root/'unrelated.db'
        with sqlite3.connect(other) as c:c.execute('CREATE TABLE example(id INTEGER)')
        with self.assertRaises(RuntimeError):migration.migrate(other)
        self.assertEqual(self.tables(other),{'example'})

    def test_temp_creation_failure_removes_reserved_backup(self):
        target=self.root/'backup.db'
        with patch.object(migration.tempfile,'mkstemp',side_effect=OSError('disk full')):
            with self.assertRaises(OSError):migration.snapshot(self.db,target)
        self.assertFalse(target.exists())

    def test_legacy_migration_preserves_counts_and_confirmed_alias(self):
        with sqlite3.connect(self.db) as c:
            c.executescript('''CREATE TABLE ic_jct_master(id INTEGER PRIMARY KEY,ic_jct_name TEXT,nominatim_name TEXT,abr_name TEXT);
            CREATE TABLE ic_jct_name_observations(id INTEGER PRIMARY KEY,source TEXT,observed_name TEXT,master_id INTEGER,first_seen TEXT,last_seen TEXT,occurrences INTEGER);
            INSERT INTO ic_jct_master VALUES(1,'与野',NULL,NULL);
            INSERT INTO ic_jct_name_observations VALUES(1,'osm','与野入口',1,'2026-10-01','2026-10-02',4);''')
        result=migration.migrate(self.db)
        self.assertTrue(result['legacy_archived'])
        with sqlite3.connect(self.db) as c:
            self.assertEqual(c.execute('SELECT osm_name,ic_jct_name FROM ic_jct_master').fetchone(),('与野入口','与野'))
            self.assertEqual(c.execute('SELECT osm_name,status,occurrences FROM not_found_ic_jct').fetchone(),('与野入口','resolved',4))
            self.assertEqual(c.execute('PRAGMA foreign_key_check').fetchall(),[])
