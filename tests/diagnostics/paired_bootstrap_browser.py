"""Check the fast and fallback remote paths on the disposable room_latency_probe server."""
import argparse
import asyncio
import json
from pathlib import Path
import shutil
import tempfile

from player_tools_browser import end
from room_latency_client import local_url
from upload_browser import device


READY = "document.querySelector('#status')?.textContent==='已连接播放电脑'"
PROBE = """(() => {
  const Original = window.WebSocket;
  window.startedHere = true;
  window.starts = 0;
  window.connections = 0;
  window.errors = 0;
  window.addEventListener('error', () => window.errors++);
  window.WebSocket = class extends Original {
    constructor(url, ...rest) {
      window.connections++;
      if (url.includes('bootstrap=1')) {
        window.starts++;
        if (window.failBootstrap === 'throw') throw new Error('fixture fallback');
      }
      super(url, ...rest);
      window.latestSocket = this;
      if (url.includes('bootstrap=1') && window.failBootstrap === 'timeout')
        this.addEventListener('message', e => e.stopImmediatePropagation(), true);
    }
  };
  new MutationObserver(() => {
    if (!window.readyMs && window.startMs && document.querySelector('#status')?.textContent==='已连接播放电脑') {
      window.readyMs = performance.now() - window.startMs;
    }
  }).observe(document, {childList:true, subtree:true});
})();"""


async def delayed_script(display, phone, invite):
    """Hold just the large player module while the PIN and form become usable."""
    await phone.cdp('Fetch.enable',patterns=[{'urlPattern':'*/static/player.js'}])
    try:
        phone.sequence += 1
        await phone.ws.send(json.dumps({'id':phone.sequence,'method':'Page.navigate',
                                        'params':{'url':phone.site+invite}}))
        request = None
        navigated = False
        async with asyncio.timeout(15):
            while not request or not navigated:
                event = json.loads(await phone.ws.recv())
                if event.get('id') == phone.sequence:
                    assert 'error' not in event
                    navigated = True
                if event.get('method') == 'Fetch.requestPaused':
                    request = event['params']['requestId']
        await display.wait("document.querySelector('#dialogBody .code')?.textContent.length===6")
        await phone.wait("document.querySelector('#pairInput')?.offsetWidth>0")
        assert await phone.js("window.connections===0 && document.querySelector('#pairForm button').disabled")
        await phone.input('#pairInput','12')
        await phone.cdp('Fetch.continueRequest',requestId=request)
        await phone.at(invite)
        await phone.wait("!document.querySelector('#pairForm button').disabled")
        assert await phone.js("document.querySelector('#pairInput').value==='12'")
        assert await phone.js("performance.getEntriesByType('resource').filter(r=>r.name.includes('/begin?')).length===1")
    finally:
        await phone.cdp('Fetch.disable')


async def exercise(display, phone, fallback):
    await display.go('/healthz')
    room = await display.js("""fetch('/api/rooms', {method:'POST',headers:{'Content-Type':'application/json'},
        body:JSON.stringify({deck_id:'fixture-timing'})}).then(r=>r.json()).then(d=>d.room_id)""")
    assert room
    await display.go('/show/'+room)
    await display.wait("document.querySelector('#status')?.textContent==='已联网'")
    if not await display.js("document.querySelector('#panel').open"):
        await display.click('[data-action=invite]')
    await display.wait("document.querySelector('#inviteAddress input')?.value")
    invite = await display.js("new URL(document.querySelector('#inviteAddress input').value).pathname")
    probe = await phone.cdp('Page.addScriptToEvaluateOnNewDocument',
                            source='window.failBootstrap='+json.dumps(fallback)+';'+PROBE)
    if not fallback:
        await delayed_script(display, phone, invite)
    else:
        await phone.go(invite)
    await phone.cdp('Page.removeScriptToEvaluateOnNewDocument', identifier=probe['identifier'])
    await display.wait("document.querySelector('#dialogBody .code')?.textContent.length===6")
    pin = await display.js("document.querySelector('#dialogBody .code').textContent")
    await phone.wait("!document.querySelector('#pairForm button').disabled")
    assert await phone.js("window.dispatchEvent(new Event('online')); window.connections===1")
    if fallback != 'throw':
        await phone.wait("window.latestSocket.readyState===WebSocket.OPEN")
        assert await phone.js("window.latestSocket.url.includes('/ws/join/wait?')")
    wrong = str((int(pin)+1)%1000000).zfill(6)
    await phone.input('#pairInput',wrong)
    await phone.click('#pairForm button')
    await phone.wait("document.querySelector('#pairFeedback').textContent.includes('不正确')")
    await phone.input('#pairInput',pin)
    await phone.js("window.startMs=performance.now();document.querySelector('#pairForm button').click()")
    await phone.at('/remote/'+room)
    await phone.wait(READY)
    assert await phone.js("window.startedHere && !document.querySelector('#pairInput').value")
    assert await phone.js("window.starts") == (2 if fallback == 'throw' else 1)
    assert await phone.js("document.querySelector('#notes').textContent==='Fixture notes'")
    await phone.click('#linkLatency')
    await phone.wait("document.querySelector('[data-field=pair]')?.textContent.endsWith(' ms')")
    await phone.click('#dismiss')
    requests = await phone.js("""performance.getEntriesByType('resource')
        .filter(r=>new URL(r.name).pathname.startsWith('/api/rooms/')).length""")
    assert requests == int(bool(fallback)), requests
    elapsed = await phone.js("window.readyMs")
    if not fallback:
        await phone.js("""window.latestSocket.close(); window.dispatchEvent(new Event('online'))""")
        await phone.wait("window.connections===2 && window.latestSocket.readyState===WebSocket.OPEN && "+READY)
        assert await phone.js("window.errors===0")
    await phone.click('[data-action=next]')
    await display.wait("document.querySelector('#notesPage').textContent==='第 2 页'")
    await phone.cdp('Page.reload')
    await phone.wait("!window.startedHere && "+READY)
    await phone.wait("document.querySelector('#notesPage').textContent==='第 2 页'")
    await phone.click('[data-action=prev]')
    await display.wait("document.querySelector('#notesPage').textContent==='第 1 页'")
    await end(display,'discard')
    await phone.wait("document.querySelector('#panel[data-view=finished]')?.open")
    print('forced fallback',fallback,'config requests',requests,'submit to connected ms',round(elapsed,1),
          'first turn, reload, reverse turn and discard OK', flush=True)


async def run(args):
    site = local_url(args.url)
    assert (args.directory / 'data/.room-timing-fixture').is_file()
    token = (args.directory / 'fixture-cookie').read_text()
    with tempfile.TemporaryDirectory() as folder:
        temp = Path(folder)
        async with device(site,temp/'display',args.chromium) as display, device(site,temp/'phone',args.chromium) as phone:
            await display.session(token)
            await phone.cdp('Emulation.setDeviceMetricsOverride',width=390,height=844,deviceScaleFactor=2,mobile=True)
            for fallback in (False, 'throw', 'timeout'):
                await exercise(display, phone, fallback)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--directory', required=True, type=Path)
    parser.add_argument('--url',default='http://127.0.0.1:18258')
    parser.add_argument('--chromium',default=shutil.which('chromium'))
    args = parser.parse_args()
    asyncio.run(run(args))
