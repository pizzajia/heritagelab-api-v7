"""S12.4 第四阶段：管理员后台业务查询与用户状态变更服务。

只读接口：概览、用户列表/详情、审计日志列表/详情。
写接口：用户禁用/恢复（单个 BEGIN IMMEDIATE 事务内完成会话复核、状态更新、
        会话撤销、成功审计、提交前复核与操作者 last_seen_at 条件更新）。

安全约定：
- 所有响应只返回字段白名单，不读取私人正文、提示词、密码、令牌、文件名或路径；
- 事务内失败（数据库异常）整体回滚，不写成功审计；
- 有真实管理员身份的业务保护失败（40401/40902）在主事务回滚后
  用独立短事务写 result='failed' 审计；失败审计写入失败不影响原业务错误；
- 不将身份未确认（会话复核失败）的操作归属给管理员。
"""
import json

from backend.db import database
from backend.services import session_service
from backend.utils import time_utils

# 仅测试可替换的屏障钩子：在请求级预检/参数校验之后、进入写事务复核之前调用（默认无操作）
_before_transaction_recheck_hook = lambda: None


class AdminServiceError(Exception):
    """管理员业务错误（接口层转换为统一 fail(code) 响应）。"""

    def __init__(self, code: int, message: str):
        super().__init__(message)
        self.code = code
        self.message = message


class AdminBusinessError(AdminServiceError):
    """已通过事务内身份复核后的业务失败，可写 failed 审计。"""

    def __init__(self, code: int, message: str, failure_code: str):
        super().__init__(code, message)
        self.failure_code = failure_code


def compute_user_permissions(target: dict, actor_user_id: int,
                             active_admin_count: int) -> dict:
    """计算详情页提示用 permissions（不是权限依据，最终由 PATCH 事务内判断）。"""
    is_self = target["id"] == actor_user_id
    can_restore = target["status"] == "disabled"
    reason = None
    if target["status"] == "disabled":
        can_disable = False
        reason = "already_disabled"
    elif is_self:
        can_disable = False
        reason = "self"
    elif (target["role"] == "admin" and target["status"] == "active"
          and active_admin_count <= 1):
        can_disable = False
        reason = "last_admin"
    else:
        can_disable = True
    permissions = {
        "can_disable": can_disable,
        "can_restore": can_restore,
        "is_self": is_self,
    }
    if not can_disable:
        permissions["reason_code"] = reason
    return permissions


def get_overview(db_path=None) -> dict:
    """只读聚合概览；只读取计数与 file_record.size，不读取任何私人内容列。"""
    now = time_utils.now_cn()
    now_text = time_utils.format_datetime(now)
    today = now_text[:10]
    with database.get_connection(db_path) as conn:
        users = conn.execute(
            'SELECT COUNT(*) AS total, '
            "COALESCE(SUM(CASE WHEN status = 'active' THEN 1 ELSE 0 END), 0) AS active, "
            "COALESCE(SUM(CASE WHEN status = 'disabled' THEN 1 ELSE 0 END), 0) AS disabled, "
            "COALESCE(SUM(CASE WHEN role = 'admin' THEN 1 ELSE 0 END), 0) AS admins, "
            "COALESCE(SUM(CASE WHEN role = 'admin' AND status = 'active' "
            "THEN 1 ELSE 0 END), 0) AS active_admins "
            'FROM "user"').fetchone()
        heritage_total = conn.execute(
            "SELECT COUNT(*) AS c FROM heritage").fetchone()["c"]

        artwork_total = conn.execute(
            "SELECT COUNT(*) AS c FROM artwork").fetchone()["c"]
        artwork_status = {key: 0 for key in
                          ("published", "pending_review", "rejected", "hidden")}
        for row in conn.execute(
                "SELECT status, COUNT(*) AS c FROM artwork GROUP BY status"):
            if row["status"] in artwork_status:
                artwork_status[row["status"]] = row["c"]
        artwork_source = {"upload": 0, "generated": 0}
        for row in conn.execute(
                "SELECT source, COUNT(*) AS c FROM artwork GROUP BY source"):
            if row["source"] in artwork_source:
                artwork_source[row["source"]] = row["c"]

        ai_total = conn.execute(
            "SELECT COUNT(*) AS c FROM ai_usage_log").fetchone()["c"]
        today_feature = {"chat": 0, "image": 0}
        for row in conn.execute(
                "SELECT feature_type, COUNT(*) AS c FROM ai_usage_log "
                "WHERE quota_date = ? GROUP BY feature_type", (today,)):
            if row["feature_type"] in today_feature:
                today_feature[row["feature_type"]] = row["c"]
        today_status = {key: 0 for key in
                        ("pending", "success", "failed", "unknown", "timeout", "rejected")}
        for row in conn.execute(
                "SELECT status, COUNT(*) AS c FROM ai_usage_log "
                "WHERE quota_date = ? GROUP BY status", (today,)):
            if row["status"] in today_status:
                today_status[row["status"]] = row["c"]

        files = conn.execute(
            "SELECT COUNT(*) AS total, COALESCE(SUM(size), 0) AS total_bytes "
            "FROM file_record").fetchone()

    return {
        "generated_at": now_text,
        "users": {
            "total": users["total"],
            "active": users["active"],
            "disabled": users["disabled"],
            "admins": users["admins"],
            "active_admins": users["active_admins"],
        },
        "heritage": {"total": heritage_total},
        "artworks": {
            "total": artwork_total,
            "by_status": artwork_status,
            "by_source": artwork_source,
        },
        "ai": {
            "total_records": ai_total,
            "today": {
                "date": today,
                "chat_count": today_feature["chat"],
                "image_count": today_feature["image"],
                "by_status": today_status,
            },
        },
        "files": {
            "total_records": files["total"],
            "total_bytes": files["total_bytes"],
        },
    }


def _escape_like(value: str) -> str:
    """转义 SQLite LIKE 特殊字符，配合 ESCAPE '\\' 使用。"""
    return value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def list_users(q: str = "", status: str = "", role: str = "",
               page: int = 1, page_size: int = 20, db_path=None) -> dict:
    """用户列表：支持用户名/昵称模糊搜索、状态/角色筛选与稳定分页。"""
    where = []
    params = []
    if q:
        pattern = "%" + _escape_like(q) + "%"
        where.append("(username LIKE ? ESCAPE '\\' OR COALESCE(nickname, '') LIKE ? ESCAPE '\\')")
        params.extend([pattern, pattern])
    if status:
        where.append("status = ?")
        params.append(status)
    if role:
        where.append("role = ?")
        params.append(role)
    where_sql = (" WHERE " + " AND ".join(where)) if where else ""

    with database.get_connection(db_path) as conn:
        total = conn.execute(
            'SELECT COUNT(*) AS c FROM "user"' + where_sql, params).fetchone()["c"]
        offset = (page - 1) * page_size
        if offset > database.SQLITE_MAX_INTEGER:
            rows = []
        else:
            rows = conn.execute(
                "SELECT id, username, nickname, role, status, created_at "
                'FROM "user"' + where_sql +
                " ORDER BY created_at DESC, id DESC LIMIT ? OFFSET ?",
                params + [page_size, offset]).fetchall()
    items = [{
        "id": row["id"],
        "username": row["username"],
        "nickname": row["nickname"],
        "role": row["role"],
        "status": row["status"],
        "created_at": row["created_at"],
    } for row in rows]
    return {"items": items, "total": total, "page": page, "page_size": page_size}


def get_user_detail(user_id: int, actor_user_id: int, db_path=None) -> dict:
    """用户详情与允许的脱敏统计（只做 COUNT/SUM，不读取私人内容）。"""
    now_text = time_utils.format_datetime()
    today = now_text[:10]
    with database.get_connection(db_path) as conn:
        user_row = conn.execute(
            "SELECT id, username, nickname, role, status, created_at "
            'FROM "user" WHERE id = ?', (user_id,)).fetchone()
        if user_row is None:
            raise AdminServiceError(40401, "用户不存在")

        artwork_counts = {key: 0 for key in
                          ("published", "pending_review", "rejected", "hidden")}
        artwork_total = 0
        for row in conn.execute(
                "SELECT status, COUNT(*) AS c FROM artwork "
                "WHERE owner_user_id = ? GROUP BY status", (user_id,)):
            artwork_total += row["c"]
            if row["status"] in artwork_counts:
                artwork_counts[row["status"]] = row["c"]

        upload_counts = {key: 0 for key in
                         ("temporary", "published", "deleted", "expired")}
        upload_total = 0
        for row in conn.execute(
                "SELECT status, COUNT(*) AS c FROM upload_record "
                "WHERE owner_user_id = ? GROUP BY status", (user_id,)):
            upload_total += row["c"]
            if row["status"] in upload_counts:
                upload_counts[row["status"]] = row["c"]

        ai_total = conn.execute(
            "SELECT COUNT(*) AS c FROM ai_usage_log WHERE user_id = ?",
            (user_id,)).fetchone()["c"]
        today_usage = {"chat": 0, "image": 0}
        for row in conn.execute(
                "SELECT feature_type, COUNT(*) AS c FROM ai_usage_log "
                "WHERE user_id = ? AND quota_date = ? "
                "AND status IN ('success', 'pending', 'unknown') "
                "GROUP BY feature_type", (user_id, today)):
            if row["feature_type"] in today_usage:
                today_usage[row["feature_type"]] = row["c"]

        active_sessions = conn.execute(
            "SELECT COUNT(*) AS c FROM user_session "
            "WHERE user_id = ? AND expires_at > ?",
            (user_id, now_text)).fetchone()["c"]
        active_admins = conn.execute(
            'SELECT COUNT(*) AS c FROM "user" '
            "WHERE role = 'admin' AND status = 'active'").fetchone()["c"]

    target = {
        "id": user_row["id"],
        "username": user_row["username"],
        "nickname": user_row["nickname"],
        "role": user_row["role"],
        "status": user_row["status"],
        "created_at": user_row["created_at"],
    }
    return {
        "user": target,
        "stats": {
            "artworks": {
                "total": artwork_total,
                "published": artwork_counts["published"],
                "pending_review": artwork_counts["pending_review"],
                "rejected": artwork_counts["rejected"],
                "hidden": artwork_counts["hidden"],
            },
            "uploads": {
                "total": upload_total,
                "temporary": upload_counts["temporary"],
                "published": upload_counts["published"],
                "deleted": upload_counts["deleted"],
                "expired": upload_counts["expired"],
            },
            "ai_usage": {
                "total_records": ai_total,
                "today_chat_used": today_usage["chat"],
                "today_image_used": today_usage["image"],
            },
            "sessions": {"active_count": active_sessions},
        },
        "permissions": compute_user_permissions(
            target, actor_user_id, active_admins),
    }


def _write_failed_audit(actor_user_id: int, action_type: str, target_id: int,
                        reason: str, request_id: str, error_code: int,
                        failure_code: str, db_path=None) -> None:
    """在独立短事务中写失败审计；失败只写脱敏应用日志，不影响原业务错误。"""
    detail = json.dumps(
        {"error_code": error_code, "failure_code": failure_code},
        ensure_ascii=False, separators=(",", ":"))
    try:
        with database.transaction(db_path, immediate=True) as conn:
            conn.execute(
                "INSERT INTO admin_audit_log "
                "(admin_user_id, action_type, target_type, target_id, reason, "
                " result, request_id, detail_json, created_at) "
                "VALUES (?, ?, 'user', ?, ?, 'failed', ?, ?, ?)",
                (actor_user_id, action_type, str(target_id), reason,
                 request_id, detail, time_utils.format_datetime()))
    except Exception as exc:
        print("[后台审计] 失败操作审计写入失败：" + type(exc).__name__)


def update_user_status(actor, token: str, target_id: int, new_status: str,
                       reason: str, request_id: str, db_path=None) -> dict:
    """禁用/恢复用户：单个 BEGIN IMMEDIATE 事务内完成全部关键步骤与复核。"""
    action_type = "user.disable" if new_status == "disabled" else "user.enable"

    # 测试屏障钩子：此时请求级认证/CSRF/来源/上下文/参数已通过，尚未进入写事务
    _before_transaction_recheck_hook()

    try:
        with database.transaction(db_path, immediate=True) as conn:
            # 1. 事务内按 token 复核操作者会话与角色（无写入预检）
            current = session_service.validate_admin_session(
                token, connection=conn, touch=False)
            if (current["session_id"] != actor.session_id
                    or current["token_hash"] != actor.token_hash):
                raise session_service.SessionError(40102, "登录会话已失效，请重新登录")

            # 2. 查询目标账号
            target = conn.execute(
                'SELECT id, username, role, status FROM "user" WHERE id = ?',
                (target_id,)).fetchone()
            if target is None:
                raise AdminBusinessError(40401, "用户不存在", "user_not_found")

            # 3. 目标状态检查
            if target["status"] == new_status:
                raise AdminBusinessError(40902, "目标状态已变化", "state_conflict")

            # 4. 自我保护与最后有效管理员保护
            if new_status == "disabled":
                if target["id"] == actor.user_id:
                    raise AdminBusinessError(
                        40902, "不能禁用当前登录的管理员账号", "self_disable")
                if target["role"] == "admin" and target["status"] == "active":
                    active_admins = conn.execute(
                        'SELECT COUNT(*) AS c FROM "user" '
                        "WHERE role = 'admin' AND status = 'active'").fetchone()["c"]
                    if active_admins <= 1:
                        raise AdminBusinessError(
                            40902, "至少需要保留一名有效管理员", "last_admin")

            # 5. 仅修改状态；禁用时撤销目标全部会话（用户端 + 后台）
            now = time_utils.now_cn()
            now_text = time_utils.format_datetime(now)
            conn.execute('UPDATE "user" SET status = ? WHERE id = ?',
                         (new_status, target_id))
            sessions_revoked = 0
            if new_status == "disabled":
                cursor = conn.execute(
                    "DELETE FROM user_session WHERE user_id = ?", (target_id,))
                sessions_revoked = cursor.rowcount

            # 6. 成功审计（与业务变更同一事务）
            detail = json.dumps({
                "from_status": target["status"],
                "to_status": new_status,
                "sessions_revoked": sessions_revoked,
            }, ensure_ascii=False, separators=(",", ":"))
            if len(detail) > 2000:
                raise RuntimeError("audit_detail_too_long")
            cursor = conn.execute(
                "INSERT INTO admin_audit_log "
                "(admin_user_id, action_type, target_type, target_id, reason, "
                " result, request_id, detail_json, created_at) "
                "VALUES (?, ?, 'user', ?, ?, 'success', ?, ?, ?)",
                (actor.user_id, action_type, str(target_id), reason,
                 request_id, detail, now_text))
            audit_id = cursor.lastrowid

            # 7. 提交前复核：操作者仍有效、目标状态正确、会话已清空、审计行正确
            actor_row = conn.execute(
                'SELECT role, status FROM "user" WHERE id = ?',
                (actor.user_id,)).fetchone()
            if (actor_row is None or actor_row["role"] != "admin"
                    or actor_row["status"] != "active"):
                raise RuntimeError("actor_verify_failed")
            target_after = conn.execute(
                'SELECT status FROM "user" WHERE id = ?', (target_id,)).fetchone()
            if target_after is None or target_after["status"] != new_status:
                raise RuntimeError("target_status_verify_failed")
            if new_status == "disabled":
                remaining = conn.execute(
                    "SELECT COUNT(*) AS c FROM user_session WHERE user_id = ?",
                    (target_id,)).fetchone()["c"]
                if remaining != 0:
                    raise RuntimeError("session_revoke_verify_failed")
            audit_row = conn.execute(
                "SELECT admin_user_id, action_type, target_type, target_id, reason, "
                "       result, request_id, detail_json "
                "FROM admin_audit_log WHERE id = ?", (audit_id,)).fetchone()
            if (audit_row is None
                    or audit_row["admin_user_id"] != actor.user_id
                    or audit_row["action_type"] != action_type
                    or audit_row["target_type"] != "user"
                    or audit_row["target_id"] != str(target_id)
                    or audit_row["reason"] != reason
                    or audit_row["result"] != "success"
                    or audit_row["request_id"] != request_id
                    or audit_row["detail_json"] != detail):
                raise RuntimeError("audit_verify_failed")

            # 8. 仅成功路径提交前按条件更新操作者 last_seen_at（不延长 expires_at）
            session_service.touch_admin_session_in_transaction(
                conn, actor.session_id, actor.token_hash, now)

            return {
                "id": target_id,
                "status": new_status,
                "sessions_revoked": sessions_revoked,
                "audit_id": audit_id,
            }
    except AdminBusinessError as exc:
        # 主事务已回滚（无业务变更），另开独立短事务写失败审计
        _write_failed_audit(actor.user_id, action_type, target_id, reason,
                            request_id, exc.code, exc.failure_code, db_path)
        raise


_AUDIT_LIST_COLUMNS = (
    "a.id, a.admin_user_id, u.username AS admin_username, a.action_type, "
    "a.target_type, a.target_id, a.reason, a.result, a.request_id, a.created_at"
)


def list_audit_logs(action_type: str = "", result: str = "",
                    admin_user_id=None, target_type: str = "", target_id: str = "",
                    start_date: str = "", end_date: str = "",
                    page: int = 1, page_size: int = 20, db_path=None) -> dict:
    """审计日志列表（不返回 detail_json 全文，按 created_at DESC, id DESC 稳定排序）。"""
    where = []
    params = []
    if action_type:
        where.append("a.action_type = ?")
        params.append(action_type)
    if result:
        where.append("a.result = ?")
        params.append(result)
    if admin_user_id is not None:
        where.append("a.admin_user_id = ?")
        params.append(admin_user_id)
    if target_type:
        where.append("a.target_type = ?")
        params.append(target_type)
    if target_id:
        where.append("a.target_id = ?")
        params.append(target_id)
    if start_date:
        where.append("a.created_at >= ?")
        params.append(start_date + " 00:00:00")
    if end_date:
        where.append("a.created_at <= ?")
        params.append(end_date + " 23:59:59")
    where_sql = (" WHERE " + " AND ".join(where)) if where else ""

    with database.get_connection(db_path) as conn:
        total = conn.execute(
            "SELECT COUNT(*) AS c FROM admin_audit_log a" + where_sql,
            params).fetchone()["c"]
        offset = (page - 1) * page_size
        if offset > database.SQLITE_MAX_INTEGER:
            rows = []
        else:
            rows = conn.execute(
                "SELECT " + _AUDIT_LIST_COLUMNS +
                " FROM admin_audit_log a LEFT JOIN \"user\" u ON u.id = a.admin_user_id" +
                where_sql +
                " ORDER BY a.created_at DESC, a.id DESC LIMIT ? OFFSET ?",
                params + [page_size, offset]).fetchall()
    items = [{
        "id": row["id"],
        "admin_user_id": row["admin_user_id"],
        "admin_username": row["admin_username"],
        "action_type": row["action_type"],
        "target_type": row["target_type"],
        "target_id": row["target_id"],
        "reason": row["reason"],
        "result": row["result"],
        "request_id": row["request_id"],
        "created_at": row["created_at"],
    } for row in rows]
    return {"items": items, "total": total, "page": page, "page_size": page_size}


# 已实现业务允许返回审计摘要的操作类型白名单（成功与失败记录统一校验）
_ALLOWED_AUDIT_ACTION_TYPES = (
    "user.disable", "user.enable",
    "heritage.draft.save", "heritage.draft.discard", "heritage.cover.set",
    "heritage.source.create", "heritage.source.update", "heritage.source.delete",
    "heritage.license.update", "heritage.review.create", "heritage.backup.create",
    "heritage.publish", "heritage.publish.sync",
    "artwork.reject", "artwork.hide", "artwork.restore",
    "file.cleanup", "system.backup.create",
    "submission.initial_review", "submission.reject",
    "submission.needs_changes", "submission.approve",
    "submission.approve.sync",
)
_SUBMISSION_AUDIT_STATUSES = {
    "pending", "initial_passed", "approved", "rejected",
    "needs_changes", "withdrawn",
}
_ARTWORK_AUDIT_STATUSES = {"published", "pending_review", "rejected", "hidden"}
_HERITAGE_AUDIT_FIELDS = {
    "category", "level", "region", "description", "history",
    "craft_process", "pattern", "color", "source",
}
_HERITAGE_SOURCE_TYPES = {
    "official_catalog", "government_document", "museum",
    "research_institution", "academic_paper", "other",
}
_HERITAGE_LICENSE_STATUSES = {"unverified", "authorized", "rejected"}


def _audit_is_positive_int(value) -> bool:
    return (not isinstance(value, bool) and isinstance(value, int)
            and 0 < value <= 10 ** 12)


def _audit_is_hex64(value) -> bool:
    return (isinstance(value, str) and len(value) == 64
            and all(ch in "0123456789abcdef" for ch in value))


def _audit_is_safe_name(value, max_len: int = 200) -> bool:
    if not isinstance(value, str) or not (1 <= len(value) <= max_len):
        return False
    if value in (".", "..") or "/" in value or "\\" in value or ":" in value:
        return False
    return not any(ord(ch) < 32 or ord(ch) == 127 for ch in value)


def _audit_is_safe_id(value) -> bool:
    return (isinstance(value, str) and 1 <= len(value) <= 80
            and all(ch.isalnum() or ch in "_-" for ch in value))


def _sanitize_heritage_audit_detail(action_type: str, parsed: dict):
    """S12.5 资料后台成功审计摘要白名单；未约定字段一律丢弃。"""
    heritage_id = parsed.get("heritage_id")
    if not _audit_is_positive_int(heritage_id):
        return None
    base = {"heritage_id": heritage_id}
    if action_type in ("heritage.draft.save", "heritage.draft.discard"):
        draft_digest = parsed.get("draft_digest")
        fields_changed = parsed.get("fields_changed")
        if not _audit_is_hex64(draft_digest):
            return None
        if (not isinstance(fields_changed, list)
                or any(not isinstance(f, str) or f not in _HERITAGE_AUDIT_FIELDS
                       for f in fields_changed)):
            return None
        base.update({
            "draft_digest": draft_digest,
            "fields_changed": sorted(set(fields_changed)),
        })
        return base
    if action_type == "heritage.cover.set":
        draft_digest = parsed.get("draft_digest")
        file_id = parsed.get("file_id")
        license_status = parsed.get("license_status")
        if not _audit_is_hex64(draft_digest):
            return None
        if file_id is not None and not _audit_is_positive_int(file_id):
            return None
        if license_status is not None and license_status not in _HERITAGE_LICENSE_STATUSES:
            return None
        base.update({
            "draft_digest": draft_digest,
            "file_id": file_id,
            "license_status": license_status,
        })
        return base
    if action_type in ("heritage.source.create", "heritage.source.update",
                       "heritage.source.delete"):
        source_id = parsed.get("source_id")
        source_type = parsed.get("source_type")
        if not _audit_is_positive_int(source_id):
            return None
        if source_type not in _HERITAGE_SOURCE_TYPES:
            return None
        base.update({"source_id": source_id, "source_type": source_type})
        return base
    if action_type == "heritage.license.update":
        license_id = parsed.get("license_id")
        file_id = parsed.get("file_id")
        license_status = parsed.get("license_status")
        if not _audit_is_positive_int(license_id):
            return None
        if file_id is not None and not _audit_is_positive_int(file_id):
            return None
        if license_status not in _HERITAGE_LICENSE_STATUSES:
            return None
        base.update({
            "license_id": license_id,
            "file_id": file_id,
            "license_status": license_status,
        })
        return base
    if action_type == "heritage.review.create":
        review_id = parsed.get("review_id")
        review_round = parsed.get("review_round")
        review_result = parsed.get("review_result")
        content_digest = parsed.get("content_digest")
        if not _audit_is_positive_int(review_id):
            return None
        if isinstance(review_round, bool) or review_round not in (1, 2):
            return None
        if review_result not in ("passed", "changes_required"):
            return None
        if not _audit_is_hex64(content_digest):
            return None
        base.update({
            "review_id": review_id,
            "review_round": review_round,
            "review_result": review_result,
            "content_digest": content_digest,
        })
        return base
    if action_type == "heritage.backup.create":
        backup_name = parsed.get("backup_name")
        backup_sha256 = parsed.get("backup_sha256")
        backup_size = parsed.get("backup_size")
        if not _audit_is_safe_name(backup_name):
            return None
        if not _audit_is_hex64(backup_sha256):
            return None
        if (isinstance(backup_size, bool) or not isinstance(backup_size, int)
                or not (0 <= backup_size <= 10 ** 15)):
            return None
        base.update({
            "backup_name": backup_name,
            "backup_sha256": backup_sha256,
            "backup_size": backup_size,
        })
        return base
    if action_type == "heritage.publish":
        publish_id = parsed.get("publish_id")
        from_digest = parsed.get("from_digest")
        to_digest = parsed.get("to_digest")
        backup_name = parsed.get("backup_name")
        stage = parsed.get("stage")
        json_synced = parsed.get("json_synced")
        if not _audit_is_safe_id(publish_id):
            return None
        if not _audit_is_hex64(from_digest) or not _audit_is_hex64(to_digest):
            return None
        if not _audit_is_safe_name(backup_name):
            return None
        if stage != "db_committed" or json_synced is not False:
            return None
        base.update({
            "publish_id": publish_id,
            "from_digest": from_digest,
            "to_digest": to_digest,
            "backup_name": backup_name,
            "stage": stage,
            "json_synced": json_synced,
        })
        return base
    if action_type == "heritage.publish.sync":
        publish_id = parsed.get("publish_id")
        to_digest = parsed.get("to_digest")
        json_synced = parsed.get("json_synced")
        if not _audit_is_safe_id(publish_id) or not _audit_is_hex64(to_digest):
            return None
        if not isinstance(json_synced, bool):
            return None
        base.update({
            "publish_id": publish_id,
            "to_digest": to_digest,
            "json_synced": json_synced,
        })
        return base
    return None


def _sanitize_artwork_audit_detail(action_type: str, parsed: dict):
    """S12.6 作品审核成功审计摘要白名单；校验 ID、状态与动作对应关系。"""
    artwork_id = parsed.get("artwork_id")
    from_status = parsed.get("from_status")
    to_status = parsed.get("to_status")
    review_log_id = parsed.get("review_log_id")
    if not _audit_is_positive_int(artwork_id):
        return None
    if not _audit_is_positive_int(review_log_id):
        return None
    if from_status not in _ARTWORK_AUDIT_STATUSES or to_status not in _ARTWORK_AUDIT_STATUSES:
        return None
    expected = {
        "artwork.reject": ("published", "rejected"),
        "artwork.hide": ("published", "hidden"),
    }.get(action_type)
    if expected is not None:
        if (from_status, to_status) != expected:
            return None
    else:
        if to_status != "published" or from_status not in ("rejected", "hidden"):
            return None
    return {
        "artwork_id": artwork_id,
        "from_status": from_status,
        "to_status": to_status,
        "review_log_id": review_log_id,
    }


def _sanitize_backup_audit_detail(parsed: dict):
    """S12.7 手动备份成功审计摘要白名单（与资料备份同字段约束）。"""
    backup_name = parsed.get("backup_name")
    backup_sha256 = parsed.get("backup_sha256")
    backup_size = parsed.get("backup_size")
    if not _audit_is_safe_name(backup_name):
        return None
    if not _audit_is_hex64(backup_sha256):
        return None
    if (isinstance(backup_size, bool) or not isinstance(backup_size, int)
            or not (0 <= backup_size <= 10 ** 15)):
        return None
    return {
        "backup_name": backup_name,
        "backup_sha256": backup_sha256,
        "backup_size": backup_size,
    }


def _sanitize_cleanup_audit_detail(parsed: dict):
    """S12.7 临时文件清理成功审计摘要白名单：仅预览摘要与计数。"""
    preview_digest = parsed.get("preview_digest")
    if not _audit_is_hex64(preview_digest):
        return None
    out = {"preview_digest": preview_digest}
    for key in ("candidates", "cleaned", "skipped", "failed"):
        value = parsed.get(key)
        if (isinstance(value, bool) or not isinstance(value, int)
                or not (0 <= value <= 1000000000)):
            return None
        out[key] = value
    return out


def _audit_positive_int(value) -> bool:
    return (not isinstance(value, bool) and isinstance(value, int)
            and 0 < value <= 10 ** 12)


def _audit_sha256(value) -> bool:
    return (isinstance(value, str) and len(value) == 64
            and all(ch in "0123456789abcdef" for ch in value))


def _sanitize_submission_audit_detail(parsed: dict):
    """投稿审核/发布审计摘要白名单：仅返回约定字段，不包含投稿正文或来源链接。"""
    submission_id = parsed.get("submission_id")
    if not _audit_positive_int(submission_id):
        return None
    result = {"submission_id": submission_id}
    if "heritage_id" in parsed:
        if not _audit_positive_int(parsed.get("heritage_id")):
            return None
        result["heritage_id"] = parsed["heritage_id"]
    for key in ("from_status", "to_status"):
        if key in parsed:
            if parsed.get(key) not in _SUBMISSION_AUDIT_STATUSES:
                return None
            result[key] = parsed[key]
    if "review_round" in parsed:
        if parsed.get("review_round") not in (1, 2):
            return None
        result["review_round"] = parsed["review_round"]
    if "evidence_source_ids" in parsed:
        value = parsed.get("evidence_source_ids")
        if (not isinstance(value, list) or len(value) > 5
                or any(not _audit_positive_int(item) for item in value)):
            return None
        result["evidence_source_ids"] = list(value)
    if "publish_id" in parsed:
        value = parsed.get("publish_id")
        if (not isinstance(value, str) or not (1 <= len(value) <= 80)
                or not all(ch.isascii() and (ch.isalnum() or ch == "_") for ch in value)):
            return None
        result["publish_id"] = value
    if "target_digest" in parsed:
        if not _audit_sha256(parsed.get("target_digest")):
            return None
        result["target_digest"] = parsed["target_digest"]
    if "backup_name" in parsed:
        value = parsed.get("backup_name")
        if (not isinstance(value, str) or not (1 <= len(value) <= 120)
                or any(ch not in "abcdefghijklmnopqrstuvwxyz"
                               "ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789._-"
                       for ch in value)):
            return None
        result["backup_name"] = value
    if "backup_sha256" in parsed:
        if not _audit_sha256(parsed.get("backup_sha256")):
            return None
        result["backup_sha256"] = parsed["backup_sha256"]
    if "stage" in parsed:
        if parsed.get("stage") != "db_committed":
            return None
        result["stage"] = "db_committed"
    if "json_synced" in parsed:
        if not isinstance(parsed.get("json_synced"), bool):
            return None
        result["json_synced"] = parsed["json_synced"]
    return result


def _sanitize_audit_detail(action_type: str, result: str, raw) -> dict:
    """按 action_type + result 白名单筛选并校验审计摘要，未约定字段一律不透传。

    - 仅允许已实现业务的操作类型，成功与失败记录统一校验；
    - 用户状态成功记录：仅 from_status / to_status / sessions_revoked；
    - 资料后台成功记录：按 S12.5 白名单校验 ID、指纹、枚举与布尔类型；
    - 失败记录：仅 error_code / failure_code，并校验类型与范围；
    - 未知操作类型、未知结果、解析失败、非对象、字段类型/范围异常：安全降级为 None。
    """
    if action_type not in _ALLOWED_AUDIT_ACTION_TYPES:
        return None
    if result not in ("success", "failed"):
        return None
    if not raw:
        return None
    try:
        parsed = json.loads(raw)
    except (TypeError, ValueError):
        return None
    if not isinstance(parsed, dict):
        return None

    if result == "failed":
        error_code = parsed.get("error_code")
        failure_code = parsed.get("failure_code")
        if (isinstance(error_code, bool) or not isinstance(error_code, int)
                or not (40000 <= error_code <= 59999)):
            return None
        if (not isinstance(failure_code, str) or not failure_code
                or len(failure_code) > 40 or not failure_code.isascii()
                or not all(ch.isalnum() or ch == "_" for ch in failure_code)):
            return None
        return {"error_code": error_code, "failure_code": failure_code}

    if action_type in ("heritage.draft.save", "heritage.draft.discard",
                       "heritage.cover.set", "heritage.source.create",
                       "heritage.source.update", "heritage.source.delete",
                       "heritage.license.update", "heritage.review.create",
                       "heritage.backup.create", "heritage.publish",
                       "heritage.publish.sync"):
        return _sanitize_heritage_audit_detail(action_type, parsed)

    if action_type in ("artwork.reject", "artwork.hide", "artwork.restore"):
        return _sanitize_artwork_audit_detail(action_type, parsed)

    if action_type.startswith("submission."):
        return _sanitize_submission_audit_detail(parsed)

    if action_type == "system.backup.create":
        return _sanitize_backup_audit_detail(parsed)

    if action_type == "file.cleanup":
        return _sanitize_cleanup_audit_detail(parsed)

    from_status = parsed.get("from_status")
    to_status = parsed.get("to_status")
    sessions_revoked = parsed.get("sessions_revoked")
    expected = ("active", "disabled") if action_type == "user.disable" else ("disabled", "active")
    if from_status != expected[0] or to_status != expected[1]:
        return None
    if (isinstance(sessions_revoked, bool)
            or not isinstance(sessions_revoked, int)
            or not (0 <= sessions_revoked <= 1000000000)):
        return None
    return {
        "from_status": from_status,
        "to_status": to_status,
        "sessions_revoked": sessions_revoked,
    }


def get_audit_log(audit_id: int, db_path=None) -> dict:
    """审计日志详情：detail_json 经白名单筛选校验后返回（失败/未知安全返回 null）。"""
    with database.get_connection(db_path) as conn:
        row = conn.execute(
            "SELECT " + _AUDIT_LIST_COLUMNS + ", a.detail_json "
            "FROM admin_audit_log a LEFT JOIN \"user\" u ON u.id = a.admin_user_id "
            "WHERE a.id = ?", (audit_id,)).fetchone()
    if row is None:
        raise AdminServiceError(40401, "审计记录不存在")
    detail = _sanitize_audit_detail(
        row["action_type"], row["result"], row["detail_json"])
    return {
        "id": row["id"],
        "admin_user_id": row["admin_user_id"],
        "admin_username": row["admin_username"],
        "action_type": row["action_type"],
        "target_type": row["target_type"],
        "target_id": row["target_id"],
        "reason": row["reason"],
        "result": row["result"],
        "request_id": row["request_id"],
        "detail_json": detail,
        "created_at": row["created_at"],
    }
