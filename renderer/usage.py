"""Consistent on-disk and pending byte counts for the web and queue processes."""
import os
import stat


def storage_totals(root, reservations=()):
    """Count each inode once and reserve only bytes not yet in .uploads.

    Callers admitting new writes hold the shared storage-budget lock. Uploads
    can still stream during this walk, so measure their received bytes from
    the same stat used to count their contribution to the tree.
    """
    remaining = dict(reservations)
    total = 0
    seen = set()
    uploads = os.path.join(root, ".uploads")
    stack = [os.fspath(root)]
    while stack:
        directory = stack.pop()
        upload_id = os.path.basename(directory) if os.path.dirname(directory) == uploads else None
        try:
            with os.scandir(directory) as entries:
                for entry in entries:
                    try:
                        if entry.is_dir(follow_symlinks=False):
                            stack.append(entry.path)
                            continue
                        info = entry.stat(follow_symlinks=False)
                    except FileNotFoundError:
                        continue  # a temporary file disappeared between listing and stat
                    if info.st_nlink > 1:
                        key = info.st_dev, info.st_ino
                        if key in seen:
                            continue
                        seen.add(key)
                    total += info.st_size
                    if (upload_id in remaining and stat.S_ISREG(info.st_mode)
                            and entry.name in ("original.pdf", "original.ppt", "original.pptx")):
                        remaining[upload_id] = max(0, remaining[upload_id] - info.st_size)
        except FileNotFoundError:
            continue
    return total, sum(remaining.values())


def active_uploads(conn, timestamp):
    rows=conn.execute("SELECT id,size FROM upload_reservations WHERE expires>?", (timestamp,)).fetchall()
    if conn.execute("SELECT 1 FROM sqlite_master WHERE name='integration_documents' AND type='table'").fetchone():
        pending=conn.execute("""SELECT COALESCE(sum(max(0,reserved-size)),0) FROM integration_documents
            WHERE (status='uploading' OR (status='ready' AND kind='pages' AND ext!='zip'))
              AND revoked=0 AND expires>?""",(timestamp,)).fetchone()[0]
        if pending:
            rows.append(("~external",pending))
    return rows
