"""Check native workspace cover transitions in Chromium, including Back and reduced motion."""
import asyncio
import os
from pathlib import Path
import secrets
import shutil
import socket
import tempfile
import time

from library_browser import change_state
from upload_browser import local_browser


async def check(temp):
    with socket.socket() as sock:
        sock.bind(('127.0.0.1', 0))
        site = f'http://127.0.0.1:{sock.getsockname()[1]}'
    os.environ.update(DATA_DIR=str(temp/'data'), BASE_URL=site, ADMIN_EMAIL='', SMTP_HOST='')
    from app import app
    import database
    database.init_db()
    token = secrets.token_urlsafe(32)
    with database.db() as conn:
        owner = conn.execute("""INSERT INTO users(email,password,verified,profile_completed,quota,created_at)
                                VALUES('motion@example.invalid','unused',1,1,1000000,0)""").lastrowid
        conn.execute('INSERT INTO web_sessions VALUES(?,?,?)', (database.digest(token), owner, int(time.time())+600))
        conn.execute("""INSERT INTO decks(id,owner_id,title,ext,size,status,created_at,updated_at)
                        VALUES('motion',?,'封面切换测试','pdf',120,'processing',0,0)""", (owner,))
    change_state('motion', 'ready')
    async with local_browser(app, site, temp, shutil.which('chromium')) as browser:
        await browser.cdp('Page.addScriptToEvaluateOnNewDocument', source="""
          window.addEventListener('pagereveal', e => {
            window.testSharedCover = null;
            if (e.viewTransition) e.viewTransition.ready
              .then(() => window.testSharedCover = !!document.querySelector('[style*="studio-cover"]'))
              .catch(() => window.testSharedCover = false);
          });
        """)
        await browser.session(token)
        await browser.go('/library')
        await browser.wait("document.querySelector('.cover img')?.naturalWidth>0")
        for reduce_motion in (False, True):
            await browser.cdp('Emulation.setEmulatedMedia', features=[
                {'name':'prefers-reduced-motion', 'value':'reduce' if reduce_motion else 'no-preference'}])
            await browser.click('.file-title a')
            await browser.at('/decks/motion')
            if not reduce_motion:
                await browser.wait('window.testSharedCover === true')
            await browser.wait("!document.querySelector('[style*=\"studio-cover\"]')")
            if reduce_motion:
                assert not await browser.js('Boolean(window.testSharedCover)')
            await browser.js('history.back()')
            await browser.at('/library')
            if not reduce_motion:
                await browser.wait('window.testSharedCover === true')
            await browser.wait("!document.querySelector('[style*=\"studio-cover\"]')")
        print('Cover expands on entry and returns on Back. Reduced motion preserves immediate navigation.', flush=True)


if __name__ == '__main__':
    with tempfile.TemporaryDirectory() as folder:
        asyncio.run(check(Path(folder)))
