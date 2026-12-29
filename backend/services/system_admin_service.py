"""S12.7 文件与系统管理后台服务（清理预览/确认执行、孤立文件只读、备份列表/创建校验）。

边界（计划书 v1.4.7 3.11 / S12.7）：
- 清理只复用 `upload_cleanup` 与作品引用保护，不触碰 uploads/heritage、generated、works；
- 预览只读；执行必须携带“最新预览凭证”与显式二次确认，执行时重新生成预览比对摘要，
  且 `upload_cleanup.cleanup` 内部会在每个文件的写事务里再次复核状态、过期时间与作品引用；
- 孤立文件（未登记展示副本、已发布但残留的临时文件）只读预览，不返回绝对路径，不提供删除；
- 备份只列出受控备份目录、手动创建并校验，不提供在线恢复、不修改源数据库；
- 所有写操作在事务内复核管理员会话，成功/失败都写脱敏审计；不返回密钥、令牌或服务器绝对路径。
"""
import hashlib
import json
import logging
import os
import secrets
import sqlite3
import threading
import time
from datetime import datetime
from pathlib import Path

from backend import config
from backend.db import (
    admin_schema,
    artwork_schema,
    database,
    heritage_schema,
    migrate_v13,
    submission_schema,
    upload_cleanup,
)
from backend.services import artwork_storage, session_service
from backend.services.session_service import SessionError
from backend.utils import time_utils

logger = logging.getLogger(__name__)

BACKUPS_DIR_NAME = "backups"
BACKUP_PREFIX = "app_manual_"
BACKUP_SUFFIX = ".db"
MAX_BACKUP_LIST = 200
PREVIEW_TOKEN_PREFIX = "cp_"
PREVIEW_TTL_SECONDS = 300
MAX_PREVIEW_ENTRIES = 200

CLEANUP_ACTION = "file.cleanup"
BACKUP_ACTION = "system.backup.create"
CLEANUP_TARGET_TYPE = "file"
CLEANUP_TARGET_ID = "cleanup"
BACKUP_TARGET_TYPE = "system"
BACKUP_TARGET_ID = "backup"
CLEANUP_REASON = "管理员确认执行过期临时文件清理"
BACKUP_REASON = "管理员手动创建并校验数据库备份"

# 仅测试可替换：单调时钟与屏障钩子（默认无操作）
_clock = time.monotonic
_before_audit_hook = lambda: None
_after_backup_hook = lambda: None

_preview_lock = threading.Lock()
_preview_store = {}


class SystemAdminError(Exception):
    """文件与系统管理业务错误；failure_code 用于脱敏失败审计。"""

    def __init__(self, code: int, message: str, failure_code: str, data=None):
        super().__init__(message)
        self.code = code
        self.message = message
        self.failure_code = failure_code
        self.data = data
        self.failure_audited = False


def ensure_v15_ready(db_path=None) -> dict:
    """检查数据库是否严格就绪的 v15；否则返回 503/50312。"""
    info = artwork_schema.inspect_database(db_path)
    if (not info.get("db_exists") or not info.get("runtime_ready")
            or info.get("status") not in (
                artwork_schema.STATUS_V15_READY_RECORDED,
                artwork_schema.STATUS_V15_READY_UNRECORDED,
                artwork_schema.STATUS_V15_READY_V16)):
        raise SystemAdminError(
            50312, "文件与系统管理功能尚未启用，请先完成数据库升级", "schema_not_ready")
    return info


def _backups_dir() -> Path:
    return Path(config.DATA_DIR) / BACKUPS_DIR_NAME


def _audit_detail_json(detail: dict) -> str:
    text = json.dumps(detail, ensure_ascii=False, separators=(",", ":"))
    if len(text) > 2000:
        raise RuntimeError("audit_detail_too_long")
    return text


def _insert_audit(conn, admin_user_id: int, action_type: str, target_type: str,
                  target_id: str, reason: str, result: str, detail: dict,
                  request_id: str, created_at: str) -> int:
    cursor = conn.execute(
        "INSERT INTO admin_audit_log "
        "(admin_user_id, action_type, target_type, target_id, reason, "
        " result, request_id, detail_json, created_at) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (admin_user_id, action_type, target_type, target_id, reason, result,
         request_id, _audit_detail_json(detail), created_at))
    return cursor.lastrowid


def _write_failure_audit(admin_user_id: int, action_type: str, target_type: str,
                         target_id: str, error_code: int, failure_code: str,
                         request_id: str, db_path=None) -> None:
    detail = {"error_code": error_code, "failure_code": failure_code}
    try:
        with database.transaction(db_path, immediate=True) as conn:
            _insert_audit(
                conn, admin_user_id, action_type, target_type, target_id,
                None, "failed", detail, request_id, time_utils.format_datetime())
    except Exception as exc:
        print("[文件与系统后台] 失败审计写入失败：" + type(exc).__name__)


def record_failure_audit(admin_user_id: int, action_type: str, target_type: str,
                         target_id: str, exc: SystemAdminError,
                         request_id: str, db_path=None) -> None:
    if getattr(exc, "failure_audited", False):
        return
    _write_failure_audit(admin_user_id, action_type, target_type, target_id,
                         exc.code, exc.failure_code, request_id, db_path)
    try:
        exc.failure_audited = True
    except Exception:
        pass


# ---------------------------------------------------------------------------
# 清理预览与执行
# ---------------------------------------------------------------------------

def _relative_safe_path(rel_path) -> str:
    """仅接受相对路径形式（不含盘符、反斜杠、绝对路径或 ..），否则返回空串。"""
    if not isinstance(rel_path, str) or not rel_path:
        return ""
    if ("\\" in rel_path or ":" in rel_path or rel_path.startswith("/")
            or "\x00" in rel_path):
        return ""
    parts = rel_path.split("/")
    if any(part in ("", ".", "..") for part in parts):
        return ""
    return rel_path


def _preview_digest(candidates, skipped) -> str:
    """对预览结果做稳定摘要，用于判断执行前文件状态是否发生变化。"""
    rows = []
    for item in candidates:
        rows.append([
            "candidate", item.get("file_id"), item.get("status"),
            item.get("expires_at"), item.get("path"), item.get("size"),
        ])
    for item in skipped:
        rows.append([
            "skipped", item.get("file_id"), item.get("status"),
            item.get("expires_at"), item.get("path"), item.get("size"),
            item.get("reason"),
        ])
    rows.sort(key=lambda row: json.dumps(row, ensure_ascii=False))
    digest = hashlib.sha256()
    digest.update(json.dumps(rows, ensure_ascii=False, sort_keys=True).encode("utf-8"))
    return digest.hexdigest()


def _sanitize_cleanup_item(item: dict) -> dict:
    safe_path = _relative_safe_path(item.get("path"))
    out = {
        "file_id": item.get("file_id"),
        "status": item.get("status"),
        "expires_at": item.get("expires_at"),
        "size": item.get("size"),
        "path": safe_path or "（路径异常已隐藏）",
    }
    if item.get("reason"):
        out["reason"] = item["reason"]
    return out


def _prune_preview_store_locked(now: float) -> None:
    expired = [key for key, value in _preview_store.items()
               if value["expires_mono"] <= now]
    for key in expired:
        _preview_store.pop(key, None)
    if len(_preview_store) > MAX_PREVIEW_ENTRIES:
        ordered = sorted(_preview_store.items(),
                         key=lambda pair: pair[1]["expires_mono"])
        for key, _ in ordered[:len(_preview_store) - MAX_PREVIEW_ENTRIES]:
            _preview_store.pop(key, None)


def _reset_preview_store() -> None:
    """仅测试使用：清空内存中的预览凭证。"""
    with _preview_lock:
        _preview_store.clear()


def _build_preview(db_path=None) -> dict:
    preview = upload_cleanup.find_expired(db_path)
    candidates = [_sanitize_cleanup_item(item) for item in preview["candidates"]]
    skipped = [_sanitize_cleanup_item(item) for item in preview["skipped"]]
    digest = _preview_digest(preview["candidates"], preview["skipped"])
    return {
        "now": preview["now"],
        "candidates": candidates,
        "skipped": skipped,
        "digest": digest,
        "summary": {
            "candidates": len(candidates),
            "skipped": len(skipped),
        },
    }


def get_cleanup_preview(admin_user_id: int, db_path=None) -> dict:
    """只读预览过期临时文件清理，并签发一次性预览凭证（不修改数据库与磁盘）。"""
    try:
        built = _build_preview(db_path)
    except upload_cleanup.CleanupError as exc:
        raise SystemAdminError(50312, str(exc), "cleanup_unavailable")
    except sqlite3.Error as exc:
        logger.warning("清理预览读取数据库失败：%s", exc.__class__.__name__)
        raise SystemAdminError(50001, "清理预览失败，请稍后重试", "database_error")

    now_mono = _clock()
    token = PREVIEW_TOKEN_PREFIX + secrets.token_urlsafe(24)
    with _preview_lock:
        _prune_preview_store_locked(now_mono)
        _preview_store[token] = {
            "admin_user_id": admin_user_id,
            "digest": built["digest"],
            "expires_mono": now_mono + PREVIEW_TTL_SECONDS,
        }
    return {
        "generated_at": time_utils.format_datetime(),
        "now": built["now"],
        "dry_run": True,
        "read_only": True,
        "preview_token": token,
        "preview_expires_in": PREVIEW_TTL_SECONDS,
        "candidates": built["candidates"],
        "skipped": built["skipped"],
        "summary": {
            "candidates": built["summary"]["candidates"],
            "skipped": built["summary"]["skipped"],
            "cleaned": 0,
            "failed": 0,
        },
    }


def _consume_preview_token(admin_user_id: int, token) -> dict:
    if not isinstance(token, str) or not token.startswith(PREVIEW_TOKEN_PREFIX):
        raise SystemAdminError(40902, "预览凭证无效，请重新预览", "preview_invalid")
    now_mono = _clock()
    with _preview_lock:
        entry = _preview_store.pop(token, None)
        _prune_preview_store_locked(now_mono)
    if entry is None:
        raise SystemAdminError(40902, "预览凭证已失效或已使用，请重新预览", "preview_invalid")
    if entry["admin_user_id"] != admin_user_id:
        raise SystemAdminError(40902, "预览凭证与当前管理员不匹配，请重新预览", "preview_invalid")
    if entry["expires_mono"] <= now_mono:
        raise SystemAdminError(40902, "预览结果已过期，请重新预览", "preview_expired")
    return entry


def execute_cleanup(admin, token: str, preview_token: str, request_id: str,
                    db_path=None) -> dict:
    """执行清理：消费最新预览凭证 → 重新预览比对 → 逐文件复核清理 → 事务内审计。"""
    try:
        entry = _consume_preview_token(admin.user_id, preview_token)
        current = _build_preview(db_path)
        if current["digest"] != entry["digest"]:
            raise SystemAdminError(
                40902, "文件状态已变化，请重新预览后再确认", "preview_stale")
    except SystemAdminError as exc:
        _write_failure_audit(
            admin.user_id, CLEANUP_ACTION, CLEANUP_TARGET_TYPE, CLEANUP_TARGET_ID,
            exc.code, exc.failure_code, request_id, db_path)
        exc.failure_audited = True
        raise
    except upload_cleanup.CleanupError as exc:
        wrapped = SystemAdminError(50312, str(exc), "cleanup_unavailable")
        _write_failure_audit(
            admin.user_id, CLEANUP_ACTION, CLEANUP_TARGET_TYPE, CLEANUP_TARGET_ID,
            wrapped.code, wrapped.failure_code, request_id, db_path)
        wrapped.failure_audited = True
        raise wrapped
    except sqlite3.Error as exc:
        logger.warning("清理执行前复核失败：%s", exc.__class__.__name__)
        wrapped = SystemAdminError(50001, "清理执行失败，请稍后重试", "database_error")
        _write_failure_audit(
            admin.user_id, CLEANUP_ACTION, CLEANUP_TARGET_TYPE, CLEANUP_TARGET_ID,
            wrapped.code, wrapped.failure_code, request_id, db_path)
        wrapped.failure_audited = True
        raise wrapped

    try:
        # 测试屏障：预览校验通过后、实际清理前
        _before_audit_hook()
        result = upload_cleanup.cleanup(db_path, apply_changes=True)
    except upload_cleanup.CleanupError as exc:
        wrapped = SystemAdminError(50312, str(exc), "cleanup_unavailable")
        _write_failure_audit(
            admin.user_id, CLEANUP_ACTION, CLEANUP_TARGET_TYPE, CLEANUP_TARGET_ID,
            wrapped.code, wrapped.failure_code, request_id, db_path)
        wrapped.failure_audited = True
        raise wrapped
    except Exception as exc:
        logger.warning("清理执行失败：%s", exc.__class__.__name__)
        wrapped = SystemAdminError(50001, "清理执行失败，请稍后重试", "cleanup_failed")
        _write_failure_audit(
            admin.user_id, CLEANUP_ACTION, CLEANUP_TARGET_TYPE, CLEANUP_TARGET_ID,
            wrapped.code, wrapped.failure_code, request_id, db_path)
        wrapped.failure_audited = True
        raise wrapped

    summary = result["summary"]
    detail = {
        "preview_digest": entry["digest"],
        "candidates": int(summary["candidates"]),
        "cleaned": int(summary["cleaned"]),
        "skipped": int(summary["skipped"]),
        "failed": int(summary["failed"]),
    }
    try:
        with database.transaction(db_path, immediate=True) as conn:
            current_admin = session_service.validate_admin_session(
                token, connection=conn, touch=False)
            if (current_admin["session_id"] != admin.session_id
                    or current_admin["token_hash"] != admin.token_hash):
                raise SessionError(40102, "登录会话已失效，请重新登录")
            now = time_utils.now_cn()
            now_text = time_utils.format_datetime(now)
            audit_id = _insert_audit(
                conn, admin.user_id, CLEANUP_ACTION, CLEANUP_TARGET_TYPE,
                CLEANUP_TARGET_ID, CLEANUP_REASON, "success", detail,
                request_id, now_text)
            audit_row = conn.execute(
                "SELECT admin_user_id, action_type, target_type, target_id, reason, "
                "       result, request_id, detail_json "
                "FROM admin_audit_log WHERE id = ?", (audit_id,)).fetchone()
            if (audit_row is None or audit_row["admin_user_id"] != admin.user_id
                    or audit_row["action_type"] != CLEANUP_ACTION
                    or audit_row["target_type"] != CLEANUP_TARGET_TYPE
                    or audit_row["target_id"] != CLEANUP_TARGET_ID
                    or audit_row["reason"] != CLEANUP_REASON
                    or audit_row["result"] != "success"
                    or audit_row["request_id"] != request_id
                    or audit_row["detail_json"] != _audit_detail_json(detail)):
                raise RuntimeError("audit_verify_failed")
            actor_row = conn.execute(
                'SELECT role, status FROM "user" WHERE id = ?',
                (admin.user_id,)).fetchone()
            if (actor_row is None or actor_row["role"] != "admin"
                    or actor_row["status"] != "active"):
                raise RuntimeError("actor_verify_failed")
            session_service.touch_admin_session_in_transaction(
                conn, admin.session_id, admin.token_hash, now)
    except SessionError:
        raise
    except Exception as exc:
        logger.warning("清理成功审计写入失败：%s", exc.__class__.__name__)
        wrapped = SystemAdminError(
            50001, "清理已完成但审计记录失败，请核对操作日志", "audit_failed")
        raise wrapped

    return {
        "dry_run": False,
        "now": result["now"],
        "summary": {
            "candidates": int(summary["candidates"]),
            "cleaned": int(summary["cleaned"]),
            "skipped": int(summary["skipped"]),
            "failed": int(summary["failed"]),
        },
        "cleaned": [_sanitize_cleanup_item(item) for item in result["cleaned"]],
        "skipped": [_sanitize_cleanup_item(item) for item in result["skipped"]],
        "failed": [_sanitize_cleanup_item(item) for item in result["failed"]],
        "audit_id": audit_id,
    }


# ---------------------------------------------------------------------------
# 孤立文件只读预览
# ---------------------------------------------------------------------------

def get_orphans(db_path=None) -> dict:
    """只读预览孤立展示副本与已发布临时文件残留；不返回绝对路径、不删除。"""
    try:
        works = artwork_storage.find_unreferenced_work_files(db_path)
        residuals = artwork_storage.find_published_upload_residuals(db_path)
    except sqlite3.Error as exc:
        logger.warning("孤立文件预览读取数据库失败：%s", exc.__class__.__name__)
        raise SystemAdminError(50001, "孤立文件预览失败，请稍后重试", "database_error")

    work_items = []
    for item in works["items"]:
        safe_path = _relative_safe_path(item.get("path"))
        if not safe_path:
            continue
        work_items.append({
            "path": safe_path,
            "size": item.get("size"),
            "modified_at": item.get("modified_at"),
        })
    residual_items = []
    for item in residuals["items"]:
        safe_path = _relative_safe_path(item.get("path"))
        if not safe_path:
            continue
        residual_items.append({
            "file_id": item.get("file_id"),
            "status": item.get("status"),
            "path": safe_path,
        })
    return {
        "generated_at": time_utils.format_datetime(),
        "read_only": True,
        "work_files": {
            "checked": bool(works.get("checked")),
            "total": len(work_items),
            "items": work_items,
        },
        "published_upload_residuals": {
            "checked": bool(residuals.get("checked")),
            "total": len(residual_items),
            "items": residual_items,
        },
        "total": len(work_items) + len(residual_items),
    }


# ---------------------------------------------------------------------------
# 备份列表、创建与校验
# ---------------------------------------------------------------------------

def _file_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _safe_backup_name(name: str) -> bool:
    if not isinstance(name, str) or not name or len(name) > 120:
        return False
    if name in (".", "..") or "/" in name or "\\" in name or ":" in name:
        return False
    return not any(ord(ch) < 32 or ord(ch) == 127 for ch in name)


# S12 之前项目仅有 9 张基础业务表（无 upload_record / schema_migration）
LEGACY_BACKUP_TABLES = frozenset(admin_schema.REQUIRED_V12_TABLES) - {"upload_record"}
V15_COLUMN_NAMES = frozenset(
    item[0] for item in artwork_schema.EXPECTED_ARTWORK_COLUMNS_V15
) - frozenset(item[0] for item in artwork_schema.EXPECTED_ARTWORK_COLUMNS_V14)


def _backup_table_names(conn):
    return {
        row[0] for row in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' "
            "AND name NOT LIKE 'sqlite_%'")
    }


def _backup_column_names(conn, table):
    try:
        rows = conn.execute(
            "PRAGMA table_info(\"%s\")" % table.replace('"', '""')).fetchall()
    except sqlite3.Error:
        return set()
    return {row[1] for row in rows}


def _backup_object_markers(conn, tables):
    """按实际存在的表、字段与索引判断各版本迁移对象是否出现。

    旧版本结构校验器只检查自己认识的版本，不能发现更高版本残留对象；
    先找出实际存在的最高迁移对象，再只接受该版本严格校验通过的结果，
    才能拒绝“v12 库夹带 v14 残缺表”之类的混合结构。
    """
    index_names = {
        row[0] for row in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='index'")
    }
    artwork_columns = _backup_column_names(conn, "artwork")
    user_columns = _backup_column_names(conn, "user")
    has_version_rows = False
    if admin_schema.MIGRATION_TABLE in tables:
        try:
            has_version_rows = conn.execute(
                "SELECT COUNT(*) FROM schema_migration").fetchone()[0] > 0
        except sqlite3.Error:
            # 版本表存在但无法读取，按存在版本对象处理，后续校验会拒绝
            has_version_rows = True
    v16 = (
        any(table in tables for table in submission_schema.V16_TABLES)
        or bool(set(submission_schema.EXPECTED_V16_INDEXES) & index_names)
    )
    v15 = (
        "artwork_review_log" in tables
        or bool(V15_COLUMN_NAMES & artwork_columns)
        or bool(set(artwork_schema.EXPECTED_V15_INDEXES) & index_names)
    )
    v14 = (
        any(table in tables for table in heritage_schema.V14_TABLES)
        or bool(set(heritage_schema.EXPECTED_V14_INDEXES) & index_names)
    )
    v13 = (
        "admin_audit_log" in tables
        or "role" in user_columns
        or bool(set(admin_schema.EXPECTED_AUDIT_INDEXES) & index_names)
    )
    v12 = (
        "upload_record" in tables
        or has_version_rows
        or bool(set(admin_schema.EXPECTED_BUSINESS_INDEXES.get("upload_record", {}))
                & index_names)
    )
    return tables, v16, v15, v14, v13, v12


def _is_legacy_project_backup(conn, tables):
    """用已有基础业务表检查逻辑识别 S12 之前的 9 表合法历史备份。"""
    business_tables = set(tables) - {admin_schema.MIGRATION_TABLE}
    if business_tables != set(LEGACY_BACKUP_TABLES):
        return False
    if admin_schema.MIGRATION_TABLE in tables:
        try:
            count = conn.execute(
                "SELECT COUNT(*) FROM schema_migration").fetchone()[0]
        except sqlite3.Error:
            return False
        if count:
            return False
    try:
        user_rows = admin_schema._column_rows(conn, "user")
    except sqlite3.Error:
        return False
    if tuple(user_rows) != admin_schema.EXPECTED_USER_COLUMNS_V12:
        return False
    if not admin_schema._unique_constraint_ok(conn, "user", ("username",)):
        return False
    if admin_schema._foreign_key_issues_for_table(conn, "user", {}):
        return False
    try:
        base_info = admin_schema._inspect_base_business_tables(conn, set(tables))
    except sqlite3.Error:
        return False
    return not (base_info["structure_issues"] or base_info["constraint_issues"]
                or base_info["index_conflicts"])


def _recognize_backup_structure(conn):
    """复用项目既有结构识别逻辑，判断备份是否为本项目数据库。

    返回 (是否识别成功, 识别出的版本号或 None, 说明)。按实际存在的
    最高版本迁移对象选择对应校验器；只有文件完整且该版本严格校验通过，
    才视为有效备份，混合或不完整结构一律拒绝。
    """
    try:
        tables = _backup_table_names(conn)
        tables, has_v16, has_v15, has_v14, has_v13, has_v12 = _backup_object_markers(
            conn, tables)
    except sqlite3.Error:
        return False, None, "无法读取数据库结构"

    if has_v16:
        try:
            submission_info = submission_schema.inspect_connection(conn)
        except Exception:
            return False, None, "无法完成 v16 结构检查"
        if submission_info.get("status") in (
                submission_schema.STATUS_V16_READY_RECORDED,
                submission_schema.STATUS_V16_READY_UNRECORDED):
            return True, 16, ""
        return False, None, "检测到 v16 相关对象，但结构不完整、混合或版本不匹配"

    if has_v15:
        try:
            artwork_info = artwork_schema.inspect_connection(conn)
        except Exception:
            return False, None, "无法完成 v15 结构检查"
        if artwork_info.get("status") in (
                artwork_schema.STATUS_V15_READY_RECORDED,
                artwork_schema.STATUS_V15_READY_UNRECORDED):
            return True, 15, ""
        return False, None, "检测到 v15 相关对象，但结构不完整、混合或版本不匹配"

    if has_v14:
        try:
            artwork_info = artwork_schema.inspect_connection(conn)
        except Exception:
            return False, None, "无法完成 v14 结构检查"
        if artwork_info.get("status") == artwork_schema.STATUS_V14_READY:
            return True, 14, ""
        return False, None, "检测到 v14 相关对象，但结构不完整、混合或版本不匹配"

    if has_v13:
        try:
            heritage_info = heritage_schema.inspect_connection(conn)
        except Exception:
            return False, None, "无法完成 v13 结构检查"
        if heritage_info.get("status") == heritage_schema.STATUS_V13_READY:
            return True, 13, ""
        return False, None, "检测到 v13 相关对象，但结构不完整、混合或版本不匹配"

    if has_v12:
        try:
            admin_info = admin_schema.inspect_connection(conn)
        except Exception:
            return False, None, "无法完成 v12 结构检查"
        if (admin_info.get("base_structure") == "v12"
                and admin_info.get("status") in (
                    admin_schema.STATUS_NOT_MIGRATED_RECORDED,
                    admin_schema.STATUS_NOT_MIGRATED_UNRECORDED)):
            return True, 12, ""
        return False, None, "检测到 v12 相关对象，但结构不完整、混合或版本不匹配"

    if _is_legacy_project_backup(conn, tables):
        return True, None, "校验通过（S12 前基础结构）"
    return False, None, "文件完整，但不是本项目支持的数据库结构（仅支持 S12 前基础结构及 v12—v16 备份）"


def _verify_backup_file(path: Path) -> dict:
    """只读校验单个备份文件：文件完整性、外键与项目结构版本。"""
    result = {
        "integrity_ok": False,
        "foreign_key_ok": False,
        "valid": False,
        "schema_version": None,
        "verify_message": "校验失败",
    }
    conn = None
    try:
        conn = migrate_v13._open_readonly(path)
        integrity = conn.execute("PRAGMA integrity_check").fetchone()[0]
        result["integrity_ok"] = (integrity == "ok")
        fk_rows = conn.execute("PRAGMA foreign_key_check").fetchall()
        result["foreign_key_ok"] = (len(fk_rows) == 0)
        if not result["integrity_ok"]:
            result["verify_message"] = "完整性检查未通过"
        elif not result["foreign_key_ok"]:
            result["verify_message"] = "外键检查未通过"
        else:
            recognized, schema_version, message = _recognize_backup_structure(conn)
            if not recognized:
                result["verify_message"] = message
            else:
                # 结构识别优先于版本记录：合法历史备份即使没有版本记录也能识别
                if schema_version is not None:
                    result["schema_version"] = schema_version
                result["valid"] = True
                result["verify_message"] = message or "校验通过"
    except Exception as exc:
        result["verify_message"] = "无法只读打开备份文件（%s）" % type(exc).__name__
    finally:
        if conn is not None:
            try:
                conn.close()
            except sqlite3.Error:
                pass
    return result


def list_backups(db_path=None) -> dict:
    """列出受控备份目录中的数据库备份、大小、时间与只读校验结果。"""
    folder = _backups_dir()
    items = []
    if folder.exists() and folder.is_dir():
        try:
            raw_entries = list(folder.iterdir())
        except OSError:
            raw_entries = []
        # 先过滤出合法候选（普通 .db 文件且名称安全），再按修改时间取最新 200 项，
        # 避免先按文件名截断导致最新备份被遗漏；昂贵校验只对选中的条目执行。
        candidates = []
        for path in raw_entries:
            try:
                if path.is_symlink() or not path.is_file():
                    continue
            except OSError:
                continue
            name = path.name
            if not _safe_backup_name(name) or not name.endswith(BACKUP_SUFFIX):
                continue
            try:
                stat = path.stat()
            except OSError:
                continue
            candidates.append((stat.st_mtime, name, path, stat))
        candidates.sort(key=lambda item: (item[0], item[1]), reverse=True)
        for _mtime, name, path, stat in candidates[:MAX_BACKUP_LIST]:
            try:
                sha256 = _file_sha256(path)
            except OSError:
                continue
            verify = _verify_backup_file(path)
            items.append({
                "name": name,
                "size": stat.st_size,
                "modified_at": datetime.fromtimestamp(stat.st_mtime).strftime(
                    "%Y-%m-%d %H:%M:%S"),
                "sha256": sha256,
                "integrity_ok": verify["integrity_ok"],
                "foreign_key_ok": verify["foreign_key_ok"],
                "valid": verify["valid"],
                "schema_version": verify["schema_version"],
                "verify_message": verify["verify_message"],
            })
    return {
        "generated_at": time_utils.format_datetime(),
        "backup_dir": "data/" + BACKUPS_DIR_NAME,
        "read_only": True,
        "total": len(items),
        "items": items,
    }


def _create_backup_file(source_path: Path) -> dict:
    """使用 SQLite 在线备份 API 创建新备份，并校验完整性、外键与逻辑快照一致。"""
    src = migrate_v13._open_readonly(source_path)
    target = None
    try:
        try:
            src.execute("BEGIN")
        except sqlite3.Error:
            raise SystemAdminError(50001, "无法读取当前数据库快照", "backup_failed")
        source_snapshot = migrate_v13._snapshot_info(src)

        target_dir = _backups_dir()
        try:
            target_dir.mkdir(parents=True, exist_ok=True)
            target_dir = target_dir.resolve()
        except OSError:
            raise SystemAdminError(50001, "备份目录不可写", "backup_failed")
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        for _ in range(50):
            suffix = "%06d" % secrets.randbelow(1000000)
            candidate = target_dir / (
                BACKUP_PREFIX + stamp + "_" + suffix + BACKUP_SUFFIX)
            if candidate.exists():
                continue
            try:
                with open(candidate, "xb"):
                    pass
                target = candidate
                break
            except FileExistsError:
                continue
            except OSError:
                raise SystemAdminError(50001, "无法创建备份文件", "backup_failed")
        if target is None:
            raise SystemAdminError(50001, "无法生成唯一的备份文件名", "backup_failed")

        try:
            dst = sqlite3.connect(str(target))
            try:
                migrate_v13._copy_backup(src, dst)
                check = dst.execute("PRAGMA integrity_check").fetchone()[0]
                if check != "ok":
                    raise SystemAdminError(50001, "备份校验失败：完整性检查未通过", "backup_verify_failed")
                if dst.execute("PRAGMA foreign_key_check").fetchall():
                    raise SystemAdminError(50001, "备份校验失败：外键检查未通过", "backup_verify_failed")
                backup_snapshot = migrate_v13._snapshot_info(dst)
                if backup_snapshot["full_digest"] != source_snapshot["full_digest"]:
                    raise SystemAdminError(50001, "备份校验失败：与当前数据库不一致", "backup_verify_failed")
                if backup_snapshot["counts"] != source_snapshot["counts"]:
                    raise SystemAdminError(50001, "备份校验失败：记录数量不一致", "backup_verify_failed")
            finally:
                dst.close()
        except SystemAdminError:
            _cleanup_backup_file(target)
            raise
        except Exception as exc:
            _cleanup_backup_file(target)
            logger.warning("创建备份失败：%s", exc.__class__.__name__)
            raise SystemAdminError(50001, "创建备份失败，请稍后重试", "backup_failed")
    finally:
        try:
            src.execute("COMMIT")
        except sqlite3.Error:
            pass
        src.close()

    return {
        "name": target.name,
        "size": target.stat().st_size,
        "sha256": _file_sha256(target),
        "modified_at": datetime.fromtimestamp(target.stat().st_mtime).strftime(
            "%Y-%m-%d %H:%M:%S"),
    }


def _cleanup_backup_file(target):
    if target is None:
        return
    try:
        target.unlink()
    except OSError:
        pass


def create_backup(admin, token: str, request_id: str, db_path=None) -> dict:
    """手动创建并校验当前数据库备份；成功后在同一事务内写成功审计。"""
    source_path = Path(db_path) if db_path is not None else Path(config.DB_PATH)
    if not source_path.exists():
        exc = SystemAdminError(50001, "当前数据库文件不存在，无法创建备份", "backup_failed")
        _write_failure_audit(admin.user_id, BACKUP_ACTION, BACKUP_TARGET_TYPE,
                             BACKUP_TARGET_ID, exc.code, exc.failure_code,
                             request_id, db_path)
        exc.failure_audited = True
        raise exc
    try:
        info = _create_backup_file(source_path)
    except SystemAdminError as exc:
        _write_failure_audit(admin.user_id, BACKUP_ACTION, BACKUP_TARGET_TYPE,
                             BACKUP_TARGET_ID, exc.code, exc.failure_code,
                             request_id, db_path)
        exc.failure_audited = True
        raise

    # 测试屏障：备份文件已生成，尚未写成功审计
    try:
        _after_backup_hook()
    except Exception as exc:
        _cleanup_backup_file(_backups_dir() / info["name"])
        logger.warning("备份创建后处理失败：%s", exc.__class__.__name__)
        wrapped = SystemAdminError(50001, "创建备份失败，请稍后重试", "backup_failed")
        _write_failure_audit(admin.user_id, BACKUP_ACTION, BACKUP_TARGET_TYPE,
                             BACKUP_TARGET_ID, wrapped.code, wrapped.failure_code,
                             request_id, db_path)
        wrapped.failure_audited = True
        raise wrapped

    detail = {
        "backup_name": info["name"],
        "backup_sha256": info["sha256"],
        "backup_size": info["size"],
    }
    target_file = _backups_dir() / info["name"]
    try:
        with database.transaction(db_path, immediate=True) as conn:
            current_admin = session_service.validate_admin_session(
                token, connection=conn, touch=False)
            if (current_admin["session_id"] != admin.session_id
                    or current_admin["token_hash"] != admin.token_hash):
                raise SessionError(40102, "登录会话已失效，请重新登录")
            now = time_utils.now_cn()
            now_text = time_utils.format_datetime(now)
            audit_id = _insert_audit(
                conn, admin.user_id, BACKUP_ACTION, BACKUP_TARGET_TYPE,
                BACKUP_TARGET_ID, BACKUP_REASON, "success", detail,
                request_id, now_text)
            audit_row = conn.execute(
                "SELECT admin_user_id, action_type, target_type, target_id, reason, "
                "       result, request_id, detail_json "
                "FROM admin_audit_log WHERE id = ?", (audit_id,)).fetchone()
            if (audit_row is None or audit_row["admin_user_id"] != admin.user_id
                    or audit_row["action_type"] != BACKUP_ACTION
                    or audit_row["target_type"] != BACKUP_TARGET_TYPE
                    or audit_row["target_id"] != BACKUP_TARGET_ID
                    or audit_row["reason"] != BACKUP_REASON
                    or audit_row["result"] != "success"
                    or audit_row["request_id"] != request_id
                    or audit_row["detail_json"] != _audit_detail_json(detail)):
                raise RuntimeError("audit_verify_failed")
            actor_row = conn.execute(
                'SELECT role, status FROM "user" WHERE id = ?',
                (admin.user_id,)).fetchone()
            if (actor_row is None or actor_row["role"] != "admin"
                    or actor_row["status"] != "active"):
                raise RuntimeError("actor_verify_failed")
            session_service.touch_admin_session_in_transaction(
                conn, admin.session_id, admin.token_hash, now)
    except SessionError:
        _cleanup_backup_file(target_file)
        raise
    except Exception as exc:
        _cleanup_backup_file(target_file)
        logger.warning("备份成功审计写入失败：%s", exc.__class__.__name__)
        wrapped = SystemAdminError(
            50001, "备份审计记录失败，本次备份已撤销", "audit_failed")
        _write_failure_audit(admin.user_id, BACKUP_ACTION, BACKUP_TARGET_TYPE,
                             BACKUP_TARGET_ID, wrapped.code, wrapped.failure_code,
                             request_id, db_path)
        wrapped.failure_audited = True
        raise wrapped

    backup_schema_version = 15
    backup_path = _backups_dir() / info["name"]
    try:
        verify_conn = sqlite3.connect(backup_path.as_uri() + "?mode=ro", uri=True)
        try:
            recognized, detected_version, _message = _recognize_backup_structure(verify_conn)
        finally:
            verify_conn.close()
        if recognized and detected_version in (12, 13, 14, 15, 16):
            backup_schema_version = detected_version
    except sqlite3.Error:
        pass
    return {
        "name": info["name"],
        "size": info["size"],
        "modified_at": info["modified_at"],
        "sha256": info["sha256"],
        "integrity_ok": True,
        "foreign_key_ok": True,
        "valid": True,
        "schema_version": backup_schema_version,
        "verify_message": "校验通过",
        "audit_id": audit_id,
    }
