"""Exercise the portable launcher's local/phone boundary and the real room protocol."""
import hashlib
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import AsyncMock, patch
from urllib.parse import urlsplit

from starlette.testclient import TestClient

import database
import rooms
from offline_host.network import LocalNetwork
from offline_host.server import create_service


class PortableHost(unittest.TestCase):
    computer = "http://127.0.0.1:19018"
    phone = "http://192.168.37.11:19018"

    def setUp(self):
        self.base = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.package = self.base/"package"
        render = self.package/"render"
        render.mkdir(parents=True)
        (self.package/"static").mkdir()
        (self.package/"static"/"show.html").write_text("Presenter test", encoding="utf-8")
        manifest = {"slides":[{"image":"page1.png","thumb":"small.webp","notes":"私人讲稿"},
                              {"image":"page2.png"}], "dynamic":"talk.pptx"}
        raw = json.dumps(manifest).encode()
        (render/"manifest.json").write_bytes(raw)
        (render/"page1.png").write_bytes(b"page")
        (render/"small.webp").write_bytes(b"thumb")
        (render/"talk.pptx").write_bytes(b"source")
        (render/"extra.secret").write_bytes(b"private")
        (self.package/"deck.json").write_text(json.dumps({"format":"mujian-deck","version":1,
              "deck_id":"original-deck","title":"便携课件","manifest_sha256":hashlib.sha256(raw).hexdigest()}))
        self.enterContext(patch.dict(os.environ,{"ADMIN_EMAIL":""}))
        self.enterContext(patch.object(rooms,"BASE","http://127.0.0.1"))
        self.enterContext(patch.object(LocalNetwork,"list_addresses",new=AsyncMock(return_value=["192.168.37.11"])))
        self.client, self.url = self.launch("private-data")
        self.room = self.unlock(self.client,self.url)
        self.config = "/api/rooms/"+self.room

    def launch(self, folder):
        scratch = self.base/folder
        self.enterContext(patch.multiple(database,DATA=scratch,DECKS=scratch/"decks",PUBLIC=scratch/"public"))
        self.enterContext(patch.object(rooms,"DATA",scratch))
        app,url = create_service(self.package,19018,scratch)
        return self.enterContext(TestClient(app,base_url=self.computer,client=("127.0.0.1",55770))), url

    def unlock(self,client,url):
        path = urlsplit(url).path
        self.assertEqual(client.get(self.phone+path).status_code,403)
        opened = client.get(path,follow_redirects=False)
        self.assertEqual(opened.status_code,303)
        self.assertEqual(client.get(path).status_code,403)
        return opened.headers["location"].split("/")[-1]

    def post(self, path, *, lan=False, data=None):
        origin = self.phone if lan else self.computer
        return self.client.post(origin+path,headers={"origin":origin},json=data or {})

    def test_host_and_session_boundaries(self):
        self.assertTrue(self.client.get(self.config).json()["portable"])
        self.assertEqual(self.client.get(self.phone+self.config).status_code,403)
        self.assertEqual(self.client.get(self.phone+"/api/portable/network").status_code,403)
        self.assertEqual(self.client.get(self.config, headers={"host":"other.site:19018"}).status_code,403)
        self.assertEqual(self.client.post("/api/portable/network",json={},headers={"origin":"http://other.site"}).status_code,403)
        token = next(cookie.value for cookie in self.client.cookies.jar if cookie.name.startswith("mujian_owner_"))
        for fake in ("mujian_owner_other="+token,"ppt_session="+token):
            self.assertEqual(self.client.get(self.config, headers={"cookie":fake}).status_code,403)
        owner_cookie = next(iter(self.client.cookies.jar))
        self.assertEqual(self.client.get(self.phone+self.config,headers={"cookie":owner_cookie.name+"="+token}).status_code,403)
        network = self.client.get("/api/portable/network").json()
        self.assertEqual((network["address"],network["port"]),("192.168.37.11",19018))
        self.assertEqual(self.post("/api/portable/network",data={"address":"other.site"}).status_code,409)
        self.assertEqual(self.client.get("/static/../deck.json").status_code,404)
        self.assertEqual(self.client.get("/assets/"+self.room+"/extra.secret").status_code,404)
        self.assertEqual(self.client.get("/assets/"+self.room+"/talk.pptx").content,b"source")
        self.assertEqual(self.client.get("/assets/"+self.room+"/small.webp").content,b"thumb")
        self.assertEqual(self.client.get(self.phone+"/assets/"+self.room+"/page1.png").status_code,403)

    def test_isolated_owner_cookie_per_launch(self):
        first = next(iter(self.client.cookies.jar))
        another,url = self.launch("second-data")
        self.unlock(another,url)
        second = next(iter(another.cookies.jar))
        self.assertNotEqual(first.name,second.name)
        self.assertEqual(first.domain,second.domain)
        self.assertEqual(first.path,second.path)

    @staticmethod
    def event(ws,event_type):
        while True:
            msg = ws.receive_json()
            if msg["type"] == event_type:
                return msg
            if msg["type"] == "error":
                raise AssertionError(msg)

    def test_pair_write_discard_and_new_session(self):
        invite = self.post(self.config+"/invite").json()
        key = urlsplit(invite["url"]).path.split("/")[-1]
        self.assertEqual(self.client.get(self.phone+"/",follow_redirects=False).headers["location"],"/join/"+key)
        with self.client.websocket_connect("ws://127.0.0.1:19018/ws/"+self.room+"?role=display",headers={"origin":self.computer}) as display:
            self.event(display,"state")
            self.assertEqual(self.post("/api/join/"+key+"/begin",lan=True).status_code,200)
            pin = self.event(display,"pair")["code"]
            self.assertEqual(self.post("/api/join/"+key+"/verify",lan=True,data={"code":pin}).status_code,200)
            self.assertEqual(self.client.get(self.phone+self.config).json()["role"],"remote")
            self.assertEqual(self.client.get(self.phone+"/assets/"+self.room+"/page1.png").content,b"page")
            display.send_json({"type":"set","id":"slide-op-0001","patch":{"page":1}})
            self.event(display,"ack")
            # A read-only or full destination cannot yield a false saved receipt.
            with patch("offline_host.server.os.replace",side_effect=PermissionError()):
                display.send_json({"type":"end","id":"end-op-0001","save":True})
                self.assertIn("未保存",self.event(display,"error")["message"])
            self.assertFalse(self.client.get(self.config).json()["state"]["ended"])
            display.send_json({"type":"end","id":"end-op-0001","save":True})
            self.assertTrue(self.event(display,"state")["state"]["ended"])
        result = self.client.get("/api/portable/record")
        self.assertEqual(result.json()["session_id"],self.room)
        self.assertEqual(result.json()["state"]["page"],1)
        self.assertEqual(json.loads(next(self.package.glob("*.mujian-record.json")).read_bytes()),result.json())
        self.assertEqual(self.client.get(self.phone+self.config).status_code,403)
        second = self.post("/api/portable/rooms").json()["room_id"]
        self.assertNotEqual(self.room,second)
        self.assertEqual(self.client.get(self.config).status_code,404)
        self.assertEqual(self.post("/api/portable/rooms").status_code,409)
        with self.client.websocket_connect("ws://127.0.0.1:19018/ws/"+second+"?role=display",headers={"origin":self.computer}) as display:
            self.event(display,"state")
            display.send_json({"type":"end","id":"discard-op-001","save":False})
            self.assertTrue(self.event(display,"state")["state"]["discarded"])
        self.assertEqual(self.client.get("/api/portable/record").status_code,404)
        self.assertEqual(len(list(self.package.glob("*.mujian-record.json"))),1)
