"""Check the actual admin overview against an isolated SQLite database in desktop and mobile Chromium."""
import argparse
import asyncio
from contextlib import suppress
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

import uvicorn
import websockets

from account_browser import Browser


def seed():
    import admin_overview
    import database
    database.init_db()
    admin_overview.init_schema()
    now = int(time.time())
    token = secrets.token_urlsafe(24)
    with database.db() as conn:
        for uid, name in enumerate(('后台演示','测试甲','测试乙','测试丙','测试丁'),1):
            conn.execute("""INSERT INTO users(id,username,username_key,email,password,role,verified,profile_completed,quota,created_at)
                VALUES(?,?,?,?,'unused',?,1,1,100000,?)""",(uid,name,name,f'user{uid}@example.invalid','admin' if uid == 1 else 'user',now))
        conn.execute("INSERT INTO web_sessions VALUES(?,?,?)",(database.digest(token),1,now+3600))
        conn.execute("UPDATE admin_activity_origin SET at=?",(now-7*86400,))
        # Day zero has historical logins and intranet traffic; other days have publicly located activity.
        for i in range(7):
            conn.execute("INSERT INTO login_audit(email,ok,ip,region,at) VALUES('test@example.invalid',1,'8.8.8.8','中国 · 广东省 · 广州市',?)",(now-i*3600,))
        for uid, ip, province, city in ((2,'8.8.8.8','广东省','广州市'),(3,'1.1.1.1','广东省','深圳市'),(4,'9.9.9.9','湖南省','长沙市')):
            for day in range(1,uid+1):
                conn.execute("INSERT INTO admin_activity VALUES(?,?,?,?,?,?,?,?)",(uid,ip,'电脑 · Chrome',now-day*86400-60,'中国 · '+province+' · '+city,'CN',province,city))
        conn.execute("INSERT INTO admin_activity VALUES(5,'192.0.2.9','电脑 · Safari',?,'美国','US','','')",(now-2*86400,))
        for i in range(26):
            conn.execute("INSERT INTO admin_activity VALUES(2,?,'手机 · Safari',?,'内网','','','')",(f'10.0.0.{i+1}',now-2*i))
    return token


CHART = 'window.echarts?.getInstanceByDom(document.querySelector("[data-chart=map]"))'
OPTION = CHART + '?.getOption().series[0]'


async def select(b, selector, value):
    await b.input(selector,value)


async def map_click(b, lon, lat):
    point = await b.js(f"""(()=>{{const c={CHART}, p=c.convertToPixel({{seriesIndex:0}},[{lon},{lat}]),r=c.getDom().getBoundingClientRect();
                             return {{x:r.left+p[0],y:r.top+p[1]}}}})()""")
    for event in ('mouseMoved','mousePressed','mouseReleased'):
        await b.cdp('Input.dispatchMouseEvent',type=event,button='left',clickCount=1,**point)


async def verify(b, token):
    import admin_overview
    admin_overview.responses.add(navigation=.012, storage=.006, remote=.136, display=.048)
    admin_overview.responses.add(navigation=.515, storage=.460)
    await b.session(token)
    for device,width,height in [('desktop',1280,900),('mobile',360,760)]:
        await b.cdp('Emulation.setDeviceMetricsOverride',width=width,height=height,deviceScaleFactor=1,mobile=device=='mobile')
        await b.cdp('Emulation.setTouchEmulationEnabled',enabled=device=='mobile')
        if device=='mobile':
            await b.go('/library')
        await b.go('/admin')
        try:
            await b.wait("Number(document.querySelector('[data-metric=active_users]')?.textContent)>=4")
        except AssertionError:
            print('Overview bootstrap',await b.js("""(async()=>({heading:document.querySelector('h1')?.textContent,
                message:document.querySelector('[data-error]')?.textContent,
                metric:document.querySelector('[data-metric=active_users]')?.textContent,
                api:(await fetch('/api/admin/overview?days=7')).status}))()"""),flush=True)
            raise
        assert await b.js("document.documentElement.scrollWidth<=innerWidth")
        assert await b.js("document.querySelector('[data-sampling-note]').textContent.includes('活动采样始于')")
        assert await b.js("document.querySelector('[data-response-note]').textContent.includes('1 次超过 500 ms')")
        assert await b.js("document.querySelector('[data-response=remote] strong').textContent==='136 ms'")
        await b.screenshot('overview-'+device)
        if device=='mobile':
            assert await b.js("!performance.getEntriesByType('resource').some(r=>r.name.includes('echarts.min.js') || r.name.includes('/static/maps/'))")
        await b.js("document.querySelector('[data-responses]').scrollIntoView()")
        await b.screenshot('response-'+device)
        await b.click('[data-responses] summary')
        assert not await b.js("document.querySelector('[data-responses]').open")
        await b.js("document.querySelector('.ov-geo').scrollIntoView()")
        await b.wait(OPTION+"?.map==='china'")
        assert await b.js(OPTION+".data.some(r=>r.name==='广东' && r.value===2)")
        assert await b.js("!document.querySelector('[data-map-status]').offsetHeight")
        await b.screenshot('overview-map-'+device)
        if device=='mobile':
            assert await b.js("getComputedStyle(document.querySelector('.ov-map')).pointerEvents==='none'")
            before=await b.js("scrollY")
            point=await b.js("""(()=>{const r=document.querySelector('.ov-map').getBoundingClientRect();return {x:r.x+r.width/2,y:r.y+r.height*.8}})()""")
            await b.cdp('Input.dispatchTouchEvent',type='touchStart',touchPoints=[point])
            for step in range(1,6):
                await b.cdp('Input.dispatchTouchEvent',type='touchMove',touchPoints=[{**point,'y':point['y']-18*step}])
            await b.cdp('Input.dispatchTouchEvent',type='touchEnd',touchPoints=[])
            await b.wait(f'scrollY>{before}+25')
            await b.js("document.querySelector('.ov-geo').scrollIntoView()")
            await b.click('[data-map-touch]')
            assert await b.js("getComputedStyle(document.querySelector('.ov-map')).pointerEvents!=='none'")
            await b.click('[data-map-touch]')
        await select(b,'#ov-map-level','world')
        await b.wait(OPTION+"?.map==='world'")
        assert await b.js(OPTION+".data.some(r=>r.name==='United States' && r.value===1)")
        if device=='desktop':
            await map_click(b,105,35)
            await b.wait(OPTION+"?.map==='china'")
            await map_click(b,113.25,23.13)
        else:
            await select(b,'#ov-map-level','广东')
        await b.wait(OPTION+"?.map==='广东'")
        assert await b.js(OPTION+".data.some(r=>r.name==='广州市' && r.value===1)")
        await select(b,'#ov-map-source','login')
        await b.wait(OPTION+"?.data.some(r=>r.name==='广州市' && r.value===7)")
        await select(b,'#ov-days','1')
        await b.wait("document.querySelector('[data-trend-period]').textContent.includes('小时')")
        assert await b.js("document.querySelector('#ov-map-source').value==='login' && document.querySelector('#ov-map-level').value==='广东'")
        await b.click('[data-next]')
        await b.wait("document.querySelector('[data-page]').textContent.startsWith('2 /')")
        assert await b.js("document.querySelectorAll('[data-online-rows] tr').length>0")
        assert await b.js("performance.getEntriesByType('resource').every(e=>new URL(e.name).origin===location.origin)")
        print(device,'activity, real charts and drill-down, login count, period and pagination passed',flush=True)
    # A new tab load makes the first selection using 7-day activity. Remove only test activity
    # to exercise the initial historical-login fallback and wholly unlocated states.
    import database
    import admin_overview
    with database.db() as conn:
        conn.execute("DELETE FROM admin_activity WHERE country!=''")
    admin_overview._window_cache.cache_clear()
    await b.go('/admin')
    await b.js("document.querySelector('.ov-geo').scrollIntoView()")
    await b.wait(OPTION+"?.map==='china' && document.querySelector('#ov-map-source').value==='login'")
    with database.db() as conn:
        conn.execute('DELETE FROM login_audit')
    admin_overview._window_cache.cache_clear()
    await b.go('/admin')
    await b.js("document.querySelector('.ov-geo').scrollIntoView()")
    await b.wait(OPTION+"?.map==='china' && document.querySelector('[data-region-empty]').textContent.includes('暂无')")
    assert await b.js("document.querySelector('.ov-legend').getBoundingClientRect().width>0")
    print('historical-only and unlocated empty maps passed',flush=True)


async def main(args, temp):
    with socket.socket() as sock:
        sock.bind(('127.0.0.1',0))
        port = sock.getsockname()[1]
    site=f'http://127.0.0.1:{port}'
    os.environ.update(DATA_DIR=str(temp/'data'),BASE_URL=site,ADMIN_EMAIL='',SMTP_HOST='',IP_LOCATION_DIR=str(temp/'empty-geo'),HOST_PROC_DIR='/proc',NO_PROXY='*',no_proxy='*')
    token=seed()
    from app import app
    server=uvicorn.Server(uvicorn.Config(app,host='127.0.0.1',port=port,log_level='error',access_log=False,ws='none'))
    thread=threading.Thread(target=server.run,daemon=True)
    thread.start()
    profile=temp/'browser'
    flags=[args.chromium,'--headless=new','--disable-background-networking','--disable-dev-shm-usage','--disable-gpu','--disable-extensions',
           '--no-first-run','--remote-debugging-port=0','--user-data-dir='+str(profile),'about:blank']
    if os.geteuid()==0:
        flags.append('--no-sandbox')
    with (temp/'chromium.log').open('w') as log:
        chrome=subprocess.Popen(flags,stdout=subprocess.DEVNULL,stderr=log)
        try:
            for _ in range(1800):
                if (profile/'DevToolsActivePort').exists() and server.started: break
                if chrome.poll() is not None: raise RuntimeError('Unable to start Chromium')
                await asyncio.sleep(.1)
            cdp_port=(profile/'DevToolsActivePort').read_text().splitlines()[0]
            with urllib.request.urlopen('http://127.0.0.1:'+cdp_port+'/json/list') as response:
                tab=next(item for item in json.load(response) if item['type']=='page')
            async with websockets.connect(tab['webSocketDebuggerUrl'],max_size=20_000_000) as ws:
                b=Browser(ws,site,args.screenshots)
                await b.cdp('Page.enable')
                await b.cdp('Network.enable')
                await verify(b,token)
        finally:
            chrome.terminate()
            with suppress(subprocess.TimeoutExpired):
                chrome.wait(10)
            if chrome.poll() is None:
                chrome.kill()
                chrome.wait()
            server.should_exit=True
            await asyncio.to_thread(thread.join,10)


if __name__=='__main__':
    parser=argparse.ArgumentParser()
    parser.add_argument('--chromium',default=shutil.which('chromium'))
    parser.add_argument('--screenshots',type=Path)
    args=parser.parse_args()
    if not args.chromium: parser.error('Specify --chromium')
    if args.screenshots: args.screenshots.mkdir(parents=True,exist_ok=True)
    with tempfile.TemporaryDirectory(prefix='ppt-overview-test-') as temp:
        asyncio.run(main(args,Path(temp)))
