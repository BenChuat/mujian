import json
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import database
import rehearsal
import rooms


class RehearsalClock(unittest.TestCase):
    def setUp(self):
        disk = self.enterContext(TemporaryDirectory())
        self.enterContext(patch.object(database, "DATA", Path(disk)))
        with database.db() as c:
            c.executescript("""
                CREATE TABLE rooms(id TEXT PRIMARY KEY,created INTEGER,state TEXT,remote TEXT,ended INTEGER);
                CREATE TABLE room_ops(room TEXT,op TEXT,PRIMARY KEY(room,op));
                CREATE TABLE invites(room TEXT);
            """)
            c.execute("INSERT INTO rooms(id,created,state) VALUES('test',100,?)",
                      (json.dumps(rooms.initial()),))
        self.seq = 0

    def command(self, ms, kind, role="display", **fields):
        self.seq += 1
        message = {"type":kind, "id":f"command-{self.seq:04d}", **fields}
        with patch.object(rehearsal, "now_ms", return_value=100_000+ms):
            return rooms.mutation("test", message, 4, role)

    def test_revisit_steps_pause_resume_and_finish(self):
        first = self.command(1000, "timer", action="start")
        self.assertEqual(first["rev"],0)
        self.command(2000, "set", patch={"step":1})
        self.command(3000, "set", patch={"page":2})
        self.command(6500, "set", patch={"page":0})
        self.command(8000, "timer", role="remote", action="pause")
        self.command(9500, "set", patch={"page":1})
        self.command(10000, "timer", action="start")  # Refresh does not unpause.
        self.command(11000, "timer", action="resume")
        self.command(11500, "timer", action="resume")
        ended = self.command(13000, "end")
        self.assertEqual(ended["timing"]["pages"], {"0":3500,"2":3500,"1":2000})
        self.assertIsNone(ended["timing"]["since"])
        with database.db() as c:
            self.assertEqual(json.loads(c.execute("SELECT state FROM rooms").fetchone()[0]),ended)

    def test_concurrent_starts_and_retry_leave_first_navigation_valid(self):
        def start(n):
            return rooms.mutation("test",{"type":"timer","action":"start","id":f"parallel-{n}"},4,"display")
        with ThreadPoolExecutor(2) as pool, patch.object(rehearsal,"now_ms",return_value=101000):
            list(pool.map(start,[1,2]))
        state = self.command(2500, "set", base_rev=0, id="same-operation", patch={"page":1})
        repeated = self.command(6200, "set", base_rev=0, id="same-operation", patch={"page":1})
        self.assertEqual(state,repeated)
        self.assertEqual(state["timing"],{"pages":{"0":1500,"1":0},"since":102500,"version":2})

    def test_offline_pages_resumed_once_after_restore(self):
        self.command(1000, "timer", action="start")
        snapshot = {**rooms.initial(), "page":2, "timing":{
            "pages":{"0":1900,"1":2100,"2":0}, "since":105000,"version":13}}
        result = self.command(8000,"restore",id="offline-one",timing_base=1,state=snapshot)
        retry = self.command(9000,"restore",id="offline-one",timing_base=1,state=snapshot)
        self.assertFalse(result["restored_timing_conflict"])
        self.assertEqual(result,retry)
        self.assertEqual(self.command(10000,"end")["timing"],
                         {"pages":{"0":1900,"1":2100,"2":5000},"since":None,"version":3})

    def test_stale_or_invalid_offline_time_cannot_overwrite_concurrent_work(self):
        self.command(1000,"timer",action="start")
        self.command(6000,"timer",action="pause")
        state = {**rooms.initial(),"page":2,"timing":{"pages":{"2":3000},"since":None}}
        fork = self.command(8000,"restore",state=state,timing_base=1)
        self.assertTrue(fork["restored_timing_conflict"])
        self.assertEqual(fork["timing"]["pages"],{"0":5000})
        state["timing"]["pages"]={"4":100000000}
        invalid = self.command(8500,"restore",state=state,timing_base=2)
        self.assertTrue(invalid["restored_timing_conflict"])
        self.assertEqual(invalid["timing"],fork["timing"])
        with self.assertRaises(ValueError):
            self.command(9000,"restore",role="remote",state=state,timing_base=2)

    def test_auto_pause_ignores_gap_but_manual_pause_stays_paused(self):
        self.command(1000,"timer",action="start")
        state=rooms.suspend_clock("test",103000)
        self.assertTrue(state["timing"]["suspended"])
        self.assertEqual(state["timing"]["pages"],{"0":2000})
        self.assertIsNone(rooms.suspend_clock("test",108000))
        resumed=self.command(90000000,"timer",action="resume")
        self.assertNotIn("suspended",resumed["timing"])
        self.command(90000500,"timer",action="pause")
        self.assertIsNone(rooms.suspend_clock("test",90101000))
        self.assertEqual(self.command(90100000,"end")["timing"]["pages"],{"0":2500})
        self.assertIsNone(rooms.suspend_clock("test",90201000))

    def test_offline_authoritative_timings_can_replace_provisional_pause(self):
        self.command(1000,"timer",action="start")
        paused=rooms.suspend_clock("test",103000)
        self.assertEqual(paused["timing"]["version"],1)
        local={**rooms.initial(),"page":1,"timing":{"pages":{"0":3000,"1":500},"since":104500}}
        restored=self.command(7000,"restore",state=local,timing_base=1)
        self.assertFalse(restored["restored_timing_conflict"])
        self.assertEqual(self.command(8500,"end")["timing"]["pages"],{"0":3000,"1":4500})

    def test_reset_and_legacy_end(self):
        self.command(1000, "timer", action="start")
        self.command(3000, "set", patch={"page":1})
        cleared = self.command(4800, "timer", action="reset")
        self.assertEqual(cleared["timing"]["pages"],{"1":0})
        self.command(6000,"timer",action="pause")
        reset = self.command(7000, "timer", action="reset")
        self.assertEqual(reset["timing"]["pages"],{})
        self.assertIsNone(reset["timing"]["since"])
        with database.db() as c:
            c.execute("UPDATE rooms SET state=?", (json.dumps(rooms.initial()),))
        self.assertNotIn("timing", self.command(8000,"end"))
