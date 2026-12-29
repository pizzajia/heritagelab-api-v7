#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""公开非遗数据与封面初始化（幂等，可重复执行）。

作用：把已审核的 13 项非遗公开资料、13 张已授权封面及其来源/许可关联关系，
恢复进一个全新（空）数据库与 uploads 目录。只能用于公开数据，不含任何用户
数据、账号、密码、令牌、密钥。

在部署根目录（含 backend/ frontend/ data/ uploads/）执行：

    python init_public_data.py --check    # 只读校验，不改任何文件
    python init_public_data.py            # 初始化/补齐（可重复执行）

只做四件事：
1. 建表建索引（复用 backend.db.init_db，CREATE ... IF NOT EXISTS）；
2. 用 backend.db.seed_heritage.ensure_heritage_ready 只补缺失的 13 项资料；
3. 把 data/covers/*.jpg 复制到 uploads/heritage/，写入 file_record 记录；
4. 写入 heritage_source_record / heritage_image_license，并回填
   heritage.cover_file_id，最后逐项校验「资料+封面+来源+许可」四者齐全。

不覆盖已有记录、不删除任何记录、不链接外网、不调用任何付费接口。
"""
import argparse
import hashlib
import json
import shutil
import sqlite3
import sys
from datetime import datetime, timezone, timedelta
from pathlib import Path

APP_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(APP_DIR))

MANIFEST_PATH = APP_DIR / "data" / "heritage_sources.json"
JSON_PATH = APP_DIR / "data" / "heritage_data.json"
COVERS_DIR = APP_DIR / "data" / "covers"

CST = timezone(timedelta(hours=8))


def now_cn() -> str:
    return datetime.now(CST).strftime("%Y-%m-%d %H:%M:%S")


def sha256_file(p: Path) -> str:
    h = hashlib.sha256()
    with open(p, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def ensure_schema(db_path: Path) -> None:
    from backend.db.init_db import init_db

    # 全新安装：一次性建齐 v12→v16 全部结构（含 v14 来源/许可表、v15 作品审核、v16 投稿）
    init_db(str(db_path), include_s12=True, include_v13=True, include_v14=True,
            include_v15=True, include_v16=True)
    con = sqlite3.connect(str(db_path))
    try:
        names = {r[0] for r in con.execute(
            "SELECT name FROM sqlite_master WHERE type='table'")}
    finally:
        con.close()
    need = {"user", "file_record", "heritage", "heritage_source_record",
            "heritage_image_license", "upload_record", "artwork"}
    missing = sorted(need - names)
    if missing:
        raise SystemExit("建表失败，缺少数据表：%s" % ", ".join(missing))


def ensure_provenance_user(db_path: Path) -> int:
    """确保存在公开资料的来源登记账号（与原项目一致：catalog_archive）。

    heritage_source_record.created_by 为 NOT NULL 且外键指向 user(id)，
    这里创建/复用一个「不可登录」的系统账号（随机密码即时哈希，密码不落盘、
    不进日志、不输出），角色保持普通 user，不授予管理员权限。
    """
    con = sqlite3.connect(str(db_path))
    con.row_factory = sqlite3.Row
    try:
        row = con.execute('SELECT id FROM "user" WHERE username=?',
                          ("catalog_archive",)).fetchone()
        if row:
            return int(row["id"])
        from backend.services.auth_service import hash_password
        import secrets

        rec = hash_password(secrets.token_urlsafe(32))
        cur = con.execute(
            'INSERT INTO "user" (username, password_hash, password_salt, hash_iterations, '
            "nickname, status, created_at, role) VALUES (?,?,?,?,?,?,?,'user')",
            ("catalog_archive", rec["password_hash"], rec["password_salt"],
             rec["hash_iterations"], "公开资料登记", "active", now_cn()))
        con.commit()
        return int(cur.lastrowid)
    finally:
        con.close()


def seed_heritage(db_path: Path) -> dict:
    from backend.db import seed_heritage as seed

    return seed.ensure_heritage_ready(db_path=str(db_path), json_path=str(JSON_PATH))


def import_covers(db_path: Path, manifest: dict, check_only: bool, created_by: int = 0) -> dict:
    uploads = Path(__import__("os").environ["HL_STATE"]) / "uploads" / "heritage"
    report = {"copied": 0, "present": 0, "file_records_created": 0,
              "file_records_reused": 0, "linked": 0, "errors": []}
    con = sqlite3.connect(str(db_path))
    con.row_factory = sqlite3.Row
    try:
        for cov in manifest.get("covers", []):
            hid = int(cov["heritage_id"])
            stored = cov["stored_name"]
            src = COVERS_DIR / stored
            dst = uploads / stored
            if not src.is_file():
                report["errors"].append(f"缺少封面文件 {src.name}（heritage {hid}）")
                continue
            if dst.is_file() and dst.stat().st_size == src.stat().st_size:
                report["present"] += 1
            elif check_only:
                report["errors"].append(f"封面未部署 {dst}（heritage {hid}）")
                continue
            else:
                dst.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(src, dst)
                report["copied"] += 1

            row = con.execute("SELECT id FROM file_record WHERE path=?",
                              (f"heritage/{stored}",)).fetchone()
            if row:
                fid = row["id"]
                report["file_records_reused"] += 1
            elif check_only:
                report["errors"].append(f"缺 file_record（heritage {hid}）")
                continue
            else:
                cur = con.execute(
                    "INSERT INTO file_record (filename, stored_name, path, size, "
                    "mime_type, sha256, source, created_at) VALUES (?,?,?,?,?,?,?,?)",
                    (cov.get("filename", stored), stored, f"heritage/{stored}",
                     int(cov.get("size", src.stat().st_size)),
                     cov.get("mime_type", "image/jpeg"),
                     cov.get("sha256", sha256_file(src)),
                     "heritage_seed", now_cn()))
                fid = cur.lastrowid
                report["file_records_created"] += 1

            # 来源记录 + 许可记录（关联恢复的关键：封面接口要求三表 JOIN 齐全）
            src_rec = next((s for s in manifest.get("sources", [])
                            if int(s["heritage_id"]) == hid), None)
            lic = next((l for l in manifest.get("licenses", [])
                        if int(l["heritage_id"]) == hid), None)
            if not src_rec or not lic:
                report["errors"].append(f"缺来源或许可数据（heritage {hid}）")
                continue

            srow = con.execute(
                "SELECT id FROM heritage_source_record WHERE heritage_id=? AND url=?",
                (hid, src_rec["url"])).fetchone()
            if srow:
                sid = srow["id"]
            elif check_only:
                report["errors"].append(f"缺 source_record（heritage {hid}）")
                continue
            else:
                sid = con.execute(
                    "INSERT INTO heritage_source_record (heritage_id, title, publisher, "
                    "url, source_type, accessed_at, notes, created_by, created_at) "
                    "VALUES (?,?,?,?,?,?,?,?,?)",
                    (hid, src_rec["title"], src_rec["publisher"], src_rec["url"],
                     src_rec["source_type"], src_rec.get("accessed_at"), src_rec.get("notes"),
                     created_by, now_cn())).lastrowid

            lrow = con.execute(
                "SELECT id FROM heritage_image_license WHERE heritage_id=? AND file_id=?",
                (hid, fid)).fetchone()
            if not lrow and not check_only:
                con.execute(
                    "INSERT INTO heritage_image_license (heritage_id, file_id, source_record_id, "
                    "license_status, license_name, evidence_note, attribution, reviewed_at, "
                    "created_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?,?)",
                    (hid, fid, sid, lic.get("license_status", "authorized"),
                     lic["license_name"], lic["evidence_note"], lic.get("attribution"),
                     lic.get("reviewed_at"), now_cn(), now_cn()))
            elif not lrow and check_only:
                report["errors"].append(f"缺 image_license（heritage {hid}）")
                continue

            if not check_only:
                con.execute("UPDATE heritage SET cover_file_id=? WHERE id=? AND "
                            "(cover_file_id IS NULL OR cover_file_id<>?)", (fid, hid, fid))
            report["linked"] += 1
        if not check_only:
            con.commit()
    finally:
        con.close()
    return report


def verify(db_path: Path) -> dict:
    con = sqlite3.connect(str(db_path))
    con.row_factory = sqlite3.Row
    try:
        total = con.execute("SELECT count(*) c FROM heritage").fetchone()["c"]
        joined = con.execute(
            "SELECT count(*) c FROM heritage h "
            "JOIN file_record f ON f.id=h.cover_file_id "
            "JOIN heritage_image_license l ON l.heritage_id=h.id AND l.file_id=f.id "
            "JOIN heritage_source_record s ON s.id=l.source_record_id "
            "WHERE l.license_status='authorized' AND s.heritage_id=h.id "
            "AND TRIM(COALESCE(l.license_name,''))<>'' "
            "AND TRIM(COALESCE(l.evidence_note,''))<>'' "
            "AND f.mime_type='image/jpeg'").fetchone()["c"]
        rows = []
        for r in con.execute(
                "SELECT h.id, h.name, f.path, f.size FROM heritage h "
                "LEFT JOIN file_record f ON f.id=h.cover_file_id ORDER BY h.id"):
            p = Path(__import__("os").environ["HL_STATE"]) / "uploads" / (r["path"] or "")
            rows.append({"id": r["id"], "name": r["name"], "cover": r["path"],
                         "exists": bool(r["path"]) and p.is_file(),
                         "size": r["size"]})
        missing = [x for x in rows if not x["exists"]]
        return {"heritage_total": total, "covers_joined": joined,
                "items": rows, "missing": missing,
                "ok": total == 13 and joined == 13 and not missing}
    finally:
        con.close()


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="公开非遗数据与封面初始化（幂等）")
    ap.add_argument("--db", help="数据库路径，默认 data/app.db")
    ap.add_argument("--check", action="store_true", help="只读校验，不写文件")
    a = ap.parse_args(argv)
    db_path = Path(a.db) if a.db else APP_DIR / "data" / "app.db"
    manifest = json.loads(MANIFEST_PATH.read_text(encoding="utf-8"))

    out = {"db": str(db_path), "check_only": a.check}
    created_by = 0
    if not a.check:
        db_path.parent.mkdir(parents=True, exist_ok=True)
        ensure_schema(db_path)
        created_by = ensure_provenance_user(db_path)
        out["provenance_user_id"] = created_by
        out["seed"] = seed_heritage(db_path)
    elif not db_path.is_file():
        print(json.dumps({"ok": False, "error": "数据库不存在", "db": str(db_path)},
                         ensure_ascii=False, indent=1))
        return 1

    out["covers"] = import_covers(db_path, manifest, a.check, created_by)
    out["verify"] = verify(db_path)
    out["ok"] = bool(out["verify"]["ok"]) and not out["covers"]["errors"]
    print(json.dumps(out, ensure_ascii=False, indent=1))
    return 0 if out["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())