"""试机布标记、双口径查询、封存与标记的先后关系、旧封存日升级。"""
import os
import sqlite3
import tempfile

from fastapi.testclient import TestClient

from conftest import csv_bytes


def _import(client, day, rows):
    resp = client.post(
        "/api/imports",
        data={"day": day},
        files={"file": ("s.csv", csv_bytes(
            ["machine", "fabric", "meters", "defects"], rows), "text/csv")},
    )
    assert resp.status_code == 200, resp.text


def _mark(client, row_id, is_trial, day=None):
    body = {"is_trial": is_trial}
    if day:
        body["day"] = day
    return client.post(f"/api/details/{row_id}/trial", json=body)


def _query(client, day, basis="original"):
    return client.post("/api/query", json={
        "start_day": day, "end_day": day, "basis": basis})


# ---------------------------------------------------------------- 明细标记
def test_details_listed_by_day_and_identical_rows_marked_separately(client):
    day = "2026-11-20"
    # 两条内容完全相同的记录
    _import(client, day, [("M1", "F-A", 100, 5), ("M1", "F-A", 100, 5)])

    days = client.get("/api/details").json()["days"]
    assert len(days) == 1 and days[0]["day"] == day
    rows = days[0]["rows"]
    assert len(rows) == 2
    id1, id2 = rows[0]["id"], rows[1]["id"]
    assert id1 != id2

    assert _mark(client, id1, True).status_code == 200
    days = client.get("/api/details").json()["days"]
    flags = {r["id"]: r["is_trial"] for r in days[0]["rows"]}
    assert flags == {id1: True, id2: False}

    # 只扣掉被标的那一条
    prod = _query(client, day, "production").json()
    assert (prod["total_meters"], prod["total_defects"]) == (100.0, 5)
    orig = _query(client, day, "original").json()
    assert (orig["total_meters"], orig["total_defects"]) == (200.0, 10)


def test_cancel_trial_mark_restores_production_basis(client):
    day = "2026-11-20"
    _import(client, day, [("M1", "F-A", 100, 5)])
    row_id = client.get("/api/details").json()["days"][0]["rows"][0]["id"]
    _mark(client, row_id, True)
    assert _query(client, day, "production").json()["total_defects"] == 0
    _mark(client, row_id, False)
    prod = _query(client, day, "production").json()
    assert (prod["total_meters"], prod["total_defects"]) == (100.0, 5)


def test_original_basis_unchanged_by_marks(client):
    day = "2026-11-20"
    _import(client, day, [("M1", "F-A", 100, 5), ("M1", "F-B", 200, 6)])
    for row in client.get("/api/details").json()["days"][0]["rows"]:
        _mark(client, row["id"], True)
    orig = _query(client, day, "original").json()
    assert (orig["total_meters"], orig["total_defects"]) == (300.0, 11)
    assert orig["basis"] == "original"


def test_invalid_basis_rejected(client, imported_day):
    r = client.post("/api/query", json={
        "start_day": imported_day, "end_day": imported_day, "basis": "nonsense"})
    assert r.status_code == 400


def test_mark_missing_row_is_404(client):
    assert _mark(client, 999, True).status_code == 404


# ---------------------------------------------------------------- 封存与标记
def test_seal_uses_marks_saved_before_seal_and_serves_both_bases(client):
    day = "2026-11-20"
    _import(client, day, [
        ("M1", "F-A", 100, 5),
        ("M1", "F-B", 200, 6),
        ("M2", "F-A", 300, 9),
    ])
    rows = client.get("/api/details").json()["days"][0]["rows"]
    trial = next(r for r in rows if r["machine"] == "M1" and r["fabric"] == "F-B")
    assert _mark(client, trial["id"], True).status_code == 200

    client.post("/api/reports", json={
        "name": "all", "start_day": day, "end_day": day})
    seal = client.post("/api/seals", json={"day": day, "dimension": "machine"})
    assert seal.status_code == 200, seal.text
    body = seal.json()
    assert body["trial_rows"] == 1

    groups = {g["machine"]: g for g in body["summary_groups"]}
    assert groups["M1"]["meters"] == 300 and groups["M1"]["defects"] == 11
    assert groups["M1"]["prod_meters"] == 100 and groups["M1"]["prod_defects"] == 5
    assert groups["M2"]["prod_meters"] == 300 and groups["M2"]["prod_defects"] == 9

    # 同一份日汇总为两种口径供数
    orig = _query(client, day, "original").json()
    prod = _query(client, day, "production").json()
    assert (orig["total_meters"], orig["total_defects"]) == (600.0, 20)
    assert (prod["total_meters"], prod["total_defects"]) == (400.0, 14)
    assert orig["per_day"][0]["source"] == "summary:machine"
    assert prod["per_day"][0]["source"] == "summary:machine"
    # 原口径报表查询默认值仍是原口径
    rid = client.get("/api/reports").json()[0]["id"]
    assert client.get(f"/api/reports/{rid}").json()["basis"] == "original"
    assert client.get(f"/api/reports/{rid}").json()["total_meters"] == 600
    assert client.get(
        f"/api/reports/{rid}?basis=production").json()["total_meters"] == 400
    # 封存记录同时给出两种口径
    seals = client.get("/api/seals").json()
    assert seals[0]["legacy_no_production"] is False
    assert any(g["prod_defects"] == 5 for g in seals[0]["groups"])


def test_late_mark_after_seal_is_rejected_with_sealed_hint(client):
    day = "2026-11-20"
    _import(client, day, [("M1", "F-A", 100, 5)])
    row_id = client.get("/api/details").json()["days"][0]["rows"][0]["id"]
    client.post("/api/reports", json={
        "name": "all", "start_day": day, "end_day": day})
    assert client.post("/api/seals", json={
        "day": day, "dimension": "machine"}).status_code == 200

    # 未封存明细已清空
    assert client.get("/api/details").json()["days"] == []

    late = _mark(client, row_id, True, day)
    assert late.status_code == 409
    assert "已封存" in late.json()["error"]
    assert late.json()["details"]["day"] == day
    # 汇总未被迟到标记改动
    assert _query(client, day, "production").json()["total_defects"] == 5


def test_mark_conflicting_day_rejected(client):
    _import(client, "2026-11-20", [("M1", "F-A", 100, 5)])
    row_id = client.get("/api/details").json()["days"][0]["rows"][0]["id"]
    r = _mark(client, row_id, True, "2026-11-21")
    assert r.status_code == 400


def test_production_basis_respects_filters_after_fabric_seal(client):
    day = "2026-11-20"
    _import(client, day, [
        ("M1", "F-A", 100, 5),
        ("M1", "F-B", 200, 6),
        ("M2", "F-A", 300, 9),
    ])
    rows = client.get("/api/details").json()["days"][0]["rows"]
    trial = next(r for r in rows if r["fabric"] == "F-B")
    assert _mark(client, trial["id"], True).status_code == 200
    # 无筛选报表保证按布种可封存
    client.post("/api/reports", json={
        "name": "all", "start_day": day, "end_day": day})
    assert client.post("/api/seals", json={
        "day": day, "dimension": "fabric"}).status_code == 200

    # 布种 F-B 全为试机布 -> 生产口径为 0
    prod_fb = client.post("/api/query", json={
        "start_day": day, "end_day": day, "fabric": "F-B",
        "basis": "production"}).json()
    assert (prod_fb["total_meters"], prod_fb["total_defects"]) == (0.0, 0)
    assert prod_fb["density"] is None
    # 原口径 F-B 仍为 200/6
    orig_fb = client.post("/api/query", json={
        "start_day": day, "end_day": day, "fabric": "F-B"}).json()
    assert (orig_fb["total_meters"], orig_fb["total_defects"]) == (200.0, 6)


def test_details_can_be_filtered_by_range(client):
    _import(client, "2026-11-20", [("M1", "F-A", 100, 5)])
    _import(client, "2026-11-21", [("M2", "F-B", 100, 5)])
    data = client.get(
        "/api/details", params={"start_day": "2026-11-21",
                                "end_day": "2026-11-21"}).json()
    assert [d["day"] for d in data["days"]] == ["2026-11-21"]


# ---------------------------------------------------------------- 并发：标记与封存
def test_mark_and_seal_are_serialized(client):
    """标记与封存并发时二者必有明确先后：标记先落库则汇总扣除它，封存先落库则标记被退回。"""
    import threading

    day = "2026-11-20"
    _import(client, day, [("M1", "F-A", 100, 5), ("M1", "F-B", 200, 6)])
    rows = client.get("/api/details").json()["days"][0]["rows"]
    target = next(r for r in rows if r["fabric"] == "F-B")
    client.post("/api/reports", json={
        "name": "all", "start_day": day, "end_day": day})

    results = {}

    def mark():
        results["mark"] = _mark(client, target["id"], True, day).status_code

    def seal():
        results["seal"] = client.post("/api/seals", json={
            "day": day, "dimension": "machine"}).status_code

    threads = [threading.Thread(target=mark), threading.Thread(target=seal)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert results["seal"] == 200
    seal_body = client.get("/api/seals").json()[0]
    assert seal_body["legacy_no_production"] is False
    prod = _query(client, day, "production").json()
    orig = _query(client, day, "original").json()
    assert (orig["total_meters"], orig["total_defects"]) == (300.0, 11)
    if results["mark"] == 200:
        # 标记先提交：封存汇总必须反映它
        assert (prod["total_meters"], prod["total_defects"]) == (100.0, 5)
    else:
        # 封存先提交：迟到的标记被退回
        assert results["mark"] == 409
        assert (prod["total_meters"], prod["total_defects"]) == (300.0, 11)


# ---------------------------------------------------------------- 旧封存日
OLD_SCHEMA = """
CREATE TABLE inspection_detail (
    id INTEGER PRIMARY KEY, day TEXT NOT NULL, machine TEXT NOT NULL,
    fabric TEXT NOT NULL, meters REAL NOT NULL, defects INTEGER NOT NULL);
CREATE TABLE import_batch (
    day TEXT PRIMARY KEY, row_count INTEGER NOT NULL, imported_at TEXT NOT NULL);
CREATE TABLE daily_summary (
    id INTEGER PRIMARY KEY, day TEXT NOT NULL, dimension TEXT NOT NULL,
    key_name TEXT NOT NULL, meters REAL NOT NULL, defects INTEGER NOT NULL,
    UNIQUE (day, dimension, key_name));
CREATE TABLE sealed_day (
    day TEXT PRIMARY KEY, dimension TEXT NOT NULL, sealed_at TEXT NOT NULL);
CREATE TABLE registered_report (
    id INTEGER PRIMARY KEY, name TEXT NOT NULL, start_day TEXT NOT NULL,
    end_day TEXT NOT NULL, machine TEXT, fabric TEXT, created_at TEXT NOT NULL);
"""


def _old_db(sealed_day="2026-11-10", has_trial_detail=True):
    tmp = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
    tmp.close()
    conn = sqlite3.connect(tmp.name)
    conn.executescript(OLD_SCHEMA)
    if has_trial_detail:
        conn.execute(
            "INSERT INTO inspection_detail(day, machine, fabric, meters, defects)"
            " VALUES (?,?,?,?,?)", ("2026-11-09", "M1", "F-A", 100, 5))
        conn.execute(
            "INSERT INTO import_batch VALUES (?,?,?)",
            ("2026-11-09", 1, "2026-11-09T00:00:00+00:00"))
    conn.execute("INSERT INTO daily_summary(day, dimension, key_name, meters, defects)"
                 " VALUES (?,?,?,?,?)", (sealed_day, "machine", "M1", 100.0, 5))
    conn.execute("INSERT INTO sealed_day VALUES (?,?,?)",
                 (sealed_day, "machine", "2026-11-10T00:00:00+00:00"))
    conn.commit()
    conn.close()
    return tmp.name


def test_old_sealed_day_migrates_and_production_basis_lists_dates(monkeypatch):
    path = _old_db()
    monkeypatch.setenv("INSPECTION_DB", path)
    try:
        with TestClient(app_module()) as client:
            # 原口径正常，历史明细视为非试机布
            orig = _query(client, "2026-11-10", "original").json()
            assert (orig["total_meters"], orig["total_defects"]) == (100.0, 5)
            assert orig["totals_withheld"] is False

            prod = _query(client, "2026-11-10", "production").json()
            assert prod["totals_withheld"] is True
            assert prod["total_meters"] is None and prod["total_defects"] is None
            assert [d["day"] for d in prod["no_production_sealed_days"]] == [
                "2026-11-10"]
            assert prod["per_day"][0]["production_unavailable"] is True

            # 区间同时含旧封存日与普通明细日：生产口径不给区间合计
            both = client.post("/api/query", json={
                "start_day": "2026-11-09", "end_day": "2026-11-10",
                "basis": "production"}).json()
            assert both["total_meters"] is None
            assert [d["day"] for d in both["no_production_sealed_days"]] == [
                "2026-11-10"]
            assert both["per_day"][0]["meters"] == 100  # 明细日照常给数

            seals = client.get("/api/seals").json()
            assert seals[0]["legacy_no_production"] is True
            # 迁移后的明细仍可标记
            rows = client.get("/api/details").json()["days"][0]["rows"]
            assert _mark(client, rows[0]["id"], True).status_code == 200
    finally:
        for suffix in ("", "-wal", "-shm"):
            try:
                os.unlink(path + suffix)
            except FileNotFoundError:
                pass


def app_module():
    from app.main import app
    return app


def test_migration_idempotent_after_restart(monkeypatch):
    """新封存日不会被重启时的迁移误标成旧封存日。"""
    tmp = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
    tmp.close()
    monkeypatch.setenv("INSPECTION_DB", tmp.name)
    try:
        with TestClient(app_module()) as client:
            _import(client, "2026-11-20", [("M1", "F-A", 100, 5)])
            row = client.get("/api/details").json()["days"][0]["rows"][0]["id"]
            _mark(client, row, True)
            client.post("/api/reports", json={
                "name": "r", "start_day": "2026-11-20", "end_day": "2026-11-20"})
            assert client.post("/api/seals", json={
                "day": "2026-11-20", "dimension": "machine"}).status_code == 200
        # 重启（再次执行 init_db/migrate）
        with TestClient(app_module()) as client:
            prod = _query(client, "2026-11-20", "production").json()
            assert prod["no_production_sealed_days"] == []
            assert prod["total_defects"] == 0
            assert prod["totals_withheld"] is False
    finally:
        for suffix in ("", "-wal", "-shm"):
            try:
                os.unlink(tmp.name + suffix)
            except FileNotFoundError:
                pass
