"""Application registrations, one-use codes and capacity accounting."""
import hashlib
import hmac
import json
import re
import secrets
import time
from urllib.parse import urlsplit

from fastapi import HTTPException, Request
import database
from database import db

def cache_root():
    return database.DATA / "integrations"

API = "/api/integrations/v1"
TTL = 86400
IDENT = re.compile(r"[a-zA-Z0-9_:.~-]{1,160}\Z")
TOKEN = re.compile(r"[a-zA-Z0-9_-]{32,128}\Z")
HEX = re.compile(r"[0-9a-f]{64}\Z")


def now():
    return int(time.time())


def digest(token):
    return hashlib.sha256(token.encode()).hexdigest()


def encode(data):
    return json.dumps(data, sort_keys=True, ensure_ascii=False, separators=(",", ":"), allow_nan=False)


def check(ok, detail="请求参数无效", status=422):
    if not ok:
        raise HTTPException(status, detail)


def ident(value):
    check(isinstance(value, str) and IDENT.fullmatch(value) and value not in (".",".."), "标识格式无效")
    return value


def label(value, limit=180):
    check(isinstance(value, str) and 0 < len(value.strip()) <= limit and
          all(ord(c) >= 32 for c in value), "名称或标题无效")
    return value.strip()


def number(n, minimum, maximum):
    check(type(n) is int and minimum <= n <= maximum, f"数值应介于 {minimum} 和 {maximum} 之间")
    return n


def origin(value):
    """Only browser redirects are allowed. The hub never fetches a supplied URL."""
    check(isinstance(value, str) and len(value) < 256 and
          re.fullmatch(r"https?://[a-zA-Z0-9.-]+(?::[0-9]{1,5})?", value), "请填写完整的 HTTPS 来源域名，不带路径")
    parts = urlsplit(value)
    try:
        check(parts.port != 0)
    except ValueError:
        raise HTTPException(422, "端口无效")
    check(parts.scheme == "https" or parts.hostname in {"127.0.0.1", "localhost"}, "仅本机调试可用 HTTP")
    return value.lower()


def return_path(path):
    check(isinstance(path,str) and len(path) <= 650 and path.startswith("/") and not path.startswith("//")
          and "\\" not in path and all(ord(x) >= 32 for x in path), "返回路径无效")
    return path


def init():
    cache_root().mkdir(exist_ok=True, mode=0o700)
    with db() as c:
        c.executescript("""
        CREATE TABLE IF NOT EXISTS integration_apps(
          id TEXT PRIMARY KEY, name TEXT NOT NULL, origin TEXT NOT NULL UNIQUE, secret TEXT NOT NULL,
          quota INTEGER NOT NULL, max_rooms INTEGER NOT NULL, max_jobs INTEGER NOT NULL,
          enabled INTEGER NOT NULL, notes INTEGER NOT NULL, saving INTEGER NOT NULL, created INTEGER NOT NULL);
        CREATE TABLE IF NOT EXISTS integration_documents(
          id TEXT PRIMARY KEY, app_id TEXT NOT NULL REFERENCES integration_apps(id) ON DELETE CASCADE,
          external_id TEXT NOT NULL, version TEXT NOT NULL, owner TEXT NOT NULL, title TEXT NOT NULL,
          identity TEXT NOT NULL, kind TEXT NOT NULL, ext TEXT NOT NULL, size INTEGER NOT NULL,
          reserved INTEGER NOT NULL, status TEXT NOT NULL, error TEXT NOT NULL DEFAULT '',
          created_at INTEGER NOT NULL, updated_at INTEGER NOT NULL, expires INTEGER NOT NULL,
          revoked INTEGER NOT NULL DEFAULT 0, UNIQUE(app_id, external_id, version));
        CREATE INDEX IF NOT EXISTS integration_tasks ON integration_documents(status,created_at);
        CREATE TABLE IF NOT EXISTS integration_tokens(
          hash TEXT PRIMARY KEY, kind TEXT NOT NULL, app_id TEXT NOT NULL REFERENCES integration_apps(id) ON DELETE CASCADE,
          subject TEXT NOT NULL, payload TEXT NOT NULL, expires INTEGER NOT NULL);
        CREATE INDEX IF NOT EXISTS integration_expiry ON integration_tokens(expires);
        CREATE TABLE IF NOT EXISTS integration_links(
          app_id TEXT NOT NULL REFERENCES integration_apps(id) ON DELETE CASCADE, subject TEXT NOT NULL,
          user_id INTEGER NOT NULL REFERENCES users ON DELETE CASCADE, created INTEGER NOT NULL,
          PRIMARY KEY(app_id,subject), UNIQUE(app_id,user_id));
        CREATE TABLE IF NOT EXISTS integration_copies(
          app_id TEXT NOT NULL REFERENCES integration_apps(id), external_id TEXT NOT NULL,
          identity TEXT NOT NULL, user_id INTEGER NOT NULL REFERENCES users ON DELETE CASCADE,
          deck_id TEXT NOT NULL UNIQUE REFERENCES decks ON DELETE CASCADE,
          PRIMARY KEY(app_id,external_id,identity,user_id));
        CREATE TABLE IF NOT EXISTS integration_records(
          id TEXT PRIMARY KEY, user_id INTEGER NOT NULL REFERENCES users ON DELETE CASCADE,
          app_id TEXT NOT NULL REFERENCES integration_apps(id), subject TEXT NOT NULL, external_id TEXT NOT NULL,
          version TEXT NOT NULL, geometry TEXT NOT NULL, title TEXT NOT NULL, pages INTEGER NOT NULL,
          created INTEGER NOT NULL, ended INTEGER NOT NULL, state TEXT NOT NULL);
        CREATE INDEX IF NOT EXISTS integration_reports ON integration_records(user_id,ended DESC);
        CREATE TABLE IF NOT EXISTS integration_events(
          id INTEGER PRIMARY KEY, app_id TEXT NOT NULL REFERENCES integration_apps(id) ON DELETE CASCADE,
          action TEXT NOT NULL, status INTEGER NOT NULL, created INTEGER NOT NULL);
        CREATE INDEX IF NOT EXISTS integration_usage ON integration_events(app_id,created);
        """)


def event(c, app_id, action, status=200):
    c.execute("INSERT INTO integration_events(app_id,action,status,created) VALUES (?,?,?,?)",
              (app_id, action, status, now()))


def settings(data):
    check(type(data.get("notes",True)) is bool and type(data.get("saving",True)) is bool)
    return (label(data.get("name"),48), number(data.get("quota_mb",1000),1,1_000_000)*1_000_000,
            number(data.get("max_rooms",10),1,128), number(data.get("max_jobs",1),0,8),
            data.get("notes",True),data.get("saving",True))


def register(c, data):
    key = "mj_" + secrets.token_urlsafe(12)
    raw = secrets.token_urlsafe(32)
    c.execute("""INSERT INTO integration_apps(id,origin,secret,name,quota,max_rooms,max_jobs,notes,saving,enabled,created)
                 VALUES(?,?,?,?,?,?,?,?,?,1,?)""", (key,origin(data.get("origin")),digest(raw),*settings(data),now()))
    event(c,key,"create")
    return key, raw


def application(c, key, active=True):
    row = c.execute("SELECT * FROM integration_apps WHERE id=?", (key,)).fetchone()
    check(row and (not active or row["enabled"]), "应用不存在或已停用", 403)
    return row


def authenticate(request: Request):
    auth = request.headers.get("authorization","")
    match = re.fullmatch(r"Bearer (mj_[A-Za-z0-9_-]{16})\.([a-zA-Z0-9_-]{43})",auth)
    check(match, "需要应用密钥",401)
    with db() as c:
        row = c.execute("SELECT * FROM integration_apps WHERE id=?", (match[1],)).fetchone()
        check(row and hmac.compare_digest(row["secret"],digest(match[2])), "应用密钥无效",401)
        check(row["enabled"], "应用已停用",403)
    request.state.integration_app = row["id"]
    return row


def issue(c, kind, app_id, subject, payload, ttl=60):
    token = secrets.token_urlsafe(32)
    c.execute("INSERT INTO integration_tokens VALUES(?,?,?,?,?,?)",
              (digest(token),kind,app_id,subject,encode(payload),now()+ttl))
    return token


def ticket(c, kind, token, consume=False):
    check(isinstance(token,str) and TOKEN.fullmatch(token), "凭证无效或已失效",410)
    query = "integration_tokens WHERE hash=? AND kind=? AND expires>?"
    sql = "DELETE FROM "+query+" RETURNING *" if consume else "SELECT * FROM "+query
    row = c.execute(sql, (digest(token),kind,now())).fetchone()
    check(row, "凭证已过期或已经使用，请从原网站重试",410)
    return application(c,row["app_id"]),row["subject"],json.loads(row["payload"])


def link(c, app_id, subject):
    return c.execute("""SELECT l.user_id,u.username,u.quota,l.created FROM integration_links l
                       JOIN users u ON l.user_id=u.id WHERE l.app_id=? AND l.subject=?
                       AND u.disabled=0 AND u.verified=1""",(app_id,subject)).fetchone()


def usage(c, key):
    result = c.execute("""SELECT COUNT(*) documents, COALESCE(sum(size),0) bytes,
       COALESCE(sum(reserved),0) allocated, count(*) FILTER (WHERE status IN ('queued','processing')) jobs
       FROM integration_documents WHERE app_id=?""",(key,)).fetchone()
    return {**result,"links":c.execute("SELECT count(*) FROM integration_links WHERE app_id=?",(key,)).fetchone()[0],
            **c.execute("""SELECT count(*) FILTER (WHERE action LIKE 'api.%') calls,
              count(*) FILTER (WHERE action LIKE 'api.%' AND status>=400) errors,
              count(*) FILTER (WHERE action='present') presentations
              FROM integration_events WHERE app_id=? AND created>=?""",(key,now()-86400)).fetchone()}


async def payload(request: Request):
    return await read_body(request,16384)


async def read_body(request, maximum):
    raw = bytearray()
    async for chunk in request.stream():
        check(len(raw)+len(chunk)<=maximum,"请求体过大",413)
        raw.extend(chunk)
    try:
        body=json.loads(raw)
        check(isinstance(body,dict))
        encode(body).encode("utf-8")
        return body
    except (TypeError,ValueError,UnicodeError,RecursionError):
        raise HTTPException(422,"请提交有效 JSON")
