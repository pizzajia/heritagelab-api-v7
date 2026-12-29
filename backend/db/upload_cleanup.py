"""过期/已移除临时上传图片的清理工具（S12.1 / S12.1.1）。

默认只读预览，只有显式传入 --apply 才真正清理。

清理规则（严格）：
1. 候选记录分三类：
   - status = 'temporary' 且 expires_at <= 当前时间（已过期临时图片）；
   - status = 'deleted' 且磁盘文件仍存在（用户移除时磁盘删除失败留下的残留，S12.1.1 新增）；
   - status = 'expired' 且磁盘文件仍存在（上次清理失败留下的残留，S12.1.1 新增）；
2. 被任何 artwork.cover_file_id 引用的文件一律跳过（即使状态异常也不删除）；
3. 文件路径必须位于 uploads/temporary/ 下（resolve_temporary_path 校验）；
   uploads/heritage（正式非遗素材）、uploads/generated（AI 生成图片）绝不会被触碰；
4. 过期临时图片先在一个事务里把状态改为 expired（防止清理与作品发布并发冲突），
   再删除磁盘文件；已删除/已过期的残留只重试删除文件，不改回临时状态；
5. 磁盘删除失败时：记录清晰日志，过期临时图片恢复为 temporary，残留保留原状态，
   下次再次执行清理时会继续重试（不会永久残留）；
6. 文件已不存在时视为已完成清理。

命令行用法（项目根目录）：
    .\\.venv\\Scripts\\python.exe -m backend.db.upload_cleanup --db data\\app.db            # 只读预览
    .\\.venv\\Scripts\\python.exe -m backend.db.upload_cleanup --db data\\app.db --apply    # 执行清理
"""
import argparse
import logging
import sqlite3
import sys
from pathlib import Path

from backend import config
from backend.db import database, upload_schema
from backend.services import upload_service, upload_storage
from backend.utils import time_utils

logger = logging.getLogger(__name__)

STATUS_TEMPORARY = "temporary"
STATUS_EXPIRED = "expired"
STATUS_DELETED = "deleted"


class CleanupError(Exception):
    """清理无法执行（数据库未迁移、upload_record 结构异常等）。"""


def _resolve(db_path):
    return Path(db_path) if db_path is not None else Path(config.DB_PATH)


def _has_table(conn):
    """运行时轻量检查：upload_record 可用（表存在且必要字段完整）。"""
    return upload_schema.runtime_ready(conn)


def _is_referenced(conn, file_id):
    """文件是否被任何作品引用（复用删除接口的统一引用检查，包含已发布/隐藏等任何状态）。"""
    return upload_service.is_file_referenced(conn, file_id)


def _summary(result):
    return {
        "candidates": len(result["candidates"]),
        "cleaned": len(result["cleaned"]),
        "skipped": len(result["skipped"]),
        "failed": len(result["failed"]),
    }


def find_expired(db_path=None, moment=None):
    """只读扫描：返回可清理的候选记录与被跳过的记录（不修改任何数据）。"""
    path = _resolve(db_path)
    if not path.exists():
        raise CleanupError("数据库文件不存在")
    now_text = time_utils.format_datetime(moment)
    candidates = []
    skipped = []
    with database.get_connection(path) as conn:
        if not _has_table(conn):
            raise CleanupError("数据库尚未完成 S12.1 结构升级（upload_record 不可用）")
        rows = conn.execute(
            "SELECT u.file_id, u.owner_user_id, u.status, u.expires_at, f.path, f.size "
            "FROM upload_record u JOIN file_record f ON f.id = u.file_id "
            "WHERE (u.status = ? AND u.expires_at <= ?) OR u.status IN (?, ?) "
            "ORDER BY u.file_id",
            (STATUS_TEMPORARY, now_text, STATUS_DELETED, STATUS_EXPIRED)).fetchall()
        for row in rows:
            item = {
                "file_id": row["file_id"],
                "owner_user_id": row["owner_user_id"],
                "status": row["status"],
                "expires_at": row["expires_at"],
                "path": row["path"],
                "size": row["size"],
            }
            if _is_referenced(conn, row["file_id"]):
                item["reason"] = "referenced_by_artwork"
                skipped.append(item)
                continue
            try:
                target = upload_storage.resolve_temporary_path(row["path"])
            except upload_storage.UploadStorageError:
                item["reason"] = "unsafe_path"
                skipped.append(item)
                continue
            if row["status"] != STATUS_TEMPORARY and not target.exists():
                # 已删除/已过期且磁盘文件已不存在：视为已完成清理
                continue
            candidates.append(item)
    return {"now": now_text, "candidates": candidates, "skipped": skipped}


def cleanup(db_path=None, moment=None, apply_changes=False):
    """清理过期临时图片以及已删除/已过期但磁盘仍残留的临时文件。

    apply_changes=False（默认）：只读预览，不修改数据库与磁盘；
    apply_changes=True：对每个候选记录复核后清理磁盘文件。
    返回：{dry_run, now, candidates, skipped, cleaned, failed, summary}
    """
    preview = find_expired(db_path, moment)
    result = {
        "dry_run": not apply_changes,
        "now": preview["now"],
        "candidates": preview["candidates"],
        "skipped": preview["skipped"],
        "cleaned": [],
        "failed": [],
        "summary": {},
    }
    if not apply_changes:
        result["summary"] = _summary(result)
        return result

    path = _resolve(db_path)
    now_text = preview["now"]
    for item in preview["candidates"]:
        file_id = item["file_id"]
        item_status = item.get("status") or STATUS_TEMPORARY
        try:
            target = upload_storage.resolve_temporary_path(item["path"])
        except upload_storage.UploadStorageError:
            result["skipped"].append(dict(item, reason="unsafe_path"))
            continue

        # 第一步：在写事务里重新校验（防止与发布/删除并发冲突）
        previous_status = None
        try:
            with database.transaction(path, immediate=True) as conn:
                row = conn.execute(
                    "SELECT u.status, u.expires_at, f.path FROM upload_record u "
                    "JOIN file_record f ON f.id = u.file_id WHERE u.file_id = ?",
                    (file_id,)).fetchone()
                if row is None or row["status"] != item_status:
                    result["skipped"].append(dict(item, reason="status_changed"))
                    continue
                if row["status"] == STATUS_TEMPORARY and row["expires_at"] > now_text:
                    result["skipped"].append(dict(item, reason="not_expired"))
                    continue
                if _is_referenced(conn, file_id):
                    result["skipped"].append(dict(item, reason="referenced_by_artwork"))
                    continue
                try:
                    target = upload_storage.resolve_temporary_path(row["path"])
                except upload_storage.UploadStorageError:
                    result["skipped"].append(dict(item, reason="unsafe_path"))
                    continue
                if row["status"] == STATUS_TEMPORARY:
                    # 先标记 expired，阻止并发发布继续引用该临时图片
                    conn.execute(
                        "UPDATE upload_record SET status = ?, updated_at = ? WHERE file_id = ?",
                        (STATUS_EXPIRED, now_text, file_id))
                    previous_status = STATUS_TEMPORARY
                else:
                    # deleted / expired 残留：保持原状态，仅重试删除磁盘文件
                    previous_status = row["status"]
        except sqlite3.Error:
            logger.exception("清理上传记录失败（file_id=%s），状态未改变", file_id)
            result["failed"].append(dict(item, reason="database_error"))
            continue

        # 第二步：删除磁盘文件；失败时保留可重试状态，便于下次再次清理
        try:
            if target.exists():
                target.unlink()
        except OSError:
            logger.exception(
                "上传文件删除失败（file_id=%s, status=%s），保留状态等待下次重试",
                file_id, previous_status)
            if previous_status == STATUS_TEMPORARY:
                try:
                    with database.transaction(path, immediate=True) as conn:
                        conn.execute(
                            "UPDATE upload_record SET status = ?, updated_at = ? "
                            "WHERE file_id = ? AND status = ?",
                            (STATUS_TEMPORARY, now_text, file_id, STATUS_EXPIRED))
                except sqlite3.Error:
                    logger.exception("恢复 upload_record 状态失败（file_id=%s）", file_id)
            result["failed"].append(dict(item, reason="file_delete_failed"))
            continue

        result["cleaned"].append({
            "file_id": file_id, "path": item["path"], "status": item_status,
        })
    result["summary"] = _summary(result)
    return result


def format_report(result):
    dry_run = result["dry_run"]
    lines = [
        "=" * 52,
        "S12.1 过期临时上传图片清理" + ("（只读预览）" if dry_run else "（已执行清理）"),
        "=" * 52,
        "检查时间：%s" % result["now"],
        "可清理数量：%d" % len(result["candidates"]),
        "已跳过数量：%d" % len(result["skipped"]),
        "成功数量：%d" % (0 if dry_run else len(result["cleaned"])),
        "失败数量：%d" % (0 if dry_run else len(result["failed"])),
    ]
    for item in result["candidates"]:
        lines.append("  [候选] file_id=%s owner=%s status=%s expires_at=%s size=%s"
                     % (item["file_id"], item["owner_user_id"], item.get("status", STATUS_TEMPORARY),
                        item["expires_at"], item["size"]))
    for item in result["skipped"]:
        lines.append("  [跳过] file_id=%s 原因=%s" % (item["file_id"], item.get("reason")))
    if not dry_run:
        lines.append("已清理数量：%d" % len(result["cleaned"]))
        lines.append("清理失败数量：%d" % len(result["failed"]))
        for item in result["cleaned"]:
            lines.append("  [已清理] file_id=%s" % item["file_id"])
        for item in result["failed"]:
            lines.append("  [失败] file_id=%s 原因=%s" % (item["file_id"], item.get("reason")))
    else:
        lines.append("提示：本次为只读预览，未删除任何文件；确认无误后加 --apply 执行清理。")
    return "\n".join(lines)


def main(argv=None):
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    parser = argparse.ArgumentParser(description="清理过期的临时上传图片（默认只读预览）")
    parser.add_argument("--db", default=None, help="数据库路径，默认 data/app.db")
    parser.add_argument("--apply", action="store_true", help="执行清理（不加则只读预览）")
    args = parser.parse_args(argv)
    try:
        result = cleanup(args.db, apply_changes=args.apply)
    except CleanupError as exc:
        print("清理失败：%s" % exc)
        return 1
    except Exception as exc:
        print("清理执行失败：%s" % exc)
        return 1
    print(format_report(result))
    return 0


if __name__ == "__main__":
    sys.exit(main())
