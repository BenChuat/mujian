"""Create a daily SQLite snapshot and pin the corresponding immutable file versions."""
import errno
import fcntl
import json
import os
import re
import shutil
import sqlite3
import stat
import time
import uuid
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path, PurePosixPath


class Assets:
    """Pin files in place when possible, otherwise deduplicate immutable copies in the backup mount."""
    def __init__(self, stage, previous):
        self.stage = stage
        self.previous = previous
        self.directories = set()
        self.copied = {}
        self.prior = {}
        self.separate = False
        self.bytes_written = 0
        if previous:
            index = previous / ".assets.json"
            if index.is_file() and not index.is_symlink():
                try:
                    prior = json.loads(index.read_text())
                    if isinstance(prior,dict):
                        self.prior = prior
                except (ValueError,RecursionError):
                    # The previous deduplication index is optional. Never lose
                    # today's snapshot because the index was damaged.
                    pass

    def copy(self, source, target):
        # Originals, rendered pages and publication files are immutable. The same file
        # can appear under both its private and public name. Never reuse by name alone.
        info = source.lstat()
        if not stat.S_ISREG(info.st_mode):
            raise ValueError("Backup requires a regular immutable asset")
        key = f"{info.st_dev}:{info.st_ino}:{info.st_size}:{info.st_mtime_ns}"
        prior = self.copied.get(key) or self.prior.get(key)
        if isinstance(prior,str) and prior:
            relative = PurePosixPath(prior)
            if relative.is_absolute() or ".." in relative.parts or not relative.parts or relative.parts[0] not in {"decks","public"}:
                raise ValueError("Invalid snapshot asset reference")
            path = (self.stage if key in self.copied else self.previous) / relative
            try:
                existing = path.lstat()
                if stat.S_ISREG(existing.st_mode) and existing.st_size == info.st_size:
                    os.link(path, target, follow_symlinks=False)
                    self.copied[key] = str(target.relative_to(self.stage))
                    return
            except FileNotFoundError:
                pass
        with os.fdopen(os.open(source, os.O_RDONLY | os.O_NOFOLLOW), "rb") as src, target.open("xb") as dst:
            if not os.path.samestat(info,os.fstat(src.fileno())):
                raise FileNotFoundError("Source was replaced")
            shutil.copyfileobj(src,dst,length=1024*1024)
            if dst.tell()!=info.st_size:
                raise OSError("Snapshot asset size mismatch")
        self.bytes_written += info.st_size
        self.copied[key] = str(target.relative_to(self.stage))


def link_asset(source, target, assets):
    if target.parent not in assets.directories:
        target.parent.mkdir(parents=True, exist_ok=True)
        assets.directories.add(target.parent)
    if not assets.separate:
        try:
            os.link(source, target, follow_symlinks=False)
        except OSError as exc:
            if exc.errno not in (errno.EXDEV, errno.EROFS):
                raise
            assets.separate = True
    if assets.separate:
        assets.copy(source, target)
    if not stat.S_ISREG(target.lstat().st_mode):
        raise ValueError("Backup requires a regular immutable asset")


def companion_sizes(conn):
    # Snapshots from before dual uploads have no preferences table.
    if not conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='deck_preferences'").fetchone():
        return {}
    return dict(conn.execute("SELECT deck_id,pdf_bytes FROM deck_preferences WHERE pdf_bytes>0"))


def capture(data, stage, previous=None):
    assets=Assets(stage,previous)
    database = data / "platform.db"
    with closing(sqlite3.connect(database.as_uri() + "?mode=ro", uri=True, timeout=30)) as source:
        with closing(sqlite3.connect(stage / "platform.db")) as saved:
            source.backup(saved, pages=256, sleep=.02)
            # Work files and upload reservations disappear during a restore.
            with saved:
                saved.execute("UPDATE decks SET status='queued' WHERE status='processing'")
                saved.execute("DELETE FROM upload_reservations")
                if saved.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='cast_uploads'").fetchone():
                    saved.execute("DELETE FROM cast_uploads")
                if saved.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='integration_documents'").fetchone():
                    # The application registry, links, independent copies and personal records survive.
                    # Source caches are refilled on demand. Never restore a launch or consent ticket.
                    saved.execute("DELETE FROM integration_tokens")
                    saved.execute("DELETE FROM integration_documents")
            if saved.execute("PRAGMA quick_check").fetchone()[0] != "ok" or saved.execute("PRAGMA foreign_key_check").fetchone():
                raise RuntimeError("SQLite backup failed its integrity check")
            (stage / "decks").mkdir()
            (stage / "public").mkdir()
            paired = companion_sizes(saved)
            for ident, ext, status in saved.execute("SELECT id,ext,status FROM decks"):
                if not re.fullmatch(r"[A-Za-z0-9_-]+",ident) or not re.fullmatch(r"[A-Za-z0-9]+",ext):
                    raise ValueError("Invalid backup deck identifier")
                original = Path("decks") / ident / ("original." + ext)
                link_asset(data / original, stage / original, assets)
                if ident in paired:
                    companion = original.with_name("original.pdf")
                    link_asset(data / companion, stage / companion, assets)
                    if (stage / companion).stat().st_size != paired[ident]:
                        raise RuntimeError("Companion PDF size mismatch in backup")
                if status != "ready":
                    continue
                render = original.parent / "render"
                manifest_path = render / "manifest.json"
                link_asset(data / manifest_path, stage / manifest_path, assets)
                hint = render / ".poster-only"
                if (data/hint).is_file() and not (data/hint).is_symlink():
                    link_asset(data/hint,stage/hint,assets)
                manifest = json.loads((stage / manifest_path).read_text(encoding="utf-8"))
                files = set(manifest.get("files") or [])
                for slide in manifest["slides"]:
                    files.add(slide["image"])
                    if slide.get("thumb"):
                        files.add(slide["thumb"])
                if manifest.get("dynamic"):
                    files.add(manifest["dynamic"])
                for filename in files:
                    relative = PurePosixPath(filename)
                    if relative.is_absolute() or ".." in relative.parts or not relative.parts:
                        raise ValueError("Invalid render manifest path")
                    link_asset(data / render / relative, stage / render / relative,assets)
            for ident, count in saved.execute("SELECT id,pages FROM publications"):
                if not re.fullmatch(r"[A-Za-z0-9_-]+",ident):
                    raise ValueError("Invalid backup publication identifier")
                for number in range(1, count + 1):
                    image = Path("public") / ident / f"{number}.png"
                    link_asset(data / image, stage / image,assets)
                    thumb=image.with_name("cover.webp" if number==1 else f"{number}.webp")
                    if (data/thumb).exists():
                        link_asset(data/thumb,stage/thumb,assets)
    if assets.copied:
        (stage / ".assets.json").write_text(json.dumps(assets.copied,separators=(",",":")))
    return assets.bytes_written


def completed(destination):
    return sorted(p for p in destination.iterdir() if re.fullmatch(r"\d{4}-\d{2}-\d{2}",p.name)
                  and not p.is_symlink() and (p/"platform.db").is_file())


def backup(data, destination, day):
    destination.mkdir(exist_ok=True)
    with (destination / ".backup.lock").open("a+b") as guard:
        fcntl.flock(guard, fcntl.LOCK_EX)
        for partial in destination.glob(".building-*"):
            if re.fullmatch(r"\.building-[0-9a-f]{32}",partial.name) and partial.is_dir():
                shutil.rmtree(partial)
        final = destination / day.isoformat()
        written = 0
        if not final.exists():
            prior = completed(destination)
            for attempt in range(3):
                stage = destination / (".building-" + uuid.uuid4().hex)
                stage.mkdir(mode=0o700)
                try:
                    written = capture(data, stage, prior[-1] if prior else None)
                    stage.rename(final)
                    break
                except FileNotFoundError:
                    # A concurrent delete or publication replacement won the
                    # race before the immutable file could be pinned. Retake the
                    # database snapshot so its references match the file set.
                    if attempt==2:
                        raise
                    time.sleep(.1)
                finally:
                    if stage.exists():
                        shutil.rmtree(stage)
        if final.is_symlink() or not (final/"platform.db").is_file():
            raise RuntimeError("Missing snapshot database")
        # Keep seven successful dates even after a gap or a failed backup.
        for old in completed(destination)[:-7]:
            if old < final:
                shutil.rmtree(old)
        return {"at":int((final/"platform.db").stat().st_mtime),"copied_bytes":written}


def run_daily(data, destination):
    now=datetime.now(timezone(timedelta(hours=8)))
    result={"attempt":int(now.timestamp()),"ok":False}
    try:
        result.update(backup(data,destination,now.date()))
        result["ok"]=True
    finally:
        tmp=data/(".backup-"+uuid.uuid4().hex)
        tmp.write_text(json.dumps(result))
        tmp.replace(data/".backup-status.json")
        print("daily_snapshot",json.dumps(result),flush=True)


if __name__ == "__main__":
    os.nice(10)
    run_daily(Path("/runtime/data"), Path("/runtime/backups"))
