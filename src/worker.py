"""One SQLite queue broker; one isolated, networkless Office converter sharing only a spool."""
import fcntl
import json
import math
import os
import re
import resource
import shutil
import signal
import sqlite3
import stat
import struct
import subprocess
import sys
import time
from contextlib import closing, contextmanager
from pathlib import Path
from renderer.wakeup import notify, wake_listener
from renderer.usage import active_uploads, storage_totals

DATA = Path(os.getenv("DATA_DIR", "/data"))
WORK = Path(os.getenv("WORK_DIR", "/work"))
JOB = WORK / "job"
SITE_LIMIT = int(os.getenv("SITE_QUOTA_BYTES", "100000000000"))
MAX_OUTPUT = 1_500_000_000


@contextmanager
def lock(path, blocking=True):
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a+b") as handle:
        flags = fcntl.LOCK_EX | (0 if blocking else fcntl.LOCK_NB)
        fcntl.flock(handle, flags)
        yield


def atomic_json(path, payload):
    tmp = path.with_suffix(".part")
    tmp.write_text(json.dumps(payload, ensure_ascii=False),encoding="utf-8")
    tmp.replace(path)


def convert_one():
    from renderer.convert import convert
    resource.setrlimit(resource.RLIMIT_FSIZE,(2_000_000_000,2_000_000_000))
    resource.setrlimit(resource.RLIMIT_CPU,(480,490))
    request = json.loads((JOB/"request.json").read_text())
    try:
        if request.get("type")=="export":
            from renderer.export import build_ink_pdf
            build_ink_pdf(JOB/"input",json.loads((JOB/"ink.json").read_text()),JOB/"result.pdf")
        else:
            convert(JOB, request["ext"])
        result = {"ok":True}
    except Exception as exc:
        result = {"ok":False, "error":str(exc)[:150] if type(exc) is ValueError else "文档损坏、受保护或无法转换"}
    atomic_json(JOB/"result.json", result)


def convert_loop():
    with lock(WORK/".converter", blocking=False), wake_listener(WORK/".converter-wake") as wait:
        while True:
            if (JOB/"request.json").is_file() and not (JOB/"result.json").exists():
                with lock(WORK/".active"):
                    if (JOB/"request.json").is_file() and not (JOB/"result.json").exists():
                        # A worker restart may have interrupted a conversion.
                        for child in JOB.iterdir():
                            if child.name not in {"request.json","source.pptx","source.pdf","source.ppt","input","ink.json"}:
                                if child.is_dir() and not child.is_symlink():
                                    shutil.rmtree(child)
                                else:
                                    child.unlink()
                        p = subprocess.Popen([sys.executable,__file__,"one"],start_new_session=True)
                        try:
                            p.wait(timeout=540)
                        except subprocess.TimeoutExpired:
                            pass
                        finally:
                            # LibreOffice launchers can spawn helpers. Terminate any
                            # surviving process in this job before recycling the spool.
                            try:
                                os.killpg(p.pid,signal.SIGKILL)
                            except ProcessLookupError:
                                pass
                            p.wait()
                        if not (JOB/"result.json").is_file():
                            atomic_json(JOB/"result.json",{"ok":False,"error":"转换超时或超出资源限制"})
            wait()


def space_for(db, addition):
    used, pending = storage_totals(DATA, active_uploads(db, int(time.time())))
    return used + pending + addition <= SITE_LIMIT and pending + addition <= shutil.disk_usage(DATA).free


def validate_output(root):
    if root.is_symlink() or (root/"slides").is_symlink() or (root/"thumbs").is_symlink():
        raise ValueError("转换结果无效")
    def regular(path,limit):
        stat_info = path.lstat()
        if not stat.S_ISREG(stat_info.st_mode) or not 0 < stat_info.st_size <= limit:
            raise ValueError("转换输出无效")
        return stat_info.st_size
    used = regular(root/"manifest.json",15_000_000)
    manifest = json.loads((root/"manifest.json").read_text())
    dynamic = manifest.get("dynamic")
    if dynamic not in {None,"deck.pptx"} or not 1 <= len(manifest["slides"]) <= 600:
        raise ValueError("转换页数无效")
    files = [dynamic] if dynamic else []
    for i, slide in enumerate(manifest["slides"]):
        name = f"slides/{i+1}.png"
        if (slide["image"] != name or not isinstance(slide["hidden"],bool)
            or not all(1 <= slide[k] <= 1921 for k in ("width","height"))):
            raise ValueError("转换结果页格式无效")
        files.append(name)
        if "thumb" in slide:
            if slide["thumb"]!=f"thumbs/{i+1}.webp":
                raise ValueError("转换结果缩略图无效")
            files.append(slide["thumb"])
    if manifest.get("files") != files:
        raise ValueError("转换结果清单无效")
    for name in files:
        used += regular(root/name, MAX_OUTPUT)
    if used > MAX_OUTPUT:
        raise ValueError("转换输出超过限制")
    return ["manifest.json", *files], used


def link_identical_deck(source, converted, staging):
    # Only link between private, immutable files in /data. Never give the
    # converter a link back to an owner's original file in the data volume.
    if source.stat().st_size!=converted.stat().st_size:
        return False
    with source.open("rb") as private, converted.open("rb") as rendered:
        while True:
            block=private.read(1024*1024)
            if block!=rendered.read(1024*1024):
                return False
            if not block:
                break
    try:
        os.link(source,staging)
        return True
    except OSError:
        return False


def claim_deck(db, ident, *, external=False, temporary=False):
    table = "cast_uploads" if temporary else "integration_documents" if external else "decks"
    # A restarted broker requeues processing decks. Only this transient update
    # can skip the per-commit WAL sync; promotion and failure keep their durability.
    previous_sync = db.execute("PRAGMA synchronous").fetchone()[0]
    db.execute("PRAGMA synchronous=NORMAL")
    try:
        with db:
            return db.execute(f"UPDATE {table} SET status='processing',error='',updated_at=? WHERE id=? AND status='queued'",
                              (int(time.time()), ident)).rowcount == 1
    finally:
        db.execute(f"PRAGMA synchronous={previous_sync}")


def render(db, ident, ext, *, external=False, temporary=False):
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,100}",ident) or ext not in {"ppt","pptx","pdf"}:
        raise ValueError("格式错误")
    with lock(DATA/".decklocks"/ident):
        if not claim_deck(db, ident, external=external, temporary=temporary):
            return
        table = "cast_uploads" if temporary else "integration_documents" if external else "decks"
        directory = DATA/(".cast" if temporary else "integrations" if external else "decks")/ident
        staging = directory/".rendering"
        try:
            with lock(WORK/".active"):
                if JOB.exists():
                    shutil.rmtree(JOB)
                JOB.mkdir()
                shutil.copyfile(directory/("original."+ext),JOB/("source."+ext))
                if ext=="pptx" and not external:
                    companion=directory/"original.pdf"
                    expected = db.execute("SELECT pdf_bytes FROM deck_preferences WHERE deck_id=?", (ident,)).fetchone() if not temporary else None
                    if expected and expected[0] and (not companion.is_file() or companion.stat().st_size!=expected[0]):
                        raise ValueError("配套 PDF 缺失或大小有误，请重新上传双文件")
                    if (temporary and companion.is_file()) or (expected and expected[0]):
                        shutil.copyfile(companion,JOB/"source.pdf")
                atomic_json(JOB/"request.json",{"ext":ext})
                notify(WORK/".converter-wake")
            deadline = time.monotonic()+660
            while not (JOB/"result.json").is_file():
                if time.monotonic()>deadline:
                    raise ValueError("转换服务超时，请稍后重试")
                time.sleep(.4)
            with lock(WORK/".active"), lock(DATA/".storage-budget"):
                if (JOB/"result.json").is_symlink() or (JOB/"result.json").stat().st_size>8192:
                    raise ValueError("转换结果无效")
                result = json.loads((JOB/"result.json").read_text())
                if not result.get("ok"):
                    raise ValueError(str(result.get("error", "转换失败"))[:150])
                files, size = validate_output(JOB/"output")
                shutil.rmtree(staging,ignore_errors=True)
                (staging/"slides").mkdir(parents=True)
                (staging/"thumbs").mkdir()
                if ext=="pptx" and "deck.pptx" in files and link_identical_deck(
                    directory/"original.pptx",JOB/"output"/"deck.pptx",staging/"deck.pptx"
                ):
                    size-=(staging/"deck.pptx").stat().st_size
                    files.remove("deck.pptx")
                if external:
                    spare = db.execute("""SELECT a.quota-(SELECT COALESCE(sum(reserved),0)
                        FROM integration_documents d WHERE d.app_id=a.id)
                        FROM integration_documents x JOIN integration_apps a ON a.id=x.app_id
                        WHERE x.id=? AND a.enabled AND x.revoked=0""",(ident,)).fetchone()
                    if not spare or size > spare[0]:
                        raise ValueError("应用已停用或临时空间不足")
                if not space_for(db, size):
                    raise ValueError("站点剩余空间不足，管理员释放空间后可重试")
                for path in files:
                    shutil.copyfile(JOB/"output"/path,staging/path)
                previous = directory/"render"
                if previous.exists():
                    shutil.rmtree(previous)
                staging.rename(previous)
                with db:
                    if external:
                        db.execute("""UPDATE integration_documents SET status='ready',size=size+?,
                            reserved=reserved+?,error='',updated_at=? WHERE id=?""",(size,size,int(time.time()),ident))
                    else:
                        db.execute(f"UPDATE {table} SET status='ready',error='',updated_at=? WHERE id=?",(int(time.time()),ident))
        except Exception as exc:
            msg = str(exc)[:160] if type(exc) is ValueError else "转换失败，请稍后重试"
            print("conversion failure",ident,type(exc).__name__,flush=True)
            with db:
                db.execute(f"UPDATE {table} SET status='failed',error=?,updated_at=? WHERE id=?", (msg,int(time.time()),ident))
        finally:
            shutil.rmtree(staging,ignore_errors=True)
            with lock(WORK/".active"):
                shutil.rmtree(JOB,ignore_errors=True)


def next_export():
    root = DATA/".pdf-exports"
    root.mkdir(exist_ok=True)
    queued=[]
    for job in root.iterdir():
        if not re.fullmatch("[0-9a-f]{32}",job.name) or not job.is_dir():
            continue
        try:
            age = time.time()-job.stat().st_mtime
            if age>3600:
                shutil.rmtree(job,ignore_errors=True)
            elif (job/"request.json").is_file() and not (job/"error.txt").exists() and not (job/"result.pdf").exists():
                queued.append((job.stat().st_mtime,job))
        except FileNotFoundError:
            continue
    return min(queued)[1] if queued else None


def stage_export_slides(folder,destination,slides):
    """Translate stored (including older) slide names into the fixed converter input."""
    root=folder.resolve(strict=True)
    if folder.is_symlink() or not 1<=len(slides)<=600:
        raise ValueError("放映文件无效")
    normalized=[]
    for index,slide in enumerate(slides,1):
        name=f"slides/{index}.png"
        if slide.get("hidden",False):
            normalized.append({"image":name,"hidden":True})
            continue
        original=slide.get("image")
        if not isinstance(original,str) or Path(original).is_absolute() or ".." in Path(original).parts:
            raise ValueError("放映图片路径无效")
        image=(root/original).resolve(strict=True)
        if not image.is_relative_to(root) or not image.is_file() or image.suffix.lower()!=".png":
            raise ValueError("放映图片路径无效")
        with image.open("rb") as source:
            header=source.read(24)
        if len(header)!=24 or header[:16]!=b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR":
            raise ValueError("放映图片不是有效 PNG")
        pixel_width,pixel_height=struct.unpack(">II",header[16:])
        if not min(pixel_width,pixel_height) or pixel_width*pixel_height>64_000_000:
            raise ValueError("放映图片尺寸无效")
        width=slide.get("width",pixel_width)
        height=slide.get("height",pixel_height)
        if not all(isinstance(n,(int,float)) and math.isfinite(n) and 0<n<=65536 for n in (width,height)):
            width,height=pixel_width,pixel_height
        shutil.copyfile(image,destination/name)
        normalized.append({"image":name,"hidden":False,"width":width,"height":height})
    return normalized


def export_job(db,task):
    try:
        spec=json.loads((task/"request.json").read_text())
        ident=spec["deck"]
        if not re.fullmatch(r"[A-Za-z0-9_-]{1,100}",ident) or spec["deadline"]<=time.time():
            raise ValueError("导出已超时，请重试")
        with lock(DATA/".decklocks"/ident):
            folder=DATA/"decks"/ident/"render"
            manifest=json.loads((folder/"manifest.json").read_text())
            with lock(WORK/".active"):
                shutil.rmtree(JOB,ignore_errors=True)
                dest=JOB/"input"
                (dest/"slides").mkdir(parents=True)
                slides=stage_export_slides(folder,dest,manifest["slides"])
                atomic_json(dest/"manifest.json",{"slides":slides})
                atomic_json(JOB/"ink.json",spec["ink"])
                atomic_json(JOB/"request.json",{"type":"export"})
                notify(WORK/".converter-wake")
            deadline=time.monotonic()+660
            while not (JOB/"result.json").is_file():
                if time.monotonic()>deadline:
                    raise ValueError("转换服务超时，请重试")
                time.sleep(.4)
            with lock(WORK/".active"), lock(DATA/".storage-budget"):
                if not task.is_dir():
                    return
                result=JOB/"result.pdf"
                if ((JOB/"result.json").is_symlink() or (JOB/"result.json").stat().st_size>8192 or
                        not json.loads((JOB/"result.json").read_text()).get("ok") or not result.exists()):
                    raise ValueError("批注导出失败，请重试")
                info=result.lstat()
                if not stat.S_ISREG(info.st_mode) or not 0<info.st_size<=MAX_OUTPUT:
                    raise ValueError("导出的 PDF 超出单次大小限制")
                if not space_for(db, info.st_size):
                    raise ValueError("站点空间不足，暂时无法导出")
                with result.open("rb") as pdf:
                    if pdf.read(5)!=b"%PDF-":
                        raise ValueError("无效的导出结果")
                shutil.copyfile(result,task/"result.part")
                (task/"result.part").rename(task/"result.pdf")
    except Exception as exc:
        try:
            (task/"error.txt").write_text(str(exc)[:160] if type(exc) is ValueError else "导出失败，请重试")
        except FileNotFoundError:
            pass
    finally:
        with lock(WORK/".active"):
            shutil.rmtree(JOB,ignore_errors=True)


def queue_loop():
    with lock(DATA/".render-worker.lock",blocking=False), wake_listener(DATA/".queue-wake") as wait:
        while True:
            try:
                with closing(sqlite3.connect(DATA/"platform.db",timeout=15)) as db:
                    db.execute("PRAGMA synchronous=FULL")
                    integrations = db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='integration_documents'").fetchone()
                    casts = db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='cast_uploads'").fetchone()
                    with db:
                        db.execute("UPDATE decks SET status='queued' WHERE status='processing'")
                        if integrations:
                            db.execute("UPDATE integration_documents SET status='queued' WHERE status='processing'")
                        if casts:
                            db.execute("UPDATE cast_uploads SET status='queued' WHERE status='processing'")
                    export_turn=True
                    while True:
                        item = db.execute("SELECT id,ext FROM decks WHERE status='queued' ORDER BY created_at,id LIMIT 1").fetchone()
                        temporary = casts and db.execute("""SELECT id,ext FROM cast_uploads
                            WHERE status='queued' AND expires>unixepoch() ORDER BY created_at,id LIMIT 1""").fetchone()
                        # Prefer personal uploads. The one existing offline converter is shared.
                        external = None
                        if integrations and not item:
                            external = db.execute("""SELECT d.id,d.ext FROM integration_documents d
                              JOIN integration_apps a ON d.app_id=a.id WHERE d.status='queued'
                              AND a.enabled AND a.max_jobs>0 AND d.revoked=0 AND d.expires>unixepoch()
                              ORDER BY d.created_at,d.id LIMIT 1""").fetchone()
                        job = next_export()
                        if job and (export_turn or not (item or external or temporary)):
                            export_job(db,job)
                            export_turn=False
                        elif item:
                            render(db,*item)
                            export_turn=True
                        elif temporary:
                            render(db,*temporary,temporary=True)
                            export_turn=True
                        elif external:
                            render(db,*external,external=True)
                            export_turn=True
                        else:
                            wait()
            except sqlite3.OperationalError:
                time.sleep(2)


if __name__ == "__main__":
    if len(sys.argv)!=2 or sys.argv[1] not in {"one","convert","queue"}:
        raise SystemExit("usage: worker.py queue | convert | one")
    {"queue":queue_loop,"convert":convert_loop,"one":convert_one}[sys.argv[1]]()
