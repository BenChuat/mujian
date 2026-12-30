"""Run against a disposable local test server with two public sample files.

No credentials or production hosts. Uses the installed Playwright Chromium or
CHROMIUM_PATH, a fresh controller session and a separate projector context.
"""
import os

from playwright.sync_api import expect, sync_playwright

BASE="http://127.0.0.1:8082"


def run(browser):
    phone=browser.new_page(viewport={"width":360,"height":800},is_mobile=True,has_touch=True)
    screen=browser.new_page()
    starts=[]
    errors=[]
    for p in (phone,screen):
        p.on("pageerror",lambda e:errors.append(str(e)))
    phone.on("request",lambda r:starts.append(r.post_data_json["id"]) if r.url.endswith("/api/cast/start") else None)
    phone.goto(BASE+"/mobile")
    screen.goto(BASE+"/tv")
    phone.locator('.tabs [data-key="public"]').click()
    cards=phone.locator("#list .file-card")
    expect(cards.nth(1)).to_be_visible()
    for width in (320,360,390):
        phone.set_viewport_size({"width":width,"height":800})
        box=cards.first.locator(".play").bounding_box()
        assert box["width"]==box["height"]>=44,box
        assert phone.evaluate("document.documentElement.scrollWidth<=innerWidth")
    first,second=[cards.nth(i).get_attribute("data-key") for i in range(2)]
    card=lambda key:phone.locator(f'.file-card[data-key="{key}"]')
    def action(root,key):
        phone.locator(f'{root} [data-do="{key}"]').click()
    def join(code):
        screen.fill("#code",code)
        screen.click("#code-form button")
    code=phone.locator(".pair-code strong")
    current=lambda:phone.request.get(BASE+"/api/cast/me").json()["current"]
    action("#list .file-card:first-child","detail")
    expect(phone.locator("#sheet")).to_be_visible()
    assert starts==[] and current() is None
    action("#sheet","play")
    old=code.inner_text()
    assert current()["doc"]==first
    action(".invite","back")
    expect(card(second)).to_be_visible()
    assert current() is None
    action("#list .file-card:nth-child(2)","play")
    new=code.inner_text()
    assert current()["doc"]==second
    join(old)
    expect(screen.locator("#code-form .error")).to_contain_text("失效")
    join(new)
    expect(phone.locator(".peer-state")).to_contain_text("已显示")
    action(".remote-head","back")
    expect(phone.locator(".resume")).to_be_visible()
    phone.reload()
    expect(phone.locator(".resume")).to_be_visible()
    card(second).locator(".play").click()
    expect(phone.locator(".peer-state")).to_contain_text("已显示")
    assert starts==[first,second]
    action(".remote-head","back")
    card(first).locator(".play").click()
    expect(phone.locator(".show-name")).to_have_count(2)
    action("#sheet .stack","dismiss")
    expect(screen.locator(".projector")).to_be_visible()
    assert current()["doc"]==second
    card(first).locator(".play").click()
    expect(phone.locator("#sheet [data-do=save]")).to_have_count(0)
    action("#sheet","discard")
    expect(code).to_be_visible()
    expect(screen.locator("#code")).to_be_visible()
    assert current()["doc"]==first and starts==[first,second,first]
    action(".invite","back")
    expect(card(first)).to_be_visible()
    assert current() is None and not errors,errors
    print("OK preview, cancel, revoke, resume, cancel switch, switch and clear screen")


if __name__=="__main__":
    with sync_playwright() as p:
        browser=p.chromium.launch(executable_path=os.environ.get("CHROMIUM_PATH"))
        try:
            expect.set_options(timeout=18000)
            run(browser)
        finally:
            browser.close()
