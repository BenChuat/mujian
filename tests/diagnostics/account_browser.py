"""Run with PYTHONPATH=. python tests/diagnostics/account_browser.py [--screenshots DIR] [--login-only].

Uses the application's dependencies, local Chromium, loopback HTTP and a disposable
SQLite database. The mail dispatcher is disabled. Verification tokens stay in memory.
"""
import argparse
import asyncio
import base64
from contextlib import closing
import json
import os
from pathlib import Path
import secrets
import shutil
import socket
import sqlite3
import struct
import subprocess
import tempfile
import threading
import time
import urllib.request
from unittest.mock import patch
from urllib.parse import urlencode
import zlib

import uvicorn
import websockets


LEGACY_PASSWORD = "Existing-password-29"
TARGET = "/library?q=account-review"


def legacy_database(path):
    from database import digest, password_hash
    token = secrets.token_urlsafe(22)
    with closing(sqlite3.connect(path)) as c, c:
        c.executescript("""
          CREATE TABLE users(id INTEGER PRIMARY KEY,email TEXT UNIQUE NOT NULL COLLATE NOCASE,
            password TEXT NOT NULL,role TEXT NOT NULL DEFAULT 'user',verified INTEGER NOT NULL DEFAULT 0,
            disabled INTEGER NOT NULL DEFAULT 0,quota INTEGER NOT NULL,created_at INTEGER NOT NULL);
          CREATE TABLE web_sessions(token TEXT PRIMARY KEY,user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,expires INTEGER NOT NULL);
          CREATE TABLE login_audit(id INTEGER PRIMARY KEY,email TEXT NOT NULL,ok INTEGER NOT NULL,ip TEXT NOT NULL,region TEXT NOT NULL,at INTEGER NOT NULL);
        """)
        hashed = password_hash(LEGACY_PASSWORD)
        c.executemany("INSERT INTO users(id,email,password,verified,quota,created_at) VALUES(?,?,?,1,1000000,0)",
                      [(i,f"legacy{i}@example.invalid",hashed) for i in range(1,5)])
        c.execute("INSERT INTO web_sessions VALUES(?,1,?)",(digest(token),int(time.time())+86400))
        c.executemany("INSERT INTO login_audit(email,ok,ip,region,at) VALUES(?,?,'127.0.0.1','',1)",
                      [("legacy2@example.invalid",1),("legacy4@example.invalid",0)])
    return token


def avatar_png():
    def segment(name,data):
        return struct.pack(">I",len(data))+name+data+struct.pack(">I",zlib.crc32(name+data))
    width,height=168,96
    rows=b"".join(b"\0"+b"".join(bytes((50+x%100,64+y,182)) for x in range(width)) for y in range(height))
    return b"\x89PNG\r\n\x1a\n"+segment(b"IHDR",struct.pack(">IIBBBBB",width,height,8,2,0,0,0))+segment(b"IDAT",zlib.compress(rows))+segment(b"IEND",b"")


def mail_token(db_path,email,purpose):
    with closing(sqlite3.connect(db_path)) as c, c:
        row=c.execute("SELECT token FROM mail_outbox WHERE recipient=? AND purpose=?",(email,purpose)).fetchone()
    assert row,"Expected a verification token in the isolated outbox"
    return row[0]


class Browser:
    def __init__(self,ws,site,shots):
        self.ws,self.site,self.shots=ws,site,shots
        self.sequence=0

    async def cdp(self,method,**params):
        self.sequence+=1
        await self.ws.send(json.dumps({"id":self.sequence,"method":method,"params":params}))
        while True:
            response=json.loads(await asyncio.wait_for(self.ws.recv(),30))
            if response.get("id")==self.sequence:
                assert "error" not in response,(method,response.get("error"))
                return response["result"]

    async def js(self,source):
        result=await self.cdp("Runtime.evaluate",expression=source,returnByValue=True,awaitPromise=True)
        if result.get("exceptionDetails"):
            raise AssertionError(result["exceptionDetails"]["exception"].get("description","browser expression failed"))
        return result["result"].get("value")

    async def wait(self,condition):
        for _ in range(180):
            try:
                if await self.js("Promise.resolve("+condition+").then(Boolean)"):
                    return
            except AssertionError:
                pass
            await asyncio.sleep(.08)
        raise AssertionError(f"Timed out at {await self.js('location.pathname')} waiting for {condition}")

    async def at(self,path):
        await self.wait("location.pathname==="+json.dumps(path)+" && document.readyState==='complete'")

    async def go(self,path, *, destination=None):
        await self.cdp("Page.navigate",url=self.site+path)
        await self.at(destination or path.split("#")[0].split("?")[0])

    async def input(self,selector,value):
        await self.js("((el,val)=>{el.value=val;el.dispatchEvent(new Event('input',{bubbles:true}));el.dispatchEvent(new Event('change',{bubbles:true}))})(document.querySelector("+json.dumps(selector)+"),"+json.dumps(value)+")")

    async def click(self,selector):
        await self.js("document.querySelector("+json.dumps(selector)+").click()")

    async def submit(self,form):
        await self.js("document.querySelector("+json.dumps(form)+").querySelector('button[type=submit],button.primary').click()")

    async def fetch(self,path,method="GET",data=None):
        options={"method":method,"redirect":"manual"}
        if data is not None:
            options.update(headers={"Content-Type":"application/json"},body=json.dumps(data))
        return await self.js("fetch("+json.dumps(path)+","+json.dumps(options)+").then(async r=>({status:r.status,type:r.headers.get('content-type')}))")

    async def avatar(self,suffix=""):
        return await self.js("""(async()=>{
          const r=await fetch('/api/profile/avatar' + %s,{cache:'no-store'});
          const b=await r.blob();const img=new Image();const url=URL.createObjectURL(b);
          try{img.src=url;await img.decode();return {type:b.type,width:img.naturalWidth,height:img.naturalHeight,
            hash:Array.from(new Uint8Array(await crypto.subtle.digest('SHA-256',await b.arrayBuffer()))).join(',')};}
          finally{URL.revokeObjectURL(url);}
        })()"""%json.dumps(suffix))

    async def upload(self,filename):
        root=await self.cdp("DOM.getDocument")
        node=await self.cdp("DOM.querySelector",nodeId=root["root"]["nodeId"],selector="input[name=avatar_file]")
        await self.cdp("DOM.setFileInputFiles",nodeId=node["nodeId"],files=[str(filename)])

    async def screenshot(self,name):
        if not self.shots:
            return
        await self.js("document.fonts.ready.then(()=>true)")
        await asyncio.sleep(.25)
        data=await self.cdp("Page.captureScreenshot",format="png")
        (self.shots/(name+".png")).write_bytes(base64.b64decode(data["data"]))

    async def cookie(self,name):
        cookies=(await self.cdp("Network.getCookies",urls=[self.site]))["cookies"]
        return next((c["value"] for c in cookies if c["name"]==name),None)

    async def session(self,token=None):
        await self.cdp("Network.clearBrowserCookies")
        if token:
            await self.cdp("Network.setCookie",name="ppt_session",value=token,url=self.site,httpOnly=True)

    async def login(self,identifier,password):
        form="form[data-json='/api/auth/login']"
        await self.input(form+" input[name=identifier]",identifier)
        await self.input(form+" input[name=password]",password)
        await self.submit(form)


async def scenario(browser,layout,db_path,png):
    b=browser
    email=f"{layout}@example.invalid"
    pwd="First-password-25"
    fresh="Changed-password-91"
    username="讲者_"+layout
    renamed="分享_"+layout
    await b.session()
    await b.go("/register")
    register="form[data-json='/api/auth/register']"
    await b.input(register+" input[name=email]",email)
    await b.input(register+" input[name=password]",pwd)
    await b.submit(register)
    await b.wait("document.querySelector('form .feedback').textContent.length>0")
    await b.go("/verify-email#"+urlencode({"token":mail_token(db_path,email,"verify")}))
    with closing(sqlite3.connect(db_path)) as c, c:
        assert c.execute("SELECT verified FROM users WHERE email=?",(email,)).fetchone()==(0,)
    await b.submit("form[data-json='/api/auth/verify']")
    await b.at("/login")
    await b.wait("document.querySelector('[name=identifier]').value==="+json.dumps(email))
    assert not await b.js("location.hash")
    assert await b.js("document.activeElement.name==='password'")
    await b.screenshot("verified-"+layout)
    await b.go("/login?"+urlencode({"next":TARGET}))
    await b.login(email,pwd)
    await b.at("/profile/setup")
    await b.wait("document.querySelector('form[data-profile]')")
    initial=await b.js("document.querySelector('[name=username]').value")
    assert initial and email not in initial
    assert (await b.avatar())["type"].startswith("image/svg+xml")
    assert not await b.cookie("ppt_session")
    before=await b.fetch("/api/decks/nonexistent/status")
    assert before["status"] in (401,403),before
    assert await b.cookie("ppt_profile_setup")
    assert await b.js("document.documentElement.scrollWidth<=innerWidth")
    await b.screenshot("setup-"+layout)
    await b.input("[name=username]","")
    await b.submit("form[data-profile]")
    assert await b.js("location.pathname==='/profile/setup' && !document.querySelector('[name=username]').checkValidity()")
    assert 400 <= (await b.fetch("/api/profile","POST",{"username":"","next":TARGET}))["status"] < 500
    with closing(sqlite3.connect(db_path)) as c, c:
        taken=c.execute("SELECT username FROM users WHERE id=1").fetchone()[0]
    assert (await b.fetch("/api/profile","POST",{"username":taken}))["status"]==409
    # Desktop accepts the generated values. Mobile changes the name during onboarding.
    first=initial if layout=="desktop" else username
    await b.input("[name=username]",first)
    await b.submit("form[data-profile]")
    await b.at("/library")
    assert await b.js("location.pathname+location.search")==TARGET
    assert not await b.cookie("ppt_profile_setup")
    first_session=await b.cookie("ppt_session")
    assert first_session
    profile_link="header nav[aria-label='主导航'] > a[href='/profile']"
    assert await b.js("""(()=>{const el=document.querySelector("header nav a[href='/profile']"),r=el.getBoundingClientRect();
        return !el.closest('details') && r.height>=44 && r.x>=0 && r.right<=innerWidth && el.contains(document.elementFromPoint(r.x+r.width/2,r.y+r.height/2))})()""")
    if layout=="desktop":
        await b.js("document.querySelector("+json.dumps(profile_link)+").focus()")
        for key_event in ("keyDown","keyUp"):
            await b.cdp("Input.dispatchKeyEvent",type=key_event,key="Enter",code="Enter",windowsVirtualKeyCode=13)
    else:
        await b.click(profile_link)
    await b.at("/profile")
    assert await b.js("document.querySelector("+json.dumps(profile_link)+").getAttribute('aria-current')==='page'")
    assert await b.js("document.querySelector('[name=username]').value")==first
    await b.input("[name=username]",renamed)
    draft="draft@example.invalid"
    await b.input("[data-change-email] [name=new_email]",draft)
    await b.upload(png)
    await b.wait("!document.querySelector('form[data-profile] button.primary').disabled")
    await b.submit("form[data-profile]")
    await b.wait("document.querySelector('[data-account-name]').textContent==="+json.dumps(renamed))
    assert await b.js("document.querySelector('[data-change-email] [name=new_email]').value")==draft
    custom=await b.avatar()
    assert (custom["type"],custom["width"],custom["height"])==("image/png",128,128),custom
    assert (await b.avatar("?size=small"))["width"]==48
    await b.go("/profile")
    assert await b.js("document.querySelector('[name=username]').value")==renamed
    assert (await b.avatar())["hash"]==custom["hash"]
    assert await b.js("document.documentElement.scrollWidth<=innerWidth")
    await b.screenshot("profile-"+layout)
    await b.session()
    await b.go("/login")
    await b.login(renamed,pwd)
    await b.at("/library")
    second_session=await b.cookie("ppt_session")
    assert second_session and second_session!=first_session
    await b.go("/profile")
    password_form="form[data-json='/api/profile/password']"
    code_input=password_form+" [name=code]"
    send_code="[data-password-code-send]"
    assert await b.js("!document.querySelector("+json.dumps(password_form+" [name=current_password]")+")")
    assert await b.js("document.querySelector('#password-code-help strong').textContent")==email
    if layout=="mobile":
        await b.js("document.querySelector('[data-change-password]').closest('section').scrollIntoView({block:'start'})")
    await b.screenshot("password-code-"+layout)
    await b.click(send_code)
    await b.wait("document.querySelector('[data-password-code-send]').textContent.includes('秒后重发')")
    assert await b.js("document.activeElement.name==='code'")
    code=mail_token(db_path,email,"password-change-code")
    assert len(code)==6 and code.isdigit()
    await b.go("/profile")
    await b.wait("document.querySelector('[data-password-code-send]').disabled")
    # A tab without a local timer must honor the server's cooldown response.
    await b.js("Object.keys(sessionStorage).filter(k=>k.startsWith('ppt-password-code-until-')).forEach(k=>sessionStorage.removeItem(k))")
    await b.go("/profile")
    await b.wait("!document.querySelector('[data-password-code-send]').disabled")
    await b.click(send_code)
    await b.wait("document.querySelector('[data-password-code-send]').textContent.includes('秒后重发') && document.querySelector('[data-change-password] .feedback').classList.contains('error')")
    # Advance both sides of the real resend control only in this disposable fixture.
    from database import digest
    with closing(sqlite3.connect(db_path)) as conn, conn:
        uid=conn.execute("SELECT id FROM users WHERE email=?",(email,)).fetchone()[0]
        conn.execute("UPDATE auth_limits SET expires=0 WHERE key=?", (digest("profile-password-resend:"+str(uid)),))
    await b.js("const realNow=Date.now.bind(Date);Date.now=()=>realNow()+61000;document.dispatchEvent(new Event('visibilitychange'))")
    await b.wait("document.querySelector('[data-password-code-send]').textContent==='重新获取'")
    await b.click(send_code)
    await b.wait("document.querySelector('[data-password-code-send]').textContent.includes('秒后重发') && !document.querySelector('[data-change-password] .feedback').classList.contains('error')")
    superseded,code=code,mail_token(db_path,email,"password-change-code")
    assert code!=superseded
    await b.input(code_input,superseded)
    await b.input(password_form+" [name=new_password]",fresh)
    await b.input(password_form+" [name=confirm_password]",fresh+"x")
    await b.submit(password_form)
    assert await b.js("!document.querySelector('[name=confirm_password]').checkValidity()")
    await b.input(password_form+" [name=confirm_password]",fresh)
    await b.js("document.querySelector('[data-change-password]').requestSubmit()")
    await b.wait("document.querySelector('[data-change-password] .feedback').classList.contains('error') && !document.querySelector('[data-change-password]').dataset.pending")
    await b.input(code_input,code)
    await b.submit(password_form)
    await b.wait("!document.querySelector('[data-change-password] [name=code]').value && !document.querySelector('[data-change-password]').dataset.pending")
    assert await b.js("document.querySelector('[data-password-code-send]').disabled && !document.querySelector('[data-change-password] [type=submit]').disabled")
    await b.at("/profile")
    assert (await b.fetch("/api/profile/avatar"))["status"]==200
    await b.session(first_session)
    assert (await b.fetch("/api/profile/avatar"))["status"] in (401,403)
    await b.go("/login")
    await b.login(email,pwd)
    await b.wait("document.querySelector('form .feedback').classList.contains('error')")
    await b.login(email,fresh)
    await b.at("/library")
    assert (await b.avatar())["hash"]==custom["hash"]
    await b.go("/profile")
    await b.click("[data-avatar-default]")
    await b.submit("form[data-profile]")
    await b.wait("document.querySelector('form[data-profile][data-custom=\"0\"]') && document.readyState==='complete'")
    await b.wait("fetch('/api/profile/avatar',{cache:'no-store'}).then(r=>r.headers.get('content-type').includes('svg'))")
    await change_email(b,db_path,email,fresh)
    print(layout,"registration, verification, login, required profile, avatar, username, password and verified email change passed",flush=True)


async def change_email(b,db_path,email,password):
    new_email="updated-"+email
    current=await b.cookie("ppt_session")
    form="form[data-json='/api/profile/email']"
    await b.click(".email-change summary")
    await b.input(form+" [name=new_email]",new_email)
    await b.input(form+" [name=current_password]",password)
    await b.submit(form)
    await b.wait("document.querySelector("+json.dumps(form+" .feedback")+").textContent && !document.querySelector("+json.dumps(form+" button[type=submit]")+").disabled")
    token=mail_token(db_path,new_email,"change-email")
    await b.session()
    await b.go("/login")
    await b.login(new_email,password)
    await b.wait("document.querySelector('form .feedback').classList.contains('error')")
    await b.login(email,password)
    await b.at("/library")
    additional=await b.cookie("ppt_session")
    await b.go("/verify-email#"+urlencode({"token":token}))
    await b.submit("form[data-json='/api/auth/verify']")
    await b.at("/login")
    await b.wait("document.querySelector('[name=identifier]').value==="+json.dumps(new_email))
    assert not await b.js("location.hash")
    for old_session in (current,additional):
        await b.session(old_session)
        assert (await b.fetch("/api/profile/avatar"))["status"] in (401,403)
    await b.go("/login")
    await b.login(email,password)
    await b.wait("document.querySelector('form .feedback').classList.contains('error')")
    await b.login(new_email,password)
    await b.at("/library")


async def migration(b,legacy_token):
    await b.session(legacy_token)
    await b.go("/library")
    await b.go("/profile")
    assert await b.js("document.querySelector('[name=username]').value.length>=2")
    await b.session()
    await b.go("/login")
    await b.login("legacy2@example.invalid",LEGACY_PASSWORD)
    await b.at("/library")
    for user_id in (3,4):
        await b.session()
        await b.go("/login")
        await b.login(f"legacy{user_id}@example.invalid",LEGACY_PASSWORD)
        await b.at("/profile/setup")
        assert not await b.cookie("ppt_session")
        assert await b.cookie("ppt_profile_setup")
        await b.click(".logout-button")
        await b.at("/login")
        assert not await b.cookie("ppt_profile_setup")
    print("migration passed for prior sessions, successful logins, and accounts with zero successful logins",flush=True)


async def login_methods(b, layout, db_path):
    from database import digest, password_hash
    for role in ("user", "admin"):
        email = f"login-{layout}-{role}@example.invalid"
        password = secrets.token_urlsafe(24)
        deck = f"login-deck-{layout}-{role}"
        with closing(sqlite3.connect(db_path)) as conn, conn:
            user_id = conn.execute("""INSERT INTO users(email,password,role,verified,profile_completed,quota,created_at)
                VALUES(?,?,?,1,1,1000000,0)""", (email,password_hash(password),role)).lastrowid
            name = conn.execute("SELECT username FROM users WHERE id=?", (user_id,)).fetchone()[0]
            conn.execute("""INSERT INTO decks(id,owner_id,title,ext,size,status,created_at,updated_at)
                VALUES(?,?,'测试演示','pdf',1,'ready',0,0)""", (deck,user_id))
        render = db_path.parent / "decks" / deck / "render"
        render.mkdir(parents=True)
        (render / "1.png").write_bytes(avatar_png())
        (render / "manifest.json").write_text(json.dumps({"slides":[{"image":"1.png"}]}))
        await b.session()
        await b.go("/login")
        destination = "/admin" if role == "admin" else "/library"
        assert await b.js("!document.querySelector('a[href^=\"/admin/login\"]')")
        await b.click("#password-tab")
        await b.screenshot(f"login-{layout}-{role}-password")
        await b.input("#password-login [name=identifier]", name)
        await b.input("#password-login [name=password]", password)
        await b.submit("#password-login form")
        await b.at(destination)
        await b.go("/login",destination=destination)
        private_path = "/decks/" + deck
        resume_login = "/login?" + urlencode({"next":private_path})
        await b.go(resume_login,destination=private_path)
        assert await b.js("""(()=>{const el=document.querySelector('.logout-button'),r=el.getBoundingClientRect();
            return !el.closest('details') && r.height>=44 && r.right<=innerWidth && el.contains(document.elementFromPoint(r.x+r.width/2,r.y+r.height/2))})()""")
        await b.click(".logout-button")
        await b.at("/login")
        assert not await b.cookie("ppt_session")
        await b.go(private_path,destination="/login")
        assert await b.js("new URL(location.href).searchParams.get('next')") == private_path
        await b.js("document.querySelector('#password-tab').focus()")
        for event in ("keyDown","keyUp"):
            await b.cdp("Input.dispatchKeyEvent",type=event,key="ArrowRight",code="ArrowRight",windowsVirtualKeyCode=39)
        assert await b.js("document.activeElement.id==='code-tab' && !document.querySelector('#code-login').hidden")
        assert await b.js("document.documentElement.scrollWidth<=innerWidth")
        await b.screenshot(f"login-{layout}-{role}-code")
        await b.input("#code-login [name=email]",email)
        await b.click("[data-send-code]")
        await b.wait("document.querySelector('[data-send-code]').textContent.includes('秒后重发')")
        assert await b.js("document.activeElement.id==='login-code'")
        def current_code():
            with closing(sqlite3.connect(db_path)) as conn, conn:
                return conn.execute("""SELECT o.token FROM login_codes l JOIN mail_outbox o ON o.login_challenge=l.nonce
                    WHERE l.user_id=? AND l.scope='user'""", (user_id,)).fetchone()[0]
        original = current_code()
        await b.go(resume_login)
        await b.wait("!document.querySelector('#code-login').hidden && document.querySelector('[data-send-code]').disabled")
        with closing(sqlite3.connect(db_path)) as conn, conn:
            conn.execute("UPDATE auth_limits SET expires=0 WHERE key=?", (digest("code-cooldown:user:"+email),))
        await b.js("const realNow=Date.now.bind(Date);Date.now=()=>realNow()+61000;document.dispatchEvent(new Event('visibilitychange'))")
        await b.wait("document.querySelector('[data-send-code]').textContent==='重新获取'")
        await b.click("[data-send-code]")
        await b.wait("document.querySelector('[data-send-code]').textContent.includes('秒后重发')")
        code = current_code()
        assert code != original
        await b.input("#login-code",code)
        await b.submit("#code-login form")
        await b.at(private_path)
        assert await b.js("document.querySelector('h1').textContent") == "测试演示"
        await b.go("/history/"+deck if role == "user" else "/admin/rooms")
        await b.click(".logout-button")
        await b.at("/login")
        assert not await b.cookie("ppt_session")
    print(layout, "password and email code passed for both roles, including keyboard, cooldown, resend, archive and admin logout", flush=True)


async def check(options,temp):
    with socket.socket() as sock:
        sock.bind(("127.0.0.1",0))
        site_port=sock.getsockname()[1]
    site=f"http://127.0.0.1:{site_port}"
    data=temp/"data"
    data.mkdir()
    os.environ.update(DATA_DIR=str(data),BASE_URL=site,ADMIN_EMAIL="",NO_PROXY="*",no_proxy="*",
                      SMTP_HOST="127.0.0.1",SMTP_PORT="1")
    db_path=data/"platform.db"
    legacy_token=legacy_database(db_path)
    from app import app
    import catalog
    png=temp/"sample-avatar.png"
    png.write_bytes(avatar_png())
    profile=temp/"chromium-profile"
    log=temp/"chrome.log"
    flags=[options.chromium,"--headless=new","--disable-background-networking","--disable-dev-shm-usage",
           "--disable-gpu","--disable-extensions","--no-first-run","--remote-debugging-port=0",
           "--user-data-dir="+str(profile),"about:blank"]
    if os.geteuid()==0:
        flags.insert(1,"--no-sandbox")
    config=uvicorn.Config(app,host="127.0.0.1",port=site_port,log_level="error",access_log=False,ws="none")
    service=uvicorn.Server(config)
    with patch.object(catalog,"send_one_mail",return_value=None),log.open("w") as error_log:
        thread=threading.Thread(target=service.run,daemon=True)
        thread.start()
        chrome=subprocess.Popen(flags,stdout=subprocess.DEVNULL,stderr=error_log)
        try:
            port_file=profile/"DevToolsActivePort"
            for _ in range(1800):
                try:
                    lines = port_file.read_text().splitlines()
                except FileNotFoundError:
                    lines = []
                if lines and lines[0].isdigit() and service.started:
                    port = int(lines[0])
                    break
                if chrome.poll() is not None or not thread.is_alive():
                    raise RuntimeError("Isolated server or Chromium failed to start")
                await asyncio.sleep(.1)
            else:
                raise RuntimeError("Chromium debugging endpoint did not become ready")
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/json/list",timeout=10) as response:
                tab=next(item for item in json.load(response) if item["type"]=="page")
            async with websockets.connect(tab["webSocketDebuggerUrl"],max_size=20_000_000) as ws:
                b=Browser(ws,site,options.screenshots)
                await b.cdp("Page.enable")
                await b.cdp("Network.enable")
                for mode,w,h in (("desktop",1280,800),("mobile",320,667)):
                    await b.cdp("Emulation.setDeviceMetricsOverride",width=w,height=h,deviceScaleFactor=1,mobile=mode=="mobile")
                    await login_methods(b,mode,db_path)
                    if not options.login_only:
                        await scenario(b,mode,db_path,png)
                if not options.login_only:
                    await migration(b,legacy_token)
        finally:
            chrome.terminate()
            try:
                chrome.wait(timeout=10)
            except subprocess.TimeoutExpired:
                chrome.kill()
                chrome.wait()
            service.should_exit=True
            thread.join(timeout=10)


if __name__=="__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--chromium",default=shutil.which("chromium") or shutil.which("google-chrome"))
    parser.add_argument("--screenshots",type=Path)
    parser.add_argument("--login-only",action="store_true",help="Only test the password/code login and logout flows")
    options=parser.parse_args()
    if not options.chromium:
        parser.error("Supply a local Chromium executable using --chromium")
    if options.screenshots:
        options.screenshots.mkdir(parents=True,exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="ppt-account-browser-") as temp_dir:
        asyncio.run(check(options,Path(temp_dir)))
