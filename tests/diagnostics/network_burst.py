"""One two-network pairing burst. Only numeric samples and error classes go in the report.

For loopback, run the isolated room_latency_probe TLS fixture with 10 synthetic owners.
The opt-in live mode uses anonymous temporary presentations on the configured public
gallery. No credentials, private rooms, IP addresses or slide data are accepted as input.
Setup can be staggered. All ready pairs begin, verify and turn pages at each barrier.
"""

import argparse
import asyncio
import contextlib
import json
import math
import re
import secrets
import ssl
import statistics
import time
from pathlib import Path

import httpx
from websockets.asyncio.client import connect

clock = time.monotonic


def ms(start):
    return round((clock() - start) * 1000, 2)


def summary(values):
    if not values:
        return {}
    ordered = sorted(values)
    return dict(
        n=len(values),
        median=round(statistics.median(values), 2),
        p95=ordered[math.ceil(0.95 * len(values)) - 1],
        maximum=ordered[-1],
        slow=sum(v > 500 for v in values),
    )


async def event(ws, kind, op=None):
    async with asyncio.timeout(18):
        while True:
            m = json.loads(await ws.recv())
            if m.get("type") in ("error", "superseded"):
                raise ValueError("rejected")
            if m.get("type") == kind and (not op or m.get("ack", m.get("id")) == op):
                return m


async def main(args):
    local = args.fixture is not None
    base = "https://127.0.0.1:18258" if local else args.live_gallery.rstrip("/")
    if not base.startswith("https://"):
        raise SystemExit("Use an HTTPS test origin you control")
    ctx = ssl.create_default_context(cafile=args.ca if local else None)
    if not local:
        async with httpx.AsyncClient(base_url=base, verify=ctx, trust_env=False, timeout=12) as client:
            result = (await client.get("/gallery")).raise_for_status()
            public_id = re.search(r'data-public-room="([0-9a-f]{32})"', result.text).group(1)

    def proxy(port):
        return f"http://127.0.0.1:{port}" if port else None

    class Trial:
        def __init__(self, n):
            self.i = n
            self.metrics = {"ordinal": n, "turn": [], "ack": [], "both": []}
            self.suffix = f"-{n}" if n else ""
            self.live = True
            self.stack = contextlib.AsyncExitStack()
            self.room = self.display = self.remote = None
            self.proxy_d = proxy(args.pc)
            self.proxy_m = proxy(args.phone)
            self.standby = None
            self.proof = None
            self.waiting = None
            self.spares = {}
            self.opening = []
            self.metrics["via_extra"] = 0
            self.metrics["display_active"] = 0
            self.metrics["phone_active"] = 0
            self.links = []
            if args.profile:
                from two_links import Link

                self.links = [Link(args.profile, n, mobile, args.seed) for mobile in (False, True)]

        def socket(self, c, role, bootstrap=False, direct=False, standby=False, link=None):
            headers = {"Cookie": "; ".join(f"{n}={v}" for n, v in c.cookies.items())}
            path = "join/wait" if standby else self.room
            query = f"{path}?role={role}&sync=compact&ink=edit&pointer=local&rtt=1"
            if args.assist:
                query += "&assist=1"
            if bootstrap:
                query += "&bootstrap=1"
            if link:
                query = f"{path}/navigation?link={link}"
            return connect(
                f"wss{base[5:]}/ws/{query}",
                open_timeout=19,
                close_timeout=1,
                ping_interval=20,
                ping_timeout=30,
                proxy=None if direct else self.proxy_d if role == "display" else self.proxy_m,
                origin=base,
                ssl=ctx,
                additional_headers=headers,
            )

        async def http(self, via):
            return await self.stack.enter_async_context(
                httpx.AsyncClient(
                    base_url=base,
                    verify=ctx,
                    trust_env=False,
                    proxy=via,
                    timeout=18,
                    headers={"Origin": base},
                    limits=httpx.Limits(keepalive_expiry=4.0),
                )
            )

        async def setup(self):
            if self.links:
                self.proxy_d, self.proxy_m = await asyncio.gather(*(leg.bind() for leg in self.links))
            if not local and args.stagger:
                await asyncio.sleep(args.stagger * self.i)
            self.host = await self.http(None if args.stage else self.proxy_d)
            self.phone = await self.http(self.proxy_m)
            if local:
                self.host.cookies.set(
                    "ppt_session", (args.fixture / ("fixture-cookie" + self.suffix)).read_text().strip()
                )
            start = clock()
            if local:
                r = await self.host.post("/api/rooms", json={"deck_id": "fixture-timing" + self.suffix})
            else:
                for retry in range(3):
                    r = await self.host.post("/api/gallery/" + public_id + "/rooms", json={})
                    if (
                        not args.warm
                        or r.status_code != 503
                        or r.headers.get("X-PPT-Retry-Safe") != "1"
                        or retry == 2
                    ):
                        break
                    self.metrics["safe_retry"] = retry + 1
                    await asyncio.sleep(1)
            self.room = r.raise_for_status().json()["room_id"]
            self.route = "/api/rooms/" + self.room
            self.metrics["create"] = ms(start)
            t = clock()
            for trial in range(3):
                try:
                    self.display = await self.stack.enter_async_context(self.socket(self.host, "display"))
                    initial = await event(self.display, "state")
                    break
                except Exception:
                    if not args.stage or trial == 2:
                        raise
                    self.metrics["stage_open_retry"] = trial + 1
                    if self.display:
                        await self.display.close()
                    await asyncio.sleep(0.7)
            self.pc_link = initial.get("navigation_link")
            assert initial["state"]["page"] == 0 and initial["state"]["rev"] == 0
            self.metrics["open"] = ms(t)
            t = clock()
            result = (await self.host.post(self.route + "/invite", json={})).raise_for_status().json()
            key = result["url"].rsplit("/", 1)[-1]
            assert re.fullmatch(r"[a-zA-Z0-9_-]{26,60}", key)
            self.join = "/api/join/" + key
            self.metrics["invite"] = ms(t)
            t = clock()
            try:
                r = await self.phone.get("/join/" + key)
            except httpx.TransportError:
                if not args.stage:
                    raise
                self.metrics["stage_get_retry"] = 1
                r = await self.phone.get("/join/" + key)
            assert r.status_code == 200 and "pairForm" in r.text
            self.metrics["document"] = ms(t)

        async def begin(self):
            start = clock()
            path = self.join + ("/begin?warm=1" if args.warm else "/begin")
            try:
                resp = (await self.phone.post(path, json={})).raise_for_status().json()
            except httpx.HTTPError as exc:
                if (
                    not args.warm
                    or isinstance(exc, httpx.HTTPStatusError)
                    and exc.response.status_code not in (502, 503, 504)
                ):
                    raise
                self.metrics["begin_retry"] = True
                resp = (await self.phone.post(path, json={})).raise_for_status().json()
            if args.warm and resp.get("warm"):
                self.proof = resp["warm"]
                self.waiting = asyncio.create_task(self.prepare())
            self.metrics["begin_http"] = ms(start)
            self.pin = (await event(self.display, "pair"))["code"]
            assert re.fullmatch(r"\d{6}", self.pin)
            self.metrics["begin"] = ms(start)

        async def prepare(self):
            try:
                self.standby = await self.stack.enter_async_context(
                    self.socket(self.phone, "remote", True, standby=True)
                )
            except Exception as exc:
                self.metrics["pre_error"] = type(exc).__name__

        async def verify(self):
            start = clock()
            data = (
                (await self.phone.post(self.join + "/verify", json={"code": self.pin, "warm": self.proof}))
                .raise_for_status()
                .json()
            )
            self.metrics["verify"] = ms(start)
            assert data["socket_config"] is True and data["url"] == "/remote/" + self.room
            assert "ppt_remote_" + self.room in self.phone.cookies
            t = clock()
            self.metrics["preconnected"] = data.get("warm", False)
            fallback = False
            if data.get("warm"):
                try:
                    async with asyncio.timeout(3.5):
                        await self.waiting
                        self.remote = self.standby
                        first = await event(self.remote, "state")
                except Exception as exc:
                    self.metrics["standby_fallback"] = type(exc).__name__
                    fallback = True
            if not data.get("warm") or fallback:
                if self.waiting:
                    if not self.waiting.done():
                        self.waiting.cancel()
                    await asyncio.gather(self.waiting, return_exceptions=True)
                    if self.standby:
                        await self.standby.close()
                if fallback:
                    config = (await self.phone.get(self.route)).raise_for_status().json()
                self.remote = await self.stack.enter_async_context(
                    self.socket(self.phone, "remote", not fallback)
                )
                first = await event(self.remote, "state")
                if fallback:
                    first["config"] = config
            self.metrics["socket"] = ms(t)
            self.metrics["ready"] = ms(start)
            self.phone_link = first.get("navigation_link")
            assert first["config"]["room_id"] == self.room and first["config"]["role"] == "remote"
            assert first["display_connected"] and first["state"]["rev"] == 0
            slides = first["config"]["manifest"]["slides"]
            if local:
                assert slides[0]["notes"] == "Fixture notes" + self.suffix
            self.count = len(slides)
            assert self.count >= 2

        async def start_path(self, role, link):
            if not link:
                return
            try:
                client = self.host if role == "display" else self.phone
                extra = await self.stack.enter_async_context(self.socket(client, role, link=link))
                self.spares[role] = extra
            except Exception as exc:
                self.metrics["extra_" + role + "_error"] = type(exc).__name__

        async def sample(self):
            key = secrets.token_hex(10)
            t = clock()
            await self.remote.send(json.dumps({"type": "latency_probe", "id": key}))
            request = await event(self.display, "latency_probe", key)
            await self.display.send(json.dumps({"type": "latency_echo", "to": request["from"], "id": key}))
            answer = await event(self.remote, "latency_echo", key)
            assert answer["scope"] == "peer"
            self.metrics["rtt"] = ms(t)
            if args.assist and (args.assist == "on" or self.metrics["rtt"] >= 200):
                assert self.pc_link and self.phone_link
                self.opening = [
                    asyncio.create_task(self.start_path(role, link))
                    for role, link in (("display", self.pc_link), ("remote", self.phone_link))
                ]

        async def wait_pair(self):
            await asyncio.gather(*self.opening)
            if set(self.spares) != {"display", "remote"}:
                raise RuntimeError("one or more secondary paths failed to open")

        async def turn(self, k):
            # In a crossover both roles keep both sockets. Half of the rooms
            # use only their primaries for a given turn, switching each time.
            use_extra = not args.crossover or (self.i + k) % 2 == 0
            if args.crossover and len(self.spares) != 2:
                raise RuntimeError("secondary path unavailable")
            for leg in self.links:
                leg.turn(k)
            op = secrets.token_hex(12)
            pg = (k + 1) % self.count
            packet = json.dumps(
                dict(
                    type="set",
                    id=op,
                    base_rev=k,
                    patch=dict(page=pg, step=0, cx=0.5, cy=0.5, zoom=1, media={}),
                ),
                separators=(",", ":"),
            )

            async def display_check():
                if use_extra and "display" in self.spares:
                    self.metrics["display_active"] += 1
                    tasks = {
                        asyncio.create_task(event(s, "state", op)): role
                        for s, role in ((self.display, "main"), (self.spares["display"], "extra"))
                    }
                    try:
                        while tasks:
                            done, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
                            task = next(iter(done))
                            via = tasks.pop(task)
                            try:
                                data = await task
                                if via == "extra":
                                    self.metrics["via_extra"] += 1
                                break
                            except Exception:
                                if via == "main":
                                    raise
                                del self.spares["display"]
                    finally:
                        for task in tasks:
                            task.cancel()
                        await asyncio.gather(*tasks, return_exceptions=True)
                else:
                    data = await event(self.display, "state", op)
                elapsed = ms(t)
                assert data["state"]["rev"] == k + 1 and data["state"]["page"] == pg
                return elapsed

            async def phone_check():
                data = await event(self.remote, "state", op)
                assert data["state"]["rev"] == k + 1 and data["state"]["page"] == pg
                ack = await event(self.remote, "ack", op)
                assert ack["rev"] == k + 1
                return ms(t)

            t = clock()
            await self.remote.send(packet)
            if use_extra and "remote" in self.spares:
                try:
                    await self.spares["remote"].send(packet)
                    self.metrics["phone_active"] += 1
                except Exception:
                    del self.spares["remote"]
            checks = [asyncio.create_task(check()) for check in (display_check, phone_check)]
            try:
                remote, ack = await asyncio.gather(*checks)
            finally:
                for check in checks:
                    check.cancel()
                await asyncio.gather(*checks, return_exceptions=True)
            self.metrics["turn"].append(remote)
            if args.crossover:
                self.metrics.setdefault("assisted", []).append(use_extra and len(self.spares) == 2)
            self.metrics["ack"].append(ack)
            self.metrics["both"].append(max(remote, ack))
            self.metrics["first"] = self.metrics["turn"][0]

        async def cleanup(self):
            try:
                if self.waiting and not self.waiting.done():
                    self.waiting.cancel()
                    await asyncio.gather(self.waiting, return_exceptions=True)
                for task in self.opening:
                    if not task.done():
                        task.cancel()
                await asyncio.gather(*self.opening, return_exceptions=True)
                # Stagger durable discards. They aren't in the timed section.
                if local:
                    await asyncio.sleep(0.12 * self.i)
                if self.room:
                    direct = await self.http(None)
                    for name, value in self.host.cookies.items():
                        direct.cookies.set(name, value)
                    deleted = False
                    for attempt in range(3):
                        try:
                            if (await direct.get(self.route)).status_code == 404:
                                deleted = True
                                break
                            display = self.display
                            if not display or attempt:
                                display = await self.stack.enter_async_context(
                                    self.socket(direct, "display", direct=True)
                                )
                                await event(display, "state")
                            op = secrets.token_hex(16)
                            await display.send(json.dumps(dict(id=op, type="end", save=False)))
                            async with asyncio.timeout(6):
                                msg = await event(display, "state", op)
                                assert msg["state"]["discarded"]
                            deleted = (await direct.get(self.route)).status_code == 404
                            if deleted:
                                break
                        except Exception:
                            continue
                    if not deleted:
                        deleted = (await direct.get(self.route)).status_code == 404
                    self.metrics["removed"] = deleted
            finally:
                await self.stack.aclose()
                for leg in self.links:
                    if hasattr(leg, "server"):
                        await leg.close()

        async def action(self, stage, *inputs):
            if not self.live and stage != "cleanup":
                return
            try:
                await getattr(self, stage)(*inputs)
            except Exception as exc:
                self.metrics["failure_" + stage] = type(exc).__name__
                if isinstance(exc, httpx.HTTPStatusError):
                    self.metrics["status"] = exc.response.status_code
                self.live = False

    trials = [Trial(i) for i in range(args.rooms)]

    async def phase(stage, *params):
        async with asyncio.TaskGroup() as tasks:
            for trial in trials:
                tasks.create_task(trial.action(stage, *params))
        if stage != "turn" or params[0] in (0, args.steps - 1):
            print(
                stage,
                sum(t.live for t in trials),
                "/",
                len(trials),
                "at",
                time.strftime("%H:%M:%S"),
                flush=True,
            )

    try:
        await phase("setup")
        await phase("begin")
        await asyncio.sleep(args.wait)
        await phase("verify")
        if args.assist or args.measure:
            await phase("sample")
        if args.crossover:
            await phase("wait_pair")
        await asyncio.sleep(0.70)
        for step in range(args.steps):
            await phase("turn", step)
            await asyncio.sleep(0.23)
    finally:
        await phase("cleanup")
        rows = [t.metrics for t in trials]
        report = {}
        for key in (
            "create",
            "open",
            "invite",
            "document",
            "begin",
            "verify",
            "rtt",
            "socket",
            "ready",
            "first",
            "turn",
            "ack",
            "both",
        ):
            series = [
                x
                for row in rows
                if key in row
                for x in (row[key] if isinstance(row[key], list) else [row[key]])
            ]
            report[key] = summary(series)
        if args.crossover:
            for assisted, label in ((False, "primary_turn"), (True, "assisted_turn")):
                report[label] = summary(
                    [
                        elapsed
                        for row in rows
                        for elapsed, enabled in zip(row["turn"], row.get("assisted", []))
                        if assisted == enabled
                    ]
                )
        errors = [(k, v) for row in rows for k, v in row.items() if k.startswith("failure")]
        print(
            "preconnected",
            sum(t.metrics.get("preconnected", False) for t in trials),
            "Errors",
            errors,
            "removed",
            sum(t.metrics.get("removed", False) for t in trials),
            flush=True,
        )
        print(json.dumps(report), flush=True)
        with args.report.open("x") as out:
            json.dump(dict(rows=rows, metrics=report), out, indent=2)
    if errors or not all(t.metrics.get("removed") for t in trials):
        raise SystemExit(1)


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    target = p.add_mutually_exclusive_group(required=True)
    target.add_argument("--fixture", type=Path)
    target.add_argument("--live-gallery", metavar="TEST_ORIGIN", help="An isolated HTTPS instance with a disposable sample in its gallery")
    p.add_argument("--ca", type=Path, help="Trust anchor for the loopback TLS fixture only.")
    p.add_argument("--report", required=True, type=Path)
    p.add_argument("--pc", type=int, help="Local HTTP CONNECT proxy port for the display.")
    p.add_argument("--phone", type=int, help="Local HTTP CONNECT proxy port for the remote.")
    p.add_argument(
        "--stage",
        action="store_true",
        help="Prepare a guest room and invitation over LAN; use the given routes for all WebSockets, phone requests and timing.",
    )
    p.add_argument("--stagger", type=float, default=0)
    p.add_argument("--wait", type=float, default=2)
    p.add_argument("--rooms", type=int, choices=range(1, 11), default=10)
    p.add_argument("--steps", type=int, choices=range(1, 21), default=12)
    p.add_argument("--assist", choices=["on", "auto"])
    p.add_argument("--crossover", action="store_true", help="Alternate primary-only and dual path turns.")
    p.add_argument("--measure", action="store_true")
    p.add_argument("--warm", action="store_true")
    p.add_argument("--profile", choices=["mixed", "weak", "variable"])
    p.add_argument("--seed", type=int, default=17)
    args = p.parse_args()
    if args.crossover and (args.assist != "on" or args.rooms % 2 or args.steps % 2):
        p.error("Crossover tests require --assist on and even counts of rooms and steps.")
    if args.stage and not args.live_gallery:
        p.error("guest mode only")
    if args.profile and not args.fixture:
        p.error("network profiles only support the TLS fixture")
    if args.report.exists():
        p.error("Use an unused report path.")
    if args.fixture:
        if not args.ca or args.phone or args.pc:
            p.error("Use --ca and no external proxies with a local fixture.")
        if not (args.fixture / "fixture-cookie").is_file():
            p.error("The synthetic timing fixture is missing.")
    elif args.ca or not (args.pc or args.phone) or args.steps > 12:
        p.error(
            "Live tests require a configured loopback proxy for at least one role, system TLS trust and at most 12 turns."
        )
    if any(port is not None and not 1 <= port <= 65535 for port in (args.pc, args.phone)):
        p.error("Invalid loopback proxy port.")
    if not 0 <= args.wait <= 30 or not 0 <= args.stagger <= 3:
        p.error("Pause or staging delay out of range.")
    asyncio.run(main(args))
