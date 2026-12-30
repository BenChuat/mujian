"""Local-only practice fixture for tests/diagnostics/practice_browser.py."""
import json
import os
from pathlib import Path
import shutil
import struct
import zlib

import database
import rooms


def png(n):
    def block(name, data):
        return struct.pack(">I",len(data))+name+data+struct.pack(">I",zlib.crc32(name+data))
    # Keep every RGB channel in byte range for the full-height synthetic gradient.
    pixels=b"".join(b"\0"+bytes([140+100*y//539,203,133+n*10])*960 for y in range(540))
    return (b"\x89PNG\r\n\x1a\n"+block(b"IHDR",struct.pack(">IIBBBBB",960,540,8,2,0,0,0))+
            block(b"IDAT",zlib.compress(pixels))+block(b"IEND",b""))


def populate():
    assert rooms.BASE=="http://127.0.0.1:8082"
    assert not (database.DATA/"platform.db").exists()
    assert not os.environ.get("ADMIN_EMAIL") and os.environ.get("PRACTICE_FIXTURE")=="1"
    database.init_db()
    rooms.init_rooms()
    slides = Path(os.environ["PRACTICE_SLIDES"]) if os.environ.get("PRACTICE_SLIDES") else None
    temp="t_"+"e"*32
    scripts=[
        "大家好。今天想和大家聊聊，从家门口走到地铁站的那段路。\n\n地图上只有八百米，为什么有人愿意走过去，有人却宁可绕路？\n\n先记住这个问题。接下来，我们一起看三个路口。",
        "PRIVATE HIDDEN SLIDE",
        "先看左边的路口。我们记录了早晚高峰的人流，也和每天从这里经过的居民聊了聊。\n\n"+
        "请留意画面里的两个标记。沿着绿道走，转弯时能不能看到下一个路口？过街时，有没有足够的等待空间？\n\n"*12,
        "", "第四页的讲稿。<em>原始文字</em>","\n先讲试点范围，再讲我们的观察方法。","最后，欢迎大家提问。"]
    with database.db() as con:
        con.execute("""INSERT INTO users(id,username,username_key,email,password,verified,profile_completed,quota,created_at)
                     VALUES(1,'练习测试','练习测试','qa@example.invalid','unused',1,1,1000000000,unixepoch())""")
        con.execute("INSERT INTO web_sessions VALUES(?,1,unixepoch()+7200)",(database.digest("practice-fixture"),))
        con.execute("""INSERT INTO cast_uploads VALUES(?,1,'临时汇报稿','pptx',1000,'ready','',
                     unixepoch(),unixepoch(),unixepoch()+7200)""",(temp,))
        for k in range(3):
            doc="abc"[k]*32
            public="123"[k]*32
            title=("城市里的慢行网络","户外观察手记 · 仅正文","城市与社区的十年变化，从公共空间到慢行交通")[k]
            con.execute("""INSERT INTO decks(id,owner_id,title,ext,size,status,created_at,updated_at)
                     VALUES(?,1,?,'pptx',3500021,'ready',unixepoch()-?,unixepoch())""",(doc,title,k))
            con.execute("""INSERT INTO publications(id,deck_id,title,state,pages,created_at)
                     VALUES(?,?,?,'approved',6,unixepoch()-?)""",(public,doc,title,k))
            folder=database.DECKS/doc/"render"
            shared=database.PUBLIC/public
            (folder/"thumbs").mkdir(parents=True)
            shared.mkdir()
            manifest=[]
            pos=0
            for n,notes in enumerate(scripts,1):
                notes = "" if k==1 else notes
                image=str(n)+".png"
                if slides:
                    shutil.copyfile(slides/image,folder/image)
                else:
                    (folder/image).write_bytes(png(n))
                slide=dict(image=image,notes=notes,hidden=n==2,width=1280,height=720)
                if slides:
                    slide["thumb"]="thumbs/"+str(n)+".webp"
                    shutil.copyfile(slides/(str(n)+".webp"),folder/slide["thumb"])
                manifest.append(slide)
                if n!=2:
                    pos+=1
                    shutil.copyfile(folder/image,shared/(str(pos)+".png"))
                    if slides:
                        shutil.copyfile(folder/slide["thumb"],shared/database.public_thumbnail(pos))
                    if notes:
                        con.execute("INSERT INTO publication_notes VALUES(?,?,?)",(public,pos,notes))
            (folder/"manifest.json").write_text(json.dumps({"slides":manifest}))
        shutil.copytree(database.DECKS/("a"*32)/"render",database.DATA/".cast"/temp/"render")


if __name__=="__main__":
    populate()
