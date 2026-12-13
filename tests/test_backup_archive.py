from contextlib import closing
from pathlib import Path
import sqlite3
import stat
import subprocess
import sys
import tempfile
import unittest


SCRIPT = Path(__file__).resolve().parents[1] / "backup_archive.py"


class BackupArchiveTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.source = self.root / "bot_images.db"
        self.destination = self.root / "snapshot.sqlite"

    def run_backup(self):
        return subprocess.run(
            [sys.executable, str(SCRIPT), str(self.destination)],
            cwd=self.root, capture_output=True, text=True, timeout=10,
        )

    def test_backup_copies_committed_wal_and_outputs_standalone_file(self):
        with closing(sqlite3.connect(self.source)) as live:
            self.assertEqual(live.execute("PRAGMA journal_mode=WAL").fetchone(), ("wal",))
            live.execute("PRAGMA wal_autocheckpoint=0")
            live.execute("CREATE TABLE images (id INTEGER PRIMARY KEY, file_id TEXT, tags TEXT)")
            live.execute("INSERT INTO images VALUES (1, 'photo', 'кот')")
            live.commit()
            self.assertGreater(self.source.with_name("bot_images.db-wal").stat().st_size, 0)
            result = self.run_backup()
            self.assertEqual(result.returncode, 0, result.stderr)
            # Later writes on the live database cannot change the snapshot.
            live.execute("UPDATE images SET tags='new'")
            live.commit()

        with closing(sqlite3.connect(self.destination)) as restored:
            self.assertEqual(restored.execute("PRAGMA quick_check").fetchone(), ("ok",))
            self.assertEqual(restored.execute("SELECT * FROM images").fetchone(), (1, "photo", "кот"))
            self.assertEqual(restored.execute("PRAGMA journal_mode").fetchone(), ("delete",))
        if sys.platform != "win32":
            self.assertEqual(stat.S_IMODE(self.destination.stat().st_mode), 0o600)

    def test_existing_destination_is_unchanged(self):
        self.destination.write_bytes(b"keep")
        self.assertNotEqual(self.run_backup().returncode, 0)
        self.assertEqual(self.destination.read_bytes(), b"keep")

    def test_missing_source_does_not_create_empty_db(self):
        self.assertNotEqual(self.run_backup().returncode, 0)
        self.assertEqual(list(self.root.iterdir()), [])

    def test_non_pictor_db_does_not_leave_partial_snapshot(self):
        with closing(sqlite3.connect(self.source)) as live:
            live.execute("CREATE TABLE other (id INTEGER)")
        self.assertNotEqual(self.run_backup().returncode, 0)
        self.assertEqual(list(self.root.iterdir()), [self.source])
