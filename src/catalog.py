"""Private deck library, account lifecycle, publication reviews and login audit."""
import asyncio
import errno
import fcntl
import hashlib
import ipaddress
import json
from contextlib import AsyncExitStack
import os
import re
import secrets
import shutil
import smtplib
import sqlite3
import ssl
import stat
import threading
import time
import unicodedata
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone, timedelta
from email.message import EmailMessage
from email.utils import formatdate
from functools import lru_cache
from pathlib import Path
from urllib.parse import unquote, urlencode, urlsplit

import anyio
from admin_overview import locate, platform_counts, snapshot
from renderer.usage import active_uploads, storage_totals
from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse, Response
from jinja2 import Environment, FileSystemLoader, select_autoescape
from starlette.concurrency import run_in_threadpool
from starlette.requests import ClientDisconnect

from database import (COOKIE, SETUP_COOKIE, DATA, DECKS, PUBLIC, SITE_QUOTA, UPLOAD_MAX, USER_QUOTA,
                      code_proof, db, digest, fresh_email_code, get_setup_user, get_user, normalize_username, password_hash,
                      password_ok, publication_notes, public_thumbnail, read_render, require_user, save_public_sizes, secret_setting)

import siteinfo

BASE = siteinfo.ORIGIN
ANDROID_DIR = Path("/offline-distribution")
ANDROID_LIMIT = 32 * 1024 * 1024
TZ = timezone(timedelta(hours=8))
templates = Environment(loader=FileSystemLoader(Path(__file__).parent / "templates"),
                        autoescape=select_autoescape(("html",)))
templates.filters["localtime"] = lambda ts: datetime.fromtimestamp(ts, TZ).strftime("%Y-%m-%d %H:%M")
templates.filters["filesize"] = lambda size: (f"{size/1e9:.2f} GB" if size >= 1e9 else f"{size/1e6:.1f} MB")
templates.filters["shortdate"] = lambda ts: datetime.fromtimestamp(ts, TZ).strftime("%m 月 %d 日")

# Every published release is a read-only tree. Hash only files named by our
# templates, on first use in a rendering thread. Never resolve a user URL here.
versioned_assets = set()


@lru_cache(maxsize=64)
def static_url(name):
    path = Path(__file__).parent/"static"/name
    stamp = hashlib.sha256(path.read_bytes()).hexdigest()[:16]
    url = f"/static/{name}?v={stamp}"
    versioned_assets.add(url)
    return url


templates.globals["static_url"] = static_url
templates.globals["instance"] = siteinfo

STATES = {"ready":"可放映", "queued":"待转换", "processing":"转换中", "failed":"转换失败",
          "pending":"待审核", "approved":"已公开", "rejected":"未通过", "removed":"已下架"}
AVATAR_COLORS = ("#315B67", "#675083", "#35654A", "#915335", "#425B8A", "#865267")
templates.globals.update(states=STATES, avatar_colors=AVATAR_COLORS)
PAGE_SIZE = 24


def page_link(request, **changes):
    params = dict(request.query_params)
    params.update(changes)
    query = urlencode({key: value for key, value in params.items() if value not in ("", None)})
    return request.url.path + ("?" + query if query else "")


templates.globals["page_link"] = page_link
PUBLIC_ID = re.compile(r"[a-f0-9]{32}\Z")
EMAIL = re.compile(r"[^\s@<>]+@[^\s@<>.]+(?:\.[^\s@<>.]+)+\Z")
DUMMY_HASH = password_hash(secrets.token_hex(12))


def forbidden_origin(request):
    if request.method in {"GET","HEAD","OPTIONS"}:
        return False
    site = request.headers.get("sec-fetch-site")
    origin = request.headers.get("origin")
    if site == "cross-site":
        return True
    if not origin or origin == BASE:
        return False
    # With no-referrer a native logout form sends an opaque Origin. Use the
    # browser's same-origin navigation metadata for this single form.
    own_logout_form = (request.method == "POST" and request.url.path == "/logout"
                       and origin == "null" and site == "same-origin"
                       and request.headers.get("sec-fetch-mode") == "navigate")
    return not own_logout_form


def guard(request: Request):
    if forbidden_origin(request):
        raise HTTPException(403, "请求来源无效")


router = APIRouter(dependencies=[Depends(guard)])


def now():
    return int(time.time())


def admin(request):
    user = require_user(request)
    if user["role"] != "admin":
        raise HTTPException(403, "需要管理员权限")
    return user


@lru_cache(maxsize=1)
def android_checksum(path, size, mtime_ns, inode):
    # The read-only distribution mount can be updated independently of the web release.
    with path.open("rb") as source:
        return hashlib.file_digest(source, "sha256").hexdigest()


def android_package():
    """Select one verified version for the website and the native updater.

    The release job replaces a tiny pointer last. No URL or filesystem path
    from the manifest or the request is ever followed.
    """
    try:
        manifest = ANDROID_DIR / "mujian-android.json"
        try:
            with manifest.open("rb") as f:
                raw = f.read(8193)
            if len(raw)>8192:
                return None
            release = json.loads(raw)
        except FileNotFoundError:
            # Existing installations with only the original, pre-updater APK.
            release = None
            version,code,min_sdk,notes = "1.0.0",10000,26,"幕间手机控制器"
            filename = "Mujian-1.0.apk"
        else:
            version,code,min_sdk,notes = (release[k] for k in ("version","code","min_sdk","notes"))
            if (not re.fullmatch(r"[0-9]{1,5}\.[0-9]{1,5}\.[0-9]{1,5}",version)
                    or type(code) is not int or not 10000<code<=2100000000
                    or type(min_sdk) is not int or not 26<=min_sdk<=100
                    or not isinstance(notes,str) or len(notes)>700):
                return None
            filename = f"Mujian-{version}.apk"
        apk = ANDROID_DIR / filename.lower()
        info = apk.lstat()
        if not stat.S_ISREG(info.st_mode) or not 0<info.st_size<=ANDROID_LIMIT:
            return None
        checksum = android_checksum(apk, info.st_size, info.st_mtime_ns, info.st_ino)
        if release is not None and (release["size"]!=info.st_size or release["sha256"]!=checksum):
            return None
        return dict(filename=filename, version=version, code=code, min_sdk=min_sdk, notes=notes,
                    size=info.st_size, kb=round(info.st_size/1000, 1), checksum=checksum)
    except (OSError, KeyError, ValueError, TypeError):
        # Self-hosted installations can offer the browser controller without an APK.
        return None


def page(request, view, **ctx):
    if view in ("gallery", "app", "guide"):
        ctx.update(package=android_package(), site_url=BASE)
    html = templates.get_template("catalog.html").render(request=request, view=view, user=get_user(request), **ctx)
    return HTMLResponse(html, headers={"Cache-Control":"no-store", "Referrer-Policy":"no-referrer"})


def private_headers():
    return {"Cache-Control":"private, no-store", "X-Content-Type-Options":"nosniff"}


def email_value(raw):
    value = str(raw or "").strip().lower()
    if len(value) > 254 or not EMAIL.fullmatch(value):
        raise HTTPException(422, "请输入有效的邮箱地址")
    return value


def password_value(raw):
    if not isinstance(raw, str) or not 10 <= len(raw) <= 200:
        raise HTTPException(422, "密码长度应为 10 至 200 个字符")
    return raw


def safe_next(raw, *, fallback="/library"):
    """Only resume same-site navigation after authentication or profile setup."""
    if not isinstance(raw, str) or len(raw) > 2048 or not raw.startswith("/"):
        return fallback
    decoded = unquote(raw)
    if decoded.startswith("//") or "\\" in decoded or any(ord(ch) < 32 for ch in decoded):
        return fallback
    if urlsplit(decoded).path.rstrip("/") in {"/login", "/admin/login", "/register", "/profile/setup"}:
        return fallback
    return raw


def setup_destination(target):
    target = safe_next(target)
    return "/profile/setup" if target == "/library" else "/profile/setup?" + urlencode({"next":target})


def session_response(token, destination, *, setup=False, **fields):
    response = JSONResponse({"redirect":destination, **fields})
    response.set_cookie(SETUP_COOKIE if setup else COOKIE, token, max_age=1800 if setup else 7*86400,
                        httponly=True, secure=BASE.startswith("https://"), samesite="lax", path="/")
    response.delete_cookie(COOKIE if setup else SETUP_COOKIE, path="/")
    return response


def trusted_peer(value):
    try:
        ip = ipaddress.ip_address(value)
        entries = os.getenv("TRUSTED_PROXY_CIDRS", "127.0.0.1/32,::1/128")
        return any(ip in ipaddress.ip_network(cidr.strip(), strict=False) for cidr in entries.split(",") if cidr.strip())
    except ValueError:
        return False


def client_ip(request):
    peer = request.client.host if request.client else ""
    if trusted_peer(peer):
        chain = [s.strip() for s in request.headers.get("x-forwarded-for","").split(",") if s.strip()] + [peer]
        while len(chain)>1 and trusted_peer(chain[-1]):
            chain.pop()
        peer = chain[-1]
    try:
        return str(ipaddress.ip_address(peer))
    except ValueError:
        return "unknown"


def apply_limit(c, key, maximum, seconds):
    """Check and increment under the caller's write transaction."""
    key = digest(key)
    row = c.execute("SELECT * FROM auth_limits WHERE key=?", (key,)).fetchone()
    stamp = now()
    if row and row["expires"] > stamp and row["count"] >= maximum:
        raise HTTPException(429,"请求过于频繁，请稍后再试", headers={"Retry-After":str(max(1,row["expires"]-stamp))})
    count, expiry = (row["count"]+1,row["expires"]) if row and row["expires"]>stamp else (1,stamp+seconds)
    c.execute("INSERT OR REPLACE INTO auth_limits VALUES (?,?,?)", (key,count,expiry))


def limit(key, maximum, seconds):
    with db() as c:
        c.execute("BEGIN IMMEDIATE")
        apply_limit(c, key, maximum, seconds)


async def body(request: Request):
    raw = bytearray()
    async for chunk in request.stream():
        if len(raw) + len(chunk) > 16_384:
            raise HTTPException(413,"请求过大")
        raw.extend(chunk)
    try:
        result = json.loads(raw)
        if isinstance(result,dict):
            return result
    except (ValueError, UnicodeError, RecursionError):
        pass
    raise HTTPException(422,"请求格式无效")


LOGIN_CODE_LIFETIME = 600
LOGIN_CODE_ATTEMPTS = 5


# Both maintenance and the SMTP worker use this predicate before a queued message
# may leave the NAS. We bind the message to its original, still-valid challenge.
CURRENT_MAIL_SQL = """(
    (m.purpose='login-code' AND EXISTS (
        SELECT 1 FROM login_codes k JOIN users u ON u.id=k.user_id
        WHERE k.nonce=m.login_challenge AND k.user_id=m.user_id AND k.recipient=m.recipient
          AND u.email=m.recipient AND u.verified=1 AND u.disabled=0 AND (k.scope='user' OR u.role='admin')
          AND k.expires>:stamp AND k.attempts<:tries AND k.proof=ppt_code_proof(k.nonce,m.token)))
    OR (m.purpose='password-change-code' AND EXISTS (
        SELECT 1 FROM password_change_codes k JOIN users u ON u.id=k.user_id
        JOIN web_sessions s ON s.token=k.session_token AND s.user_id=k.user_id
        WHERE k.nonce=m.login_challenge AND k.user_id=m.user_id AND k.recipient=m.recipient
          AND u.email=m.recipient AND u.verified=1 AND u.disabled=0
          AND s.token NOT GLOB 'setup:*' AND s.expires>:stamp
          AND k.expires>:stamp AND k.attempts<:tries AND k.proof=ppt_code_proof(k.nonce,m.token)))
    OR (m.purpose IN ('verify','reset','change-email') AND EXISTS (
        SELECT 1 FROM email_tokens t JOIN users u ON u.id=t.user_id
        LEFT JOIN email_change_targets e ON e.hash=t.hash
        WHERE t.hash=ppt_digest(m.token) AND t.user_id=m.user_id AND t.purpose=m.purpose
          AND t.expires>:stamp AND u.disabled=0 AND (
            (m.purpose='verify' AND u.verified=0 AND u.email=m.recipient)
            OR (m.purpose='reset' AND u.verified=1 AND u.email=m.recipient)
            OR (m.purpose='change-email' AND u.verified=1 AND e.email=m.recipient))))
)"""


def mail_check_parameters(conn):
    conn.create_function("ppt_digest", 1, digest, deterministic=True)
    conn.create_function("ppt_code_proof", 2, code_proof, deterministic=True)
    return {"stamp":now(), "tries":LOGIN_CODE_ATTEMPTS}


def outbox_is_current(conn, row):
    params = mail_check_parameters(conn)
    params.update({k:row[k] for k in ("id","user_id","recipient","purpose","token","login_challenge")})
    return conn.execute(f"""SELECT 1 FROM mail_outbox m WHERE m.id=:id AND m.user_id=:user_id
        AND m.recipient=:recipient AND m.purpose=:purpose AND m.token=:token
        AND m.login_challenge IS :login_challenge AND {CURRENT_MAIL_SQL}""", params).fetchone() is not None


def issue_mail(c, user, purpose, recipient=None):
    raw = secrets.token_urlsafe(32)
    c.execute("DELETE FROM email_tokens WHERE user_id=? AND purpose=?", (user["id"],purpose))
    c.execute("DELETE FROM mail_outbox WHERE user_id=? AND purpose=?", (user["id"],purpose))
    c.execute("INSERT INTO email_tokens VALUES (?,?,?,?)", (digest(raw),user["id"],purpose,now()+(1800 if purpose=="reset" else 86400)))
    if purpose=="change-email":
        c.execute("INSERT INTO email_change_targets(hash,email) VALUES(?,?)",(digest(raw),recipient))
    c.execute("INSERT INTO mail_outbox(user_id,recipient,purpose,token,next_at) VALUES(?,?,?,?,?)",
              (user["id"],recipient or user["email"],purpose,raw,now()))


ACCOUNT_EMAILS = {
    "verify": {
        "title": "验证邮箱", "description": "请确认这是你的邮箱，随后就可以登录幕间、上传课件并开始放映。",
        "action": "确认邮箱", "path": "/verify-email", "valid_for": "24 小时",
    },
    "reset": {
        "title": "重置密码", "description": "你申请了重置幕间账号密码。打开下方页面，为账号设置新密码。",
        "action": "设置新密码", "path": "/reset-password", "valid_for": "30 分钟",
    },
    "change-email": {
        "title": "确认更换邮箱", "description": "你申请将这个地址设为幕间的登录邮箱。确认后，请在各设备上使用新邮箱或用户名重新登录。",
        "action": "确认新邮箱", "path": "/verify-email", "valid_for": "24 小时",
    },
    "login-code": {
        "title": "登录验证码", "description": "请在你正在登录的幕间页面输入以下六位验证码。",
        "valid_for": "10 分钟",
        "notice": "请勿向他人提供验证码。如果你没有发起这次登录，请忽略这封邮件。",
    },
    "password-change-code": {
        "title": "修改密码验证码", "description": "请在幕间「个人资料」的修改密码表单中输入以下六位验证码。",
        "valid_for": "10 分钟",
        "notice": "请勿向他人提供验证码。如果你没有申请修改密码，请忽略这封邮件。",
    },
}


def build_account_message(row):
    content = ACCOUNT_EMAILS[row["purpose"]]
    is_code = "path" not in content
    code = row["token"] if is_code else None
    url = None if is_code else BASE + content["path"] + "#" + urlencode({"token":row["token"]})
    validity = ("验证码" if is_code else "链接") + "自申请起 " + content["valid_for"] + "内有效。"
    notice = content.get("notice", "如果你没有发起这次请求，请忽略这封邮件。")
    action = code if is_code else content["action"] + "\n" + url
    msg = EmailMessage()
    msg["Subject"] = "幕间 · " + content["title"]
    msg["From"] = os.getenv("SMTP_FROM") or os.getenv("SMTP_USER") or "noreply@localhost"
    msg["To"] = row["recipient"]
    msg["Date"] = formatdate(usegmt=True)
    msg.set_content("\n\n".join(("幕间 · PPT 放映平台",content["title"],content["description"],
                                 action,validity,notice)), charset="utf-8")
    html = templates.get_template("account_email.html").render(
        mail=content, code=code, url=url, validity=validity, notice=notice)
    msg.add_alternative(html, subtype="html", charset="utf-8")
    return msg


MAIL_IDLE_SECONDS = 60
_mail_wakeup = None


async def enqueue_mail(operation, *args):
    # Notify only after the worker has committed. A wakeup arriving while SMTP
    # is busy stays set until the next check of the durable outbox.
    result = await run_in_threadpool(operation, *args)
    if _mail_wakeup is not None:
        _mail_wakeup.set()
    return result


def smtp_identity():
    """Use the configured public name for EHLO, without looking up a container ID."""
    name = urlsplit(BASE).hostname or "localhost"
    try:
        address = ipaddress.ip_address(name)
    except ValueError:
        return name.encode("idna").decode("ascii")
    return f"[IPv6:{address}]" if address.version == 6 else f"[{address}]"


def send_one_mail():
    """Process one due row, returning the delay before checking for more."""
    if not os.getenv("SMTP_HOST"):
        return MAIL_IDLE_SECONDS
    identity_match = "id=? AND user_id=? AND recipient=? AND purpose=? AND token=? AND login_challenge IS ?"
    with db() as c:
        row = c.execute("SELECT * FROM mail_outbox ORDER BY next_at,id LIMIT 1").fetchone()
        if not row:
            return MAIL_IDLE_SECONDS
        delay = row["next_at"] - now()
        if delay > 0:
            return min(delay, MAIL_IDLE_SECONDS)
        identity = tuple(row[key] for key in ("id","user_id","recipient","purpose","token","login_challenge"))
        if not outbox_is_current(c,row):
            c.execute("DELETE FROM mail_outbox WHERE "+identity_match,identity)
            return 0
    msg = build_account_message(row)
    try:
        mode = os.getenv("SMTP_SECURITY","starttls").lower()
        host = os.environ["SMTP_HOST"]
        port = int(os.getenv("SMTP_PORT", "465" if mode=="ssl" else "587"))
        context = ssl.create_default_context()
        settings = {"timeout":12,"local_hostname":smtp_identity()}
        conn = (smtplib.SMTP_SSL(host,port,context=context,**settings) if mode=="ssl"
                else smtplib.SMTP(host,port,**settings))
        with conn:
            if mode=="starttls":
                conn.starttls(context=context)
            if os.getenv("SMTP_USER"):
                conn.login(os.environ["SMTP_USER"],secret_setting("SMTP_PASSWORD"))
            conn.ehlo_or_helo_if_needed()
            # SMTP setup can outlive a challenge or overlap a newer request.
            with db() as c:
                if not outbox_is_current(c,row):
                    c.execute("DELETE FROM mail_outbox WHERE "+identity_match,identity)
                    return 0
            conn.send_message(msg)
    except (OSError,smtplib.SMTPException,ValueError):
        with db() as c:
            retry_at = now()+min(1800,15*2**min(8,row["attempts"]))
            c.execute("UPDATE mail_outbox SET attempts=attempts+1,next_at=? WHERE "+identity_match,(retry_at,*identity))
        return 0
    with db() as c:
        c.execute("DELETE FROM mail_outbox WHERE "+identity_match,identity)
    return 0


@router.get("/register")
@router.get("/forgot-password")
@router.get("/reset-password")
@router.get("/verify-email")
@router.get("/resend-verification")
def account_page(request: Request):
    if request.url.path == "/register" and not siteinfo.registration():
        raise HTTPException(403, "本站由管理员创建账号")
    return page(request,request.url.path[1:])


@router.get("/login")
@router.get("/admin/login")
def login_page(request: Request):
    admin_only = request.url.path == "/admin/login"
    user = get_user(request)
    pending = None if user else get_setup_user(request)
    account = user or pending
    if account:
        if admin_only and account["role"] != "admin":
            raise HTTPException(403, "需要管理员权限")
        target = login_destination(request.query_params.get("next"), account["role"], admin_only=admin_only)
        return RedirectResponse(setup_destination(target) if pending else target, status_code=303)
    return page(request, "admin-login" if admin_only else "login")


@router.post("/api/auth/register")
@router.post("/api/auth/forgot-password")
@router.post("/api/auth/resend")
async def account_mail(request: Request):
    return await enqueue_mail(request_account_mail,request,await body(request))


def request_account_mail(request, values):
    if request.url.path.endswith("/register") and not siteinfo.registration():
        raise HTTPException(403, "本站由管理员创建账号")
    email = email_value(values.get("email"))
    action = request.url.path.rsplit("/",1)[-1]
    limit(action+client_ip(request),24,3600)
    limit(action+email,4,900)
    if not os.getenv("SMTP_HOST"):
        raise HTTPException(503,"邮件服务尚未配置，请联系管理员")
    pw = password_hash(password_value(values.get("password"))) if action=="register" else None
    with db() as c:
        c.execute("BEGIN IMMEDIATE")
        user = c.execute("SELECT * FROM users WHERE email=?",(email,)).fetchone()
        if action=="register" and not user:
            c.execute("INSERT INTO users(email,password,quota,created_at) VALUES(?,?,?,?)",(email,pw,USER_QUOTA,now()))
            user=c.execute("SELECT * FROM users WHERE email=?",(email,)).fetchone()
        if user and not user["disabled"]:
            if action in {"register","resend"} and not user["verified"]:
                # Resend is explicit. Repeated registration never changes a pending account password.
                if action=="resend" or not c.execute("SELECT 1 FROM email_tokens WHERE user_id=? AND purpose='verify' AND expires>?",(user["id"],now())).fetchone():
                    issue_mail(c,user,"verify")
            elif action=="forgot-password" and user["verified"]:
                issue_mail(c,user,"reset")
    return {"message":"如果此邮箱符合条件，邮件将送达，请也检查垃圾邮件。"}


@router.post("/api/profile/email")
async def update_email(request: Request):
    return await enqueue_mail(request_email_change,request,await body(request))


def request_email_change(request, values):
    user=require_user(request)
    email=email_value(values.get("new_email"))
    password=values.get("current_password")
    if not isinstance(password,str) or not password or len(password)>200:
        raise HTTPException(422,"请输入当前密码")
    limit("email-change:"+str(user["id"]),8,900)
    if not password_ok(password,user["password"]):
        raise HTTPException(403,"当前密码不正确")
    if email==user["email"]:
        raise HTTPException(422,"请输入与当前邮箱不同的新地址")
    if not os.getenv("SMTP_HOST"):
        raise HTTPException(503,"邮件服务尚未配置，请联系管理员")
    token=digest(request.cookies.get(COOKIE,""))
    with db() as c:
        c.execute("BEGIN IMMEDIATE")
        current=c.execute("""SELECT u.id,u.email FROM users u JOIN web_sessions s ON s.user_id=u.id
            WHERE s.token=? AND s.expires>? AND u.id=? AND u.disabled=0 AND u.verified=1
              AND u.email=? AND u.password=?""",(token,now(),user["id"],user["email"],user["password"])).fetchone()
        if not current:
            raise HTTPException(401,"账号信息已更新，请重新登录")
        if c.execute("SELECT 1 FROM users WHERE email=?",(email,)).fetchone():
            raise HTTPException(409,"该邮箱已被使用")
        issue_mail(c,current,"change-email",recipient=email)
    return {"message":"验证邮件已发送至新邮箱，确认后可用新邮箱登录。"}


@router.post("/api/auth/verify")
@router.post("/api/auth/reset")
async def account_token(request: Request):
    return await run_in_threadpool(redeem_account_mail,request,await body(request))


def redeem_account_mail(request,values):
    resetting=request.url.path.endswith("/reset")
    raw=str(values.get("token",""))
    limit("mail-token"+client_ip(request),40,900)
    newpw=password_hash(password_value(values.get("password"))) if resetting else None
    with db() as c:
        c.execute("BEGIN IMMEDIATE")
        row=c.execute("""SELECT t.user_id,t.purpose,u.email,e.email AS new_email
            FROM email_tokens t JOIN users u ON u.id=t.user_id
            LEFT JOIN email_change_targets e ON e.hash=t.hash
            WHERE t.hash=? AND t.expires>? AND u.disabled=0""",(digest(raw),now())).fetchone()
        allowed=("reset",) if resetting else ("verify","change-email")
        if not row or row["purpose"] not in allowed:
            raise HTTPException(400,"链接已过期或已使用，请重新申请")
        uid=row["user_id"]
        email=row["email"]
        if newpw:
            c.execute("UPDATE users SET password=? WHERE id=?",(newpw,uid))
        elif row["purpose"]=="change-email":
            email=row["new_email"]
            if not email:
                raise HTTPException(400,"链接已失效，请重新申请")
            if c.execute("SELECT 1 FROM users WHERE email=? AND id<>?",(email,uid)).fetchone():
                raise HTTPException(409,"该邮箱已被使用，请在个人资料中更换其他地址")
            c.execute("UPDATE users SET email=?,verified=1 WHERE id=?",(email,uid))
        else:
            c.execute("UPDATE users SET verified=1 WHERE id=?",(uid,))
        if newpw or row["purpose"]=="change-email":
            c.execute("DELETE FROM web_sessions WHERE user_id=?",(uid,))
            c.execute("DELETE FROM email_tokens WHERE user_id=?",(uid,))
            c.execute("DELETE FROM mail_outbox WHERE user_id=?",(uid,))
        else:
            c.execute("DELETE FROM email_tokens WHERE user_id=? AND purpose='verify'",(uid,))
            c.execute("DELETE FROM mail_outbox WHERE user_id=? AND purpose='verify'",(uid,))
    return {"message":"操作成功，请登录。","redirect":"/login","email":email}


@router.post("/api/auth/login")
@router.post("/api/auth/admin-login")
async def login(request: Request):
    values=await body(request)
    return await run_in_threadpool(authenticate,request,values)


def login_destination(raw, role, *, admin_only=False):
    target = safe_next(raw, fallback="/admin" if role == "admin" else "/library")
    path = urlsplit(unquote(target)).path
    admin_target = path == "/admin" or path.startswith("/admin/")
    if admin_only and not admin_target:
        return "/admin"
    if role != "admin" and admin_target:
        return "/library"
    return target


def record_login(conn, user, identifier, ip, region):
    stamp = now()
    conn.execute("INSERT INTO login_audit(email,ok,ip,region,at) VALUES(?,?,?,?,?)",
                 (identifier,int(user is not None),ip,region,stamp))
    if user is None:
        return None
    token = secrets.token_urlsafe(32)
    setup = not user["profile_completed"]
    conn.execute("INSERT INTO web_sessions VALUES(?,?,?)",
                 (("setup:" if setup else "")+digest(token),user["id"],stamp+(1800 if setup else 7*86400)))
    return token, setup, user["role"]


def login_result(session, target, *, admin_only):
    token, setup, role = session
    destination = login_destination(target, role, admin_only=admin_only)
    return session_response(token, setup_destination(destination) if setup else destination, setup=setup)


def authenticate(request, values):
    # Keep the original email field working for existing clients.
    identifier = values.get("identifier", values.get("email", ""))
    if not isinstance(identifier, str) or not identifier.strip() or len(identifier) > 254:
        raise HTTPException(422, "请输入用户名或邮箱")
    if "@" in identifier:
        column, lookup = "email", email_value(identifier)
    else:
        column, lookup = "username_key", normalize_username(identifier)[1]
    password=values.get("password","")
    if not isinstance(password,str) or len(password)>200:
        raise HTTPException(400,"密码格式无效")
    ip=client_ip(request)
    limit("login"+ip,120,900)
    with db() as c:
        user=c.execute(f"SELECT id,password,email FROM users WHERE {column}=?",(lookup,)).fetchone()
    limit("login:"+ip+(":"+str(user["id"]) if user else ":unknown:"+lookup),15,900)
    matched=password_ok(password,user["password"] if user else DUMMY_HASH)
    region=locate(ip)
    scope = "admin" if request.url.path == "/api/auth/admin-login" else "user"
    with db() as c:
        c.execute("BEGIN IMMEDIATE")
        # Recheck credentials after hashing so an in-flight login cannot undo
        # a password change, rename or account suspension on another device.
        current=None
        if matched and user:
            current=c.execute(f"""SELECT id,email,profile_completed,role FROM users
                WHERE id=? AND password=? AND {column}=? AND verified=1 AND disabled=0 AND (?='user' OR role='admin')""",
                (user["id"],user["password"],lookup,scope)).fetchone()
        found = current if current else user
        session = record_login(c, current, found["email"] if found else lookup, ip, region)
    if session is None:
        raise HTTPException(401,"登录失败，请检查用户名或邮箱、密码及邮箱验证状态")
    return login_result(session, values.get("next"), admin_only=scope=="admin")


def code_scope(values):
    scope = values.get("scope", "user")
    if scope not in ("user","admin"):
        raise HTTPException(422, "登录入口无效")
    return scope


@router.post("/api/auth/login-code/request")
async def send_login_code(request: Request):
    return await enqueue_mail(request_login_code,request,await body(request))


def request_login_code(request, values):
    email = email_value(values.get("email"))
    scope = code_scope(values)
    limit("code-request-ip:"+client_ip(request),30,900)
    limit("code-request-email:"+email,8,900)
    if not os.getenv("SMTP_HOST"):
        raise HTTPException(503, "邮件服务尚未配置，请联系管理员")
    generic = {"message":"如该邮箱已验证且账号可用，登录验证码将发送至邮箱。", "retry_after":60}
    with db() as conn:
        conn.execute("BEGIN IMMEDIATE")
        stamp = now()
        cooldown = digest("code-cooldown:"+scope+":"+email)
        sent = conn.execute("SELECT expires FROM auth_limits WHERE key=?", (cooldown,)).fetchone()
        if sent and sent["expires"] > stamp:
            return generic
        conn.execute("INSERT OR REPLACE INTO auth_limits VALUES(?,1,?)", (cooldown,stamp+60))
        user = conn.execute("""SELECT id,email FROM users WHERE email=? AND verified=1 AND disabled=0
                             AND (?='user' OR role='admin')""", (email,scope)).fetchone()
        if user:
            code, nonce, proof = fresh_email_code(conn,user["id"])
            conn.execute("DELETE FROM login_codes WHERE user_id=? AND scope=?", (user["id"],scope))
            conn.execute("""INSERT INTO login_codes(user_id,scope,recipient,nonce,proof,expires)
                VALUES(?,?,?,?,?,?)""", (user["id"],scope,user["email"],nonce,proof,stamp+LOGIN_CODE_LIFETIME))
            conn.execute("""INSERT INTO mail_outbox(user_id,recipient,purpose,token,next_at,login_challenge)
                VALUES(?,?,'login-code',?,?,?)""", (user["id"],user["email"],code,stamp,nonce))
    return generic


@router.post("/api/auth/login-code")
async def login_with_code(request: Request):
    return await run_in_threadpool(redeem_login_code,request,await body(request))


def redeem_login_code(request, values):
    email = email_value(values.get("email"))
    scope = code_scope(values)
    code = values.get("code")
    ip = client_ip(request)
    limit("code-login-ip:"+ip,90,900)
    limit("code-login-pair:"+ip+":"+email,18,900)
    region = locate(ip)
    with db() as conn:
        conn.execute("BEGIN IMMEDIATE")
        challenge = conn.execute("""SELECT u.id,u.profile_completed,u.role,k.nonce,k.proof,k.attempts
            FROM users u JOIN login_codes k ON k.user_id=u.id AND k.recipient=u.email
            WHERE u.email=? AND k.scope=? AND u.verified=1 AND u.disabled=0 AND (?='user' OR u.role='admin')
            AND k.expires>? AND k.attempts<?""", (email,scope,scope,now(),LOGIN_CODE_ATTEMPTS)).fetchone()
        matched = bool(challenge and isinstance(code,str) and re.fullmatch("[0-9]{6}",code)
                       and secrets.compare_digest(code_proof(challenge["nonce"],code),challenge["proof"]))
        if challenge:
            if matched or challenge["attempts"]+1 >= LOGIN_CODE_ATTEMPTS:
                conn.execute("DELETE FROM login_codes WHERE nonce=?", (challenge["nonce"],))
            else:
                conn.execute("UPDATE login_codes SET attempts=attempts+1 WHERE nonce=?", (challenge["nonce"],))
        session = record_login(conn, challenge if matched else None, email, ip, region)
    if session is None:
        raise HTTPException(401, "验证码无效或已过期，请重新获取")
    return login_result(session, values.get("next"), admin_only=scope=="admin")


@router.post("/logout")
@router.post("/api/auth/logout")
def logout(request: Request):
    with db() as c:
        c.execute("DELETE FROM web_sessions WHERE token IN (?,?)",
                  (digest(request.cookies.get(COOKIE,"")),"setup:"+digest(request.cookies.get(SETUP_COOKIE,""))))
    response=RedirectResponse("/login",status_code=303) if request.url.path=="/logout" else JSONResponse({"redirect":"/login"})
    response.delete_cookie(COOKIE,path="/")
    response.delete_cookie(SETUP_COOKIE,path="/")
    return response


def notify_queue():
    # Conversion still polls periodically when the broker is restarting.
    try:
        from renderer.wakeup import notify
        notify(DATA/".queue-wake")
    except (ImportError, OSError):
        pass


def owner_deck(c, user, ident):
    row=c.execute("SELECT * FROM decks WHERE id=? AND owner_id=?",(ident,user["id"])).fetchone()
    if not row:
        raise HTTPException(404,"文件不存在")
    return row


def read_manifest(ident):
    try:
        doc,_=read_render(DECKS/ident/"render"/"manifest.json")
        if isinstance(doc["slides"],list):
            return doc
    except (OSError,KeyError,ValueError,TypeError):
        pass
    raise HTTPException(409,"幻灯片预览尚未就绪")


def slide_path(ident, slide):
    base=(DECKS/ident/"render").resolve()
    path=(base/slide["image"]).resolve()
    if base not in path.parents or path.suffix.lower()!=".png" or not path.is_file():
        raise HTTPException(409,"预览素材不可用")
    return path


def thumbnail_path(ident, slide):
    relative = slide.get("thumb")
    if not isinstance(relative,str) or not re.fullmatch(r"thumbs/[1-9][0-9]*\.webp", relative):
        return None
    root = (DECKS/ident/"render").resolve()
    candidate = (root/relative).resolve()
    if root in candidate.parents and candidate.is_file():
        return candidate
    return None


def link_or_copy(source, target):
    try:
        os.link(source, target)
    except OSError as exc:
        if exc.errno != errno.EXDEV:
            raise
        shutil.copyfile(source, target)


@contextmanager
def deck_lock(ident):
    root=DATA/".decklocks"
    root.mkdir(exist_ok=True)
    with (root/ident).open("a+b") as f:
        try:
            fcntl.flock(f,fcntl.LOCK_EX|fcntl.LOCK_NB)
        except BlockingIOError:
            raise HTTPException(409,"文件正在处理，稍后再试")
        yield


def disk_usage():
    return storage_totals(DATA)[0]


def retire(c, deck):
    """Hide records in transaction before disposal. Maintenance also removes crash leftovers."""
    c.execute("DELETE FROM decks WHERE id=?", (deck,))


def cleanup_dirs(paths):
    for p in paths:
        if p.is_dir():
            shutil.rmtree(p,ignore_errors=True)


@contextmanager
def storage_budget():
    with (DATA/".storage-budget").open("a+b") as budget:
        fcntl.flock(budget,fcntl.LOCK_EX)
        yield


def reserve_upload(user,ident,size,replaces):
    temporary = ident.startswith("t_")
    with storage_budget():
        # Rendering and upload promotion use this same budget lock. The NAS-wide
        # scan must finish before taking SQLite's single writer slot.
        with db() as c:
            reservations = active_uploads(c, now())
        used, pending = storage_totals(DATA, reservations)
        free = shutil.disk_usage(DATA).free
        with db() as c:
            c.execute("BEGIN IMMEDIATE")
            u=c.execute("SELECT quota FROM users WHERE id=? AND disabled=0",(user["id"],)).fetchone()
            if not u:
                raise HTTPException(403,"账号已停用")
            previous=owner_deck(c,user,replaces) if replaces else None
            c.execute("DELETE FROM upload_reservations WHERE expires<=?",(now(),))
            if temporary:
                count = c.execute("""SELECT (SELECT count(*) FROM cast_uploads WHERE owner_id=? AND expires>?) +
                    (SELECT count(*) FROM upload_reservations WHERE user_id=? AND substr(id,1,2)='t_')""",
                    (user["id"],now(),user["id"])).fetchone()[0]
                if count >= 2:
                    raise HTTPException(409,"最多同时准备两份临时文稿，请先结束或取消之前的放映")
            else:
                mine=c.execute("SELECT COALESCE(sum(size),0) FROM decks WHERE owner_id=?",(user["id"],)).fetchone()[0]
                in_progress=c.execute("SELECT COALESCE(sum(size),0) FROM upload_reservations WHERE user_id=? AND substr(id,1,2)<>'t_'",(user["id"],)).fetchone()[0]
                if mine+in_progress+size>u["quota"]:
                    raise HTTPException(413,"个人容量不足，请清理文件或联系管理员扩容")
            projected=used+pending+size
            if projected>SITE_QUOTA or size+pending>free:
                raise HTTPException(507,"站点可用空间不足，已暂停新上传")
            c.execute("INSERT INTO upload_reservations VALUES(?,?,?,?)",(ident,user["id"],size,now()+4*3600))
        return projected>=SITE_QUOTA*.9, previous


def finish_upload(user, ident, size, ext, title, previous):
    temp = DATA/".uploads"/ident
    temporary = ident.startswith("t_")
    target = (DATA/".cast" if temporary else DECKS)/ident
    if temporary:
        target.parent.mkdir(exist_ok=True)
    with (temp/("original."+ext)).open("rb") as f:
        header=f.read(1024)
    valid={"pptx":header.startswith(b"PK\x03\x04"),"ppt":header.startswith(bytes.fromhex("D0CF11E0A1B11AE1")),"pdf":b"%PDF-" in header}
    if not valid[ext]:
        raise HTTPException(422,"文件内容与扩展名不符")
    companion = temp/"original.pdf"
    paired = ext == "pptx" and companion.is_file()
    if paired:
        with companion.open("rb") as f:
            if not f.read(1024).removeprefix(b"\xef\xbb\xbf").lstrip().startswith(b"%PDF-"):
                raise HTTPException(422,"放映画面不是有效的 PDF，请重新导出")
        pdf_bytes = companion.stat().st_size
    with storage_budget():
        # The queue only sees the deck after commit. Renaming before the write
        # transaction also keeps slow filesystem metadata out of the DB lock.
        temp.rename(target)
        with db() as c:
            c.execute("BEGIN IMMEDIATE")
            reservation=c.execute("SELECT r.id FROM upload_reservations r JOIN users u ON r.user_id=u.id WHERE r.id=? AND r.user_id=? AND u.disabled=0",
                                  (ident,user["id"])).fetchone()
            if not reservation:
                raise HTTPException(409,"本次上传已失效")
            family=ident
            if previous:
                owner_deck(c,user,previous["id"])
                title=previous["title"]
                family=previous["family"] or previous["id"]
            if temporary:
                c.execute("""INSERT INTO cast_uploads(id,owner_id,title,ext,size,status,created_at,updated_at,expires)
                    VALUES(?,?,?,?,?,'queued',?,?,?)""",(ident,user["id"],title,ext,size,now(),now(),now()+900))
            else:
                c.execute("INSERT INTO decks(id,owner_id,title,ext,size,status,created_at,updated_at,family) VALUES(?,?,?,?,?,'queued',?,?,?)",
                          (ident,user["id"],title,ext,size,now(),now(),family))
                if paired:
                    c.execute("INSERT INTO deck_preferences(deck_id,pdf_bytes) VALUES(?,?)",(ident,pdf_bytes))
            c.execute("DELETE FROM upload_reservations WHERE id=?",(ident,))
    notify_queue()


def discard_upload(ident):
    temporary = ident.startswith("t_")
    with storage_budget():
        # Cancellation can arrive just as the worker commits. Never remove the
        # original of a registered deck, even when its HTTP response was lost.
        with db() as c:
            table = "cast_uploads" if temporary else "decks"
            if c.execute(f"SELECT 1 FROM {table} WHERE id=?",(ident,)).fetchone():
                return
            c.execute("DELETE FROM upload_reservations WHERE id=?",(ident,))
        cleanup_dirs((DATA/".uploads"/ident,(DATA/".cast" if temporary else DECKS)/ident))


@router.post("/api/decks")
async def upload(request: Request, filename: str, size: int, replaces: str = ""):
    return await stream_upload(request, filename, size, replaces)


@router.post("/api/decks/paired")
async def paired_upload(request: Request, filename: str, size: int, pdf_size: int, replaces: str = ""):
    return await stream_upload(request, filename, size, replaces, pdf_size=pdf_size)


async def stream_upload(request, filename, size, replaces="", *, temporary=False, pdf_size=None):
    user=await run_in_threadpool(require_user,request)
    clean=filename.replace("\\","/").rsplit("/",1)[-1].strip()
    ext=Path(clean).suffix.lower().lstrip(".")
    if pdf_size is not None and (ext != "pptx" or not 0 < pdf_size < size <= UPLOAD_MAX):
        raise HTTPException(422,"双文件需同时选择 PPTX 和 PDF，合计不超过 250 MB")
    if ext not in {"pptx","ppt","pdf"} or not 1<=size<=UPLOAD_MAX:
        raise HTTPException(422,"仅支持 PPTX、PPT、PDF，单文件最大 250 MB")
    if any(ord(ch)<32 for ch in clean):
        raise HTTPException(422,"文件名无效")
    if request.headers.get("content-length") and request.headers.get("content-length")!=str(size):
        raise HTTPException(400,"上传大小不匹配")
    ident=("t_" if temporary else "")+uuid.uuid4().hex
    title=Path(clean).stem.strip()[:180] or "未命名演示"
    temp=DATA/".uploads"/ident
    try:
        near_limit,previous=await run_in_threadpool(reserve_upload,user,ident,size,replaces)
    except HTTPException as exc:
        if exc.status_code!=507:
            raise
        await run_in_threadpool(housekeeping)
        near_limit,previous=await run_in_threadpool(reserve_upload,user,ident,size,replaces)
    success=False
    try:
        if near_limit:
            await run_in_threadpool(housekeeping)
        await run_in_threadpool(temp.mkdir,parents=True,exist_ok=False)
        # One reservation, one request and one atomic promotion. Split on a
        # byte boundary even when a proxy coalesces the two parts in a chunk.
        primary = size - (pdf_size or 0)
        received = 0
        async with AsyncExitStack() as stack:
            first = await stack.enter_async_context(await anyio.open_file(temp/("original."+ext),"xb"))
            if pdf_size:
                second = await stack.enter_async_context(await anyio.open_file(temp/"original.pdf","xb"))
            async for chunk in request.stream():
                if received + len(chunk) > size:
                    raise HTTPException(413,"文件超过申报大小")
                stop = min(len(chunk), max(0, primary - received))
                if stop:
                    await first.write(chunk[:stop])
                if stop < len(chunk):
                    await second.write(chunk[stop:])
                received += len(chunk)
        if received!=size:
            raise HTTPException(400,"上传中断，请重新选择文件")
        await run_in_threadpool(finish_upload,user,ident,size,ext,title,previous)
        success=True
    except ClientDisconnect:
        raise HTTPException(400,"上传中断，请重新选择文件")
    finally:
        if not success:
            with anyio.CancelScope(shield=True):
                await run_in_threadpool(discard_upload,ident)
    return {"id":ident,"temporary":True} if temporary else {"id":ident,"redirect":"/decks/"+ident}


@router.get("/")
def home(request: Request):
    user = get_user(request)
    if user:
        return RedirectResponse(login_destination(None,user["role"]),status_code=302)
    pending = get_setup_user(request)
    if pending:
        return RedirectResponse(setup_destination(login_destination(None,pending["role"])),status_code=302)
    return RedirectResponse("/gallery",status_code=302)


@router.get("/app")
def app_download(request: Request):
    return page(request, "app")


@router.get("/api/instance")
def instance():
    return siteinfo.describe()


@router.get("/about")
@router.get("/app/connect")
def about(request: Request):
    return page(request, "about", site_url=BASE)


@router.get("/about/{name}")
def license_document(name: str):
    files = {"license": "LICENSE", "notice": "NOTICE", "credits": "THIRD_PARTY_NOTICES.md"}
    if name not in files:
        raise HTTPException(404)
    return FileResponse(Path(__file__).with_name(files[name]), media_type="text/plain",
                        headers={"Content-Security-Policy":"default-src 'none'; sandbox"})


@router.get("/guide")
def guide(request: Request):
    return page(request, "guide")


LIBRARY_FILTERS = {
    "all": ("全部状态","1"),
    "ready": ("可放映","v.status='ready'"),
    "busy": ("转换中","v.status IN ('queued','processing')"),
    "failed": ("转换失败","v.status='failed'"),
    "approved": ("已公开","pub.state='approved'"),
}


def recent_room(c, uid, deck=None):
    """Offer the most recent private presentation, without resurfacing an older
    abandoned room after the user has explicitly finished a more recent one."""
    args = (uid,now()-7*86400)
    by_deck = ""
    if deck:
        by_deck = " AND r.deck_id=?"
        args += (deck,)
    row=c.execute("""SELECT r.id,r.deck_id,r.created,r.ended,d.title,d.status,
                      json_extract(r.state,'$.page') AS page,
                      json_extract(r.state,'$.timing.since') AS running_since
                     FROM rooms r JOIN decks d ON d.id=r.deck_id AND d.owner_id=r.owner_id
                     WHERE r.owner_id=? AND r.created>=? AND r.id NOT GLOB 'practice_*'""" + by_deck +
                  " ORDER BY r.created DESC,r.rowid DESC LIMIT 1",args).fetchone()
    if not row or row["ended"] is not None or row["status"]!="ready":
        return None
    try:
        slides=read_manifest(row["deck_id"])["slides"]
        visible=[i for i,s in enumerate(slides) if not s.get("hidden")]
        position=visible.index(row["page"])+1
    except (HTTPException,ValueError):
        return None
    since=row["running_since"]
    return dict(id=row["id"],deck=row["deck_id"],title=row["title"],created=row["created"],
                position=position,total=len(visible),long_run=isinstance(since,int) and now()*1000-since>12*3600000)


@router.get("/library")
def library(request: Request,q: str="", p: int=1, status: str="all"):
    user=get_user(request)
    if not user:
        if get_setup_user(request):
            return RedirectResponse(setup_destination(page_link(request)),status_code=303)
        return RedirectResponse("/login?"+urlencode({"next":page_link(request)}),status_code=302)
    p = min(1000000,max(1,p))
    q=q.strip()[:180]
    if status not in LIBRARY_FILTERS:
        status="all"
    with db() as c:
        rows=c.execute("""WITH versions AS (SELECT d.*, row_number() OVER (
            PARTITION BY coalesce(nullif(family,''),id) ORDER BY created_at DESC,rowid DESC
            ) AS version_rank FROM decks d WHERE d.owner_id=?)
            SELECT v.*,pub.state AS publication,coalesce(pref.pdf_bytes,0) AS paired,
                   count(*) OVER () AS matched FROM versions v
            LEFT JOIN deck_preferences pref ON pref.deck_id=v.id
            LEFT JOIN publications pub ON v.id=pub.deck_id
            WHERE version_rank=1 AND instr(lower(v.title),lower(?))>0 AND """+LIBRARY_FILTERS[status][1]+"""
            ORDER BY v.created_at DESC,v.id DESC LIMIT ? OFFSET ?""",(user["id"],q,PAGE_SIZE+1,(p-1)*PAGE_SIZE)).fetchall()
        usage=c.execute("SELECT COALESCE(sum(size),0) FROM decks WHERE owner_id=?",(user["id"],)).fetchone()[0]
        resume=recent_room(c,user["id"]) if not q and p==1 and status=="all" and rows else None
    return page(request,"library",decks=rows[:PAGE_SIZE],usage=usage,q=q,current_page=p,has_more=len(rows)>PAGE_SIZE,
                filters=LIBRARY_FILTERS,status_filter=status,resume=resume,matched=rows[0]["matched"] if rows else 0)


@router.get("/api/decks/{ident}/status")
def deck_status(request: Request,ident: str):
    user=require_user(request)
    with db() as c:
        row=owner_deck(c,user,ident)
    return {"status":row["status"],"label":STATES.get(row["status"],row["status"])}


@router.get("/api/decks/status")
def deck_statuses(request: Request, ids: str = ""):
    user = require_user(request)
    if not ids:
        return JSONResponse({"decks":[]}, headers=private_headers())
    max_id_length = 128
    if len(ids) > PAGE_SIZE * (max_id_length + 1) - 1:
        raise HTTPException(422, "文件状态查询过长")
    requested = ids.split(",", PAGE_SIZE)
    if len(requested) > PAGE_SIZE:
        raise HTTPException(422, f"一次最多查询 {PAGE_SIZE} 个文件")
    if any(not ident or len(ident) > max_id_length for ident in requested):
        raise HTTPException(422, "文件编号无效")
    unique = list(dict.fromkeys(requested))
    values = ",".join(f"({position},?)" for position in range(len(unique)))
    with db() as conn:
        # Start with the small request list so SQLite probes the deck primary key for each ID.
        rows = conn.execute(f"""WITH wanted(position,id) AS (VALUES {values})
            SELECT d.id,d.status FROM wanted CROSS JOIN decks d ON d.id=wanted.id
            WHERE d.owner_id=? ORDER BY wanted.position""", (*unique,user["id"])).fetchall()
    return JSONResponse({"decks":[{"id":r["id"],"status":r["status"],"label":STATES.get(r["status"],r["status"])}
                                 for r in rows]}, headers=private_headers())


@router.get("/decks/{ident}")
def detail(request: Request,ident: str):
    user=require_user(request)
    with db() as c:
        deck=owner_deck(c,user,ident)
        paired=c.execute("SELECT 1 FROM deck_preferences WHERE deck_id=? AND pdf_bytes>0",(ident,)).fetchone()
        pub=c.execute("""SELECT p.*, EXISTS(SELECT 1 FROM publication_notes WHERE publication_id=p.id) AS has_notes
                         FROM publications p WHERE deck_id=?""",(ident,)).fetchone()
        versions=c.execute("SELECT id,created_at,status FROM decks WHERE owner_id=? AND coalesce(nullif(family,''),id)=? ORDER BY created_at DESC,rowid DESC",
                           (user["id"],deck["family"] or ident)).fetchall()
        resume=recent_room(c,user["id"],ident) if deck["status"]=="ready" else None
    doc=read_manifest(ident) if deck["status"]=="ready" else {"slides":[]}
    slides = []
    visible = []
    for number, item in enumerate(doc["slides"], 1):
        slides.append({
            "n": number, "title": item.get("title") or "", "notes": item.get("notes") or "",
            "hidden": bool(item.get("hidden")), "warnings": item.get("warnings") or [], "thumb":bool(item.get("thumb")),
        })
        if not item.get("hidden"):
            visible.append({"n":number})
    note_count = sum(bool(s["notes"].strip()) for s in slides if not s["hidden"])
    return page(request,"deck",deck=deck,paired=bool(paired),pub=pub,slides=slides,visible=visible,versions=versions,note_count=note_count,resume=resume)


@router.get("/api/decks/{ident}/original")
def original(request: Request,ident: str):
    with db() as c:
        deck=owner_deck(c,require_user(request),ident)
    return FileResponse(DECKS/ident/("original."+deck["ext"]),filename=deck["title"]+"."+deck["ext"],headers=private_headers())


@router.get("/api/decks/{ident}/companion")
def companion(request: Request, ident: str):
    with db() as c:
        deck=owner_deck(c,require_user(request),ident)
        paired=c.execute("SELECT 1 FROM deck_preferences WHERE deck_id=? AND pdf_bytes>0",(ident,)).fetchone()
    path=DECKS/ident/"original.pdf"
    if not paired or not path.is_file():
        raise HTTPException(404,"这份文稿没有配套 PDF")
    return FileResponse(path,filename=deck["title"]+".pdf",headers=private_headers())


@router.get("/api/decks/{ident}/preview/{number}")
def preview(request: Request,ident: str,number: int,thumbnail: bool=False):
    with db() as c:
        owner_deck(c,require_user(request),ident)
    slides=read_manifest(ident)["slides"]
    if not 1<=number<=len(slides):
        raise HTTPException(404)
    if thumbnail:
        thumb=thumbnail_path(ident,slides[number-1])
        if not thumb:
            raise HTTPException(404)
        return FileResponse(thumb,media_type="image/webp",headers=private_headers())
    return FileResponse(slide_path(ident,slides[number-1]),media_type="image/png",headers=private_headers())


@router.get("/api/decks/{ident}/cover")
def private_cover(request: Request, ident: str):
    with db() as c:
        owner_deck(c,require_user(request),ident)
    slides = read_manifest(ident)["slides"]
    if not slides:
        raise HTTPException(404)
    first = next((s for s in slides if not s.get("hidden")), slides[0])
    thumb = thumbnail_path(ident,first)
    return FileResponse(thumb or slide_path(ident,first),
                        media_type="image/webp" if thumb else "image/png",headers=private_headers())


@router.post("/api/decks/{ident}/rename")
def rename(request: Request,ident: str,v: dict = Depends(body)):
    title=v.get("title")
    title=title.strip() if isinstance(title,str) else ""
    if not 1<=len(title)<=180:
        raise HTTPException(422,"标题需为 1 至 180 个字符")
    with db() as c:
        owner_deck(c,require_user(request),ident)
        c.execute("UPDATE decks SET title=?,updated_at=? WHERE id=?",(title,now(),ident))
    return {"redirect":"/decks/"+ident}


@router.post("/api/decks/{ident}/retry")
def retry(request: Request,ident: str):
    with db() as c:
        deck=owner_deck(c,require_user(request),ident)
        if deck["status"]!="failed" or not c.execute("UPDATE decks SET status='queued',error='',updated_at=? WHERE id=? AND status='failed'",(now(),ident)).rowcount:
            raise HTTPException(409,"当前文件无需重试")
    notify_queue()
    return {"redirect":"/decks/"+ident}


@router.delete("/api/decks/{ident}")
def delete_deck(request: Request,ident: str):
    user=require_user(request)
    if not PUBLIC_ID.fullmatch(ident):
        raise HTTPException(404)
    with deck_lock(ident),db() as c:
        c.execute("BEGIN IMMEDIATE")
        owner_deck(c,user,ident)
        pub=c.execute("SELECT id FROM publications WHERE deck_id=?",(ident,)).fetchone()
        retire(c,ident)
    cleanup_dirs([DECKS/ident]+([PUBLIC/pub["id"]] if pub else []))
    return {"redirect":"/library"}


@router.post("/api/decks/{ident}/publish")
def publish(request: Request,ident: str, options: dict | None = None):
    user=require_user(request)
    if not siteinfo.gallery():
        raise HTTPException(403, "本站未开放公共作品")
    include_notes = (options or {}).get("include_notes", False)
    if type(include_notes) is not bool:
        raise HTTPException(422, "请选择是否公开演讲稿备注")
    if not PUBLIC_ID.fullmatch(ident):
        raise HTTPException(404)
    with db() as c:
        deck=owner_deck(c,user,ident)
    if deck["status"]!="ready":
        raise HTTPException(409,"请等待转换完成")
    with deck_lock(ident):
        with db() as c:
            owner_deck(c,user,ident)
            old=c.execute("SELECT id,state FROM publications WHERE deck_id=?",(ident,)).fetchone()
        if old and old["state"] in {"pending","approved"}:
            raise HTTPException(409,"作品已提交或已上架")
        visible=[(i,s) for i,s in enumerate(read_manifest(ident)["slides"],1) if not s.get("hidden")]
        slides=[s for _,s in visible]
        if not slides:
            raise HTTPException(422,"没有可公开的正文页")
        pubid=uuid.uuid4().hex
        destination=PUBLIC/pubid
        destination.mkdir()
        try:
            for i,(original,s) in enumerate(visible,1):
                source=slide_path(ident,s)
                # Rendered PNGs are immutable. Hard links retain the reviewed bytes without duplicating storage.
                link_or_copy(source, destination/f"{i}.png")
                if s.get("thumb")==f"thumbs/{original}.webp":
                    thumb=thumbnail_path(ident,s)
                    if thumb:
                        link_or_copy(thumb,destination/public_thumbnail(i))
            with db() as c:
                c.execute("BEGIN IMMEDIATE")
                owner_deck(c,user,ident)
                c.execute("DELETE FROM publications WHERE deck_id=?",(ident,))
                c.execute("INSERT INTO publications(id,deck_id,title,state,pages,created_at) VALUES(?,?,?,'pending',?,?)",(pubid,ident,deck["title"],len(slides),now()))
                save_public_sizes(c, pubid, [(s.get("width"),s.get("height")) for s in slides])
                if include_notes:
                    # Snapshot the same filtered order as the numbered PNGs, including gaps
                    # in the notes. Ignore any client-supplied slide text or page mapping.
                    c.executemany("INSERT INTO publication_notes(publication_id,page,notes) VALUES(?,?,?)",
                                  ((pubid,n,s["notes"]) for n,s in enumerate(slides,1)
                                   if (s.get("notes") or "").strip()))
        except BaseException:
            cleanup_dirs((destination,))
            raise
        if old:
            cleanup_dirs((PUBLIC/old["id"],))
    return {"redirect":"/decks/"+ident}


@router.post("/api/decks/{ident}/withdraw")
def withdraw(request: Request,ident: str):
    with db() as c:
        c.execute("BEGIN IMMEDIATE")
        owner_deck(c,require_user(request),ident)
        row=c.execute("SELECT id FROM publications WHERE deck_id=?",(ident,)).fetchone()
        c.execute("DELETE FROM publications WHERE deck_id=?",(ident,))
    if row:
        cleanup_dirs((PUBLIC/row["id"],))
    return {"redirect":"/decks/"+ident}


@router.get("/gallery")
def gallery(request: Request,q: str="", p: int=1):
    if not siteinfo.gallery():
        return page(request,"gallery",works=[],q="",current_page=1,has_more=False)
    p=min(1000000,max(1,p))
    q=q.strip()[:180]
    with db() as c:
        rows=c.execute("""SELECT p.*, EXISTS(SELECT 1 FROM publication_notes WHERE publication_id=p.id) AS has_notes
          FROM publications p JOIN decks d ON d.id=p.deck_id JOIN users u ON u.id=d.owner_id
          WHERE p.state='approved' AND u.disabled=0 AND instr(lower(p.title),lower(?))>0
          ORDER BY p.created_at DESC,p.id DESC LIMIT ? OFFSET ?""",(q,PAGE_SIZE+1,(p-1)*PAGE_SIZE)).fetchall()
    return page(request,"gallery",works=rows[:PAGE_SIZE],q=q,current_page=p,has_more=len(rows)>PAGE_SIZE)


def publication(request,ident):
    if not siteinfo.gallery():
        raise HTTPException(404, "本站未开放公共作品")
    with db() as c:
        row=c.execute("""SELECT p.*,d.owner_id,u.disabled AS owner_disabled FROM publications p JOIN decks d ON d.id=p.deck_id
                         JOIN users u ON d.owner_id=u.id WHERE p.id=?""",(ident,)).fetchone()
    if row and row["state"]=="approved" and not row["owner_disabled"]:
        return row
    user=get_user(request)
    if not row or not user or (user["role"]!="admin" and row["owner_id"]!=user["id"]):
        raise HTTPException(404,"作品不存在或已下架")
    return row


@router.get("/gallery/{ident}")
def gallery_item(request: Request,ident: str):
    work = publication(request,ident)
    notes = publication_notes(ident)
    entries = [{"n":n, "notes":notes.get(n, "")} for n in range(1,work["pages"]+1)] if notes else None
    thumbnails=work["pages"]>1 and (PUBLIC/ident/public_thumbnail(2)).is_file()
    return page(request,"work",work=work,entries=entries,thumbnails=thumbnails)


@router.get("/gallery/{ident}/pages/{number}.png")
def gallery_image(request: Request,ident: str,number: int,thumbnail: bool=False):
    row=publication(request,ident)
    if not 1<=number<=row["pages"]:
        raise HTTPException(404)
    if thumbnail:
        thumb=PUBLIC/ident/public_thumbnail(number)
        if not thumb.is_file() or thumb.is_symlink():
            raise HTTPException(404)
        return FileResponse(thumb,media_type="image/webp",headers=private_headers())
    return FileResponse(PUBLIC/ident/f"{number}.png",media_type="image/png",headers=private_headers())


@router.get("/gallery/{ident}/cover")
def public_cover(request: Request,ident: str):
    publication(request,ident)
    directory=PUBLIC/ident
    thumb=directory/"cover.webp"
    if thumb.is_file():
        return FileResponse(thumb,media_type="image/webp",headers=private_headers())
    return FileResponse(directory/"1.png",media_type="image/png",headers=private_headers())


_storage_scan = threading.Lock()


@lru_cache(maxsize=1)
def dashboard_storage(root, time_window):
    return {"used":disk_usage(), "budget":SITE_QUOTA, "at":now()}


@router.get("/api/admin/storage")
def storage_data(request: Request):
    admin(request)
    # A recursive scan can be slow on a busy array. Only the dashboard uses
    # this estimate. Upload reservations always take an independent reading.
    with _storage_scan:
        return dashboard_storage(DATA,int(time.monotonic()//300))


@router.get("/api/admin/overview")
def overview_data(request: Request, days: int=7, online_page: int=1):
    admin(request)
    if days not in (1, 7, 30) or online_page < 1:
        raise HTTPException(422, "统计范围或页码无效")
    return snapshot(days, online_page)


ACCOUNT_FILTERS = {
    "all": "1",
    "custom": "a.user_id IS NOT NULL",
    "pending": "u.verified=0 AND u.disabled=0",
    "disabled": "u.disabled=1",
}


def account_directory(c, search, selected, number):
    # Only fetch avatar revisions. Browsers request pixels separately for visible rows.
    scope = " FROM users u LEFT JOIN user_avatars a ON a.user_id=u.id WHERE "
    args = ()
    if search:
        scope += "(instr(lower(u.email),lower(?))>0 OR instr(u.username_key,?)>0) AND "
        args = (search, unicodedata.normalize("NFKC",search).casefold())
    counts_sql = ", ".join(f'count(CASE WHEN {cond} THEN 1 END) AS "{key}"'
                           for key,cond in ACCOUNT_FILTERS.items())
    c.execute("BEGIN")
    counts = dict(c.execute("SELECT " + counts_sql + scope + "1",args).fetchone())
    last = max(1,(counts[selected]+49)//50)
    number = min(last,number)
    rows = c.execute("""WITH accounts AS (
          SELECT u.id,u.username,u.email,u.role,u.disabled,u.verified,u.quota,u.profile_completed,
                 u.created_at,a.revision """ + scope + ACCOUNT_FILTERS[selected] + """
          ORDER BY u.id DESC LIMIT 50 OFFSET ?)
        SELECT u.*, l.at AS login_at,l.region AS login_region,
          (SELECT count(*) FROM decks d WHERE d.owner_id=u.id) AS files,
          coalesce((SELECT sum(size) FROM decks d WHERE d.owner_id=u.id),0) AS usage
        FROM accounts u LEFT JOIN login_audit l ON l.id=(
          SELECT id FROM login_audit WHERE ok=1 AND email COLLATE NOCASE=u.email AND at>=u.created_at
          ORDER BY at DESC,id DESC LIMIT 1)
        ORDER BY u.id DESC""", (*args,(number-1)*50)).fetchall()
    return rows, counts, number, last


@router.get("/admin")
def administration(request: Request, section: str="overview", users_q: str="", audit_q: str="",
                   login: str="", start: str="", end: str="", audit_page: int=1, users_page: int=1,
                   review_page: int=1, state: str="pending", users_filter: str="all", users_view: str="list"):
    admin(request)
    if section=="integrations":
        from bridge.web import dashboard
        return page(request,"admin",section=section,**dashboard(audit_page,users_page))
    if section not in {"overview","users","reviews","audit"}:
        section="overview"
    users, logs, review, failures = [], [], [], []
    user_counts, user_pages = {}, 1
    stats={}
    users_page, audit_page, review_page = [min(1000000,max(1,n)) for n in (users_page,audit_page,review_page)]
    with db() as c:
        if section=="users":
            users_q=users_q.strip()[:180]
            if users_filter not in ACCOUNT_FILTERS:
                users_filter="all"
            if users_view!="avatars":
                users_view="list"
            users,user_counts,users_page,user_pages=account_directory(c,users_q,users_filter,users_page)
        elif section=="reviews":
            if state not in {"pending","approved","rejected","removed","all"}:
                state="pending"
            review=c.execute("""SELECT p.*,u.email, EXISTS(SELECT 1 FROM publication_notes WHERE publication_id=p.id) AS has_notes
                FROM publications p JOIN decks d ON p.deck_id=d.id
                JOIN users u ON d.owner_id=u.id WHERE (?='all' OR p.state=?) ORDER BY p.created_at DESC,p.id
                LIMIT 31 OFFSET ?""",(state,state,(review_page-1)*30)).fetchall()
        elif section=="audit":
            filters=["(instr(lower(email),lower(?))>0 OR instr(ip,?)>0 OR instr(region,?)>0)"]
            params=[audit_q.strip()[:180]]*3
            if login in {"1","0"}:
                filters.append("ok=?")
                params.append(int(login))
            for stamp,comparator,delta in ((start,">=",0),(end,"<",86400)):
                if stamp:
                    try:
                        ts=int(datetime.strptime(stamp,"%Y-%m-%d").replace(tzinfo=TZ).timestamp())+delta
                    except ValueError:
                        raise HTTPException(422,"日期无效")
                    filters.append("at "+comparator+" ?")
                    params.append(ts)
            logs=c.execute("SELECT * FROM login_audit WHERE "+" AND ".join(filters)+
                           " ORDER BY id DESC LIMIT 101 OFFSET ?",(*params,(audit_page-1)*100)).fetchall()
        else:
            stats=platform_counts(c)
            failures=c.execute("SELECT d.title,d.error,u.email FROM decks d JOIN users u ON u.id=d.owner_id WHERE d.status='failed' ORDER BY d.updated_at DESC LIMIT 30").fetchall()
    return page(request,"admin",section=section,state=state,accounts=users,logs=logs[:100],reviews=review[:30],
                stats=stats,failures=failures,users_q=users_q,audit_q=audit_q,login_result=login,start=start,end=end,
                users_page=users_page,audit_page=audit_page,review_page=review_page,
                users_filter=users_filter,users_view=users_view,user_counts=user_counts,user_pages=user_pages,
                more_logs=len(logs)>100,more_reviews=len(review)>30)


@router.get("/api/admin/users/{uid}/avatar")
def inspect_avatar(request: Request, uid: int, v: str, size: str="full"):
    admin(request)
    if size not in ("full","small"):
        raise HTTPException(422,"头像尺寸无效")
    column = "thumb" if size=="small" else "image"
    with db() as c:
        row=c.execute(f"SELECT {column} FROM user_avatars WHERE user_id=? AND revision=?", (uid,v)).fetchone()
    if not row:
        raise HTTPException(404,"头像已变更，请刷新列表")
    return Response(row[0],media_type="image/png",headers=private_headers())


@router.delete("/api/admin/users/{uid}/avatar")
def reset_avatar(request: Request, uid: int, v: str):
    admin(request)
    with db() as c:
        # Only remove the specific picture reviewed by the administrator.
        if not c.execute("DELETE FROM user_avatars WHERE user_id=? AND revision=?", (uid,v)).rowcount:
            raise HTTPException(409,"头像已变更，请刷新列表重新查看")
    return {"refresh":True}


def quota_value(v):
    try:
        quota=int(round(float(v)*1e9))
        if 0<=quota<=SITE_QUOTA:
            return quota
    except (OverflowError,TypeError,ValueError):
        pass
    raise HTTPException(422,"容量须在 0 和站点总预算之间")


@router.post("/api/admin/users")
def add_user(request: Request,v: dict = Depends(body)):
    admin(request)
    email=email_value(v.get("email"))
    pw=password_hash(password_value(v.get("password")))
    quota=quota_value(v.get("quota_gb",1))
    with db() as c:
        try:
            c.execute("INSERT INTO users(email,password,verified,quota,created_at) VALUES(?,?,1,?,?)",(email,pw,quota,now()))
        except sqlite3.IntegrityError:
            raise HTTPException(409,"邮箱已被使用")
    return {"redirect":"/admin?section=users"}


@router.post("/api/admin/users/{uid}")
def edit_user(request: Request,uid: int,v: dict = Depends(body)):
    admin(request)
    with db() as c:
        c.execute("BEGIN IMMEDIATE")
        user=c.execute("SELECT * FROM users WHERE id=?",(uid,)).fetchone()
        if not user:
            raise HTTPException(404,"账号不存在")
        flag=v.get("disabled",bool(user["disabled"]))
        if flag not in (True,False,"on","off","1","0",""):
            raise HTTPException(422,"账号状态无效")
        disabled=flag in (True,"on","1")
        if disabled and user["role"]=="admin":
            raise HTTPException(409,"管理员账号需要保持启用")
        email=email_value(v.get("email",user["email"]))
        quota=quota_value(v.get("quota_gb",user["quota"]/1e9))
        try:
            c.execute("UPDATE users SET email=?,disabled=?,quota=? WHERE id=?",(email,int(disabled),quota,uid))
        except sqlite3.IntegrityError:
            raise HTTPException(409,"邮箱已被使用")
        if disabled or email!=user["email"]:
            for table in ("web_sessions","mail_outbox","email_tokens"):
                c.execute("DELETE FROM "+table+" WHERE user_id=?",(uid,))
    return {"refresh":True}


@router.delete("/api/admin/users/{uid}")
def delete_user(request: Request,uid: int):
    from contextlib import ExitStack
    admin(request)
    with ExitStack() as locks,db() as c:
        c.execute("BEGIN IMMEDIATE")
        user=c.execute("SELECT * FROM users WHERE id=?",(uid,)).fetchone()
        if not user or user["role"]=="admin":
            raise HTTPException(409,"此账号无法删除")
        decks=[r[0] for r in c.execute("SELECT id FROM decks WHERE owner_id=?",(uid,))]
        pubs=[r[0] for r in c.execute("SELECT p.id FROM publications p JOIN decks d ON d.id=p.deck_id WHERE d.owner_id=?",(uid,))]
        for ident in decks:
            locks.enter_context(deck_lock(ident))
        c.execute("DELETE FROM users WHERE id=?",(uid,))
    cleanup_dirs([DECKS/x for x in decks]+[PUBLIC/x for x in pubs])
    return {"refresh":True}


@router.post("/api/admin/review/{ident}")
def review(request: Request,ident: str,v: dict = Depends(body)):
    if not siteinfo.gallery():
        raise HTTPException(403, "本站未开放公共作品")
    admin(request)
    action=v.get("action")
    allowed={"approve":("pending","approved"),"reject":("pending","rejected"),"remove":("approved","removed")}
    if not isinstance(action,str) or action not in allowed:
        raise HTTPException(422,"操作无效")
    before,after=allowed[action]
    with db() as c:
        c.execute("BEGIN IMMEDIATE")
        if not c.execute("UPDATE publications SET state=?,reason=? WHERE id=? AND state=?", (after,str(v.get("reason",""))[:300],ident,before)).rowcount:
            raise HTTPException(409,"作品状态已更改，请刷新")
        if after=="approved":
            family=c.execute("""SELECT coalesce(nullif(d.family,''),d.id) FROM decks d JOIN publications p ON p.deck_id=d.id WHERE p.id=?""",(ident,)).fetchone()[0]
            c.execute("""UPDATE publications SET state='removed',reason='新的审核版本已上架'
                       WHERE id<>? AND state='approved' AND deck_id IN
                       (SELECT id FROM decks WHERE coalesce(nullif(family,''),id)=?)""",(ident,family))
    return {"redirect":"/admin?section=reviews"}


def housekeeping():
    with db() as c:
        c.execute("DELETE FROM web_sessions WHERE expires<?",(now(),))
        c.execute("DELETE FROM auth_limits WHERE expires<?",(now(),))
        checks = mail_check_parameters(c)
        c.execute("DELETE FROM email_tokens WHERE expires<=:stamp",checks)
        c.execute("DELETE FROM login_codes WHERE expires<=:stamp OR attempts>=:tries",checks)
        c.execute("DELETE FROM password_change_codes WHERE expires<=:stamp OR attempts>=:tries",checks)
        c.execute(f"DELETE FROM mail_outbox AS m WHERE NOT {CURRENT_MAIL_SQL}", checks)
        c.execute("DELETE FROM upload_reservations WHERE expires<?",(now(),))
        versions={r[0]:r[1] for r in c.execute("SELECT id,status FROM decks")}
        refs=[(DECKS,set(versions)),
              (PUBLIC,{r[0] for r in c.execute("SELECT id FROM publications")}),
              (DATA/".uploads",{r[0] for r in c.execute("SELECT id FROM upload_reservations")})]
    for base,known in refs:
        if base.is_dir():
            for p in base.iterdir():
                if p.name not in known and (PUBLIC_ID.fullmatch(p.name) or
                    (base==DATA/".uploads" and re.fullmatch("t_[0-9a-f]{32}",p.name))) and p.is_dir() and p.stat().st_mtime<now()-86400:
                    cleanup_dirs((p,))
    # A killed worker can leave an unpromoted render directory. A live worker
    # holds the deck lock and its staging files must never be swept underneath it.
    for ident,status in versions.items():
        staging=DECKS/ident/".rendering"
        if status=="processing" or not staging.is_dir() or staging.stat().st_mtime>=now()-3600:
            continue
        try:
            with deck_lock(ident):
                cleanup_dirs((staging,))
        except HTTPException as exc:
            if exc.status_code!=409:
                raise


async def housekeeper():
    import logging
    while True:
        try:
            await run_in_threadpool(housekeeping)
        except Exception:
            logging.getLogger("ppt.maintenance").exception("Account maintenance did not finish")
        await asyncio.sleep(480)


async def mail_loop(wakeup):
    import logging
    while True:
        wakeup.clear()
        try:
            delay = await run_in_threadpool(send_one_mail)
        except Exception:
            logging.getLogger("ppt.maintenance").exception("Outbox delivery failed")
            delay = 15
        if delay == 0:
            continue
        try:
            await asyncio.wait_for(wakeup.wait(), timeout=delay or MAIL_IDLE_SECONDS)
        except TimeoutError:
            pass


async def maintenance_loop():
    global _mail_wakeup
    _mail_wakeup = asyncio.Event()
    try:
        await asyncio.gather(housekeeper(), mail_loop(_mail_wakeup))
    finally:
        _mail_wakeup = None
