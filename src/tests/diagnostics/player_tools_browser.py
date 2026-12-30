"""Verify both sides of a presentation with independent Chromium profiles and real mouse/touch input.

Run PYTHONPATH=. python tests/diagnostics/player_tools_browser.py --chromium /path/to/chromium.
"""
import argparse
import asyncio
import json
import os
from pathlib import Path
import secrets
import shutil
import socket
import tempfile
import time

from account_browser import avatar_png
from upload_browser import device, local_browser


async def start_room(display, deck_id):
    await display.go('/decks/'+deck_id)
    await display.click('[data-room]')
    await display.wait("location.pathname.startsWith('/show/') && !document.querySelector('#app').hidden")
    return (await display.js('location.pathname')).split('/')[-1]


async def pair(display, phone, room, *, expect_notes=None):
    await display.wait("document.querySelector('#status').textContent==='已联网'")
    if not await display.js("document.querySelector('#panel').open"):
        await display.click('[data-action=invite]')
    await display.wait("document.querySelector('#inviteAddress input')?.value")
    invite = await display.js("new URL(document.querySelector('#inviteAddress input').value).pathname")
    await phone.go(invite)
    await display.wait("document.querySelector('#dialogBody .code')?.textContent.length===6")
    code = await display.js("document.querySelector('#dialogBody .code').textContent")
    await phone.wait("!document.querySelector('#pairForm button').disabled")
    await phone.input('#pairInput',code)
    await phone.click('#pairForm button')
    await phone.at('/remote/'+room)
    await phone.wait("document.querySelector('#status').textContent==='已连接播放电脑'")
    if expect_notes:
        assert await phone.js("document.body.classList.contains('read') && document.querySelector('#notes').offsetWidth>0")
        assert await phone.js("document.querySelector('#notes').innerText")==expect_notes
    await phone.click('[data-action=mirror]')
    await phone.wait("document.querySelector('#gestureSurface').getBoundingClientRect().width>0")
    if await display.js("document.querySelector('#panel').open"):
        await display.click('#dismiss')


async def stroke(browser, points, *, touch, hover=False, hold=0):
    rect = await browser.js("""(() => {const r=document.querySelector('#gestureSurface').getBoundingClientRect();
        return {x:r.x,y:r.y,w:r.width,h:r.height}})()""")
    coords = [(round(rect['x']+x*rect['w']), round(rect['y']+y*rect['h'])) for x,y in points]
    for i,(x,y) in enumerate(coords):
        if touch:
            await browser.cdp('Input.dispatchTouchEvent',type='touchMove' if i else 'touchStart',
                              touchPoints=[{'x':x,'y':y,'id':1}])
        else:
            await browser.cdp('Input.dispatchMouseEvent',type='mouseMoved' if i or hover else 'mousePressed',
                              x=x,y=y,button='none' if hover else 'left',buttons=0 if hover else 1,clickCount=1)
        await asyncio.sleep(hold if i == 0 and hold else .035)
    if touch:
        await browser.cdp('Input.dispatchTouchEvent',type='touchEnd',touchPoints=[])
    elif not hover:
        await browser.cdp('Input.dispatchMouseEvent',type='mouseReleased',x=coords[-1][0],y=coords[-1][1],
                          button='left',buttons=0,clickCount=1)


def opacity(selector,x,y):
    # A small patch tolerates pixel rounding on different aspect ratios and displays.
    return """(() => {const c=document.querySelector(%s);if(!c || c.hidden || c.width<8) return 0;
        const pixels=c.getContext('2d').getImageData(Math.round(c.width*%s)-3,Math.round(c.height*%s)-3,7,7).data;
        let max=0; for(let i=3;i<pixels.length;i+=4) max=Math.max(max,pixels[i]);return max;})()""" % (json.dumps(selector),x,y)


async def laser(sender, receiver, touch):
    await sender.click('[data-tool=laser]')
    # Every column across this band must have ink; a series of separate dots will fail.
    sample = """(() => {const c=document.querySelector('#laserTrail');if(c.width<12)return 0;
        const x=Math.floor(c.width*.39),y=Math.round(c.height*.49),w=Math.max(1,Math.floor(c.width*.18));
        const pixels=c.getContext('2d').getImageData(x,y-4,w,9).data;
        let minimum=255;for(let col=0;col<w;col++){let alpha=0;
          for(let row=0;row<9;row++)alpha=Math.max(alpha,pixels[(row*w+col)*4+3]);minimum=Math.min(minimum,alpha)}
        return minimum})()"""
    if not touch:
        await stroke(sender,[(.25,.49),(.48,.49),(.75,.49)],touch=False,hover=True)
        await stroke(sender,[(.48,.49)],touch=False)
        # A real hover and a short click cannot send any visible laser to either side.
        for b in (sender,receiver):
            assert await b.js("document.querySelector('#laserTrail').width===1")
    for browser in (receiver,sender):
        await browser.js("""window.pptLaserSamples=[];window.pptLaserProbe=setInterval(()=>{
                window.pptLaserSamples.push(%s)},35)""" % sample)
    try:
        await stroke(sender,[(x,.49) for x in (.25,.36,.47,.58,.69,.80)],touch=touch,hold=0 if touch else .25)
        for browser in (receiver,sender):
            await browser.wait("window.pptLaserSamples.some(value=>value>0)")
        for browser in (receiver,sender):
            await browser.wait("""(() => {const s=window.pptLaserSamples;
                const peak=Math.max(...s); return peak>0 && s.at(-1)===0 &&
                  s.slice(s.indexOf(peak)+1).some(v=>v>0 && v<peak)})()""")
    finally:
        for browser in (receiver,sender):
            await browser.js("clearInterval(window.pptLaserProbe)")


async def end(display, choice):
    await display.cdp('Input.dispatchMouseEvent',type='mouseMoved',x=15,y=10)
    await display.wait("!!document.querySelector('header [data-action=end]:not(details *)')")
    await display.click('header [data-action=end]')
    await display.click('[data-end-choice='+choice+']')


async def exercise(display, phone, deck):
    await display.cdp('Emulation.setDeviceMetricsOverride',width=1280,height=800,deviceScaleFactor=1,mobile=False)
    await phone.cdp('Emulation.setDeviceMetricsOverride',width=390,height=844,deviceScaleFactor=2,mobile=True)
    await phone.cdp('Emulation.setTouchEmulationEnabled',enabled=True,maxTouchPoints=5)
    room = await start_room(display,deck)
    await pair(display,phone,room)
    full = "document.querySelector('header button[data-action=full]')"
    await display.cdp('Input.dispatchMouseEvent',type='mouseMoved',x=30,y=10)
    await display.wait(f"{full} && !{full}.closest('details') && {full}.getBoundingClientRect().width>=44")
    end_button = "document.querySelector('header button[data-action=end]')"
    assert await display.js(f"!{end_button}.closest('details') && {end_button}.getBoundingClientRect().height>=44")
    assert await phone.js(f"{end_button}.getBoundingClientRect().width===0")
    await display.click('#options summary')
    await display.wait("document.querySelector('#options[open] [data-action=present]')?.getBoundingClientRect().width>0")
    await display.click('#options summary')
    await display.cdp('Runtime.evaluate',expression=f"{full}.click()",userGesture=True)
    await display.wait(f"document.fullscreenElement && {full}.getAttribute('aria-label')==='退出全屏'")
    await display.js('document.exitFullscreen()')
    await display.wait(f"!document.fullscreenElement && {full}.getAttribute('aria-label')==='进入全屏'")
    assert await phone.js(f"{full}.getBoundingClientRect().right<=innerWidth")
    await laser(display,phone,False)
    await laser(phone,display,True)
    await stroke(phone,[(.2,.43),(.32,.43)],touch=True)
    await stroke(phone,[(.65,.43),(.8,.43)],touch=True)
    for browser in (phone,display):
        await browser.wait(opacity('#laserTrail',.72,.43)+'>0')
        assert await browser.js(opacity('#laserTrail',.50,.43)+'===0')
    print('Direct fullscreen, hover suppression, held mouse and continuous fading touch strokes passed on both devices.',flush=True)

    await phone.click('[data-tool=pen]')
    for y in (.35,.64):
        await stroke(phone,[(.25,y),(.4,y),(.6,y),(.75,y)],touch=True)
    upper,lower = opacity('#inkCanvas',.5,.35),opacity('#inkCanvas',.5,.64)
    await display.wait(f'{upper}>0 && {lower}>0')
    await phone.click('[data-tool=eraser]')
    await stroke(phone,[(.50,.30),(.50,.42)],touch=True)
    await display.wait(f'{upper}===0 && {lower}>0')
    await phone.click('[data-action=undo]')
    await display.wait(f'{upper}>0 && {lower}>0')
    await display.click('[data-tool=eraser]')
    await stroke(display,[(.49,.59),(.49,.70)],touch=False)
    await phone.wait(f'{upper}>0 && {lower}===0')
    await display.cdp('Page.reload')
    await display.wait(f'{upper}>0 && {lower}===0')
    print('Eraser hit only the crossed stroke; undo synchronized and a mouse erase survived reload.',flush=True)

    await end(display,'cancel')
    await display.wait("!document.querySelector('#panel').open")
    room_info = json.dumps('/api/rooms/'+room)
    assert await display.js(f"fetch({room_info}).then(r=>r.json()).then(d=>d.state.ended===false)")
    await end(display,'discard')
    for browser in (display,phone):
        await browser.wait("document.querySelector('#panel[data-view=finished]')?.open")
        await browser.wait("document.querySelector('#syncEnd')?.textContent==='本场记录未保存。'")
        assert not await browser.js("!!document.querySelector('#dialogBody a[href^=\"/archive/\"]')")
    for path in ('/api/rooms/'+room, '/archive/'+room):
        assert await display.js(f"fetch({json.dumps(path)}).then(r=>r.status)") == 404
    await display.go('/history/'+deck)
    assert not await display.js("!!document.querySelector('a.session')")
    room = await start_room(display,deck)
    await display.wait("['已联网','遥控器已连接'].includes(document.querySelector('#status').textContent)")
    if await display.js("document.querySelector('#panel').open"):
        await display.click('#dismiss')
    await end(display,'save')
    await display.wait("!!document.querySelector('#dialogBody a[href^=\"/archive/\"]')")
    await display.go('/history/'+deck)
    assert room in await display.js("document.querySelector('a.session').getAttribute('href')")
    await display.click('a.session')
    await display.wait("location.pathname.startsWith('/archive/') && !!document.querySelector('.timing-summary')")
    print('Cancel kept the room active, discard left history empty on the server, save opened the timing archive.',flush=True)


async def run(chromium, scenario=exercise):
    with tempfile.TemporaryDirectory() as folder:
        temp=Path(folder)
        with socket.socket() as s:
            s.bind(('127.0.0.1',0))
            site='http://127.0.0.1:'+str(s.getsockname()[1])
        os.environ.update(BASE_URL=site,DATA_DIR=str(temp/'data'),ADMIN_EMAIL='',SMTP_HOST='',NO_PROXY='*',no_proxy='*')
        import database
        from app import app
        database.init_db()
        token=secrets.token_urlsafe(32)
        deck=secrets.token_hex(16)
        with database.db() as conn:
            uid=conn.execute("""INSERT INTO users(email,password,verified,profile_completed,quota,created_at)
                                VALUES('controls@example.invalid','fixture',1,1,1000000,0)""").lastrowid
            conn.execute("INSERT INTO web_sessions VALUES(?,?,?)",(database.digest(token),uid,int(time.time())+3600))
            conn.execute("""INSERT INTO decks(id,owner_id,title,ext,size,status,created_at,updated_at)
                            VALUES(?,?,'放映测试','pdf',400,'ready',0,0)""",(deck,uid))
        render=database.DECKS/deck/'render'
        render.mkdir(parents=True)
        (render/'page.png').write_bytes(avatar_png())
        slides=[{'title':f'第 {n} 页','notes':f'第 {n} 页讲稿','image':'page.png'} for n in (1,2)]
        (render/'manifest.json').write_text(json.dumps({'slides':slides,'width':160,'height':90,'files':['page.png']}))
        async with local_browser(app,site,temp,chromium) as display, device(site,temp/'phone',chromium) as phone:
            await display.session(token)
            await scenario(display,phone,deck)


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--chromium',default=shutil.which('chromium'))
    args=parser.parse_args()
    if not args.chromium:
        parser.error('Specify --chromium')
    asyncio.run(run(args.chromium))
