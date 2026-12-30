"""Exercise mobile library and out-of-order preview loads with a disposable local server."""
import asyncio
import json
import os
from pathlib import Path
import secrets
import shutil
import socket
import struct
import tempfile
import time
import zlib

from upload_browser import local_browser


def slide_png(number):
    # Give each preview a distinct naturalWidth, independent of its DOM labels.
    def chunk(name, payload):
        return struct.pack(">I",len(payload))+name+payload+struct.pack(">I",zlib.crc32(name+payload))
    width = 140+number
    return (b"\x89PNG\r\n\x1a\n"+chunk(b"IHDR",struct.pack(">IIBBBBB",width,90,8,2,0,0,0))+
            chunk(b"IDAT",zlib.compress((b"\0"+bytes((33,62,number*6))*width)*90))+chunk(b"IEND",b""))


async def check(temp):
    with socket.socket() as sock:
        sock.bind(("127.0.0.1",0))
        site=f"http://127.0.0.1:{sock.getsockname()[1]}"
    os.environ.update(DATA_DIR=str(temp/"data"),BASE_URL=site,ADMIN_EMAIL="",SMTP_HOST="",NO_PROXY="*",no_proxy="*")
    from app import app
    import database, rooms
    database.init_db()
    rooms.init_rooms()
    token = secrets.token_urlsafe(32)
    ident = "1"*32
    render = database.DECKS/ident/"render"
    (render/"thumbs").mkdir(parents=True)
    slides = []
    for n in range(1,31):
        (render/f"{n}.png").write_bytes(slide_png(n))
        slides.append(dict(image=f"{n}.png",thumb=f"thumbs/{n}.webp",title=f"Slide {n}",
                           notes=f"Notes {n}",hidden=n==3,width=140+n,height=90))
    (render/"manifest.json").write_text(json.dumps({"slides":slides}))
    now = int(time.time())
    with database.db() as c:
        c.execute("""INSERT INTO users(id,email,password,verified,profile_completed,quota,created_at)
                     VALUES(1,'workspace@example.invalid','fixture',1,1,10000000,0)""")
        c.execute("INSERT INTO web_sessions VALUES(?,1,?)",(database.digest(token),now+3600))
        c.executemany("""INSERT INTO decks(id,owner_id,title,ext,size,status,created_at,updated_at)
                         VALUES(?,1,?,'pdf',20,?,10,10)""",
                       [(ident,"预览","ready"),("2"*32,"其他","failed"),("3"*32,"处理中","processing")])
        c.execute("INSERT INTO rooms(id,deck_id,owner_id,created,state) VALUES('workspace-room',?,1,?,?)",
                  (ident,now,json.dumps({**rooms.initial(),"page":4})))
    async with local_browser(app,site,temp,shutil.which("chromium")) as b:
        import base64
        await b.session(token)
        await b.cdp("Emulation.setDeviceMetricsOverride",width=390,height=844,mobile=True,deviceScaleFactor=1)
        await b.cdp("Page.addScriptToEvaluateOnNewDocument",source="""
            window.errors=[];window.addEventListener('error',e=>window.errors.push(e.message));
            window.addEventListener('unhandledrejection',e=>window.errors.push(String(e.reason)));
        """)
        await b.go("/library")
        thumb = await b.js("document.createElement('canvas').toDataURL('image/webp').split(',')[1]")
        for n in range(1,31):
            (render/"thumbs"/f"{n}.webp").write_bytes(base64.b64decode(thumb))
        assert await b.js("document.querySelector('[data-library-results]').dataset.layout==='list'")
        assert await b.js("document.querySelector('[data-recent]').innerText.includes('4 / 29')")
        await b.click("[data-hide-recent]")
        await b.click('[data-layout-choice="grid"]')
        await b.input("[data-library-filter]","failed")
        await b.wait("location.search.includes('status=failed') && document.readyState==='complete'")
        assert await b.js("document.querySelectorAll('.file-row').length===1 && !!document.querySelector('.file-row[data-status=failed]')")
        await b.input("[data-library-filter]","busy")
        await b.wait("location.search.includes('status=busy') && !!document.querySelector('.file-row[data-status=processing]')")
        with database.db() as c:
            c.execute("UPDATE decks SET status='failed' WHERE status='processing'")
        await b.wait("!document.querySelector('.file-row') && document.querySelector('[data-library-total]').dataset.matched==='0'")
        await b.input("[data-library-filter]","all")
        await b.wait("document.querySelector('[data-recent]')?.hidden && document.querySelectorAll('.file-row').length===3")
        assert await b.js("document.querySelector('[data-library-results]').dataset.layout==='grid' && !errors.length")
        print("Mobile layout, hidden page count, dismiss and filtered status changes OK",flush=True)
        await b.cdp("Network.enable")
        await b.cdp("Network.emulateNetworkConditions",offline=False,latency=175,downloadThroughput=300000,
                    uploadThroughput=100000,connectionType="cellular3g")
        path="/decks/"+ident
        await b.go(path)
        await b.js("window.viewer=document.querySelector('.deck-layout [data-viewer]');window.pick=s=>viewer.querySelector(s);true")
        await b.wait("pick('.viewer-image img').naturalWidth===141")
        await b.wait("pick('[data-page-strip] img')?.naturalWidth>0")
        requests = await b.js("performance.getEntriesByType('resource').filter(r=>r.name.includes('/preview/')).map(r=>r.name)")
        full = sum("?thumbnail=1" not in url for url in requests)
        assert full==1 and 2<=len(requests)<12,requests
        await b.click('[data-page-strip] [data-index="2"]')
        await b.wait("!pick('[data-hidden-note]').hidden")
        for page in (7,11,6,24,9):
            await b.click(f'[data-page-strip] [data-index="{page-1}"]')
            await asyncio.sleep(.025)
        await b.wait("!pick('.viewer-image').hasAttribute('aria-busy') && pick('.viewer-image img').naturalWidth===149")
        assert await b.js("""pick('[data-page-notes]').textContent==='Notes 9' &&
          pick('[data-page-title]').textContent==='Slide 9' && pick('[aria-current=page]').dataset.index==='8' &&
          pick('[data-page-label]').textContent==='第 9 页，共 30 页' && pick('[data-page-select]').selectedIndex===8 &&
          pick('[data-hidden-note]').hidden && !pick('.viewer-image img').hidden""")
        (render/"10.png").unlink()
        await b.click(".deck-layout [data-page-next]")
        await b.wait("!pick('.viewer-retry').hidden && pick('.viewer-image img').hidden")
        (render/"10.png").write_bytes(slide_png(10))
        await b.click(".deck-layout [data-page-retry]")
        await b.wait("pick('.viewer-retry').hidden && pick('.viewer-image img').naturalWidth===150")
        await b.click('[data-script-font="1"]')
        assert await b.js("getComputedStyle(pick('[data-page-notes]')).fontSize==='19px' && !errors.length")
        await b.js("pick('[aria-current=page]').focus()")
        await b.cdp("Input.dispatchKeyEvent",type="keyDown",key="End",code="End")
        await b.wait("pick('.viewer-image img').naturalWidth===170 && document.activeElement.dataset.index==='29'")
        assert await b.js("document.documentElement.scrollWidth <= innerWidth")
        print(f"175 ms link: {full} full image, {len(requests)-full} initial thumbnails, rapid navigation, retry, notes and keyboard OK",flush=True)
        await b.cdp("Network.emulateNetworkConditions",offline=False,latency=0,downloadThroughput=-1,uploadThroughput=-1)
        await b.cdp("Page.addScriptToEvaluateOnNewDocument",source="""
            Object.defineProperty(navigator,'connection',{value:{saveData:true}});
        """)
        await b.go("/library")
        await b.go(path)
        await b.wait("document.querySelector('[data-page-strip].numeric')?.children.length===30")
        assert await b.js("""!document.querySelector('[data-page-strip] img') &&
          !performance.getEntriesByType('resource').some(r=>r.name.includes('?thumbnail=')) &&
          getComputedStyle(document.querySelector('[data-page-notes]')).fontSize==='19px' && !errors.length""")
        print("Data saver skips thumbnails, font preference persists",flush=True)


if __name__=="__main__":
    with tempfile.TemporaryDirectory() as folder:
        asyncio.run(check(Path(folder)))
