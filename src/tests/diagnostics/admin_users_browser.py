"""Run the admin directory on an isolated server with Chromium. Set PPT_SHOTS to keep screenshots."""
import asyncio
import os
from pathlib import Path
import secrets
import socket
import tempfile
import time

from upload_browser import local_browser


def fixtures():
    import database
    import profiles
    database.init_db()
    token = secrets.token_urlsafe(24)
    stamp = int(time.time())
    with database.db() as c:
        for uid,name in enumerate(('admin','林小禾','北辰研究组','宋雨','陈安然','周末看海'),1):
            email = f"speaker{uid}@example.invalid"
            c.execute("""INSERT INTO users(id,username,username_key,email,password,role,verified,disabled,profile_completed,quota,created_at)
              VALUES(?,?,?,?,'test',?,?,?,?,?,?)""",
              (uid,name,name,email,'admin' if uid==1 else 'user',uid!=4,uid==3,uid!=4,10**9,stamp-90000))
            if uid!=4:
                c.execute("INSERT INTO login_audit(email,ok,ip,region,at) VALUES(?,1,'127.0.0.1',?,?)",
                    (email,'中国 · 江苏省 · 无锡市' if uid%2==0 else '中国 · 上海市',stamp-uid*2311))
            if uid in (3,5,6):
                c.execute("""INSERT INTO decks(id,owner_id,title,ext,size,status,created_at,updated_at)
                    VALUES(?,?,'会议','pptx',?,'ready',1,1)""",(str(uid),uid,uid*67500000))
            if uid in (3,6):
                pixels = b"".join(bytes((82+x,60+y,195,255) if x+y<120 else (235,140+x//2,114,255))
                                  for y in range(128) for x in range(128))
                c.execute("INSERT INTO user_avatars VALUES(?,?,?,?)",(uid,profiles._png(pixels,128),
                    profiles._png(profiles._thumbnail(pixels),48),secrets.token_hex(12)))
        c.execute("INSERT INTO web_sessions VALUES(?,?,?)",(database.digest(token),1,stamp+600))
    return token


async def verify(b,token):
    path='/admin?section=users'
    await b.session(token)
    if os.getenv("PPT_SHOTS"):
        b.shots=Path(os.environ['PPT_SHOTS'])
    for width in (1328,820,390,320):
        await b.cdp('Emulation.setDeviceMetricsOverride',width=width,height=960,deviceScaleFactor=1,mobile=width<600)
        await b.go(path)
        await b.wait("document.querySelector('.portrait img')?.naturalWidth===48")
        await b.screenshot('directory-'+str(width))
        assert await b.js('document.documentElement.scrollWidth<=innerWidth'),width
        await b.click('.manage-user')
        await b.wait("document.querySelector('#user-editor').open")
        assert await b.js("document.querySelector('#user-editor input[name=email]').value==='speaker6@example.invalid'")
        await b.screenshot('drawer-'+str(width))
        await b.click('#user-editor [data-picture]')
        await b.wait("document.querySelector('.review-photo img')?.naturalWidth===128")
        await b.screenshot('photo-'+str(width))
        if width==390:
            await b.cdp('Emulation.setTouchEmulationEnabled',enabled=True)
            x,y = await b.js("(()=>{const r=document.querySelector('.review-photo').getBoundingClientRect();return [r.x+r.width*.8,r.y+r.height*.5]})()")
            for dx in (0,40,80,120):
                await b.cdp('Input.dispatchTouchEvent',type='touchMove' if dx else 'touchStart',touchPoints=[{'x':x-dx,'y':y}])
            await b.cdp('Input.dispatchTouchEvent',type='touchEnd',touchPoints=[])
        else:
            await b.click('[data-step="1"]')
        await b.wait("document.querySelector('#avatar-review [data-reset]').hidden")
        await b.cdp("Input.dispatchKeyEvent",type="keyDown",key="ArrowLeft")
        await b.wait("!document.querySelector('#avatar-review [data-reset]').disabled")
        await b.click('#avatar-review [data-close]')
        await b.click('#user-editor [data-close]')
        await b.click('[data-view-mode=avatars]')
        await b.wait("document.querySelector('.portrait-wall img')?.naturalWidth===128")
        await b.screenshot('wall-'+str(width))
        assert await b.js('document.documentElement.scrollWidth<=innerWidth'),width
    print('Desktop, tablet, 390px, 320px: list, avatar wall, account drawer, keyboard and full image OK')
    await b.click('[data-filter=custom]')
    await b.wait("document.readyState==='complete' && document.querySelectorAll('.user-entry').length===2")
    await b.click('.portrait')
    await b.wait("document.querySelector('#avatar-review').open && !document.querySelector('[data-reset]').disabled")
    await b.click('[data-reset]')
    assert await b.js("document.querySelector('#confirm-action').open")
    await b.click('#confirm-action [data-close]')
    assert await b.js("document.querySelector('#avatar-review').open")
    await b.click('[data-reset]')
    assert await b.js("document.querySelector('#confirm-action').open && !!pendingButton")
    await b.click('[data-confirm-accept]')
    await b.wait("document.querySelectorAll('.user-entry').length===1 || document.querySelector('#avatar-review .feedback').innerText")
    assert not await b.js("document.querySelector('#avatar-review .feedback').innerText"), await b.js("document.querySelector('#avatar-review .feedback').innerText")
    await b.wait("document.querySelectorAll('.user-entry').length===1 && document.querySelector('.user-entry').dataset.uid==='3'")
    assert await b.js("location.search.includes('users_view=avatars') && location.search.includes('users_filter=custom')")
    await b.go(path)
    await b.click('[data-uid="1"] .manage-user')
    assert await b.js("!document.querySelector('#user-editor .check').offsetWidth && !document.querySelector('[data-remove]').offsetWidth")
    await b.click('#user-editor [data-close]')
    await b.input('[name=users_q]','周末')
    await b.click('.directory-search button')
    await b.wait("document.querySelectorAll('.user-entry').length===1")
    assert not await b.js("document.querySelector('.portrait img')")
    await b.click('.manage-user')
    await b.input('#user-editor [name=quota_gb]','2')
    await b.submit('#user-editor form')
    await b.wait("document.querySelector('.user-entry').dataset.quota==='2.0'")
    await b.click('.user-login')
    await b.wait("document.querySelector('[name=audit_q]')?.value==='speaker6@example.invalid'")
    print('Review, cancel, reset, protected admin, search, quota edit and login history OK')
    await b.go(path)
    await b.click('[data-open=new-user]')
    await b.input('#new-user [name=email]','temporary@example.invalid')
    await b.input('#new-user [name=password]',secrets.token_urlsafe(24))
    await b.submit('#new-user form')
    await b.wait("document.querySelector('.user-entry')?.dataset.email==='temporary@example.invalid'")
    await b.click('.manage-user')
    await b.click('#user-editor [name=disabled]')
    await b.submit('#user-editor form')
    await b.wait("document.querySelector('.user-entry')?.dataset.state==='disabled'")
    await b.click('.manage-user')
    await b.click('[data-remove]')
    await b.click('[data-confirm-accept]')
    await b.wait("document.querySelectorAll('.user-entry').length===6 && document.querySelector('.user-entry').dataset.uid==='6'")
    print('Mobile account creation, suspension and confirmed deletion OK')


async def main():
    with tempfile.TemporaryDirectory() as folder:
        temp=Path(folder)
        with socket.socket() as s:
            s.bind(('127.0.0.1',0))
            site='http://127.0.0.1:'+str(s.getsockname()[1])
        os.environ.update(BASE_URL=site,DATA_DIR=str(temp/'data'),ADMIN_EMAIL='',SMTP_HOST='',NO_PROXY='*',no_proxy='*')
        from app import app
        token=fixtures()
        async with local_browser(app,site,temp,'/usr/bin/chromium') as b:
            await verify(b,token)


if __name__=='__main__':
    asyncio.run(main())
