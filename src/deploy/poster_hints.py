"""Classify existing decks without rewriting offline record identities.

Run scan with read-only input in the networkless converter image. Pipe only
the resulting list of identifiers, stats and hashes to check/apply in the web
image. No Office parsing is done by the web process.
"""
import hashlib
import json
from pathlib import Path
import re
import sys


def stamp(folder):
    manifest = folder/"manifest.json"
    dynamic = folder/"deck.pptx"
    if (folder.is_symlink() or folder.parent.is_symlink() or manifest.is_symlink() or
            dynamic.is_symlink() or not dynamic.is_file() or manifest.stat().st_size>15_000_000):
        return None
    raw = manifest.read_bytes()
    doc = json.loads(raw)
    if "poster_only" in doc or doc.get("dynamic")!="deck.pptx":
        return None
    info = dynamic.stat()
    return [hashlib.sha256(raw).hexdigest(),info.st_ino,info.st_size,info.st_mtime_ns,len(doc["slides"])]


def scan(root):
    from renderer.convert import metadata
    result = {}
    skipped = 0
    for deck in root.iterdir():
        if not re.fullmatch("[a-f0-9]{32}",deck.name):
            continue
        folder = deck/"render"
        try:
            before = stamp(folder)
            if before is None:
                continue
            slides, still = metadata(folder/"deck.pptx")
            if still and len(slides)==before[-1] and stamp(folder)==before:
                result[deck.name] = before
        except Exception:
            # A malformed or concurrently removed deck never loses its player.
            skipped += 1
    print("Still presentations",len(result),"unreadable",skipped,file=sys.stderr)
    return result


def install(hints, apply=False):
    from database import DECKS, db
    from catalog import PUBLIC_ID, deck_lock
    count = 0
    for ident, before in hints.items():
        if not PUBLIC_ID.fullmatch(ident):
            raise ValueError("Unexpected deck identifier")
        with deck_lock(ident):
            with db() as conn:
                if not conn.execute("SELECT 1 FROM decks WHERE id=? AND status='ready'",(ident,)).fetchone():
                    continue
            folder = DECKS/ident/"render"
            target = folder/".poster-only"
            if not before or target.exists() or target.is_symlink() or before!=stamp(folder):
                continue
            if apply:
                with target.open("xb") as output:
                    output.write(before[0].encode("ascii"))
            count += 1
    print("Applied" if apply else "Eligible",count)


if __name__=="__main__":
    if sys.argv[1:]==["scan"]:
        print(json.dumps(scan(Path("/decks"))))
    elif sys.argv[1:] in (["check"],["apply"]):
        install(json.load(sys.stdin),sys.argv[1]=="apply")
    else:
        raise SystemExit("Use scan, check or apply")
