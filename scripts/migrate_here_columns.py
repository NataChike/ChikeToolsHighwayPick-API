"""Back up the existing SQLite database, then add the four HERE columns."""
import argparse
import sqlite3
import sys
from contextlib import closing
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from app.services.toll_store import migrate


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", type=Path, default=ROOT / "data/tolls.db")
    args = parser.parse_args()
    path = args.db.resolve()
    if not path.is_file():
        parser.error("Database does not exist: " + str(path))
    backup = path.with_name(path.name + ".backup_" + datetime.now().strftime("%Y%m%d_%H%M%S_%f"))
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as src:
        with closing(sqlite3.connect(backup)) as dest:
            src.backup(dest)
    print("Backup:", backup)
    migrate(path)
    print("Added/verified: here_etc_toll, here_distance, here_time, here_search_date")


if __name__ == "__main__":
    main()
