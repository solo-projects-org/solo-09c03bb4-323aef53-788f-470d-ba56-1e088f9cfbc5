"""FastAPI 入口：验布热库清理与疵点密度报表。"""
from __future__ import annotations

import os
import sqlite3
from contextlib import asynccontextmanager

from fastapi import Depends, FastAPI, File, Form, Request, UploadFile
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from . import services
from .db import get_conn, init_db

STATIC_DIR = os.path.join(os.path.dirname(__file__), "static")


@asynccontextmanager
async def lifespan(app: FastAPI):
    init_db()
    yield


app = FastAPI(
    title="验布热库清理 · 疵点密度报表",
    version="1.0.0",
    lifespan=lifespan,
)


@app.exception_handler(services.ServiceError)
async def service_error_handler(request: Request, exc: services.ServiceError):
    return JSONResponse(
        status_code=exc.status_code,
        content={"error": exc.message, "details": exc.details},
    )


def db() -> sqlite3.Connection:
    with get_conn() as conn:
        yield conn


# ---------------------------------------------------------------- 数据模型
class ReportIn(BaseModel):
    name: str = Field(min_length=1, description="报表名称")
    start_day: str
    end_day: str
    machine: str | None = None
    fabric: str | None = None


class AdHocQueryIn(BaseModel):
    start_day: str
    end_day: str
    machine: str | None = None
    fabric: str | None = None
    basis: str = Field(default="original", description="original=原口径，production=生产口径")


class SealIn(BaseModel):
    day: str
    dimension: str = Field(description="machine=按机台，fabric=按布种")


class TrialMarkIn(BaseModel):
    is_trial: bool
    day: str | None = Field(
        default=None,
        description="可选：明细所属 UTC 日，用于封存后给出明确的已封存提示",
    )


# ---------------------------------------------------------------- 导入
@app.post("/api/imports", summary="按 UTC 日导入结班 CSV（每天一份）")
async def create_import(day: str = Form(...), file: UploadFile = File(...)):
    raw = await file.read()
    return services.import_csv(day, raw)


@app.get("/api/imports", summary="查看已导入日期")
def list_imports(conn: sqlite3.Connection = Depends(db)):
    rows = conn.execute(
        "SELECT day, row_count, imported_at FROM import_batch ORDER BY day"
    ).fetchall()
    return [dict(r) for r in rows]


# ---------------------------------------------------------------- 报表登记
@app.post("/api/reports", summary="登记疵点密度报表", status_code=201)
def create_report(body: ReportIn):
    return services.create_report(
        body.name.strip(), body.start_day, body.end_day,
        body.machine, body.fabric,
    )


@app.get("/api/reports", summary="已登记报表列表")
def get_reports(conn: sqlite3.Connection = Depends(db)):
    return services.list_reports(conn)


@app.get("/api/reports/{report_id}", summary="查询某张已登记报表（密度=总疵点/总米数）")
def query_report(
    report_id: int, basis: str = "original",
    conn: sqlite3.Connection = Depends(db),
):
    row = services.get_report(conn, report_id)
    result = services.query_series(
        conn, row["start_day"], row["end_day"],
        row["machine"], row["fabric"], ad_hoc=False, basis=basis,
    )
    result["report_id"] = report_id
    result["report_name"] = row["name"]
    return result


# ---------------------------------------------------------------- 未封存明细与试机标记
@app.get("/api/details", summary="按日列出未封存明细（含试机标记）")
def list_details(
    start_day: str | None = None, end_day: str | None = None,
    conn: sqlite3.Connection = Depends(db),
):
    return services.list_details(conn, start_day, end_day)


@app.post("/api/details/{row_id}/trial", summary="把某条明细标为试机布或取消标记")
def mark_trial(row_id: int, body: TrialMarkIn):
    return services.set_trial_mark(row_id, body.is_trial, body.day)


# ---------------------------------------------------------------- 封存
@app.post("/api/seals", summary="封存一天：整日汇总并删除明细")
def seal_day(body: SealIn):
    return services.seal_day(body.day, body.dimension)


@app.get("/api/seals", summary="封存记录与日汇总（含原口径/生产口径）")
def list_seals(conn: sqlite3.Connection = Depends(db)):
    seals = [
        {
            "day": r["day"],
            "dimension": r["dimension"],
            "sealed_at": r["sealed_at"],
            "legacy_no_production": r["legacy_day"] is not None,
        }
        for r in conn.execute(
            "SELECT s.day, s.dimension, s.sealed_at, l.day AS legacy_day"
            " FROM sealed_day s LEFT JOIN legacy_seal_day l ON l.day = s.day"
            " ORDER BY s.day"
        ).fetchall()
    ]
    for s in seals:
        s["groups"] = [
            dict(r)
            for r in conn.execute(
                "SELECT key_name, meters, defects, prod_meters, prod_defects"
                " FROM daily_summary"
                " WHERE day=? AND dimension=? ORDER BY key_name",
                (s["day"], s["dimension"]),
            ).fetchall()
        ]
    return seals


# ---------------------------------------------------------------- 临时查询
@app.post("/api/query", summary="临时按日查询（封存日无法取数时会明确列出）")
def ad_hoc_query(body: AdHocQueryIn, conn: sqlite3.Connection = Depends(db)):
    return services.query_series(
        conn, body.start_day, body.end_day,
        body.machine, body.fabric, ad_hoc=True, basis=body.basis,
    )


@app.get("/api/meta", summary="元信息：当前 UTC 日与机台/布种取值")
def meta(conn: sqlite3.Connection = Depends(db)):
    machines = {
        r[0]
        for r in conn.execute("SELECT DISTINCT machine FROM inspection_detail")
    }
    fabrics = {
        r[0]
        for r in conn.execute("SELECT DISTINCT fabric FROM inspection_detail")
    }
    for r in conn.execute(
        "SELECT DISTINCT key_name FROM daily_summary WHERE dimension='machine'"
    ):
        machines.add(r[0])
    for r in conn.execute(
        "SELECT DISTINCT key_name FROM daily_summary WHERE dimension='fabric'"
    ):
        fabrics.add(r[0])
    return {
        "utc_today": services.utc_today(),
        "machines": sorted(machines),
        "fabrics": sorted(fabrics),
    }


@app.get("/healthz", summary="健康检查")
def healthz():
    return {"status": "ok"}


@app.get("/", include_in_schema=False)
def index():
    return FileResponse(os.path.join(STATIC_DIR, "index.html"))


app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")
