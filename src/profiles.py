"""Private account profiles and first-login session promotion."""
import base64
import binascii
import html
import json
import os
import secrets
import struct
import time
import zlib

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, Response
from starlette.concurrency import run_in_threadpool

import catalog
from database import (COOKIE, SETUP_COOKIE, code_proof, db, digest, fresh_email_code, normalize_username,
                      password_hash, session_user)


router = APIRouter(dependencies=[Depends(catalog.guard)])
AVATAR_SIDE = 128
THUMB_SIDE = 48


def _credentials(request):
    values = []
    for name, prefix in ((COOKIE, ""), (SETUP_COOKIE, "setup:")):
        raw = request.cookies.get(name, "")
        values.append(prefix + digest(raw) if raw and len(raw) <= 140 else None)
    return values


def _identify(conn, credentials, *, allow_setup=True):
    normal, setup = credentials
    if normal:
        user = session_user(conn, normal)
        if user is not None:
            return user, False
    if allow_setup and setup:
        user = session_user(conn, setup, setup=True)
        if user is not None:
            return user, True
    raise HTTPException(401, "请先登录")


async def _json_body(request, limit):
    length = request.headers.get("content-length")
    if length is not None:
        try:
            declared = int(length)
        except ValueError:
            raise HTTPException(400, "请求长度无效")
        if declared < 0:
            raise HTTPException(400, "请求长度无效")
        if declared > limit:
            raise HTTPException(413, "提交的资料过大")
    raw = bytearray()
    async for chunk in request.stream():
        if len(raw) + len(chunk) > limit:
            raise HTTPException(413, "提交的资料过大")
        raw.extend(chunk)
    try:
        values = json.loads(raw)
    except (ValueError, UnicodeError, RecursionError):
        raise HTTPException(422, "资料格式无效")
    if not isinstance(values, dict):
        raise HTTPException(422, "资料格式无效")
    return values


def _png(pixels, side):
    def chunk(kind, data):
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))
    row = side * 4
    filtered = b"".join(b"\0" + pixels[i:i+row] for i in range(0, len(pixels), row))
    header = struct.pack(">IIBBBBB", side, side, 8, 6, 0, 0, 0)
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", header) + chunk(b"IDAT", zlib.compress(filtered)) + chunk(b"IEND", b"")


def _thumbnail(pixels):
    # Average premultiplied colors so transparent borders retain their original hue.
    thumb = bytearray()
    edges = [i * AVATAR_SIDE // THUMB_SIDE for i in range(THUMB_SIDE + 1)]
    for top, bottom in zip(edges, edges[1:]):
        for left, right in zip(edges, edges[1:]):
            red = green = blue = alpha = 0
            for y in range(top, bottom):
                for x in range(left, right):
                    start = 4 * (y * AVATAR_SIDE + x)
                    r,g,b,a = pixels[start:start+4]
                    red += r * a
                    green += g * a
                    blue += b * a
                    alpha += a
            count = (bottom - top) * (right - left)
            thumb.extend((red//alpha, green//alpha, blue//alpha, round(alpha/count)) if alpha else (0,0,0,0))
    return bytes(thumb)


def _encode_avatar(value):
    size = AVATAR_SIDE * AVATAR_SIDE * 4
    if (not isinstance(value, dict) or value.get("format") != "rgba8" or
        any(type(value.get(axis)) is not int or value[axis] != AVATAR_SIDE for axis in ("width","height"))):
        raise HTTPException(422, "头像需裁切为 128 × 128 像素")
    data = value.get("data")
    if not isinstance(data, str) or len(data) != 4 * ((size+2)//3):
        raise HTTPException(422, "头像像素数据长度无效")
    try:
        pixels = base64.b64decode(data, validate=True)
    except (ValueError, binascii.Error):
        raise HTTPException(422, "头像像素数据无效")
    if len(pixels) != size:
        raise HTTPException(422, "头像像素数据长度无效")
    return _png(pixels, AVATAR_SIDE), _png(_thumbnail(pixels), THUMB_SIDE), secrets.token_hex(12)


def _avatar_fields(user, revision):
    version = revision or digest(str(user["id"]) + "/" + user["username"])[:24]
    return {"avatar_custom":bool(revision), "avatar_url":"/api/profile/avatar?v=" + version}


def profile_info(request, setup):
    with db() as conn:
        conn.execute("BEGIN")
        user, restricted = _identify(conn, _credentials(request), allow_setup=setup)
        if not restricted:
            request.state.catalog_identity = user
        avatar = conn.execute("SELECT revision FROM user_avatars WHERE user_id=?", (user["id"],)).fetchone()
    person = {key:user[key] for key in ("id", "email", "username", "role")}
    avatar_fields = _avatar_fields(person, avatar["revision"] if avatar else None)
    person["avatar_custom"] = avatar_fields["avatar_custom"]
    return person, restricted, avatar_fields["avatar_url"], bool(user["profile_completed"])


def _profile_page(request, setup):
    person, restricted, avatar_url, completed = profile_info(request, setup)
    if setup and not restricted and completed:
        return RedirectResponse(catalog.safe_next(request.query_params.get("next")), status_code=302)
    next_path = catalog.safe_next(request.query_params.get("next")) if setup else "/profile"
    body = catalog.templates.get_template("catalog.html").render(
        request=request, view="profile_setup" if setup else "profile", user=None if restricted else person,
        profile_user=person, avatar_url=avatar_url, next_path=next_path)
    return HTMLResponse(body, headers=catalog.private_headers())


@router.get("/profile")
def profile(request: Request):
    return _profile_page(request, False)


@router.get("/profile/setup")
def setup_profile(request: Request):
    return _profile_page(request, True)


@router.get("/api/profile/avatar")
def avatar(request: Request, size: str = ""):
    if size not in ("", "small"):
        raise HTTPException(422, "头像尺寸无效")
    small = size == "small"
    column = "thumb" if small else "image"
    with db() as conn:
        conn.execute("BEGIN")
        user, _ = _identify(conn, _credentials(request))
        row = conn.execute(f"SELECT {column},revision FROM user_avatars WHERE user_id=?", (user["id"],)).fetchone()
    version = row["revision"] if row else digest(str(user["id"]) + "/" + user["username"])[:24]
    headers = {"Cache-Control":"private, no-cache", "Vary":"Cookie", "X-Content-Type-Options":"nosniff",
               "Content-Security-Policy":"default-src 'none'; sandbox", "ETag":f'"{version}-{size or "full"}"'}
    if request.headers.get("if-none-match") == headers["ETag"]:
        return Response(status_code=304, headers=headers)
    if row:
        return Response(row[column], media_type="image/png", headers=headers)
    side = THUMB_SIDE if small else AVATAR_SIDE
    first = html.escape(user["username"][:1])
    color = catalog.AVATAR_COLORS[user["id"] % len(catalog.AVATAR_COLORS)]
    svg = (f'<svg xmlns="http://www.w3.org/2000/svg" width="{side}" height="{side}" viewBox="0 0 128 128">'
           f'<circle cx="64" cy="64" r="64" fill="{color}"/>'
           f'<text x="64" y="84" text-anchor="middle" font-family="sans-serif" font-size="62" fill="white">{first}</text></svg>')
    return Response(svg, media_type="image/svg+xml", headers=headers)


def _save(credentials, values):
    with db() as conn:
        _, restricted = _identify(conn, credentials)
    # Keep the selected identity stable if encoding runs concurrently with logout.
    selected = (None, credentials[1]) if restricted else (credentials[0], None)
    username, key = normalize_username(values.get("username"))
    image = _encode_avatar(values["avatar"]) if values.get("avatar") is not None else None
    with db() as conn:
        conn.execute("BEGIN IMMEDIATE")
        user, restricted = _identify(conn, selected)
        uid = user["id"]
        if conn.execute("SELECT 1 FROM users WHERE username_key=? AND id!=?", (key,uid)).fetchone():
            raise HTTPException(409, "这个用户名已被使用")
        conn.execute("UPDATE users SET username=?,username_key=?,profile_completed=1 WHERE id=?", (username,key,uid))
        if image:
            conn.execute("""INSERT INTO user_avatars(user_id,image,thumb,revision) VALUES(?,?,?,?)
                ON CONFLICT(user_id) DO UPDATE SET image=excluded.image,thumb=excluded.thumb,revision=excluded.revision""",
                (uid,*image))
        elif "avatar" in values:
            conn.execute("DELETE FROM user_avatars WHERE user_id=?", (uid,))
        avatar = conn.execute("SELECT revision FROM user_avatars WHERE user_id=?", (uid,)).fetchone()
        if restricted:
            raw = secrets.token_urlsafe(32)
            conn.execute("DELETE FROM web_sessions WHERE user_id=? AND token GLOB 'setup:*'", (uid,))
            conn.execute("INSERT INTO web_sessions(token,user_id,expires) VALUES(?,?,?)",
                         (digest(raw), uid, int(time.time()) + 7*86400))
    fields = _avatar_fields({"id":uid,"username":username}, avatar["revision"] if avatar else None)
    fields["username"] = username
    destination = catalog.safe_next(values.get("next")) if restricted or values.get("next") else "/profile"
    if restricted:
        return catalog.session_response(raw, destination, **fields)
    return JSONResponse({"redirect":destination, **fields})


@router.post("/api/profile")
async def save_profile(request: Request):
    values = await _json_body(request, 96*1024)
    return await run_in_threadpool(_save, _credentials(request), values)


def _send_password_code(credentials):
    with db() as conn:
        user, _ = _identify(conn, credentials, allow_setup=False)
    if not os.getenv("SMTP_HOST"):
        raise HTTPException(503, "邮件服务尚未配置，请联系管理员")
    catalog.limit("profile-password-send:"+str(user["id"]), 8, 900)
    with db() as conn:
        conn.execute("BEGIN IMMEDIATE")
        user, _ = _identify(conn, credentials, allow_setup=False)
        uid = user["id"]
        stamp = catalog.now()
        key = digest("profile-password-resend:"+str(uid))
        latest = conn.execute("SELECT expires FROM auth_limits WHERE key=?", (key,)).fetchone()
        if latest and latest["expires"] > stamp:
            raise HTTPException(429, "验证码已发送，请稍后再获取", headers={"Retry-After":str(latest["expires"]-stamp)})
        digits, nonce, proof = fresh_email_code(conn,uid)
        conn.execute("INSERT OR REPLACE INTO auth_limits VALUES(?,1,?)", (key,stamp+60))
        conn.execute("DELETE FROM password_change_codes WHERE user_id=?", (uid,))
        conn.execute("""INSERT INTO password_change_codes(user_id,session_token,recipient,nonce,proof,expires)
                        VALUES(?,?,?,?,?,?)""",
                     (uid,credentials[0],user["email"],nonce,proof,stamp+catalog.LOGIN_CODE_LIFETIME))
        conn.execute("""INSERT INTO mail_outbox(user_id,recipient,purpose,token,next_at,login_challenge)
                        VALUES(?,?,'password-change-code',?,?,?)""", (uid,user["email"],digits,stamp,nonce))
    return {"message":"验证码已发送至当前账号的验证邮箱。", "retry_after":60}


@router.post("/api/profile/password/code")
async def send_password_code(request: Request):
    await _json_body(request, 8*1024)
    return await catalog.enqueue_mail(_send_password_code, _credentials(request))


def _change_password(credentials, values):
    with db() as conn:
        user, _ = _identify(conn, credentials, allow_setup=False)
    uid = user["id"]
    digits = values.get("code")
    if not isinstance(digits,str) or len(digits) != 6 or not digits.isascii() or not digits.isdigit():
        raise HTTPException(422, "请输入邮件中的 6 位验证码")
    new = catalog.password_value(values.get("new_password"))
    try:
        new.encode("utf-8")
    except UnicodeError:
        raise HTTPException(422, "新密码包含无效字符")
    catalog.limit("profile-password:"+str(uid), 12, 900)
    invalid = "验证码无效或已过期，请在获取验证码的设备上重试"
    with db() as conn:
        conn.execute("BEGIN IMMEDIATE")
        user, _ = _identify(conn, credentials, allow_setup=False)
        challenge = conn.execute("""SELECT nonce,proof,attempts FROM password_change_codes
            WHERE user_id=? AND session_token=? AND recipient=? AND expires>? AND attempts<?""",
            (uid,credentials[0],user["email"],catalog.now(),catalog.LOGIN_CODE_ATTEMPTS)).fetchone()
        if not challenge:
            raise HTTPException(403, invalid)
        matched = secrets.compare_digest(code_proof(challenge["nonce"],digits),challenge["proof"])
        if not matched:
            if challenge["attempts"] + 1 >= catalog.LOGIN_CODE_ATTEMPTS:
                conn.execute("DELETE FROM password_change_codes WHERE nonce=?", (challenge["nonce"],))
            else:
                conn.execute("UPDATE password_change_codes SET attempts=attempts+1 WHERE nonce=?", (challenge["nonce"],))
    if not matched:
        raise HTTPException(403, invalid)
    # Only a valid code reaches scrypt. Keep the slow hash outside the SQLite write lock.
    updated = password_hash(new)
    with db() as conn:
        conn.execute("BEGIN IMMEDIATE")
        fresh, _ = _identify(conn, credentials, allow_setup=False)
        if fresh["password"] != user["password"]:
            raise HTTPException(409, "密码已更新，请重新获取验证码")
        consumed = conn.execute("""DELETE FROM password_change_codes WHERE user_id=? AND session_token=?
            AND recipient=? AND nonce=? AND expires>? AND attempts<?""",
            (uid,credentials[0],fresh["email"],challenge["nonce"],catalog.now(),catalog.LOGIN_CODE_ATTEMPTS))
        if consumed.rowcount != 1:
            raise HTTPException(403, invalid)
        conn.execute("UPDATE users SET password=? WHERE id=?", (updated, uid))
        conn.execute("DELETE FROM web_sessions WHERE user_id=? AND token<>?", (uid, credentials[0]))
        for table in ("email_tokens", "mail_outbox"):
            conn.execute(f"DELETE FROM {table} WHERE user_id=? AND purpose IN ('reset','change-email')", (uid,))
    return {"ok": True}


@router.post("/api/profile/password")
async def change_password(request: Request):
    values = await _json_body(request, 8*1024)
    return await run_in_threadpool(_change_password, _credentials(request), values)
