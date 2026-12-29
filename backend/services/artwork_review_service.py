"""S12.6 作品审核后台服务：列表、详情、受控展示图、单件状态操作与审核历史。

状态矩阵（第一期）：
    published -> rejected   action=reject   必填原因
    published -> hidden     action=hide     必填原因
    rejected  -> published  action=restore  必填原因
    hidden    -> published  action=restore  必填原因
    pending_review 仅预留：不提供进入入口，也不允许对它执行审核操作；
    其他任何转换一律拒绝（40902）。

事务规则：
- 写操作在单个 BEGIN IMMEDIATE 事务内完成管理员会话复核、当前状态读取、
  条件更新 artwork、写入 artwork_review_log、写入 admin_audit_log 成功审计、
  提交前复核与 last_seen_at 条件更新；
- 任一环节失败整体回滚，不留下半成品状态或成功审计；
- 业务失败在事务回滚后另开独立短事务写 failed 审计；
- 不读取/不返回未提交发布的 AI 原图、生成提示词、私人问答或物理路径。
"""
import json
import logging
import sqlite3

from backend import config
from backend.db import artwork_schema, database
from backend.services import artwork_service, artwork_storage, session_service
from backend.services.session_service import SessionError
from backend.utils import time_utils

logger = logging.getLogger(__name__)

STATUS_PUBLISHED = "published"
STATUS_PENDING_REVIEW = "pending_review"
STATUS_REJECTED = "rejected"
STATUS_HIDDEN = "hidden"
ARTWORK_STATUSES = artwork_schema.ARTWORK_STATUSES
SOURCE_UPLOAD = artwork_service.SOURCE_UPLOAD
SOURCE_GENERATED = artwork_service.SOURCE_GENERATED

# 合法转换：(当前状态, 目标状态) -> 审核动作
LEGAL_TRANSITIONS = {
    (STATUS_PUBLISHED, STATUS_REJECTED): "reject",
    (STATUS_PUBLISHED, STATUS_HIDDEN): "hide",
    (STATUS_REJECTED, STATUS_PUBLISHED): "restore",
    (STATUS_HIDDEN, STATUS_PUBLISHED): "restore",
}
# 目标状态 -> 审计动作类型（失败审计也按目标状态归类）
TARGET_AUDIT_ACTIONS = {
    STATUS_REJECTED: "artwork.reject",
    STATUS_HIDDEN: "artwork.hide",
    STATUS_PUBLISHED: "artwork.restore",
}
TARGET_STATUSES = tuple(TARGET_AUDIT_ACTIONS.keys())
ALLOWED_TRANSITIONS = {
    STATUS_PUBLISHED: (
        {"target_status": STATUS_REJECTED, "action": "reject"},
        {"target_status": STATUS_HIDDEN, "action": "hide"},
    ),
    STATUS_REJECTED: (
        {"target_status": STATUS_PUBLISHED, "action": "restore"},
    ),
    STATUS_HIDDEN: (
        {"target_status": STATUS_PUBLISHED, "action": "restore"},
    ),
    STATUS_PENDING_REVIEW: (),
}

DEFAULT_PAGE_SIZE = 20
MAX_PAGE_SIZE = 50
MAX_SEARCH_LENGTH = 80
MIN_REASON_LENGTH = 2
MAX_REASON_LENGTH = 200

# 仅测试可替换的屏障钩子：参数校验通过后、进入写事务前调用（默认无操作）
_before_transaction_recheck_hook = lambda: None


class ArtworkReviewError(Exception):
    """作品审核业务错误；failure_code 用于脱敏失败审计。"""

    def __init__(self, code: int, message: str, failure_code: str,
                 data=None):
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
        raise ArtworkReviewError(
            50312, "作品审核功能尚未启用，请先完成数据库升级", "schema_not_ready")
    return info


def _after_step(step_name):
    """内部步骤后钩子（默认空操作；测试可注入失败以验证事务回滚）。"""
    return None


def _revalidate_admin(conn, admin, token) -> None:
    current = session_service.validate_admin_session(
        token, connection=conn, touch=False)
    if (current["session_id"] != admin.session_id
            or current["token_hash"] != admin.token_hash):
        raise SessionError(40102, "登录会话已失效，请重新登录")


def _audit_detail_json(detail: dict) -> str:
    text = json.dumps(detail, ensure_ascii=False, separators=(",", ":"))
    if len(text) > 2000:
        raise RuntimeError("audit_detail_too_long")
    return text


def _insert_audit(conn, admin_user_id: int, action_type: str, artwork_id: int,
                  reason, result: str, detail: dict, request_id: str,
                  created_at: str) -> int:
    detail_json = _audit_detail_json(detail)
    cursor = conn.execute(
        "INSERT INTO admin_audit_log "
        "(admin_user_id, action_type, target_type, target_id, reason, "
        " result, request_id, detail_json, created_at) "
        "VALUES (?, ?, 'artwork', ?, ?, ?, ?, ?, ?)",
        (admin_user_id, action_type, str(artwork_id), reason, result,
         request_id, detail_json, created_at))
    return cursor.lastrowid


def _write_failure_audit(admin_user_id: int, action_type: str, artwork_id: int,
                         reason, error_code: int, failure_code: str,
                         request_id: str, db_path=None) -> None:
    """独立短事务写失败审计；失败只输出脱敏类别，不影响原业务错误。"""
    detail = {"error_code": error_code, "failure_code": failure_code}
    try:
        with database.transaction(db_path, immediate=True) as conn:
            _insert_audit(
                conn, admin_user_id, action_type, artwork_id or 0, reason,
                "failed", detail, request_id, time_utils.format_datetime())
    except Exception as exc:
        print("[作品审核后台] 失败审计写入失败：" + type(exc).__name__)


def record_failure_audit(admin_user_id: int, action_type: str, artwork_id: int,
                         data, exc: ArtworkReviewError, request_id: str,
                         db_path=None) -> None:
    """接口层捕获服务层预校验错误时补写失败审计（已审计的异常不重复写）。"""
    if getattr(exc, "failure_audited", False):
        return
    raw_reason = data.get("reason") if isinstance(data, dict) else None
    reason = raw_reason.strip()[:MAX_REASON_LENGTH] if isinstance(raw_reason, str) else None
    if not reason:
        reason = None
    _write_failure_audit(
        admin_user_id, action_type, artwork_id, reason,
        exc.code, exc.failure_code, request_id, db_path)
    try:
        exc.failure_audited = True
    except Exception:
        pass


def _normalize_reason(reason) -> str:
    if not isinstance(reason, str):
        raise ArtworkReviewError(40001, "请填写操作原因", "invalid_reason")
    clean = reason.strip()
    if len(clean) < MIN_REASON_LENGTH:
        raise ArtworkReviewError(
            40001, "操作原因长度应为2至200个字符", "invalid_reason")
    if len(clean) > MAX_REASON_LENGTH:
        raise ArtworkReviewError(
            40002, "操作原因不能超过200个字符", "invalid_reason")
    return clean


def _snapshot_detail(title, source) -> str:
    """最小脱敏快照：仅标题与来源，不含描述、提示词、路径或用户信息。"""
    safe_title = title.strip()[:50] if isinstance(title, str) else ""
    safe_source = source if source in (SOURCE_UPLOAD, SOURCE_GENERATED) else ""
    return json.dumps(
        {"title": safe_title, "source": safe_source},
        ensure_ascii=False, separators=(",", ":"))


def _safe_log_detail(raw):
    """读取审核记录快照时再次按白名单过滤，避免历史脏数据透传额外字段。"""
    if not isinstance(raw, str) or not raw:
        return None
    try:
        parsed = json.loads(raw)
    except (TypeError, ValueError):
        return None
    if not isinstance(parsed, dict):
        return None
    title = parsed.get("title")
    source = parsed.get("source")
    return {
        "title": title if isinstance(title, str) else "",
        "source": source if source in (SOURCE_UPLOAD, SOURCE_GENERATED) else "",
    }


def _admin_list_item(row) -> dict:
    source = row["source"]
    return {
        "id": row["id"],
        "title": row["title"] or "",
        "author": artwork_service._public_author_name(row["author"]),
        "source": source,
        "is_ai_generated": source == SOURCE_GENERATED,
        "status": row["status"],
        "review_reason": row["review_reason"],
        "reviewed_by": row["reviewed_by"],
        "reviewed_by_username": row["reviewed_by_username"],
        "reviewed_at": row["reviewed_at"],
        "status_changed_at": row["status_changed_at"],
        "created_at": row["created_at"],
        "owner_user_id": row["owner_user_id"],
        "owner_username": row["owner_username"],
        "image_url": "/api/admin/artworks/%d/image" % row["id"],
    }


def list_artworks_admin(q: str = "", status: str = "", source: str = "",
                        page: int = 1, page_size: int = DEFAULT_PAGE_SIZE,
                        db_path=None) -> dict:
    """作品审核列表：支持标题搜索、状态/来源筛选与稳定分页。"""
    keyword = (q or "").strip() if isinstance(q, str) else ""
    if len(keyword) > MAX_SEARCH_LENGTH:
        raise ArtworkReviewError(40002, "搜索关键词过长", "invalid_input")
    if status and status not in ARTWORK_STATUSES:
        raise ArtworkReviewError(40001, "作品状态筛选参数不正确", "invalid_input")
    if source and source not in (SOURCE_UPLOAD, SOURCE_GENERATED):
        raise ArtworkReviewError(40001, "作品来源筛选参数不正确", "invalid_input")
    if not isinstance(page, int) or isinstance(page, bool) or page < 1:
        raise ArtworkReviewError(40001, "页码参数不正确", "invalid_input")
    if (not isinstance(page_size, int) or isinstance(page_size, bool)
            or page_size < 1 or page_size > MAX_PAGE_SIZE):
        raise ArtworkReviewError(40001, "每页数量参数不正确", "invalid_input")

    where = []
    params = []
    if status:
        where.append("a.status = ?")
        params.append(status)
    if source:
        where.append("a.source = ?")
        params.append(source)
    if keyword:
        where.append("instr(lower(COALESCE(a.title, '')), ?) > 0")
        params.append(keyword.lower())
    where_sql = (" WHERE " + " AND ".join(where)) if where else ""

    with database.get_connection(db_path) as conn:
        total = conn.execute(
            "SELECT COUNT(*) AS c FROM artwork a" + where_sql,
            params).fetchone()["c"]
        offset = (page - 1) * page_size
        rows = []
        if offset <= database.SQLITE_MAX_INTEGER:
            rows = conn.execute(
                "SELECT a.id, a.title, a.author, a.source, a.status, a.created_at, "
                "       a.review_reason, a.reviewed_by, a.reviewed_at, "
                "       a.status_changed_at, a.owner_user_id, "
                "       u.username AS reviewed_by_username, "
                "       o.username AS owner_username "
                "FROM artwork a "
                "LEFT JOIN \"user\" u ON u.id = a.reviewed_by "
                "LEFT JOIN \"user\" o ON o.id = a.owner_user_id" +
                where_sql +
                " ORDER BY a.created_at DESC, a.id DESC LIMIT ? OFFSET ?",
                params + [page_size, offset]).fetchall()
    items = [_admin_list_item(row) for row in rows]
    total_pages = (total + page_size - 1) // page_size if total > 0 else 0
    return {
        "items": items,
        "total": total,
        "page": page,
        "page_size": page_size,
        "total_pages": total_pages,
    }


def _fetch_review_logs(conn, artwork_id: int) -> list:
    rows = conn.execute(
        "SELECT l.id, l.artwork_id, l.admin_user_id, u.username AS admin_username, "
        "       l.action, l.from_status, l.to_status, l.reason, l.detail_json, "
        "       l.created_at "
        "FROM artwork_review_log l "
        "LEFT JOIN \"user\" u ON u.id = l.admin_user_id "
        "WHERE l.artwork_id = ? ORDER BY l.created_at DESC, l.id DESC",
        (artwork_id,)).fetchall()
    result = []
    for row in rows:
        result.append({
            "id": row["id"],
            "artwork_id": row["artwork_id"],
            "admin_user_id": row["admin_user_id"],
            "admin_username": row["admin_username"],
            "action": row["action"],
            "from_status": row["from_status"],
            "to_status": row["to_status"],
            "reason": row["reason"],
            "detail": _safe_log_detail(row["detail_json"]),
            "created_at": row["created_at"],
        })
    return result


def get_artwork_detail_admin(artwork_id: int, db_path=None) -> dict:
    """作品详情 + 审核历史；不返回生成提示词、私人原图或物理路径。"""
    with database.get_connection(db_path) as conn:
        row = conn.execute(
            "SELECT a.id, a.title, a.description, a.author, a.source, a.status, "
            "       a.created_at, a.review_reason, a.reviewed_by, a.reviewed_at, "
            "       a.status_changed_at, a.owner_user_id, "
            "       u.username AS reviewed_by_username, "
            "       o.username AS owner_username "
            "FROM artwork a "
            "LEFT JOIN \"user\" u ON u.id = a.reviewed_by "
            "LEFT JOIN \"user\" o ON o.id = a.owner_user_id "
            "WHERE a.id = ?", (artwork_id,)).fetchone()
        if row is None:
            raise ArtworkReviewError(40401, "作品不存在或已删除", "artwork_not_found")
        logs = _fetch_review_logs(conn, artwork_id)
    source = row["source"]
    artwork = {
        "id": row["id"],
        "title": row["title"] or "",
        "description": row["description"] or "",
        "author": artwork_service._public_author_name(row["author"]),
        "source": source,
        "is_ai_generated": source == SOURCE_GENERATED,
        "status": row["status"],
        "review_reason": row["review_reason"],
        "reviewed_by": row["reviewed_by"],
        "reviewed_by_username": row["reviewed_by_username"],
        "reviewed_at": row["reviewed_at"],
        "status_changed_at": row["status_changed_at"],
        "created_at": row["created_at"],
        "owner_user_id": row["owner_user_id"],
        "owner_username": row["owner_username"],
        "image_url": "/api/admin/artworks/%d/image" % row["id"],
    }
    return {
        "artwork": artwork,
        "review_logs": logs,
        "available_transitions": [
            dict(item) for item in ALLOWED_TRANSITIONS.get(row["status"], ())
        ],
    }


def get_artwork_image_admin(artwork_id: int, db_path=None) -> dict:
    """管理员受控读取作品展示副本（uploads/works），不读取 AI 私人原图。"""
    with database.get_connection(db_path) as conn:
        row = conn.execute(
            "SELECT a.id, a.status, f.path, f.mime_type "
            "FROM artwork a JOIN file_record f ON f.id = a.cover_file_id "
            "WHERE a.id = ?", (artwork_id,)).fetchone()
    if row is None:
        raise ArtworkReviewError(40401, "作品图片不存在", "image_not_found")
    try:
        target = artwork_storage.resolve_work_path(row["path"])
    except artwork_storage.ArtworkStorageError:
        raise ArtworkReviewError(40401, "作品图片不存在", "image_not_found")
    if not target.is_file():
        raise ArtworkReviewError(40401, "作品图片不存在", "image_not_found")
    try:
        media_type, display_filename = artwork_service._safe_display_filename(
            row["id"], row["mime_type"])
    except artwork_service.ArtworkNotFound:
        raise ArtworkReviewError(40401, "作品图片不存在", "image_not_found")
    return {
        "id": row["id"],
        "path": target,
        "mime_type": media_type,
        "display_filename": display_filename,
        "status": row["status"],
    }


def update_artwork_status(admin, token: str, artwork_id: int,
                          target_status: str, reason, request_id: str,
                          db_path=None) -> dict:
    """单件作品审核状态操作：合法转换、同事务审核日志与成功审计。"""
    if target_status not in TARGET_AUDIT_ACTIONS:
        raise ArtworkReviewError(
            40001, "目标状态不合法", "invalid_target_status")
    action_type = TARGET_AUDIT_ACTIONS[target_status]
    try:
        clean_reason = _normalize_reason(reason)
    except ArtworkReviewError as exc:
        _write_failure_audit(
            admin.user_id, action_type, artwork_id,
            reason.strip()[:MAX_REASON_LENGTH] if isinstance(reason, str) else None,
            exc.code, exc.failure_code, request_id, db_path)
        exc.failure_audited = True
        raise

    # 测试屏障：此时请求级认证/CSRF/来源/上下文/参数已通过，尚未进入写事务
    _before_transaction_recheck_hook()

    try:
        with database.transaction(db_path, immediate=True) as conn:
            # 1. 事务内复核管理员会话与角色
            _revalidate_admin(conn, admin, token)

            # 2. 读取当前作品状态（行不存在统一 404）
            row = conn.execute(
                "SELECT id, title, source, status, owner_user_id, created_at, "
                "       review_reason "
                "FROM artwork WHERE id = ?", (artwork_id,)).fetchone()
            if row is None:
                raise ArtworkReviewError(
                    40401, "作品不存在或已删除", "artwork_not_found")

            current = row["status"]
            if current == target_status:
                raise ArtworkReviewError(
                    40902, "作品状态已变化，请刷新后重试", "state_conflict")
            action = LEGAL_TRANSITIONS.get((current, target_status))
            if action is None:
                raise ArtworkReviewError(
                    40902, "当前作品状态不允许该操作", "invalid_transition")

            now = time_utils.now_cn()
            now_text = time_utils.format_datetime(now)
            # 驳回/下架写入本次原因；恢复保留“最近一次驳回或下架原因”，
            # 恢复原因记录在审核日志与成功审计中。
            new_reason = clean_reason if action in ("reject", "hide") else row["review_reason"]

            # 3. 条件更新 artwork，防止并发状态覆盖
            cursor = conn.execute(
                "UPDATE artwork SET status = ?, review_reason = ?, reviewed_by = ?, "
                "       reviewed_at = ?, status_changed_at = ? "
                "WHERE id = ? AND status = ?",
                (target_status, new_reason, admin.user_id, now_text, now_text,
                 artwork_id, current))
            if cursor.rowcount != 1:
                raise ArtworkReviewError(
                    40902, "作品状态已变化，请刷新后重试", "state_conflict")
            _after_step("update_artwork")

            # 4. 审核记录（最小脱敏标题与来源快照）
            log_detail_json = _snapshot_detail(row["title"], row["source"])
            cursor = conn.execute(
                "INSERT INTO artwork_review_log "
                "(artwork_id, admin_user_id, action, from_status, to_status, "
                " reason, detail_json, created_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (artwork_id, admin.user_id, action, current, target_status,
                 clean_reason, log_detail_json, now_text))
            review_log_id = cursor.lastrowid
            _after_step("insert_review_log")

            # 5. 成功审计（与状态、审核日志同一事务）
            audit_detail = {
                "artwork_id": artwork_id,
                "from_status": current,
                "to_status": target_status,
                "review_log_id": review_log_id,
            }
            audit_id = _insert_audit(
                conn, admin.user_id, action_type, artwork_id, clean_reason,
                "success", audit_detail, request_id, now_text)
            _after_step("insert_audit")

            # 6. 提交前复核：作品状态、审核日志、审计行与操作者仍有效
            art_after = conn.execute(
                "SELECT status, review_reason, reviewed_by, reviewed_at, "
                "       status_changed_at FROM artwork WHERE id = ?",
                (artwork_id,)).fetchone()
            if (art_after is None or art_after["status"] != target_status
                    or art_after["reviewed_by"] != admin.user_id
                    or art_after["reviewed_at"] != now_text
                    or art_after["status_changed_at"] != now_text
                    or (action in ("reject", "hide")
                        and art_after["review_reason"] != clean_reason)):
                raise RuntimeError("artwork_status_verify_failed")
            log_row = conn.execute(
                "SELECT artwork_id, admin_user_id, action, from_status, to_status, "
                "       reason, detail_json FROM artwork_review_log WHERE id = ?",
                (review_log_id,)).fetchone()
            if (log_row is None or log_row["artwork_id"] != artwork_id
                    or log_row["admin_user_id"] != admin.user_id
                    or log_row["action"] != action
                    or log_row["from_status"] != current
                    or log_row["to_status"] != target_status
                    or log_row["reason"] != clean_reason
                    or log_row["detail_json"] != log_detail_json):
                raise RuntimeError("review_log_verify_failed")
            audit_row = conn.execute(
                "SELECT admin_user_id, action_type, target_type, target_id, reason, "
                "       result, request_id, detail_json "
                "FROM admin_audit_log WHERE id = ?", (audit_id,)).fetchone()
            if (audit_row is None
                    or audit_row["admin_user_id"] != admin.user_id
                    or audit_row["action_type"] != action_type
                    or audit_row["target_type"] != "artwork"
                    or audit_row["target_id"] != str(artwork_id)
                    or audit_row["reason"] != clean_reason
                    or audit_row["result"] != "success"
                    or audit_row["request_id"] != request_id
                    or audit_row["detail_json"] != _audit_detail_json(audit_detail)):
                raise RuntimeError("audit_verify_failed")
            actor_row = conn.execute(
                'SELECT role, status FROM "user" WHERE id = ?',
                (admin.user_id,)).fetchone()
            if (actor_row is None or actor_row["role"] != "admin"
                    or actor_row["status"] != "active"):
                raise RuntimeError("actor_verify_failed")

            # 7. 成功路径按条件更新操作者 last_seen_at（不延长 expires_at）
            session_service.touch_admin_session_in_transaction(
                conn, admin.session_id, admin.token_hash, now)

            return {
                "id": artwork_id,
                "from_status": current,
                "to_status": target_status,
                "action": action,
                "review_log_id": review_log_id,
                "audit_id": audit_id,
                "status_changed_at": now_text,
            }
    except SessionError:
        raise
    except ArtworkReviewError as exc:
        # 主事务已回滚，另开独立短事务写 failed 审计
        _write_failure_audit(
            admin.user_id, action_type, artwork_id, clean_reason,
            exc.code, exc.failure_code, request_id, db_path)
        exc.failure_audited = True
        raise
    except sqlite3.Error as exc:
        logger.warning("作品状态更新数据库失败，事务已回滚：%s", exc.__class__.__name__)
        wrapped = ArtworkReviewError(
            50001, "作品状态更新失败，请稍后重试", "transaction_failed")
        _write_failure_audit(
            admin.user_id, action_type, artwork_id, clean_reason,
            wrapped.code, wrapped.failure_code, request_id, db_path)
        wrapped.failure_audited = True
        raise wrapped
    except Exception as exc:
        logger.warning("作品状态更新发生未预期错误，事务已回滚：%s", exc.__class__.__name__)
        wrapped = ArtworkReviewError(
            50001, "作品状态更新失败，请稍后重试", "transaction_failed")
        _write_failure_audit(
            admin.user_id, action_type, artwork_id, clean_reason,
            wrapped.code, wrapped.failure_code, request_id, db_path)
        wrapped.failure_audited = True
        raise wrapped
