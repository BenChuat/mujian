"""One rehearsal clock per room. Only transitions write to SQLite."""
import time


def now_ms():
    return time.time_ns() // 1_000_000


def settle(clock, page, at):
    """Close one running interval on its original slide."""
    if clock["since"] is not None:
        key = str(page)
        elapsed = max(0, at - clock["since"])
        clock["pages"][key] = clock["pages"].get(key, 0) + elapsed
        clock["since"] = None


def offline_clock(candidate, page_count, created, at, version):
    if not isinstance(candidate, dict):
        return None
    totals = candidate.get("pages")
    if not isinstance(totals, dict) or len(totals) > page_count or "since" not in candidate:
        return None
    # The display may be offline, but it cannot have rehearsed longer than
    # this room has existed. Allow a small amount of device clock drift.
    allowance = 60_000
    lifetime = max(0, at - created) + allowance
    total = 0
    for key, elapsed in totals.items():
        if not (isinstance(key, str) and key.isascii() and key.isdecimal() and
                len(key) <= len(str(page_count)) and str(int(key)) == key and int(key) < page_count):
            return None
        if type(elapsed) is not int or elapsed < 0:
            return None
        total += elapsed
    since = candidate["since"]
    if since is not None:
        if type(since) is not int or not created - allowance <= since <= at + allowance:
            return None
        since = min(at, since)
        total += at - since
    if total > lifetime:
        return None
    return {"pages":dict(totals), "since":since, "version":version + 1}


def update(state, msg, previous_page, page_count, created, at):
    """Apply after the page/end mutation, in the same database transaction."""
    kind = msg["type"]
    clock = state.get("timing")
    page = state["page"]
    if kind == "restore" and "timing" in msg["state"]:
        version = clock["version"] if clock else 0
        base = msg.get("timing_base")
        incoming = None
        if type(base) is int and base == version:
            incoming = offline_clock(msg["state"]["timing"], page_count, created, at, version)
        if incoming is not None:
            if incoming["since"] is not None:
                incoming["pages"].setdefault(str(page), 0)
            if state["ended"]:
                settle(incoming, page, at)
            state["timing"] = incoming
            return
        # Preserve the authoritative clock on a fork. Ink and navigation
        # can still return through the ordinary owner-only recovery path.
        msg["_timing_conflict"] = True

    if kind == "timer":
        action = msg.get("action")
        if action not in ("start", "resume", "pause", "reset"):
            raise ValueError("未知的计时操作")
        if clock is None:
            if action in ("start", "resume"):
                state["timing"] = {"pages":{str(page):0}, "since":at, "version":1}
            return
        if action == "reset":
            running = clock["since"] is not None
            clock["pages"] = {str(page):0} if running else {}
            clock["since"] = at if running else None
        elif action == "pause" and clock["since"] is not None:
            settle(clock, page, at)
        elif action == "resume" and clock["since"] is None:
            clock["pages"].setdefault(str(page), 0)
            clock["since"] = at
        else:
            return
    elif clock and clock["since"] is not None and (page != previous_page or state["ended"]):
        settle(clock, previous_page, at)
        if not state["ended"]:
            clock["pages"].setdefault(str(page), 0)
            clock["since"] = at
    else:
        return
    clock.pop("suspended",None)
    clock["version"] += 1
