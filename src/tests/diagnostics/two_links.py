"""Per-device TCP delay + throughput for loopback TLS, including actual WebSocket traffic.

No DNS, routes or qdiscs changed. A deliberate head-of-line pause is not TCP packet loss.
Only CONNECT to the one local TLS fixture is accepted. No TLS termination or packet logging.
"""

import asyncio
from random import Random
from time import monotonic


class Link:
    # RTT, maximum per-direction jitter (ms), up/down (kbit/s)
    profiles = {
        "mixed": ((38, 5, 4000, 12000), (106, 16, 1200, 4800)),
        "weak": ((100, 22, 800, 2500), (232, 55, 180, 750)),
        "variable": ((78, 18, 1200, 4000), (176, 43, 300, 1050)),
    }

    def __init__(self, profile, index, mobile, seed):
        self.rtt, self.jitter, self.up, self.down = self.profiles[profile][mobile]
        self.seed = seed * 10000 + index * 100 + mobile * 50
        self.mobile = mobile
        self.profile = profile
        self.count = 0
        self.active = set()
        self.connections = set()
        self.stalls = 0
        self.radio = 0
        self.epoch = 0
        self.step = -1

    async def bind(self):
        self.server = await asyncio.start_server(self.client, "127.0.0.1", 0)
        return "http://127.0.0.1:%d" % self.server.sockets[0].getsockname()[1]

    async def close(self):
        self.server.close()
        await self.server.wait_closed()
        for writer in tuple(self.connections):
            writer.close()
        for task in tuple(self.active):
            task.cancel()
        await asyncio.gather(*self.active, return_exceptions=True)

    def turn(self, k):
        self.step = k
        self.epoch = monotonic()
        # A common device-level stall affects *every* flow on that radio.
        if self.profile == "variable" and self.mobile and k >= 0 and (self.seed // 100 + k * 7) % 47 == 0:
            self.radio = self.epoch + 0.76

    async def send(self, reader, writer, up, stream):
        random = Random(self.seed + stream * 2 + up)
        queue = asyncio.Queue(8)

        async def deliver():
            while True:
                at, data = await queue.get()
                if not data:
                    if writer.can_write_eof():
                        writer.write_eof()
                    return
                await asyncio.sleep(max(0, at - monotonic()))
                writer.write(data)
                await writer.drain()

        consumer = asyncio.create_task(deliver())
        serial = 0.0
        delivered = 0.0
        last = -1
        try:
            while True:
                data = await reader.read(16384)
                if not data:
                    await queue.put((0, None))
                    await consumer
                    return
                if consumer.done():
                    await consumer
                now = monotonic()
                serial = max(now, serial, self.radio) + 8 * len(data) / (
                    (self.up if up else self.down) * 1000
                )
                at = serial + (0.5 * self.rtt + random.uniform(-self.jitter, self.jitter)) / 1000
                # One delay per flow and turn, in either direction, with ordered delivery.
                if self.profile == "variable" and self.step != last and self.step >= 0:
                    last = self.step
                    roll = Random(100000000 * self.seed + 100000 * last + 100 * stream + up)
                    if roll.random() < 0.075:
                        at += roll.uniform(0.41, 0.98)
                        self.stalls += 1
                delivered = max(delivered, at)
                await asyncio.wait_for(queue.put((delivered, data)), timeout=5)
        finally:
            consumer.cancel()
            await asyncio.gather(consumer, return_exceptions=True)

    async def client(self, client_reader, client_writer):
        task = asyncio.current_task()
        self.active.add(task)
        self.connections.add(client_writer)
        self.count += 1
        n = self.count
        upstream = None
        try:
            line = await asyncio.wait_for(client_reader.readuntil(b"\r\n\r\n"), 5)
            if line.split(b"\r\n", 1)[0] != b"CONNECT 127.0.0.1:18258 HTTP/1.1":
                return
            rx, upstream = await asyncio.open_connection("127.0.0.1", 18258)
            # Browser->proxy is local. Include one simulated TCP establishment RTT.
            await asyncio.sleep(self.rtt / 1000)
            client_writer.write(b"HTTP/1.1 200 Connection Established\r\n\r\n")
            await client_writer.drain()
            async with asyncio.TaskGroup() as group:
                group.create_task(self.send(client_reader, upstream, True, n))
                group.create_task(self.send(rx, client_writer, False, n))
        except (OSError, TimeoutError, asyncio.IncompleteReadError):
            pass
        except ExceptionGroup as errors:
            rest = errors.subgroup(lambda e: not isinstance(e, (BaseExceptionGroup, OSError, TimeoutError)))
            if rest:
                raise rest
        finally:
            if upstream:
                upstream.close()
            client_writer.close()
            self.connections.discard(client_writer)
            self.active.discard(task)
