"""Make a checked, standalone snapshot of Pictor's SQLite index."""
import argparse
from contextlib import closing
import os
from pathlib import Path
import sqlite3
import tempfile


def backup_archive(source: Path, destination: Path) -> None:
    if destination.exists() or destination.is_symlink():
        raise FileExistsError(f"Destination already exists: {destination}")
    if not source.is_file():
        raise FileNotFoundError(f"Archive not found: {source}")

    fd, temporary = tempfile.mkstemp(prefix=".pictor-backup-", dir=destination.parent)
    os.close(fd)
    try:
        # SQLite's online backup API includes committed changes still in the WAL.
        with closing(sqlite3.connect(source.resolve().as_uri() + "?mode=ro", uri=True)) as live:
            with closing(sqlite3.connect(temporary)) as snapshot:
                live.backup(snapshot)
                snapshot.execute("PRAGMA journal_mode=DELETE").fetchone()
                columns = {row[1] for row in snapshot.execute("PRAGMA table_info(images)")}
                if not {"id", "file_id", "tags"} <= columns:
                    raise ValueError("Source is not a Pictor archive")
                if snapshot.execute("PRAGMA quick_check").fetchall() != [("ok",)]:
                    raise ValueError("SQLite snapshot did not pass quick_check")
        # Same-directory hard link publishes the complete snapshot without
        # overwriting anything, even if a destination appeared during backup.
        os.link(temporary, destination)
    finally:
        os.unlink(temporary)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("destination", type=Path, help="Path to a new snapshot file")
    parser.add_argument("--source", type=Path, default=Path("bot_images.db"))
    args = parser.parse_args()
    try:
        backup_archive(args.source, args.destination)
    except (OSError, sqlite3.Error, ValueError) as error:
        parser.exit(1, f"Backup failed: {error}\n")
    print(f"Checked SQLite snapshot saved to {args.destination}")


if __name__ == "__main__":
    main()
