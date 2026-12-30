"""Send account messages through a loopback SMTP receiver using an isolated database."""
import asyncio
import os
import queue
import socketserver
import threading
import unittest
from email import policy
from email.parser import BytesParser
from html.parser import HTMLParser
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from urllib.parse import parse_qs,urlsplit

from starlette.requests import Request

import catalog
import database
import profiles


class TestReceiver(socketserver.TCPServer):
    allow_reuse_address=True

    def __init__(self):
        super().__init__(("127.0.0.1",0),SMTPConversation)
        self.messages=queue.Queue()
        self.on_connect=None
        self.on_data=None
        self.accept_data=True
        self.thread=threading.Thread(target=self.serve_forever,kwargs={"poll_interval":.05},daemon=True)
        self.thread.start()

    def close(self):
        self.shutdown()
        self.thread.join()
        self.server_close()


class SMTPConversation(socketserver.StreamRequestHandler):
    def reply(self,line):
        self.wfile.write(line+b"\r\n")
        self.wfile.flush()

    def handle(self):
        if self.server.on_connect:
            self.server.on_connect()
        self.reply(b"220 localhost ready")
        while line:=self.rfile.readline(65536):
            verb=line.split(None,1)[0].upper()
            if verb==b"DATA":
                self.reply(b"354 send message")
                lines=[]
                while line:=self.rfile.readline(65536):
                    if line==b".\r\n":
                        break
                    lines.append(line[1:] if line.startswith(b"..") else line)
                if self.server.on_data:
                    self.server.on_data()
                if self.server.accept_data:
                    self.server.messages.put(b"".join(lines))
                    self.reply(b"250 delivered")
                else:
                    self.reply(b"451 temporarily busy")
            elif verb==b"QUIT":
                self.reply(b"221 goodbye")
                return
            else:
                self.reply(b"250 localhost")


class Links(HTMLParser):
    def __init__(self):
        super().__init__()
        self.targets=[]
        self.text=[]

    def handle_starttag(self,tag,attrs):
        if tag=="a":
            self.targets.append(dict(attrs).get("href"))

    def handle_data(self,data):
        self.text.append(data)


class AccountMail(unittest.TestCase):
    def setUp(self):
        self.receiver=TestReceiver()
        self.addCleanup(self.receiver.close)
        root=Path(self.enterContext(TemporaryDirectory()))
        for module in (database,catalog):
            self.enterContext(patch.multiple(module,DATA=root,DECKS=root/"decks",PUBLIC=root/"public"))
        self.enterContext(patch.object(catalog,"BASE","https://slides.example.invalid"))
        self.enterContext(patch.dict(os.environ,{"ADMIN_EMAIL":"","SMTP_HOST":"127.0.0.1",
            "SMTP_PORT":str(self.receiver.server_address[1]),"SMTP_SECURITY":"none","SMTP_USER":"",
            "SMTP_FROM":"mailer@example.invalid"}))
        self.stamp=catalog.now()
        self.enterContext(patch.object(catalog,"now",lambda:self.stamp))
        database.init_db()
        with database.db() as conn:
            conn.execute("INSERT INTO users(email,password,quota,created_at,verified,profile_completed) VALUES('member@example.invalid','x',1000,0,1,1)")
            self.user=conn.execute("SELECT * FROM users").fetchone()
            self.session=database.digest(catalog.secrets.token_urlsafe())
            conn.execute("INSERT INTO web_sessions VALUES(?,?,?)",(self.session,self.user["id"],self.stamp+3600))

    def schedule(self,purpose):
        email=self.user["email"]
        if purpose=="login-code":
            request=Request({"type":"http","headers":[],"client":("127.0.0.1",12345)})
            catalog.request_login_code(request,{"email":email,"scope":"user"})
        elif purpose=="password-change-code":
            profiles._send_password_code((self.session,None))
        else:
            with database.db() as conn:
                conn.execute("UPDATE users SET verified=? WHERE id=?",(int(purpose!="verify"),self.user["id"]))
                catalog.issue_mail(conn,self.user,purpose,recipient="new@example.invalid" if purpose=="change-email" else None)
        with database.db() as conn:
            return conn.execute("SELECT * FROM mail_outbox WHERE purpose=?",(purpose,)).fetchone()

    def test_idle_worker_wakes_after_commit_and_drains_multiple_messages(self):
        async def exercise():
            wakeup=asyncio.Event()
            with patch.object(catalog,"_mail_wakeup",wakeup):
                worker=asyncio.create_task(catalog.mail_loop(wakeup))
                try:
                    await asyncio.sleep(.04)
                    def enqueue():
                        self.schedule("reset")
                        self.schedule("change-email")
                    await catalog.enqueue_mail(enqueue)
                    for _ in range(2):
                        self.assertTrue(await asyncio.to_thread(self.receiver.messages.get, True, 3))
                finally:
                    worker.cancel()
                    with self.assertRaises(asyncio.CancelledError):
                        await worker
        asyncio.run(exercise())

    def test_mail_never_waits_for_container_reverse_dns(self):
        self.assertEqual(catalog.smtp_identity(),"slides.example.invalid")
        for url,expected in (("http://127.0.0.1:8000","[127.0.0.1]"),("http://[2001:db8::1]","[IPv6:2001:db8::1]")):
            with patch.object(catalog,"BASE",url):
                self.assertEqual(catalog.smtp_identity(),expected)
        self.schedule("reset")
        with patch("socket.getfqdn",side_effect=AssertionError("Container DNS lookup")):
            self.assertEqual(catalog.send_one_mail(),0)
        self.assertTrue(self.receiver.messages.get(timeout=2))

    def test_outbox_retries_wait_for_the_deadline(self):
        self.assertEqual(catalog.send_one_mail(),catalog.MAIL_IDLE_SECONDS)
        self.schedule("reset")
        self.receiver.accept_data=False
        self.assertEqual(catalog.send_one_mail(),0)
        self.assertEqual(catalog.send_one_mail(),15)
        self.stamp+=14
        self.assertEqual(catalog.send_one_mail(),1)
        self.stamp+=1
        self.receiver.accept_data=True
        self.assertEqual(catalog.send_one_mail(),0)
        self.assertTrue(self.receiver.messages.get(timeout=2))

    def test_delivered_plaintext_html_and_destinations(self):
        cases=(("verify","/verify-email","24 小时"),("verify","/verify-email","24 小时"),
               ("reset","/reset-password","30 分钟"),("change-email","/verify-email","24 小时"),
               ("login-code",None,"10 分钟"),("password-change-code",None,"10 分钟"))
        verification_tokens=[]
        for purpose,path,lifetime in cases:
            with self.subTest(purpose=purpose):
                row=self.schedule(purpose)
                self.assertIsNotNone(row)
                catalog.send_one_mail()
                msg=BytesParser(policy=policy.default).parsebytes(self.receiver.messages.get(timeout=2))
                self.assertEqual(msg.get_content_type(),"multipart/alternative")
                self.assertEqual([part.get_content_type() for part in msg.iter_parts()],["text/plain","text/html"])
                self.assertEqual(str(msg["To"]),row["recipient"])
                self.assertEqual(str(msg["From"]),"mailer@example.invalid")
                self.assertIn("幕间",str(msg["Subject"]))
                self.assertNotIn(row["token"],str(msg["Subject"]))
                plain=msg.get_body(("plain",)).get_content()
                markup=msg.get_body(("html",)).get_content()
                parser=Links()
                parser.feed(markup)
                self.assertIn(lifetime,plain)
                self.assertIn(lifetime,markup)
                if path:
                    first,backup=parser.targets
                    self.assertEqual(first,backup)
                    link=urlsplit(first)
                    self.assertEqual((link.scheme,link.netloc,link.path,link.query),
                                     ("https","slides.example.invalid",path,""))
                    self.assertEqual(parse_qs(link.fragment),{"token":[row["token"]]})
                    self.assertIn(first,plain)
                    self.assertIn(first,parser.text)
                    if purpose=="verify":
                        verification_tokens.append(row["token"])
                else:
                    title="登录验证码" if purpose=="login-code" else "修改密码验证码"
                    self.assertIn(title,str(msg["Subject"]))
                    self.assertIn(title,plain.splitlines())
                    self.assertIn(title,parser.text)
                    self.assertEqual(str(msg["To"]),self.user["email"])
                    self.assertRegex(row["token"],r"^[0-9]{6}$")
                    self.assertEqual(parser.targets,[])
                    self.assertIn(row["token"],parser.text)
                    self.assertIn(row["token"],plain.splitlines())
                with database.db() as conn:
                    self.assertEqual(conn.execute("SELECT count(*) FROM mail_outbox").fetchone()[0],0)
        self.assertNotEqual(*verification_tokens)

    def test_expired_code_skips_transport(self):
        for purpose,table in (("login-code","login_codes"),("password-change-code","password_change_codes")):
            with self.subTest(purpose=purpose):
                self.schedule(purpose)
                with database.db() as conn:
                    conn.execute(f"UPDATE {table} SET expires=?",(self.stamp,))
                with patch.object(catalog.smtplib,"SMTP",side_effect=AssertionError("Expired code reached SMTP")):
                    catalog.send_one_mail()
        with database.db() as conn:
            self.assertEqual(conn.execute("SELECT count(*) FROM mail_outbox").fetchone()[0],0)
        catalog.housekeeping()
        with database.db() as conn:
            self.assertEqual(conn.execute("SELECT count(*) FROM password_change_codes").fetchone()[0],0)

    def test_replacement_during_handshake_survives(self):
        for purpose in ("reset","password-change-code"):
            with self.subTest(purpose=purpose):
                old=self.schedule(purpose)
                def replace():
                    self.receiver.on_connect=None
                    self.stamp+=61
                    self.schedule(purpose)
                self.receiver.on_connect=replace
                catalog.send_one_mail()
                self.assertTrue(self.receiver.messages.empty())
                with database.db() as conn:
                    current=conn.execute("SELECT * FROM mail_outbox").fetchone()
                self.assertEqual(current["id"],old["id"])
                self.assertNotEqual(current["token"],old["token"])
                self.assertEqual(current["attempts"],0)
                catalog.send_one_mail()
                msg=BytesParser(policy=policy.default).parsebytes(self.receiver.messages.get(timeout=2))
                self.assertIn(current["token"],msg.get_body(("plain",)).get_content())

    def test_password_change_mail_rechecks_account_session_and_challenge(self):
        changes=("UPDATE users SET email='changed@example.invalid'", "UPDATE users SET password='changed'",
                 "UPDATE web_sessions SET expires=0", "UPDATE password_change_codes SET attempts=5",
                 "UPDATE password_change_codes SET proof='damaged'")
        for update in changes:
            with self.subTest(update=update):
                self.stamp+=61
                self.schedule("password-change-code")
                def invalidate():
                    with database.db() as conn:
                        conn.execute(update)
                self.receiver.on_connect=invalidate
                catalog.send_one_mail()
                self.assertTrue(self.receiver.messages.empty())
                with database.db() as conn:
                    self.assertEqual(conn.execute("SELECT count(*) FROM mail_outbox").fetchone()[0],0)
                    conn.execute("UPDATE users SET email=?,password='x'",(self.user["email"],))
                    conn.execute("UPDATE web_sessions SET expires=?",(self.stamp+3600,))

    def test_temporary_delivery_failure_retries_current_mail(self):
        row=self.schedule("reset")
        self.receiver.accept_data=False
        catalog.send_one_mail()
        with database.db() as conn:
            current=conn.execute("SELECT attempts,next_at FROM mail_outbox WHERE id=?",(row["id"],)).fetchone()
            self.assertEqual(current["attempts"],1)
            self.assertGreater(current["next_at"],catalog.now())
            conn.execute("UPDATE mail_outbox SET next_at=0 WHERE id=?",(row["id"],))
        self.receiver.accept_data=True
        catalog.send_one_mail()
        self.assertFalse(self.receiver.messages.empty())
        with database.db() as conn:
            self.assertEqual(conn.execute("SELECT count(*) FROM mail_outbox").fetchone()[0],0)

    def test_smtp_result_does_not_delete_or_delay_a_newer_row(self):
        for accepted in (True,False):
            with self.subTest(accepted=accepted):
                old=self.schedule("reset")
                self.receiver.accept_data=accepted
                self.receiver.on_data=lambda:self.schedule("reset")
                catalog.send_one_mail()
                with database.db() as conn:
                    fresh=conn.execute("SELECT * FROM mail_outbox").fetchone()
                    self.assertEqual(fresh["id"],old["id"])
                    self.assertNotEqual(fresh["token"],old["token"])
                    self.assertEqual(fresh["attempts"],0)
                    self.assertLessEqual(fresh["next_at"],catalog.now())


if __name__=="__main__":
    unittest.main()
