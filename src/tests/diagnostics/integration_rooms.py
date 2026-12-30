"""Opt-in parallel room smoke test for a disposable integration app. Python 3.11+."""
import argparse
import asyncio
from collections import defaultdict
from contextlib import AsyncExitStack, closing
import json
import math
from pathlib import Path
import secrets
import ssl
import struct
import sys
import tempfile
from time import monotonic
from urllib.parse import urlsplit
import zlib

import httpx
from websockets.asyncio.client import connect
from mujian_client import Mujian


def slides(directory):
    def chunk(kind, data):
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))

    for i, color in enumerate((b"\x20\x66\x5a", b"\x45\x33\xfa", b"\xe3\x40\x59"), 1):
        path = Path(directory) / f"{i}.png"
        path.write_bytes(b"\x89PNG\r\n\x1a\n"
                         + chunk(b"IHDR", struct.pack(">IIBBBBB", 160, 90, 8, 2, 0, 0, 0))
                         + chunk(b"IDAT", zlib.compress((b"\0" + color * 160) * 90))
                         + chunk(b"IEND", b""))
        yield dict(path=path, notes=f"synthetic-notes-{i}")


async def receive(ws, kind, operation=None):
    async with asyncio.timeout(20):
        while True:
            message = json.loads(await ws.recv())
            if message["type"] == "error":
                raise ValueError("unexpected server error")
            if message["type"] == kind and (operation is None or
                    message.get("ack", message.get("id")) == operation):
                return message


async def measure(sdk, doc, prefix, args):
    origin = sdk.base
    tls = ssl.create_default_context() if origin.startswith("https:") else None
    barrier = asyncio.Barrier(args.rooms)
    stats = defaultdict(list)

    async def start():
        await asyncio.wait_for(barrier.wait(), timeout=45)
        return monotonic()

    def mark(name, at):
        stats[name].append(round((monotonic() - at) * 1000, 2))

    async def run(n):
        async with AsyncExitStack() as stack:
            async def client():
                return await stack.enter_async_context(httpx.AsyncClient(
                    base_url=origin, headers={"Origin": origin}, trust_env=False,
                    verify=tls if tls is not None else True, timeout=30))

            async def open_socket(browser, path, role):
                cookie = "; ".join(f"{k}={v}" for k, v in browser.cookies.items())
                uri = "ws" + origin[4:] + "/ws/" + path + "?role=" + role + "&sync=compact&bootstrap=1&rtt=1"
                return await stack.enter_async_context(connect(
                    uri, ssl=tls, origin=origin, additional_headers={"Cookie": cookie},
                    proxy=None, open_timeout=25, close_timeout=2))

            display, phone = await client(), await client()
            at = await start()
            response = await asyncio.to_thread(sdk.launch, doc, prefix + str(n), save=False)
            mark("launch", at)
            at = await start()
            ticket = urlsplit(response["url"]).fragment
            result = (await display.post("/connect/redeem", json={"ticket": ticket})).raise_for_status().json()
            room = result["path"].rsplit("/", 1)[1]
            screen = await open_socket(display, room, "display")
            await receive(screen, "state")
            mark("screen", at)
            at = await start()
            invite = (await display.post("/api/rooms/" + room + "/invite", json={})).raise_for_status()
            join = "/api/join/" + invite.json()["url"].rsplit("/", 1)[1]
            mark("invite", at)
            at = await start()
            warm = (await phone.post(join + "/begin?warm=1")).raise_for_status().json()["warm"]
            code = (await receive(screen, "pair"))["code"]
            mark("show_pin", at)
            remote = await open_socket(phone, "join/wait", "remote")
            at = await start()
            (await phone.post(join + "/verify", json={"code": code, "warm": warm})).raise_for_status()
            state = await receive(remote, "state")
            if "synthetic-notes-1" not in json.dumps(state["config"]):
                raise ValueError("missing speaker notes")
            mark("verify_to_ready", at)
            for step in range(args.turns):
                operation = secrets.token_urlsafe(14)
                page = (step + 1) % 3
                wire = json.dumps({"type": "set", "id": operation, "base_rev": step,
                                   "patch": {"page": page, "step": 0}})
                at = await start()
                await remote.send(wire)
                frame = (await receive(screen, "state", operation))["state"]
                mark("first" if step == 0 else "later", at)
                if (frame["page"], frame["rev"]) != (page, step + 1):
                    raise ValueError("incorrect page or revision")
                await receive(remote, "ack", operation)
                mark("ack_and_display", at)
            await start()
            operation = secrets.token_urlsafe(14)
            await screen.send(json.dumps({"type": "end", "id": operation, "save": False}))
            await receive(screen, "ack", operation)

    for _ in range(args.rounds):
        async with asyncio.TaskGroup() as group:
            for n in range(args.rooms):
                group.create_task(run(n))
    report = {}
    for name, times in stats.items():
        times.sort()
        report[name] = dict(n=len(times), p50=times[math.ceil(len(times)*.5)-1],
                            p95=times[math.ceil(len(times)*.95)-1], maximum=times[-1],
                            over500=sum(v > 500 for v in times))
    return report


def main():
    p = argparse.ArgumentParser(description="Synthetic integration rooms with disposable documents")
    p.add_argument("--rooms", type=int, default=1)
    p.add_argument("--turns", type=int, default=8)
    p.add_argument("--rounds", type=int, default=1)
    args = p.parse_args()
    if not (1 <= args.rooms <= 10 and 1 <= args.turns <= 30 and 1 <= args.rounds <= 5):
        p.error("Use 1–10 rooms, 1–30 turns and 1–5 rounds.")
    prefix = "diagnostic-" + secrets.token_hex(12)
    with closing(Mujian.from_env()) as sdk, tempfile.TemporaryDirectory() as tmp:
        usage = sdk.usage()
        if not usage["notes"] or args.rooms > usage["max_rooms"] - usage["active"]:
            p.error("Enable notes and provide enough free rooms in the test app.")
        try:
            doc = sdk.prepare(external_id=prefix, version="1", owner=prefix,
                              title="Synthetic demonstration", slides=list(slides(tmp)))
            report = asyncio.run(measure(sdk, doc["id"], prefix, args))
        finally:
            sdk.revoke(external_id=prefix)
        print(json.dumps(report, indent=2))


if __name__ == "__main__":
    try:
        main()
    except Exception as e:
        # Full HTTP and websocket exception strings may include invitation URLs.
        while isinstance(e, BaseExceptionGroup):
            e = e.exceptions[0]
        status = e.response.status_code if isinstance(e, httpx.HTTPStatusError) else getattr(e, "status", None)
        print("Test failed", type(e).__name__, status or "", file=sys.stderr)
        sys.exit(1)
