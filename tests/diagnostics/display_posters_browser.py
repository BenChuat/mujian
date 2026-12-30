"""Exercise private slide image reuse and a superseded cold jump in real Chromium.

Run PYTHONPATH=. python tests/diagnostics/display_posters_browser.py --chromium /path/to/chromium.
"""
import argparse
import asyncio
import json
import shutil

from player_tools_browser import pair, run, start_room


async def exercise(display, phone, deck):
    from database import DECKS
    folder = DECKS/deck/'render'
    slides = []
    for index, height in enumerate([90, 120, 90, 90, 90, 160]):
        name = f'slide{index}.svg'
        (folder/name).write_text(f'<svg xmlns="http://www.w3.org/2000/svg" width="160" height="{height}">'
                                f'<rect width="100%" height="100%" fill="rgb({index*40},90,130)"/></svg>')
        slides.append({'image':name, 'width':160, 'height':height, 'hidden':index==2})
    (folder/'manifest.json').write_text(json.dumps({'width':160, 'height':90, 'slides':slides,
                                                    'files':[s['image'] for s in slides]}))
    await display.cdp('Page.addScriptToEvaluateOnNewDocument',source="""
        window.decoded = new Map();
        window.imageRefs = [];
        window.WebSocket = class extends WebSocket {
            constructor(...args) { super(...args); window.roomSocket = this; }
        };
        const decode = HTMLImageElement.prototype.decode;
        HTMLImageElement.prototype.decode = async function () {
            await decode.call(this);
            const file = new URL(this.src).pathname.split('/').pop();
            if (file === 'slide5.svg' && !window.releaseLast)
                await new Promise(resolve => window.releaseLast = resolve);
            if (window.trackLiveImages) imageRefs.push(new WeakRef(this));
            else decoded.set(file,this);
        };
    """)
    room = await start_room(display,deck)
    await display.wait("decoded.has('slide1.svg') && document.querySelector('#slideImage').naturalHeight===90")
    assert await display.js("decoded.size===2")
    if await display.js("document.querySelector('#panel').open"):
        await display.click('#dismiss')
    await display.click('[data-action=next]')
    await display.wait("document.querySelector('#slideImage')===decoded.get('slide1.svg') && decoded.has('slide3.svg')")
    assert await display.js("!decoded.has('slide2.svg') && !decoded.has('slide4.svg')")
    await display.click('[data-action=prev]')
    await display.wait("document.querySelector('#slideImage')===decoded.get('slide0.svg')")
    assert await display.js("""performance.getEntriesByType('resource')
        .filter(e=>new URL(e.name).pathname.endsWith('/slide0.svg')).length===1""")

    key = "document.dispatchEvent(new KeyboardEvent('keydown',{key:%s,bubbles:true}))"
    await display.js(key % "'End'")
    await display.wait("typeof releaseLast==='function' && document.querySelector('#counter').textContent==='5 / 5'")
    hidden_ink = "getComputedStyle(document.querySelector('#inkCanvas')).visibility==='hidden'"
    blocked_input = "getComputedStyle(document.querySelector('#gestureSurface')).pointerEvents==='none'"
    assert await display.js(f"{hidden_ink} && {blocked_input} && document.querySelector('#slideImage').naturalHeight===90")
    await display.js(key % "'Home'")
    await display.wait("""document.querySelector('#counter').textContent==='1 / 5' &&
        !document.querySelector('#slideBox').classList.contains('awaitingPage')""")
    await display.js("releaseLast()")
    await display.wait("decoded.has('slide5.svg')")
    assert await display.js("""document.querySelector('#slideImage').src.endsWith('/slide0.svg') &&
        getComputedStyle(document.querySelector('#inkCanvas')).visibility==='visible'""")
    print('Warmed visible page reused its decoded node, previous page reused its request, '
          'and a superseded cold jump kept ink and input aligned.',flush=True)

    await display.cdp('Network.setBlockedURLs',urls=['*/slide4.svg'])
    await display.js(key % "'End'")
    await display.wait("document.querySelector('#slideImage').src.endsWith('/slide5.svg')")
    await display.click('[data-action=prev]')
    await display.wait("document.querySelector('#slideImage').alt.includes('图片加载失败')")
    assert await display.js(f"{hidden_ink} && {blocked_input}")
    await display.cdp('Network.setBlockedURLs',urls=[])
    await display.js("window.closedRoomSocket=roomSocket;roomSocket.close(1000)")
    await display.wait("roomSocket!==closedRoomSocket && roomSocket.readyState===WebSocket.OPEN")
    await display.wait("""document.querySelector('#slideImage').src.endsWith('/slide4.svg') &&
        document.querySelector('#slideImage').naturalWidth===160 &&
        !document.querySelector('#slideBox').classList.contains('awaitingPage')""")
    print('An unavailable image kept inputs off the broken slide and recovered on reconnect.',flush=True)

    await display.js(key % "'Home'")
    await display.wait("document.querySelector('#slideImage').src.endsWith('/slide0.svg')")
    assert await phone.js("location.href==='about:blank'")
    await display.js("decoded.clear(); window.trackLiveImages=true")
    for _ in range(16):
        for action, pages in [('next',(1,3,4,5)),('prev',(4,3,1,0))]:
            for page in pages:
                xy = await display.js(f"""(() => {{
                    const r = document.querySelector('[data-action={action}]').getBoundingClientRect();
                    return {{x:r.x+r.width/2,y:r.y+r.height/2}};
                }})()""")
                await display.cdp('Input.dispatchMouseEvent',type='mouseMoved',**xy)
                await display.cdp('Input.dispatchMouseEvent',type='mousePressed',button='left',clickCount=1,**xy)
                await display.cdp('Input.dispatchMouseEvent',type='mouseReleased',button='left',clickCount=1,**xy)
                await display.wait(f"document.querySelector('#slideImage').src.endsWith('/slide{page}.svg')")
    await display.wait("imageRefs.length>32")
    await display.cdp('HeapProfiler.collectGarbage')
    live = await display.js("imageRefs.filter(ref=>ref.deref()).length")
    assert live<=3,live
    print(f'128 consecutive mouse clicks on the unpaired display showed the correct slides; '
          f'{live} tracked image nodes remained live after collection.',flush=True)

    await display.js(key % "'Home'")
    await display.wait("document.querySelector('#counter').textContent==='1 / 5'")
    await phone.cdp('Emulation.setDeviceMetricsOverride',width=390,height=844,deviceScaleFactor=1,mobile=True)
    await phone.cdp('Page.addScriptToEvaluateOnNewDocument',source="""
        const decodePoster = HTMLImageElement.prototype.decode;
        HTMLImageElement.prototype.decode = async function() {
            await decodePoster.call(this);
            if (this.src.endsWith('/slide5.svg') && !window.releasePhone)
                await new Promise(resolve => window.releasePhone = resolve);
        };
    """)
    await pair(display,phone,room)
    await phone.wait("document.querySelector('#slideImage').src.endsWith('/slide0.svg')")
    await display.js(key % "'End'")
    await phone.wait("typeof releasePhone==='function'")
    assert await phone.js(f"{hidden_ink} && {blocked_input} && document.querySelector('#slideImage').naturalHeight===90")
    await display.js(key % "'Home'")
    await phone.wait("document.querySelector('#counter').textContent==='1 / 5'")
    await phone.js("releasePhone()")
    await phone.wait(f"!({hidden_ink}) && !({blocked_input}) && document.querySelector('#slideImage').src.endsWith('/slide0.svg')")
    await phone.cdp('Network.enable')
    await phone.cdp('Network.setBlockedURLs',urls=['*/slide1.svg'])
    await display.click('[data-action=next]')
    await phone.wait("!document.querySelector('.posterRetry').hidden")
    assert await phone.js(f"{hidden_ink} && {blocked_input}")
    await phone.cdp('Network.setBlockedURLs',urls=[])
    await phone.click('.posterRetry')
    await phone.wait(f"!({blocked_input}) && document.querySelector('#slideImage').naturalHeight===120")
    print('Phone held input while decoding, ignored a superseded page and recovered after a manual retry.',flush=True)


if __name__=='__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--chromium',default=shutil.which('chromium'))
    args = parser.parse_args()
    if not args.chromium:
        parser.error('Specify --chromium')
    asyncio.run(run(args.chromium,exercise))
