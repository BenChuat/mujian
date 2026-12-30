"""Immutable, per-application slides. No external downloads or shared NAS mounts."""
import hashlib
import json
import os
import secrets
import shutil
import struct
import threading
import zlib

import anyio
from fastapi import HTTPException
from starlette.concurrency import run_in_threadpool
import catalog
import database
from database import UPLOAD_MAX, SITE_QUOTA, db, read_render
from renderer.usage import active_uploads, storage_totals
from renderer.wakeup import notify
from .store import (cache_root, TTL, HEX, application, check, digest, encode, ident, label, now,
                    number, usage)

def temporary_writes(c):
    # Only for reconstructible application caches. Each connection is dedicated to
    # this transaction. Never use it for personal storage, revocation or consent.
    if c.execute("PRAGMA journal_mode").fetchone()[0]=="wal":
        c.execute("PRAGMA synchronous=NORMAL")


# A bounded set of locks serializes finalization and duplicate streams in the single web worker.
_locks = [threading.Lock() for _ in range(64)]


def doc_lock(key):
    return _locks[int(digest(key)[:4],16) % len(_locks)]


def definition(body):
    pages = body.get("slides",[])
    source = body.get("source")
    check(isinstance(pages,list) and len(pages)<=600 and (pages or source), "需要逐页图片或原文件")
    data = dict(external_id=ident(body.get("external_id")), version=ident(body.get("version")),
                owner=ident(body.get("owner")), title=label(body.get("title")), slides=[])
    def asset(item, limit):
        check(isinstance(item,dict) and isinstance(item.get("sha256"),str) and HEX.fullmatch(item["sha256"]),
              "每个文件需要 SHA-256 和字节数")
        return dict(sha256=item["sha256"],size=number(item.get("size"),1,limit))
    if source is not None:
        result=asset(source,UPLOAD_MAX)
        check(source.get("format") in ("pptx","ppt","pdf"), "原件支持 PPTX、PPT 和 PDF")
        data["source"]=dict(result,format=source["format"])
    for slide in pages:
        item=asset(slide,16_000_000)
        notes=slide.get("notes","")
        title=slide.get("title","")
        hidden=slide.get("hidden",False)
        check(isinstance(notes,str) and len(notes)<=60000 and isinstance(title,str) and len(title)<=512
              and isinstance(hidden,bool),"页面讲稿、标题或可见性无效")
        data["slides"].append(dict(item,title=title,notes=notes,hidden=hidden))
    check(not pages or any(not s["hidden"] for s in data["slides"]),"不能隐藏所有页面")
    return data


def document(c, app_id, key):
    row=c.execute("SELECT * FROM integration_documents WHERE id=? AND app_id=?",(key,app_id)).fetchone()
    check(row and not row["revoked"] and row["expires"]>now(),"文稿不存在或已失效",404)
    return row


def filename(data,index):
    return "render/slides/"+str(index)+".png" if index else "original."+data["source"]["format"]


def meta(key):
    return json.loads((cache_root()/key/"input.json").read_bytes())


def missing(key,data):
    root=cache_root()/key
    return [i for i in range(0 if data.get("source") else 1,len(data["slides"])+1)
            if not (root/filename(data,i)).is_file()]


def describe(row):
    if row["status"]=="uploading":
        pending=missing(row["id"],meta(row["id"]))
    elif row["kind"]=="pages" and row["ext"]!="zip" and not (
            cache_root()/row["id"]/("original."+row["ext"])).is_file():
        pending=[0]
    else:
        pending=[]
    return {"id":row["id"],"status":row["status"],"missing":pending,
            "bytes":row["size"],"error":row["error"],"expires":row["expires"]}


def fetch(app_id,key):
    with db() as c:
        return describe(document(c,app_id,key))


def geometry(directory,manifest):
    # Changes to notes alone can retain the ink overlay, reordering pages cannot.
    return digest(encode([(s["width"],s["height"],s.get("hidden",False),s.get("sha256") or
        hashlib.sha256((directory/s["image"]).read_bytes()).hexdigest()) for s in manifest["slides"]]))


def png_size(path):
    """Check the declared file, bounded dimensions and PNG chunk framing before serving it."""
    with path.open("rb") as f:
        check(f.read(8)==b"\x89PNG\r\n\x1a\n","需要 PNG 页面")
        dimensions=None
        pixels=False
        for _ in range(4096):
            head=f.read(8)
            check(len(head)==8,"PNG 文件不完整")
            length,kind=struct.unpack(">I4s",head)
            check(length<=16_000_000,"PNG 数据超限")
            chunk=f.read(length)
            check(len(chunk)==length and f.read(4)==struct.pack(">I",zlib.crc32(chunk,zlib.crc32(kind))),
                  "PNG 文件校验失败")
            if not dimensions:
                check(kind==b"IHDR" and length==13,"PNG 缺少尺寸")
                w,h=struct.unpack(">II",chunk[:8])
                check(0<w<=4096 and 0<h<=4096 and w*h<=8_500_000,"单页像素超限")
                dimensions=(w,h)
            elif kind==b"IDAT":
                pixels=True
            elif kind==b"IEND":
                check(length==0 and pixels and not f.read(1),"PNG 结束标记无效")
                return dimensions
    raise HTTPException(422,"PNG 文件分块过多")


def write_render(root,data):
    slides=[]
    sizes={}
    for i,slide in enumerate(data["slides"],1):
        name=f"slides/{i}.png"
        w,h=png_size(root/"render"/name)
        slides.append({"image":name,"width":w,"height":h,**slide})
        sizes[name]=slide["size"]
    manifest=dict(version=1,dynamic=None,poster_only=True,slides=slides,files=list(sizes),file_sizes=sizes,
                  width=slides[0]["width"],height=slides[0]["height"],total_bytes=sum(sizes.values()))
    target=root/"render"/"manifest.json"
    tmp=target.with_suffix(".part")
    tmp.write_text(encode(manifest),encoding="utf8")
    tmp.replace(target)


def update(c,key,data):
    root=cache_root()/key
    needs=missing(key,data)
    amount=sum(p["size"] for i,p in enumerate(data["slides"],1) if i not in needs)
    if data.get("source") and 0 not in needs:
        amount+=data["source"]["size"]
    status="uploading"
    if data["slides"] and not any(i > 0 for i in needs):
        if not (root/"render"/"manifest.json").is_file():
            write_render(root,data)
        status="ready"
    elif not data["slides"] and not needs:
        status="queued"
    c.execute("UPDATE integration_documents SET size=?,status=?,updated_at=? WHERE id=?",(amount,status,now(),key))
    return status


def prepare(app_id,body):
    data=definition(body)
    serialized=encode(data)
    identity=digest(serialized)
    args=(app_id,data["external_id"],data["version"])
    with doc_lock(encode(args)):
        with db() as c:
            exists=c.execute("SELECT * FROM integration_documents WHERE app_id=? AND external_id=? AND version=?",args).fetchone()
            if exists:
                check(not exists["revoked"],"原版本已撤销，请使用新版本",410)
                check(exists["identity"]==identity,"版本已经存在，内容改变时请使用新版本号",409)
                if exists["expires"]<now()+TTL-300:
                    temporary_writes(c)
                    c.execute("UPDATE integration_documents SET expires=? WHERE id=?",(now()+TTL,exists["id"]))
                return describe(document(c,app_id,exists["id"]))
        source=data.get("source",{})
        total=sum(p["size"] for p in data["slides"])+source.get("size",0)
        check(total<=1_500_000_000,"单份文稿超限",413)
        reserve=total+len(serialized.encode())*2+4096
        key=secrets.token_urlsafe(18)
        root=cache_root()/key
        # Stage once per immutable version. Do not scan the disk for individual pages.
        with catalog.storage_budget():
            with db() as c:
                app=application(c,app_id)
                stats=usage(c,app_id)
                check(stats["allocated"]+reserve<=app["quota"],"应用临时空间不足",413)
                if not data["slides"]:
                    queued=c.execute("""SELECT count(*) FROM integration_documents WHERE app_id=? AND kind='file'
                         AND status IN ('queued','processing','uploading') AND revoked=0""",(app_id,)).fetchone()[0]
                    check(queued<app["max_jobs"],"转换任务已满或该应用未启用转码",429)
                used,pending=storage_totals(database.DATA,active_uploads(c,now()))
                check(used+pending+reserve<=SITE_QUOTA and reserve+pending<=shutil.disk_usage(database.DATA).free,
                      "站点可用空间不足",507)
                reuse=c.execute("""SELECT id FROM integration_documents WHERE app_id=? AND external_id=?
                    AND status='ready' AND revoked=0 AND kind='pages' ORDER BY created_at DESC LIMIT 1""",args[:2]).fetchone()
            try:
                (root/"render"/"slides").mkdir(mode=0o700,parents=True)
                (root/"input.json").write_text(serialized,encoding="utf8")
                if reuse and data["slides"]:
                    old=meta(reuse[0])
                    assets={p["sha256"]:i for i,p in enumerate(old["slides"],1)}
                    for index,p in enumerate(data["slides"],1):
                        previous=assets.get(p["sha256"])
                        if previous and p["size"]==old["slides"][previous-1]["size"]:
                            os.link(cache_root()/reuse[0]/filename(old,previous),root/filename(data,index))
                with db() as c:
                    temporary_writes(c)
                    application(c,app_id)
                    c.execute("""INSERT INTO integration_documents(id,app_id,external_id,version,owner,title,identity,
                        kind,ext,size,reserved,status,created_at,updated_at,expires)
                        VALUES(?,?,?,?,?,?,?,?,?,0,?,'uploading',?,?,?)""",
                        (key,*args,data["owner"],data["title"],identity,"pages" if data["slides"] else "file",
                         source.get("format","zip"),reserve,now(),now(),now()+TTL))
                    update(c,key,data)
                    return describe(document(c,app_id,key))
            except BaseException:
                shutil.rmtree(root,ignore_errors=True)
                raise


def upload_plan(app_id,key,indices):
    with db() as c:
        row=document(c,app_id,key)
        check(row["status"] in {"uploading","ready"},"不可写入已提交的原件",409)
    data=meta(key)
    parts=[]
    check(0<len(indices)<=150 and len(indices)==len(set(indices)), "页面编号重复或超限")
    for i in indices:
        check(0<=i<=len(data["slides"]) and (i>0 or data.get("source")),"页面编号超出范围")
        asset=data["slides"][i-1] if i else data["source"]
        check(not (cache_root()/key/filename(data,i)).exists(),"文件已经上传，请重新获取待上传列表",409)
        parts.append((i,asset))
    check(sum(item["size"] for _,item in parts)<=UPLOAD_MAX,"请拆分上传批次",413)
    return data,parts


def commit_batch(app_id,key,data,parts,tmp):
    root=cache_root()/key
    with db() as c:
        temporary_writes(c)
        row=document(c,app_id,key)
        check(row["status"] in ("uploading","ready"),"文稿已提交",409)
        for i,_ in parts:
            source=tmp/str(i)
            if i:
                png_size(source)
            else:
                with source.open("rb") as f:
                    check(f.read(8).startswith({"pdf":b"%PDF-","pptx":b"PK\x03\x04","ppt":b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"}[data["source"]["format"]]),
                          "文稿格式与文件内容不匹配")
        for i,_ in parts:
            target=root/filename(data,i)
            if not target.exists():
                (tmp/str(i)).replace(target)
        state=update(c,key,data)
        result=describe(document(c,app_id,key))
    if state=="queued":
        notify(database.DATA/".queue-wake")
    return result


async def upload(request,app_id,key,indices):
    ident(key)
    lock=doc_lock(key)
    check(lock.acquire(False),"该文稿正在写入，稍后重试",409)
    tmp=cache_root()/key/(".batch-"+secrets.token_hex(8))
    stream=None
    try:
        data,parts=await run_in_threadpool(upload_plan,app_id,key,indices)
        await run_in_threadpool(tmp.mkdir)
        idx=0
        async for block in request.stream():
            pos=0
            while pos<len(block):
                check(idx<len(parts),"实际上传超过预报大小",413)
                i,info=parts[idx]
                if not stream:
                    stream=await anyio.open_file(tmp/str(i),"xb")
                    remaining=info["size"]
                    sha=hashlib.sha256()
                chunk=block[pos:pos+remaining]
                await stream.write(chunk)
                sha.update(chunk)
                pos+=len(chunk)
                remaining-=len(chunk)
                if not remaining:
                    await stream.aclose()
                    stream=None
                    check(sha.hexdigest()==info["sha256"],"文件校验失败",422)
                    idx+=1
        check(idx==len(parts),"上传数据不完整")
        return await run_in_threadpool(commit_batch,app_id,key,data,parts,tmp)
    finally:
        with anyio.CancelScope(shield=True):
            try:
                if stream:
                    await stream.aclose()
                await run_in_threadpool(shutil.rmtree,tmp,True)
            finally:
                lock.release()


def render(row,allow_notes):
    manifest,_=read_render(cache_root()/row["document_id"]/"render"/"manifest.json")
    items=[]
    files={}
    for s in manifest["slides"]:
        slide={k:s[k] for k in ("image","thumb","title","hidden","width","height") if k in s}
        if allow_notes and "notes" in s:
            slide["notes"]=s["notes"]
        items.append(slide)
        for name in (s["image"],s.get("thumb")):
            if name:
                files[name]=manifest.get("file_sizes",{}).get(name,0)
    # Suppress original and dynamic .pptx paths, even when a client guesses a filename.
    return (dict(version=1,slides=items,files=list(files),dynamic=None,file_sizes=files,total_bytes=sum(files.values()),
                 width=items[0]["width"],height=items[0]["height"]),frozenset(files))
