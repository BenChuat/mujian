"""Requires the disposable practice_fixture. No production accounts or network."""
import os
from pathlib import Path
from playwright.sync_api import expect, sync_playwright

BASE="http://127.0.0.1:8082"
DECK="a"*32
PUBLIC="1"*32


def action(page,name):
    page.locator(f'#practice [data-pr="{name}"]').click()


def check_slide(page,n,text=None):
    expect(page.locator(".pr-number b")).to_have_text(str(n))
    expect(page.locator(".pr-image img")).to_have_attribute("alt",f"第 {n} 页幻灯片")
    if text:
        expect(page.locator(".pr-text")).to_contain_text(text)
    assert page.locator(".pr-text em").count()==0
    assert "PRIVATE HIDDEN SLIDE" not in page.locator("#practice").inner_text()


def capture(page,name):
    if os.environ.get("PRACTICE_SHOTS"):
        page.screenshot(path=str(Path(os.environ["PRACTICE_SHOTS"])/(name+".png")),animations="disabled")


def contrast(page, selector):
    return page.locator(selector).evaluate("""b=>{
      const css=getComputedStyle(b);
      function light(value) {
        const [r,g,b]=value.match(/[0-9.]+/g).map(n=>Number(n)/255).map(n=>n<=.04045?n/12.92:((n+.055)/1.055)**2.4);
        return .2126*r+.7152*g+.0722*b;
      }
      const fg=light(css.color), bg=light(css.backgroundColor);
      return (Math.max(fg,bg)+.05)/(Math.min(fg,bg)+.05);
    }""")


def check_size(p,w,h):
    p.set_viewport_size(dict(width=w,height=h))
    p.wait_for_function("""()=> {
      const a=document.querySelector('.pr-stage').getBoundingClientRect();
      const b=document.querySelector('.pr-paper').getBoundingClientRect();
      return (innerWidth<=550||(innerHeight>=innerWidth&&innerWidth<=1100)) ? a.bottom<=b.top : a.right<=b.left;
    }""")
    p.evaluate("new Promise(resolve=>requestAnimationFrame(()=>requestAnimationFrame(resolve)))")
    issues=p.evaluate("""()=>{
        const selectors=['.pr-top','.pr-dock','.pr-position','.pr-turn','.pr-note-head','.pr-stage','.pr-paper',
            '.pr-image img','.pr-text','.pr-reading','.pr-clock','.pr-actions','.pr-summary-hint','.pr-results',
            ...[...document.querySelectorAll('#practice [data-pr]')].map(b=>'[data-pr="'+b.dataset.pr+'"]')];
        return selectors.map(s=>[s,document.querySelector('#practice '+s)]).filter(([s,el])=>{
            if(!el||!el.offsetWidth)return false;
            const r=el.getBoundingClientRect();
            return el.scrollWidth>el.clientWidth+2||r.left<-.5||r.right>innerWidth+.5||
                (s!=='.pr-text'&&(r.top<-.5||r.bottom>innerHeight+.5));
        }).map(([s,el])=>[s,el.scrollWidth,el.clientWidth,el.getBoundingClientRect().toJSON()]);
    }""")
    assert not issues,(w,h,issues)
    for selector in ('#practice [data-pr="next"]','#practice [data-pr="timer"]'):
        assert contrast(p,selector)>=4.5,(selector,w,h)


def desktop(browser,errors):
    p=browser.new_page(viewport=dict(width=1440,height=880),locale="zh-CN")
    p.context.add_cookies([dict(url=BASE,name="ppt_session",value="practice-fixture")])
    p.on("pageerror",lambda e:errors.append(str(e)))
    actions=[]
    p.on("request",lambda r:actions.append(r.url) if r.method=="POST" else None)
    p.on("websocket",lambda s:errors.append("unexpected socket: "+s.url))
    p.goto(BASE+"/library")
    expect(p.locator(".file-row")).to_have_count(3)
    p.locator('[data-layout-choice="list"]').click()
    assert p.locator(".file-row").first.evaluate("r=>r.scrollWidth<=r.clientWidth+1")
    capture(p,"library-list")
    p.locator('[data-layout-choice="grid"]').click()
    p.locator(".file-row .practice-button").first.click()
    check_slide(p,1,"大家好")
    capture(p,"practice-desktop")
    assert actions==[]
    expect(p.locator(".pr-total")).to_have_text("00:00")
    check_size(p,1440,880)
    p.hover('[data-pr="next"]')
    p.wait_for_timeout(260)
    assert contrast(p,'[data-pr="next"]')>=4.5
    p.dblclick(".pr-stage")
    expect(p.locator('[data-pr="zoom"]')).to_have_attribute("aria-pressed","true")
    p.keyboard.press("ArrowRight")
    check_slide(p,2,"左边的路口")
    expect(p.locator('[data-pr="zoom"]')).to_have_attribute("aria-pressed","false")
    assert p.locator(".pr-image img").get_attribute("src").endswith("/preview/3")
    assert p.locator(".pr-strip button").count()==6
    action(p,"scroll")
    p.wait_for_function("document.querySelector('.pr-reading').scrollTop>2")
    p.locator(".pr-reading").click()
    expect(p.locator('[data-pr="scroll"]')).to_have_attribute("aria-pressed","false")
    action(p,"speed")
    expect(p.locator('[data-pr="speed"]')).to_have_text("1.5×")
    action(p,"larger")
    expect(p.locator(".pr-text")).to_have_css("font-size","23px")
    action(p,"hide")
    expect(p.locator(".pr-text")).to_be_hidden()
    action(p,"pages")
    assert "左边的路口" not in p.locator(".pr-list").inner_text()
    p.locator('.pr-list [data-page="3"]').click()
    expect(p.locator('[data-pr="reveal"]')).to_be_visible()
    action(p,"reveal")
    check_slide(p,4,"<em>原始文字</em>")
    p.keyboard.press("ArrowLeft")
    check_slide(p,3)
    expect(p.locator(".pr-blank")).to_contain_text("本页没有演讲稿备注")
    p.locator(".pr-strip button").first.click()
    check_slide(p,1,"大家好")
    if p.locator('[data-pr="full"]').is_visible():
        action(p,"full")
        p.wait_for_function("document.fullscreenElement!==null")
        assert p.locator(".pr-stage").evaluate("s=>{let r=s.getBoundingClientRect();return s.contains(document.elementFromPoint(r.x+20,r.y+30))}")
        action(p,"full")
        p.wait_for_function("document.fullscreenElement===null")
    assert not actions
    p.keyboard.press("Escape")
    expect(p.locator("#practice")).to_have_count(0)
    assert not actions
    print("PASS desktop split, hidden pages, toolbar, scrolling, fullscreen and untimed exit")
    p.goto(BASE+"/decks/"+DECK)
    p.locator(".deck-layout [data-page-select]").select_option("2")
    p.locator(".practice-button").click()
    check_slide(p,2,"左边的路口")
    expect(p.locator(".pr-text")).to_have_css("font-size","23px")
    action(p,"smaller")
    action(p,"timer")
    p.wait_for_function("document.querySelector('.pr-total').textContent!=='00:00'")
    action(p,"prev")
    check_slide(p,1,"大家好")
    p.keyboard.press("Space")
    expect(p.locator('[data-pr="timer"]')).to_have_text("继续计时")
    prev=p.locator(".pr-total").inner_text()
    p.wait_for_timeout(1100)
    expect(p.locator(".pr-total")).to_have_text(prev)
    action(p,"timer")
    action(p,"theme")
    for size in ((320,568),(360,720),(390,844),(667,375),(844,390),(768,1024),(1024,768),(1366,768)):
        check_size(p,*size)
    action(p,"finish")
    expect(p.locator(".pr-results div:last-child strong")).to_have_text("2 / 6")
    p.locator('.pr-list [data-page="1"]').click()
    check_slide(p,2,"左边的路口")
    expect(p.locator('[data-pr="timer"]')).to_have_text("继续计时")
    action(p,"finish")
    assert actions==[]
    sent=[]
    def lost_response(route):
        sent.append(route.request.post_data_json)
        response=route.fetch(timeout=45000)
        assert response.ok,response.text()
        if len(sent)==1:
            route.fulfill(status=503,json={"detail":"未收到确认"})
        else:
            route.fulfill(response=response)
    p.route("**/record",lost_response)
    action(p,"save")
    expect(p.locator(".pr-save-error")).to_have_text("未收到确认")
    action(p,"save")
    expect(p.locator("#practice")).to_have_count(0)
    assert len(sent)==2 and sent[0]==sent[1]
    assert set(sent[0]["pages"])=={"0","1"}
    assert set(sent[0])=={"key","opened","page","pages"}
    assert all(s.endswith("/record") for s in actions)
    p.goto(BASE+"/history/"+DECK)
    p.locator(".session").first.click()
    expect(p.locator(".timing-list tr#p3")).to_contain_text("秒")
    p.locator("#p3 .notes-link").click()
    expect(p.locator(".script-text")).to_contain_text("左边的路口")
    print("PASS preview page, pause, accumulated time, 8 sizes, contrast, retry and archive mapping")
    p.close()


def demo(browser,errors):
    p=browser.new_page(viewport=dict(width=1366,height=768),locale="zh-CN")
    p.on("pageerror",lambda e:errors.append(str(e)))
    posts=[]
    p.on("request",lambda r:posts.append(r.url) if r.method=="POST" else None)
    p.on("websocket",lambda s:errors.append("unexpected socket: "+s.url))
    p.goto(BASE+"/guide#practice-guide")
    p.locator('[data-practice="demo"]').click()
    check_slide(p,1,"先请大家听一听")
    capture(p,"practice-guide")
    action(p,"timer")
    action(p,"next")
    check_slide(p,2,"一棵银杏树")
    action(p,"next")
    check_slide(p,3,"山谷里")
    action(p,"next")
    expect(p.locator(".pr-summary-hint")).to_contain_text("示例稿")
    expect(p.locator('[data-pr="save"]')).to_be_hidden()
    action(p,"leave")
    expect(p.locator("#practice")).to_have_count(0)
    p.set_viewport_size(dict(width=360,height=740))
    p.goto(BASE+"/mobile")
    p.locator('[data-do="help"]').click()
    p.locator('[data-do="tryPractice"]').click()
    check_slide(p,1,"先请大家听一听")
    action(p,"finish")
    expect(p.locator("#practice")).to_have_count(0)
    assert not posts
    p.close()
    print("PASS static guide and phone demo share notes, exit without a session")


def interrupted(browser,errors):
    p=browser.new_page(viewport=dict(width=360,height=740),locale="zh-CN",is_mobile=True,has_touch=True)
    p.on("pageerror",lambda e:errors.append(str(e)))
    posts=[]
    p.on("request",lambda r:posts.append(r.url) if r.method=="POST" else None)
    p.goto(BASE+"/mobile")
    button=p.locator("#list .practice-shortcut").first
    # Keep metadata pending until the real fetch signal aborts. Playwright
    # route handlers cannot remain suspended across a cancelled request.
    p.evaluate("""path=>{
        window.testFetch=window.fetch;
        window.cancelledLoads=0;
        window.fetch=(url,opts)=>url===path ? new Promise((resolve,reject)=>{
            opts.signal.addEventListener('abort',()=>{
                window.cancelledLoads++;
                reject(new DOMException('Cancelled','AbortError'));
            },{once:true});
        }) : window.testFetch(url,opts);
    }""","/api/practice/public/"+PUBLIC)
    for native in (False,True):
        button.tap()
        expect(p.locator("#practice-wait")).to_be_visible()
        if native:
            p.evaluate("window.dispatchEvent(new CustomEvent('mujian',{detail:{type:'back'}}))")
        else:
            p.locator("#practice-wait button").tap()
        expect(p.locator("#practice-wait")).to_be_hidden()
        expect(p.locator("#practice")).to_have_count(0)
        expect(p.locator("#toast")).to_be_hidden()
        expect(button).to_be_enabled()
    assert p.evaluate("window.cancelledLoads")==2
    p.evaluate("window.fetch=window.testFetch;void 0")
    page2=BASE+"/gallery/"+PUBLIC+"/pages/2.png"
    p.route(page2,lambda route:route.fulfill(status=503,body="offline"))
    button.tap()
    check_slide(p,1,"大家好")
    action(p,"timer")
    action(p,"next")
    expect(p.locator(".pr-error")).to_be_visible()
    expect(p.locator(".pr-image img")).to_have_count(0)
    expect(p.locator(".pr-text")).to_contain_text("左边的路口")
    expect(p.locator('[data-pr="timer"]')).to_have_text("继续计时")
    p.unroute(page2)
    action(p,"retry")
    check_slide(p,2,"左边的路口")
    action(p,"finish")
    action(p,"leave")
    assert not posts
    p.close()
    print("PASS cancel a stalled load, pause on a missing image, retry without stale pages")


def mobile(browser,errors):
    phone=browser.new_page(viewport=dict(width=390,height=844),locale="zh-CN",is_mobile=True,has_touch=True)
    phone.on("pageerror",lambda e:errors.append(str(e)))
    pc=browser.new_page()
    pc.on("pageerror",lambda e:errors.append(str(e)))
    starts=[]
    phone.on("request",lambda r:starts.append(r.url) if r.method=="POST" else None)
    phone.goto(BASE+"/gallery?q=城市")
    results_url=phone.url
    phone.locator(".work-tile .practice-button").first.tap()
    check_slide(phone,1,"大家好")
    capture(phone,"practice-phone")
    cdp=phone.context.new_cdp_session(phone)
    def swipe(selector,dx,dy):
        r=phone.locator(selector).bounding_box()
        x=r["x"]+r["width"]/2
        y=r["y"]+r["height"]/2
        def touch(kind,points):
            cdp.send("Input.dispatchTouchEvent",dict(type=kind,touchPoints=points))
        touch("touchStart",[dict(x=x,y=y)])
        for i in range(1,6):
            touch("touchMove",[dict(x=x+dx*i/5,y=y+dy*i/5)])
        touch("touchEnd",[])
    origin=phone.locator(".pr-reading").bounding_box()
    rect=phone.locator(".pr-stage").bounding_box()
    x=rect["x"]+rect["width"]*.5
    y=rect["y"]+rect["height"]*.5
    for i,span in enumerate((40,55,80,105)):
        cdp.send("Input.dispatchTouchEvent",dict(type="touchMove" if i else "touchStart",
            touchPoints=[dict(x=x-span,y=y,id=1),dict(x=x+span,y=y,id=2)]))
    cdp.send("Input.dispatchTouchEvent",dict(type="touchEnd",touchPoints=[]))
    expect(phone.locator('[data-pr="zoom"]')).to_have_attribute("aria-pressed","true")
    swipe(".pr-stage",-100,0)
    check_slide(phone,1,"大家好")
    assert phone.locator(".pr-reading").bounding_box()==origin
    assert phone.locator(".pr-image img").evaluate("i=>new DOMMatrix(getComputedStyle(i).transform).e < -30")
    action(phone,"zoom")
    expect(phone.locator('[data-pr="zoom"]')).to_have_attribute("aria-pressed","false")
    swipe(".pr-stage",-100,0)
    check_slide(phone,2,"左边的路口")
    swipe(".pr-reading",0,-105)
    phone.wait_for_function("document.querySelector('.pr-reading').scrollTop>4")
    check_slide(phone,2,"左边的路口")
    swipe(".pr-stage",85,0)
    check_slide(phone,1,"大家好")
    assert phone.locator(".pr-reading").evaluate("s=>s.scrollTop")==0
    old=phone.locator(".pr-stage").bounding_box()["height"]
    swipe(".pr-divider",0,60)
    phone.wait_for_function("h=>document.querySelector('.pr-stage').offsetHeight>h+32",arg=old)
    check_size(phone,844,390)
    capture(phone,"practice-landscape")
    check_size(phone,390,844)
    phone.go_back()
    expect(phone.locator("#practice")).to_have_count(0)
    assert phone.url==results_url
    phone.goto(BASE+"/gallery/"+PUBLIC)
    phone.locator(".practice-button").tap()
    check_slide(phone,1,"大家好")
    action(phone,"timer")
    action(phone,"next")
    check_slide(phone,2,"左边的路口")
    action(phone,"finish")
    expect(phone.locator('[data-pr="save"]')).to_be_hidden()
    action(phone,"again")
    action(phone,"again")
    check_slide(phone,1,"大家好")
    expect(phone.locator('[data-pr="timer"]')).to_have_text("暂停计时")
    action(phone,"finish")
    action(phone,"leave")
    assert not starts
    print("PASS phone pinch, pan, swipe vs scroll, drag, rotation, guest back, restart and discard")
    phone.goto(BASE+"/mobile")
    phone.locator(".tabs [data-key=public]").tap()
    card=phone.locator("#list .file-card")
    expect(card).to_have_count(3)
    card.nth(1).locator(".practice-shortcut").tap()
    check_slide(phone,1)
    expect(phone.locator(".pr-blank")).to_contain_text("只公开了正文")
    action(phone,"finish")
    expect(phone.locator('#practice')).to_have_count(0)
    assert not starts
    pc.goto(BASE+"/tv")
    card.nth(1).locator(".play").tap()
    code=phone.locator(".pair-code strong").inner_text()
    pc.fill("#code",code)
    pc.click("#code-form button")
    expect(phone.locator(".peer-state")).to_contain_text("已显示")
    phone.tap(".thumb-controls [data-do=next]")
    expect(pc.locator(".projector .page-label")).to_have_text("2 / 6")
    phone.tap(".remote-head [data-do=back]")
    expect(phone.locator(".resume")).to_be_visible()
    card.first.locator(".file-main").tap()
    phone.tap("#sheet [data-do=practice]")
    check_slide(phone,1,"大家好")
    action(phone,"timer")
    action(phone,"next")
    action(phone,"next")
    check_slide(phone,3)
    expect(pc.locator(".projector .page-label")).to_have_text("2 / 6")
    action(phone,"finish")
    expect(phone.locator(".pr-results div:last-child strong")).to_have_text("3 / 6")
    capture(phone,"practice-summary")
    action(phone,"leave")
    assert starts==[BASE+"/api/cast/start"],starts
    phone.tap(".resume-show")
    expect(phone.locator(".peer-state")).to_contain_text("已显示")
    expect(pc.locator(".projector .page-label")).to_have_text("2 / 6")
    phone.tap(".remote-head [data-do=back]")
    phone.tap(".resume-end")
    phone.tap("#sheet [data-do=discard]")
    expect(pc.locator("#code")).to_be_visible()
    print("PASS guest private reading does not replace, move or end a connected screen")
    pc.close()
    phone.context.add_cookies([dict(url=BASE,name="ppt_session",value="practice-fixture")])
    phone.reload()
    phone.locator("#temporary .practice-shortcut").tap()
    check_slide(phone,1,"大家好")
    action(phone,"next")
    check_slide(phone,2,"左边的路口")
    action(phone,"finish")
    expect(phone.locator('#practice')).to_have_count(0)
    expect(phone.locator("#temporary .play")).to_be_visible()
    # Substitute only the conversion job. Use the real file chooser, upload
    # options, progress endpoint, completion sheet and temporary reader.
    temp_id=phone.locator("#temporary .file-card").first.get_attribute("data-key")
    uploads=[]
    def converted(route):
        uploads.append(route.request.post_data_buffer)
        route.fulfill(status=200,json={"id":temp_id})
    phone.route("**/api/cast/temp?*",converted)
    with phone.expect_file_chooser() as chosen:
        phone.locator(".local-hero").tap()
    chosen.value.set_files({"name":"练习文稿.pptx","mimeType":"application/octet-stream","buffer":b"fixture"})
    expect(phone.locator('#sheet [data-do="temp"]')).to_contain_text("临时练习或放映")
    assert not uploads
    phone.locator('#sheet [data-do="temp"]').tap()
    expect(phone.locator('#sheet [data-do="practice"]')).to_be_visible()
    assert uploads==[b"fixture"]
    phone.locator('#sheet [data-do="practice"]').tap()
    check_slide(phone,1,"大家好")
    action(phone,"finish")
    expect(phone.locator("#practice")).to_have_count(0)
    assert [url for url in starts if url.endswith("/start")]==[BASE+"/api/cast/start"]
    print("PASS local file chooser, temporary conversion result, practice without starting a show")
    card.first.locator(".practice-shortcut").tap()
    check_slide(phone,1,"大家好")
    action(phone,"timer")
    phone.evaluate("""()=>{
        Object.defineProperty(document,'hidden',{value:true,configurable:true});
        document.dispatchEvent(new Event('visibilitychange'));
        delete document.hidden;
        document.dispatchEvent(new Event('visibilitychange'));
    }""")
    expect(phone.locator('[data-pr="timer"]')).to_have_text("继续计时")
    action(phone,"theme")
    check_size(phone,390,844)
    capture(phone,"practice-night")
    phone.evaluate("window.dispatchEvent(new CustomEvent('mujian',{detail:{type:'step',delta:1}}))")
    check_slide(phone,2,"左边的路口")
    phone.evaluate("window.dispatchEvent(new CustomEvent('mujian',{detail:{type:'back'}}))")
    expect(phone.locator(".pr-summary")).to_be_visible()
    action(phone,"leave")
    expect(phone.locator('#practice')).to_have_count(0)
    print("PASS temporary manuscript, native key events, background pause and return")
    phone.close()


if __name__=="__main__":
    with sync_playwright() as pw:
        b=pw.chromium.launch(executable_path=os.environ.get("CHROMIUM_PATH"),timeout=95000,
                             args=["--no-proxy-server","--disable-background-networking","--disable-gpu"])
        errors=[]
        try:
            expect.set_options(timeout=25000)
            demo(b,errors)
            interrupted(b,errors)
            desktop(b,errors)
            mobile(b,errors)
            assert not errors,errors
        except Exception:
            for i,context in enumerate(b.contexts):
                for p in context.pages:
                    capture(p,"practice-failure-"+str(i))
            print("Page errors",errors)
            raise
        finally:
            b.close()
