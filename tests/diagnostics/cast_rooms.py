"""Ten independent phone/screen pairs in a disposable loopback fixture.

Requires httpx and websockets 15+. No production URL, credentials, content
logging or database setup. Expects a public test deck with at least 2 pages.
Times include the synthetic paint ACK but not a browser decode or a real WAN.
"""
import asyncio
import json
import math
import secrets
from contextlib import AsyncExitStack
from time import perf_counter

import httpx
from websockets.asyncio.client import connect

BASE = "http://127.0.0.1:8082"
ROOMS = 10
TURNS = 8


def elapsed(start):
    return 1000 * (perf_counter()-start)


async def expect(ws, kind, **fields):
    async with asyncio.timeout(10):
        while True:
            data = json.loads(await ws.recv())
            assert data["type"] not in ("exit", "error"), data["type"]
            if data["type"] == kind and all(data.get(k)==v for k,v in fields.items()):
                return data


async def post(client, path, **fields):
    result = await client.post(path, json=fields)
    assert result.status_code==200, (path.split("/")[-1],result.status_code)
    return result.json()


async def pair(i, deck, barrier, results):
    async with AsyncExitStack() as scope:
        async def user(path):
            c = await scope.enter_async_context(httpx.AsyncClient(base_url=BASE,
                trust_env=False,headers={"Origin":BASE},timeout=12))
            assert (await c.get(path)).status_code==200
            return c
        host, screen = await asyncio.gather(user("/mobile"),user("/tv"))
        card = await post(host,"/api/cast/start",source="public",id=deck["id"])
        sid = card["id"]
        api = "/api/cast/"+sid
        async def socket(role,client):
            cookie = "; ".join(f"{k}={v}" for k,v in client.cookies.items())
            return await scope.enter_async_context(connect(BASE.replace("http","ws")+
                "/ws/cast/"+sid+"/"+role, origin=BASE, additional_headers={"Cookie":cookie},
                proxy=None,ping_interval=None,compression=None,max_size=8388608))
        async def ack(page,seq):
            await b.send(json.dumps(dict(type="paint",page=page,seq=seq)))
            while True:
                update = (await expect(a,"status"))["card"]
                assert update["id"]==sid
                if update["painted"]==page:
                    return
        async def get_page(page):
            r = await screen.get(api+"/screen/page/"+str(page))
            assert r.status_code==200 and r.headers["content-type"].startswith("image/")
            assert len(r.content)>30
        try:
            a = await socket("host",host)
            assert (await expect(a,"frame"))["card"]["id"]==sid
            invite = {"code":card["code"]} if i%2 else {"token":card["link"].split("#")[1]}
            await barrier.wait()
            start = perf_counter()
            assert (await post(screen,"/api/cast/redeem",**invite))["id"]==sid
            b = await socket("screen",screen)
            initial = await expect(b,"frame",page=0)
            assert "card" not in initial and all(set(p)=={"width","height"} for p in initial["pages"])
            seq = initial["seq"]
            results["join_to_state"].append(elapsed(start))
            await get_page(0)
            await ack(0,seq)
            results["join_to_image_ack"].append(elapsed(start))
            for n in range(TURNS):
                target = (n+1) % len(initial["pages"])
                op = secrets.token_hex(10)
                await barrier.wait()
                start = perf_counter()
                await a.send(json.dumps(dict(type="navigate",seq=seq,to=target,id=op)))
                msg = await expect(b,"frame",page=target,ack=op)
                assert msg["seq"]==seq+1
                seq = msg["seq"]
                results["command_to_screen"].append(elapsed(start))
                if n%2:
                    await get_page(target)
                await ack(target,seq)
                results["with_image_ack" if n%2 else "cached_ack"].append(elapsed(start))
        finally:
            await post(host,api+"/control",action="end",save=False)


async def main():
    async with httpx.AsyncClient(base_url=BASE,trust_env=False) as client:
        rows = (await client.get("/api/cast/list?source=public")).json()["items"]
    deck = next(r for r in rows if r["pages"]>=2)
    results = {k:[] for k in ("join_to_state","join_to_image_ack","command_to_screen","cached_ack","with_image_ack")}
    barrier = asyncio.Barrier(ROOMS)
    async with asyncio.timeout(90), asyncio.TaskGroup() as group:
        for i in range(ROOMS):
            group.create_task(pair(i,deck,barrier,results))
    for k,values in results.items():
        v = sorted(values)
        print(f"{k} n={len(v)}  p50={v[math.ceil(.5*len(v))-1]:.1f}  "
              f"p95={v[math.ceil(.95*len(v))-1]:.1f}  max={max(v):.1f} ms")


if __name__ == "__main__":
    asyncio.run(main())
