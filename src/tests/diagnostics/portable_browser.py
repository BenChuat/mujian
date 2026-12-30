"""Exercise an extracted NAS package from a fresh phone profile on an isolated IPv4 LAN.

Run with the normal server dependencies and Chromium. The acceptance package needs a
writable directory, at least two visible slides and a first slide with speaker notes.
"""
import argparse
import asyncio
import json
import os
from pathlib import Path
import shutil
import sys
import tempfile
from urllib.parse import urlsplit

from player_tools_browser import end, laser, opacity, stroke
from upload_browser import device


async def navigate(browser, url):
    await browser.cdp('Page.navigate', url=url)


async def accept(bundle, chromium, output):
    manifest = json.loads((bundle/'render'/'manifest.json').read_text(encoding='utf-8'))
    first, second = [i for i,s in enumerate(manifest['slides']) if not s.get('hidden')][:2]
    assert manifest['slides'][first].get('notes'), 'Expected a fixture with notes'
    os.environ.update(NO_PROXY='*', no_proxy='*')
    with tempfile.TemporaryDirectory() as temp:
        work = Path(temp)
        launch_file = work/'owner-url'
        process = await asyncio.create_subprocess_exec(
            sys.executable, '-B', '-m', 'offline_host', '--package', str(bundle), '--no-browser',
            '--launch-url-file', str(launch_file), '--port', '0', cwd=bundle,
            env={**os.environ, 'PYTHONPATH':str(bundle)})
        try:
            for _ in range(450):
                if launch_file.exists() and launch_file.stat().st_size:
                    break
                if process.returncode is not None:
                    raise RuntimeError('Portable host stopped during startup')
                await asyncio.sleep(.1)
            url = launch_file.read_text(encoding='utf-8').strip()
            local = urlsplit(url)
            desktop_origin = f'{local.scheme}://{local.netloc}'
            async with device(desktop_origin,work/'desktop',chromium) as pc:
                await pc.cdp('Emulation.setDeviceMetricsOverride', width=1280,height=800,deviceScaleFactor=1,mobile=False)
                await pc.cdp('Page.addScriptToEvaluateOnNewDocument', source="""
                    window.WebSocket = class extends WebSocket {
                      constructor(...args) {
                        super(...args);
                        this.addEventListener('message', e => {
                          if (window.dropSaveReceipt && JSON.parse(e.data).state?.ended) {
                            window.dropSaveReceipt = false;
                            window.lostSaveReceipt = true;
                            e.stopImmediatePropagation();
                            this.close();
                          }
                        });
                      }
                    };
                """)
                await navigate(pc,url)
                await pc.wait("location.pathname.startsWith('/show/') && !!document.querySelector('#inviteAddress input')?.value")
                room = (await pc.js('location.pathname')).split('/')[-1]
                lan = await pc.js("new URL(document.querySelector('#inviteAddress input').value).origin")
                assert lan != desktop_origin and urlsplit(lan).hostname not in ('localhost','127.0.0.1')
                await pc.click('.lanInviteHelp button')
                await pc.wait("document.querySelector('#panel').dataset.view==='network' && document.querySelector('.lanSetup .primary')")
                await pc.click('.lanSetup .primary')
                await pc.wait("!!document.querySelector('#inviteAddress input')?.value")
                async with device(lan,work/'phone',chromium) as phone:
                    await phone.cdp('Emulation.setDeviceMetricsOverride',width=390,height=844,deviceScaleFactor=2,mobile=True)
                    await phone.cdp('Emulation.setTouchEmulationEnabled',enabled=True,maxTouchPoints=5)
                    # A clean browser uses only the short address printed beside the QR code.
                    await navigate(phone,lan+'/')
                    await phone.wait("location.pathname.startsWith('/join/') && !document.querySelector('#joinView').hidden")
                    assert (await phone.fetch('/api/rooms/'+room))['status'] in (401,403)
                    asset = '/assets/'+room+'/'+manifest['slides'][first]['image']
                    assert (await phone.fetch(asset))['status'] in (401,403)
                    await pc.wait("document.querySelector('#dialogBody .code')?.textContent.length===6")
                    pin = await pc.js("document.querySelector('#dialogBody .code').textContent")
                    await phone.input('#pairInput',pin)
                    await phone.click('#pairForm button')
                    await phone.at('/remote/'+room)
                    await phone.wait("document.querySelector('#status')?.textContent==='已连接播放电脑'")
                    await phone.wait("document.querySelector('#notes')?.textContent.trim()==="+json.dumps(manifest['slides'][first]['notes'].strip()))
                    assert (await phone.fetch('/api/portable/network'))['status'] in (401,403)
                    await phone.click('[data-action=mirror]')
                    await phone.wait("document.querySelector('#slideImage').naturalWidth>0")
                    page_state = "fetch('/api/rooms/%s').then(r=>r.json()).then(v=>v.state)" % room
                    if manifest.get('dynamic') and manifest['slides'][first].get('media') and not manifest['slides'][first].get('staticOnly'):
                        await pc.wait("!!document.querySelector('#engineStage iframe') && !document.querySelector('#engineStage').hidden")
                        await phone.click('#mediaControl')
                        await phone.click('#dialogBody .row .primary')
                        await pc.wait(page_state+".then(s=>s.media.action==='play')")
                        await phone.click('#mediaControl')
                        await phone.click('#dialogBody .row button:nth-child(2)')
                        await pc.wait(page_state+".then(s=>s.media.action==='pause')")
                    await laser(phone,pc,True)
                    await phone.click('[data-tool=pen]')
                    await stroke(phone,[(.25,.35),(.43,.35),(.67,.35)],touch=True)
                    mark = opacity('#inkCanvas',.48,.35)
                    await pc.wait(mark+'>0')
                    await phone.click('[data-tool=eraser]')
                    await stroke(phone,[(.49,.30),(.49,.40)],touch=True)
                    await pc.wait(mark+'===0')
                    await phone.click('[data-action=undo]')
                    await pc.wait(mark+'>0')
                    await phone.click('[data-action=zoomIn]')
                    await pc.wait("document.querySelector('#zoomLabel').textContent!=='100%'")
                    await phone.click('[data-action=resetZoom]')
                    await pc.wait("document.querySelector('#zoomLabel').textContent==='100%'")
                    await phone.click('[data-action=read]')
                    await phone.click('#nextPreview')
                    await pc.wait(page_state+f".then(s=>s.page==={second})")
                    await phone.cdp('Page.reload')
                    await phone.wait("document.querySelector('#status')?.textContent==='已连接播放电脑'")
                    await pc.js("window.dropSaveReceipt = true")
                    await end(pc,'save')
                    await pc.wait("document.querySelector('#syncEnd')?.textContent.includes('放映包')")
                    assert await pc.js("window.lostSaveReceipt && !!document.querySelector('a[href=\"/api/portable/record\"]')")
                    await phone.wait("document.querySelector('#panel[data-view=finished]')?.open")
                    obj = await pc.js("fetch('/api/portable/record').then(r=>r.json())")
                    assert obj['format']=='mujian-record' and obj['state']['ended']
                    assert obj['state']['ink'][str(first)] and obj['state'].get('timing')
                    files=list(bundle.glob('*.mujian-record.json'))
                    assert len(files)==1 and obj==json.loads(files[0].read_text(encoding='utf-8'))
                    await pc.click('#dialogBody button')
                    await pc.wait(f"location.pathname.startsWith('/show/') && !location.pathname.endsWith('/{room}') && document.querySelector('#inviteAddress input')")
                    await pc.click('#dismiss')
                    await end(pc,'discard')
                    await pc.wait("document.querySelector('#syncEnd')?.textContent==='本场记录未保存。'")
                    assert list(bundle.glob('*.mujian-record.json'))==files
                    shutil.copyfile(files[0],output)
                    print('Fresh phone over LAN: PIN, private notes, page navigation, zoom, laser, eraser/undo, reconnect, save and discard passed.',flush=True)
        finally:
            if process.returncode is None:
                process.terminate()
                try:
                    await asyncio.wait_for(process.wait(),12)
                except TimeoutError:
                    process.kill()
                    await process.wait()


if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('bundle',type=Path)
    p.add_argument('--record-out',required=True,type=Path)
    p.add_argument('--chromium',default=shutil.which('chromium'))
    args=p.parse_args()
    if not args.chromium:
        p.error('Specify --chromium')
    asyncio.run(accept(args.bundle.resolve(),args.chromium,args.record_out))
