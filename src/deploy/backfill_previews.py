"""Add missing thumbnails or page sizes to approved releases from older builds.

Run inside the web container. Dry run by default. Only use a thumbnail when
the matching rendered PNG and the published PNG still share the same inode.
"""
import os
import argparse

from catalog import PUBLIC_ID, deck_lock, read_manifest, slide_path, thumbnail_path
from database import PUBLIC, db, png_size, public_thumbnail, save_public_sizes


def previews(publication, deck, pages, apply=False):
    if not PUBLIC_ID.fullmatch(publication) or not PUBLIC_ID.fullmatch(deck):
        return None
    with deck_lock(deck):
        with db() as conn:
            current = conn.execute("""SELECT 1 FROM publications WHERE id=? AND deck_id=?
                AND pages=? AND state='approved'""",(publication,deck,pages)).fetchone()
        directory = PUBLIC / publication
        if not current or not directory.is_dir() or directory.is_symlink():
            return None
        visible = [(n,s) for n,s in enumerate(read_manifest(deck)["slides"],1) if not s.get("hidden")]
        if len(visible) != pages:
            return None
        links = []
        for n,(original,slide) in enumerate(visible,1):
            image = directory / f"{n}.png"
            if image.is_symlink() or not image.is_file() or not image.samefile(slide_path(deck,slide)):
                return None
            target = directory / public_thumbnail(n)
            if target.exists() or target.is_symlink() or slide.get("thumb") != f"thumbs/{original}.webp":
                continue
            thumb = thumbnail_path(deck,slide)
            if thumb is not None:
                links.append((thumb,target))
        if apply:
            for source,target in links:
                os.link(source,target,follow_symlinks=False)
        return len(links)


def dimensions(publication, deck, pages, apply=False):
    """Read numbered public PNGs only. No private manifest, notes or hidden slides."""
    if not PUBLIC_ID.fullmatch(publication) or not PUBLIC_ID.fullmatch(deck):
        return None
    directory = PUBLIC / publication
    with deck_lock(deck):
        with db() as conn:
            missing = conn.execute("""SELECT 1 FROM publications p WHERE id=? AND deck_id=?
                AND pages=? AND state='approved' AND NOT EXISTS (
                    SELECT 1 FROM publication_sizes s WHERE s.publication_id=p.id)""",
                (publication,deck,pages)).fetchone()
        if not missing or directory.is_symlink() or not directory.is_dir():
            return None
        sizes = []
        for n in range(1,pages+1):
            path = directory / f"{n}.png"
            if path.is_symlink() or not path.is_file():
                return None
            size = png_size(path)
            if not size:
                return None
            sizes.append(size)
        if apply:
            with db() as conn:
                conn.execute("PRAGMA busy_timeout=100")
                conn.execute("BEGIN IMMEDIATE")
                if not conn.execute("""SELECT 1 FROM publications WHERE id=? AND deck_id=?
                        AND pages=? AND state='approved'""",(publication,deck,pages)).fetchone():
                    return None
                if not save_public_sizes(conn,publication,sizes):
                    return None
        return len(sizes)


def main(apply, sizes=False):
    with db() as conn:
        releases = conn.execute("SELECT id,deck_id,pages FROM publications WHERE state='approved'").fetchall()
    added = skipped = 0
    for row in releases:
        count = (dimensions if sizes else previews)(*row,apply=apply)
        if count is None:
            skipped += 1
        else:
            added += count
    print("applied" if apply else "dry-run", "releases",len(releases),
          "page_sizes" if sizes else "thumbnails",added,"skipped",skipped)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--apply",action="store_true")
    parser.add_argument("--sizes",action="store_true",help="Index dimensions instead of adding thumbnails.")
    args=parser.parse_args()
    main(args.apply,args.sizes)
