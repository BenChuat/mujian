"""Presenter-only pacing and private, version-scoped rehearsal references."""
import json
import re

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse
from starlette.concurrency import run_in_threadpool

import catalog
import rooms
from database import db, require_user
from . import live, store

router = APIRouter()
MAX_MS = 24 * 60 * 60 * 1000
MAX_OPTIONS = 24


def private(**payload):
    return JSONResponse(payload, headers=catalog.private_headers())


def preferences(conn, deck):
    row = conn.execute("SELECT targets,baseline FROM deck_preferences WHERE deck_id=?", (deck,)).fetchone()
    return (json.loads(row[0]), row[1]) if row else ([], "")


def page_numbers(conn, deck, uid):
    store.document(conn, "library", deck, uid)
    slides = catalog.read_manifest(deck)["slides"]
    numbers = [i for i, slide in enumerate(slides, 1) if not slide.get("hidden")]
    if not numbers or len(numbers) > 600:
        raise HTTPException(409, "文稿暂无可用页面")
    return numbers


def summary(row, numbers):
    # Never return a room snapshot, private slide text or the raw ink log.
    pages = json.loads(row["durations"] or "{}")
    times = []
    for number in numbers:
        value = pages.get(str(number - 1)) if isinstance(pages, dict) else None
        times.append(value if type(value) is int and value >= 0 else None)
    return dict(id=row["id"], created=row["created"], practice=row["id"].startswith("practice_"),
                times=times, total=sum(t or 0 for t in times))


def record(conn, deck, uid, ident, numbers):
    if not isinstance(ident, str) or not re.fullmatch("[A-Za-z0-9_-]{1,128}", ident):
        raise HTTPException(422, "请选择同一版本的已结束记录")
    row = conn.execute("""SELECT id,created,json_extract(state,'$.timing.pages') AS durations
        FROM rooms WHERE id=? AND deck_id=? AND owner_id=? AND ended IS NOT NULL""",
        (ident, deck, uid)).fetchone()
    if not row:
        raise HTTPException(404, "找不到这份文稿的已结束记录")
    return summary(row, numbers)


def adopted_plan(times):
    # Fill unvisited pages with a representative budget, never treating a
    # skipped slide as a zero-duration task. Comparison itself keeps the nulls.
    visited = [ms for ms in times if ms]
    if not visited:
        raise HTTPException(422, "这次记录没有可用的计时")
    estimate = round(sum(visited) / len(visited))
    return [max(1, ((ms if ms is not None else estimate) + 500) // 1000) * 1000 for ms in times]


@router.get("/api/practice/library/{ident}/pace")
def details(request: Request, ident: str, history: bool = False, current: str = "", compare: str = ""):
    uid = require_user(request)["id"]
    with db() as conn:
        conn.execute("BEGIN")
        numbers = page_numbers(conn, ident, uid)
        targets, baseline = preferences(conn, ident)
        result = dict(targets=targets, baseline=baseline, numbers=numbers)
        if not history and not current and not compare:
            return private(**result)
        if current:
            result["current"] = record(conn, ident, uid, current, numbers)
        if compare and compare == current:
            raise HTTPException(422, "请选择另一场排练进行对比")
        # Bound both SQLite's JSON work and the response. This query runs only
        # when a private recap or the plan editor opens, never on a room tick.
        rows = conn.execute("""SELECT id,created,json_extract(state,'$.timing.pages') AS durations
            FROM rooms WHERE deck_id=? AND owner_id=? AND ended IS NOT NULL AND id<>?
            ORDER BY created DESC,rowid DESC LIMIT ?""", (ident, uid, current, MAX_OPTIONS))
        items = [summary(row, numbers) for row in rows]
        items = [item for item in items if item["total"]]
        index = {item["id"]: item for item in items}
        for wanted in (compare, baseline):
            if wanted and wanted != current and wanted not in index:
                try:
                    value = record(conn, ident, uid, wanted, numbers)
                except HTTPException as exc:
                    if wanted == compare or exc.status_code != 404:
                        raise
                    continue
                if value["total"]:
                    index[wanted] = value
        if compare and compare not in index:
            raise HTTPException(422, "这次记录没有可用的计时")
        result["options"] = [{k: v for k, v in entry.items() if k != "times"} for entry in index.values()]
        selected = index.get(compare or baseline)
        if not selected:
            selected = next((item for item in items if item["practice"]), items[0] if items else None)
        result["reference"] = selected
        return private(**result)


def change(request, ident, data):
    uid = require_user(request)["id"]
    if not data or data.keys() - {"targets", "baseline", "adopt"}:
        raise HTTPException(422, "节奏设置格式无效")
    with db() as conn:
        numbers = page_numbers(conn, ident, uid)
        conn.execute("BEGIN IMMEDIATE")
        store.document(conn, "library", ident, uid)
        targets, baseline = preferences(conn, ident)
        reference = None
        if "baseline" in data:
            baseline = data["baseline"]
            if baseline != "":
                reference = record(conn, ident, uid, baseline, numbers)
                if not reference["total"]:
                    raise HTTPException(422, "这次记录没有可用的计时")
        if "adopt" in data:
            if data["adopt"] is not True or not reference or "targets" in data:
                raise HTTPException(422, "请选择一场排练作为节奏计划")
            targets = adopted_plan(reference["times"])
        elif "targets" in data:
            targets = data["targets"]
        if (not isinstance(targets, list) or (targets and len(targets) != len(numbers))
                or any(type(ms) is not int or ms < 1000 or ms % 1000 for ms in targets)
                or sum(targets) > MAX_MS):
            raise HTTPException(422, "请为每张可见页设置至少 1 秒，总时长不超过 24 小时")
        # Updating pacing must not overwrite the size of a companion PDF.
        conn.execute("""INSERT INTO deck_preferences(deck_id,targets,baseline) VALUES(?,?,?)
            ON CONFLICT(deck_id) DO UPDATE SET targets=excluded.targets,baseline=excluded.baseline""",
            (ident, json.dumps(targets, separators=(",", ":")), baseline))
    return private(targets=targets, baseline=baseline)


@router.post("/api/practice/library/{ident}/pace")
async def save(request: Request, ident: str):
    live.throttle("pace:" + catalog.client_ip(request), 90)
    data = await rooms.room_fields(request, limit=16384)
    return await run_in_threadpool(change, request, ident, data)


@router.get("/api/rooms/{room}/pace")
def room_plan(request: Request, room: str):
    """A paired device can read the plan but never the owner's history."""
    row = rooms.room_row(room, with_plan=True)
    rooms.authority(request, row)
    if row["ended"] is not None or "publication_id" in row.keys() or "document_id" in row.keys():
        return private(targets=[])
    return private(targets=json.loads(row["pace"] or "[]"))
