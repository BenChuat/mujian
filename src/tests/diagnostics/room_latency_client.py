"""Time two authenticated browser roles exercising the real pairing routes on the local fixture.

Use tests/diagnostics/room_latency_probe.py as the only ASGI wrapper, with DATA_DIR set to a new empty
directory and PPT_TIMING_OUTPUT set to a private shared directory. Both processes must be
on the same Linux host (monotonic clock). This client accepts only loopback destinations.
Run each transport with a different --sequence, then signal the isolated ASGI PID with
SIGUSR1; 'report' merges client and server timestamps. Requires httpx and websockets >= 15.
"""
import argparse
import asyncio
from collections import defaultdict
from contextlib import AsyncExitStack
import json
import math
from pathlib import Path
import ssl
from statistics import median
import time
from urllib.parse import urlsplit

stamp = time.monotonic_ns


def local_url(value):
    parts = urlsplit(value)
    if parts.hostname not in {"localhost", "127.0.0.1", "::1"} or parts.scheme not in {"https", "http"}:
        raise ValueError("The disposable fixture must use loopback HTTP or HTTPS.")
    if parts.username or parts.password or parts.query or parts.fragment or parts.path not in ("", "/"):
        raise ValueError("Supply a loopback origin without credentials, path or query.")
    return value.rstrip("/")


async def collect(args):
    import httpx
    from websockets.asyncio.client import connect
    result_path = args.directory / f"client-{args.sequence}.json"
    if result_path.exists():
        raise ValueError("Choose an unused sequence for this output directory.")
    base, origin = local_url(args.url), local_url(args.origin)
    address = ("wss" if base.startswith("https:") else "ws") + base[base.index(":"):]
    # Trust the fixture's ephemeral certificate without reading production TLS secrets.
    tls = ssl.create_default_context(cafile=args.ca) if args.ca else None
    if base.startswith("https:") and tls is None:
        raise ValueError("Supply the fixture certificate with --ca.")
    # Building a fresh CA store in each coroutine after the invite blocks
    # every other simulated phone on this client's event loop.
    http_context = tls or ssl.create_default_context()
    token = (args.directory / "fixture-cookie").read_text()
    cookie = "ppt_session=" + token
    records, gaps, pairing = [], [], []
    # Barriers align a ten-user burst without counting the other users' wait
    # time as part of an individual request. Keep all identifiers out of results.
    barrier = asyncio.Barrier(args.rooms) if args.synchronized else None
    async def align():
        if barrier:
            await asyncio.wait_for(barrier.wait(), 90)
    loop = asyncio.get_running_loop()
    def tick(expected):
        now = stamp()
        if now - expected > 10_000_000:
            gaps.append((expected, now))
        loop.call_later(.05, tick, now + 50_000_000)
    loop.call_soon(tick, stamp())
    def connection(room, role, credential, compact, *, bootstrap=False):
        url = f"{address}/ws/{room}?role={role}" + ("&sync=compact" if compact else "")
        if bootstrap:
            url += "&bootstrap=1"
        return connect(url, origin=origin, additional_headers={"Cookie": credential},
                       proxy=None, open_timeout=45, close_timeout=2, ping_interval=20,
                       ping_timeout=60, max_queue=128, **({"ssl": tls} if address.startswith("wss:") else {}))
    async def event(ws, kind, op=None):
        async with asyncio.timeout(60):
            while True:
                msg = json.loads(await ws.recv())
                if msg["type"] == "error":
                    raise RuntimeError(msg.get("message", "Command failed"))
                if msg["type"] == kind and (op is None or msg.get("ack", msg.get("id")) == op):
                    return stamp(), msg
    async with AsyncExitStack() as stack:
        owner = await stack.enter_async_context(httpx.AsyncClient(base_url=base, headers={"Cookie": cookie, "Origin": origin},
            trust_env=False, timeout=90, verify=http_context))
        async def pair(n):
            suffix = f"-{n}" if args.independent and n else ""
            display_cookie = cookie
            host = owner
            if suffix:
                display_cookie = "ppt_session=" + (args.directory / ("fixture-cookie"+suffix)).read_text()
                host = await stack.enter_async_context(httpx.AsyncClient(base_url=base, trust_env=False,
                    verify=http_context, timeout=90, headers={"Origin":origin,"Cookie":display_cookie}))
            if args.pace:
                # Give each controller a recognizable plan before starting the measured phase.
                data=(await host.get("/api/practice/library/fixture-timing"+suffix+"/pace")).raise_for_status().json()
                targets=[(n+i+1)*1000 for i in range(len(data["numbers"]))]
                (await host.post("/api/practice/library/fixture-timing"+suffix+"/pace",
                                 json={"targets":targets})).raise_for_status()
            def check_config(config):
                assert config["room_id"] == room and config["deck_id"] == "fixture-timing"+suffix
                assert config["manifest"]["slides"][0]["notes"] == "Fixture notes"+suffix
                if args.pace:
                    assert "baseline" not in config
                    if config["role"]=="remote":
                        assert config["pace"]==targets
                    else:
                        assert "pace" not in config
            guest = await stack.enter_async_context(httpx.AsyncClient(base_url=base, trust_env=False,
                verify=http_context, timeout=90, headers={"Origin": origin}))
            durations = {}
            def done(name, start):
                durations[name] = round((stamp() - start)/1e6,3)
            await align()
            started = stamp()
            res = await host.post("/api/rooms", json={"deck_id": "fixture-timing"+suffix})
            res.raise_for_status()
            room = res.json()["room_id"]
            done("create",started)
            started = stamp()
            if args.config:
                check_config((await host.get("/api/rooms/"+room)).raise_for_status().json())
            display = await stack.enter_async_context(connection(room, "display", display_cookie, bool(n % 2)))
            await event(display, "state")
            done("display",started)
            await align()
            started = stamp()
            invite = await host.post(f"/api/rooms/{room}/invite", json={})
            invite.raise_for_status()
            key = invite.json()["url"].rsplit("/", 1)[-1]
            done("invite",started)
            await align()
            started = stamp()
            (await guest.post(f"/api/join/{key}/begin")).raise_for_status()
            _, shown = await event(display,"pair")
            done("begin",started)
            await align()
            started = stamp()
            assert (await guest.post(f"/api/join/{key}/verify", json={"code": "bad"})).status_code == 403
            done("wrong",started)
            await align()
            started = stamp()
            confirmed = await guest.post(f"/api/join/{key}/verify", json={"code": shown["code"]})
            confirmed.raise_for_status()
            name = "ppt_remote_" + room
            done("verify",started)
            if args.bootstrap:
                assert confirmed.json()["socket_config"] is True
            elif args.config:
                check_config((await guest.get("/api/rooms/"+room)).raise_for_status().json())
            remote = await stack.enter_async_context(connection(room, "remote", name+"="+guest.cookies[name], True,
                                                                bootstrap=args.bootstrap))
            _, frame = await event(remote, "state")
            done("verify_to_ready",started)
            if args.bootstrap:
                check_config(frame["config"])
                assert frame["config"]["role"] == "remote"
            else:
                assert "config" not in frame
            if args.timer:
                op = f"clock-start-{args.sequence}-{n}"
                await display.send(json.dumps({"type":"timer","id":op,"action":"start"}))
                await event(display,"ack",op)
            pairing.append(durations)
            return display, remote
        groups = await asyncio.gather(*(pair(i) for i in range(args.rooms)))
        if args.idle:
            await asyncio.sleep(args.idle)
        async def new_room():
            start = stamp()
            response = await owner.post("/api/rooms", json={"deck_id": "fixture-timing"})
            response.raise_for_status()
            return round((stamp() - start)/1e6, 3)

        pending = [asyncio.create_task(new_room()) for _ in range(args.overlap)]
        if pending:
            await asyncio.sleep(.12)
        ready = stamp()
        async def exercise(n, group):
            display, remote = group
            for step in range(args.steps):
                number = args.sequence * 1000 + step * 10 + n
                op = f"timing-{number}"
                msg = json.dumps({"type": "set", "id": op, "base_rev": step, "patch": {"page": (step+1)%2, "step": 0}})
                start = stamp()
                await remote.send(msg)
                sent = stamp()
                ((seen, msg), (ack, _)) = await asyncio.gather(event(display,"state",op), event(remote,"ack",op))
                assert msg["state"]["page"] == (step+1)%2
                if args.timer:
                    assert msg["state"]["timing"]["since"] is not None
                records.append({"id": number, "step": step, "send": start, "sent": sent,
                                "display": seen, "client_ack": ack, "done": max(seen,ack), "ready": ready})
        await asyncio.gather(*(exercise(i, group) for i,group in enumerate(groups)))
        overlap_ms = await asyncio.gather(*pending)
    result_path.write_text(json.dumps({"rows": records, "gaps": gaps, "url": base, "overlap": args.overlap,
                                      "overlap_ms":overlap_ms,
                                      "pairing":pairing,"synchronized":args.synchronized,
                                      "config":args.config,"bootstrap":args.bootstrap,"idle":args.idle,
                                      "timer":args.timer,"independent":args.independent,"pace":args.pace}))
    for step in (0,1):
        vals = [(r["done"]-r["send"])/1e6 for r in records if r["step"]==step]
        print(f"{args.sequence} {base} step {step} n={len(vals)} median={median(vals):.1f} ms max={max(vals):.1f} ms",flush=True)


def report(directory):
    server = json.loads((directory / "stages.json").read_text())
    by_id = {row["id"]: row for row in server["rows"]}
    intervals = [("send","received"),("received","auth_start"),("auth_start","auth_done"),
                 ("lock_wait","lock"),("submitted","thread"),("thread","mutated"),
                 ("begin","write_lock"),("write_lock","commit"),("commit","committed"),("committed","closed"),
                 ("mutated","resumed"),("broadcast","broadcast_done"),("ack","ack_done"),
                 ("ack_done","client_ack"),("broadcast","display"),("send","done")]
    groups = defaultdict(lambda: defaultdict(list))
    for path in sorted(directory.glob("client-*.json")):
        client = json.loads(path.read_text())
        if client.get("pairing"):
            stats = {}
            for name in client["pairing"][0]:
                vals = sorted(record[name] for record in client["pairing"])
                stats[name] = [round(median(vals),2),round(vals[math.ceil(.95*len(vals))-1],2),
                               round(vals[-1],2),sum(v>500 for v in vals)]
            print(path.name, "pairing [p50, p95, max ms, over 500]", json.dumps(stats))
        if any(row["id"] not in by_id for row in client["rows"]):
            raise SystemExit("The server snapshot is incomplete. Signal the disposable server with SIGUSR1 after all runs finish.")
        rows = [dict(row, **{k:v for k,v in by_id[row["id"]].items() if k!="id"}) for row in client["rows"]]
        if len(client.get("pairing",())) == 10:
            mode = tuple((key,client.get(key)) for key in
                         ("url","synchronized","config","bootstrap","independent","timer","idle"))
            metrics = groups[mode]
            if client.get("overlap_ms"):
                metrics["overlap_create"].extend(client["overlap_ms"])
            for phases in client["pairing"]:
                for name, ms in phases.items():
                    metrics[name].append(ms)
            for row in rows:
                ms = (row["display"]-row["send"])/1e6
                metrics["first" if row["step"]==0 else "following"].append(ms)
                metrics["all_turns"].append(ms)
                metrics["confirmed_turns"].append((row["done"]-row["send"])/1e6)
                metrics["client_ack"].append((row["client_ack"]-row["send"])/1e6)
                metrics["before_receive"].append((row["received"]-row["send"])/1e6)
                metrics["server_ack"].append((row["ack_done"]-row["received"])/1e6)
        for label, chosen in (("first",[r for r in rows if r["step"]==0]),("following",[r for r in rows if r["step"]>0])):
            metrics = {}
            for a,b in intervals:
                if not all(a in row and b in row for row in chosen):
                    continue
                vals=sorted((row[b]-row[a])/1e6 for row in chosen)
                metrics[f"{a}->{b}"]=[round(median(vals),2),round(vals[math.ceil(.95*len(vals))-1],2)]
            periods = [(r["send"],r["done"]) for r in chosen]
            for name,gaps in (("client",client["gaps"]),("server",server["gaps"])):
                gap = max((min(end,g1)-max(start,g0) for start,end in periods for g0,g1 in gaps), default=0)
                metrics[f"max_{name}_loop_delay_ms"]=round(max(0,gap)/1e6,2)
            print(path.name,client["url"],label,json.dumps(metrics))
    for mode,metrics in groups.items():
        print("10 rooms", json.dumps(dict(mode)))
        for label, samples in metrics.items():
            values = sorted(samples)
            result = {"count":len(values),"over_500":sum(v>500 for v in values)}
            for p in (50,95,99,100):
                result[f"p{p}"] = round(values[math.ceil(p*len(values)/100)-1],2)
            print(label, json.dumps(result))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command",choices=("collect","report"))
    parser.add_argument("--directory",type=Path,required=True)
    parser.add_argument("--url", default="http://127.0.0.1:18258")
    parser.add_argument("--origin",default="https://localhost:18259")
    parser.add_argument("--ca")
    parser.add_argument("--sequence",type=int,default=1,choices=range(1,10000),metavar="N")
    parser.add_argument("--rooms",type=int,default=10,choices=range(1,11),metavar="1..10")
    parser.add_argument("--steps",type=int,default=8,choices=range(2,50),metavar="2..49")
    parser.add_argument("--synchronized", action="store_true", help="Align each HTTP pairing phase across rooms.")
    parser.add_argument("--config", action="store_true", help="Fetch the authorized room manifest before each socket opens.")
    parser.add_argument("--bootstrap", action="store_true", help="Get the remote manifest on the first state instead of HTTP.")
    parser.add_argument("--independent", action="store_true", help="Use separate owners and validate each deck and its notes.")
    parser.add_argument("--timer", action="store_true", help="Start rehearsal clocks before navigating and check progress.")
    parser.add_argument("--pace",action="store_true",help="Check private per-owner plans and audience separation.")
    parser.add_argument("--idle", type=float, default=0, help="Seconds to wait between pairing and the first navigation.")
    parser.add_argument("--overlap",type=int,default=0,choices=range(11),metavar="0..10",
                        help="Create additional independent rooms while the paired rooms start navigating.")
    args = parser.parse_args()
    if args.command=="collect":
        if args.pace and not (args.independent and args.bootstrap and args.config):
            parser.error("--pace requires --independent, --bootstrap and --config")
        if not 0 <= args.idle <= 300:
            parser.error("--idle must be in [0, 300] seconds")
        try:
            asyncio.run(collect(args))
        except Exception as exc:
            # HTTP exceptions and WebSocket messages can contain invitation URLs.
            response = getattr(exc, "response", None)
            status = getattr(response, "status_code", None)
            failure = {"sequence":args.sequence, "rooms":args.rooms, "error":type(exc).__name__, "status":status}
            print(json.dumps(failure), flush=True)
            if args.directory.is_dir():
                (args.directory / f"failed-{args.sequence}.json").write_text(json.dumps(failure))
            raise SystemExit(1) from None
    else:
        if any(args.directory.glob("failed-*.json")):
            raise SystemExit("A collection failed. Keep its failure record and run the comparison in a fresh directory.")
        report(args.directory)
