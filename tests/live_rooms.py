"""Verify an isolated HTTPS or loopback service via 10 rooms, 20 WebSocket clients and a temporary private PDF.
Use an isolated test installation. Set BASE_URL and ADMIN_PASSWORD_FILE explicitly.
Test dependencies: httpx, websockets >= 15, pypdfium2 and reportlab.
Set FIXTURE_PPTX to additionally check a local PowerPoint file through the converter.
Set EXPECTED_PPTX_NOTE to require that a particular original note is present after archiving.
ROOM_COUNT and CONCURRENT_CONVERSION override the default ten-room concurrency scenario.
Set TIME_ON_PAIR=0 to compare with a projection that has not started its timer.
Set FIRST_SYNC_SAME=1 to replay the original first command on the current page.
"""
import asyncio
from contextlib import AsyncExitStack, closing
import html
import json
import math
import os
import re
from pathlib import Path
import secrets
from statistics import median
import time

from io import BytesIO
from reportlab.pdfgen.canvas import Canvas
import pypdfium2 as pdfium
from pypdfium2 import raw as pdf_raw
import httpx
from websockets.asyncio.client import connect

BASE=os.environ.get("BASE_URL","").rstrip("/")
if not re.fullmatch(r"(?:https://[a-zA-Z0-9.-]+|http://(?:127\.0\.0\.1|localhost))(?::[1-9][0-9]{0,4})?",BASE):
    raise SystemExit("Set BASE_URL to an isolated HTTPS or local loopback test installation")
ADDRESS=BASE.replace("https://","wss://").replace("http://","ws://")


async def receive(ws, kind, op=None):
    async with asyncio.timeout(30):
        while True:
            msg=json.loads(await ws.recv())
            if msg["type"]=="error":
                raise AssertionError(msg)
            if msg["type"]==kind and (op is None or msg.get("ack",msg.get("id"))==op):
                return msg


async def send(ws,kind,**fields):
    op=secrets.token_hex(12)
    await ws.send(json.dumps({"type":kind,"id":op,**fields}))
    return op


def connection(room,role,token,compact=False):
    url=f"{ADDRESS}/ws/{room}?role={role}"
    if compact:
        url+="&sync=compact"
    return connect(url,origin=BASE,additional_headers={"Cookie":token},proxy=None,open_timeout=25,
                   close_timeout=2,ping_interval=20,ping_timeout=60,max_queue=128)


async def main():
    created=[]
    room_count=int(os.getenv("ROOM_COUNT","10"))
    assert 1<=room_count<=10
    async with httpx.AsyncClient(base_url=BASE,trust_env=False,timeout=180,headers={"Origin":BASE}) as owner:
        res=await owner.post("/api/auth/admin-login",json={"identifier":os.getenv("ADMIN_EMAIL") or os.getenv("ADMIN_USERNAME","admin"),
                "password":Path(os.environ["ADMIN_PASSWORD_FILE"]).read_text().strip()})
        res.raise_for_status()
        owner_cookie="ppt_session="+owner.cookies["ppt_session"]
        buffer=BytesIO()
        doc=Canvas(buffer,pagesize=(640,360))
        for title in ("First page","Second page"):
            doc.setFont("Helvetica",24)
            doc.drawString(60,260,title)
            doc.showPage()
        doc.save()
        pdf=buffer.getvalue()

        async def upload(filename, content=pdf):
            res=await owner.post("/api/decks",params={"filename":filename,"size":len(content)},content=content)
            res.raise_for_status()
            created.append(res.json()["id"])
            return created[-1]

        async def open_room(deck):
            busy_attempts=0
            for _ in range(150):
                res=await owner.post("/api/rooms",json={"deck_id":deck})
                if res.status_code==200:
                    return res.json()["room_id"]
                wait=res.headers.get("retry-after","")
                retryable=res.status_code==503 and res.headers.get("x-ppt-retry-safe")=="1"
                if retryable and wait.isdigit() and int(wait)<=5 and busy_attempts<2:
                    busy_attempts+=1
                    print(f"Room creation reported busy before commit, retry {busy_attempts} after {wait}s",flush=True)
                    await asyncio.sleep(int(wait))
                    continue
                if res.status_code!=409:
                    res.raise_for_status()
                progress=await owner.get(f"/api/decks/{deck}/status")
                progress.raise_for_status()
                assert progress.json()["status"]!="failed","Conversion failed"
                await asyncio.sleep(1)
            raise AssertionError("Conversion did not complete")

        async def pair(stack,n,deck_id,room=None):
            if room is None:
                room=await open_room(deck_id)
            display=await stack.enter_async_context(connection(room,"display",owner_cookie,compact=bool(n%2)))
            assert "ink" in (await receive(display,"state"))["state"]
            res=await owner.post(f"/api/rooms/{room}/invite",json={})
            res.raise_for_status()
            invite=res.json()["url"].split("/")[-1]
            guest=await stack.enter_async_context(httpx.AsyncClient(base_url=BASE,trust_env=False,timeout=30,headers={"Origin":BASE}))
            (await guest.post(f"/api/join/{invite}/begin")).raise_for_status()
            pin=(await receive(display,"pair"))["code"]
            assert (await guest.post(f"/api/join/{invite}/verify",json={"code":"bad"})).status_code==403
            res=await guest.post(f"/api/join/{invite}/verify",json={"code":pin})
            res.raise_for_status()
            token="ppt_remote_"+room+"="+guest.cookies["ppt_remote_"+room]
            remote=await stack.enter_async_context(connection(room,"remote",token,compact=True))
            assert "ink" in (await receive(remote,"state"))["state"]
            if os.environ.get("TIME_ON_PAIR","1")!="0":
                await send(display,"timer",action="start")
            print("Paired",n,flush=True)
            return room,display,remote,guest

        try:
            deck=await upload("Private deployment check.pdf")
            first=await open_room(deck)
            async with AsyncExitStack() as stack:
                groups=await asyncio.gather(*(pair(stack,i,deck,first if i==0 else None) for i in range(room_count)))
                if os.getenv("CONCURRENT_CONVERSION","1")!="0":
                    await upload("Private concurrent conversion.pdf")
                print("Sending first remote commands at",time.strftime("%Y-%m-%dT%H:%M:%SZ",time.gmtime()),flush=True)
                async def exercise(n,group):
                    room,display,remote,guest=group
                    elapsed=[]
                    first_page=0 if os.getenv("FIRST_SYNC_SAME")=="1" else 1
                    for i in range(8):
                        target=(i+first_page)%2
                        start=time.monotonic()
                        op=await send(remote,"set",patch={"page":target,"step":0})
                        event,_=await asyncio.gather(receive(display,"state",op),receive(remote,"ack",op))
                        assert event["state"]["page"]==target
                        if n%2:
                            assert event["ink_scope"]=="unchanged" and "ink" not in event["state"]
                        else:
                            assert "ink" in event["state"]
                        elapsed.append((time.monotonic()-start)*1000)
                    return elapsed
                samples=await asyncio.gather(*(exercise(n,g) for n,g in enumerate(groups)))
                times=sorted(v for batch in samples for v in batch)
                print(f"{room_count} rooms, {room_count*2} WebSocket clients, {len(times)} navigation commands. Median {median(times):.0f} ms, p95 {times[math.ceil(len(times)*.95)-1]:.0f} ms",flush=True)
                first_changes=sorted(batch[0] for batch in samples)
                following=sorted(t for batch in samples for t in batch[1:])
                print(f"First command median {median(first_changes):.0f} ms, max {max(first_changes):.0f} ms. Following {len(following)} median {median(following):.0f} ms, p95 {following[math.ceil(len(following)*.95)-1]:.0f} ms",flush=True)
                print("First command samples (ms):",*[round(t) for t in first_changes],flush=True)
                room,display,remote,guest=groups[0]
                async def control(kind, **fields):
                    op=await send(remote,kind,**fields)
                    result,_=await asyncio.gather(receive(display,"state",op),receive(remote,"ack",op))
                    return result["state"]
                await control("set",patch={"page":0})
                await control("timer",action="start")
                await asyncio.sleep(.15)
                await control("set",patch={"page":1})
                await asyncio.sleep(.15)
                paused=await control("timer",action="pause")
                assert paused["timing"]["since"] is None
                assert all(paused["timing"]["pages"][str(p)]>=100 for p in (0,1))
                await control("set",patch={"page":0})
                await control("timer",action="resume")
                op=await send(remote,"ink",page=0,stroke={"id":secrets.token_hex(12),"points":[[.2,.3],[.4,.6]],"width":.004,"color":"#ff4222"})
                assert (await receive(display,"state",op))["state"]["ink"]["0"]
                await remote.send(json.dumps({"type":"laser","page":0,"x":.3,"y":.5}))
                assert (await receive(display,"laser"))["x"]==.3
                op=await send(display,"end")
                await receive(display,"ack",op)
                archived=(await owner.get(f"/api/rooms/{room}")).json()["state"]
                assert archived["ended"] and archived["timing"]["since"] is None
                assert archived["timing"]["pages"]["1"]==paused["timing"]["pages"]["1"]
                report=await owner.get(f"/archive/{room}",params={"view":"timing"})
                report.raise_for_status()
                assert f"/archive/{room}/notes/2" in report.text
                assert (await owner.get(f"/archive/{room}/notes/2")).status_code==200
                assert (await guest.get(f"/archive/{room}/notes/2")).status_code in (401,403)
                res=await owner.get(f"/api/rooms/{room}/export.pdf")
                res.raise_for_status()
                with pdfium.PdfDocument(res.content) as document:
                    assert len(document)==2
                    with closing(document[0]) as first:
                        assert any(first.get_objects(filter=[pdf_raw.FPDF_PAGEOBJ_PATH]))
                assert (await guest.get(f"/api/rooms/{room}")).status_code==403
                print("Ink, laser, permission revocation, queued PDF, per-slide rehearsal and owner-only notes verified",flush=True)
            if "FIXTURE_PPTX" in os.environ:
                pptx=await upload("Private PowerPoint check.pptx",Path(os.environ["FIXTURE_PPTX"]).read_bytes())
                room=await open_room(pptx)
                result=await owner.get(f"/api/rooms/{room}")
                result.raise_for_status()
                data=result.json()
                slide=next(s for s in data["manifest"]["slides"] if not s.get("hidden"))
                for path,signature in ((slide["image"],b"\x89PNG"),(slide["thumb"],b"RIFF")):
                    result=await owner.get(data["asset_base"]+path)
                    result.raise_for_status()
                    assert result.content.startswith(signature)
                cover=await owner.get(f"/api/decks/{pptx}/cover")
                assert cover.status_code==200 and cover.headers["content-type"]=="image/webp"
                async with connection(room,"display",owner_cookie,compact=True) as display:
                    await receive(display,"state")
                    begin=await send(display,"timer",action="start")
                    await receive(display,"state",begin)
                    end=await send(display,"end")
                    await receive(display,"ack",end)
                expected_note=os.environ.get("EXPECTED_PPTX_NOTE","")
                checked_note=False
                for number,item in enumerate(data["manifest"]["slides"],1):
                    if not item.get("hidden") and item.get("notes"):
                        if expected_note and expected_note not in item["notes"]:
                            continue
                        notes=await owner.get(f"/archive/{room}/notes/{number}")
                        notes.raise_for_status()
                        assert html.escape(item["notes"].strip().splitlines()[0],quote=False) in notes.text
                        if expected_note:
                            assert html.escape(expected_note,quote=False) in notes.text
                        checked_note=True
                        print("Original PowerPoint speaker note verified in ended room",flush=True)
                        break
                assert not expected_note or checked_note,"Required PowerPoint note missing from archive"
                print(f'PowerPoint conversion, authorized original + WebP thumbnail and library cover verified ({len(data["manifest"]["slides"])} pages)',flush=True)
        finally:
            for deck in created:
                for _ in range(60):
                    result=await owner.delete("/api/decks/"+deck)
                    if result.status_code!=409: break
                    await asyncio.sleep(1)
                result.raise_for_status()


if __name__=="__main__":
    asyncio.run(main())
