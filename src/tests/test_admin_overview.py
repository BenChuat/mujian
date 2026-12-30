"""Administrator metrics from synthetic visits, historical logins and a fake proc mount."""
import ipaddress
import os
from pathlib import Path
import struct
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from starlette.requests import Request
from starlette.responses import Response

import admin_overview as overview
import catalog
import database


def xdb(folder,address,parts):
    ip=ipaddress.ip_address(address)
    width=len(ip.packed)
    data=parts.encode()
    record=256+65536*8
    with (folder/f"ip2region_v{ip.version}.xdb").open("wb") as f:
        f.seek(256+(ip.packed[0]*256+ip.packed[1])*8)
        f.write(struct.pack("<II",record,record))
        f.seek(record)
        packed=ip.packed[::-1] if width==4 else ip.packed
        f.write(packed+packed+struct.pack("<HI",len(data),record+width*2+6)+data)


class Timings(unittest.TestCase):
    def test_window_cap_quantiles_threshold_and_expiry(self):
        monitor = overview.ResponseTimes(limit=20)
        with patch.object(overview.time,"monotonic",return_value=5):
            monitor.add(remote=.167, navigation=30.)
            for n in range(1,21):
                monitor.add(navigation=n*.025, storage=.001)
            sample = monitor.snapshot()
            self.assertEqual(sample["navigation"],dict(count=20,p50=250.,p95=475.,slow=0))
            self.assertEqual(sample["storage"]["p95"],1)
            self.assertEqual(sample["remote"]["count"],1)
            self.assertNotIn("display", sample)
        with patch.object(overview.time,"monotonic",return_value=590):
            monitor.add(navigation=.501)
            self.assertEqual(monitor.snapshot()["navigation"]["slow"],1)
        with patch.object(overview.time,"monotonic",return_value=605):
            self.assertEqual(monitor.snapshot(),{"navigation":dict(count=1,p50=501.,p95=501.,slow=1)})
        with patch.object(overview.time,"monotonic",return_value=1190):
            self.assertEqual(monitor.snapshot(),{})


class AdminOverview(unittest.TestCase):
    now=1800000001

    def setUp(self):
        self.temp=Path(self.enterContext(TemporaryDirectory()))
        for key,value in (("DATA",self.temp),("DECKS",self.temp/"decks"),("PUBLIC",self.temp/"public")):
            self.enterContext(patch.object(database,key,value))
        self.enterContext(patch.dict(os.environ,{"ADMIN_EMAIL":"","IP_LOCATION_DIR":str(self.temp),"TRUSTED_PROXY_CIDRS":"127.0.0.1/32","HOST_PROC_DIR":str(self.temp/"unmounted")}))
        database.init_db()
        overview.init_schema()
        with database.db() as c:
            for uid in (1,2):
                c.execute("INSERT INTO users(id,email,password,verified,quota,created_at) VALUES(?,?, 'x',1,10,0)",(uid,f"u{uid}@example.invalid"))
        for name in ("_seen","_pending"):
            self.enterContext(patch.object(overview,name,getattr(overview,name).copy()))
            getattr(overview,name).clear()
        self.enterContext(patch.object(overview,"_last_prune",0))
        overview._window_cache.cache_clear()
        overview._host_snapshot.cache_clear()
        overview.resolve_geo.cache_clear()
        self.addCleanup(overview.resolve_geo.cache_clear)

    def visit(self,path="/library",member=1,at=0,ip="10.2.1.1",media="text/html",status=200,method="GET"):
        req=Request({"type":"http","method":method,"scheme":"https","server":("localhost",443),"path":path,"query_string":b"",
                     "headers":[(b"user-agent",b"Mobile Safari/123"),(b"x-forwarded-for",ip.encode())],"client":("127.0.0.1",3232)})
        if member:
            req.state.catalog_identity={"id":member}
        response=Response(media_type=media,status_code=status)
        with patch.object(overview.time,"time",return_value=self.now+at),patch.object(overview.time,"monotonic",return_value=1000+at):
            overview.collect_activity(req,response)

    def test_authorized_content_only_deduplicated_and_deferred(self):
        with patch.object(database,"db",side_effect=AssertionError("Request path queried SQLite")),patch.object(overview,"resolve_geo",side_effect=AssertionError("Request path read XDB")):
            self.visit()
            self.visit(at=59)
            self.visit("/api/rooms/abcdefgh",at=60,media="application/json")
            self.visit("/api/rooms/abcdefgh/export.pdf",at=121,media="application/pdf")
            self.visit("/api/decks/abc/status",at=122,media="application/json")
            self.visit("/static/whatever",at=123)
            self.visit(at=124,status=403)
            self.visit(at=125,member=None)
            self.visit(at=126,method="POST")
        self.assertEqual(len(overview._pending),2)
        with database.db() as c:
            c.execute("BEGIN IMMEDIATE")
            overview.flush_activity()
            self.assertEqual(len(overview._pending),2)
        overview.flush_activity()
        self.assertEqual(len(overview._pending),0)
        with database.db() as c:
            rows=c.execute("SELECT ip,client,region FROM admin_activity").fetchall()
        self.assertEqual([tuple(r) for r in rows],[("10.2.1.1","手机 · Safari","内网")]*2)

    def test_activity_signals_room_maintenance_only_after_committing(self):
        import rooms
        import threading
        signal = threading.Event()
        writer = rooms.ProgressWriter(self.temp / "platform.db")
        self.addCleanup(writer.close)
        self.visit()
        with patch.object(rooms,"room_wal_dirty",signal), patch.object(rooms,"progress_writer",writer):
            with writer.lease(None) as warm:
                self.assertEqual(warm.execute("PRAGMA wal_autocheckpoint").fetchone()[0],rooms.ROOM_AUTOCHECKPOINT)
                overview.flush_activity(False)
                self.assertFalse(signal.is_set())
                self.assertEqual(len(overview._pending),1)
            with database.db() as other:
                other.execute("BEGIN IMMEDIATE")
                overview.flush_activity()
                self.assertFalse(signal.is_set())
                self.assertEqual(len(overview._pending),1)
            # A failed BEGIN may reset the writer. The next idle tick can
            # reuse a healthy warm connection without opening a competing one.
            with writer.lease(None) as warm:
                pass
            with patch.object(rooms.sqlite3, "connect", side_effect=AssertionError("opened SQLite twice")):
                overview.flush_activity(False)
            self.assertIs(writer.conn,warm)
            self.assertFalse(warm.in_transaction)
        self.assertTrue(signal.is_set())
        self.assertFalse(overview._pending)
        with database.db() as conn:
            self.assertEqual(conn.execute("SELECT count(*) FROM admin_activity").fetchone()[0],1)

    def test_activity_flush_only_yields_for_two_ticks_during_pairing(self):
        import asyncio
        import rooms
        from types import SimpleNamespace
        writer = SimpleNamespace(last_pairing=None)
        ticks, flushed = [], []
        async def pause(seconds):
            self.assertEqual(seconds,5)
            if len(ticks) == 6:
                raise asyncio.CancelledError()
            ticks.append(seconds)
            writer.last_pairing = overview.time.monotonic() if len(ticks)!=6 else None
            if len(ticks) == 5:
                overview._pending.update((i,None) for i in range(overview._BATCH))
        async def flush(fn, drain):
            self.assertIs(fn,overview.flush_activity)
            self.assertFalse(drain)
            flushed.append(len(ticks))
            overview._pending.clear()
        with patch.object(rooms,"progress_writer",writer), patch.object(overview.asyncio,"sleep",pause), \
             patch.object(overview,"run_in_threadpool",flush), self.assertRaises(asyncio.CancelledError):
            asyncio.run(overview.activity_loop())
        self.assertEqual(flushed,[3,5,6])

    def test_true_windows_online_and_historical_source(self):
        xdb(self.temp,"8.8.8.8","中国|广东省|广州市|example|CN")
        xdb(self.temp,"2001:4860::8888","美国|州|城市|example|US")
        self.assertEqual(overview.resolve_geo("8.8.8.8"),("中国 · 广东省 · 广州市","CN","广东省","广州市"))
        self.assertEqual(overview.resolve_geo("2001:4860::8888")[1],"US")
        self.assertEqual(overview.locate("invalid"),"未知")
        self.assertEqual(overview.locate("192.0.2.1"),"未知")
        since=self.now-overview.DAY+1
        with database.db() as c:
            rows=[(1,"8.8.8.8",self.now),(1,"8.8.8.8",self.now-65),(2,"8.8.8.8",since),
                  (1,"10.0.0.1",self.now-20),(1,"203.0.113.2",self.now-150),
                  (2,"8.8.8.8",since-1),(2,"8.8.8.8",self.now+1)]
            c.executemany("INSERT INTO admin_activity VALUES(?,?,?,?,?,?,?,?)",
                          [(uid,ip,"电脑",at,*overview.resolve_geo(ip)) for uid,ip,at in rows])
            log_rows=[("removed@example.invalid",1,"8.8.8.8","未知",since),
                      ("u1@example.invalid",1,"2001:4860::8888","未知",self.now),
                      ("u1@example.invalid",1,"10.0.0.1","内网",self.now),
                      ("u2@example.invalid",0,"8.8.8.8","中国",self.now),
                      ("old@example.invalid",1,"8.8.8.8","未知",since-1)]
            c.executemany("INSERT INTO login_audit(email,ok,ip,region,at) VALUES(?,?,?,?,?)",log_rows)
        with patch.object(overview.time,"time",return_value=self.now):
            data=overview.snapshot(1,80)
            a=data["activity"]
            self.assertEqual((a["active_users"],a["samples"],a["login_successes"]),(2,5,3))
            self.assertEqual(sum(s["samples"] for s in a["series"]),5)
            self.assertEqual(sum(s["logins"] for s in a["series"]),3)
            self.assertEqual(a["series"][0]["start_at"],since)
            self.assertEqual((a["online_users"],a["online_total"],a["online_page"]),(1,3,1))
            self.assertEqual(a["geo"],[{"name":"CN","value":2}])
            self.assertEqual(a["geo_cities"],[{"province":"广东省","name":"广州市","value":2}])
            self.assertEqual((a["unlocated_users"],a["internal_users"]),(1,1))
            self.assertEqual((a["unlocated_logins"],a["internal_logins"]),(1,1))
            self.assertEqual(sorted((d["name"],d["value"]) for d in a["login_geo"]),[("CN",1),("US",1)])
            self.assertEqual(overview.snapshot(7)["activity"]["login_successes"],4)

    def test_first_snapshot_flushes_when_possible_and_survives_a_busy_writer(self):
        self.visit()
        with patch.object(overview.time,"time",return_value=self.now):
            with database.db() as c:
                c.execute("BEGIN IMMEDIATE")
                self.assertEqual(overview.snapshot()["activity"]["online_users"],0)
            self.assertEqual(len(overview._pending),1)
            self.assertEqual(overview.snapshot()["activity"]["online_users"],1)

    def test_pagination_and_deleted_accounts(self):
        with database.db() as c:
            c.executemany("INSERT INTO admin_activity VALUES(1,?,'手机',?,'内网','','','')",
                          [(f"10.0.0.{n}",self.now-n) for n in range(30)])
        with patch.object(overview.time,"time",return_value=self.now):
            a=overview.snapshot(1,2)["activity"]
        self.assertEqual((a["online_users"],a["online_total"],a["online_pages"],len(a["online"])),(1,30,2,5))
        self.assertEqual(a["online"][0]["at"],self.now-25)
        self.visit(member=2)
        with database.db() as c:
            c.execute("DELETE FROM users WHERE id=2")
        overview.flush_activity()
        self.assertEqual(len(overview._pending),0)

    def test_startup_page_visit_and_admin_only_endpoint(self):
        from fastapi.testclient import TestClient
        from app import app
        import rooms
        import secrets
        import time
        credentials={uid:secrets.token_urlsafe(24) for uid in (1,2)}
        with database.db() as c:
            c.execute("UPDATE users SET role='admin' WHERE id=1")
            c.executemany("INSERT INTO web_sessions VALUES(?,?,?)",
                          [(database.digest(raw),uid,int(time.time())+600) for uid,raw in credentials.items()])
        with patch.multiple(catalog,DATA=self.temp,DECKS=self.temp/"decks",PUBLIC=self.temp/"public"),patch.object(rooms,"DATA",self.temp),patch.dict(os.environ,{"SMTP_HOST":""}),TestClient(app,base_url=rooms.BASE) as client:
            path="/api/admin/overview?days=1"
            self.assertEqual(client.get(path).status_code,401)
            client.cookies.set(database.COOKIE,credentials[2])
            self.assertEqual(client.get(path).status_code,403)
            self.assertEqual(client.get("/library").status_code,200)
            client.cookies.set(database.COOKIE,credentials[1])
            result=client.get(path)
            self.assertEqual(result.status_code,200)
            self.assertEqual(result.json()["activity"]["active_users"],1)
            self.assertEqual(result.json()["activity"]["online"][0]["username"],"演讲者2")
            self.assertEqual(client.get("/api/admin/overview?days=4").status_code,422)

    def test_backup_marker_is_bounded_and_does_not_leak_details(self):
        import json
        marker=self.temp/".backup-status.json"
        current=200000
        self.assertEqual(overview.backup_status(self.temp,current),{"state":"unknown"})
        for value, expected in (
                ({"ok":True,"at":current,"path":"private"}, {"state":"ok","at":current}),
                ({"ok":True,"at":current-31*3600},{"state":"stale","at":current-31*3600}),
                ({"ok":False,"attempt":current,"error":"private"},{"state":"failed","at":current}),
                ({"ok":True,"at":"oops"},{"state":"unknown"}),
                ({"ok":True,"at":current,"text":"x"*4096},{"state":"unknown"})):
            marker.write_text(json.dumps(value))
            self.assertEqual(overview.backup_status(self.temp,current),expected)

    def test_host_mount_cache_delta_and_missing_values(self):
        proc=self.temp/"proc"
        proc.mkdir()
        (proc/"meminfo").write_text("MemTotal:       100000 kB\nMemAvailable:    72000 kB\n")
        (proc/"loadavg").write_text("1.2 2.3 3.4 1/8 30\n")
        (proc/"uptime").write_text("90000.5 200.0\n")
        with patch.object(overview,"_cpu_ticks",side_effect=[(100,60,4,5),(200,110,4,19)]) as ticks,patch.object(overview.time,"sleep"):
            host=overview._host_snapshot(proc,self.temp,1)
            self.assertEqual(overview._host_snapshot(proc,self.temp,1),host)
            self.assertEqual(ticks.call_count,2)
        self.assertEqual((host["cpu_percent"],host["cpu_count"],host["memory_percent"]),(50,4,28))
        self.assertEqual(host["io_wait_percent"],14)
        self.assertEqual(host["memory_total_bytes"],100000*1024)
        self.assertEqual(host["load"],[1.2,2.3,3.4])
        self.assertEqual(host["uptime_seconds"],90000)
        self.assertGreater(host["disk_total_bytes"],0)
        missing=overview._host_snapshot(self.temp/"missing",self.temp,2)
        self.assertIsNone(missing["cpu_percent"])
        self.assertIsNone(missing["memory_used_bytes"])


if __name__=="__main__":
    unittest.main()
