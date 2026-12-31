"""One-shot backup/restore for an independent installation. Pipe through Compose with -T."""
from contextlib import closing
import os
from pathlib import Path, PurePosixPath
import sqlite3
import sys
import tarfile
from tempfile import TemporaryDirectory

from deploy.backup import capture, companion_sizes


def check(stage):
    with closing(sqlite3.connect((stage/"platform.db").as_uri()+"?mode=ro",uri=True)) as db:
        if db.execute("PRAGMA quick_check").fetchone()[0]!="ok" or db.execute("PRAGMA foreign_key_check").fetchone():
            raise RuntimeError("Backup database failed its integrity check")
        paired = companion_sizes(db)
        for key,ext,ready in db.execute("SELECT id,ext,status='ready' FROM decks"):
            folder=stage/"decks"/key
            if not (folder/("original."+ext)).is_file() or ready and not (folder/"render/manifest.json").is_file():
                raise RuntimeError("Missing deck in snapshot")
            if key in paired:
                pdf = folder/"original.pdf"
                if not pdf.is_file() or pdf.stat().st_size != paired[key]:
                    raise RuntimeError("Missing or incomplete companion PDF in snapshot")
        for key,pages in db.execute("SELECT id,pages FROM publications"):
            if any(not (stage/"public"/key/(str(i)+".png")).is_file() for i in range(1,pages+1)):
                raise RuntimeError("Missing public slide in snapshot")


def export(data,stream):
    with TemporaryDirectory(prefix=".snapshot-",dir=data) as directory:
        path=Path(directory)
        capture(data,path)
        # No login sessions, authorization requests or mail codes should revive on restore.
        with closing(sqlite3.connect(path/"platform.db")) as copy:
            copy.execute("PRAGMA foreign_keys=ON")
            with copy:
                for table in ("web_sessions","email_tokens","login_codes","password_change_codes","mail_outbox",
                              "cast_devices","auth_limits"):
                    copy.execute("DELETE FROM "+table)
                if copy.execute("SELECT 1 FROM sqlite_master WHERE name='rooms' AND type='table'").fetchone():
                    copy.execute("DELETE FROM invites")
                    copy.execute("DELETE FROM room_ops")
                    copy.execute("UPDATE rooms SET remote=NULL")
            copy.execute("VACUUM")
        check(path)
        # Allow only user assets and the sanitized database. No secret mounts or application cache.
        with tarfile.open(fileobj=stream,mode="w|gz",compresslevel=1,dereference=True) as archive:
            for name in ("platform.db","decks","public"):
                archive.add(path/name,arcname=name)


def restore(data,stream):
    if any(data.iterdir()):
        raise RuntimeError("Restore requires a new, empty data volume")
    with TemporaryDirectory(prefix=".restore-",dir=data) as directory:
        path=Path(directory)
        allowed={"platform.db","decks","public"}
        with tarfile.open(fileobj=stream,mode="r|gz") as archive:
            for item in archive:
                entry=PurePosixPath(item.name)
                if (not entry.parts or entry.parts[0] not in allowed or ".." in entry.parts
                        or not (item.isfile() or item.isdir()) or (path/entry).exists()):
                    raise ValueError("Invalid or duplicate backup entry")
                archive.extract(item,path,filter="data")
        if not (path/"platform.db").is_file() or not all((path/d).is_dir() for d in ("decks","public")):
            raise ValueError("Incomplete backup")
        check(path)
        for name in ("decks","public","platform.db"):
            (path/name).rename(data/name)


if __name__=="__main__":
    root=Path(os.environ["DATA_DIR"]).resolve()
    if sys.argv[1:]==["export"]:
        export(root,sys.stdout.buffer)
    elif sys.argv[1:]==["restore"]:
        restore(root,sys.stdin.buffer)
    else:
        raise SystemExit("Usage: python -m standalone.snapshot export|restore")
