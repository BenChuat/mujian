"""Real public gallery, two independent guest browsers, and a signed-in download."""
import asyncio
import os
from pathlib import Path
import secrets
import zipfile
from player_tools_browser import run, pair, stroke, opacity, laser


async def exercise(pc, phone, deck):
    import database
    if os.getenv('PPT_SHOTS'):
        pc.shots=Path(os.environ['PPT_SHOTS'])
    await pc.cdp('Emulation.setDeviceMetricsOverride',width=1280,height=820,deviceScaleFactor=1,mobile=False)
    await pc.go('/decks/'+deck)
    await pc.click('[data-open=public-preview]')
    assert await pc.js("document.querySelector('#public-preview [data-public-notes]').hidden")
    await pc.click('[name=include_notes]')
    await pc.wait("document.querySelector('#public-preview [data-page-notes]').innerText==='第 1 页讲稿'")
    await pc.click('#public-preview [data-page-next]')
    await pc.wait("document.querySelector('#public-preview [data-page-notes]').innerText==='第 2 页讲稿'")
    await pc.screenshot('share-notes')
    await pc.click('#public-preview [data-close]')
    await pc.wait("!document.querySelector('[name=include_notes]').checked")
    await pc.cdp('Emulation.setDeviceMetricsOverride',width=390,height=844,deviceScaleFactor=1,mobile=True)
    await pc.click('[data-open=public-preview]')
    await pc.click('[name=include_notes]')
    assert await pc.js("document.querySelector('#public-preview').scrollWidth<=document.querySelector('#public-preview').clientWidth")
    await pc.screenshot('share-notes-phone')
    await pc.submit('#public-preview form')
    await pc.wait("document.querySelector('.publication a[href^=\"/gallery/\"]')")
    await pc.cdp('Emulation.setDeviceMetricsOverride',width=1280,height=820,deviceScaleFactor=1,mobile=False)
    ident = secrets.token_hex(6)
    password = secrets.token_urlsafe(20)
    with database.db() as c:
        c.execute("UPDATE publications SET state='approved'")
        work = c.execute("SELECT id FROM publications WHERE deck_id=?",(deck,)).fetchone()[0]
        c.execute("""INSERT INTO users(username,username_key,email,password,verified,profile_completed,quota,created_at)
            VALUES(?,?,?,?,1,1,100000,0)""", (ident,ident,ident+'@example.invalid',database.password_hash(password)))
    await pc.session()
    await phone.cdp('Emulation.setDeviceMetricsOverride',width=390,height=844,deviceScaleFactor=1,mobile=True)
    await phone.cdp('Emulation.setTouchEmulationEnabled',enabled=True,maxTouchPoints=5)
    for b in (pc,phone):
        if os.getenv('PPT_SHOTS'):
            b.shots=Path(os.environ['PPT_SHOTS'])
        await b.go('/gallery')
        await b.wait("document.querySelector('.work-card img').naturalWidth>0")
        assert await b.js("document.documentElement.scrollWidth<=innerWidth")
        await b.screenshot('gallery-'+('pc' if b is pc else 'phone'))
        await b.click('[data-public-download]')
        await b.wait("document.querySelector('#download-login').open")
        await b.click('#download-login [data-close]')
        await b.click('.work-card')
        await b.at('/gallery/'+work)
        assert await b.js("document.documentElement.scrollWidth<=innerWidth")
        await b.screenshot('detail-'+('pc' if b is pc else 'phone'))
        assert await b.js("document.querySelector('[data-page-notes]').innerText==='第 1 页讲稿'")
        await b.click('[data-page-next]')
        assert await b.js("document.querySelector('[data-page-notes]').innerText==='第 2 页讲稿'")
        assert not await b.cookie(database.COOKIE)
    await pc.click('[data-public-room]')
    await pc.wait("location.pathname.startsWith('/show/pub_') && !document.querySelector('#app').hidden")
    room = (await pc.js("location.pathname")).split('/')[-1]
    assert (await phone.fetch('/api/rooms/'+room))['status']==403
    assert not await pc.js("document.querySelector('[data-action=offline]')")
    try:
        await pc.wait("document.querySelector('#panel canvas.qr')?.width>0 && !!window.QRCode")
    except AssertionError:
        print(await pc.js("[navigator.onLine, document.querySelector('#status').textContent,document.querySelector('#loadMessage').textContent,document.querySelector('#panel').innerText.slice(0,80)]"))
        raise
    await pair(pc,phone,room,expect_notes='第 1 页讲稿')
    await phone.click('[data-action=read]')
    await phone.wait("document.querySelector('#notes').innerText==='第 1 页讲稿' && document.querySelector('#notes').offsetWidth>0")
    assert not await pc.js("document.querySelector('#notes').offsetWidth")
    await phone.screenshot('public-remote-notes')
    assert not await phone.cookie(database.COOKIE)
    assert not await pc.cookie(database.COOKIE)
    await pc.cdp("Runtime.evaluate",userGesture=True,expression="""{
        const open = window.open;
        window.open = (...args) => window.qaPresenter = open.apply(window,args);
        document.querySelector('[data-action=present]').click();
        window.open = open;
    }""")
    await pc.wait("qaPresenter.document.querySelector('#notes')?.innerText==='第 1 页讲稿' && qaPresenter.document.querySelector('#notes').offsetWidth>0")
    await phone.click('[data-action=next]')
    await pc.wait("document.querySelector('#counter').textContent==='2 / 2'")
    await pc.wait("qaPresenter.document.querySelector('#notes').innerText==='第 2 页讲稿'")
    await pc.js("qaPresenter.close()")
    await pc.cdp('Page.bringToFront')
    await phone.wait("document.querySelector('#notes').innerText==='第 2 页讲稿'")
    await phone.click('[data-action=mirror]')
    await phone.wait("document.querySelector('#gestureSurface').getBoundingClientRect().width>0")
    await phone.click('[data-action=zoomIn]')
    await pc.wait("document.querySelector('#zoomLabel').textContent!=='100%'")
    await phone.click('[data-action=resetZoom]')
    await pc.wait("document.querySelector('#zoomLabel').textContent==='100%'")
    await laser(phone,pc,True)
    await phone.click('[data-tool=pen]')
    await stroke(phone,[(.25,.5),(.5,.5),(.75,.5)],touch=True)
    mark=opacity('#inkCanvas',.5,.5)
    await pc.wait(mark+'>0')
    await pc.click('[data-tool=eraser]')
    await stroke(pc,[(.5,.40),(.5,.6)],touch=False)
    await phone.wait(mark+'===0')
    await pc.click('[data-action=timing]')
    await pc.wait("document.querySelector('#panel[open][data-view=timing]')")
    await pc.click('#dismiss')
    print('Two guests: gallery, preview, login dialog, QR and PIN, navigation, zoom, laser, ink, erase, timer OK')
    await pc.click('[data-action=end]')
    assert not await pc.js("document.querySelector('[data-end-choice=save]')")
    await pc.click('[data-end-choice=discard]')
    for b in (pc,phone):
        await b.wait("document.querySelector('#dialogBody a[href=\"/gallery\"]')")
        assert not await b.js("indexedDB.databases().then(d=>d.some(item=>item.name==='ppt-offline-rooms-v1'))")
        assert (await b.fetch('/api/rooms/'+room))['status']==404
    with database.db() as c:
        assert not c.execute("SELECT 1 FROM rooms").fetchone()
    await phone.click('#dialogBody a')
    await phone.at('/gallery')
    await phone.click('[data-public-download]')
    await phone.wait("document.querySelector('#download-login').open")
    await phone.click('#download-login a')
    await phone.at('/login')
    await phone.login(ident,password)
    await phone.at('/gallery/'+work)
    assert await phone.cookie(database.COOKIE)
    assert (await phone.fetch('/api/gallery/'+work+'/public.pptx', 'HEAD'))['status']==204
    target=database.DATA/'downloads'
    target.mkdir()
    await phone.cdp("Browser.setDownloadBehavior",behavior="allow",downloadPath=str(target))
    await phone.cdp('Runtime.evaluate',expression="document.querySelector('[data-public-download]').click()",userGesture=True)
    for _ in range(120):
        if list(target.glob('*.pptx')): break
        await asyncio.sleep(.2)
    files=list(target.glob('*.pptx'))
    if not files:
        print("Download folder",list(target.iterdir()))
        print(await phone.js("[location.pathname,document.querySelector('#toast')?.innerText,document.querySelector('#download-login')?.open]"))
        print(await phone.fetch('/api/gallery/'+work+'/public.pptx'))
        raise AssertionError("No PPTX download received")
    assert files[0].name=='放映测试-公开版.pptx'
    with zipfile.ZipFile(files[0]) as z:
        assert z.testzip() is None and 'ppt/media/2.png' in z.namelist()
        for n in (1,2):
            assert f'第 {n} 页讲稿'.encode() in z.read(f'ppt/notesSlides/notesSlide{n}.xml')
    print('No local/server history. Guest login -> original work -> verified real member PPTX download.')


if __name__=='__main__':
    # Headless Chromium in a C locale falls back to "download" for Chinese filenames.
    os.environ.update(LC_ALL="C.UTF-8", LANG="C.UTF-8")
    asyncio.run(run('/usr/bin/chromium',exercise))
