import asyncio
import ipaddress
import json
import os
from pathlib import Path
import socket
import subprocess

from fastapi import HTTPException


def usable_v4(value):
    try:
        address = ipaddress.IPv4Address(value)
        return not (address.is_unspecified or address.is_loopback or address.is_multicast or address.is_reserved)
    except (ValueError, TypeError):
        return False


def local_addresses():
    """The Linux test host can have no DNS or default route on a disconnected LAN."""
    found = []
    if os.name == "posix":
        try:
            import fcntl
            import struct
            with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
                for _, name in socket.if_nameindex():
                    try:
                        info = fcntl.ioctl(probe, 0x8915, struct.pack("256s", name.encode()[:15]))
                        found.append(socket.inet_ntoa(info[20:24]))
                    except OSError:
                        continue
        except (ImportError, OSError):
            pass
    try:
        found += [row[4][0] for row in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET)]
    except OSError:
        pass
    return list(dict.fromkeys(ip for ip in found if usable_v4(ip)))


class LocalNetwork:
    def __init__(self, package, port):
        self.helper = Path(package) / "幕间放映.exe" if os.name == "nt" else None
        self.port = port
        self.address = ""
        self.hotspot = None
        self.ssid = self.password = ""
        self.addresses = []
        self.hotspot_interfaces = []
        self.note = ""
        self.lock = asyncio.Lock()

    async def list_addresses(self):
        addresses = []
        self.hotspot_interfaces = []
        if self.helper:
            proc = None
            try:
                proc = await asyncio.create_subprocess_exec(str(self.helper), "--addresses",
                           stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL,
                           creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
                payload, _ = await asyncio.wait_for(proc.communicate(), 5)
                interfaces = json.loads(payload.decode("utf-8-sig")).get("addresses", [])
                addresses = [entry["ip"] for entry in interfaces
                             if isinstance(entry, dict) and usable_v4(entry.get("ip"))]
                self.hotspot_interfaces = [entry["ip"] for entry in interfaces if isinstance(entry, dict)
                                           and entry.get("hotspot") is True and usable_v4(entry.get("ip"))]
            except (OSError, UnicodeError, ValueError, AttributeError, asyncio.TimeoutError):
                pass
            finally:
                if proc is not None and proc.returncode is None:
                    proc.kill()
                    await proc.wait()
        if not addresses:
            addresses = await asyncio.to_thread(local_addresses)
        return list(dict.fromkeys(addresses))

    async def info(self, *, select=None):
        async with self.lock:
            self.addresses = await self.list_addresses()
            if select is not None and select not in self.addresses:
                raise HTTPException(409, "这个网络地址已不可用，请重新选择。")
            if select is not None:
                self.address = select
            elif self.address not in self.addresses:
                preferred = self.hotspot_interfaces if self.hotspot and self.hotspot.returncode is None else []
                self.address = next(iter(preferred or self.addresses), "")
            return self.report()

    def report(self):
        if self.hotspot is not None and self.hotspot.returncode is not None:
            self.hotspot = None
            self.ssid = self.password = ""
            self.note = "电脑热点已停止，可重新创建或连接手机热点。"
        return {"addresses": self.addresses, "address": self.address, "port": self.port,
                "hotspot": "on" if self.hotspot else "off" if self.helper else "unavailable",
                "ssid": self.ssid, "password": self.password, "message": self.note}

    async def start_hotspot(self):
        if not self.helper:
            raise HTTPException(409, "此设备不能创建 Windows 热点。请打开手机热点并让放映电脑加入。")
        async with self.lock:
            if self.hotspot and self.hotspot.returncode is None:
                return self.report()
            before = set(await self.list_addresses())
            proc = None
            try:
                proc = await asyncio.create_subprocess_exec(str(self.helper), "--hotspot",
                              stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
                              stderr=asyncio.subprocess.DEVNULL, limit=8192,
                              creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
                line = await asyncio.wait_for(proc.stdout.readline(), timeout=30)
                data = json.loads(line.decode("utf-8-sig"))
                if not data.get("ok") or not all(isinstance(data.get(k), str) and data[k] for k in ("ssid","password")):
                    raise ValueError(str(data.get("error") or "无线网卡未能创建热点。"))
            except (OSError, UnicodeError, ValueError, AttributeError, asyncio.TimeoutError) as exc:
                if proc is not None and proc.returncode is None:
                    proc.kill()
                    await proc.wait()
                raise HTTPException(409, "创建热点失败，请检查 Windows 无线网卡，或让电脑加入手机热点。"+str(exc)[:180])
            self.hotspot = proc
            self.ssid, self.password = data["ssid"], data["password"]
            self.note = ""
            # Windows may publish the virtual adapter after the SSID becomes visible.
            for _ in range(12):
                self.addresses = await self.list_addresses()
                hotspot_ip = next((ip for ip in self.addresses if ip not in before), "")
                if self.hotspot_interfaces:
                    hotspot_ip = next((ip for ip in self.hotspot_interfaces if ip not in before),
                                      self.hotspot_interfaces[0])
                if data.get("ip") in self.addresses:
                    hotspot_ip = data["ip"]
                if hotspot_ip:
                    self.address = hotspot_ip
                    break
                await asyncio.sleep(.25)
            else:
                if self.address not in self.addresses:
                    self.address = next(iter(self.addresses), "")
                self.note = "如手机无法打开，待连接热点后刷新并选择热点网卡地址。"
            return self.report()

    async def close(self):
        if self.hotspot and self.hotspot.returncode is None:
            self.hotspot.stdin.close()
            try:
                await asyncio.wait_for(self.hotspot.wait(), 3)
            except asyncio.TimeoutError:
                self.hotspot.kill()
                await self.hotspot.wait()
