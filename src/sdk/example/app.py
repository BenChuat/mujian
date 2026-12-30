"""Local-only reference host. Two synthetic accounts, never a real authentication system."""
from __future__ import annotations

from contextlib import asynccontextmanager
import os
from pathlib import Path
import secrets
import struct
from tempfile import TemporaryDirectory
import zlib

from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse
from starlette.middleware.trustedhost import TrustedHostMiddleware
from mujian_client import Mujian, MujianError, describe_file

ROOT = Path(__file__).resolve().parent
CALLBACK = "/mujian/callback"
OWNER = "demo-owner"
SUBJECT = {"owner": OWNER, "presenter": "demo-presenter"}[os.getenv("DEMO_ROLE", "owner")]
client = Mujian.from_env()
if not client.origin.startswith(("http://localhost:", "http://127.0.0.1:")):
    raise RuntimeError("Only use loopback origins for this single-user example")


def poster(number: int) -> bytes:
    """Small generated fixtures, no external images or fonts."""
    def chunk(kind, payload):
        return (struct.pack(">I", len(payload)) + kind + payload +
                struct.pack(">I", zlib.crc32(kind + payload)))
    background = b"\x12\x3f\x34" if number == 1 else b"\xef\xf0\xe4"
    ink = b"\xd5\xef\x87" if number == 1 else b"\x0f\x5e\x51"
    rows = []
    for y in range(540):
        row = bytearray(background * 960)
        for i in range(8):
            if (432 - (i + 1 if number == 1 else 8 - i) * 40) <= y < 432:
                left = (112 + 94 * i) * 3
                row[left:left + 58 * 3] = ink * 58
        rows.append(b"\x00" + row)
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", 960, 540, 8, 2, 0, 0, 0)) +
            chunk(b"IDAT", zlib.compress(b"".join(rows), 3)) + chunk(b"IEND", b""))


@asynccontextmanager
async def lifespan(app):
    with TemporaryDirectory() as temp:
        source = os.getenv("DEMO_DECK")
        if source:
            path = Path(source).resolve(strict=True)
            app.state.content = dict(external_id="local-file", version=describe_file(path)["sha256"],
                                     owner=OWNER, title=path.stem[:180], source=path)
        else:
            slides = []
            for i, title in enumerate(["增长", "回落"], 1):
                path = Path(temp) / f"{i}.png"
                path.write_bytes(poster(i))
                slides.append(dict(path=path, title=title, notes=f"第 {i} 页，请在手机上解释{title}趋势。"))
            app.state.content = dict(external_id="demo-chart", version="v1", owner=OWNER,
                                     title="两组趋势 · 示例", slides=slides)
        try:
            yield
        finally:
            client.close()


app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
app.add_middleware(TrustedHostMiddleware, allowed_hosts=["localhost", "127.0.0.1"])


def identity(request: Request):
    if request.headers.get("origin") != client.origin:
        raise HTTPException(403, "请从已登记的本机地址发起请求")
    # Replace this function with your existing session, authorization and CSRF checks.
    return SUBJECT


@app.exception_handler(MujianError)
def service_error(request, error):
    return JSONResponse({"detail": str(error)}, status_code=error.status)


@app.get("/")
@app.get("/mujian")
@app.get("/mujian/review")
@app.get(CALLBACK)
def page():
    return FileResponse(ROOT / "index.html", headers={"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"})


@app.get("/mujian.js")
def script():
    return FileResponse(ROOT.parent / "js/mujian.js", media_type="text/javascript")


@app.post("/status")
def status(subject=Depends(identity)):
    return {"origin": client.base, "subject": subject, **client.binding(subject)}


@app.post("/present")
def present(body: dict, subject=Depends(identity)):
    # In a real service, resolve the selected revision through the user's current permissions.
    content = app.state.content
    ticket = body.get("ticket")
    if ticket:
        target = client.review(ticket, subject)
        if target["external_id"] != content["external_id"] or target["version"] != content["version"]:
            raise HTTPException(403, "示例文稿已更改")
    doc = client.prepare(**content)
    if doc["status"] != "ready":
        raise HTTPException(409, "文稿正在转换，稍后再次点击即可。")
    return JSONResponse(client.launch(doc["id"], subject, review=ticket),
                        headers={"Cache-Control": "no-store"})


@app.post("/bind")
def bind(subject=Depends(identity)):
    url, state, verifier = client.authorize(subject)
    result = JSONResponse({"url": url}, headers={"Cache-Control": "no-store"})
    result.set_cookie("demo_flow", state + "." + verifier, path=CALLBACK, httponly=True,
                      samesite="lax", max_age=600, secure=client.origin.startswith("https://"))
    return result


@app.post(CALLBACK)
def complete(request: Request, body: dict, subject=Depends(identity)):
    state, _, verifier = request.cookies.get("demo_flow", "").partition(".")
    value = body.get("state")
    if not state or not isinstance(value, str) or not value.isascii() or not secrets.compare_digest(state, value):
        raise HTTPException(400, "请重新发起绑定")
    if body.get("code"):
        client.exchange(subject, body["code"], verifier)
    result = JSONResponse({"linked": bool(body.get("code"))})
    result.delete_cookie("demo_flow", path=CALLBACK)
    return result


@app.post("/unlink")
def unlink(subject=Depends(identity)):
    return client.unlink(subject)
