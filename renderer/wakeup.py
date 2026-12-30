"""Wake an idle worker across local bind mounts; SQLite and the spool remain authoritative."""
import socket
import time
from contextlib import contextmanager
from pathlib import Path


def notify(path):
    try:
        with socket.socket(socket.AF_UNIX,socket.SOCK_DGRAM) as sender:
            sender.setblocking(False)
            sender.sendto(b"1",str(path))
    except OSError:
        # The receiving container may be restarting. It also rescans on startup
        # and on a bounded fallback timeout, so notifications need no retry.
        pass


@contextmanager
def wake_listener(path):
    path=Path(path)
    with socket.socket(socket.AF_UNIX,socket.SOCK_DGRAM) as receiver:
        path.unlink(missing_ok=True)
        try:
            receiver.bind(str(path))
        except OSError:
            yield lambda: time.sleep(2)
            return
        def wait():
            receiver.settimeout(30)
            try:
                receiver.recv(64)
                receiver.setblocking(False)
                # Coalesce work submitted during the preceding conversion.
                while True:
                    receiver.recv(64)
            except (TimeoutError, BlockingIOError):
                pass
        try:
            yield wait
        finally:
            path.unlink(missing_ok=True)
