"""Bounded authenticated activity and on-demand NAS metrics for the admin console."""
import asyncio
from collections import Counter, OrderedDict, deque
from datetime import datetime, timedelta, timezone
from functools import lru_cache
import ipaddress
import json
from itertools import islice
import logging
import os
from pathlib import Path
import re
import sqlite3
import struct
import threading
import time

from starlette.concurrency import run_in_threadpool

import database

CST = timezone(timedelta(hours=8))
DAY = 86400
ONLINE_SECONDS = 300
ONLINE_PAGE = 25
_QUEUE_LIMIT = 4096
_BATCH = 256
_AGE = 31 * DAY
_lock = threading.Lock()
_seen = OrderedDict()
_pending = OrderedDict()
_dropped_samples = 0
_last_prune = 0
_flush_lock = threading.Lock()
_logger = logging.getLogger(__name__)


class ResponseTimes:
    """Server-side timings only. No room, user or device identifiers."""
    def __init__(self, limit=2048):
        self.lock = threading.Lock()
        self.samples = {k:deque(maxlen=limit) for k in ("navigation","storage","remote","display")}

    def add(self, **seconds):
        with self.lock:
            now = time.monotonic()
            for name, value in seconds.items():
                self.samples[name].append((now,max(0.,value*1000)))

    def prune(self):
        with self.lock:
            cutoff = time.monotonic() - 600
            for rows in self.samples.values():
                while rows and rows[0][0] <= cutoff:
                    rows.popleft()

    def snapshot(self):
        self.prune()
        with self.lock:
            batches = {key:list(rows) for key,rows in self.samples.items()}
        result = {}
        for key,rows in batches.items():
            values = sorted(ms for _,ms in rows)
            n = len(values)
            if n:
                result[key] = {"count":n, "p50":round(values[(n-1)//2],1),
                               "p95":round(values[(95*n-1)//100],1),
                               "slow":sum(ms>500 for ms in values)}
        return result


responses = ResponseTimes()

_ROOM_BOOTSTRAP = re.compile(r"/api/rooms/[A-Za-z0-9_-]{8,100}\Z")
_EMPTY_GEO = ("未知", "", "", "")
_LOCAL_NETS = tuple(ipaddress.ip_network(cidr) for cidr in ("10.0.0.0/8","172.16.0.0/12","192.168.0.0/16","100.64.0.0/10","fc00::/7"))


@lru_cache(maxsize=4096)
def resolve_geo(ip):
    """Display label, ISO country, Chinese province, Chinese city; no network required."""
    try:
        address = ipaddress.ip_address(ip)
        if address.is_loopback or address.is_link_local or any(address in net for net in _LOCAL_NETS):
            return ("内网","","","")
        if not address.is_global or address.is_multicast or address.is_unspecified:
            return _EMPTY_GEO
        width = len(address.packed)
        record_size = 2*width+6
        root = Path(os.environ.get("IP_LOCATION_DIR","/ip-location"))
        with (root/f"ip2region_v{address.version}.xdb").open("rb") as stream:
            stream.seek(256+(address.packed[0]*256+address.packed[1])*8)
            start,end = struct.unpack("<II",stream.read(8))
            lo,hi = (0,(end-start)//record_size) if start and end else (0,-1)
            while lo<=hi:
                mid = (lo+hi)//2
                stream.seek(start+mid*record_size)
                record = stream.read(record_size)
                first,last = record[:width],record[width:2*width]
                if address.version==4:
                    first,last = first[::-1],last[::-1]
                if address.packed<first:
                    hi=mid-1
                elif address.packed>last:
                    lo=mid+1
                else:
                    size,pointer=struct.unpack("<HI",record[2*width:])
                    stream.seek(pointer)
                    parts=stream.read(size).decode().split("|")
                    parts=[s.strip() if s.strip() not in ("","0") else "" for s in parts]
                    parts+=([""]*5)
                    country=next((s.upper() for s in (parts[4],parts[0]) if re.fullmatch("[A-Za-z]{2}",s)),"")
                    if not country and parts[0] in {"中国","中华人民共和国","China"}:
                        country="CN"
                    label=" · ".join(dict.fromkeys(s for s in (parts[0] or country,parts[1],parts[2]) if s)) or "未知"
                    return (label[:160],country,parts[1] if country=="CN" else "",parts[2] if country=="CN" else "")
    except (OSError,ValueError,struct.error,UnicodeError):
        pass
    return _EMPTY_GEO


def locate(ip):
    return resolve_geo(ip)[0]


def _historical_geo(ip,region):
    mapped=resolve_geo(ip)
    if mapped[1] or mapped[0]=="内网":
        return mapped
    fields=[s.strip() for s in region.split("·")] if region else []
    if not fields or fields[0] in {"","未知","unknown"}:
        return mapped
    if fields[0]=="内网":
        return ("内网","","","")
    first=fields[0]
    country=first.upper() if re.fullmatch("[A-Za-z]{2}",first) else ""
    if first in {"中国","China","中华人民共和国"}:
        country="CN"
    # Historical display labels omit missing slots, so don't turn a city into a province.
    province=next((s for s in fields[1:] if s.endswith(("省","自治区","特别行政区")) or s in {"北京","北京市","天津","天津市","重庆","重庆市","上海","上海市"}),"") if country=="CN" else ""
    city=next((s for s in fields[1:] if s.endswith("市") and s!=province),"") if country=="CN" else ""
    return (region,country,province,city)


def init_schema():
    with database.db() as conn:
        conn.executescript("""
            CREATE TABLE IF NOT EXISTS admin_activity (
              user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
              ip TEXT NOT NULL, client TEXT NOT NULL, at INTEGER NOT NULL,
              region TEXT NOT NULL, country TEXT NOT NULL, province TEXT NOT NULL, city TEXT NOT NULL);
            CREATE INDEX IF NOT EXISTS admin_activity_at ON admin_activity(at);
            CREATE INDEX IF NOT EXISTS admin_activity_owner ON admin_activity(user_id);
            CREATE TABLE IF NOT EXISTS admin_activity_origin(id INTEGER PRIMARY KEY CHECK(id=1), at INTEGER NOT NULL);
        """)
        conn.execute("INSERT OR IGNORE INTO admin_activity_origin VALUES(1,?)",(int(time.time()),))


def _client(user_agent):
    ua=user_agent[:512]
    device=("平板" if "iPad" in ua or ("Android" in ua and "Mobile" not in ua) else
            "手机" if any(s in ua for s in ("Mobile","Android","iPhone")) else "电脑")
    browser=next((label for key,label in (("Edg/","Edge"),("EdgiOS/","Edge"),("EdgA/","Edge"),
                 ("Firefox/","Firefox"),("FxiOS/","Firefox"),("Chrome/","Chrome"),("CriOS/","Chrome"),("Safari/","Safari")) if key in ua),"其他")
    return device+" · "+browser


def collect_activity(request,response):
    """Event-loop hook: use already-resolved identity, enqueue a sample, perform no I/O."""
    global _dropped_samples
    user=getattr(request.state,"catalog_identity",None)
    if user is None or request.method!="GET" or response.status_code!=200:
        return
    path=request.url.path
    if not _ROOM_BOOTSTRAP.fullmatch(path):
        if not response.headers.get("content-type","").lower().startswith("text/html") or path.startswith(("/api/","/static/","/assets/")):
            return
    from catalog import client_ip
    key=(user["id"],client_ip(request),_client(request.headers.get("user-agent","")))
    monotonic=time.monotonic()
    with _lock:
        if monotonic-_seen.get(key,float("-inf"))<60:
            return
        _seen[key]=monotonic
        _seen.move_to_end(key)
        if len(_seen)>2*_QUEUE_LIMIT:
            _seen.popitem(last=False)
        stamp=int(time.time())
        _pending[(key,stamp)]=None
        if len(_pending)>_QUEUE_LIMIT:
            _pending.popitem(last=False)
            _dropped_samples+=1


def flush_activity(drain=True):
    """Short write budget; rooms retain priority and a busy batch stays queued."""
    import rooms
    global _last_prune
    if not _flush_lock.acquire(blocking=drain):
        return
    try:
        with _lock:
            limit=len(_pending) if drain else _BATCH
            work=list(islice(_pending,limit))
        stamp=int(time.time())
        prune=stamp-_last_prune>=3600
        if not work and not prune:
            return
        for offset in range(0,max(1,len(work)),_BATCH):
            batch=work[offset:offset+_BATCH]
            rows=[(uid,ip,client,at,*resolve_geo(ip),uid) for (uid,ip,client),at in batch]
            try:
                # Reuse the NORMAL writer. Opening another connection during
                # pairing can block even on a PRAGMA's first read of the WAL.
                # Periodic batches never queue behind an active room write.
                with rooms.room_write(normal=True, busy_ms=80 if drain else 0, kind="activity") as conn:
                    if rows:
                        conn.executemany("""INSERT INTO admin_activity(user_id,ip,client,at,region,country,province,city)
                            SELECT ?,?,?,?,?,?,?,? WHERE EXISTS(SELECT 1 FROM users WHERE id=? AND disabled=0)""",rows)
                    if prune:
                        trimmed=conn.execute("""DELETE FROM admin_activity WHERE rowid IN
                            (SELECT rowid FROM admin_activity WHERE at<? ORDER BY at LIMIT 1024)""",(stamp-_AGE,)).rowcount
            except rooms.RoomStorageBusy:
                return
            except sqlite3.OperationalError as exc:
                if (getattr(exc,"sqlite_errorcode",0)&255) in (sqlite3.SQLITE_BUSY,sqlite3.SQLITE_LOCKED):
                    return
                raise
            with _lock:
                for key in batch:
                    _pending.pop(key,None)
            if prune:
                if trimmed<1024:
                    _last_prune=stamp
                prune=False
    finally:
        _flush_lock.release()


async def activity_loop():
    import rooms
    skipped = 0
    while True:
        await asyncio.sleep(5)
        responses.prune()
        # Give a new remote at most two ticks of priority. A full
        # batch, an explicit dashboard read, and shutdown still flush normally.
        writer = rooms.progress_writer
        if (writer and writer.last_pairing is not None and skipped < 2
                and len(_pending) < _BATCH
                and time.monotonic() - writer.last_pairing < rooms.ROOM_PAIRING_GRACE):
            skipped += 1
            continue
        skipped = 0
        try:
            await run_in_threadpool(flush_activity,False)
        except (OSError,sqlite3.Error):
            _logger.warning("Admin activity batch deferred")


def _cpu_ticks(proc):
    with (proc/"stat").open() as stream:
        cpu=stream.readline().split()
        values=list(map(int,cpu[1:9]))
        if cpu[0]!="cpu" or len(values)!=8:
            raise ValueError("bad CPU counters")
        cores=0
        for line in stream:
            if not line.startswith("cpu") or not line[3:4].isdigit():
                break
            cores+=1
    return sum(values),values[3]+values[4],cores,values[4]


@lru_cache(maxsize=2)
def _host_snapshot(proc,data,window):
    result=dict(cpu_percent=None,io_wait_percent=None,cpu_count=None,memory_percent=None,memory_used_bytes=None,memory_total_bytes=None,
                load=None,uptime_seconds=None,disk_total_bytes=None,disk_free_bytes=None)
    try:
        total1,idle1,count,wait1=_cpu_ticks(proc)
        # Only an administrator's refresh triggers the two counter reads.
        time.sleep(.15)
        total2,idle2,_,wait2=_cpu_ticks(proc)
        delta=total2-total1
        if delta>0 and 0<=idle2-idle1<=delta:
            result["cpu_percent"]=round(100*(1-(idle2-idle1)/delta),1)
            if 0<=wait2-wait1<=idle2-idle1:
                result["io_wait_percent"]=round(100*(wait2-wait1)/delta,1)
        result["cpu_count"]=count or None
    except (ValueError,IndexError,OSError):
        pass
    try:
        memory={k:int(v.split()[0])*1024 for k,v in (line.split(":",1) for line in (proc/"meminfo").read_text().splitlines()) if k in {"MemTotal","MemAvailable"}}
        total,available=memory["MemTotal"],memory["MemAvailable"]
        if total>0 and 0<=available<=total:
            result.update(memory_total_bytes=total,memory_used_bytes=total-available,memory_percent=round((1-available/total)*100,1))
    except (ValueError,IndexError,KeyError,OSError):
        pass
    try:
        result["load"]=[float(n) for n in (proc/"loadavg").read_text().split()[:3]]
        result["uptime_seconds"]=int(float((proc/"uptime").read_text().split()[0]))
    except (ValueError,IndexError,OSError):
        pass
    try:
        info=os.statvfs(data)
        result.update(disk_total_bytes=info.f_blocks*info.f_frsize,disk_free_bytes=info.f_bavail*info.f_frsize)
    except OSError:
        pass
    return result


def _region_counts(conn,since,now,fields):
    columns=",".join(fields)
    conditions=" AND ".join(f"{f}<>''" for f in fields)
    rows=conn.execute(f"""SELECT {columns},count(DISTINCT user_id) AS n FROM admin_activity
                      WHERE at BETWEEN ? AND ? AND {conditions} GROUP BY {columns} ORDER BY n DESC,{columns}""",(since,now))
    if len(fields)==2:
        return [{"province":r[0],"name":r[1],"value":r["n"]} for r in rows]
    return [{"name":r[0],"value":r["n"]} for r in rows]


def _login_map(rows):
    countries,provinces,cities=Counter(),Counter(),Counter()
    unknown=internal=0
    for ip,region,count in rows:
        label,country,province,city=_historical_geo(ip,region)
        if not country:
            unknown+=count
            if label=="内网":
                internal+=count
            continue
        countries[country]+=count
        if province:
            provinces[province]+=count
            if city:
                cities[(province,city)]+=count
    return dict(login_geo=[{"name":k,"value":v} for k,v in countries.most_common()],
                login_geo_provinces=[{"name":k,"value":v} for k,v in provinces.most_common()],
                login_geo_cities=[{"province":p,"name":c,"value":v} for (p,c),v in cities.most_common()],
                unlocated_logins=unknown,internal_logins=internal)


def _series(conn,since,now,days):
    span=3600 if days==1 else DAY
    offset=8*3600
    def bucket(ts):
        return (ts+offset)//span
    slots={}
    for b in range(bucket(since),bucket(now)+1):
        start=b*span-offset
        label=datetime.fromtimestamp(start,CST).strftime("%m-%d %H:00" if days==1 else "%Y-%m-%d")
        slots[b]={"label":label,"start_at":max(start,since),"users":0,"samples":0,"logins":0}
    for b,users,samples in conn.execute("""SELECT (at+?)/?,count(DISTINCT user_id),count(*) FROM admin_activity
                            WHERE at BETWEEN ? AND ? GROUP BY 1""",(offset,span,since,now)):
        slots[b].update(users=users,samples=samples)
    for b,logins in conn.execute("""SELECT (at+?)/?,count(*) FROM login_audit WHERE ok=1
                                    AND at BETWEEN ? AND ? GROUP BY 1""",(offset,span,since,now)):
        slots[b]["logins"]=logins
    return list(slots.values())


def _activity_window(conn,since,now,days):
    active,samples,unlocated,internal=conn.execute("""SELECT count(DISTINCT user_id),count(*),
        count(DISTINCT CASE WHEN country='' THEN user_id END),count(DISTINCT CASE WHEN region='内网' THEN user_id END)
        FROM admin_activity WHERE at BETWEEN ? AND ?""",(since,now)).fetchone()
    series=_series(conn,since,now,days)
    regions=conn.execute("""SELECT region,count(DISTINCT user_id) AS users,count(*) AS samples FROM admin_activity
                         WHERE at BETWEEN ? AND ? GROUP BY region ORDER BY samples DESC,region LIMIT 100""",(since,now))
    return dict(started_at=conn.execute("SELECT at FROM admin_activity_origin WHERE id=1").fetchone()[0],
        active_users=active,samples=samples,unlocated_users=unlocated,internal_users=internal,
        regions=[dict(r) for r in regions],
        series=series,login_successes=sum(s["logins"] for s in series),geo=_region_counts(conn,since,now,("country",)),
        geo_provinces=_region_counts(conn,since,now,("province",)),geo_cities=_region_counts(conn,since,now,("province","city")))


def _online(conn,now,page):
    since=now-ONLINE_SECONDS+1
    common="""FROM admin_activity a JOIN users u ON u.id=a.user_id
              WHERE a.at BETWEEN ? AND ? AND u.disabled=0 GROUP BY a.user_id,a.ip,a.client"""
    total,users=conn.execute("SELECT count(*),count(DISTINCT user_id) FROM (SELECT a.user_id "+common+")",(since,now)).fetchone()
    pages=max(1,(total+ONLINE_PAGE-1)//ONLINE_PAGE)
    page=min(pages,max(1,page))
    # MAX(at) supplies region from the latest sample of each account/device/IP tuple.
    rows=conn.execute("""SELECT u.username,a.ip,a.region,a.client,max(a.at) as at """+common+
        " ORDER BY at DESC,a.user_id,a.ip,a.client LIMIT ? OFFSET ?",(since,now,ONLINE_PAGE,(page-1)*ONLINE_PAGE))
    return dict(online_users=users,online_total=total,online_page=page,online_pages=pages,online=[dict(r) for r in rows])


@lru_cache(maxsize=6)
def _window_cache(dbroot,days,window):
    stamp=int(time.time())
    since=stamp-days*DAY+1
    with database.db() as conn:
        conn.execute("BEGIN")
        activity=_activity_window(conn,since,stamp,days)
        login_rows=conn.execute("""SELECT ip,region,count(*) FROM login_audit WHERE ok=1 AND at BETWEEN ? AND ?
                                   GROUP BY ip,region""",(since,stamp)).fetchall()
    # Resolve the unique historical IPs after releasing the read transaction.
    activity.update(_login_map(login_rows))
    return stamp,activity


def backup_status(data, now):
    """Only expose a status and timestamps. The web service cannot read the backup mount."""
    marker = data / ".backup-status.json"
    unknown = {"state":"unknown"}
    try:
        if marker.is_symlink() or not marker.is_file():
            return unknown
        with marker.open("rb") as f:
            raw = f.read(4097)
        if len(raw) > 4096:
            return unknown
        value = json.loads(raw)
        if not isinstance(value,dict) or type(value.get("ok")) is not bool:
            return unknown
        stamp = value.get("at" if value["ok"] else "attempt")
        if type(stamp) is not int or not 0 < stamp <= now + 60:
            return unknown
        if not value["ok"]:
            return {"state":"failed","at":stamp}
        return {"state":"stale" if now-stamp > 30*3600 else "ok","at":stamp}
    except (OSError,ValueError,RecursionError):
        return unknown


def platform_counts(conn):
    return dict(conn.execute("""SELECT (SELECT count(*) FROM users) AS users,(SELECT count(*) FROM decks) AS decks,
        (SELECT count(*) FROM decks WHERE status IN ('queued','processing')) AS queue,
        (SELECT count(*) FROM decks WHERE status='failed') AS failed,
        (SELECT count(*) FROM mail_outbox) AS mail,(SELECT count(*) FROM publications WHERE state='pending') AS pending""").fetchone())


def snapshot(days=1,online_page=1):
    """Admin-only caller. Run in a synchronous route or a threadpool."""
    if days not in (1,7,30):
        raise ValueError("统计范围应为 1、7 或 30 天")
    try:
        flush_activity(drain=False)
    except (OSError,sqlite3.Error):
        _logger.warning("Admin overview using last persisted activity")
    now=int(time.time())
    # A short cache shares the historical aggregates across admin tabs and pages.
    stamp,historical=_window_cache(database.DATA,days,now//10)
    activity=dict(historical)
    with database.db() as conn:
        conn.execute("BEGIN")
        activity.update(_online(conn,now,online_page))
        counts=platform_counts(conn)
    with _lock:
        activity["dropped_since_restart"]=_dropped_samples
    host=_host_snapshot(Path(os.environ.get("HOST_PROC_DIR","/host-proc")),database.DATA,int(time.monotonic()//10))
    return {"updated_at":now,"activity_as_of":stamp,"days":days,"host":host,"activity":activity,
            "backup":backup_status(database.DATA,now),"counts":counts,"responses":responses.snapshot()}
