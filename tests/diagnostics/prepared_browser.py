"""Reload a prepared show when Wi-Fi remains up but the NAS stops responding."""
import argparse
import asyncio
import shutil
import time

from starlette.responses import JSONResponse
from player_tools_browser import run, start_room


async def prepared(display, _phone, deck):
    from app import app
    if not await display.js('navigator.onLine'):
        # A network-less test container can still exercise a stalled HTTP
        # server on loopback. Emulate the Wi-Fi indicator in Chromium only.
        await display.cdp('Network.overrideNetworkState', offline=False, latency=1,
                          downloadThroughput=16_000_000, uploadThroughput=16_000_000, connectionType='wifi')
        print('Using Chromium Wi-Fi status emulation on loopback.',flush=True)
    room = await start_room(display,deck)
    await display.wait("document.querySelector('#status').textContent==='已联网'")
    if await display.js("document.querySelector('#panel').open"):
        await display.click('#dismiss')
    await display.click('[data-action=offline]')
    await display.click('#dialogBody .primary')
    await display.wait("document.querySelector('#dialogBody').textContent.includes('已校验完整')")
    await display.click('#dismiss')
    await display.wait("!!navigator.serviceWorker.controller")
    assert await display.js('navigator.onLine'), 'This test needs a network interface, e.g. a Docker internal network'
    before = await display.js('performance.timeOrigin')
    api = '/api/rooms/'+room
    old = app.middleware_stack
    mode = 'stall'
    stalled = set()
    stop = time.monotonic() + 18

    async def unreliable(scope, receive, send):
        path = scope['path']
        if mode=='deny' and path==api:
            return await JSONResponse({'detail':'配对授权已撤销'},status_code=403)(scope,receive,send)
        if mode=='stall':
            stalled.add(path.split('/')[1])
            while mode=='stall' and time.monotonic() < stop:
                await asyncio.sleep(.1)
        return await old(scope,receive,send)

    app.middleware_stack = unreliable
    try:
        started=time.monotonic()
        print("Blocking NAS responses, navigator.onLine is true.",flush=True)
        try:
            async with asyncio.timeout(15):
                await display.cdp('Page.reload')
                await display.wait(f"performance.timeOrigin!=={before} && document.querySelector('#app')?.hidden===false"
                                   " && document.querySelector('#slideImage')?.naturalWidth>0")
        except (TimeoutError,AssertionError):
            print("No poster after %.2f s"% (time.monotonic()-started),sorted(stalled),flush=True)
            raise
        elapsed=time.monotonic()-started
        assert await display.js('navigator.onLine')
        assert {'show','api'} <= stalled,stalled
        assert elapsed < 12,elapsed
        await display.click('[data-action=next]')
        await display.wait("document.querySelector('#counter').textContent.trim().startsWith('2') && document.querySelector('#slideImage').naturalWidth>0")
        print('Wi-Fi online with stalled NAS, prepared first slide in %.2f s, local navigation OK'%elapsed,flush=True)
        mode = 'normal'
        await display.wait("document.querySelector('#status').textContent==='已联网'")
        await display.wait(f"fetch('{api}').then(r=>r.json()).then(data=>data.state.page===1)")
        mode = 'deny'
        await display.cdp('Page.reload')
        await display.wait("document.querySelector('#loadMessage')?.textContent==='配对授权已撤销'")
        assert await display.js("document.querySelector('#app').hidden")
        print('Reconnected, synced offline page and honored explicit HTTP 403 on next reload.',flush=True)
    finally:
        mode = 'normal'
        app.middleware_stack = old


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--chromium',default=shutil.which('chromium'))
    args=parser.parse_args()
    if not args.chromium: parser.error('Specify --chromium')
    asyncio.run(run(args.chromium,prepared))
