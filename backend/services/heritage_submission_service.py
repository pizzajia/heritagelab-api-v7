"""S15 用户投稿非遗项目与管理员两轮审核发布服务。

范围：
- 用户：创建投稿（文字 + 1—5 条来源）、本人列表/详情、撤回（仅 pending/needs_changes）；
- 管理员：列表/详情、初审（pending → initial_passed）、复审通过并发布
  （initial_passed → approved，创建正式 heritage/来源/两条审核记录）、驳回、要求补充；
- 发布复用 heritage_admin_service 的发布锁、备份、内容摘要、prepared 记录、
  JSON 临时文件与原子替换及异常恢复机制，并扩展支持新增项目（第 14、15 项及更多）。

安全/数据保护：
- 所有写操作在 BEGIN IMMEDIATE 事务内复核会话/管理员、归属/状态与查重；
- 用户写接口由 API 层校验同源来源（Origin/Referer/Sec-Fetch-Ite）；服务层复核会话与归属；
- 发布前校验既有 13 项 ID 1—13 全部存在且不被改动，数据库与 JSON 原项目集合保持一致；
- 外部错误仅返回固定中文提示，不泄露路径、SQL、栈或凭据。
"""
import hashlib
import json
import re
import sqlite3
import unicodedata
import uuid
from datetime import date
from pathlib import Path

from backend import config
from backend.db import database, heritage_schema, submission_schema, update_heritage
from backend.services import heritage_admin_service as has_
from backend.services import session_service
from backend.services.session_service import SessionError
from backend.utils import time_utils
from backend.utils.rate_limiter import SlidingWindowLimiter

SUBMISSION_STATUSES = submission_schema.SUBMISSION_STATUSES
ACTIVE_STATUSES = submission_schema.ACTIVE_STATUSES
SOURCE_TYPES = submission_schema.SOURCE_TYPES
AUTHORITATIVE_SOURCE_TYPES = frozenset((
    "official_catalog", "government_document", "museum",
    "research_institution", "academic_paper",
))
STATUS_LABELS = {
    "pending": "待初审",
    "initial_passed": "待复审",
    "approved": "审核通过且已发布",
    "rejected": "已驳回",
    "needs_changes": "需要补充",
    "withdrawn": "已撤回",
}
MAX_SOURCES = 5
MAX_REQUEST_BYTES = 32 * 1024
DEFAULT_PAGE_SIZE = 10
MAX_PAGE_SIZE = 50
SUBMISSION_RATE_LIMIT = 5
SUBMISSION_RATE_WINDOW_SECONDS = 3600

# 进程内限流（单进程本地部署；测试可通过 reset_submission_rate_limit 重置）
_submission_limiter = SlidingWindowLimiter(
    limit=SUBMISSION_RATE_LIMIT,
    window_seconds=SUBMISSION_RATE_WINDOW_SECONDS,
)


class SubmissionError(Exception):
    """投稿/审核业务错误：固定 code、中文 message、failure_code 与可选安全数据。"""

    def __init__(self, code: int, message: str, failure_code: str = "operation_failed",
                 data=None):
        super().__init__(message)
        self.code = code
        self.message = message
        self.failure_code = failure_code
        self.data = data


class SubmissionPublishPending(Exception):
    """数据库已提交但 JSON 同步待恢复，接口据此返回 500/50001 + 安全恢复标识。"""

    def __init__(self, publish_id: str, heritage_id: int, submission_id: int):
        super().__init__("submission_publish_pending_recovery")
        self.publish_id = publish_id
        self.heritage_id = heritage_id
        self.submission_id = submission_id


# ---------------------------------------------------------------------------
# 基础工具：时间、文本、URL、日期、归一化、查重
# ---------------------------------------------------------------------------

def _now() -> str:
    return time_utils.format_datetime()


def _row_dict(row) -> dict:
    return has_._row_dict(row)


def reset_submission_rate_limit() -> None:
    """清空投稿限流计数（仅供测试或运维手动解除限流）。"""
    _submission_limiter.reset()


def _has_control_chars(text: str) -> bool:
    return any(ord(ch) < 32 or ord(ch) == 127 for ch in text)


def _clean_text(value, label: str, min_len: int = 1, max_len: int = 1000,
                allow_none: bool = False):
    if value is None:
        if allow_none:
            return None
        raise SubmissionError(40001, "%s不能为空" % label, "invalid_input")
    if not isinstance(value, str):
        raise SubmissionError(40001, "%s必须是字符串" % label, "invalid_input")
    cleaned = value.strip()
    if not cleaned:
        if allow_none:
            return None
        raise SubmissionError(40001, "%s不能为空" % label, "invalid_input")
    if _has_control_chars(cleaned):
        raise SubmissionError(40001, "%s包含非法控制字符" % label, "invalid_input")
    if len(cleaned) < min_len:
        raise SubmissionError(
            40001, "%s长度不能少于%d个字符" % (label, min_len), "invalid_input")
    if len(cleaned) > max_len:
        raise SubmissionError(
            40002, "%s不能超过%d个字符" % (label, max_len), "invalid_input")
    return cleaned


def normalize_name_key(name: str) -> str:
    """名称统一归一化：NFKC + 去除全部空白 + casefold。"""
    if not isinstance(name, str):
        return ""
    text = unicodedata.normalize("NFKC", name)
    text = re.sub(r"\s+", "", text)
    return text.casefold()


def _validate_url(value, label: str = "来源链接") -> str:
    cleaned = _clean_text(value, label, min_len=1, max_len=500)
    if _has_control_chars(cleaned) or any(ch.isspace() for ch in cleaned):
        raise SubmissionError(40001, "%s包含非法字符" % label, "invalid_url")
    if not (cleaned.lower().startswith("http://")
            or cleaned.lower().startswith("https://")):
        raise SubmissionError(40001, "%s仅允许 http/https 地址" % label, "invalid_url")
    from urllib.parse import urlsplit
    try:
        parts = urlsplit(cleaned)
    except ValueError:
        raise SubmissionError(40001, "%s格式不正确" % label, "invalid_url")
    if parts.scheme.lower() not in ("http", "https") or not parts.netloc:
        raise SubmissionError(40001, "%s仅允许 http/https 地址" % label, "invalid_url")
    return cleaned


def _validate_accessed_at(value) -> str:
    if not isinstance(value, str) or len(value) != 10:
        raise SubmissionError(40001, "访问日期格式应为 YYYY-MM-DD", "invalid_date")
    if value[4] != "-" or value[7] != "-" or not (
            value[:4] + value[5:7] + value[8:]).isdigit():
        raise SubmissionError(40001, "访问日期格式应为 YYYY-MM-DD", "invalid_date")
    try:
        parsed = date.fromisoformat(value)
    except ValueError:
        raise SubmissionError(40001, "访问日期不是有效日期", "invalid_date")
    if parsed.isoformat() != value:
        raise SubmissionError(40001, "访问日期格式应为 YYYY-MM-DD", "invalid_date")
    if value > time_utils.today_cn().isoformat():
        raise SubmissionError(40001, "访问日期不能晚于今天", "invalid_date")
    return value


def _reject_unknown_keys(data: dict, allowed: set) -> None:
    if not isinstance(data, dict):
        raise SubmissionError(40001, "请求参数不合法", "invalid_input")
    if not set(data.keys()).issubset(allowed):
        raise SubmissionError(40001, "请求参数不合法", "invalid_input")


def ensure_v16_ready(db_path=None) -> dict:
    """检查数据库是否严格就绪的 v16；否则 503/50312。"""
    info = submission_schema.inspect_database(db_path)
    if (not info.get("db_exists") or not info.get("runtime_ready")
            or info.get("status") not in (
                submission_schema.STATUS_V16_READY_RECORDED,
                submission_schema.STATUS_V16_READY_UNRECORDED)):
        raise SubmissionError(
            50312, "投稿审核功能尚未启用，请先完成数据库升级", "schema_not_ready")
    return info


def _db_path(db_path=None) -> Path:
    return Path(db_path) if db_path is not None else Path(config.DB_PATH)


def _json_path() -> Path:
    return has_._json_path()


def _validate_user_payload(data: dict) -> dict:
    """校验投稿字段（必填/可选/长度/来源 1—5 条/级别依据）。"""
    if not isinstance(data, dict):
        raise SubmissionError(40001, "请求参数不合法", "invalid_input")
    allowed = {
        "name", "category", "region", "level", "description",
        "history", "craft_process", "pattern", "color", "sources",
    }
    _reject_unknown_keys(data, allowed)
    name = _clean_text(data.get("name"), "非遗项目名称", min_len=1, max_len=120)
    category = _clean_text(
        data.get("category"), "分类", min_len=1,
        max_len=heritage_schema.CATEGORY_MAX_LENGTH)
    region = _clean_text(data.get("region"), "地区", min_len=1, max_len=80,
                         allow_none=True)
    level = _clean_text(data.get("level"), "认定级别", min_len=1, max_len=80,
                        allow_none=True)
    description = _clean_text(data.get("description"), "项目简介", min_len=1, max_len=1000)
    history = _clean_text(data.get("history"), "历史", min_len=1, max_len=2000,
                          allow_none=True)
    craft_process = _clean_text(data.get("craft_process"), "工艺", min_len=1,
                                max_len=2000, allow_none=True)
    pattern = _clean_text(data.get("pattern"), "纹样", min_len=1, max_len=2000,
                          allow_none=True)
    color = _clean_text(data.get("color"), "色彩", min_len=1, max_len=2000,
                        allow_none=True)
    sources_raw = data.get("sources")
    if not isinstance(sources_raw, list) or not sources_raw:
        raise SubmissionError(40001, "至少需要提交一条可考证的来源", "invalid_sources")
    if len(sources_raw) > MAX_SOURCES:
        raise SubmissionError(40002, "每次投稿最多提交%d条来源" % MAX_SOURCES,
                              "invalid_sources")
    sources = []
    for index, raw in enumerate(sources_raw, start=1):
        if not isinstance(raw, dict):
            raise SubmissionError(40001, "第%d条来源格式不正确" % index, "invalid_sources")
        _reject_unknown_keys(
            raw, {"title", "publisher", "url", "source_type", "accessed_at", "notes"})
        label = "第%d条来源" % index
        title = _clean_text(raw.get("title"), label + "资料标题", min_len=1, max_len=180)
        publisher = _clean_text(
            raw.get("publisher"), label + "发布机构或作者", min_len=1, max_len=180)
        url = _validate_url(raw.get("url"), label + "原始 URL")
        source_type = raw.get("source_type")
        if not isinstance(source_type, str) or source_type not in SOURCE_TYPES:
            raise SubmissionError(40001, label + "来源类型不合法", "invalid_source_type")
        accessed_at = _validate_accessed_at(raw.get("accessed_at"))
        notes = _clean_text(raw.get("notes"), label + "考证依据", min_len=2, max_len=500)
        sources.append({
            "title": title, "publisher": publisher, "url": url,
            "source_type": source_type, "accessed_at": accessed_at, "notes": notes,
        })
    if level is not None and not any(
            item["source_type"] in AUTHORITATIVE_SOURCE_TYPES for item in sources):
        raise SubmissionError(
            40001,
            "填写认定级别时，至少需要一条官方名录、政府文件、博物馆、研究机构或学术论文来源",
            "invalid_level_evidence")
    summary = _build_source_summary(sources)
    if len(summary) > 2000:
        raise SubmissionError(40002, "来源信息合计过长，请精简标题或机构名称",
                              "invalid_sources")
    return {
        "name": name,
        "name_key": normalize_name_key(name),
        "category": category,
        "region": region,
        "level": level,
        "description": description,
        "history": history,
        "craft_process": craft_process,
        "pattern": pattern,
        "color": color,
        "sources": sources,
    }


def _build_source_summary(sources: list) -> str:
    parts = []
    for source in sources:
        parts.append("%s《%s》（访问日期 %s）" % (
            source["publisher"], source["title"], source["accessed_at"]))
    return "投稿来源：" + "；".join(parts)


def _validate_evidence_ids(raw) -> list:
    if not isinstance(raw, list):
        raise SubmissionError(40001, "证据来源必须是 ID 数组", "invalid_evidence")
    if not raw:
        raise SubmissionError(40001, "审核通过至少需要选择一条证据来源", "invalid_evidence")
    if len(raw) > MAX_SOURCES:
        raise SubmissionError(40001, "证据来源数量不合法", "invalid_evidence")
    ids = []
    for value in raw:
        if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
            raise SubmissionError(40001, "证据来源 ID 不合法", "invalid_evidence")
        if value not in ids:
            ids.append(value)
    return ids


def _check_evidence_belongs(conn, submission_id: int, ids: list) -> list:
    if not ids:
        raise SubmissionError(40001, "审核通过至少需要选择一条证据来源", "invalid_evidence")
    placeholders = ", ".join("?" for _ in ids)
    rows = conn.execute(
        "SELECT id, source_type FROM heritage_submission_source "
        "WHERE submission_id = ? AND id IN (%s)" % placeholders,
        (int(submission_id),) + tuple(ids)).fetchall()
    if {row["id"] for row in rows} != set(ids):
        raise SubmissionError(40001, "证据来源不存在或不属于当前投稿", "invalid_evidence")
    return rows


def _check_authoritative_evidence(conn, submission_id: int, ids: list) -> None:
    """S15.1：复审发布选用的证据必须至少包含一条可考证的权威来源。

    仅有普通网页、自媒体、百科等 other 来源的投稿可以保存与初审，但不能通过复审发布。
    """
    rows = _check_evidence_belongs(conn, submission_id, ids)
    if not any(row["source_type"] in AUTHORITATIVE_SOURCE_TYPES for row in rows):
        raise SubmissionError(
            40001,
            "复审发布至少需要选择一条官方名录、政府文件、博物馆、研究机构或学术论文来源；普通网页或自媒体来源不能单独作为发布依据",
            "untrusted_evidence")


def _validate_review_payload(data: dict, kind: str) -> dict:
    if not isinstance(data, dict):
        raise SubmissionError(40001, "请求参数不合法", "invalid_input")
    if kind in ("initial", "approve"):
        _reject_unknown_keys(data, {"notes", "evidence_source_ids"})
        notes = _clean_text(data.get("notes"), "审核依据", min_len=4, max_len=1000)
        evidence_ids = _validate_evidence_ids(data.get("evidence_source_ids"))
        return {"notes": notes, "evidence_source_ids": evidence_ids}
    _reject_unknown_keys(data, {"reason"})
    reason = _clean_text(data.get("reason"), "审核原因", min_len=2, max_len=500)
    return {"reason": reason}


def _find_duplicate(conn, name_key: str, exclude_submission_id=None):
    """查重：正式 heritage 名称归一化 + 活跃投稿 name_key。返回提示或 None。"""
    row = conn.execute(
        "SELECT id FROM heritage_submission "
        "WHERE name_key = ? AND status IN ('pending', 'initial_passed') "
        "AND (? IS NULL OR id <> ?) LIMIT 1",
        (name_key, exclude_submission_id, exclude_submission_id)).fetchone()
    if row is not None:
        return "active_submission"
    for item in conn.execute("SELECT id, name FROM heritage ORDER BY id ASC").fetchall():
        if normalize_name_key(item["name"] or "") == name_key:
            return "formal_heritage"
    return None


def _revalidate_user(conn, user_id: int, token) -> None:
    if not token:
        raise SubmissionError(40102, "登录会话已失效，请重新登录", "session_invalid")
    try:
        data = session_service.validate_session(token, connection=conn, touch=False)
    except SessionError:
        raise SubmissionError(40102, "登录会话已失效，请重新登录", "session_invalid")
    if data["user"].user_id != int(user_id):
        raise SubmissionError(40102, "登录会话已失效，请重新登录", "session_invalid")


# ---------------------------------------------------------------------------
# 查询与序列化
# ---------------------------------------------------------------------------

def _fetch_submission(conn, submission_id: int):
    row = conn.execute(
        "SELECT * FROM heritage_submission WHERE id = ?", (int(submission_id),)).fetchone()
    return _row_dict(row) if row is not None else None


def _fetch_submission_sources(conn, submission_id: int) -> list:
    rows = conn.execute(
        "SELECT id, submission_id, title, publisher, url, source_type, accessed_at, "
        "       notes, created_at FROM heritage_submission_source "
        "WHERE submission_id = ? ORDER BY id ASC", (int(submission_id),)).fetchall()
    return [_row_dict(row) for row in rows]


def _parse_evidence_value(raw) -> list:
    if raw is None:
        return []
    try:
        value = json.loads(raw)
    except (TypeError, ValueError):
        return []
    if not isinstance(value, list):
        return []
    return [item for item in value if isinstance(item, int) and not isinstance(item, bool)]


def _review_view(row: dict, round_name: str, admin_view: bool,
                 reviewer_username=None) -> dict:
    if round_name == "initial":
        prefix = "initial_review"
        result = row.get("initial_review_result")
        reviewer = row.get("initial_reviewed_by")
        reviewed_at = row.get("initial_reviewed_at")
        notes = row.get("initial_review_notes")
        evidence_raw = row.get("initial_review_evidence_source_ids")
    else:
        prefix = "second_review"
        result = row.get("second_review_result")
        reviewer = row.get("second_reviewed_by")
        reviewed_at = row.get("second_reviewed_at")
        notes = row.get("second_review_notes")
        evidence_raw = row.get("second_review_evidence_source_ids")
    if result is None and reviewed_at is None and not notes:
        return None
    data = {
        "result": result,
        "reviewed_at": reviewed_at,
        "notes": notes,
        "evidence_source_ids": _parse_evidence_value(evidence_raw),
    }
    if admin_view:
        data["reviewed_by"] = reviewer
        data["reviewed_by_username"] = reviewer_username
    return data


def _serialize_submission(conn, row: dict, admin_view: bool = False) -> dict:
    data = {
        "id": row["id"],
        "name": row["name"],
        "category": row["category"],
        "region": row["region"],
        "level": row["level"],
        "description": row["description"],
        "history": row["history"],
        "craft_process": row["craft_process"],
        "pattern": row["pattern"],
        "color": row["color"],
        "status": row["status"],
        "status_label": STATUS_LABELS.get(row["status"], row["status"]),
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
        "withdrawn_at": row["withdrawn_at"],
        "published_heritage_id": row["published_heritage_id"],
        "initial_review": None,
        "second_review": None,
        "sources": _fetch_submission_sources(conn, row["id"]),
    }
    initial_username = None
    second_username = None
    if admin_view:
        data["submitter_user_id"] = row["submitter_user_id"]
        submitter = conn.execute(
            "SELECT id, username, nickname FROM \"user\" WHERE id = ?",
            (row["submitter_user_id"],)).fetchone()
        data["submitter"] = {
            "id": row["submitter_user_id"],
            "username": submitter["username"] if submitter else None,
            "nickname": submitter["nickname"] if submitter else None,
        }
        for key, prefix in (("initial", "initial_reviewed_by"),
                            ("second", "second_reviewed_by")):
            reviewer_id = row.get(prefix)
            if reviewer_id:
                reviewer = conn.execute(
                    "SELECT username FROM \"user\" WHERE id = ?", (reviewer_id,)).fetchone()
                if key == "initial":
                    initial_username = reviewer["username"] if reviewer else None
                else:
                    second_username = reviewer["username"] if reviewer else None
    else:
        data["submitter_user_id"] = row["submitter_user_id"]
    data["initial_review"] = _review_view(row, "initial", admin_view, initial_username)
    data["second_review"] = _review_view(row, "second", admin_view, second_username)
    if row.get("published_heritage_id"):
        published = conn.execute(
            "SELECT id, name FROM heritage WHERE id = ?",
            (row["published_heritage_id"],)).fetchone()
        if published is not None:
            data["published_heritage"] = {
                "id": published["id"], "name": published["name"]}
    if admin_view:
        data["actions"] = {
            "can_initial_review": row["status"] == "pending",
            "can_approve": row["status"] == "initial_passed"
            and row.get("initial_review_result") == "passed",
            "can_reject": row["status"] in ("pending", "initial_passed"),
            "can_needs_changes": row["status"] in ("pending", "initial_passed"),
        }
    else:
        data["can_withdraw"] = row["status"] in ("pending", "needs_changes")
    return data


def _touch_admin(admin) -> None:
    session_service.touch_admin_session(admin.session_id, admin.token_hash)


def _insert_submission_audit(conn, admin_user_id: int, action_type: str,
                             submission_id: int, reason, result: str,
                             detail: dict) -> int:
    detail_json = json.dumps(detail, ensure_ascii=False, separators=(",", ":"))
    if len(detail_json) > 2000:
        raise RuntimeError("submission_audit_detail_too_long")
    safe_reason = None
    if isinstance(reason, str):
        safe_reason = reason.strip()[:200] or None
    cursor = conn.execute(
        "INSERT INTO admin_audit_log "
        "(admin_user_id, action_type, target_type, target_id, reason, "
        " result, request_id, detail_json, created_at) "
        "VALUES (?, ?, 'submission', ?, ?, ?, NULL, ?, ?)",
        (admin_user_id, action_type, str(int(submission_id)), safe_reason,
         result, detail_json, _now()))
    return cursor.lastrowid


def _write_submission_failure_audit(admin_user_id: int, action_type: str,
                                    submission_id: int, reason, error_code: int,
                                    failure_code: str, db_path=None) -> None:
    detail = {"error_code": int(error_code), "failure_code": failure_code}
    try:
        with database.transaction(_db_path(db_path), immediate=True) as conn:
            _insert_submission_audit(
                conn, admin_user_id, action_type, submission_id, reason,
                "failed", detail)
    except Exception as exc:
        print("[投稿审核] 失败审计写入失败：" + type(exc).__name__)


def record_failure_audit(admin_user_id: int, action_type: str,
                         submission_id: int, data, exc: SubmissionError,
                         db_path=None) -> None:
    if getattr(exc, "failure_audited", False):
        return
    reason = None
    if isinstance(data, dict):
        raw = data.get("notes") or data.get("reason")
        if isinstance(raw, str):
            reason = raw.strip()[:500] or None
    _write_submission_failure_audit(
        admin_user_id, action_type, submission_id, reason,
        exc.code, exc.failure_code, db_path)
    try:
        exc.failure_audited = True
    except Exception:
        pass


# ---------------------------------------------------------------------------
# 用户投稿接口
# ---------------------------------------------------------------------------

def create_submission(user_id: int, token: str, data: dict, db_path=None) -> dict:
    ensure_v16_ready(db_path)
    payload = _validate_user_payload(data)
    if not _submission_limiter.allow(str(user_id)):
        raise SubmissionError(42901, "投稿过于频繁，请稍后再试", "rate_limited")
    now = _now()
    try:
        with database.transaction(_db_path(db_path), immediate=True) as conn:
            _revalidate_user(conn, user_id, token)
            duplicate = _find_duplicate(conn, payload["name_key"])
            if duplicate == "formal_heritage":
                raise SubmissionError(
                    40902, "该非遗项目已在正式图录中，无需重复投稿", "duplicate_name")
            if duplicate == "active_submission":
                raise SubmissionError(
                    40902, "已有同名投稿正在审核中，请勿重复提交", "duplicate_name")
            cursor = conn.execute(
                "INSERT INTO heritage_submission "
                "(submitter_user_id, name, name_key, category, region, level, "
                " description, history, craft_process, pattern, color, status, "
                " created_at, updated_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'pending', ?, ?)",
                (int(user_id), payload["name"], payload["name_key"],
                 payload["category"], payload["region"] or "", payload["level"],
                 payload["description"], payload["history"], payload["craft_process"],
                 payload["pattern"], payload["color"], now, now))
            submission_id = cursor.lastrowid
            for source in payload["sources"]:
                conn.execute(
                    "INSERT INTO heritage_submission_source "
                    "(submission_id, title, publisher, url, source_type, accessed_at, "
                    " notes, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                    (submission_id, source["title"], source["publisher"], source["url"],
                     source["source_type"], source["accessed_at"], source["notes"], now))
            row = _fetch_submission(conn, submission_id)
            return _serialize_submission(conn, row, admin_view=False)
    except SubmissionError:
        raise
    except sqlite3.IntegrityError:
        raise SubmissionError(
            40902, "已有同名投稿正在审核中，请勿重复提交", "duplicate_name")
    except sqlite3.Error:
        raise SubmissionError(50001, "服务器内部错误", "database_failed")


def list_my_submissions(user_id: int, page: int = 1, page_size: int = DEFAULT_PAGE_SIZE,
                        db_path=None) -> dict:
    ensure_v16_ready(db_path)
    page = max(1, int(page))
    page_size = max(1, min(int(page_size), MAX_PAGE_SIZE))
    offset = (page - 1) * page_size
    with database.get_connection(_db_path(db_path)) as conn:
        total = conn.execute(
            "SELECT COUNT(*) FROM heritage_submission WHERE submitter_user_id = ?",
            (int(user_id),)).fetchone()[0]
        rows = conn.execute(
            "SELECT * FROM heritage_submission WHERE submitter_user_id = ? "
            "ORDER BY created_at DESC, id DESC LIMIT ? OFFSET ?",
            (int(user_id), page_size, offset)).fetchall()
        items = []
        for row in rows:
            item = _serialize_submission(conn, _row_dict(row), admin_view=False)
            items.append(item)
    return {"items": items, "total": total, "page": page, "page_size": page_size}


def get_my_submission(user_id: int, submission_id: int, db_path=None) -> dict:
    ensure_v16_ready(db_path)
    with database.get_connection(_db_path(db_path)) as conn:
        row = _fetch_submission(conn, submission_id)
        if row is None or int(row["submitter_user_id"]) != int(user_id):
            raise SubmissionError(40401, "投稿不存在", "not_found")
        return _serialize_submission(conn, row, admin_view=False)


def withdraw_submission(user_id: int, token: str, submission_id: int,
                        db_path=None) -> dict:
    ensure_v16_ready(db_path)
    try:
        with database.transaction(_db_path(db_path), immediate=True) as conn:
            _revalidate_user(conn, user_id, token)
            row = _fetch_submission(conn, submission_id)
            if row is None or int(row["submitter_user_id"]) != int(user_id):
                raise SubmissionError(40401, "投稿不存在", "not_found")
            if row["status"] not in ("pending", "needs_changes"):
                raise SubmissionError(
                    40902, "仅待初审或需要补充的投稿可以撤回", "invalid_status")
            now = _now()
            cursor = conn.execute(
                "UPDATE heritage_submission SET status = 'withdrawn', "
                "withdrawn_at = ?, updated_at = ? "
                "WHERE id = ? AND submitter_user_id = ? AND status = ?",
                (now, now, int(submission_id), int(user_id), row["status"]))
            if cursor.rowcount != 1:
                raise SubmissionError(40902, "投稿状态已变化，请刷新后重试", "state_changed")
            updated = _fetch_submission(conn, submission_id)
            return _serialize_submission(conn, updated, admin_view=False)
    except SessionError:
        raise SubmissionError(40102, "登录会话已失效，请重新登录", "session_invalid")
    except SubmissionError:
        raise
    except sqlite3.Error:
        raise SubmissionError(50001, "服务器内部错误", "database_failed")


# ---------------------------------------------------------------------------
# 管理员审核接口
# ---------------------------------------------------------------------------

def list_admin_submissions(q: str = "", status: str = "", page: int = 1,
                           page_size: int = 20, db_path=None) -> dict:
    ensure_v16_ready(db_path)
    page = max(1, int(page))
    page_size = max(1, min(int(page_size), MAX_PAGE_SIZE))
    if status and status not in SUBMISSION_STATUSES:
        raise SubmissionError(40001, "投稿状态筛选不合法", "invalid_input")
    where = []
    params = []
    if status:
        where.append("s.status = ?")
        params.append(status)
    if q:
        where.append("(s.name LIKE ? OR u.username LIKE ? OR u.nickname LIKE ?)")
        like = "%" + q + "%"
        params.extend([like, like, like])
    where_sql = (" WHERE " + " AND ".join(where)) if where else ""
    with database.get_connection(_db_path(db_path)) as conn:
        total = conn.execute(
            "SELECT COUNT(*) FROM heritage_submission s "
            "LEFT JOIN \"user\" u ON u.id = s.submitter_user_id" + where_sql,
            params).fetchone()[0]
        rows = conn.execute(
            "SELECT s.*, u.username AS submitter_username, "
            "u.nickname AS submitter_nickname, "
            "(SELECT COUNT(*) FROM heritage_submission_source src "
            " WHERE src.submission_id = s.id) AS source_count "
            "FROM heritage_submission s "
            "LEFT JOIN \"user\" u ON u.id = s.submitter_user_id" + where_sql +
            " ORDER BY s.created_at DESC, s.id DESC LIMIT ? OFFSET ?",
            params + [page_size, (page - 1) * page_size]).fetchall()
        counts = {name: 0 for name in SUBMISSION_STATUSES}
        for item in conn.execute(
                "SELECT status, COUNT(*) AS c FROM heritage_submission GROUP BY status"):
            if item["status"] in counts:
                counts[item["status"]] = item["c"]
        items = [{
            "id": row["id"],
            "name": row["name"],
            "category": row["category"],
            "region": row["region"],
            "level": row["level"],
            "status": row["status"],
            "status_label": STATUS_LABELS.get(row["status"], row["status"]),
            "submitter_user_id": row["submitter_user_id"],
            "submitter_username": row["submitter_username"],
            "submitter_nickname": row["submitter_nickname"],
            "source_count": row["source_count"],
            "initial_review_result": row["initial_review_result"],
            "second_review_result": row["second_review_result"],
            "published_heritage_id": row["published_heritage_id"],
            "created_at": row["created_at"],
            "updated_at": row["updated_at"],
        } for row in rows]
    return {
        "items": items, "total": total, "page": page, "page_size": page_size,
        "status_counts": counts,
    }


def get_admin_submission(submission_id: int, db_path=None) -> dict:
    ensure_v16_ready(db_path)
    with database.get_connection(_db_path(db_path)) as conn:
        row = _fetch_submission(conn, submission_id)
        if row is None:
            raise SubmissionError(40401, "投稿不存在", "not_found")
        return _serialize_submission(conn, row, admin_view=True)


def initial_review(admin, token: str, submission_id: int, data: dict,
                   db_path=None) -> dict:
    ensure_v16_ready(db_path)
    try:
        payload = _validate_review_payload(data, "initial")
    except SubmissionError as exc:
        _write_submission_failure_audit(
            admin.user_id, "submission.initial_review", submission_id,
            _safe_reason_from_data(data), exc.code, exc.failure_code, db_path)
        exc.failure_audited = True
        raise
    notes = payload["notes"]
    try:
        with database.transaction(_db_path(db_path), immediate=True) as conn:
            has_._revalidate_admin(conn, admin, token)
            row = _fetch_submission(conn, submission_id)
            if row is None:
                raise SubmissionError(40401, "投稿不存在", "not_found")
            if row["status"] != "pending":
                raise SubmissionError(
                    40902, "当前投稿状态不允许初审", "invalid_status")
            if row["initial_review_result"] is not None or row["second_review_result"] is not None:
                raise SubmissionError(
                    40902, "该投稿已有审核记录，不能重复初审", "invalid_status")
            _check_evidence_belongs(conn, submission_id, payload["evidence_source_ids"])
            now = _now()
            evidence_json = json.dumps(payload["evidence_source_ids"])
            cursor = conn.execute(
                "UPDATE heritage_submission SET status = 'initial_passed', "
                "initial_review_result = 'passed', initial_reviewed_by = ?, "
                "initial_reviewed_at = ?, initial_review_notes = ?, "
                "initial_review_evidence_source_ids = ?, updated_at = ? "
                "WHERE id = ? AND status = 'pending'",
                (admin.user_id, now, notes, evidence_json, now, int(submission_id)))
            if cursor.rowcount != 1:
                raise SubmissionError(40902, "投稿状态已变化，请刷新后重试", "state_changed")
            _insert_submission_audit(
                conn, admin.user_id, "submission.initial_review", submission_id,
                notes, "success", {
                    "submission_id": int(submission_id),
                    "from_status": "pending",
                    "to_status": "initial_passed",
                    "review_round": 1,
                    "evidence_source_ids": payload["evidence_source_ids"],
                })
            updated = _fetch_submission(conn, submission_id)
            return _serialize_submission(conn, updated, admin_view=True)
    except SessionError:
        raise
    except SubmissionError as exc:
        if not getattr(exc, "failure_audited", False):
            _write_submission_failure_audit(
                admin.user_id, "submission.initial_review", submission_id,
                notes, exc.code, exc.failure_code, db_path)
            exc.failure_audited = True
        raise
    except sqlite3.Error:
        exc = SubmissionError(50001, "服务器内部错误", "database_failed")
        _write_submission_failure_audit(
            admin.user_id, "submission.initial_review", submission_id,
            notes, exc.code, exc.failure_code, db_path)
        exc.failure_audited = True
        raise exc


def _safe_reason_from_data(data) -> str:
    if isinstance(data, dict):
        for key in ("reason", "notes"):
            value = data.get(key)
            if isinstance(value, str) and value.strip():
                return value.strip()[:500]
    return ""


def _negative_review(admin, token: str, submission_id: int, data: dict,
                     target_status: str, action_type: str, db_path=None) -> dict:
    ensure_v16_ready(db_path)
    try:
        payload = _validate_review_payload(data, target_status)
    except SubmissionError as exc:
        _write_submission_failure_audit(
            admin.user_id, action_type, submission_id,
            _safe_reason_from_data(data), exc.code, exc.failure_code, db_path)
        exc.failure_audited = True
        raise
    reason = payload["reason"]
    result_value = "rejected" if target_status == "rejected" else "needs_changes"
    try:
        with database.transaction(_db_path(db_path), immediate=True) as conn:
            has_._revalidate_admin(conn, admin, token)
            row = _fetch_submission(conn, submission_id)
            if row is None:
                raise SubmissionError(40401, "投稿不存在", "not_found")
            old_status = row["status"]
            if old_status not in ("pending", "initial_passed"):
                raise SubmissionError(
                    40902, "当前投稿状态不允许此审核操作", "invalid_status")
            now = _now()
            if old_status == "pending":
                review_round = 1
                cursor = conn.execute(
                    "UPDATE heritage_submission SET status = ?, "
                    "initial_review_result = ?, initial_reviewed_by = ?, "
                    "initial_reviewed_at = ?, initial_review_notes = ?, "
                    "initial_review_evidence_source_ids = '[]', updated_at = ? "
                    "WHERE id = ? AND status = 'pending'",
                    (target_status, result_value, admin.user_id, now, reason, now,
                     int(submission_id)))
            else:
                review_round = 2
                cursor = conn.execute(
                    "UPDATE heritage_submission SET status = ?, "
                    "second_review_result = ?, second_reviewed_by = ?, "
                    "second_reviewed_at = ?, second_review_notes = ?, "
                    "second_review_evidence_source_ids = '[]', updated_at = ? "
                    "WHERE id = ? AND status = 'initial_passed'",
                    (target_status, result_value, admin.user_id, now, reason, now,
                     int(submission_id)))
            if cursor.rowcount != 1:
                raise SubmissionError(40902, "投稿状态已变化，请刷新后重试", "state_changed")
            _insert_submission_audit(
                conn, admin.user_id, action_type, submission_id, reason, "success", {
                    "submission_id": int(submission_id),
                    "from_status": old_status,
                    "to_status": target_status,
                    "review_round": review_round,
                })
            updated = _fetch_submission(conn, submission_id)
            return _serialize_submission(conn, updated, admin_view=True)
    except SessionError:
        raise
    except SubmissionError as exc:
        if not getattr(exc, "failure_audited", False):
            _write_submission_failure_audit(
                admin.user_id, action_type, submission_id, reason,
                exc.code, exc.failure_code, db_path)
            exc.failure_audited = True
        raise
    except sqlite3.Error:
        exc = SubmissionError(50001, "服务器内部错误", "database_failed")
        _write_submission_failure_audit(
            admin.user_id, action_type, submission_id, reason,
            exc.code, exc.failure_code, db_path)
        exc.failure_audited = True
        raise exc


def reject_submission(admin, token: str, submission_id: int, data: dict,
                      db_path=None) -> dict:
    return _negative_review(
        admin, token, submission_id, data, "rejected", "submission.reject", db_path)


def needs_changes_submission(admin, token: str, submission_id: int, data: dict,
                             db_path=None) -> dict:
    return _negative_review(
        admin, token, submission_id, data, "needs_changes",
        "submission.needs_changes", db_path)


# ---------------------------------------------------------------------------
# 发布新项目：复用发布锁、备份、摘要、原子 JSON 与恢复
# ---------------------------------------------------------------------------

def _next_id(conn, table: str) -> int:
    max_id = 0
    try:
        row = conn.execute("SELECT COALESCE(MAX(id), 0) FROM \"%s\"" % table).fetchone()
        max_id = int(row[0] or 0)
    except sqlite3.Error:
        pass
    seq = 0
    try:
        seq_row = conn.execute(
            "SELECT seq FROM sqlite_sequence WHERE name = ?", (table,)).fetchone()
        if seq_row is not None:
            seq = int(seq_row[0] or 0)
    except sqlite3.Error:
        pass
    return max(max_id, seq) + 1


def _canonical_json(value) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _item_digest(item: dict) -> str:
    return hashlib.sha256(_canonical_json(item).encode("utf-8")).hexdigest()


def _json_items_map(payload: dict) -> dict:
    if not isinstance(payload, dict) or not isinstance(payload.get("items"), list):
        raise RuntimeError("json_payload_invalid")
    mapping = {}
    for item in payload["items"]:
        if not isinstance(item, dict):
            raise RuntimeError("json_item_invalid")
        item_id = item.get("id")
        if isinstance(item_id, bool) or not isinstance(item_id, int) or item_id <= 0:
            raise RuntimeError("json_item_id_invalid")
        if item_id in mapping:
            raise RuntimeError("json_duplicate_id")
        mapping[item_id] = item
    return mapping


def _consistency(db_path=None) -> dict:
    try:
        return update_heritage.check_consistency(_db_path(db_path), _json_path())
    except Exception:
        return {"consistent": False, "error": "consistency_failed"}


def _snapshot_existing(conn, payload: dict) -> dict:
    """记录发布前的既有正式项目摘要与 JSON 项目摘要（含基线 13 项与已发布新项）。"""
    existing_ids = [row[0] for row in conn.execute(
        "SELECT id FROM heritage ORDER BY id ASC").fetchall()]
    if not set(has_.BASELINE_HERITAGE_IDS).issubset(set(existing_ids)):
        raise SubmissionError(
            40902, "既有 13 项非遗资料不完整，已中止发布", "heritage_baseline_invalid")
    db_digests = {int(i): has_.formal_digest(conn, int(i)) for i in existing_ids}
    json_map = _json_items_map(payload)
    if not set(has_.BASELINE_HERITAGE_IDS).issubset(set(json_map)):
        raise SubmissionError(
            40902, "JSON 中既有 13 项非遗资料不完整，已中止发布",
            "heritage_baseline_invalid")
    json_digests = {int(i): _item_digest(item) for i, item in json_map.items()}
    return {
        "existing_ids": [int(i) for i in existing_ids],
        "db_digests": db_digests,
        "json_digests": json_digests,
        "payload": payload,
    }


def _verify_existing_unchanged(conn, snapshot: dict, *, check_db=True,
                               extra_ids=()) -> None:
    if check_db:
        current_ids = {int(row[0]) for row in conn.execute(
            "SELECT id FROM heritage ORDER BY id ASC").fetchall()}
        if current_ids != set(snapshot["existing_ids"]) | set(extra_ids):
            raise RuntimeError("existing_heritage_set_changed")
        for heritage_id, digest in snapshot["db_digests"].items():
            if has_.formal_digest(conn, heritage_id) != digest:
                raise RuntimeError("existing_heritage_changed")


def _verify_json_existing_unchanged(payload: dict, snapshot: dict) -> None:
    current = _json_items_map(payload)
    for item_id, digest in snapshot["json_digests"].items():
        if item_id not in current or _item_digest(current[item_id]) != digest:
            raise RuntimeError("existing_json_changed")


def _new_heritage_row(submission: dict, sources_summary: str,
                      heritage_id: int) -> dict:
    return {
        "id": int(heritage_id),
        "name": submission["name"],
        "category": submission["category"],
        "level": submission["level"],
        # 地区允许按资料实际情况留空：正式表与 JSON 均以 NULL 表示未填写
        "region": submission["region"] or None,
        "description": submission["description"],
        "history": submission["history"],
        "craft_process": submission["craft_process"],
        "pattern": submission["pattern"],
        "color": submission["color"],
        "source": sources_summary,
        "cover_file_id": None,
    }


def _predicted_formal_sources(submission_sources: list, next_source_id: int) -> list:
    rows = []
    for offset, source in enumerate(submission_sources):
        rows.append({
            "id": int(next_source_id + offset),
            "title": source["title"],
            "publisher": source["publisher"],
            "url": source["url"],
            "source_type": source["source_type"],
            "accessed_at": source["accessed_at"],
            "notes": source["notes"],
        })
    return rows


def _build_new_target_json_bytes(current_payload: dict, target_row: dict,
                                 date_str: str) -> tuple:
    """在现有 JSON 中新增（或恢复时替换）目标项目，保留其余项目与字段不变。"""
    if not isinstance(current_payload, dict) or not isinstance(
            current_payload.get("items"), list):
        raise RuntimeError("json_payload_invalid")
    payload = json.loads(json.dumps(current_payload, ensure_ascii=False))
    fields = ("name",) + has_.UPDATABLE_FIELDS
    target_id = int(target_row["id"])
    found_index = None
    for index, item in enumerate(payload["items"]):
        if isinstance(item, dict) and item.get("id") == target_id:
            found_index = index
            break
    if found_index is None:
        item = {"id": target_id}
        for field in fields:
            value = target_row.get(field)
            if value is None or value == "":
                continue
            item[field] = value
        if not item.get("name") or not item.get("category") or not item.get("source"):
            raise RuntimeError("json_item_required_missing")
        payload["items"].append(item)
    else:
        item = payload["items"][found_index]
        for field in fields:
            value = target_row.get(field)
            if value is None or value == "":
                item.pop(field, None)
            else:
                item[field] = value
    payload["updated_at"] = date_str
    data = (json.dumps(payload, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
    return data, payload


def _submission_row_digest(conn, submission: dict, heritage_id: int,
                           sources: list) -> str:
    row = _new_heritage_row(submission, _build_source_summary(sources), heritage_id)
    formal_sources = [{
        "id": item["id"], "title": item["title"], "publisher": item["publisher"],
        "url": item["url"], "source_type": item["source_type"],
        "accessed_at": item["accessed_at"], "notes": item["notes"],
    } for item in sources]
    return has_._canonical_digest(has_._digest_payload(row, formal_sources, []))


def _formal_sync_audit_exists(conn, submission_id: int, publish_id: str) -> bool:
    pattern = '%"publish_id":"' + publish_id + '"%'
    row = conn.execute(
        "SELECT 1 FROM admin_audit_log "
        "WHERE action_type = 'submission.approve.sync' AND result = 'success' "
        "  AND target_type = 'submission' AND target_id = ? "
        "  AND detail_json LIKE ? LIMIT 1",
        (str(int(submission_id)), pattern)).fetchone()
    return row is not None


def _write_submission_sync_audit(admin, token, submission_id: int,
                                 heritage_id: int, publish_id: str,
                                 target_digest: str, json_synced: bool,
                                 reason: str, db_path=None) -> None:
    with database.transaction(_db_path(db_path), immediate=True) as conn:
        has_._revalidate_admin(conn, admin, token)
        if not _formal_sync_audit_exists(conn, submission_id, publish_id):
            _insert_submission_audit(
                conn, admin.user_id, "submission.approve.sync", submission_id,
                reason, "success", {
                    "submission_id": int(submission_id),
                    "heritage_id": int(heritage_id),
                    "publish_id": publish_id,
                    "target_digest": target_digest,
                    "json_synced": bool(json_synced),
                })


def _write_recovery_sync_audit_if_possible(admin, token, submission_id, heritage_id,
                                           publish_id, target_digest, json_synced,
                                           reason, db_path):
    try:
        _write_submission_sync_audit(
            admin, token, submission_id, heritage_id, publish_id,
            target_digest, json_synced, reason, db_path)
    except Exception:
        pass


def _cleanup_paths(*paths) -> None:
    for path in paths:
        try:
            if path is not None and Path(path).exists():
                Path(path).unlink()
        except OSError:
            pass


def _submission_journal_path(submission_id: int) -> Path:
    return has_._publish_dir() / ("submission_%d.json" % int(submission_id))


def _mark_submission_journal(path: Path, journal: dict) -> None:
    journal["updated_at"] = _now()
    has_._atomic_write_json(path, journal)


def _submission_recover_result(publish_id, submission_id, heritage_id, phase,
                               action, json_synced, recovered, blocked=False, **extra):
    result = {
        "publish_id": publish_id,
        "submission_id": submission_id,
        "heritage_id": heritage_id,
        "phase": phase,
        "action": action,
        "json_synced": bool(json_synced),
        "recovered": bool(recovered),
        "blocked": bool(blocked),
    }
    result.update(extra)
    return result


def _is_sha256_hex(value) -> bool:
    return (isinstance(value, str) and len(value) == 64
            and all(ch in "0123456789abcdef" for ch in value))


def _mark_submission_needs_attention(path: Path, journal: dict, code: str) -> None:
    try:
        journal["phase"] = "needs_attention"
        journal["last_error_code"] = code
        journal["attempts"] = int(journal.get("attempts") or 0) + 1
        _mark_submission_journal(path, journal)
    except Exception:
        pass


def _submission_committed_state(conn, submission_id: int, heritage_id: int,
                                target_digest: str):
    submission = _fetch_submission(conn, submission_id)
    if submission is None:
        return "submission_missing", submission
    heritage = _row_dict(conn.execute(
        "SELECT * FROM heritage WHERE id = ?", (int(heritage_id),)).fetchone()) \
        if conn.execute("SELECT 1 FROM heritage WHERE id = ?",
                        (int(heritage_id),)).fetchone() else None
    if (submission["status"] == "approved"
            and int(submission.get("published_heritage_id") or 0) == int(heritage_id)
            and heritage is not None
            and has_.formal_digest(conn, int(heritage_id)) == target_digest):
        return "committed", submission
    if (submission["status"] == "initial_passed"
            and submission.get("published_heritage_id") is None
            and heritage is None):
        return "uncommitted", submission
    return "concurrent_change", submission


def recover_submission_record(path: Path, record: dict, admin, token,
                              db_path=None,
                              audit_reason: str = "恢复未完成投稿发布") -> dict:
    """恢复单条投稿发布记录；由 heritage_admin_service 的发布恢复统一分派。"""
    publish_id = record.get("publish_id") if isinstance(record, dict) else None
    submission_id = record.get("submission_id") if isinstance(record, dict) else None
    heritage_id = record.get("heritage_id") if isinstance(record, dict) else None
    phase = record.get("phase") if isinstance(record, dict) else None
    target_digest = record.get("target_digest") if isinstance(record, dict) else None
    target_json_sha = record.get("target_json_sha256") if isinstance(record, dict) else None
    if (not isinstance(publish_id, str) or not publish_id
            or isinstance(submission_id, bool) or not isinstance(submission_id, int)
            or submission_id <= 0
            or isinstance(heritage_id, bool) or not isinstance(heritage_id, int)
            or heritage_id <= 0
            or not _is_sha256_hex(target_digest)
            or not _is_sha256_hex(target_json_sha)):
        return _submission_recover_result(
            publish_id or path.stem, submission_id, heritage_id,
            "corrupt", "manual_required", False, False, blocked=True,
            blockers=["publish_record_corrupt"])
    if phase == "needs_attention":
        return _submission_recover_result(
            publish_id, submission_id, heritage_id, "needs_attention",
            "manual_required", False, False, blocked=True,
            blockers=["needs_attention"],
            backup_name=record.get("backup_name"),
            last_error_code=record.get("last_error_code"))
    if phase == "done":
        _cleanup_paths(path, has_._json_temp_path(publish_id))
        return _submission_recover_result(
            publish_id, submission_id, heritage_id, "done",
            "cleanup_done", True, True)
    try:
        with database.get_connection(_db_path(db_path)) as conn:
            state, submission = _submission_committed_state(
                conn, submission_id, heritage_id, target_digest)
    except Exception:
        _mark_submission_needs_attention(path, record, "db_read_failed")
        return _submission_recover_result(
            publish_id, submission_id, heritage_id, "needs_attention",
            "manual_required", False, False, blocked=True,
            blockers=["db_read_failed"], backup_name=record.get("backup_name"))

    if state == "committed":
        try:
            with database.get_connection(_db_path(db_path)) as conn:
                db_row = _row_dict(conn.execute(
                    "SELECT * FROM heritage WHERE id = ?",
                    (int(heritage_id),)).fetchone())
            current_payload = json.loads(_json_path().read_text(encoding="utf-8"))
            date_str = (record.get("created_at")
                        or time_utils.today_cn().isoformat())[:10]
            rebuilt_bytes, _ = _build_new_target_json_bytes(
                current_payload, db_row, date_str)
            if hashlib.sha256(rebuilt_bytes).hexdigest() != target_json_sha:
                raise RuntimeError("json_target_mismatch")
        except Exception:
            _mark_submission_needs_attention(path, record, "json_target_mismatch")
            _write_submission_failure_audit(
                admin.user_id, "submission.approve.sync", submission_id,
                audit_reason, 50001, "json_target_mismatch", db_path)
            return _submission_recover_result(
                publish_id, submission_id, heritage_id, "needs_attention",
                "manual_required", False, False, blocked=True,
                blockers=["json_target_mismatch"], backup_name=record.get("backup_name"))
        try:
            has_._sync_json_bytes(publish_id, rebuilt_bytes)
            consistency = _consistency(db_path)
            if not consistency.get("consistent") or consistency.get("duplicate_ids"):
                raise RuntimeError("consistency_failed")
        except Exception as exc:
            if str(exc) == "consistency_failed":
                code = "consistency_failed"
                _mark_submission_needs_attention(path, record, code)
                phase_now, blockers = "needs_attention", [code]
            else:
                try:
                    record["phase"] = "json_syncing"
                    record["last_error_code"] = "json_sync_failed"
                    record["attempts"] = int(record.get("attempts") or 0) + 1
                    _mark_submission_journal(path, record)
                except Exception:
                    pass
                phase_now, blockers = "json_syncing", ["json_sync_failed"]
            _write_submission_failure_audit(
                admin.user_id, "submission.approve.sync", submission_id,
                audit_reason, 50001, blockers[0], db_path)
            return _submission_recover_result(
                publish_id, submission_id, heritage_id, phase_now,
                "retry_failed", False, False, blocked=True, blockers=blockers,
                backup_name=record.get("backup_name"))
        try:
            _write_submission_sync_audit(
                admin, token, submission_id, heritage_id, publish_id,
                target_digest, True, audit_reason, db_path)
        except Exception:
            try:
                record["phase"] = "json_syncing"
                record["last_error_code"] = "sync_audit_failed"
                record["attempts"] = int(record.get("attempts") or 0) + 1
                _mark_submission_journal(path, record)
            except Exception:
                pass
            _write_submission_failure_audit(
                admin.user_id, "submission.approve.sync", submission_id,
                audit_reason, 50001, "sync_audit_failed", db_path)
            return _submission_recover_result(
                publish_id, submission_id, heritage_id, "json_syncing",
                "retry_failed", True, False, blocked=True,
                blockers=["sync_audit_failed"], backup_name=record.get("backup_name"))
        try:
            record["phase"] = "done"
            record["attempts"] = int(record.get("attempts") or 0) + 1
            record["last_error_code"] = None
            _mark_submission_journal(path, record)
        except Exception:
            pass
        _cleanup_paths(path, has_._json_temp_path(publish_id))
        return _submission_recover_result(
            publish_id, submission_id, heritage_id, "done",
            "sync_completed", True, True)

    if state == "uncommitted":
        _cleanup_paths(path, has_._json_temp_path(publish_id))
        _write_recovery_sync_audit_if_possible(
            admin, token, submission_id, heritage_id, publish_id,
            target_digest, False, audit_reason, db_path)
        return _submission_recover_result(
            publish_id, submission_id, heritage_id, "discarded",
            "discarded_prepared", False, True)

    code = "submission_missing" if state == "submission_missing" else "concurrent_change"
    _mark_submission_needs_attention(path, record, code)
    _write_submission_failure_audit(
        admin.user_id, "submission.approve.sync", submission_id,
        audit_reason, 40902 if code == "concurrent_change" else 40401, code, db_path)
    return _submission_recover_result(
        publish_id, submission_id, heritage_id, "needs_attention",
        "manual_required", False, False, blocked=True, blockers=[code],
        backup_name=record.get("backup_name"))


def approve_submission(admin, token: str, submission_id: int, data: dict,
                       db_path=None) -> dict:
    """复审通过并发布新项目：两轮审核分步，发布复用锁/备份/摘要/原子 JSON/恢复。"""
    ensure_v16_ready(db_path)
    try:
        payload = _validate_review_payload(data, "approve")
    except SubmissionError as exc:
        _write_submission_failure_audit(
            admin.user_id, "submission.approve", submission_id,
            _safe_reason_from_data(data), exc.code, exc.failure_code, db_path)
        exc.failure_audited = True
        raise
    notes = payload["notes"]
    final_evidence_ids = payload["evidence_source_ids"]
    temp_path = None
    journal_path = None
    journal = None
    try:
        with has_._file_lock(has_._publish_lock_path()):
            recovery_results = has_._recover_all_locked(
                admin, token, db_path, audit_reason="投稿发布前自动恢复")
            blocked = [r for r in recovery_results if r.get("blocked")]
            if blocked:
                first = blocked[0]
                raise SubmissionError(
                    40902, "存在待人工核对的发布记录，已暂停发布", "publish_paused",
                    data={
                        "publish_id": first.get("publish_id"),
                        "blocked_reason": (first.get("blockers") or ["publish_paused"])[0],
                    })
            # 2. 只读预检
            with database.get_connection(_db_path(db_path)) as conn:
                has_._revalidate_admin(conn, admin, token)
                submission = _fetch_submission(conn, submission_id)
                if submission is None:
                    raise SubmissionError(40401, "投稿不存在", "not_found")
                if submission["status"] == "approved":
                    raise SubmissionError(
                        40902, "该投稿已发布，请勿重复操作", "already_published")
                if (submission["status"] != "initial_passed"
                        or submission.get("initial_review_result") != "passed"
                        or not submission.get("initial_reviewed_by")
                        or not submission.get("initial_reviewed_at")
                        or not submission.get("initial_review_notes")):
                    raise SubmissionError(
                        40902, "仅初审通过的投稿可以复审发布", "invalid_status")
                _check_authoritative_evidence(conn, submission_id, final_evidence_ids)
                duplicate = _find_duplicate(
                    conn, submission["name_key"], exclude_submission_id=submission_id)
                if duplicate is not None:
                    raise SubmissionError(
                        40902, "已存在同名正式项目或审核中投稿，不能重复发布",
                        "duplicate_name")
                submission_sources = _fetch_submission_sources(conn, submission_id)
                now = _now()
                date_str = now[:10]
                payload_obj = json.loads(_json_path().read_text(encoding="utf-8"))
                consistency_before = _consistency(db_path)
                if not consistency_before.get("consistent") or consistency_before.get(
                        "duplicate_ids"):
                    raise SubmissionError(
                        40902, "当前非遗资料数据库与 JSON 不一致，已中止发布",
                        "consistency_precheck_failed")
                snapshot = _snapshot_existing(conn, payload_obj)
                json_before_sha = has_._sha256_file(_json_path())
                predicted_heritage_id = _next_id(conn, "heritage")
                predicted_source_start = _next_id(conn, "heritage_source_record")
                source_summary = _build_source_summary(submission_sources)
                target_row = _new_heritage_row(
                    submission, source_summary, predicted_heritage_id)
                predicted_sources = _predicted_formal_sources(
                    submission_sources, predicted_source_start)
                target_digest = has_._canonical_digest(
                    has_._digest_payload(target_row, predicted_sources, []))
                target_bytes, _new_payload = _build_new_target_json_bytes(
                    payload_obj, target_row, date_str)
                _verify_json_existing_unchanged(_new_payload, snapshot)
                target_json_sha = hashlib.sha256(target_bytes).hexdigest()

            # 3. 备份 + 临时 JSON + prepared 发布记录
            try:
                backup = has_._create_backup_bundle(0, db_path)
                publish_id = "subpub_%d_%s" % (
                    int(submission_id), uuid.uuid4().hex[:16])
                temp_path = has_._json_temp_path(publish_id)
                has_._write_temp_bytes(temp_path, target_bytes)
                if has_._sha256_file(temp_path) != target_json_sha:
                    raise SubmissionError(
                        50001, "服务器内部错误", "temp_json_verify_failed")
                journal = {
                    "kind": "submission_publish",
                    "publish_id": publish_id,
                    "submission_id": int(submission_id),
                    "heritage_id": int(predicted_heritage_id),
                    "admin_user_id": admin.user_id,
                    "reason": notes[:200],
                    "target_digest": target_digest,
                    "target_json_sha256": target_json_sha,
                    "json_before_sha256": json_before_sha,
                    "backup_name": backup["name"],
                    "backup_sha256": backup["sha256"],
                    "audit_id": None,
                    "phase": "prepared",
                    "attempts": 0,
                    "last_error_code": None,
                    "created_at": now,
                    "updated_at": now,
                }
                journal_path = _submission_journal_path(submission_id)
                has_._atomic_write_json(journal_path, journal)
            except SubmissionError:
                _cleanup_paths(temp_path, journal_path)
                raise
            except Exception:
                _cleanup_paths(temp_path, journal_path)
                raise SubmissionError(50001, "服务器内部错误", "prepare_failed")

            # 4. 数据库事务：复核 + 创建正式项目/来源/两条审核记录 + 投稿状态 + 审计
            try:
                with database.transaction(_db_path(db_path), immediate=True) as conn:
                    has_._revalidate_admin(conn, admin, token)
                    current_journal = json.loads(
                        journal_path.read_text(encoding="utf-8"))
                    if (current_journal.get("publish_id") != publish_id
                            or current_journal.get("phase") != "prepared"):
                        raise SubmissionError(
                            40902, "发布记录状态已变化，请重新读取", "publish_state_changed")
                    submission_now = _fetch_submission(conn, submission_id)
                    if submission_now is None:
                        raise SubmissionError(40401, "投稿不存在", "not_found")
                    if submission_now["status"] != "initial_passed":
                        if submission_now["status"] == "approved":
                            raise SubmissionError(
                                40902, "该投稿已发布，请勿重复操作", "already_published")
                        raise SubmissionError(
                            40902, "投稿状态已变化，请刷新后重试", "invalid_status")
                    if (submission_now.get("initial_review_result") != "passed"
                            or not submission_now.get("initial_reviewed_by")
                            or not submission_now.get("initial_reviewed_at")
                            or not submission_now.get("initial_review_notes")):
                        raise SubmissionError(
                            40902, "初审记录不完整，不能发布", "invalid_status")
                    _check_authoritative_evidence(conn, submission_id, final_evidence_ids)
                    duplicate_now = _find_duplicate(
                        conn, submission_now["name_key"],
                        exclude_submission_id=submission_id)
                    if duplicate_now is not None:
                        raise SubmissionError(
                            40902, "已存在同名正式项目或审核中投稿，不能重复发布",
                            "duplicate_name")
                    if has_._sha256_file(_json_path()) != json_before_sha:
                        raise SubmissionError(
                            40902, "JSON 资料在发布前发生变化，请重试",
                            "json_changed")
                    _verify_existing_unchanged(conn, snapshot, check_db=True)
                    if _next_id(conn, "heritage") != predicted_heritage_id:
                        raise RuntimeError("heritage_id_changed")
                    if _next_id(conn, "heritage_source_record") != predicted_source_start:
                        raise RuntimeError("source_id_changed")
                    commit_now = _now()
                    cursor = conn.execute(
                        "INSERT INTO heritage "
                        "(id, name, category, level, region, description, history, "
                        " craft_process, pattern, color, cover_file_id, source, created_at) "
                        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, NULL, ?, ?)",
                        (predicted_heritage_id, target_row["name"],
                         target_row["category"], target_row["level"],
                         target_row["region"], target_row["description"],
                         target_row["history"], target_row["craft_process"],
                         target_row["pattern"], target_row["color"],
                         target_row["source"], commit_now))
                    if cursor.lastrowid != predicted_heritage_id:
                        raise RuntimeError("heritage_insert_id_mismatch")
                    source_map = {}
                    actual_source_ids = []
                    for source in submission_sources:
                        source_cursor = conn.execute(
                            "INSERT INTO heritage_source_record "
                            "(heritage_id, title, publisher, url, source_type, "
                            " accessed_at, notes, created_by, created_at) "
                            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                            (predicted_heritage_id, source["title"],
                             source["publisher"], source["url"], source["source_type"],
                             source["accessed_at"], source["notes"],
                             admin.user_id, commit_now))
                        actual_source_ids.append(source_cursor.lastrowid)
                        source_map[source["id"]] = source_cursor.lastrowid
                    if actual_source_ids != [item["id"] for item in predicted_sources]:
                        raise RuntimeError("source_insert_id_mismatch")
                    actual_digest = has_.formal_digest(conn, predicted_heritage_id)
                    if actual_digest != target_digest:
                        raise RuntimeError("post_insert_digest_mismatch")
                    initial_evidence = _parse_evidence_value(
                        submission_now.get("initial_review_evidence_source_ids"))
                    if not initial_evidence:
                        raise SubmissionError(
                            40902, "初审证据来源记录缺失，不能发布", "invalid_status")
                    mapped_initial = []
                    for source_id in initial_evidence:
                        if source_id not in source_map:
                            raise SubmissionError(
                                40902, "初审证据来源与投稿来源不一致", "invalid_evidence")
                        mapped_initial.append(source_map[source_id])
                    mapped_final = [source_map[source_id] for source_id in final_evidence_ids]
                    conn.execute(
                        "INSERT INTO heritage_review_record "
                        "(heritage_id, review_round, result, content_digest, "
                        " evidence_source_ids, notes, reviewer_admin_id, created_at) "
                        "VALUES (?, 1, 'passed', ?, ?, ?, ?, ?)",
                        (predicted_heritage_id, target_digest,
                         json.dumps(mapped_initial), submission_now["initial_review_notes"],
                         submission_now["initial_reviewed_by"],
                         submission_now["initial_reviewed_at"]))
                    conn.execute(
                        "INSERT INTO heritage_review_record "
                        "(heritage_id, review_round, result, content_digest, "
                        " evidence_source_ids, notes, reviewer_admin_id, created_at) "
                        "VALUES (?, 2, 'passed', ?, ?, ?, ?, ?)",
                        (predicted_heritage_id, target_digest,
                         json.dumps(mapped_final), notes, admin.user_id, commit_now))
                    update_cursor = conn.execute(
                        "UPDATE heritage_submission SET status = 'approved', "
                        "second_review_result = 'passed', second_reviewed_by = ?, "
                        "second_reviewed_at = ?, second_review_notes = ?, "
                        "second_review_evidence_source_ids = ?, "
                        "published_heritage_id = ?, updated_at = ? "
                        "WHERE id = ? AND status = 'initial_passed'",
                        (admin.user_id, commit_now, notes,
                         json.dumps(final_evidence_ids),
                         predicted_heritage_id, commit_now, int(submission_id)))
                    if update_cursor.rowcount != 1:
                        raise RuntimeError("submission_status_update_failed")
                    _verify_existing_unchanged(
                        conn, snapshot, check_db=True,
                        extra_ids=(predicted_heritage_id,))
                    audit_id = _insert_submission_audit(
                        conn, admin.user_id, "submission.approve", submission_id,
                        notes, "success", {
                            "submission_id": int(submission_id),
                            "heritage_id": int(predicted_heritage_id),
                            "publish_id": publish_id,
                            "from_status": "initial_passed",
                            "to_status": "approved",
                            "target_digest": target_digest,
                            "backup_name": backup["name"],
                            "backup_sha256": backup["sha256"],
                            "stage": "db_committed",
                            "json_synced": False,
                        })
                    journal["audit_id"] = audit_id
            except Exception as exc:
                _cleanup_paths(temp_path, journal_path)
                if isinstance(exc, (SubmissionError, SessionError)):
                    raise
                raise SubmissionError(50001, "服务器内部错误", "transaction_failed")

            # 5. 提交后 JSON 同步（失败保留记录并暂停，可恢复）
            try:
                journal["phase"] = "db_committed"
                journal["attempts"] = int(journal.get("attempts") or 0) + 1
                _mark_submission_journal(journal_path, journal)
                journal["phase"] = "json_syncing"
                _mark_submission_journal(journal_path, journal)
                with database.get_connection(_db_path(db_path)) as conn:
                    db_row = _row_dict(conn.execute(
                        "SELECT * FROM heritage WHERE id = ?",
                        (int(predicted_heritage_id),)).fetchone())
                    if has_.formal_digest(conn, predicted_heritage_id) != target_digest:
                        raise RuntimeError("post_commit_digest_mismatch")
                current_payload = json.loads(_json_path().read_text(encoding="utf-8"))
                rebuilt_bytes, rebuilt_payload = _build_new_target_json_bytes(
                    current_payload, db_row, date_str)
                if hashlib.sha256(rebuilt_bytes).hexdigest() != target_json_sha:
                    raise RuntimeError("target_json_hash_mismatch")
                _verify_json_existing_unchanged(rebuilt_payload, snapshot)
                has_._sync_json_bytes(publish_id, rebuilt_bytes)
                consistency_after = _consistency(db_path)
                if not consistency_after.get("consistent") or consistency_after.get(
                        "duplicate_ids"):
                    raise RuntimeError("post_sync_consistency_failed")
                _write_submission_sync_audit(
                    admin, token, submission_id, predicted_heritage_id,
                    publish_id, target_digest, True, notes, db_path)
                journal["phase"] = "done"
                journal["last_error_code"] = None
                _mark_submission_journal(journal_path, journal)
                _cleanup_paths(journal_path, temp_path)
            except Exception:
                try:
                    journal["phase"] = "json_syncing"
                    journal["last_error_code"] = "json_sync_failed"
                    journal["attempts"] = int(journal.get("attempts") or 0) + 1
                    _mark_submission_journal(journal_path, journal)
                except Exception:
                    pass
                _write_submission_failure_audit(
                    admin.user_id, "submission.approve.sync", submission_id,
                    notes, 50001, "json_sync_failed", db_path)
                raise SubmissionPublishPending(
                    publish_id, predicted_heritage_id, submission_id)
            return {
                "submission_id": int(submission_id),
                "heritage_id": int(predicted_heritage_id),
                "publish_id": publish_id,
                "published_digest": target_digest,
                "backup": {
                    "name": backup["name"],
                    "size": backup["size"],
                    "sha256": backup["sha256"],
                },
                "json_synced": True,
                "audit_id": audit_id,
            }
    except SubmissionPublishPending:
        raise
    except SessionError:
        _cleanup_paths(temp_path, journal_path)
        raise
    except SubmissionError as exc:
        _cleanup_paths(temp_path, journal_path)
        if not getattr(exc, "failure_audited", False):
            _write_submission_failure_audit(
                admin.user_id, "submission.approve", submission_id,
                notes, exc.code, exc.failure_code, db_path)
            exc.failure_audited = True
        raise
    except Exception:
        _cleanup_paths(temp_path, journal_path)
        exc = SubmissionError(50001, "服务器内部错误", "approve_failed")
        _write_submission_failure_audit(
            admin.user_id, "submission.approve", submission_id,
            notes, exc.code, exc.failure_code, db_path)
        exc.failure_audited = True
        raise exc
