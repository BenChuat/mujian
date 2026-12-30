"""Measure touch release to a changed projector frame on two independent Chromium profiles.

Use a disposable owner session on stdin and a ready test deck whose blank centers
alternate red and blue, starting with red. Both browsers must share a host clock.
The CDP frame timestamp is for the browser compositor, before physical screen scanout.
"""
import argparse
import asyncio
import base64
from contextlib import asynccontextmanager
import json
import math
from pathlib import Path
import shutil
import statistics
import struct
import sys
import tempfile
import zlib

import websockets

from player_tools_browser import end, pair, start_room
from upload_browser import device


def frame_color(png):
    """Read the center pixel of Chrome's small, 8-bit RGB/RGBA PNG screencast."""
    offset, compressed = 8, bytearray()
    while offset < len(png):
        length, tag = struct.unpack_from('>I4s', png, offset)
        data = png[offset+8:offset+8+length]
        if tag == b'IHDR':
            width, height, bits, color, _, _, interlace = struct.unpack('>IIBBBBB', data)
            assert bits == 8 and color in (2, 6) and not interlace
        elif tag == b'IDAT':
            compressed.extend(data)
        offset += 12 + length
    bpp = 3 if color == 2 else 4
    stride = width * bpp + 1
    raw = zlib.decompress(compressed)
    prev = bytearray((width//2 + 1)*bpp)
    for y in range(height//2 + 1):
        start = y*stride
        kind = raw[start]
        row = raw[start+1:start+1+len(prev)]
        current = bytearray(row)
        for i, val in enumerate(row):
            left = current[i-bpp] if i >= bpp else 0
            up = prev[i]
            if kind == 1:
                val += left
            elif kind == 2:
                val += up
            elif kind == 3:
                val += (left+up)//2
            elif kind == 4:
                corner = prev[i-bpp] if i >= bpp else 0
                p = left+up-corner
                a, b, c = abs(p-left), abs(p-up), abs(p-corner)
                val += left if a <= b and a <= c else up if b <= c else corner
            else:
                assert kind == 0
            current[i] = val & 255
        prev = current
    r, g, b = prev[-bpp:][:3]
    if r > g+35 and r > b+50:
        return 'red'
    if b > g+15 and b > r+50:
        return 'blue'


@asynccontextmanager
async def compositor(browser):
    target = (await browser.cdp('Target.getTargetInfo'))['targetInfo']['targetId']
    port = browser.ws.remote_address[1]
    async with websockets.connect(f'ws://127.0.0.1:{port}/devtools/page/{target}') as ws:
        frames = asyncio.Queue()
        await ws.send(json.dumps({'id':1,'method':'Page.startScreencast',
                                  'params':{'format':'png','maxWidth':128,'maxHeight':96}}))
        async def observe():
            last = None
            async for packet in ws:
                msg = json.loads(packet)
                if msg.get('method') != 'Page.screencastFrame':
                    continue
                frame = msg['params']
                await ws.send(json.dumps({'id':2,'method':'Page.screencastFrameAck',
                                          'params':{'sessionId':frame['sessionId']}}))
                color = frame_color(base64.b64decode(frame['data']))
                if color != last:
                    frames.put_nowait((color, frame['metadata']['timestamp']*1000))
                    last = color
        task = asyncio.create_task(observe())
        async def until(color, since=0):
            async with asyncio.timeout(12):
                while True:
                    if task.done():
                        task.result()
                    seen, stamp = await frames.get()
                    if seen == color and stamp >= since:
                        return stamp
        try:
            yield until
        finally:
            task.cancel()
            await asyncio.gather(task,return_exceptions=True)


async def check_meter(display, phone):
    # Delay only diagnostic replies from these two browser processes.
    for browser in (phone, display):
        await browser.js("""(() => {
            const send = WebSocket.prototype.send;
            WebSocket.prototype.send = function(data) {
                if (window.echoDelay && typeof data === 'string' && JSON.parse(data).type === 'latency_echo') {
                    setTimeout(() => { if(this.readyState === 1) send.call(this,data); }, window.echoDelay);
                    return;
                }
                return send.call(this,data);
            };
            window.meter = () => {
                const el = document.getElementById('linkLatency'), css = getComputedStyle(el);
                return {scope:el.dataset.scope, level:el.dataset.level, text:el.textContent,
                        visible:el.getBoundingClientRect().width > 0 && css.visibility === 'visible' && +css.opacity > .5};
            };
        })()""")
        await browser.wait("meter().visible && meter().scope === 'peer' && /\\d+/.test(meter().text)")
    toggle_fullscreen = "document.querySelector('[data-action=full]').click()"
    await display.cdp('Runtime.evaluate',expression=toggle_fullscreen,userGesture=True)
    await display.wait("document.fullscreenElement && !meter().visible")
    for browser in (phone, display):
        await browser.js('window.echoDelay=520')
    for browser in (phone, display):
        await browser.wait("meter().visible && meter().level === 'high'")
    print('Isolated delayed echoes over the paired site:',await display.js('meter()'),await phone.js('meter()'), flush=True)
    for browser in (phone, display):
        await browser.js('window.echoDelay=0')
    await display.wait("document.fullscreenElement && !meter().visible")
    await phone.wait("meter().visible && meter().level !== 'high'")
    await display.js(toggle_fullscreen)
    await display.wait("!document.fullscreenElement && meter().visible")
    assert await display.js("""(() => {
        let exited = false;
        Object.defineProperty(document,'webkitFullscreenElement',{value:document.documentElement,configurable:true});
        Object.defineProperty(document,'webkitExitFullscreen',{value:()=>{exited=true},configurable:true});
        try { document.querySelector('[data-action=full]').click(); return exited; }
        finally { delete document.webkitFullscreenElement; delete document.webkitExitFullscreen; }
    })()""")
    print('Healthy window, healthy fullscreen, warning and recovery verified on the paired site.',flush=True)


async def collect(args, token, app_delay, run):
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        async with (device(args.site,Path(tmp)/'pc',args.chromium) as pc,
                    device(args.site,Path(tmp)/'phone',args.chromium) as phone):
            await pc.session(token)
            await pc.cdp('Emulation.setDeviceMetricsOverride',width=960,height=640,deviceScaleFactor=1,mobile=False)
            await phone.cdp('Emulation.setDeviceMetricsOverride',width=390,height=844,deviceScaleFactor=1,mobile=True)
            await phone.cdp('Emulation.setTouchEmulationEnabled',enabled=True,maxTouchPoints=5)
            await pc.cdp('Page.addScriptToEvaluateOnNewDocument',source="""
                window.wirePages = {};
                window.WebSocket = class extends WebSocket {
                  constructor(...args) {
                    super(...args);
                    this.addEventListener('message', e => {
                      const state = JSON.parse(e.data).state;
                      if (state && !(state.page in wirePages)) wirePages[state.page] = performance.timeOrigin + performance.now();
                    });
                  }
                };
            """)
            if app_delay:
                await pc.cdp('Network.emulateNetworkConditions',offline=False,latency=app_delay,
                             downloadThroughput=2*1024*1024, uploadThroughput=2*1024*1024)
            room = await start_room(pc,args.deck)
            try:
                await pair(pc,phone,room)
            except AssertionError:
                print('Display pairing UI:', await pc.js("""({
                    online:navigator.onLine, status:document.getElementById('status').textContent,
                    open:document.getElementById('panel').open, title:document.getElementById('dialogTitle').textContent,
                    message:document.querySelector('#dialogBody p')?.textContent,
                    requests:performance.getEntriesByType('resource').filter(e=>e.name.endsWith('/invite'))
                        .map(e=>({status:e.responseStatus,duration:e.duration}))})"""),flush=True)
                raise
            await phone.click('[data-action=read]')
            await phone.js("""document.addEventListener('pointerup',e=>{
                if(e.target.closest('[data-action=next]')) window.touchReleased=performance.timeOrigin+performance.now();
            },true)""")
            point = await phone.js("""(() => {const r=document.querySelector('[data-action=next]').getBoundingClientRect();
                                        return {x:r.x+r.width/2,y:r.y+r.height/2}})()""")
            samples = []
            async with compositor(pc) as until:
                await until('red')
                for page in range(1,args.pages):
                    await asyncio.sleep(.65)
                    await phone.cdp('Input.dispatchTouchEvent',type='touchStart',touchPoints=[point])
                    await phone.cdp('Input.dispatchTouchEvent',type='touchEnd',touchPoints=[])
                    released = await phone.js('window.touchReleased')
                    assert released
                    painted = await until('blue' if page % 2 else 'red', released)
                    received = await pc.js(f'window.wirePages[{page}]')
                    assert received and painted >= received-2, (page, received, painted)
                    samples.append({'run':run,'display_network_ms':app_delay,'page':page+1,
                                    'touch_to_state_ms':round(received-released,1),
                                    'touch_to_frame_ms':round(painted-released,1)})
            if args.check_meter and run == 1 and app_delay == 0:
                await check_meter(pc, phone)
            await end(pc,'discard')
            await pc.wait("document.querySelector('#syncEnd')?.textContent.includes('未保存')")
            return samples


async def main(args):
    token = sys.stdin.read().strip()
    if not token or args.pages < 2 or args.rounds < 1:
        raise ValueError('A disposable owner session, at least two pages, and one round are required.')
    samples = []
    for run in range(args.rounds):
        for delay in args.latency if run % 2 == 0 else reversed(args.latency):
            samples.extend(await collect(args, token, delay, run+1))
            args.output.write_text(json.dumps(samples), encoding='utf-8')
    for delay in args.latency:
        group = [s for s in samples if s['display_network_ms'] == delay]
        for key in ('touch_to_state_ms','touch_to_frame_ms'):
            values = sorted(s[key] for s in group)
            print(f'{delay} ms profile, n={len(values)}, {key}: median {statistics.median(values):.1f}, '
                  f'p95 {values[math.ceil(.95*len(values))-1]:.1f}', flush=True)


if __name__=='__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--site',required=True)
    parser.add_argument('--deck',required=True)
    parser.add_argument('--output',type=Path,required=True)
    parser.add_argument('--pages',type=int,default=12)
    parser.add_argument('--rounds',type=int,default=2)
    parser.add_argument('--check-meter',action='store_true')
    parser.add_argument('--latency',type=int,nargs='+',default=[0,140])
    parser.add_argument('--chromium',default=shutil.which('chromium'))
    asyncio.run(main(parser.parse_args()))
