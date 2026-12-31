"""Use a private practice_fixture, real queue + converter and paired_pages.fixture."""
import os
from pathlib import Path
from playwright.sync_api import expect, sync_playwright

BASE="http://127.0.0.1:8082"
fixture=Path(os.environ["PAIR_FIXTURE"])
shots=Path(os.environ.get("PRACTICE_SHOTS","/tmp"))


def snap(p,name):
    p.screenshot(path=str(shots/(name+".png")),animations="disabled")


def remote_check(browser, display, room, errors):
    # No account cookie on the phone. Simulate a drop of the primary transport
    # after page two, then check that reconnection never discloses history.
    ctx=browser.new_context(viewport={"width":375,"height":812},locale="zh-CN",has_touch=True,is_mobile=True)
    phone=ctx.new_page()
    phone.on("pageerror",lambda e:errors.append(str(e)))
    phone.add_init_script("""window.connections=[];
        window.WebSocket=class extends WebSocket {
          constructor(...args){super(...args);window.connections.push(this)}
        }""")
    requests=[]
    phone.on("request",lambda r:requests.append(r.url))
    try:
        expect(display.locator("#status")).to_have_text("已联网")
        if not display.locator("#panel").evaluate("d=>d.open"):
            display.mouse.move(10,10)
            display.locator(".quickPair").click()
        display.wait_for_function("document.querySelector('#inviteAddress input')?.value")
        url=display.locator("#inviteAddress input").input_value()
        phone.goto(url)
        display.wait_for_function("document.querySelector('#dialogBody .code')?.textContent.length===6")
        phone.fill("#pairInput",display.locator("#dialogBody .code").text_content())
        phone.click("#pairForm button")
        phone.wait_for_url("**/remote/"+room)
        expect(phone.locator("#speakerPace")).to_contain_text("本页")
        expect(phone.locator("#notes")).to_contain_text("Notes for slide 1")
        assert not any('/api/rooms/'+room+'/pace' in u for u in requests)
        assert not any('/api/practice/library' in u for u in requests)
        if phone.locator("#timerToggle").inner_text()!="暂停":
            phone.click("#timerToggle")
        phone.click('[data-action="next"]')
        expect(phone.locator("#notes")).to_contain_text("Notes for slide 3")
        expect(phone.locator("#speakerPace")).to_have_attribute("data-pace","over")
        snap(phone,"pace-remote")
        phone.evaluate("window.connections.forEach(s=>s.close())")
        phone.wait_for_function("window.connections.some(s=>s.readyState===WebSocket.OPEN)")
        expect(phone.locator("#status")).to_have_text("已连接播放电脑")
        phone.click('[data-action="next"]')
        expect(phone.locator("#notes")).to_contain_text("Notes for slide 4")
        expect(phone.locator("#speakerPace")).to_contain_text("本页")
        assert not any('/api/practice/library' in u for u in requests)
        expect(display.locator("#speakerPace")).to_be_hidden()
        print("PASS paired controller received targets on bootstrap, hidden-slide navigation and reconnect")
    except Exception:
        snap(phone,"pace-remote-error")
        print("remote:",phone.locator("body").inner_text()[:380])
        raise
    finally:
        ctx.close()


def exercise(browser):
    ctx=browser.new_context(viewport={"width":1280,"height":820},locale="zh-CN")
    ctx.add_cookies([dict(url=BASE,name="ppt_session",value="practice-fixture")])
    p=ctx.new_page()
    errors=[]
    p.on("pageerror",lambda e:errors.append(str(e)))
    p.on("dialog",lambda d:d.accept())
    p.set_default_timeout(25000)
    try:
        p.goto(BASE+"/library")
        p.locator('[data-open=upload]').first.click()
        p.locator('#upload-form input[name=file]').set_input_files([fixture/"all.pdf",fixture/"talk.pptx"])
        expect(p.locator('#upload-form [data-pair]')).to_have_attribute("aria-pressed","true")
        snap(p,"pace-upload")
        p.locator("#upload-form .primary").click()
        p.wait_for_url("**/decks/*")
        expect(p.locator('[data-pace-deck]')).to_be_visible(timeout=60000)
        expect(p.locator('.page-head')).to_contain_text("双文件")
        deck=p.url.split("/")[-1]
        print("PASS dual-source browser upload, queue + renderer and detail",deck)
        p.locator('[data-pace-deck]').click()
        p.locator(".pace-presets button").first.click()
        p.locator(".pace-editor summary").click()
        expect(p.locator(".pace-page-fields input")).to_have_count(3)
        p.locator(".pace-page-fields input").first.fill("1")
        snap(p,"pace-editor")
        p.locator(".pace-editor [type=submit]").click()
        expect(p.locator("[data-pace-deck]")).to_have_text("节奏 · 03:21")
        p.locator(".practice-button").click()
        expect(p.locator(".pr-pace")).to_contain_text("本页余 00:01")
        p.locator("[data-pr=timer]").click()
        expect(p.locator(".pr-pace")).to_have_attribute("data-pace","over")
        snap(p,"pace-desktop")
        p.locator("[data-pr=next]").click()
        expect(p.locator(".pr-text")).to_contain_text("Notes for slide 3")
        p.locator("[data-pr=theme]").click()
        p.set_viewport_size(dict(width=375,height=812))
        expect(p.locator(".pr-pace")).to_contain_text("本页余")
        snap(p,"pace-phone")
        p.locator(".pr-pace").click()
        expect(p.locator(".pace-editor")).to_be_visible()
        snap(p,"pace-phone-editor")
        p.keyboard.press("Escape")
        expect(p.locator("[data-pr=timer]")).to_have_text("继续计时")
        p.locator("[data-pr=timer]").click()
        p.locator("[data-pr=finish]").click()
        expect(p.locator(".pace-compare")).to_contain_text("节奏计划")
        p.locator("[data-pr=again]").click()
        p.locator("[data-pr=again]").click()
        p.wait_for_timeout(1300)
        p.locator("[data-pr=finish]").click()
        expect(p.locator(".pace-compare")).to_contain_text("上一轮练习")
        expect(p.locator(".pace-diff")).to_have_count(3)
        snap(p,"pace-compare")
        print("PASS compact, night, pause, hidden slides, deadline and previous run in memory")
        with p.expect_response("**/record") as saved:
            p.locator("[data-pr=save]").click()
        result=saved.value.json()
        expect(p.locator("#practice")).to_have_count(0)
        p.goto(BASE+result["archive"])
        expect(p.locator(".pace-choose button")).to_be_visible()
        p.locator(".pace-choose button").click()
        expect(p.locator(".pace-confirm")).to_be_visible()
        p.keyboard.press("Escape")
        expect(p.locator(".pace-choose button")).to_have_attribute("aria-pressed","false")
        p.locator(".pace-choose button").click()
        p.locator(".pace-confirm [type=submit]").click()
        expect(p.locator(".pace-choose")).to_contain_text("本场为对比基准")
        p.locator("#p3 .notes-link").click()
        expect(p.locator(".script-text")).to_contain_text("Notes for slide 3")
        p.goto(BASE+"/decks/"+deck)
        p.locator(".practice-button").click()
        p.locator("[data-pr=timer]").click()
        p.wait_for_timeout(850)
        p.locator("[data-pr=next]").click()
        p.wait_for_timeout(850)
        p.locator("[data-pr=finish]").click()
        expect(p.locator(".pace-compare")).to_contain_text("基准")
        with p.expect_response("**/record") as saved:
            p.locator("[data-pr=save]").click()
        result=saved.value.json()
        expect(p.locator("#practice")).to_have_count(0)
        p.goto(BASE+result["archive"])
        expect(p.locator(".pace-choose select")).to_contain_text("基准")
        expect(p.locator("#p1 .pace-diff")).to_be_visible()
        snap(p,"pace-archive-mobile")
        p.set_viewport_size(dict(width=1280,height=820))
        snap(p,"pace-archive")
        print("PASS saved baseline, second run, private archive and note deep link")
        p.goto(BASE+"/decks/"+deck)
        p.locator("[data-room]").first.click()
        p.wait_for_url("**/show/*")
        room=p.url.split("/")[-1]
        expect(p.locator("#app")).to_be_visible()
        expect(p.locator("#speakerPace")).to_be_hidden()
        presenter=ctx.new_page()
        presenter.on("pageerror",lambda e:errors.append(str(e)))
        presenter.goto(BASE+"/present/"+room)
        expect(presenter.locator("#speakerPace")).to_contain_text("本页")
        snap(presenter,"pace-presenter")
        expect(p.locator("#speakerPace")).to_be_hidden()
        remote_check(browser,p,room,errors)
        assert not errors,errors
        print("PASS presenter cue, audience separation and no JavaScript errors")
    except Exception:
        print(p.url,errors,p.locator("body").inner_text()[:800])
        for i,page in enumerate(ctx.pages):
            snap(page,"pace-error-"+str(i))
        raise
    finally:
        ctx.close()


if __name__=="__main__":
    with sync_playwright() as playwright:
        b=playwright.chromium.launch(executable_path=os.environ.get("CHROMIUM_PATH"),timeout=95000,
            args=["--disable-background-networking","--disable-gpu","--no-proxy-server"])
        try:
            expect.set_options(timeout=20000)
            exercise(b)
        finally:
            b.close()
