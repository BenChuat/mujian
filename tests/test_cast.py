"""Mobile V1. No live passwords, network or NAS mounts required."""
import json
import os
import secrets
import sqlite3
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from fastapi import FastAPI, WebSocketDisconnect
from fastapi.testclient import TestClient

import casting
from casting import live,store
import catalog
import database
import rooms
import worker


class Mobile(unittest.TestCase):
    def setUp(self):
        self.root=Path(self.enterContext(TemporaryDirectory()))
        for mod in (catalog,database):
            self.enterContext(patch.multiple(mod,DATA=self.root,PUBLIC=self.root/"public",DECKS=self.root/"decks"))
        for mod in (rooms,store,worker):
            self.enterContext(patch.object(mod,"DATA",self.root))
        self.enterContext(patch.dict(os.environ,{"ADMIN_EMAIL":""}))
        self.enterContext(patch.multiple(live,shows={},recent={},waiting={},attempts=live.OrderedDict()))
        database.init_db()
        rooms.init_rooms()
        self.session=secrets.token_urlsafe(32)
        self.screen=secrets.token_urlsafe(32)
        self.host=secrets.token_urlsafe(32)
        self.owner={"cookie":f"{live.HOST}={self.host}; {database.COOKIE}={self.session}"}
        self.browser={"cookie":live.SCREEN+"="+self.screen}
        self.guest={"cookie":live.HOST+"="+secrets.token_urlsafe(32)}
        self.deck="c"*32
        self.pub="a"*32
        with database.db() as conn:
            conn.execute("""INSERT INTO users(id,email,password,verified,profile_completed,quota,created_at)
                VALUES(1,'test@example.invalid','x',1,1,1024,unixepoch())""")
            conn.execute("INSERT INTO web_sessions VALUES(?,1,unixepoch()+3600)",(database.digest(self.session),))
            conn.execute("""INSERT INTO decks(id,owner_id,title,ext,size,status,created_at,updated_at)
                VALUES(?,1,'Secret filename','pptx',1010,'ready',1,1)""",(self.deck,))
            conn.execute("""INSERT INTO publications(id,deck_id,title,pages,state,created_at)
                VALUES(?,?,'Shared',2,'approved',1)""",(self.pub,self.deck))
        self.fixture(database.DECKS/self.deck/"render")
        folder=database.PUBLIC/self.pub
        folder.mkdir()
        for n in (1,2):
            (folder/f"{n}.png").write_bytes(b"reviewed")
        app=FastAPI()
        app.include_router(casting.router)
        app.include_router(catalog.router)
        app.include_router(rooms.router)
        self.client=self.enterContext(TestClient(app,base_url=rooms.BASE))

    def fixture(self, folder):
        folder.mkdir(parents=True)
        pages=[]
        for n in range(3):
            (folder/f"{n}.png").write_bytes(f"page {n}".encode())
            pages.append({"image":f"{n}.png","hidden":n==1,"notes":f"private {n}","width":1280,"height":720})
        (folder/"manifest.json").write_text(json.dumps(dict(slides=pages,dynamic="deck.pptx")))
        (folder/"deck.pptx").write_bytes(b"PRIVATE")

    def post(self,path,body,user=None):
        return self.client.post("/api/cast/"+path,headers=user or self.owner,json=body)

    def begin(self,**options):
        data=dict(source="library",id=self.deck)
        data.update(options)
        res=self.post("start",data)
        self.assertEqual(res.status_code,200,res.text)
        return res.json()

    def control(self,show,action,**kw):
        return self.post(show["id"]+"/control",dict(action=action,**kw))

    def join(self,show):
        r=self.post("redeem",dict(code=show["code"]),self.browser)
        self.assertEqual(r.status_code,200,r.text)
        self.assertEqual(list(r.json()),["id"])

    def ws(self,ident,role):
        base=rooms.BASE.replace("https:", "wss:").replace("http:","ws:")
        headers={**(self.owner if role=="host" else self.browser),"origin":rooms.BASE}
        return self.client.websocket_connect(base+"/ws/cast/"+ident+"/"+role,headers=headers)

    def current(self):
        return self.client.get("/api/cast/me",headers=self.owner).json()["current"]

    def test_practice_only_reads_visible_pages_and_never_publishes_to_screen(self):
        url="/api/practice/library/"+self.deck
        self.assertEqual(self.client.get(url,headers=self.guest).status_code,401)
        page=self.client.get(url,headers=self.owner)
        self.assertIn("no-store",page.headers["cache-control"])
        self.assertEqual([(p["n"],p["notes"]) for p in page.json()["pages"]],[(1,"private 0"),(3,"private 2")])
        self.assertNotIn("deck.pptx",page.text)
        self.assertIsNone(self.current())
        self.assertFalse(live.shows)
        show=self.begin(source="public",id=self.pub)
        self.join(show)
        self.assertEqual(self.client.get(url,headers=self.browser).status_code,401)
        self.assertEqual(self.client.get(url,headers=self.owner).status_code,200)
        self.assertEqual(self.current()["id"],show["id"])
        self.assertEqual(self.current()["page"],0)
        with database.db() as conn:
            self.assertFalse(conn.execute("SELECT 1 FROM rooms").fetchone())
            conn.execute("UPDATE decks SET status='queued'")
        self.assertEqual(self.client.get(url,headers=self.owner).status_code,409)

    def test_public_practice_respects_notes_consent_and_revocation(self):
        url="/api/practice/public/"+self.pub
        for headers in (self.guest,self.owner):
            page=self.client.get(url,headers=headers)
            self.assertEqual(page.status_code,200)
            self.assertEqual([p["notes"] for p in page.json()["pages"]],["",""])
            self.assertNotIn("private",page.text)
            self.assertNotIn(self.deck,page.text)
        with database.db() as conn:
            conn.execute("INSERT INTO publication_notes VALUES(?,2,'shared script')",(self.pub,))
        self.assertEqual(self.client.get(url).json()["pages"][1]["notes"],"shared script")
        self.assertEqual(self.client.post(url+"/record",json={},headers=self.owner).status_code,404)
        with database.db() as conn:
            conn.execute("UPDATE publications SET state='removed'")
        self.assertEqual(self.client.get(url,headers=self.guest).status_code,410)
        self.assertEqual(self.client.get(url,headers=self.owner).status_code,410)
        self.assertFalse(live.shows)

    def test_practice_temp_private_pages_keep_and_expire(self):
        raw=b"%PDF-1.6"+b"0"*1024
        ident=self.client.post("/api/cast/temp",headers=self.owner,content=raw,
            params={"size":len(raw),"filename":"practice.pdf"}).json()["id"]
        url="/api/practice/temp/"+ident
        with database.db() as conn:
            conn.execute("UPDATE cast_uploads SET status='ready'")
        self.fixture(self.root/".cast"/ident/"render")
        self.assertEqual(self.client.get(url,headers=self.guest).status_code,401)
        self.assertEqual(self.client.get(url+"/page/1",headers=self.guest).status_code,401)
        self.assertEqual(self.client.get(url,headers=self.owner).json()["pages"][1]["notes"],"private 2")
        self.assertEqual(self.client.get(url+"/page/3",headers=self.owner).content,b"page 2")
        for n in (0,2,4):
            self.assertEqual(self.client.get(url+"/page/"+str(n),headers=self.owner).status_code,404)
        self.assertEqual(self.client.post(url+"/record",headers=self.owner,json={}).status_code,404)
        with database.db() as conn:
            conn.execute("UPDATE cast_uploads SET expires=unixepoch()+12")
        self.assertEqual(self.client.post(url+"/keep",headers=self.guest).status_code,401)
        self.assertTrue(self.client.post(url+"/keep",headers=self.owner).json()["ok"])
        with database.db() as conn:
            self.assertGreater(conn.execute("SELECT expires FROM cast_uploads").fetchone()[0],time.time()+800)
            conn.execute("UPDATE cast_uploads SET expires=0")
        self.assertEqual(self.client.get(url+"/page/1",headers=self.owner).status_code,410)
        self.assertEqual(self.client.post(url+"/keep",headers=self.owner).status_code,410)

    def test_native_owner_screens_and_restricted_profile(self):
        setup=secrets.token_urlsafe(32)
        with database.db() as conn:
            conn.execute("UPDATE users SET username='示例用户',username_key='示例用户' WHERE id=1")
            conn.execute("""INSERT INTO users(id,email,password,verified,profile_completed,quota,created_at,username,username_key)
                VALUES(2,'setup@example.invalid','x',1,0,1024,unixepoch(),'新用户','新用户')""")
            conn.execute("INSERT INTO web_sessions VALUES(?,2,unixepoch()+600)",("setup:"+database.digest(setup),))
        restricted={"cookie":database.SETUP_COOKIE+"="+setup}
        url="/api/native/profile"
        self.assertEqual(self.client.get(url,headers=restricted).json(),dict(
            username="新用户",email="setup@example.invalid",avatar="",setup=True))
        self.assertFalse(self.client.get(url,headers=self.owner).json()["setup"])
        self.assertEqual(self.client.get(url,headers=self.guest).status_code,401)
        for prefix in ("decks","history"):
            url=f"/api/native/{prefix}/{self.deck}"
            self.assertEqual(self.client.get(url,headers=restricted).status_code,401)
            self.assertEqual(self.client.get(url,headers=self.guest).status_code,401)
            res=self.client.get(url,headers=self.owner)
            self.assertIn("no-store",res.headers["cache-control"])
            self.assertEqual(res.json()["title"],"Secret filename")
            if prefix=="decks":
                data=res.json()
                self.assertEqual((data["pages"],data["notes"],data["hidden"]),(2,2,1))
                self.assertEqual(data["publication"]["state"],"approved")
                self.assertEqual(data["versions"][0]["id"],self.deck)

    def test_native_archive_owner_ink_and_pagination(self):
        person=secrets.token_urlsafe(32)
        headers={"cookie":database.COOKIE+"="+person}
        line={"id":"abcdefgh","points":[[.2,.2],[.7,.55]],"width":.005,"color":"#007766"}
        state=json.dumps({**rooms.initial(),"ink":{"1":[line],"2":[line]},"ended":True})
        with database.db() as conn:
            conn.execute("""INSERT INTO users(id,email,password,verified,profile_completed,quota,created_at)
                VALUES(2,'other@example.invalid','x',1,1,1024,unixepoch())""")
            conn.execute("INSERT INTO web_sessions VALUES(?,2,unixepoch()+3600)",(database.digest(person),))
            conn.executemany("""INSERT INTO rooms(id,deck_id,owner_id,created,ended,state)
              VALUES(?,?,1,?,?,?)""",[(f"native_{i:02d}",self.deck,10+i,50+i,state) for i in range(25)])
        def get(url,auth=None):
            return self.client.get("/api/native/"+url,headers=auth or self.owner)
        for kind in ("decks/","history/"):
            self.assertEqual(get(kind+self.deck,headers).status_code,404)
        self.assertEqual(get("archive/native_24",headers).status_code,403)
        self.assertEqual(get("archive/native_24",self.guest).status_code,401)
        first=get("history/"+self.deck).json()
        last=get("history/"+self.deck+"?page=2").json()
        self.assertTrue(first["more"])
        self.assertFalse(last["more"])
        self.assertEqual((len(first["items"]),len(last["items"])),(24,1))
        self.assertEqual(first["items"][0]["id"],"native_24")
        data=get("archive/native_24").json()
        self.assertFalse(data["timed"])
        self.assertEqual([s["lines"] for s in data["pages"]],[[],[line]])
        self.assertNotIn("private 1",str(data))
        self.assertNotIn("remote",str(data))
        self.assertEqual(get("decks/"+self.pub).status_code,404)

    def test_practice_explicit_save_retries_archive_and_real_resume(self):
        url="/api/practice/library/"+self.deck
        with database.db() as conn:
            conn.execute("INSERT INTO rooms(id,deck_id,owner_id,created,state) VALUES('live-show',?,1,unixepoch()-200,?)",
                         (self.deck,json.dumps(rooms.initial())))
        form=dict(key="f"*32,opened=int(time.time())-20,page=1,pages={"1":3510,"0":2400},ink={"0":["fake"]})
        save=lambda **change:self.client.post(url+"/record",headers=self.owner,json={**form,**change})
        result=save()
        self.assertEqual(result.status_code,200,result.text)
        self.assertEqual(result.json(),save(pages={"0":2400,"1":3510}).json())
        self.assertEqual(save(pages={"1":500}).status_code,409)
        with database.db() as conn:
            rows=conn.execute("SELECT state,ended FROM rooms WHERE id GLOB 'practice_*'").fetchall()
            self.assertEqual(len(rows),1)
            state=json.loads(rows[0]["state"])
            self.assertTrue(rows[0]["ended"] and state["ended"])
            self.assertEqual(state["timing"]["pages"],{"0":2400,"2":3510})
            self.assertIsNone(state["timing"]["since"])
            self.assertEqual(state["page"],2)
            self.assertEqual(state["ink"],{})
            self.assertEqual(catalog.recent_room(conn,1)["id"],"live-show")
        archive=result.json()["archive"]
        api="/api/native"+archive.split("?")[0]
        self.assertEqual(self.client.get(api,headers=self.guest).status_code,401)
        history=self.client.get("/api/native/history/"+self.deck,headers=self.owner).json()
        self.assertEqual(len(history["items"]),2)
        self.assertTrue(history["items"][0]["practice"])
        self.assertEqual(self.client.get("/api/native/archive/live-show",headers=self.owner).status_code,409)
        data=self.client.get(api,headers=self.owner).json()
        self.assertTrue(data["timed"] and data["practice"])
        self.assertEqual([(p["n"],p["ms"],p["notes"]) for p in data["pages"]],
                         [(1,2400,"private 0"),(3,3510,"private 2")])
        self.assertNotIn("state",data)
        self.assertIn("回看练习",self.client.get("/history/"+self.deck,headers=self.owner).text)
        summary=self.client.get(archive,headers=self.owner).text
        self.assertIn("练习回看",summary)
        self.assertIn("3 秒",summary)
        self.assertIn("private 2",self.client.get(archive.split("?")[0]+"/notes/3",headers=self.owner).text)
        self.assertEqual(self.client.get(archive,headers=self.guest).status_code,401)

    def test_practice_record_invalid_boundaries_and_other_owner(self):
        url="/api/practice/library/"+self.deck
        data=dict(key="0"*32,opened=int(time.time())-1,page=1,pages={"0":421})
        self.assertEqual(self.client.post(url+"/record",headers=self.guest,json=data).status_code,401)
        for change in (dict(key=""),dict(opened=0),dict(page=2),dict(page=True),
                       *[dict(pages=p) for p in ([],{},{"0":0},{"01":1},{"0":-1},{"1":True},{"2":10},{"1":700000})]):
            self.assertEqual(self.client.post(url+"/record",headers=self.owner,json={**data,**change}).status_code,422)
        self.assertEqual(self.client.post(url+"/record",headers=self.owner,json={"x":"."*17000}).status_code,413)
        with database.db() as conn:
            self.assertFalse(conn.execute("SELECT 1 FROM rooms").fetchone())
            conn.execute("""INSERT INTO users(id,email,password,verified,profile_completed,quota,created_at)
                VALUES(2,'other@example.invalid','x',1,1,1024,unixepoch())""")
            conn.execute("UPDATE decks SET owner_id=2")
        self.assertEqual(self.client.get(url,headers=self.owner).status_code,410)
        self.assertEqual(self.client.post(url+"/record",headers=self.owner,json=data).status_code,410)

    def test_back_revokes_only_unused_invite(self):
        first=self.begin()
        self.assertEqual((first["doc"],first["paired"]),(self.deck,False))
        self.assertTrue(self.control(first,"cancel_wait").json()["cancelled"])
        self.assertIsNone(self.current())
        second=self.begin(source="public",id=self.pub)
        self.assertEqual(self.post("redeem",dict(code=first["code"]),self.browser).status_code,410)
        self.assertTrue(self.control(first,"cancel_wait").json()["cancelled"])
        self.assertEqual(self.current()["doc"],self.pub)
        self.join(second)
        self.assertTrue(self.current()["paired"])
        self.assertEqual(self.control(second,"cancel_wait").status_code,409)
        self.assertEqual(self.control(second,"end",paired=False,save=False).status_code,409)
        self.assertEqual(self.post(second["id"]+"/leave",{},self.browser).status_code,200)
        self.assertFalse(self.current()["screen"])
        self.assertTrue(self.current()["paired"])
        self.assertEqual(self.control(second,"cancel_wait").status_code,409)
        self.assertEqual(self.current()["id"],second["id"])

    def test_switch_checks_selection_owner_and_previous_show_before_commit(self):
        s=self.begin()
        change=dict(id=self.pub,source="public",replace=s["id"],paired=False,save=False)
        self.assertEqual(self.post("start",change,self.guest).status_code,410)
        self.assertEqual(self.post("start",dict(change,save=0)).status_code,422)
        self.assertEqual(self.post("start",dict(change,id="f"*32)).status_code,410)
        self.assertEqual(self.post("start",dict(change,id=self.deck,source="library")).status_code,409)
        self.assertEqual(self.current()["code"],s["code"])
        self.join(s)
        self.assertEqual(self.post("start",change).status_code,409)
        change.update(paired=True,save=True)
        with patch.object(store,"persist",side_effect=casting.HTTPException(503)):
            self.assertEqual(self.post("start",change).status_code,503)
        self.assertEqual(self.current()["id"],s["id"])
        with self.ws(s["id"],"screen") as screen:
            frame=screen.receive_json()
            self.assertNotIn("doc",frame)
            self.assertNotIn("card",frame)
            new=self.post("start",change).json()
            self.assertEqual(screen.receive_json(),{"type":"exit"})
        self.assertEqual(new["doc"],self.pub)
        self.assertNotEqual(new["id"],s["id"])
        self.assertFalse(new["paired"])
        self.assertEqual(self.post("start",change).status_code,410)
        self.assertEqual(self.current()["id"],new["id"])
        self.assertEqual(self.control(new,"end",save=False).status_code,200)
        with database.db() as db:
            self.assertEqual([r["id"] for r in db.execute("SELECT id FROM rooms")],[s["id"]])

    def test_switch_same_title_guest_and_discard(self):
        with database.db() as db:
            db.execute("UPDATE publications SET title='Secret filename'")
        old=self.begin()
        next_card=self.begin(source="public",id=self.pub,save=False,replace=old["id"],paired=False)
        self.assertEqual(next_card["title"],old["title"])
        self.assertNotEqual(next_card["doc"],old["doc"])
        self.assertEqual(self.post("redeem",dict(code=old["code"]),self.browser).status_code,410)
        self.assertEqual(self.post("start",dict(source="library",id=self.deck,save=True,
                                              replace=next_card["id"],paired=False)).status_code,403)
        self.assertEqual(self.current()["doc"],self.pub)
        with database.db() as db:
            self.assertFalse(db.execute("SELECT 1 FROM rooms").fetchone())

    def test_preview_claim_and_reissue(self):
        show=self.begin()
        self.assertEqual(show["count"],2)
        self.assertTrue(show["degraded"])
        self.assertRegex(show["code"],"^[0-9]{8}$")
        old=show["link"].split("#")[1]
        self.assertEqual(self.client.head("/tv").status_code,200)
        self.assertNotIn(old,self.client.get("/tv").text)
        new=self.control(show,"refresh").json()
        self.assertNotEqual(new["code"],show["code"])
        for args in (dict(code=show["code"]),dict(token=old)):
            self.assertEqual(self.post("redeem",args,self.browser).status_code,410)
        self.join(new)
        self.assertEqual(self.post("redeem",dict(token=new["link"].split("#")[1]),self.browser).status_code,410)
        restored=self.client.get("/api/cast/me",headers=self.owner).json()["current"]
        self.assertNotIn("link",restored)
        self.assertTrue(restored["screen"])
        self.assertEqual(self.post(new["id"]+"/leave",{},self.browser).status_code,200)
        self.assertFalse(live.shows[show["id"]].receiver)

    def test_code_and_link_have_one_winner(self):
        show=self.begin()
        def race(v):
            return self.post("redeem",v,{"cookie":live.SCREEN+"="+secrets.token_urlsafe(32)}).status_code
        with ThreadPoolExecutor(2) as p:
            self.assertEqual(sorted(p.map(race,[dict(code=show["code"]),dict(token=show["link"].split("#")[1])])),[200,410])

    def test_expiry_and_throttling(self):
        s=self.begin()
        live.shows[s["id"]].deadline=0
        for i in range(11):
            self.assertEqual(self.post("redeem",dict(code=s["code"]),self.browser).status_code,410 if i<10 else 429)

    def test_private_screen_permissions(self):
        s=self.begin()
        ident=s["id"]
        self.join(s)
        url=f"/api/cast/{ident}/screen/page/"
        self.assertEqual(self.client.get(url+"0",headers=self.browser).content,b"page 0")
        self.assertEqual(self.client.get(url+"1",headers=self.browser).content,b"page 2")
        for path in (url+"2",url+"deck.pptx",url.replace("screen","host")+"0",f"/assets/{ident}/deck.pptx",
                     f"/api/rooms/{ident}",f"/api/decks/{self.deck}/original",f"/archive/{ident}"):
            self.assertGreaterEqual(self.client.get(path,headers=self.browser).status_code,400,path)
        self.assertEqual(self.post(ident+"/control",{"action":"end","save":True},self.browser).status_code,410)
        with self.ws(ident,"screen") as w:
            hello=w.receive_json()
            self.assertEqual(hello["pages"],[{"width":1280,"height":720}]*2)
            for word in ("notes","private","deck","Secret","timing","token","code","pptx"):
                self.assertNotIn(word,json.dumps(hello))
            for action in ("end","timer","black","restore","set"):
                w.send_json(dict(type=action,id=secrets.token_hex(8),seq=0))
                self.assertEqual(w.receive_json()["type"],"error")
        self.control(s,"refresh")
        self.assertEqual(self.client.get(url+"1",headers=self.browser).status_code,410)

    def test_consent_blackout_and_reconnect(self):
        s=self.begin(confirm=True)
        ident=s["id"]
        self.join(s)
        page=f"/api/cast/{ident}/screen/page/0"
        self.assertEqual(self.client.get(page,headers=self.browser).status_code,403)
        with self.ws(ident,"screen") as w:
            self.assertEqual(w.receive_json()["type"],"waiting")
            w.send_json({"type":"sync"})
            self.assertEqual(w.receive_json(),{"type":"waiting","seq":0})
            self.assertEqual(self.control(s,"allow").status_code,200)
            self.assertIn("pages",w.receive_json())
            with self.ws(ident,"host") as phone:
                init=phone.receive_json()
                self.assertEqual([p["notes"] for p in init["pages"]],["private 0","private 2"])
                phone.send_json(dict(type="navigate",seq=0,id="notready",to=1))
                self.assertEqual(phone.receive_json()["type"],"error")
                w.send_json(dict(type="paint",seq=0,page=0))
                self.assertEqual(phone.receive_json()["card"]["painted"],0)
                phone.send_json(dict(type="black",value=True))
                self.assertTrue(phone.receive_json()["card"]["black"])
                self.assertEqual(w.receive_json()["type"],"black")
                w.send_json({"type":"sync"})
                self.assertEqual(w.receive_json(),{"type":"black","seq":1})
                self.assertEqual(self.client.get(page,headers=self.browser).status_code,403)
                w.send_json(dict(type="navigate",to=1,seq=1,id="forbidden"))
                self.assertEqual(w.receive_json()["type"],"error")
                phone.send_json(dict(type="navigate",to=1,seq=1,id="private-page"))
                self.assertEqual(phone.receive_json()["page"],1)
                self.assertEqual(w.receive_json()["type"],"black")
                phone.send_json(dict(type="black",value=False))
                self.assertEqual(w.receive_json()["page"],1)
        with self.ws(ident,"screen") as replacement:
            self.assertEqual(replacement.receive_json()["page"],1)

    def test_hidden_screen_and_out_of_order_status(self):
        s=self.begin()
        self.join(s)
        with self.ws(s["id"],"screen") as screen:
            screen.receive_json()
            with self.ws(s["id"],"host") as phone:
                before=phone.receive_json()["card"]
                screen.send_json(dict(type="paint",seq=0,page=0))
                ready=phone.receive_json()["card"]
                screen.send_json(dict(type="away"))
                hidden=phone.receive_json()["card"]
                self.assertGreater(ready["order"],before["order"])
                self.assertGreater(hidden["order"],ready["order"])
                self.assertTrue(hidden["away"])
                self.assertIsNone(hidden["painted"])
                phone.send_json(dict(type="navigate",seq=0,id="notyetready",to=1))
                self.assertEqual(phone.receive_json()["type"],"error")
                screen.send_json(dict(type="sync"))
                self.assertEqual(screen.receive_json()["page"],0)
                screen.send_json(dict(type="paint",seq=0,page=0))
                fresh=phone.receive_json()["card"]
                self.assertEqual(fresh["painted"],0)
                self.assertFalse(fresh["away"])
                self.assertGreater(fresh["order"],hidden["order"])

    def test_bidirectional_ink_timing_and_save(self):
        s=self.begin()
        ident=s["id"]
        self.join(s)
        with self.ws(ident,"screen") as screen:
            screen.receive_json()
            with self.ws(ident,"host") as phone:
                phone.receive_json()
                screen.send_json(dict(type="paint",seq=0,page=0))
                phone.receive_json()
                phone.send_json(dict(type="timer",action="start"))
                self.assertIsNotNone(phone.receive_json()["timing"]["since"])
                screen.send_json(dict(type="navigate",to=1,seq=0,id="second-slide"))
                for peer in (phone,screen):
                    self.assertEqual(peer.receive_json()["page"],1)
                screen.send_json(dict(type="paint",seq=1,page=1));phone.receive_json()
                line=dict(id="screen-stroke",color="#245134",width=.004,points=[[.2,.4],[.6,.3]])
                screen.send_json(dict(type="ink",seq=1,page=1,stroke=line,id="new-stroke"))
                for peer in (phone,screen):
                    self.assertEqual(peer.receive_json()["lines"],[line])
                phone.send_json(dict(type="erase",ids=[line["id"]],id="erase-line",page=1,seq=1))
                for peer in (phone,screen):
                    self.assertEqual(peer.receive_json()["lines"],[])
                phone.send_json(dict(type="undo",id="undo-line",page=1,seq=1))
                for peer in (phone,screen):
                    self.assertEqual(peer.receive_json()["lines"],[line])
                screen.send_json(dict(type="navigate",seq=0,id="stale-msg",to=0))
                self.assertEqual(screen.receive_json()["page"],1)
        with patch.object(store,"persist",side_effect=casting.HTTPException(503)):
            self.assertEqual(self.control(s,"end",save=True).status_code,503)
        self.assertFalse(live.shows[ident].finishing)
        result=self.control(s,"end",save=True).json()
        self.assertTrue(result["saved"])
        self.assertEqual(self.control(s,"end",save=True).json(),result)
        with database.db() as db:
            rows=db.execute("SELECT * FROM rooms").fetchall()
        self.assertEqual(len(rows),1)
        saved=json.loads(rows[0]["state"])
        self.assertEqual(saved["ink"],{"2":[line]})
        self.assertEqual(saved["page"],2)
        self.assertEqual(set(saved["timing"]["pages"]),{"0","2"})
        self.assertIsNone(saved["timing"]["since"])
        self.assertIn("private 2",self.client.get("/archive/"+ident+"/notes/3",headers=self.owner).text)
        self.assertEqual(self.client.get("/api/cast/"+ident+"/screen/page/0",headers=self.browser).status_code,410)


    def test_guest_shared_notes_withdrawal_no_save(self):
        def start():
            r=self.post("start",dict(id=self.pub,source="public"),self.guest)
            self.assertEqual(r.status_code,200)
            return r.json()["id"]
        ident=start()
        self.assertFalse(any(p["notes"] for p in live.shows[ident].pages))
        self.assertEqual(self.post(ident+"/control",dict(action="end",save=True),self.guest).status_code,403)
        self.assertFalse(self.post(ident+"/control",dict(action="end",save=False),self.guest).json()["saved"])
        with database.db() as c:
            c.execute("INSERT INTO publication_notes VALUES(?,1,'published notes')",(self.pub,))
            self.assertFalse(c.execute("SELECT 1 FROM rooms").fetchone())
        ident=start()
        self.assertEqual(live.shows[ident].pages[0]["notes"],"published notes")
        with database.db() as c:
            c.execute("UPDATE publications SET state='removed'")
        self.assertEqual(self.client.get(f"/api/cast/{ident}/host/page/0",headers=self.guest).status_code,410)
        self.assertEqual(self.post("start",dict(id=self.pub,source="public"),self.guest).status_code,410)

    def test_temp_upload_outside_quota_cancel_cleanup_and_job_claim(self):
        raw=b"%PDF-1.6"+b"0"*1024
        args=dict(params={"size":len(raw),"filename":"导入.pdf"},content=raw)
        self.assertEqual(self.client.post("/api/cast/temp",headers=self.guest,**args).status_code,401)
        self.assertEqual(self.client.post("/api/decks",headers=self.owner,**args).status_code,413)
        temp=lambda:self.client.post("/api/cast/temp",headers=self.owner,**args)
        ident=temp().json()["id"]
        another=temp().json()["id"]
        self.assertEqual(temp().status_code,409)
        self.assertFalse((self.root/"decks"/ident).exists())
        self.assertEqual(len(self.client.get("/api/cast/list",headers=self.owner).json()["items"]),1)
        self.assertEqual(self.client.delete("/api/cast/temp/"+ident,headers=self.guest).status_code,401)
        with database.db() as c:
            self.assertTrue(worker.claim_deck(c,ident,temporary=True))
            self.assertFalse(worker.claim_deck(c,ident,temporary=True))
            c.execute("UPDATE cast_uploads SET status='ready' WHERE id=?",(ident,))
            c.execute("UPDATE cast_uploads SET expires=0 WHERE id=?",(another,))
        self.fixture(self.root/".cast"/ident/"render")
        store.cleanup()
        self.assertFalse((self.root/".cast"/another).exists())
        waiting=self.begin(source="temp",id=ident)
        self.assertTrue(self.control(waiting,"cancel_wait").json()["cancelled"])
        self.assertTrue((self.root/".cast"/ident).exists())
        show=self.begin(source="temp",id=ident)
        self.assertEqual(self.control(show,"end",save=True).status_code,403)
        self.assertEqual(self.client.delete("/api/cast/temp/"+ident,headers=self.owner).status_code,409)
        self.assertEqual(self.control(show,"end",save=False).status_code,200)
        self.assertFalse((self.root/".cast"/ident).exists())
        with database.db() as c:
            self.assertFalse(c.execute("SELECT 1 FROM rooms").fetchone())
            self.assertFalse(c.execute("SELECT 1 FROM cast_uploads").fetchone())
        active=temp().json()["id"]
        with catalog.deck_lock(active):
            self.assertEqual(self.client.delete("/api/cast/temp/"+active,headers=self.owner).status_code,200)
            self.assertEqual(self.client.get("/api/cast/progress/"+active,headers=self.owner).status_code,410)
        store.cleanup()
        self.assertFalse((self.root/".cast"/active).exists())

    def test_trust_requires_a_connected_screen_explicit_host_and_expiry(self):
        show=self.begin()
        self.join(show)
        self.assertEqual(self.control(show,"trust",label="home").status_code,403)
        self.assertFalse(store.known(database.digest(self.screen)))
        with self.ws(show["id"],"screen") as screen:
            screen.receive_json()
            screen.send_json(dict(type="paint",page=0,seq=0))
            screen.send_json(dict(type="ping",id="synctest"))
            self.assertEqual(screen.receive_json()["type"],"pong")
            self.assertEqual(self.control(show,"trust",label="电脑").status_code,200)
            self.assertEqual(screen.receive_json()["type"],"trusted")
            self.assertIn("Max-Age=2592000",self.client.get("/api/cast/receiver",headers=self.browser).headers["set-cookie"])
            devices=self.client.get("/api/cast/devices",headers=self.owner).json()
            self.assertEqual(len(devices),1)
            self.assertEqual(devices[0]["status"],"busy")
            self.assertNotIn("browser",devices[0])
            key=devices[0]["id"]
            self.assertEqual(self.post("devices",dict(action="rename",id=key,label="家里")).status_code,200)
        self.control(show,"end",save=False)
        other=self.begin()
        self.assertEqual(self.control(other,"target",device=key).status_code,409)
        base=rooms.BASE.replace("https:","wss:").replace("http:","ws:")
        with self.client.websocket_connect(base+"/ws/cast-idle",headers={**self.browser,"origin":rooms.BASE}) as idle:
            idle.send_text("ping")
            self.assertEqual(idle.receive_json()["type"],"pong")
            self.assertEqual(self.control(other,"target",device=key).status_code,200)
            self.assertEqual(idle.receive_json(),{"type":"start","id":other["id"]})
            self.assertEqual(self.post("redeem",dict(code=other["code"]),self.browser).status_code,410)
        with database.db() as c:
            c.execute("UPDATE cast_devices SET last_used=0")
        self.assertFalse(store.known(database.digest(self.screen)))
        self.assertFalse(self.client.get("/api/cast/devices",headers=self.owner).json())
        self.assertEqual(self.post("devices",dict(action="remove",id=key)).status_code,200)

    def test_session_revocation_and_discard_do_not_modify_decks(self):
        show=self.begin()
        self.assertEqual(self.post("start",dict(id=self.deck,source="library")).status_code,409)
        self.assertEqual(self.control(show,"end",save=False).status_code,200)
        self.assertTrue((database.DECKS/self.deck/"render"/"manifest.json").is_file())
        show=self.begin()
        self.join(show)
        with database.db() as c:
            c.execute("DELETE FROM web_sessions")
            self.assertFalse(c.execute("SELECT 1 FROM rooms").fetchone())
        self.assertEqual(self.client.get("/api/cast/"+show["id"]+"/screen/page/0",headers=self.browser).status_code,401)
        self.assertEqual(self.control(show,"end",save=True).status_code,401)

    def test_cross_origin_ws_blocked_and_redemption_requires_screen(self):
        show=self.begin()
        self.assertEqual(self.post("redeem",dict(code=show["code"]),self.guest).status_code,410)
        self.join(show)
        base=rooms.BASE.replace("https:","wss:").replace("http:","ws:")
        with self.assertRaises(WebSocketDisconnect),self.client.websocket_connect(
                base+"/ws/cast/"+show["id"]+"/screen",
                headers={**self.browser,"origin":"https://other.invalid"}):
            pass
