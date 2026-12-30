"""End-to-end two-browser checks for weak-link turns, view receipts and network recovery."""

import argparse
import asyncio
from pathlib import Path
import shutil
import time

from player_tools_browser import end, pair, run, start_room

# Use real sockets and the real renderer. Delay the echo, hold a primary's
# page frames until both changes arrive and finally simulate a broken uplink.
PROBE = """(() => {
  const Native = window.WebSocket;
  window.nPrimary = window.extraFrames = window.sentCopies = window.held = 0;
  window.pageSends = [];
  window.echoDelay = 270;
  window.errors = [];
  window.addEventListener('error', e => window.errors.push(e.message));
  window.addEventListener('unhandledrejection', e => window.errors.push(String(e.reason)));
  Object.defineProperty(navigator, 'clipboard', {configurable:true,
    value:{writeText:async text=>{window.written=text;}}});
  window.WebSocket = class extends Native {
    constructor(url, ...other) {
      super(url,...other);
      this.secondary = url.includes('/navigation?');
      if (this.secondary) window.extra = this;
      else {window.primary=this; window.nPrimary++;}
      this.addEventListener('message', event => {
        const frame = JSON.parse(event.data);
        if (this===window.lostReturn) {
          event.stopImmediatePropagation();
          return;
        }
        if (window.testingPong && !this.secondary) {
          if (this !== window.original) {
            if (frame.type==='state') window.candidateReady = true;
            event.stopImmediatePropagation();
            return;
          }
          if (frame.type==='pong') {
            event.stopImmediatePropagation();
            window.resumePong = () => this.onmessage?.(event);
            return;
          }
        }
        if (this.secondary && frame.type==='state') window.extraFrames++;
        if (this.secondary || !window.hold || frame.type!=='state' || !frame.view_receipt) return;
        window.held++;
        event.stopImmediatePropagation();
        (window.delayed ||= []).push(()=>this.onmessage?.(event));
      },true);
    }
    send(raw) {
      const msg = JSON.parse(raw);
      if (msg.type==='set' && 'page' in msg.patch && !this.secondary)
        window.pageSends.push([msg.id,msg.base_rev,msg.patch.page]);
      if (this===window.dead) return;
      if (this.secondary && msg.type==='set') window.sentCopies++;
      if (msg.type==='latency_echo' && window.echoDelay)
        return setTimeout(()=>{if (this.readyState===1) super.send(raw);},window.echoDelay);
      super.send(raw);
    }
  };
})()"""

OPEN = "document.querySelector('#panel[data-view=report]')?.open"
ACTIVE = "window.extra?.readyState===1"
CONNECTED = "document.querySelector('#status')?.textContent==='已连接播放电脑'"
COMMAND = "document.querySelector('[data-field=command]')?.textContent"
VIEW = "document.querySelector('[data-field=view]')?.textContent"
DETAILS = "document.querySelector('[data-field=details]')?.textContent"
PAGE = "document.querySelector('#notesPage').textContent"
LAYOUT = """(() => {
    const d=document.querySelector('#panel'), c=d.querySelector('.networkReport');
    return d.scrollWidth <= d.clientWidth + 1 && c.scrollWidth <= c.clientWidth + 1 &&
      c.getBoundingClientRect().right <= innerWidth && d.getBoundingClientRect().left >= 0;
})()"""


async def scenario(display, phone, deck, shots):
    for b in (display, phone):
        await b.cdp("Page.addScriptToEvaluateOnNewDocument", source=PROBE)
    await phone.cdp(
        "Emulation.setDeviceMetricsOverride", width=320, height=680, deviceScaleFactor=1, mobile=True
    )
    await phone.cdp("Emulation.setTouchEmulationEnabled", enabled=True, maxTouchPoints=5)
    phone.shots = shots
    room = await start_room(display, deck)
    await pair(display, phone, room)
    for b in (display, phone):
        await b.wait(ACTIVE)
    # Touch the actual hit area instead of calling click() on a hidden control.
    rect = await phone.js("""(() => {const r=document.querySelector('#linkLatency').getBoundingClientRect();
                                    return {x:r.x+r.width/2,y:r.y+r.height/2}})()""")
    await phone.cdp("Input.dispatchTouchEvent", type="touchStart", touchPoints=[rect])
    await phone.cdp("Input.dispatchTouchEvent", type="touchEnd", touchPoints=[])
    await phone.wait(OPEN)
    assert await phone.js(LAYOUT)
    assert await phone.js(COMMAND + "==='—' && " + VIEW + "==='—'")
    await phone.click("[data-field=start]")
    await phone.wait("document.querySelector('[data-field=phase]').textContent.includes('已完成 10/10')")
    assert await phone.js(
        "document.querySelectorAll('[data-field=bars] .measured').length+"
        + "document.querySelectorAll('[data-field=bars] .late').length===10"
    )
    assert await display.js(PAGE + "==='第 1 页'")
    await phone.click("#dismiss")
    await phone.wait("!document.querySelector('#panel').open")
    print("Touch entry, narrow layout and 10 probes without advancing slides OK", flush=True)
    await display.js("window.hold=true")
    for i, direction in enumerate(("next", "prev"), 1):
        await phone.click("[data-action=" + direction + "]")
        await display.wait(PAGE + f"==='第 {3 - i} 页' && window.extraFrames==={i} && window.held==={i}")
        await phone.wait("window.sentCopies===" + str(i))
        await phone.click("#options summary")
        await phone.click("#options [data-action=report]")
        await phone.wait(OPEN)
        await phone.wait(DETAILS + f".includes('翻页确认 {i} 次，放映回执 {i} 次')")
        assert await phone.js(COMMAND + ".endsWith(' ms') && " + VIEW + ".endsWith(' ms')")
        assert await phone.js(
            "document.querySelector('[data-field=phase]').textContent.includes('已完成 10/10')"
        )
        assert await phone.js(LAYOUT)
        if i == 2:
            await phone.screenshot("network-320")
            await phone.cdp(
                "Emulation.setDeviceMetricsOverride", width=390, height=844, deviceScaleFactor=1, mobile=True
            )
            assert await phone.js(LAYOUT)
            await phone.screenshot("network-390")
            await phone.click("[data-field=copy]")
            await phone.wait("window.written?.includes('往返样本')")
            text = await phone.js("window.written")
            assert room not in text and "http" not in text
            assert "电脑准备画面（2 次）" in text
            print(text, flush=True)
        await phone.click("#dismiss")
        await phone.wait("!document.querySelector('#panel').open")
    # Timer-only updates can have exactly the same page revision as the
    # second mirrored turn. A late copy must not undo a newer timer update.
    await display.click("[data-action=timing]")
    await display.wait("document.querySelector('#panel[data-view=timing]')?.open")
    await phone.wait("document.querySelector('#timerToggle').textContent==='暂停'")
    await phone.click("#timerToggle")
    await display.wait("document.querySelector('#timerToggle').textContent==='继续'")
    await display.js("window.hold=false; window.delayed.forEach(f=>f())")
    await asyncio.sleep(0.3)
    assert await display.js(PAGE + "==='第 1 页' && window.nPrimary===1")
    assert await display.js("document.querySelector('#timerToggle').textContent==='继续'")
    await display.click("#dismiss")
    # Leave downlink messages intact. Only an actual pong proves the old
    # uplink still works after changing from Wi-Fi to another connection.
    initial = await phone.js("window.nPrimary")
    before = time.monotonic()
    await phone.js("window.dead=window.primary;window.dispatchEvent(new Event('online'))")
    await phone.wait(f"window.nPrimary==={initial + 1} && window.dead.readyState>=2 && " + CONNECTED)
    elapsed = time.monotonic() - before
    assert elapsed < 4.5, elapsed
    print("Recovered from a silent uplink failure in", round(elapsed, 2), "s", flush=True)
    await phone.click("[data-action=next]")
    await display.wait(PAGE + "==='第 2 页'")
    # A second loss during the cooldown must still recover via the deadline.
    await phone.js("window.dead=window.primary;window.dispatchEvent(new Event('online'))")
    await phone.wait(f"window.nPrimary==={initial + 2} && window.dead.readyState>=2 && " + CONNECTED)
    await phone.click("[data-action=prev]")
    await display.wait(PAGE + "==='第 1 页'")
    assert not await phone.js("window.errors.length")
    # Hold the fresh snapshot. The old pong must cancel the provisional
    # connection and a later deadline must never evict the healthy socket.
    await phone.cdp("Page.reload")
    await phone.wait(CONNECTED)
    await phone.wait("window.primary?.readyState===1 && window.nPrimary===1")
    await phone.js(
        "window.testingPong=true;window.original=window.primary;window.dispatchEvent(new Event('online'))"
    )
    await phone.wait("window.candidateReady && window.resumePong")
    await phone.js("window.testingPong=false;window.resumePong()")
    await phone.wait("window.primary.readyState>=2 && window.original.readyState===1")
    await asyncio.sleep(3.6)
    assert await phone.js("window.nPrimary===2 && window.original.readyState===1 && " + CONNECTED)
    await phone.click("[data-action=next]")
    await display.wait(PAGE + "==='第 2 页'")
    print("Cooldown recovery and a late pong keeping the original socket OK", flush=True)
    await handover_turns(display, phone)
    for b in (display, phone):
        errors = await b.js("window.errors")
        assert not errors, errors
    await end(display, "discard")
    await phone.wait("document.querySelector('#panel[data-view=finished]')?.open")
    print("No duplicate or rollback, fresh primary usable, discarded OK", flush=True)


async def handover_turns(display, phone):
    # Start a new tab lifetime without any secondary path. Suppress only
    # the old socket's uplink and turn before the replacement is ready.
    await display.js("window.echoDelay=0")
    await phone.cdp("Page.reload")
    await phone.wait(CONNECTED)
    await phone.wait(PAGE + "==='第 2 页' && window.nPrimary===1 && window.pageSends.length===0")
    await phone.js("window.echoDelay=0;window.dead=window.primary;window.dispatchEvent(new Event('online'))")
    await phone.click("[data-action=prev]")
    await display.wait(PAGE + "==='第 1 页'")
    await phone.wait("window.nPrimary===2 && window.pageSends.length===2 && " + CONNECTED)
    first, retry = await phone.js("window.pageSends")
    assert first == retry and first[1] is not None
    await phone.click("#linkLatency")
    await phone.wait(OPEN)
    await phone.wait(DETAILS + ".includes('翻页确认 1 次，放映回执 1 次')")
    assert await phone.js("parseInt(" + COMMAND + ") >= 1200")
    await phone.click("#dismiss")
    await phone.wait("!document.querySelector('#panel').open")
    # The same action reached the screen but its acknowledgement never reached
    # the phone. A new snapshot with a newer revision must suppress any retry.
    await phone.js("window.lostReturn=window.primary")
    await phone.click("[data-action=next]")
    await display.wait(PAGE + "==='第 2 页'")
    await phone.js("window.lostReturn.close(4000)")
    await phone.wait("window.nPrimary===3 && " + CONNECTED)
    assert await phone.js("window.pageSends.length===3 && " + PAGE + "==='第 2 页'")
    # No reordering of two outstanding commands even when their net effect
    # would be zero. Neither may be issued on the new socket.
    await phone.js("window.dead=window.primary")
    await phone.click("[data-action=prev]")
    await phone.click("[data-action=next]")
    await phone.wait("window.pageSends.length===5")
    await phone.js("window.dead.close(4000)")
    await phone.wait("window.nPrimary===4 && " + CONNECTED)
    assert await phone.js("window.pageSends.length===5 && " + PAGE + "==='第 2 页'")
    assert await display.js(PAGE + "==='第 2 页'")
    print("One lost turn retried once with original ID, committed and multiple turns not retried", flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--chromium", default=shutil.which("chromium"))
    parser.add_argument("--shots", type=Path)
    args = parser.parse_args()
    asyncio.run(run(args.chromium, lambda a, b, c: scenario(a, b, c, args.shots)))
