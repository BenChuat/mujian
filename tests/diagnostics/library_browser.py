"""Exercise file-list conversion updates using local Chromium, a disposable SQLite DB and loopback HTTP.

Run PYTHONPATH=. python tests/diagnostics/library_browser.py --chromium /path/to/chromium.
"""
import argparse
import asyncio
from contextlib import asynccontextmanager
import json
import os
from pathlib import Path
import secrets
import shutil
import socket
import tempfile
import time
from urllib.parse import urlencode

from account_browser import avatar_png
from upload_browser import local_browser


def row(ident):
    return f'.file-row[data-deck-id="{ident}"]'


async def wait_state(browser, ident, status):
    selector = json.dumps(row(ident))
    try:
        await browser.wait(f"document.querySelector({selector})?.dataset.status==={json.dumps(status)}")
    except AssertionError:
        print("Library update diagnostics",await browser.js("""({online:navigator.onLine,hidden:document.hidden,
            states:[...document.querySelectorAll('[data-deck-id]')].map(row=>row.dataset.status),
            notice:document.querySelector('[data-library-notice]')?.textContent,
            queries:performance.getEntriesByType('resource').filter(r=>r.name.includes('/api/decks/status?')).length})"""),
            flush=True)
        raise
    badge = json.dumps(row(ident) + ' [data-conversion-badge]')
    labels = {"queued":"待转换","processing":"转换中","ready":"可放映","failed":"转换失败"}
    assert await browser.js(f"document.querySelector({badge}).textContent.trim()") == labels[status]


def change_state(ident, status):
    from database import DECKS, db
    if status == "ready":
        render = DECKS / ident / "render"
        render.mkdir(parents=True, exist_ok=True)
        (render / "slide.png").write_bytes(avatar_png())
        (render / "manifest.json").write_text(json.dumps({
            "slides":[{"image":"slide.png","notes":"fixture","hidden":False}],
            "width":168,"height":96,"files":["slide.png"],
        }))
    with db() as conn:
        conn.execute("UPDATE decks SET status=?,error=?,updated_at=? WHERE id=?",
                     (status,"隔离测试" if status=="failed" else "",int(time.time()),ident))


async def select_file(browser, path):
    await browser.click('[data-open="upload"]')
    doc = await browser.cdp("DOM.getDocument")
    node = await browser.cdp("DOM.querySelector",nodeId=doc["root"]["nodeId"],selector='#upload-form input[type="file"]')
    await browser.cdp("DOM.setFileInputFiles",nodeId=node["nodeId"],files=[str(path)])
    await browser.wait("document.querySelector('#upload-form input[type=file]').files.length===1")


async def empty_list_upload(browser, path):
    await browser.go("/library")
    assert await browser.js("document.querySelector('.file-row')===null")
    await browser.js("window.addEventListener('pageshow', e=>window.testRestored=e.persisted)")
    await select_file(browser,path)
    await browser.submit("#upload-form")
    await browser.wait("location.pathname.startsWith('/decks/')")
    ident = await browser.js("location.pathname.split('/').pop()")
    change_state(ident,"ready")
    await browser.js("history.back()")
    await browser.at("/library")
    await wait_state(browser,ident,"ready")
    assert await browser.js("document.querySelector('.file-title a').textContent") == path.stem
    print("Initially empty library shows newly uploaded document on Back; BFCache restored:",
          bool(await browser.js("window.testRestored")), flush=True)
    if not await browser.js("window.testRestored"):
        # This Chromium build may exclude no-store documents from its navigation
        # cache. Replay the page lifecycle against a genuinely stale list as well.
        from database import db
        await browser.go("/library?q=restored")
        assert await browser.js("document.querySelector('.file-row')===null")
        await browser.input(".list-tools input[type=search]","尚未提交")
        await select_file(browser,path)
        await browser.js("window.dispatchEvent(new PageTransitionEvent('pagehide',{persisted:true}))")
        with db() as conn:
            conn.execute("UPDATE decks SET title='restored' WHERE id=?", (ident,))
        await browser.js("""sessionStorage.setItem('ppt-library-upload','fixture-change');
                         window.dispatchEvent(new PageTransitionEvent('pageshow',{persisted:true}))""")
        await wait_state(browser,ident,"ready")
        assert await browser.js("document.querySelector('.list-tools input[type=search]').value")=="尚未提交"
        assert await browser.js("document.querySelector('#upload').open && document.querySelector('#upload-form input[type=file]').files.length===1")
        await browser.click('#upload button[data-close]')
        print("Simulated persisted pageshow reconciled stale search results without losing selected file",flush=True)


@asynccontextmanager
async def background_tab(browser):
    own_tab = (await browser.cdp("Target.getTargetInfo"))["targetInfo"]["targetId"]
    other_tab = (await browser.cdp("Target.createTarget",url="about:blank"))["targetId"]
    try:
        await browser.cdp("Target.activateTarget",targetId=other_tab)
        await browser.wait("document.hidden")
        yield
    finally:
        await browser.cdp("Target.activateTarget",targetId=own_tab)
        await browser.cdp("Target.closeTarget",targetId=other_tab)
        await browser.wait("!document.hidden")


async def exercise(browser, label, uid, other, requests, upload):
    from database import db
    ids = [secrets.token_hex(16) for _ in range(3)]
    first,second,private = ids
    with db() as conn:
        for n,ident in enumerate(ids):
            conn.execute("""INSERT INTO decks(id,owner_id,title,ext,size,status,created_at,updated_at)
                            VALUES(?,?,?,'pdf',100,'queued',10,10)""",
                         (ident,other if ident==private else uid, f"{label} 组会 {n+1}"))

    start = len(requests)
    await browser.go("/library?"+urlencode({"q":label}))
    assert await browser.js("document.querySelectorAll('.file-row').length") == 2
    await wait_state(browser,first,"queued")
    await browser.input(".list-tools input[type=search]","未提交的搜索词")
    await select_file(browser,upload)
    await browser.js("window.testOriginalRow=document.querySelector('.file-row')")
    change_state(first,"processing")
    await wait_state(browser,first,"processing")
    assert any(set(batch)=={first,second} for batch in requests[start:]), requests[start:]
    assert all(private not in batch for batch in requests[start:])

    async with background_tab(browser):
        await asyncio.sleep(.3)  # Let a request already on the wire reach the server.
        count = len(requests)
        change_state(first,"ready")
        change_state(second,"failed")
        await asyncio.sleep(5.2)
        assert len(requests)==count, "Hidden document kept polling"
    await wait_state(browser,first,"ready")
    await wait_state(browser,second,"failed")
    assert await browser.js("window.testOriginalRow.isConnected")
    assert await browser.js("document.querySelector('.list-tools input[type=search]').value")=="未提交的搜索词"
    assert await browser.js("document.querySelector('#upload').open && document.querySelector('#upload-form input[type=file]').files[0].name")==upload.name
    await browser.click('#upload button[data-close]')
    img = json.dumps(row(first)+" .cover img[data-cover]")
    await browser.wait(f"document.querySelector({img})?.complete && document.querySelector({img}).naturalWidth>0")
    assert await browser.js(f"document.querySelector({img}).decode().then(()=>document.querySelector({img}).naturalWidth)") == 168
    assert await browser.js("document.querySelector("+json.dumps(row(second)+" button[data-room]")+")===null")
    assert await browser.js("document.querySelector("+json.dumps(row(second)+" img[data-cover]")+")===null")
    count = len(requests)
    await asyncio.sleep(5.2)
    assert len(requests)==count, "Terminal rows kept polling"

    async with background_tab(browser):
        change_state(second,"processing")
    await wait_state(browser,second,"processing")
    await browser.go("/gallery")
    change_state(second,"failed")
    await browser.js("history.back()")
    await browser.at("/library")
    await wait_state(browser,second,"failed")
    async with background_tab(browser):
        change_state(second,"queued")
    await wait_state(browser,second,"queued")
    with db() as conn:
        conn.execute("DELETE FROM decks WHERE id=?", (second,))
    await browser.wait("document.querySelector("+json.dumps(row(second))+")===null")
    await browser.click(row(first)+" button[data-room]")
    await browser.wait("location.pathname.startsWith('/show/')")
    room = await browser.js("location.pathname.split('/').pop()")
    with db() as conn:
        created = conn.execute("SELECT deck_id,owner_id FROM rooms WHERE id=?",(room,)).fetchone()
    assert tuple(created)==(first,uid)
    print(label,"batched active rows; hidden and terminal silence; decoded cover; preserved search/dialog/file; "
          "retried and removed rows; real owned room opened",flush=True)


async def run(temp, chromium):
    with socket.socket() as sock:
        sock.bind(("127.0.0.1",0))
        port=sock.getsockname()[1]
    site=f"http://127.0.0.1:{port}"
    os.environ.update(DATA_DIR=str(temp/"data"),BASE_URL=site,ADMIN_EMAIL="",SMTP_HOST="",NO_PROXY="*",no_proxy="*")
    from app import app
    import database
    database.init_db()
    token=secrets.token_urlsafe(32)
    with database.db() as conn:
        accounts = [conn.execute("""INSERT INTO users(email,password,verified,profile_completed,quota,created_at)
                                    VALUES(?,'fixture',1,1,1000000,0)""",(mail+"@example.invalid",)).lastrowid
                    for mail in ("owner","other")]
        conn.execute("INSERT INTO web_sessions VALUES(?,?,?)",(database.digest(token),accounts[0],int(time.time())+3600))
    requests=[]

    @app.middleware("http")
    async def observe(request, handler):
        if request.url.path=="/api/decks/status":
            requests.append(tuple(request.query_params.get("ids","").split(",")))
        return await handler(request)

    upload=temp/"new-deck.pdf"
    upload.write_bytes(b"%PDF-1.4\n%%EOF")
    async with local_browser(app,site,temp,chromium) as browser:
        print("Chromium navigator.onLine:",await browser.js("navigator.onLine"),flush=True)
        await browser.session(token)
        await empty_list_upload(browser,upload)
        for label,width,height in (("desktop",1280,800),("mobile",390,844)):
            await browser.cdp("Emulation.setDeviceMetricsOverride",width=width,height=height,
                              deviceScaleFactor=1,mobile=label=="mobile")
            await exercise(browser,label,*accounts,requests,upload)


if __name__=="__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--chromium",default=shutil.which("chromium"))
    args=parser.parse_args()
    if not args.chromium:
        parser.error("Specify --chromium")
    with tempfile.TemporaryDirectory(prefix="ppt-library-browser-") as temp:
        asyncio.run(run(Path(temp),args.chromium))
