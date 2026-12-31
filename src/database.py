"""SQLite persistence, host-scoped sessions, and presentation ownership."""
import base64
import hashlib
import hmac
import json
import os
import secrets
import sqlite3
import struct
import time
import unicodedata
from contextlib import contextmanager
from functools import lru_cache
from pathlib import Path

from fastapi import HTTPException

DATA = Path(os.getenv("DATA_DIR", "/data"))
DECKS = DATA / "decks"
PUBLIC = DATA / "public"
COOKIE = "ppt_session"
SETUP_COOKIE = "ppt_profile_setup"
MB = 1_000_000
UPLOAD_MAX = int(os.getenv("UPLOAD_MAX_BYTES", str(250 * MB)))
USER_QUOTA = int(os.getenv("USER_QUOTA_BYTES", str(1000 * MB)))
SITE_QUOTA = int(os.getenv("SITE_QUOTA_BYTES", str(100_000 * MB)))


@contextmanager
def db():
    conn = sqlite3.connect(DATA / "platform.db", timeout=15)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys=ON")
    try:
        with conn:
            yield conn
    finally:
        conn.close()


def public_thumbnail(page):
    return "cover.webp" if page == 1 else f"{page}.webp"


def png_size(path):
    """Read only the IHDR prefix of a previously validated local PNG path."""
    with path.open("rb") as image:
        header = image.read(24)
    if len(header)==24 and header.startswith(b"\x89PNG\r\n\x1a\n"):
        width,height = struct.unpack(">II",header[16:24])
        if 0 < width < 2**31 and 0 < height < 2**31:
            return width,height
    return None


def parse_render_bytes(raw):
    document = json.loads(raw)
    allowed = frozenset(document.get("files", ())) | {slide["image"] for slide in document["slides"]}
    return document, allowed


def _load_render(path):
    raw = path.read_bytes()
    doc, allowed = parse_render_bytes(raw)
    # Older immutable manifests are also the identity of downloaded records.
    # A missing or stale hint simply keeps the original renderer enabled.
    if doc.get("dynamic") == "deck.pptx" and "poster_only" not in doc:
        marker = path.with_name(".poster-only")
        try:
            if not marker.is_symlink() and marker.stat().st_size == 64:
                doc["poster_only"] = marker.read_bytes() == hashlib.sha256(raw).hexdigest().encode()
        except OSError:
            pass
    return doc, allowed


@lru_cache(maxsize=12)
def _cached_render(path, inode, modified, size):
    return _load_render(path)


def read_render(path):
    """Share immutable page metadata across covers, previews and the player."""
    info = path.stat()
    if info.st_size > 1_048_576:
        return _load_render(path)
    return _cached_render(path, info.st_ino, info.st_mtime_ns, info.st_size)


def secret_setting(name):
    path = os.getenv(name + "_FILE")
    if path:
        return Path(path).read_text().rstrip("\r\n")
    return os.getenv(name, "")


def password_hash(password, salt=None):
    salt = secrets.token_bytes(16) if salt is None else salt
    derived = hashlib.scrypt(password.encode(), salt=salt, n=32768, r=8, p=1, maxmem=64*1024*1024)
    return base64.b64encode(salt + derived).decode()


def password_ok(password, saved):
    try:
        salt = base64.b64decode(saved)[:16]
        return hmac.compare_digest(password_hash(password, salt), saved)
    except (TypeError, ValueError):
        return False


def digest(token):
    return hashlib.sha256(token.encode()).hexdigest()


def code_proof(nonce, code):
    return digest(nonce + ":" + code)


def fresh_email_code(conn, user_id):
    # Called under BEGIN IMMEDIATE, before removing the previous challenge.
    existing = conn.execute("""SELECT nonce,proof FROM login_codes WHERE user_id=?
                             UNION ALL SELECT nonce,proof FROM password_change_codes WHERE user_id=?""",
                            (user_id,user_id)).fetchall()
    start = secrets.randbelow(1_000_000)
    for offset in range(len(existing)+1):
        code = f"{(start+offset)%1_000_000:06d}"
        if all(not hmac.compare_digest(code_proof(row["nonce"],code),row["proof"]) for row in existing):
            nonce = secrets.token_hex(16)
            return code, nonce, code_proof(nonce,code)


def normalize_username(value):
    if not isinstance(value, str) or len(value)>160:
        raise HTTPException(422, "用户名应为 2 至 32 个字符")
    display = unicodedata.normalize("NFKC", value.strip())
    if not 2 <= len(display) <= 32:
        raise HTTPException(422, "用户名应为 2 至 32 个字符")
    categories = [unicodedata.category(ch)[0] for ch in display]
    if not any(group in ("L","N") for group in categories) or any(
        group not in ("L","M","N") and ch not in "._-" for ch,group in zip(display,categories)
    ) or categories[0] == "M":
        raise HTTPException(422, "用户名可使用文字、数字、点、下划线或短横线")
    return display, unicodedata.normalize("NFKC", display.casefold())


def _default_username_sql(user_id):
    # The trigger also covers inserts made by older clients. Generated names contain
    # only these Chinese characters, ASCII digits and '-', so their normalized key is identical.
    return f"""UPDATE users SET (username,username_key)=(
        WITH RECURSIVE candidates(n,name) AS (
            SELECT 0, '演讲者' || {user_id}
            UNION ALL SELECT n+1, '演讲者' || {user_id} || '-' || (n+1)
            FROM candidates WHERE EXISTS (SELECT 1 FROM users WHERE username_key=candidates.name)
        ) SELECT name,name FROM candidates ORDER BY n DESC LIMIT 1
    ) WHERE id={user_id} AND username_key IS NULL"""


def ensure_user_profile(conn, user_id):
    conn.execute(_default_username_sql(":uid"), {"uid":user_id})
    return conn.execute("SELECT username FROM users WHERE id=?", (user_id,)).fetchone()[0]


def _migrate_profiles(conn):
    conn.execute("BEGIN IMMEDIATE")
    columns = {row[1] for row in conn.execute("PRAGMA table_info(users)")}
    if "username" not in columns:
        conn.execute("ALTER TABLE users ADD COLUMN username TEXT NOT NULL DEFAULT ''")
    if "username_key" not in columns:
        conn.execute("ALTER TABLE users ADD COLUMN username_key TEXT")
    if "profile_completed" not in columns:
        conn.execute("ALTER TABLE users ADD COLUMN profile_completed INTEGER NOT NULL DEFAULT 0 CHECK(profile_completed IN (0,1))")
        conn.execute("""UPDATE users SET profile_completed=1 WHERE id IN (
            SELECT u.id FROM login_audit a JOIN users u ON u.email=a.email
            WHERE a.ok=1 AND a.at>=u.created_at
        ) OR (verified=1 AND disabled=0 AND id IN (SELECT user_id FROM web_sessions
            WHERE expires>? AND token NOT GLOB 'setup:*'))""", (int(time.time()),))
    conn.execute("CREATE UNIQUE INDEX IF NOT EXISTS users_username_key ON users(username_key)")
    conn.execute("""CREATE TABLE IF NOT EXISTS user_avatars(
        user_id INTEGER PRIMARY KEY REFERENCES users(id) ON DELETE CASCADE,
        image BLOB NOT NULL, thumb BLOB NOT NULL, revision TEXT NOT NULL)""")
    for row in conn.execute("SELECT id FROM users WHERE username_key IS NULL ORDER BY id").fetchall():
        ensure_user_profile(conn, row[0])
    conn.execute("CREATE TRIGGER IF NOT EXISTS users_default_username AFTER INSERT ON users "
                 "WHEN NEW.username_key IS NULL BEGIN " + _default_username_sql("NEW.id") + "; END")


def init_db(*, initial_admin=None):
    DATA.mkdir(parents=True, exist_ok=True)
    for folder in (DECKS, PUBLIC):
        folder.mkdir(exist_ok=True)
    with db() as c:
        c.execute("PRAGMA journal_mode=WAL")
        c.executescript("""
        CREATE TABLE IF NOT EXISTS users(
          id INTEGER PRIMARY KEY, email TEXT UNIQUE NOT NULL COLLATE NOCASE,
          password TEXT NOT NULL, role TEXT NOT NULL DEFAULT 'user',
          verified INTEGER NOT NULL DEFAULT 0, disabled INTEGER NOT NULL DEFAULT 0,
          quota INTEGER NOT NULL, created_at INTEGER NOT NULL);
        CREATE TABLE IF NOT EXISTS web_sessions(
          token TEXT PRIMARY KEY, user_id INTEGER NOT NULL REFERENCES users ON DELETE CASCADE, expires INTEGER NOT NULL);
        CREATE TABLE IF NOT EXISTS email_tokens(
          hash TEXT PRIMARY KEY, user_id INTEGER NOT NULL REFERENCES users ON DELETE CASCADE, purpose TEXT NOT NULL, expires INTEGER NOT NULL);
        CREATE TABLE IF NOT EXISTS email_change_targets(
          hash TEXT PRIMARY KEY REFERENCES email_tokens(hash) ON DELETE CASCADE, email TEXT NOT NULL COLLATE NOCASE);
        CREATE TABLE IF NOT EXISTS mail_outbox(
          id INTEGER PRIMARY KEY, user_id INTEGER NOT NULL REFERENCES users ON DELETE CASCADE, recipient TEXT NOT NULL,
          purpose TEXT NOT NULL, token TEXT NOT NULL, attempts INTEGER NOT NULL DEFAULT 0, next_at INTEGER NOT NULL);
        CREATE TABLE IF NOT EXISTS login_codes(
          user_id INTEGER NOT NULL REFERENCES users ON DELETE CASCADE, scope TEXT NOT NULL CHECK(scope IN ('user','admin')),
          recipient TEXT NOT NULL COLLATE NOCASE, nonce TEXT NOT NULL UNIQUE, proof TEXT NOT NULL,
          expires INTEGER NOT NULL, attempts INTEGER NOT NULL DEFAULT 0, PRIMARY KEY(user_id,scope));
        CREATE TABLE IF NOT EXISTS password_change_codes(
          user_id INTEGER PRIMARY KEY REFERENCES users ON DELETE CASCADE,
          session_token TEXT NOT NULL REFERENCES web_sessions(token) ON DELETE CASCADE,
          recipient TEXT NOT NULL COLLATE NOCASE, nonce TEXT NOT NULL UNIQUE, proof TEXT NOT NULL,
          expires INTEGER NOT NULL, attempts INTEGER NOT NULL DEFAULT 0);
        CREATE INDEX IF NOT EXISTS password_codes_session ON password_change_codes(session_token);
        CREATE INDEX IF NOT EXISTS mail_due ON mail_outbox(next_at, id);
        CREATE TRIGGER IF NOT EXISTS password_codes_remove_mail AFTER DELETE ON password_change_codes
          BEGIN DELETE FROM mail_outbox WHERE user_id=OLD.user_id AND purpose='password-change-code'; END;
        CREATE TRIGGER IF NOT EXISTS users_revoke_password_codes AFTER UPDATE OF email,password,verified,disabled,role ON users
          WHEN OLD.email IS NOT NEW.email OR OLD.password IS NOT NEW.password OR OLD.verified IS NOT NEW.verified
          OR OLD.disabled IS NOT NEW.disabled OR OLD.role IS NOT NEW.role
          BEGIN DELETE FROM password_change_codes WHERE user_id=NEW.id; END;
        CREATE TABLE IF NOT EXISTS decks(
          id TEXT PRIMARY KEY, owner_id INTEGER NOT NULL REFERENCES users ON DELETE CASCADE,
          title TEXT NOT NULL, ext TEXT NOT NULL, size INTEGER NOT NULL, status TEXT NOT NULL,
          error TEXT NOT NULL DEFAULT '', created_at INTEGER NOT NULL, updated_at INTEGER NOT NULL,
          family TEXT NOT NULL DEFAULT '');
        CREATE INDEX IF NOT EXISTS decks_owner_time ON decks(owner_id, created_at);
        CREATE INDEX IF NOT EXISTS decks_queued_order ON decks(created_at,id) WHERE status='queued';
        CREATE TABLE IF NOT EXISTS deck_preferences(
          deck_id TEXT PRIMARY KEY REFERENCES decks ON DELETE CASCADE,
          pdf_bytes INTEGER NOT NULL DEFAULT 0, targets TEXT NOT NULL DEFAULT '[]',
          baseline TEXT NOT NULL DEFAULT '') WITHOUT ROWID;
        CREATE TABLE IF NOT EXISTS publications(
          id TEXT PRIMARY KEY, deck_id TEXT UNIQUE NOT NULL REFERENCES decks ON DELETE CASCADE,
          title TEXT NOT NULL, state TEXT NOT NULL, pages INTEGER NOT NULL, created_at INTEGER NOT NULL, reason TEXT NOT NULL DEFAULT '');
        CREATE TABLE IF NOT EXISTS publication_notes(
          publication_id TEXT NOT NULL REFERENCES publications(id) ON DELETE CASCADE,
          page INTEGER NOT NULL CHECK(page>0), notes TEXT NOT NULL,
          PRIMARY KEY(publication_id,page)) WITHOUT ROWID;
        CREATE TABLE IF NOT EXISTS publication_sizes(
          publication_id TEXT PRIMARY KEY REFERENCES publications(id) ON DELETE CASCADE,
          sizes BLOB NOT NULL) WITHOUT ROWID;
        CREATE TABLE IF NOT EXISTS login_audit(
          id INTEGER PRIMARY KEY, email TEXT NOT NULL, ok INTEGER NOT NULL,
          ip TEXT NOT NULL, region TEXT NOT NULL, at INTEGER NOT NULL);
        CREATE INDEX IF NOT EXISTS audit_time ON login_audit(at);
        CREATE INDEX IF NOT EXISTS audit_success_by_email ON login_audit(email COLLATE NOCASE,at DESC,id DESC) WHERE ok=1;
        CREATE TABLE IF NOT EXISTS auth_limits(
          key TEXT PRIMARY KEY, count INTEGER NOT NULL, expires INTEGER NOT NULL);
        CREATE TABLE IF NOT EXISTS upload_reservations(
          id TEXT PRIMARY KEY, user_id INTEGER NOT NULL REFERENCES users ON DELETE CASCADE, size INTEGER NOT NULL, expires INTEGER NOT NULL);
        CREATE TABLE IF NOT EXISTS cast_uploads(
          id TEXT PRIMARY KEY, owner_id INTEGER NOT NULL REFERENCES users ON DELETE CASCADE,
          title TEXT NOT NULL, ext TEXT NOT NULL, size INTEGER NOT NULL, status TEXT NOT NULL,
          error TEXT NOT NULL DEFAULT '', created_at INTEGER NOT NULL, updated_at INTEGER NOT NULL,
          expires INTEGER NOT NULL);
        CREATE INDEX IF NOT EXISTS cast_upload_queue ON cast_uploads(status,created_at);
        CREATE TABLE IF NOT EXISTS cast_devices(
          id TEXT PRIMARY KEY, owner_id INTEGER NOT NULL REFERENCES users ON DELETE CASCADE,
          browser TEXT NOT NULL, label TEXT NOT NULL, last_used INTEGER NOT NULL, UNIQUE(owner_id,browser));
        CREATE INDEX IF NOT EXISTS cast_device_lookup ON cast_devices(browser);
        """)
        if "family" not in {row[1] for row in c.execute("PRAGMA table_info(decks)")}:
            c.execute("ALTER TABLE decks ADD COLUMN family TEXT NOT NULL DEFAULT ''")
        c.execute("CREATE INDEX IF NOT EXISTS decks_by_version ON decks(owner_id,coalesce(nullif(family,''),id),created_at DESC)")
        _migrate_profiles(c)
        if "login_challenge" not in {row[1] for row in c.execute("PRAGMA table_info(mail_outbox)")}:
            c.execute("ALTER TABLE mail_outbox ADD COLUMN login_challenge TEXT")
        c.execute("CREATE UNIQUE INDEX IF NOT EXISTS outbox_login_challenge ON mail_outbox(login_challenge) WHERE login_challenge IS NOT NULL")
        c.execute("""CREATE TRIGGER IF NOT EXISTS login_codes_remove_mail AFTER DELETE ON login_codes
            BEGIN DELETE FROM mail_outbox WHERE user_id=OLD.user_id AND purpose='login-code'
            AND login_challenge=OLD.nonce; END""")
        c.execute("""CREATE TRIGGER IF NOT EXISTS users_revoke_login_codes AFTER UPDATE OF
            email,password,verified,disabled,role,username_key ON users
            WHEN OLD.email IS NOT NEW.email OR OLD.password IS NOT NEW.password OR OLD.verified IS NOT NEW.verified
            OR OLD.disabled IS NOT NEW.disabled OR OLD.role IS NOT NEW.role OR OLD.username_key IS NOT NEW.username_key
            BEGIN DELETE FROM login_codes WHERE user_id=NEW.id; END""")
        email = os.getenv("ADMIN_EMAIL", "").strip().lower()
        if (initial_admin or email) and not c.execute("SELECT 1 FROM users WHERE role='admin'").fetchone():
            email, password, quota = initial_admin or (email, secret_setting("ADMIN_PASSWORD"), USER_QUOTA)
            if not 10 <= len(password) <= 200:
                raise RuntimeError("ADMIN_PASSWORD must contain 10 to 200 characters")
            name, key = normalize_username(os.environ.get("ADMIN_USERNAME", "admin"))
            c.execute("""INSERT INTO users(email,password,role,verified,quota,created_at,username,username_key,profile_completed)
                         VALUES (?,?,'admin',1,?,?,?,?,1)""",
                      (email, password_hash(password), quota, int(time.time()), name, key))


def save_public_sizes(conn, ident, sizes):
    """Store only two unsigned integers per visible page, in reviewed order."""
    if not sizes or any(type(n) is not int or not 0 < n < 2**31
                        for pair in sizes for n in pair):
        return False
    raw = b"".join(struct.pack(">II", w, h) for w,h in sizes)
    return bool(conn.execute("""INSERT OR IGNORE INTO publication_sizes(publication_id,sizes)
        SELECT id,? FROM publications WHERE id=? AND pages=?""",(raw,ident,len(sizes))).rowcount)


def public_sizes(conn, ident, pages):
    row = conn.execute("SELECT sizes FROM publication_sizes WHERE publication_id=?", (ident,)).fetchone()
    if not row or not isinstance(row[0],bytes) or len(row[0]) != pages*8:
        return None
    sizes = list(struct.iter_unpack(">II",row[0]))
    return sizes if all(0 < n < 2**31 for pair in sizes for n in pair) else None


def publication_notes(ident, *, reader=None):
    """Read an already authorized snapshot by public page number, never the private manifest."""
    with (reader or db)() as c:
        return dict(c.execute("SELECT page,notes FROM publication_notes WHERE publication_id=?", (ident,)))


def session_user(conn, credential, *, setup=False):
    user = conn.execute("""SELECT u.* FROM users u JOIN web_sessions s ON u.id=s.user_id
        WHERE s.token=? AND s.expires>? AND u.disabled=0 AND u.verified=1""",
        (credential, int(time.time()))).fetchone()
    return None if setup and user and user["profile_completed"] else user


def get_setup_user(request):
    raw = request.cookies.get(SETUP_COOKIE, "")
    if not raw or len(raw)>140:
        return None
    with db() as conn:
        return session_user(conn, "setup:"+digest(raw), setup=True)


def get_user(request, *, reader=None):
    # HTTP page handlers and the page shell often need the same identity.
    # A WebSocket can live past session revocation and must be checked afresh.
    is_http = request.scope.get("type") == "http"
    if is_http and hasattr(request.state, "catalog_identity"):
        return request.state.catalog_identity
    token = request.cookies.get(COOKIE, "")
    if not token or len(token) > 140:
        return None
    with (reader or db)() as c:
        user = session_user(c, digest(token))
    if is_http:
        request.state.catalog_identity = user
    return user


def require_user(request):
    user = get_user(request)
    if not user:
        raise HTTPException(401, "请先登录")
    return user
