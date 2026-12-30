"""Run with PYTHONPATH=. python tests/diagnostics/upload_browser.py --chromium /path/to/chromium [--pptx FILE]."""
import argparse
import asyncio
from contextlib import asynccontextmanager
import json
import os
from pathlib import Path
import secrets
import shutil
import socket
import subprocess
import tempfile
import threading
import time
import urllib.request
from urllib.parse import urlsplit

from starlette.responses import HTMLResponse, JSONResponse, RedirectResponse
import uvicorn
import websockets

from account_browser import Browser


class UploadFixture:
    def __init__(self):
        self.reset()

    def reset(self, health=(200,), response='real'):
        self.health=list(health)
        self.response=response
        self.probes=0
        self.posts=[]

    async def intercept(self, req, next_handler):
        if req.url.path=='/healthz':
            self.probes+=1
            status=self.health.pop(0) if len(self.health)>1 else self.health[0]
            if status=='slow':
                await asyncio.sleep(2)
                status=200
            if status!=200:
                return HTMLResponse('<h1>Gateway unavailable</h1>',status)
            return await next_handler(req)
        if req.url.path=='/login' and self.response=='login':
            return HTMLResponse('<h1>Sign in</h1>')
        if req.method!='POST' or req.url.path!='/api/decks':
            return await next_handler(req)
        self.posts.append(req.query_params['filename'])
        assert req.headers['accept']=='application/json'
        if self.response=='real':
            return await next_handler(req)
        if self.response=='lost':
            response=await next_handler(req)
            assert response.status_code==200
            return HTMLResponse('<h1>Gateway lost response</h1>',502)
        if self.response=='login':
            return RedirectResponse('/login',303)
        if self.response=='quota':
            return JSONResponse({'detail':'个人容量不足，请清理文件'},413,headers={'X-Request-ID':'a1b2c3d4e5f6'})
        return HTMLResponse('<h1>Proxy page</h1>',self.response,headers={'X-Request-ID':'invalid-reference'})


async def select_file(b,path):
    await b.click('[data-open=upload]')
    dom=await b.cdp('DOM.getDocument')
    node=await b.cdp('DOM.querySelector',nodeId=dom['root']['nodeId'],selector='#upload-form [type=file]')
    await b.cdp('DOM.setFileInputFiles',nodeId=node['nodeId'],files=[str(path)])
    await b.wait("document.querySelector('#upload-form [type=file]').files.length===1")
    # In the headless Linux build CDP's file-path handling depends on the
    # process locale. Keep the path ASCII and pass a genuinely Unicode File
    # to the real browser drop handler, preserving all the original bytes.
    name='组会演示 +A&B（第三场）#1'+path.suffix
    await b.js("""(()=>{const input=document.querySelector('#upload-form [type=file]'),original=input.files[0];
        const files=new DataTransfer();files.items.add(new File([original],%s,{type:original.type}));
        input.closest('.dropzone').dispatchEvent(new DragEvent('drop',{bubbles:true,cancelable:true,dataTransfer:files}))})()"""%json.dumps(name))
    await b.wait("document.querySelector('#upload-form [data-filename]').textContent==="+json.dumps(name))
    return name


async def verify(b,token,fixture,path):
    await b.session(token)
    await b.go('/library')
    name=await select_file(b,path)
    feedback="document.querySelector('#upload-form .feedback').textContent"
    retained="document.querySelector('#upload-form [type=file]').files[0].name==="+json.dumps(name)
    submit="document.querySelector('#upload-form').requestSubmit()"
    ready="!document.querySelector('#upload-form button.primary').disabled"
    for response,fragment,link in [(413,'大小',None),('quota','个人容量不足',None),(403,'请求被拒绝',None),
                                   (429,'过于频繁',None),(504,'超时','/library'),(200,'有效的上传确认','/library'),('login','重新登录','/login')]:
        fixture.reset(response=response)
        await b.js(submit+';'+submit)
        try:
            await b.wait(ready+' && '+feedback+'.includes('+json.dumps(fragment)+')')
        except AssertionError:
            print('Fixture',response,'health checks',fixture.probes,'posts',len(fixture.posts),'feedback',await b.js(feedback),flush=True)
            raise
        assert await b.js(retained)
        assert fixture.posts==[name]
        if link: assert await b.js("document.querySelector('#upload-form .feedback a').getAttribute('href').startsWith("+json.dumps(link)+")")
        assert 'invalid-reference' not in await b.js(feedback)
        if response=='quota': assert 'a1b2c3d4e5f6' in await b.js(feedback)
    print('Proxy status, invalid success, login redirect, request references, retained selection and single POST passed',flush=True)
    fixture.reset(health=(503,200))
    await b.js(submit)
    await b.wait(feedback+".includes('等待上传服务恢复')")
    await b.click('#upload-form [data-close]')
    await asyncio.sleep(2.7)
    assert fixture.probes==1 and fixture.posts==[]
    await select_file(b,path)
    fixture.reset(health=('slow',))
    await b.js(submit)
    await asyncio.sleep(.25)
    await b.click('#upload-form [data-close]')
    await asyncio.sleep(2.2)
    assert fixture.posts==[]
    await select_file(b,path)
    fixture.reset(health=(502,503,504))
    await b.js(submit)
    await b.wait(feedback+".includes('等待上传服务恢复')")
    deadline=time.monotonic()+31
    while not await b.js(ready) and time.monotonic()<deadline:
        await asyncio.sleep(.4)
    assert await b.js(ready) and await b.js(retained)
    assert '文件尚未发送' in await b.js(feedback)
    assert 2<=fixture.probes<=13 and fixture.posts==[]
    print('Cancelled pending health request and backoff, bounded outage and zero posted files passed',flush=True)
    fixture.reset(health=(502,503,200),response='lost')
    await b.js(submit+';'+submit)
    await b.wait(feedback+".includes('HTTP 502') && "+ready)
    await asyncio.sleep(2.7)
    assert fixture.probes==3 and fixture.posts==[name]
    from database import db, DECKS
    with db() as conn:
        records=conn.execute('SELECT id,title,ext FROM decks').fetchall()
    assert len(records)==1 and records[0]['title']==Path(name).stem
    original=DECKS/records[0]['id']/('original.'+records[0]['ext'])
    assert original.read_bytes()==path.read_bytes()
    await b.go('/library')
    assert await b.js("document.body.textContent.includes("+json.dumps(Path(name).stem)+")")
    await select_file(b,path)
    fixture.reset(health=(503,200))
    await b.js(submit+';'+submit)
    await b.wait("location.pathname.startsWith('/decks/')")
    assert fixture.probes==2 and fixture.posts==[name]
    print('Chinese filename and exact bytes persisted; transient recovery, one POST, lost confirmation and successful redirect passed',flush=True)


async def run(args,temp):
    with socket.socket() as sock:
        sock.bind(('127.0.0.1',0)); port=sock.getsockname()[1]
    site=f'http://127.0.0.1:{port}'
    os.environ.update(DATA_DIR=str(temp/'data'),BASE_URL=site,ADMIN_EMAIL='',SMTP_HOST='',NO_PROXY='*',no_proxy='*')
    import database
    from app import app
    fixture=UploadFixture()
    app.middleware('http')(fixture.intercept)
    token=secrets.token_urlsafe(32)
    database.init_db()
    with database.db() as conn:
        uid=conn.execute("""INSERT INTO users(email,password,verified,profile_completed,quota,created_at)
            VALUES('upload@example.invalid','unused',1,1,100000000,0)""").lastrowid
        conn.execute('INSERT INTO web_sessions VALUES(?,?,?)',(database.digest(token),uid,int(time.time())+3600))
    path=temp/('upload-fixture'+('.pptx' if args.pptx else '.pdf'))
    if args.pptx: shutil.copyfile(args.pptx,path)
    else: path.write_bytes(b'%PDF-1.4\n%%EOF')  # Upload validates the signature; the converter does not run in this fixture.
    async with local_browser(app,site,temp,args.chromium) as browser:
        await verify(browser,token,fixture,path)


@asynccontextmanager
async def device(site, profile, chromium):
    flags = [chromium, '--headless=new', '--disable-gpu', '--disable-background-networking',
             '--disable-dev-shm-usage', '--no-proxy-server', '--remote-debugging-port=0',
             '--user-data-dir='+str(profile), 'about:blank']
    if os.geteuid() == 0:
        flags.insert(1, '--no-sandbox')
    process = subprocess.Popen(flags, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        port_file = profile/'DevToolsActivePort'
        for _ in range(1800):
            if port_file.exists() and port_file.read_text().splitlines():
                break
            if process.poll() is not None:
                raise RuntimeError('Chromium exited before accepting a connection')
            await asyncio.sleep(.1)
        else:
            raise RuntimeError('Timed out starting Chromium')
        port = port_file.read_text().splitlines()[0]
        with urllib.request.urlopen(f'http://127.0.0.1:{port}/json/list',timeout=5) as response:
            tab = next(t for t in json.load(response) if t['type']=='page')
        async with websockets.connect(tab['webSocketDebuggerUrl']) as ws:
            browser = Browser(ws,site,None)
            await browser.cdp('Page.enable')
            await browser.cdp('Network.enable')
            yield browser
    finally:
        process.terminate()
        try:
            await asyncio.to_thread(process.wait,10)
        except subprocess.TimeoutExpired:
            process.kill()
            await asyncio.to_thread(process.wait)


@asynccontextmanager
async def local_browser(app,site,temp,chromium):
    port=urlsplit(site).port
    server=uvicorn.Server(uvicorn.Config(app,host='127.0.0.1',port=port,log_level='error',access_log=False))
    thread=threading.Thread(target=server.run,daemon=True)
    thread.start()
    try:
        async with device(site,temp/'browser',chromium) as browser:
            for _ in range(1800):
                if server.started:
                    break
                if not thread.is_alive():
                    raise RuntimeError('Isolated application server exited')
                await asyncio.sleep(.1)
            else:
                raise RuntimeError('Timed out starting isolated application server')
            yield browser
    finally:
        server.should_exit=True
        await asyncio.to_thread(thread.join,10)


if __name__=='__main__':
    parser=argparse.ArgumentParser()
    parser.add_argument('--chromium',default=shutil.which('chromium'))
    parser.add_argument('--pptx',type=Path,help='Use an existing non-sensitive presentation as fixture input.')
    args=parser.parse_args()
    if not args.chromium: parser.error('Specify --chromium')
    with tempfile.TemporaryDirectory(prefix='ppt-upload-browser-') as directory:
        asyncio.run(run(args,Path(directory)))
