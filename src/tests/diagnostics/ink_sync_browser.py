"""Check the preview-to-saved handoff and shared, erasable page ink with two browser profiles."""
import asyncio
import json
from player_tools_browser import run, start_room, pair, stroke, opacity, end


async def hold_next_ink(browser):
    # Hold only this browser's durable ink message. All previews, real rendering,
    # room events and the desktop's own commands still run normally.
    await browser.js("""(() => {
        window.qaRelease = null;
        const send = WebSocket.prototype.send;
        WebSocket.prototype.send = function(data) {
            if (JSON.parse(data).type === 'ink' && !window.qaRelease) {
                window.qaRelease = () => { WebSocket.prototype.send = send; send.call(this,data); }; return;
            }
            return send.call(this,data);
        };
    })()""")


async def exercise(pc, phone, deck):
    await pc.cdp('Emulation.setDeviceMetricsOverride', width=1200,height=740,deviceScaleFactor=1,mobile=False)
    await phone.cdp('Emulation.setDeviceMetricsOverride', width=390,height=844,deviceScaleFactor=2,mobile=True)
    await phone.cdp('Emulation.setTouchEmulationEnabled',enabled=True,maxTouchPoints=5)
    room = await start_room(pc,deck)
    await pair(pc,phone,room)
    await phone.click('[data-tool=pen]')
    await hold_next_ink(phone)
    wet, dry = opacity('#previewInk',.46,.38), opacity('#inkCanvas',.46,.38)
    await pc.js(f"""window.qaInkFrames=[]; window.qaTrackInk=true;
      requestAnimationFrame(function sample(){{
        qaInkFrames.push(Math.max({wet},{dry}));
        if(window.qaTrackInk)requestAnimationFrame(sample);
      }})""")
    points = [(.2+i*.025,.38) for i in range(25)]
    await stroke(phone,points,touch=True)
    await phone.wait("typeof qaRelease==='function'")
    await pc.wait("qaInkFrames.some(n=>n>0)")
    await pc.click('[data-tool=pen]')
    await stroke(pc,[(.22,.22),(.48,.22),(.70,.22)],touch=False)
    await asyncio.sleep(1.6)
    await phone.js('qaRelease()')
    await pc.wait(f'{dry}>0')
    await pc.js('window.qaTrackInk=false')
    values = await pc.js('qaInkFrames')
    visible = values[next(i for i,n in enumerate(values) if n>0):]
    missing = visible.count(0)
    print(f'Mobile release, delayed commit: {len(visible)} projector frames, {missing} blank.',flush=True)
    assert not missing

    await phone.click('[data-action=read]')
    await pc.click('[data-tool=pen]')
    await stroke(pc,[(.23,.67),(.42,.67),(.55,.67),(.78,.67)],touch=False)
    desktop_mark = opacity('#inkCanvas',.50,.67)
    await pc.wait(f'{desktop_mark}>0')
    room_api = json.dumps('/api/rooms/'+room)
    await phone.wait(f"fetch({room_api}).then(r=>r.json()).then(r=>r.state.ink[0]?.length===3)")
    await phone.click('[data-action=mirror]')
    await phone.wait(f'{desktop_mark}>0 && {dry}>0')
    await phone.cdp('Page.reload')
    await phone.wait("document.querySelector('#status').textContent==='已连接播放电脑'")
    await phone.click('[data-action=mirror]')
    await phone.wait(f'{desktop_mark}>0 && {dry}>0')
    await phone.click('[data-tool=eraser]')
    await stroke(phone,[(.5,.63),(.5,.70)],touch=True)
    for browser in (pc,phone):
        await browser.wait(f'{desktop_mark}===0 && {dry}>0')
    await pc.click('[data-action=undo]')
    for browser in (pc,phone):
        await browser.wait(f'{desktop_mark}>0 && {dry}>0')
    print('Desktop ink visible after manuscript view and phone reload; phone erase and desktop undo matched on both devices.',flush=True)
    # Erase both a committed line and a just-released line in one swipe.
    await hold_next_ink(pc)
    await pc.click('[data-tool=pen]')
    await stroke(pc,[(.22,.8),(.44,.8),(.78,.8)],touch=False)
    await pc.wait("typeof qaRelease==='function'")
    provisional = opacity('#previewInk',.50,.8)
    saved = opacity('#inkCanvas',.50,.8)
    await phone.wait(f'{provisional}>0')
    await phone.click('[data-tool=eraser]')
    await stroke(phone,[(.5,.83),(.5,.76),(.5,.61)],touch=True)
    await phone.wait(f'{provisional}===0 && {desktop_mark}===0')
    await pc.js('qaRelease()')
    await pc.wait(f'{desktop_mark}===0 && {saved}===0')
    await phone.click('[data-action=undo]')
    for browser in (pc,phone):
        await browser.wait(f'{desktop_mark}>0 && {saved}>0')
    print('Phone erased a released desktop preview before its commit and restored both strokes with one undo.',flush=True)
    await end(pc,'discard')
    await pc.wait("document.querySelector('#syncEnd')?.textContent.includes('未保存')")


if __name__=='__main__':
    asyncio.run(run('/usr/bin/chromium',exercise))
