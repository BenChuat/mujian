"""Exercise actual Chromium fullscreen transitions and two-client network readouts."""
import argparse
import asyncio
import shutil

from player_tools_browser import pair, run, start_room

METER = "document.querySelector('#linkLatency')"
VISIBLE = f"""(() => {{const n={METER},r=n.getBoundingClientRect();
    if (!n.checkVisibility({{checkOpacity:true,checkVisibilityCSS:true}}) ||
        r.width<=0 || r.left<0 || r.right>innerWidth+1 || r.top<0 || r.bottom>innerHeight+1) return false;
    for(let p=n;p;p=p.parentElement) if(+getComputedStyle(p).opacity<.5) return false;
    return true;}})()"""
# Leave the real socket and server in the loop. Delay only this endpoint's peer
# echo so that assertions on the other endpoint cannot pass on a NAS-only ping.
PROBE = """(() => {
    const Original = window.WebSocket;
    window.WebSocket = class extends Original {
      constructor(...args) {
        if (window.testSocketOffline) throw new Error('Offline fixture');
        super(...args);
        if (!args[0].includes('/navigation?')) window.testRoomSocket = this;
      }
      send(raw) {
        if (JSON.parse(raw).type === 'latency_echo') {
          if (window.testDropEcho) return;
          if (window.testEchoDelay) {
            window.testDelays = (window.testDelays || 0) + 1;
            setTimeout(() => {if (this.readyState===Original.OPEN) super.send(raw);},window.testEchoDelay);
            return;
          }
        }
        super.send(raw);
      }
    };
})()"""


async def gesture(browser, expression):
    result = await browser.cdp('Runtime.evaluate',expression=expression,awaitPromise=True,userGesture=True)
    assert 'exceptionDetails' not in result, result


async def scenario(display, phone, deck):
    for browser in (display, phone):
        await browser.cdp('Page.addScriptToEvaluateOnNewDocument',source=PROBE)
    await phone.cdp('Emulation.setDeviceMetricsOverride',width=320,height=680,deviceScaleFactor=1,mobile=True)
    room = await start_room(display,deck)
    await display.wait(f"{METER}.dataset.scope==='server' && {METER}.innerText.includes('NAS')")
    await pair(display,phone,room)
    for browser in (display,phone):
        await browser.wait(f"{METER}.dataset.scope==='peer' && {VISIBLE}")
    for mode in ('read','mirror'):
        await phone.click('[data-action='+mode+']')
        await phone.wait(VISIBLE)
        await phone.js("document.body.classList.add('calm')")
        assert await phone.js(VISIBLE)
    await display.cdp('Input.dispatchMouseEvent',type='mouseMoved',x=48,y=100)
    await display.wait("document.body.classList.contains('calm') && +getComputedStyle(document.querySelector('header.chrome')).opacity<.1")
    assert await display.js(VISIBLE)
    assert await display.js(f"!{METER}.closest('.chrome')")
    print('Unpaired NAS reading, paired round trips, 320px phone views and idle window verified.',flush=True)

    await gesture(display,"document.documentElement.requestFullscreen()")
    await display.wait(f"document.fullscreenElement && {METER}.hidden")
    await phone.js('window.testEchoDelay=380')
    await display.wait(f"{METER}.dataset.level==='high' && {VISIBLE}")
    assert await phone.js('window.testDelays===1')
    assert await phone.js(f"{METER}.dataset.level==='normal' && {VISIBLE}")
    await phone.js('window.testEchoDelay=0')
    await display.wait(f"{METER}.dataset.level==='high' && Number({METER}.querySelector('[data-latency-value]').textContent)<180")
    await display.wait(f"{METER}.dataset.level==='normal' && {METER}.hidden")
    await display.js('document.exitFullscreen()')
    await display.wait(f"!document.fullscreenElement && {VISIBLE}")
    print('Fullscreen hid healthy RTT, showed the first slow sample, waited for two fast samples and restored on exit.',flush=True)

    await gesture(display,"document.documentElement.requestFullscreen()")
    await phone.js('window.testDropEcho=true')
    await display.wait(f"{METER}.dataset.level==='timeout' && {VISIBLE} && {METER}.innerText.includes('超时')")
    await phone.js('window.testDropEcho=false')
    await display.wait(f"{METER}.dataset.level==='normal' && {METER}.hidden")
    await display.js('document.exitFullscreen()')
    cookies = (await display.cdp('Network.getCookies',urls=[display.site]))['cookies']
    for cookie in cookies:
        if cookie['name']=='ppt_session':
            await phone.session(cookie['value'])
    await phone.cdp('Network.setUserAgentOverride',userAgent='Mozilla/5.0 (Linux; Android 13; Mobile) Chromium/128 Mobile Safari/537.36')
    await phone.cdp('Emulation.setTouchEmulationEnabled',enabled=True,maxTouchPoints=5)
    await phone.go('/show/'+room)
    await phone.wait(f"{METER}.dataset.scope==='server' && {VISIBLE}")
    await gesture(phone,'document.documentElement.requestFullscreen()')
    await phone.wait(f"document.fullscreenElement && {VISIBLE}")
    await phone.js('document.exitFullscreen()')
    await phone.cdp('Page.navigate',url='about:blank')
    await display.wait(f"{METER}.dataset.scope==='server' && {VISIBLE}")
    # An authenticated presenter alone also measures its own route to the NAS.
    await display.go('/present/'+room)
    await display.wait(f"{METER}.dataset.scope==='server' && {VISIBLE}")
    await display.go('/show/'+room)
    await display.wait(f"{METER}.dataset.scope==='server' && {VISIBLE}")
    await gesture(display,'document.documentElement.requestFullscreen()')
    await display.js("window.testSocketOffline=true; window.testRoomSocket.close()")
    await display.wait(f"{METER}.dataset.scope==='none' && {METER}.querySelector('[data-latency-value]').textContent==='—'")
    # Chromium headless may keep all targets foreground. Deliver the same page
    # lifecycle events as back/forward cache while wall time/offline timers run normally.
    await display.js("window.dispatchEvent(new PageTransitionEvent('pagehide',{persisted:true}))")
    await asyncio.sleep(10.2)
    await display.js("window.dispatchEvent(new PageTransitionEvent('pageshow',{persisted:true}))")
    await display.wait(f"{METER}.dataset.level==='timeout' && {METER}.innerText.includes('断开') && {VISIBLE}")
    print('Receipt timeout, mobile fullscreen projection, presenter, and returning to a disconnected page verified.',flush=True)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--chromium',default=shutil.which('chromium'))
    args = parser.parse_args()
    asyncio.run(run(args.chromium,scenario))
