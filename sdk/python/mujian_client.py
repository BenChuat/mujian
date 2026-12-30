"""Mujian server SDK v1. Requires Python 3.10+ and httpx 0.27+.

Mujian by benchuat · https://ppt.benchuat.cn:9696/
Free for non-commercial use under the included LICENSE and NOTICE.
Publish corresponding source and attribution when sharing or hosting changes.
"""
from __future__ import annotations

import base64
from concurrent.futures import Future
from functools import lru_cache
from hashlib import sha256
import json
import os
from pathlib import Path
import secrets
import threading
import time
from urllib.parse import quote, urlsplit

import httpx


class MujianError(Exception):
    def __init__(self, message, status=502):
        self.status=status
        super().__init__(message)


_file_locks = [threading.Lock() for _ in range(64)]


@lru_cache(maxsize=4096)
def _digest(path,device,inode,size,mtime_ns):
    h=sha256()
    with open(path,"rb") as stream:
        for block in iter(lambda: stream.read(262144),b""):
            h.update(block)
    return h.hexdigest()


def describe_file(path):
    path=Path(path)
    s=path.stat()
    # lru_cache alone may hash the same large file once per concurrent opener.
    with _file_locks[hash((s.st_dev,s.st_ino)) % len(_file_locks)]:
        digest=_digest(path,s.st_dev,s.st_ino,s.st_size,s.st_mtime_ns)
    return {"size":s.st_size,"sha256":digest}


def _stream(paths):
    for path in paths:
        with open(path,"rb") as stream:
            for block in iter(lambda: stream.read(262144),b""):
                yield block


class Mujian:
    """One instance per app process. Only use in a trusted server, after user authorization."""
    def __init__(self, base_url, app_id, secret, origin, *, timeout=30, transport=None):
        self.origin=origin.rstrip("/")
        self.base=base_url.rstrip("/")
        for value in (self.base,self.origin):
            url=urlsplit(value)
            if (not url.hostname or url.username or url.password or url.path or url.query or url.fragment
                or not (url.scheme=="https" or url.scheme=="http" and url.hostname in {"localhost","127.0.0.1"})):
                raise ValueError("需要 HTTPS 来源域名，本机调试可使用 http://localhost")
        self._inflight={}
        self._lock=threading.Lock()
        self.session=httpx.Client(base_url=self.base+"/api/integrations/v1/",
            headers={"Authorization":"Bearer "+app_id+"."+secret},transport=transport,
            timeout=httpx.Timeout(timeout,connect=min(3,timeout)),follow_redirects=False,trust_env=False)

    @classmethod
    def from_env(cls):
        secret=(Path(os.environ["MUJIAN_SECRET_FILE"]).read_text().strip()
                if os.getenv("MUJIAN_SECRET_FILE") else os.environ["MUJIAN_SECRET"])
        return cls(os.environ["MUJIAN_URL"],os.environ["MUJIAN_APP_ID"],secret,os.environ["MUJIAN_ORIGIN"])

    def close(self):
        self.session.close()

    def _call(self, method, path, **kwargs):
        try:
            response=self.session.request(method,path,**kwargs)
        except httpx.HTTPError as exc:
            raise MujianError("暂时无法连接幕间，请稍后重试或使用本地演示",503) from exc
        try:
            data=response.json()
        except ValueError as exc:
            raise MujianError("幕间网关返回异常，请稍后重试") from exc
        if not response.is_success:
            detail=data.get("detail") if isinstance(data,dict) else None
            raise MujianError(detail if isinstance(detail,str) else "幕间请求失败",response.status_code)
        if not isinstance(data,dict):
            raise MujianError("幕间响应格式错误")
        return data

    def usage(self):
        return self._call("GET","usage")

    def status(self,document):
        return self._call("GET","documents/"+quote(document,safe=""))

    def prepare(self,*,external_id,version,title,owner,slides=(),source=None,include_original=True):
        """slides accepts dicts with path (PNG), optional title, notes, hidden.
        Include a source path and no slides to use the asynchronous file converter.
        """
        body=dict(external_id=external_id,version=version,title=title,owner=owner,slides=[])
        files={}
        for i,item in enumerate(slides,1):
            files[i]=item["path"]
            body["slides"].append(dict(describe_file(files[i]),title=item.get("title",""),
                notes=item.get("notes",""),hidden=item.get("hidden",False)))
        if source:
            body["source"]=dict(describe_file(source),format=Path(source).suffix.lower().lstrip("."))
            files[0]=source
        # Coalesce only concurrent, byte-for-byte identical declarations. A later
        # request always checks the server again. Launch authorization stays per user.
        key=(sha256(json.dumps(body,sort_keys=True,ensure_ascii=False,separators=(",",":")).encode()).digest(),
             bool(include_original))
        with self._lock:
            pending=self._inflight.get(key)
            if pending is None:
                leader=self._inflight[key]=Future()
            else:
                leader=None
        if leader is None:
            return pending.result().copy()
        try:
            result=self._prepare(body,files,include_original)
            leader.set_result(result)
            return result
        except BaseException as exc:
            leader.set_exception(exc)
            raise
        finally:
            with self._lock:
                self._inflight.pop(key,None)

    def _prepare(self,body,files,include_original):
        info=self._call("POST","documents",json=body)
        pending=[i for i in info["missing"] if i!=0 or include_original or not body["slides"]]
        # Batch small page files in one stream. Immutable puts may be retried after a competing opener.
        for attempt in range(12):
            if not pending:
                break
            try:
                batch=[]
                total=0
                for i in pending:
                    size=body["slides"][i-1]["size"] if i else body["source"]["size"]
                    if batch and (total+size>16_000_000 or len(batch)>=150):
                        info=self._upload(info["id"],files,batch,total)
                        batch,total=[],0
                    batch.append(i)
                    total+=size
                if batch:
                    info=self._upload(info["id"],files,batch,total)
                break
            except MujianError as exc:
                if exc.status!=409 or attempt==11:
                    raise
                time.sleep(min(1.5,.15*(attempt+1)))
                info=self.status(info["id"])
                pending=[i for i in pending if i in info["missing"]]
        if info["status"]=="failed":
            raise MujianError(info["error"],422)
        return info

    def _upload(self,key,files,batch,total):
        return self._call("POST","documents/"+key+"/assets",params={"pages":",".join(map(str,batch))},
            content=_stream([files[i] for i in batch]),headers={"Content-Length":str(total),
            "Content-Type":"application/octet-stream"})

    def wait(self,document,timeout=720):
        deadline=time.monotonic()+timeout
        while True:
            info=self.status(document)
            if info["status"]=="ready":
                return info
            if info["status"] in {"failed","uploading"}:
                raise MujianError(info.get("error") or "尚未上传全部文件",422)
            if time.monotonic()>=deadline:
                raise MujianError("等待文稿转换超时",504)
            time.sleep(1.5)

    def launch(self,document,subject,*,return_path="/",notes=True,save=True,review=None):
        return self._call("POST","launches",json=dict(document=document,subject=subject,return_path=return_path,
                                                     notes=notes,save=save,review=review))

    def review(self,ticket,subject):
        return self._call("POST","reviews",json={"ticket":ticket,"subject":subject})

    def revoke(self,**fields):
        return self._call("POST","revocations",json=fields,timeout=3)

    def binding(self,subject):
        return self._call("GET","bindings/"+quote(subject,safe=""))

    def unlink(self,subject):
        return self._call("DELETE","bindings/"+quote(subject,safe=""))

    def authorize(self,subject):
        verifier=secrets.token_urlsafe(48)
        challenge=base64.urlsafe_b64encode(sha256(verifier.encode()).digest()).decode().rstrip("=")
        state=secrets.token_urlsafe(32)
        result=self._call("POST","bindings/authorize",json=dict(subject=subject,redirect_uri=self.origin+"/mujian/callback",
                          state=state,code_challenge=challenge,code_challenge_method="S256"))
        return result["url"],state,verifier

    def exchange(self,subject,code,verifier):
        return self._call("POST","bindings/exchange",json=dict(subject=subject,code=code,
                          code_verifier=verifier,redirect_uri=self.origin+"/mujian/callback"))
