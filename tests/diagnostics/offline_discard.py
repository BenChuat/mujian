"""Check offline discard and a lost server receipt against real IndexedDB, WebSocket and SQLite."""
import argparse
import asyncio
import json
import shutil

from player_tools_browser import end, run, start_room, stroke


async def offline_discard(display, _phone, deck):
    from database import db
    await display.cdp("Page.addScriptToEvaluateOnNewDocument",source="""
        const NativeWebSocket = window.WebSocket;
        window.WebSocket = class extends NativeWebSocket {
          constructor(...args) {
            if (window.blockTestSocket) throw new Error('test network disconnected');
            super(...args);
            this.addEventListener('message', event => {
              const msg = JSON.parse(event.data);
              if (window.dropTestReceipt && (msg.state?.discarded || msg.type === 'ack')) {
                event.stopImmediatePropagation();
                this.close();
              }
            });
          }
        };
    """)
    for keep in (False,True):
        room = await start_room(display,deck)
        await display.wait("document.querySelector('#status').textContent==='已联网'")
        if await display.js("document.querySelector('#panel').open"):
            await display.click('#dismiss')
        await display.click('[data-action=offline]')
        if keep:
            await display.click('#dialogBody input[type=checkbox]')
        await display.click('#dialogBody .primary')
        await display.wait("document.querySelector('#dialogBody').textContent.includes('已校验完整')")
        await display.click('#dismiss')
        await display.click('[data-tool=pen]')
        await stroke(display,[(.2,.3),(.5,.3),(.7,.3)],touch=False)
        path = json.dumps('/api/rooms/'+room)
        await display.wait(f"fetch({path}).then(r=>r.json()).then(r=>r.state.ink['0']?.length && r.state.timing)")
        await display.js("import('/static/player-storage.js').then(m=>{window.readFixtureRoom=m.readRoom})")
        local = 'window.readFixtureRoom('+json.dumps(room)+')'
        await display.js("window.blockTestSocket=true")
        options = dict(latency=0,downloadThroughput=-1,uploadThroughput=-1)
        await display.cdp('Network.emulateNetworkConditions',offline=True,**options)
        await display.js("window.dispatchEvent(new Event('offline'))")
        await display.wait("document.querySelector('#status').textContent.includes('离线')")
        await end(display,'discard')
        await display.wait("document.querySelector('#syncEnd')?.textContent.includes('联网')")
        await display.wait(local+".then(r=>r?.dirty && r.state.discarded && r.config.state.discarded)")
        record = await display.js(local)
        for state in (record['state'],record['config']['state']):
            assert state['ink']=={} and not state.get('timing') and not state.get('erasures')
        with db() as conn:
            assert conn.execute("SELECT 1 FROM rooms WHERE id=? AND ended IS NULL",(room,)).fetchone()
        # Also drop the final state/ACK after commit for the retained-package run.
        await display.js('window.dropTestReceipt='+json.dumps(keep)+';window.blockTestSocket=false')
        await display.cdp('Network.emulateNetworkConditions',offline=False,**options)
        await display.js("window.dispatchEvent(new Event('online'))")
        await display.wait("document.querySelector('#syncEnd')?.textContent==='本场记录未保存。'")
        await display.wait(local+(".then(r=>r?.ready && !r.dirty && r.state.discarded)" if keep else ".then(r=>!r)"))
        assert not await display.js("!!document.querySelector('#dialogBody a[href^=\"/archive/\"]')")
        with db() as conn:
            assert not conn.execute("SELECT 1 FROM rooms WHERE id=?",(room,)).fetchone()
        assert not await display.js(f"fetch('/history/{deck}').then(r=>r.text()).then(t=>t.includes('{room}'))")
        print("Offline discard removed ink and timing from IndexedDB and removed the server history;",
              "receipt dropped, clean offline package retained." if keep else "local package cleared.",flush=True)


if __name__ == '__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--chromium',default=shutil.which('chromium'))
    args=parser.parse_args()
    if not args.chromium: parser.error('Specify --chromium')
    asyncio.run(run(args.chromium,offline_discard))
