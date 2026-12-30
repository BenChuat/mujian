"""First boot has a separate ASGI app. No normal routes run until a local operator claims this volume."""
import fcntl
import hmac
import json
import ipaddress
import os
from pathlib import Path
import re
import secrets
import sqlite3
import sys
from tempfile import NamedTemporaryFile
import time
from urllib.parse import urlsplit

ROOT = Path(os.getenv("DATA_DIR", "/data"))
CONF = ROOT / ".mujian"
SITE = CONF / "site.json"
TOKEN = CONF / "install-code"
CONFIG_KEYS = ("SITE_NAME", "BASE_URL", "SITE_QUOTA_BYTES", "USER_QUOTA_BYTES",
               "MUJIAN_GALLERY", "MUJIAN_REGISTRATION", "SMTP_HOST", "SMTP_PORT",
               "SMTP_USER", "SMTP_FROM", "SMTP_SECURITY")


def write_private(path, data):
    tmp = None
    try:
        with NamedTemporaryFile(mode="w", dir=CONF, delete=False, encoding="utf-8") as handle:
            tmp = Path(handle.name)
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp, path)
    finally:
        if tmp is not None:
            tmp.unlink(missing_ok=True)


def prepare():
    CONF.mkdir(exist_ok=True, parents=True, mode=0o700)
    with (CONF / ".lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        if not SITE.exists() and not TOKEN.exists():
            write_private(TOKEN, secrets.token_urlsafe(18))


def has_admin():
    if not (ROOT / "platform.db").exists():
        return False
    from contextlib import closing
    with closing(sqlite3.connect((ROOT / "platform.db").as_uri()+"?mode=ro", uri=True)) as conn:
        if not conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='users'").fetchone():
            return False
        return bool(conn.execute("SELECT 1 FROM users WHERE role='admin'").fetchone())


def hostname(text):
    return bool(len(text) <= 253 and all(re.fullmatch(r"[a-zA-Z0-9](?:[a-zA-Z0-9-]{0,61}[a-zA-Z0-9])?", s)
                                          for s in text.split(".")))


def canonical(value):
    error = "请输入完整的 HTTPS 站点地址，不含路径、本机以外的 HTTP 地址或登录信息"
    if not isinstance(value, str) or not value.isascii() or re.search(r"[\s\\@?#%\x00-\x1f\x7f]", value):
        raise ValueError(error)
    try:
        parsed = urlsplit(value)
        host = parsed.hostname or ""
        port = parsed.port
    except ValueError:
        raise ValueError(error) from None
    if (parsed.path not in ("", "/") or not hostname(host) or parsed.netloc.endswith(":")
            or port == 0 or not (parsed.scheme == "https" or
                                 (parsed.scheme == "http" and host in ("localhost", "127.0.0.1")))):
        raise ValueError(error)
    if re.fullmatch("[0-9.]+", host):
        try:
            ipaddress.IPv4Address(host)
        except ValueError:
            raise ValueError(error) from None
    suffix = f":{port}" if port and port != (443 if parsed.scheme == "https" else 80) else ""
    return f"{parsed.scheme}://{host}{suffix}"


def validate(values, existing):
    def text(key, size=80, optional=False):
        field = values.get(key, "")
        if (not isinstance(field, str) or len(field) > size or not field.isprintable()
                or (not optional and not field.strip())):
            raise ValueError("请检查站点、账号和邮件设置，必填项不能留空")
        return field.strip()

    def number(key, cap):
        value = values.get(key)
        if type(value) is not int or not 1 <= value <= cap:
            raise ValueError("请按提示填写容量或端口，个人默认容量不能大于站点总容量")
        return value

    def email(key):
        value = text(key, 254)
        if not re.fullmatch(r"[^\s@<>]+@[^\s@<>.]+(?:\.[^\s@<>.]+)+", value):
            raise ValueError("请输入有效的邮箱地址")
        return value

    budget = number("siteGB", 1_000_000)
    for key in ("gallery", "signup", "mail"):
        if type(values.get(key)) is not bool:
            raise ValueError("请选择站点功能")
    args = dict(SITE_NAME=text("name", 32), BASE_URL=canonical(text("url", 300)),
                SITE_QUOTA_BYTES=str(budget * 10**9),
                USER_QUOTA_BYTES=str(number("userGB", budget) * 10**9),
                MUJIAN_GALLERY=str(int(values["gallery"])), MUJIAN_REGISTRATION=str(int(values["signup"])))
    if values["signup"] and not values["mail"]:
        raise ValueError("开放注册需要先配置邮箱验证")
    smtp_password = ""
    if values["mail"]:
        host = text("smtpHost", 253)
        mode = text("smtpSecurity")
        if not hostname(host) or mode not in ("starttls", "ssl"):
            raise ValueError("SMTP 主机名或加密方式无效")
        args.update(SMTP_HOST=host, SMTP_SECURITY=mode, SMTP_FROM=email("smtpFrom"),
                    SMTP_PORT=str(number("smtpPort", 65535)), SMTP_USER=text("smtpUser", 254, True))
        smtp_password = values.get("smtpPassword", "")
        if not isinstance(smtp_password, str) or not smtp_password.isprintable() or len(smtp_password) > 1024:
            raise ValueError("SMTP 密码格式无效")
    admin = None
    if not existing:
        password = values.get("password")
        if not isinstance(password, str) or not 10 <= len(password) <= 200 or not password.strip():
            raise ValueError("管理员密码应为 10 至 200 个字符")
        admin = (email("email").lower(), password, int(args["USER_QUOTA_BYTES"]))
    return args, admin, smtp_password


def install(values):
    with (CONF / ".lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        if SITE.exists() or not TOKEN.exists():
            raise ValueError("站点已初始化，请打开登录页")
        code = values.get("code")
        if (not isinstance(code, str) or not code.isascii()
                or not hmac.compare_digest(code.strip(), TOKEN.read_text().strip())):
            raise ValueError("安装码不正确，请在部署主机查看一次性安装码")
        args, admin, password = validate(values, has_admin())
        from database import init_db
        init_db(initial_admin=admin)
        write_private(CONF / "smtp-password", password)
        write_private(SITE, json.dumps(args, ensure_ascii=False) + "\n")
        TOKEN.unlink(missing_ok=True)
        return args["BASE_URL"]


def activate(role):
    settings = json.loads(SITE.read_text(encoding="utf-8"))
    if not isinstance(settings, dict) or set(settings) - set(CONFIG_KEYS):
        raise RuntimeError("Unexpected keys in site.json")
    for key in CONFIG_KEYS:
        if role == "queue" and key != "SITE_QUOTA_BYTES":
            continue
        if key in settings:
            os.environ[key] = settings[key]
    if role == "web":
        os.environ["SMTP_PASSWORD_FILE"] = str(CONF / "smtp-password")
        for key in ("ADMIN_EMAIL", "ADMIN_PASSWORD", "ADMIN_PASSWORD_FILE"):
            os.environ.pop(key, None)


def setup_app(finish):
    from fastapi import FastAPI, Request
    from fastapi.responses import FileResponse, JSONResponse, RedirectResponse
    from starlette.concurrency import run_in_threadpool
    from starlette.background import BackgroundTask

    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
    assets = Path(__file__).with_name("setup")

    @app.middleware("http")
    async def headers(req, call_next):
        response = await call_next(req)
        response.headers.update({"Cache-Control":"no-store", "Referrer-Policy":"no-referrer",
                                 "X-Content-Type-Options":"nosniff",
                                 "Content-Security-Policy":"default-src 'self'; object-src 'none'; base-uri 'none'; frame-ancestors 'none'; form-action 'self'"})
        return response

    @app.get("/healthz")
    def health():
        return {"status":"setup"}

    @app.get("/setup/status")
    def status():
        return {"existing":has_admin()}

    @app.get("/setup/{asset}")
    def resource(asset: str):
        if asset not in ("install.js", "install.css"):
            return JSONResponse({}, status_code=404)
        return FileResponse(assets / asset)

    @app.post("/setup")
    async def save(request: Request):
        host = request.headers.get("host", "")
        if (request.headers.get("origin") not in ("http://"+host, "https://"+host)
                or request.headers.get("sec-fetch-site") == "cross-site"
                or request.headers.get("content-type","").split(";")[0].strip() != "application/json"):
            return JSONResponse({"detail":"请从本机或本站的安装页提交"}, status_code=403)
        raw = bytearray()
        async for chunk in request.stream():
            if len(raw)+len(chunk) > 16384:
                return JSONResponse({"detail":"设置内容过长"}, status_code=413)
            raw.extend(chunk)
        try:
            values = json.loads(raw)
            if not isinstance(values, dict):
                raise TypeError
        except (TypeError, ValueError, RecursionError):
            return JSONResponse({"detail":"提交内容无效"}, status_code=400)
        try:
            target = await run_in_threadpool(install, values)
        except ValueError as exc:
            return JSONResponse({"detail":str(exc)}, status_code=422)
        return JSONResponse({"url": target}, background=BackgroundTask(finish))

    @app.get("/{path:path}")
    def entry(path: str):
        if path not in ("", "setup"):
            return RedirectResponse("/setup", status_code=303)
        return FileResponse(assets / "index.html")
    return app


def main(role):
    if role == "code":
        if SITE.exists():
            print("已完成初始化，安装码已失效。")
            return
        prepare()
        print(TOKEN.read_text().strip())
        return
    if role == "web":
        prepare()
        if not SITE.exists():
            import uvicorn
            print("Open your site to set up. Run docker compose exec web python -m standalone.launch code", flush=True)
            def finish():
                server.should_exit = True
            server = uvicorn.Server(uvicorn.Config(setup_app(finish), host="0.0.0.0", port=8000,
                                                  access_log=False, proxy_headers=False))
            server.run()
            if not SITE.exists():
                return
        activate(role)
        command = ["-m","uvicorn","app:app","--host","0.0.0.0","--port","8000","--workers","1",
                   "--no-proxy-headers","--ws-max-size","8388608","--no-access-log"]
    elif role == "queue":
        while not SITE.is_file():
            time.sleep(2)
        activate(role)
        command = ["worker.py","queue"]
    else:
        raise SystemExit("Usage: python -m standalone.launch [web|queue|code]")
    os.execv(sys.executable, [sys.executable, *command])


if __name__ == "__main__":
    main(sys.argv[1])
