"""S12.5 非遗资料后台管理服务（草稿、来源、授权、两轮审核、备份、发布与恢复）。

设计要点：
- 公开内容只在发布事务中写入 heritage 表；编辑先写 data/heritage_drafts/{id}.json 草稿；
- 内容指纹覆盖 heritage 白名单字段/封面 + 当前来源记录 + 当前授权记录；
- 来源、授权、字段或封面变化都会改变指纹，使旧审核失效；
- 数据库提交后 JSON 同步失败不得整库覆盖，使用持久化发布记录与可重入恢复；
- 所有文件路径都基于 config.DATA_DIR / config.UPLOADS_DIR 运行时读取，测试可指向临时目录。
"""
import hashlib
import json
import os
import tempfile
import time
import uuid
from contextlib import contextmanager
from datetime import date
from pathlib import Path
from urllib.parse import urlsplit

from backend import config
from backend.db import database, heritage_schema
from backend.db import update_heritage
from backend.services import heritage_service, session_service
from backend.services.session_service import SessionError
from backend.utils import time_utils

# 路径与固定常量
DRAFTS_DIR_NAME = "heritage_drafts"
PUBLISH_DIR_NAME = "heritage_publish"
BACKUPS_DIR_NAME = "backups"
JSON_FILE_NAME = "heritage_data.json"
PUBLISH_LOCK_NAME = ".publish.lock"
EXPECTED_HERITAGE_COUNT = 13
# S15：投稿发布后正式项目可以超过 13 项；固定基线 13 个 ID 必须始终存在且不被投稿改动。
BASELINE_HERITAGE_IDS = tuple(range(1, EXPECTED_HERITAGE_COUNT + 1))

UPDATABLE_FIELDS = update_heritage.UPDATABLE_FIELDS
PROTECTED_FIELDS = ("id", "name", "created_at", "cover_file_id")
FIELD_LIMITS = {
    "category": heritage_schema.CATEGORY_MAX_LENGTH,
    "level": 80,
    "region": 80,
    "description": 1000,
    "history": 2000,
    "craft_process": 2000,
    "pattern": 2000,
    "color": 2000,
    "source": 2000,
}
SOURCE_FIELDS = ("title", "publisher", "url", "source_type", "accessed_at", "notes")
LICENSE_FIELDS = (
    "file_id", "source_record_id", "license_status", "license_name",
    "evidence_note", "attribution",
)
HERITAGE_DIGEST_FIELDS = (
    "id", "name", "category", "level", "region", "description",
    "history", "craft_process", "pattern", "color", "source", "cover_file_id",
)
SOURCE_DIGEST_FIELDS = (
    "id", "title", "publisher", "url", "source_type", "accessed_at", "notes",
)
LICENSE_DIGEST_FIELDS = (
    "id", "file_id", "source_record_id", "license_status",
    "license_name", "evidence_note", "attribution",
)
REVIEW_ROUNDS = (1, 2)
REVIEW_RESULTS = ("passed", "changes_required")
SOURCE_TYPES = heritage_schema.SOURCE_TYPES
LICENSE_STATUSES = heritage_schema.LICENSE_STATUSES
ALLOWED_IMAGE_MIMES = heritage_service.ALLOWED_COVER_MIMES


class HeritageAdminError(Exception):
    """资料后台业务错误：带统一错误码、固定提示与可选安全业务数据。"""

    def __init__(self, code: int, message: str, failure_code: str = "operation_failed",
                 data=None):
        super().__init__(message)
        self.code = code
        self.message = message
        self.failure_code = failure_code
        self.data = data


def _data_dir() -> Path:
    return Path(config.DATA_DIR)


def _json_path() -> Path:
    return _data_dir() / JSON_FILE_NAME


def _drafts_dir() -> Path:
    return _data_dir() / DRAFTS_DIR_NAME


def _publish_dir() -> Path:
    return _data_dir() / PUBLISH_DIR_NAME


def _backups_dir() -> Path:
    return _data_dir() / BACKUPS_DIR_NAME


def _draft_path(heritage_id: int) -> Path:
    return _drafts_dir() / ("%d.json" % int(heritage_id))


def _publish_record_path(heritage_id: int) -> Path:
    return _publish_dir() / ("%d.json" % int(heritage_id))


def _publish_lock_path() -> Path:
    return _drafts_dir() / PUBLISH_LOCK_NAME


def _db_path(db_path=None) -> Path:
    return Path(db_path) if db_path is not None else Path(config.DB_PATH)


@contextmanager
def _file_lock(lock_path: Path, timeout: float = 10.0):
    """本机互斥锁：独占创建锁文件，退出时删除；等待超时返回 40902。"""
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    deadline = time.time() + timeout
    fd = None
    while True:
        try:
            fd = os.open(str(lock_path), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            os.close(fd)
            fd = None
            break
        except FileExistsError:
            if time.time() >= deadline:
                raise HeritageAdminError(
                    40902, "资料操作正在进行，请稍后重试", "lock_busy")
            time.sleep(0.02)
        except OSError:
            raise HeritageAdminError(50001, "服务器内部错误", "lock_failed")
    try:
        yield
    finally:
        try:
            lock_path.unlink()
        except OSError:
            pass


def _fsync_dir(path: Path) -> None:
    """尽量对目录执行 fsync，保证原子替换在崩溃后更可靠（Windows 失败可忽略）。"""
    try:
        fd = os.open(str(path), os.O_RDONLY)
    except OSError:
        return
    try:
        os.fsync(fd)
    except OSError:
        pass
    finally:
        os.close(fd)


def _atomic_write_bytes(path: Path, data: bytes, mode: int = 0o600) -> None:
    """同目录临时文件 + fsync + os.replace 原子写入。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temp_name = tempfile.mkstemp(
        prefix=path.name + ".", suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        try:
            os.chmod(temp_name, mode)
        except OSError:
            pass
        os.replace(temp_name, path)
        _fsync_dir(path.parent)
    except OSError:
        try:
            if os.path.exists(temp_name):
                os.unlink(temp_name)
        except OSError:
            pass
        raise


def _atomic_write_json(path: Path, payload: dict, mode: int = 0o600) -> None:
    data = (json.dumps(payload, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
    _atomic_write_bytes(path, data, mode=mode)


def _canonical_digest(payload) -> str:
    text = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _row_dict(row) -> dict:
    if row is None:
        return {}
    return {key: row[key] for key in row.keys()}


def _has_control_chars(text: str) -> bool:
    return any(ord(ch) < 32 or ord(ch) == 127 for ch in text)


def _clean_text(value, label: str, min_len: int = 1, max_len: int = 2000,
                allow_none: bool = False):
    """校验并清理文本：去首尾空白、限制长度、禁止控制字符。"""
    if value is None:
        if allow_none:
            return None
        raise HeritageAdminError(40001, "%s不能为空" % label, "invalid_input")
    if not isinstance(value, str):
        raise HeritageAdminError(40001, "%s必须是字符串" % label, "invalid_input")
    cleaned = value.strip()
    if not cleaned:
        if allow_none:
            return None
        raise HeritageAdminError(40001, "%s不能为空" % label, "invalid_input")
    if _has_control_chars(cleaned):
        raise HeritageAdminError(40001, "%s包含非法控制字符" % label, "invalid_input")
    if len(cleaned) < min_len:
        raise HeritageAdminError(
            40001, "%s长度不能少于%d个字符" % (label, min_len), "invalid_input")
    if len(cleaned) > max_len:
        raise HeritageAdminError(
            40002, "%s不能超过%d个字符" % (label, max_len), "invalid_input")
    return cleaned


def _require_reason(value) -> str:
    return _clean_text(value, "操作原因", min_len=2, max_len=200)


def _validate_accessed_at(value) -> str:
    if not isinstance(value, str) or len(value) != 10:
        raise HeritageAdminError(40001, "核对日期格式应为 YYYY-MM-DD", "invalid_date")
    if value[4] != "-" or value[7] != "-" or not (
            value[:4] + value[5:7] + value[8:]).isdigit():
        raise HeritageAdminError(40001, "核对日期格式应为 YYYY-MM-DD", "invalid_date")
    try:
        parsed = date.fromisoformat(value)
    except ValueError:
        raise HeritageAdminError(40001, "核对日期不是有效日期", "invalid_date")
    if parsed.isoformat() != value:
        raise HeritageAdminError(40001, "核对日期格式应为 YYYY-MM-DD", "invalid_date")
    if value > time_utils.today_cn().isoformat():
        raise HeritageAdminError(40001, "核对日期不能晚于今天", "invalid_date")
    return value


def _validate_url(value):
    if value is None:
        return None
    if not isinstance(value, str):
        raise HeritageAdminError(40001, "来源链接必须是字符串", "invalid_url")
    cleaned = value.strip()
    if not cleaned:
        return None
    if len(cleaned) > 500:
        raise HeritageAdminError(40002, "来源链接不能超过500个字符", "invalid_url")
    if _has_control_chars(cleaned) or any(ch.isspace() for ch in cleaned):
        raise HeritageAdminError(40001, "来源链接包含非法字符", "invalid_url")
    try:
        parts = urlsplit(cleaned)
    except ValueError:
        raise HeritageAdminError(40001, "来源链接格式不正确", "invalid_url")
    if parts.scheme.lower() not in ("http", "https") or not parts.netloc:
        raise HeritageAdminError(40001, "来源链接仅允许 http/https 地址", "invalid_url")
    return cleaned


def _ensure_heritage_exists(conn, heritage_id: int) -> dict:
    row = conn.execute("SELECT * FROM heritage WHERE id = ?", (int(heritage_id),)).fetchone()
    if row is None:
        raise HeritageAdminError(40401, "非遗项目不存在", "heritage_not_found")
    return _row_dict(row)


def _ensure_no_publish_pause(conn, heritage_id: int) -> None:
    """同一项目存在未完成发布记录时暂停写操作（不涉及其他资料项目）。"""
    pdir = _publish_dir()
    if not pdir.exists():
        return
    for path in sorted(pdir.glob("*.json")):
        try:
            record = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            raise HeritageAdminError(
                40902, "存在待人工核对的发布记录，已暂停该项目写入",
                "publish_paused", data={"publish_id": path.stem})
        if not isinstance(record, dict):
            raise HeritageAdminError(
                40902, "存在待人工核对的发布记录，已暂停该项目写入",
                "publish_paused", data={"publish_id": path.stem})
        if record.get("heritage_id") == int(heritage_id):
            raise HeritageAdminError(
                40902, "该项目存在待恢复的发布记录，已暂停写入，请先执行恢复",
                "publish_paused",
                data={"publish_id": record.get("publish_id") or path.stem})


def _revalidate_admin(conn, admin, token) -> None:
    current = session_service.validate_admin_session(
        token, connection=conn, touch=False)
    if (current["session_id"] != admin.session_id
            or current["token_hash"] != admin.token_hash):
        raise SessionError(40102, "登录会话已失效，请重新登录")


def _insert_audit(conn, admin_user_id: int, action_type: str, heritage_id: int,
                  reason, result: str, detail: dict) -> int:
    detail_json = json.dumps(detail, ensure_ascii=False, separators=(",", ":"))
    if len(detail_json) > 2000:
        raise RuntimeError("audit_detail_too_long")
    cursor = conn.execute(
        "INSERT INTO admin_audit_log "
        "(admin_user_id, action_type, target_type, target_id, reason, "
        " result, request_id, detail_json, created_at) "
        "VALUES (?, ?, 'heritage', ?, ?, ?, NULL, ?, ?)",
        (admin_user_id, action_type, str(heritage_id), reason, result,
         detail_json, time_utils.format_datetime()))
    return cursor.lastrowid


def _write_failure_audit(admin_user_id: int, action_type: str, heritage_id: int,
                         reason, error_code: int, failure_code: str,
                         db_path=None) -> None:
    """独立短事务写失败审计；失败只输出脱敏类别，不影响原业务错误。"""
    detail = {"error_code": error_code, "failure_code": failure_code}
    try:
        with database.transaction(_db_path(db_path), immediate=True) as conn:
            _insert_audit(conn, admin_user_id, action_type, heritage_id,
                          reason, "failed", detail)
    except Exception as exc:
        print("[资料后台] 失败审计写入失败：" + type(exc).__name__)


def record_failure_audit(admin_user_id: int, action_type: str, heritage_id: int,
                         data, exc: HeritageAdminError, db_path=None) -> None:
    """接口层捕获到服务层预校验错误时补写失败审计（已审计的异常不重复写）。"""
    if getattr(exc, "failure_audited", False):
        return
    raw_reason = data.get("reason") if isinstance(data, dict) else None
    reason = raw_reason.strip()[:200] if isinstance(raw_reason, str) else None
    if not reason:
        reason = None
    _write_failure_audit(
        admin_user_id, action_type, heritage_id, reason,
        exc.code, exc.failure_code, db_path)
    try:
        exc.failure_audited = True
    except Exception:
        pass


def _fetch_sources(conn, heritage_id: int) -> list:
    rows = conn.execute(
        "SELECT id, heritage_id, title, publisher, url, source_type, accessed_at, "
        "       notes, created_by, created_at "
        "FROM heritage_source_record WHERE heritage_id = ? ORDER BY id ASC",
        (int(heritage_id),)).fetchall()
    return [_row_dict(row) for row in rows]


def _fetch_licenses(conn, heritage_id: int) -> list:
    rows = conn.execute(
        "SELECT id, heritage_id, file_id, source_record_id, license_status, "
        "       license_name, evidence_note, attribution, reviewed_by, reviewed_at, "
        "       created_at, updated_at "
        "FROM heritage_image_license WHERE heritage_id = ? ORDER BY id ASC",
        (int(heritage_id),)).fetchall()
    return [_row_dict(row) for row in rows]


def _fetch_reviews(conn, heritage_id: int) -> list:
    rows = conn.execute(
        "SELECT id, heritage_id, review_round, result, content_digest, "
        "       evidence_source_ids, notes, reviewer_admin_id, created_at "
        "FROM heritage_review_record WHERE heritage_id = ? "
        "ORDER BY id DESC",
        (int(heritage_id),)).fetchall()
    result = []
    for row in rows:
        item = _row_dict(row)
        try:
            item["evidence_source_ids"] = json.loads(item["evidence_source_ids"] or "[]")
        except (TypeError, ValueError):
            item["evidence_source_ids"] = []
        result.append(item)
    return result


def _digest_payload(row: dict, sources: list, licenses: list) -> dict:
    return {
        "heritage": {field: row.get(field) for field in HERITAGE_DIGEST_FIELDS},
        "sources": [
            {field: item.get(field) for field in SOURCE_DIGEST_FIELDS}
            for item in sorted(sources, key=lambda x: x["id"])
        ],
        "licenses": [
            {field: item.get(field) for field in LICENSE_DIGEST_FIELDS}
            for item in sorted(licenses, key=lambda x: x["id"])
        ],
    }


def formal_digest(conn, heritage_id: int) -> str:
    row = _ensure_heritage_exists(conn, heritage_id)
    return _canonical_digest(_digest_payload(
        row, _fetch_sources(conn, heritage_id), _fetch_licenses(conn, heritage_id)))


def _effective_draft_row(formal_row: dict, draft: dict) -> dict:
    row = dict(formal_row)
    fields = draft.get("fields") or {}
    for field in UPDATABLE_FIELDS:
        if field in fields:
            row[field] = fields[field]
    if "cover_file_id" in draft:
        row["cover_file_id"] = draft["cover_file_id"]
    return row


def _draft_digest(conn, heritage_id: int, draft: dict) -> str:
    formal_row = _ensure_heritage_exists(conn, heritage_id)
    effective_row = _effective_draft_row(formal_row, draft)
    return _canonical_digest(_digest_payload(
        effective_row, _fetch_sources(conn, heritage_id),
        _fetch_licenses(conn, heritage_id)))


def _read_draft(heritage_id: int):
    path = _draft_path(heritage_id)
    if not path.is_file():
        return None
    try:
        draft = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        raise HeritageAdminError(
            40902, "草稿文件异常，请重新保存或放弃草稿", "draft_corrupt")
    if (not isinstance(draft, dict)
            or draft.get("heritage_id") != int(heritage_id)
            or not isinstance(draft.get("fields"), dict)
            or not isinstance(draft.get("revision"), int)
            or isinstance(draft.get("revision"), bool)
            or not isinstance(draft.get("base_digest"), str)):
        raise HeritageAdminError(
            40902, "草稿文件异常，请重新保存或放弃草稿", "draft_corrupt")
    for field in draft["fields"]:
        if field not in UPDATABLE_FIELDS:
            raise HeritageAdminError(
                40902, "草稿文件包含不允许的字段，请放弃草稿后重新编辑", "draft_corrupt")
    return draft


def _write_draft(heritage_id: int, draft: dict) -> None:
    _atomic_write_json(_draft_path(heritage_id), draft)


def _draft_fields_diff(formal_row: dict, draft: dict) -> dict:
    diff = {}
    fields = draft.get("fields") or {}
    for field in UPDATABLE_FIELDS:
        if field in fields and fields[field] != formal_row.get(field):
            diff[field] = {"formal": formal_row.get(field), "draft": fields[field]}
    formal_cover = formal_row.get("cover_file_id")
    draft_cover = draft.get("cover_file_id", formal_cover)
    if draft_cover != formal_cover:
        diff["cover_file_id"] = {"formal": formal_cover, "draft": draft_cover}
    return diff


def _validate_file_record(conn, file_id: int, require_exists: bool = False) -> dict:
    if isinstance(file_id, bool) or not isinstance(file_id, int) or file_id <= 0:
        raise HeritageAdminError(40001, "图片文件 ID 不合法", "invalid_file_id")
    row = conn.execute(
        "SELECT id, path, mime_type FROM file_record WHERE id = ?", (file_id,)).fetchone()
    if row is None:
        raise HeritageAdminError(40902, "图片文件记录不存在", "file_not_found")
    data = _row_dict(row)
    if data["mime_type"] not in ALLOWED_IMAGE_MIMES:
        raise HeritageAdminError(40902, "图片格式不在允许范围内", "file_mime_invalid")
    if not heritage_service._valid_cover_rel_path(data["path"]):
        raise HeritageAdminError(40902, "图片路径不符合非遗封面规范", "file_path_invalid")
    if require_exists and heritage_service.resolve_heritage_image_path(data["path"]) is None:
        raise HeritageAdminError(40902, "图片文件不存在", "file_missing")
    return data


def _authorized_license_for_file(conn, heritage_id: int, file_id):
    """查询同一项目+同一文件的有效授权；返回授权记录或 None。"""
    if file_id is None:
        return None
    row = conn.execute(
        "SELECT l.id, l.license_status, l.license_name, l.evidence_note, "
        "       l.source_record_id, f.path, f.mime_type "
        "FROM heritage_image_license l "
        "JOIN heritage_source_record s ON s.id = l.source_record_id "
        "JOIN file_record f ON f.id = l.file_id "
        "WHERE l.heritage_id = ? AND l.file_id = ? "
        "  AND l.license_status = 'authorized' "
        "  AND s.heritage_id = l.heritage_id "
        "  AND TRIM(COALESCE(l.license_name, '')) <> '' "
        "  AND TRIM(COALESCE(l.evidence_note, '')) <> '' "
        "  AND f.mime_type IN (?, ?, ?, ?)",
        (int(heritage_id), int(file_id)) + ALLOWED_IMAGE_MIMES,
    ).fetchone()
    if row is None:
        return None
    data = _row_dict(row)
    if heritage_service.resolve_heritage_image_path(data["path"]) is None:
        return None
    return data


def _parse_evidence_ids(raw, conn, heritage_id: int, require_non_empty: bool) -> list:
    if not isinstance(raw, list):
        raise HeritageAdminError(40001, "证据来源必须是 ID 数组", "invalid_evidence")
    ids = []
    for value in raw:
        if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
            raise HeritageAdminError(40001, "证据来源 ID 不合法", "invalid_evidence")
        if value not in ids:
            ids.append(value)
    if require_non_empty and not ids:
        raise HeritageAdminError(40001, "审核通过至少需要一条证据来源", "invalid_evidence")
    if ids:
        placeholders = ", ".join("?" for _ in ids)
        rows = conn.execute(
            "SELECT id FROM heritage_source_record "
            "WHERE heritage_id = ? AND id IN (%s)" % placeholders,
            (int(heritage_id),) + tuple(ids)).fetchall()
        found = {row["id"] for row in rows}
        if found != set(ids):
            raise HeritageAdminError(
                40001, "证据来源不存在或不属于当前项目", "invalid_evidence")
    return ids


def _latest_reviews(conn, heritage_id: int):
    rows = conn.execute(
        "SELECT * FROM heritage_review_record WHERE heritage_id = ? "
        "ORDER BY created_at DESC, id DESC", (int(heritage_id),)).fetchall()
    latest = {1: None, 2: None}
    for row in rows:
        item = _row_dict(row)
        if item["review_round"] in latest and latest[item["review_round"]] is None:
            latest[item["review_round"]] = item
    return latest


def _review_precedes(earlier, later) -> bool:
    """统一审核先后规则：先比较北京时间，时间相同再用审核记录 ID 消歧。

    返回 True 表示 earlier 严格早于 later。同一秒内先写入的记录 ID 更小，
    因此“初审 → 复审”必须满足 (created_at, id) 严格递增；重新提交初审后，
    若其 ID 大于已有复审 ID 且时间相同，则较早的复审自动失效。
    """
    if earlier is None or later is None:
        return False
    return (earlier.get("created_at"), earlier.get("id")) < (
        later.get("created_at"), later.get("id"))


def _review_status(conn, heritage_id: int, draft, formal_row: dict) -> dict:
    if draft is None:
        current_digest = _canonical_digest(_digest_payload(
            formal_row, _fetch_sources(conn, heritage_id),
            _fetch_licenses(conn, heritage_id)))
        return {
            "draft_digest": None,
            "current_digest": current_digest,
            "round1": None,
            "round2": None,
            "approved": False,
            "state": "no_draft",
        }
    current_digest = _draft_digest(conn, heritage_id, draft)
    latest = _latest_reviews(conn, heritage_id)
    round1 = latest[1]
    round2 = latest[2]

    def _summary(item):
        if item is None:
            return None
        return {
            "id": item["id"],
            "review_round": item["review_round"],
            "result": item["result"],
            "content_digest": item["content_digest"],
            "matches_current": item["content_digest"] == current_digest,
            "created_at": item["created_at"],
        }

    r1 = _summary(round1)
    r2 = _summary(round2)
    order_ok = _review_precedes(round1, round2)
    approved = bool(
        r1 and r2 and r1["result"] == "passed" and r2["result"] == "passed"
        and r1["matches_current"] and r2["matches_current"] and order_ok)
    if round2 is not None and round2["result"] == "changes_required":
        state = "changes_required"
    elif round1 is not None and round1["result"] == "changes_required":
        state = "changes_required"
    elif approved:
        state = "approved"
    elif (r1 and r2 and r1["result"] == "passed" and r2["result"] == "passed"
          and r1["matches_current"] and r2["matches_current"] and not order_ok):
        state = "round_order_invalid"
    elif r1 and r1["result"] == "passed" and r1["matches_current"]:
        state = "round1_passed"
    else:
        state = "pending"
    return {
        "draft_digest": current_digest,
        "current_digest": current_digest,
        "round1": r1,
        "round2": r2,
        "approved": approved,
        "state": state,
    }


def _publish_pause_records(heritage_id=None) -> list:
    """只读列出未完成发布记录（可按项目过滤），用于暂停判断与预览阻断。"""
    pdir = _publish_dir()
    if not pdir.exists():
        return []
    records = []
    for path in sorted(pdir.glob("*.json")):
        try:
            record = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            record = None
        if not isinstance(record, dict):
            record = {"publish_id": path.stem, "heritage_id": None, "phase": "corrupt"}
        if heritage_id is not None and record.get("heritage_id") != int(heritage_id):
            continue
        records.append(record)
    return records


def _consistency_raw():
    return update_heritage.check_consistency(_db_path(), _json_path())


def _consistency_sanitized() -> dict:
    raw = _consistency_raw()
    diffs = []
    missing_in_db = []
    missing_in_json = []
    for item in raw.get("diffs") or []:
        message = item.get("message") or ""
        if "JSON 有" in message:
            kind = "missing_in_db"
            missing_in_db.append(item.get("id"))
        elif "数据库有" in message:
            kind = "missing_in_json"
            missing_in_json.append(item.get("id"))
        else:
            kind = "value_mismatch"
        diffs.append({
            "id": item.get("id"),
            "field": item.get("field"),
            "kind": kind,
        })
    return {
        "consistent": bool(raw.get("consistent")) and not raw.get("duplicate_ids"),
        "diff_count": int(raw.get("diff_count") or 0),
        "db_total": int(raw.get("db_total") or 0),
        "json_total": int(raw.get("json_total") or 0),
        "duplicate_ids": list(raw.get("duplicate_ids") or []),
        "missing_in_db": sorted(x for x in missing_in_db if x is not None),
        "missing_in_json": sorted(x for x in missing_in_json if x is not None),
        "diffs": diffs,
        "checked_at": time_utils.format_datetime(),
    }


def _publish_blockers(conn, heritage_id: int, formal_row: dict, draft,
                      formal_digest_value: str, check_pause: bool = True) -> list:
    blockers = []
    if check_pause and _publish_pause_records(heritage_id):
        blockers.append({"code": "publish_paused", "message": "存在待恢复的发布记录，已暂停写入与发布"})
    if draft is None:
        blockers.append({"code": "draft_missing", "message": "请先保存草稿"})
        return blockers
    if draft.get("base_digest") != formal_digest_value:
        blockers.append({"code": "base_stale", "message": "正式内容、来源或授权已变化，请重新保存草稿"})
    effective_digest = _draft_digest(conn, heritage_id, draft)
    if draft.get("content_digest") != effective_digest:
        blockers.append({"code": "draft_digest_stale", "message": "草稿指纹已变化，请重新保存草稿"})
    cover_id = draft.get("cover_file_id", formal_row.get("cover_file_id"))
    if cover_id is not None and _authorized_license_for_file(conn, heritage_id, cover_id) is None:
        blockers.append({"code": "cover_license_invalid", "message": "封面图片尚未取得有效授权"})
    sources = _fetch_sources(conn, heritage_id)
    source_ids = {item["id"] for item in sources}
    if not sources:
        blockers.append({"code": "sources_missing", "message": "至少需要一条已核实来源记录"})
    latest = _latest_reviews(conn, heritage_id)
    r1, r2 = latest[1], latest[2]
    if r1 is None or r1["result"] != "passed":
        blockers.append({"code": "round1_not_passed", "message": "初审尚未通过"})
    elif r1["content_digest"] != effective_digest:
        blockers.append({"code": "round1_stale", "message": "初审结论对应旧内容指纹，需重新初审"})
    else:
        try:
            ids1 = json.loads(r1["evidence_source_ids"] or "[]")
        except (TypeError, ValueError):
            ids1 = []
        if not ids1 or not set(ids1).issubset(source_ids):
            blockers.append({"code": "round1_evidence_invalid", "message": "初审证据来源无效"})
    if r2 is None or r2["result"] != "passed":
        blockers.append({"code": "round2_not_passed", "message": "复审尚未通过"})
    elif r2["content_digest"] != effective_digest:
        blockers.append({"code": "round2_stale", "message": "复审结论对应旧内容指纹，需重新复审"})
    elif r1 is not None and not _review_precedes(r1, r2):
        blockers.append({
            "code": "round_order_invalid",
            "message": "复审必须晚于初审（时间相同按审核记录 ID 判断先后）",
        })
    else:
        try:
            ids2 = json.loads(r2["evidence_source_ids"] or "[]")
        except (TypeError, ValueError):
            ids2 = []
        if not ids2 or not set(ids2).issubset(source_ids):
            blockers.append({"code": "round2_evidence_invalid", "message": "复审证据来源无效"})
    try:
        consistency = _consistency_raw()
        if not consistency.get("consistent") or consistency.get("duplicate_ids"):
            blockers.append({"code": "json_inconsistent", "message": "数据库与 JSON 当前不一致，请先核对修复"})
    except Exception:
        blockers.append({"code": "consistency_check_failed", "message": "数据库与 JSON 一致性检查失败"})
    return blockers


def _license_state(licenses: list) -> str:
    statuses = [item["license_status"] for item in licenses]
    if "authorized" in statuses:
        return "authorized"
    if "unverified" in statuses:
        return "unverified"
    if "rejected" in statuses:
        return "rejected"
    return "none"


def _draft_view(conn, heritage_id: int, formal_row: dict, draft, formal_digest_value: str):
    if draft is None:
        return None
    effective_digest = _draft_digest(conn, heritage_id, draft)
    return {
        "fields": dict(draft.get("fields") or {}),
        "cover_file_id": draft.get("cover_file_id", formal_row.get("cover_file_id")),
        "content_digest": effective_digest,
        "revision": draft.get("revision"),
        "updated_at": draft.get("updated_at"),
        "base_digest": draft.get("base_digest"),
        "base_stale": draft.get("base_digest") != formal_digest_value,
    }


def list_heritage_admin(q: str = "", category: str = "", level: str = "",
                        page: int = 1, page_size: int = 20, db_path=None) -> dict:
    """管理员资料列表：只读 13 项，不返回草稿正文或敏感字段。"""
    where = []
    params = []
    keyword = (q or "").strip().lower()
    if keyword:
        where.append(
            "(instr(lower(COALESCE(name, '')), ?) > 0"
            " OR instr(lower(COALESCE(region, '')), ?) > 0"
            " OR instr(lower(COALESCE(description, '')), ?) > 0)")
        params.extend([keyword, keyword, keyword])
    if category:
        where.append("category = ?")
        params.append(category)
    if level:
        where.append("level = ?")
        params.append(level)
    where_sql = (" WHERE " + " AND ".join(where)) if where else ""
    offset = (page - 1) * page_size
    with database.get_connection(_db_path(db_path)) as conn:
        total = conn.execute(
            "SELECT COUNT(*) FROM heritage" + where_sql, params).fetchone()[0]
        if offset > database.SQLITE_MAX_INTEGER:
            rows = []
        else:
            rows = conn.execute(
                "SELECT * FROM heritage" + where_sql
                + " ORDER BY id ASC LIMIT ? OFFSET ?",
                params + [page_size, offset]).fetchall()
        category_rows = conn.execute(
            "SELECT category FROM heritage GROUP BY category ORDER BY MIN(id) ASC"
        ).fetchall()
        items = []
        for row in rows:
            item = _row_dict(row)
            hid = item["id"]
            licenses = _fetch_licenses(conn, hid)
            formal_digest_value = formal_digest(conn, hid)
            cover_ok = (
                item.get("cover_file_id") is not None
                and _authorized_license_for_file(conn, hid, item.get("cover_file_id")) is not None
            )
            try:
                draft = _read_draft(hid)
            except HeritageAdminError:
                draft = None
                draft_state = "corrupt"
            else:
                draft_state = "draft" if draft is not None else "none"
            review_state = _review_status(conn, hid, draft, item)["state"]
            latest_reviews = conn.execute(
                "SELECT MAX(created_at) AS c FROM heritage_review_record WHERE heritage_id = ?",
                (hid,)).fetchone()["c"]
            updated_candidates = [
                item.get("created_at"), latest_reviews,
                (draft or {}).get("updated_at"),
            ]
            updated_at = max([x for x in updated_candidates if x] or [""])
            items.append({
                "id": hid,
                "name": item["name"],
                "category": item["category"],
                "level": item.get("level"),
                "region": item.get("region"),
                "cover_state": "authorized_image" if cover_ok else "glyph",
                "license_state": _license_state(licenses),
                "draft_state": draft_state,
                "review_state": review_state,
                "updated_at": updated_at,
            })
    return {
        "items": items,
        "total": total,
        "page": page,
        "page_size": page_size,
        "categories": [row["category"] for row in category_rows],
    }


def get_heritage_detail(heritage_id: int, db_path=None) -> dict:
    """管理员资料详情：正式字段、草稿、差异、阻断项、来源/授权/审核与权限。"""
    with database.get_connection(_db_path(db_path)) as conn:
        formal_row = _ensure_heritage_exists(conn, heritage_id)
        formal_digest_value = formal_digest(conn, heritage_id)
        draft = _read_draft(heritage_id)
        sources = _fetch_sources(conn, heritage_id)
        licenses = _fetch_licenses(conn, heritage_id)
        reviews = _fetch_reviews(conn, heritage_id)
        review_status = _review_status(conn, heritage_id, draft, formal_row)
        blockers = _publish_blockers(
            conn, heritage_id, formal_row, draft, formal_digest_value)
        diff_map = _draft_fields_diff(formal_row, draft) if draft else {}
        diffs = []
        for field in UPDATABLE_FIELDS + ("cover_file_id",):
            if field in diff_map:
                diffs.append({
                    "field": field,
                    "formal": diff_map[field]["formal"],
                    "draft": diff_map[field]["draft"],
                })
        paused = bool(_publish_pause_records(heritage_id))
        permissions = {
            "can_edit": not paused,
            "can_review": not paused,
            "can_publish": not blockers,
            "can_backup": True,
        }
        if blockers:
            permissions["blocked_reason"] = blockers[0]["code"]
        return {
            "heritage": formal_row,
            "published_digest": formal_digest_value,
            "draft": _draft_view(conn, heritage_id, formal_row, draft, formal_digest_value),
            "preview": {
                "diffs": diffs,
                "blockers": blockers,
                "review_status": review_status,
            },
            "review_status": review_status,
            "sources": sources,
            "licenses": licenses,
            "reviews": reviews,
            "cover_state": (
                "authorized_image"
                if formal_row.get("cover_file_id") is not None
                and _authorized_license_for_file(
                    conn, heritage_id, formal_row.get("cover_file_id")) is not None
                else "glyph"),
            "license_state": _license_state(licenses),
            "permissions": permissions,
        }


def _reject_unknown_keys(data: dict, allowed: set) -> None:
    if not isinstance(data, dict):
        raise HeritageAdminError(40001, "请求参数不合法", "invalid_input")
    unknown = set(data.keys()) - allowed
    if unknown:
        raise HeritageAdminError(
            40001, "请求包含不允许的字段", "protected_field")


def _is_digest(value) -> bool:
    return (isinstance(value, str) and len(value) == 64
            and all(ch in "0123456789abcdef" for ch in value))


def _validate_heritage_fields(formal_row: dict, raw_fields: dict) -> dict:
    if not isinstance(raw_fields, dict):
        raise HeritageAdminError(40001, "fields 必须是对象", "invalid_input")
    cleaned = {}
    for field, value in raw_fields.items():
        if field in PROTECTED_FIELDS or field in ("id", "name", "created_at", "cover_file_id"):
            raise HeritageAdminError(
                40001, "受保护字段不允许通过草稿修改", "protected_field")
        if field not in UPDATABLE_FIELDS:
            raise HeritageAdminError(40001, "包含不允许编辑的字段", "protected_field")
        if value is None:
            raise HeritageAdminError(
                40001, "字段 %s 不能设置为空" % field, "invalid_input")
        if not isinstance(value, str):
            raise HeritageAdminError(
                40001, "字段 %s 必须是字符串" % field, "invalid_input")
        text = _clean_text(value, "字段 %s" % field, min_len=1,
                           max_len=FIELD_LIMITS[field])
        formal_value = formal_row.get(field)
        if formal_value is not None and str(formal_value).strip() and not text:
            raise HeritageAdminError(
                40001, "不能使用空值覆盖已有内容", "empty_override")
        cleaned[field] = text
    return cleaned


def save_draft(admin, token, heritage_id: int, data: dict, db_path=None) -> dict:
    """保存草稿：只写 data/heritage_drafts/{id}.json，不修改 heritage/JSON。"""
    _reject_unknown_keys(
        data, {"base_digest", "expected_revision", "fields", "cover_file_id", "reason"})
    base_digest = data.get("base_digest")
    if not _is_digest(base_digest):
        raise HeritageAdminError(40001, "base_digest 不合法", "invalid_input")
    expected_revision = data.get("expected_revision")
    if (isinstance(expected_revision, bool) or not isinstance(expected_revision, int)
            or expected_revision < 0):
        raise HeritageAdminError(40001, "expected_revision 不合法", "invalid_input")
    reason = _require_reason(data.get("reason"))
    raw_fields = data.get("fields", {})
    if not isinstance(raw_fields, dict):
        raise HeritageAdminError(40001, "fields 必须是对象", "invalid_input")
    cover_supplied = "cover_file_id" in data
    cover_value = data.get("cover_file_id")
    if cover_supplied and cover_value is not None and (
            isinstance(cover_value, bool) or not isinstance(cover_value, int)
            or cover_value <= 0):
        raise HeritageAdminError(40001, "cover_file_id 不合法", "invalid_file_id")

    path = _draft_path(heritage_id)
    previous_bytes = path.read_bytes() if path.is_file() else None
    try:
        with _file_lock(_publish_lock_path()):
            with database.transaction(_db_path(db_path), immediate=True) as conn:
                _revalidate_admin(conn, admin, token)
                _ensure_no_publish_pause(conn, heritage_id)
                formal_row = _ensure_heritage_exists(conn, heritage_id)
                formal_digest_value = formal_digest(conn, heritage_id)
                if base_digest != formal_digest_value:
                    raise HeritageAdminError(
                        40902, "正式内容已变化，请重新读取后再保存草稿", "base_conflict")
                existing = _read_draft(heritage_id)
                current_revision = existing.get("revision", 0) if existing else 0
                if expected_revision != current_revision:
                    raise HeritageAdminError(
                        40902, "草稿已被其他操作修改，请重新读取", "revision_conflict")
                cleaned = _validate_heritage_fields(formal_row, raw_fields)
                effective_fields = dict((existing or {}).get("fields") or {})
                for field, value in cleaned.items():
                    if value == formal_row.get(field):
                        effective_fields.pop(field, None)
                    else:
                        effective_fields[field] = value
                if cover_supplied:
                    effective_cover = cover_value
                elif existing is not None:
                    effective_cover = existing.get(
                        "cover_file_id", formal_row.get("cover_file_id"))
                else:
                    effective_cover = formal_row.get("cover_file_id")
                if effective_cover is not None:
                    if _authorized_license_for_file(conn, heritage_id, effective_cover) is None:
                        raise HeritageAdminError(
                            40902, "封面图片尚未取得有效授权", "cover_license_invalid")
                draft = {
                    "heritage_id": int(heritage_id),
                    "base_digest": formal_digest_value,
                    "fields": effective_fields,
                    "cover_file_id": effective_cover,
                    "revision": current_revision + 1,
                    "updated_by": admin.user_id,
                    "updated_at": time_utils.format_datetime(),
                }
                draft["content_digest"] = _draft_digest(conn, heritage_id, draft)
                _write_draft(heritage_id, draft)
                _insert_audit(
                    conn, admin.user_id, "heritage.draft.save", heritage_id, reason,
                    "success", {
                        "heritage_id": int(heritage_id),
                        "draft_digest": draft["content_digest"],
                        "fields_changed": sorted(effective_fields.keys()),
                    })
    except HeritageAdminError as exc:
        if previous_bytes is not None:
            try:
                _atomic_write_bytes(path, previous_bytes)
            except OSError:
                pass
        else:
            try:
                if path.exists():
                    path.unlink()
            except OSError:
                pass
        _write_failure_audit(
            admin.user_id, "heritage.draft.save", heritage_id, reason,
            exc.code, exc.failure_code, db_path)
        exc.failure_audited = True
        raise
    except Exception:
        if previous_bytes is not None:
            try:
                _atomic_write_bytes(path, previous_bytes)
            except OSError:
                pass
        else:
            try:
                if path.exists():
                    path.unlink()
            except OSError:
                pass
        raise
    detail = get_heritage_detail(heritage_id, db_path)
    return {"draft": detail["draft"], "preview": detail["preview"]}


def discard_draft(admin, token, heritage_id: int, data: dict, db_path=None) -> dict:
    _reject_unknown_keys(data, {"expected_revision", "reason"})
    expected_revision = data.get("expected_revision")
    if (isinstance(expected_revision, bool) or not isinstance(expected_revision, int)
            or expected_revision < 0):
        raise HeritageAdminError(40001, "expected_revision 不合法", "invalid_input")
    reason = _require_reason(data.get("reason"))
    path = _draft_path(heritage_id)
    previous_bytes = path.read_bytes() if path.is_file() else None
    try:
        with _file_lock(_publish_lock_path()):
            with database.transaction(_db_path(db_path), immediate=True) as conn:
                _revalidate_admin(conn, admin, token)
                _ensure_no_publish_pause(conn, heritage_id)
                _ensure_heritage_exists(conn, heritage_id)
                draft = _read_draft(heritage_id)
                if draft is None:
                    raise HeritageAdminError(40902, "草稿不存在", "draft_missing")
                if expected_revision != draft.get("revision"):
                    raise HeritageAdminError(
                        40902, "草稿已被其他操作修改，请重新读取", "revision_conflict")
                digest = _draft_digest(conn, heritage_id, draft)
                path.unlink()
                _insert_audit(
                    conn, admin.user_id, "heritage.draft.discard", heritage_id, reason,
                    "success", {
                        "heritage_id": int(heritage_id),
                        "draft_digest": digest,
                        "fields_changed": sorted((draft.get("fields") or {}).keys()),
                    })
    except HeritageAdminError as exc:
        if previous_bytes is not None:
            try:
                _atomic_write_bytes(path, previous_bytes)
            except OSError:
                pass
        _write_failure_audit(
            admin.user_id, "heritage.draft.discard", heritage_id, reason,
            exc.code, exc.failure_code, db_path)
        exc.failure_audited = True
        raise
    return {"id": int(heritage_id), "discarded": True}


def set_cover(admin, token, heritage_id: int, data: dict, db_path=None) -> dict:
    _reject_unknown_keys(data, {"file_id", "base_digest", "reason"})
    base_digest = data.get("base_digest")
    if not _is_digest(base_digest):
        raise HeritageAdminError(40001, "base_digest 不合法", "invalid_input")
    file_id = data.get("file_id")
    if file_id is not None and (
            isinstance(file_id, bool) or not isinstance(file_id, int) or file_id <= 0):
        raise HeritageAdminError(40001, "file_id 不合法", "invalid_file_id")
    reason = _require_reason(data.get("reason"))
    path = _draft_path(heritage_id)
    previous_bytes = path.read_bytes() if path.is_file() else None
    try:
        with _file_lock(_publish_lock_path()):
            with database.transaction(_db_path(db_path), immediate=True) as conn:
                _revalidate_admin(conn, admin, token)
                _ensure_no_publish_pause(conn, heritage_id)
                formal_row = _ensure_heritage_exists(conn, heritage_id)
                formal_digest_value = formal_digest(conn, heritage_id)
                if base_digest != formal_digest_value:
                    raise HeritageAdminError(
                        40902, "正式内容已变化，请重新读取后再设置封面", "base_conflict")
                license_status = None
                if file_id is not None:
                    auth = _authorized_license_for_file(conn, heritage_id, file_id)
                    if auth is None:
                        raise HeritageAdminError(
                            40902, "封面图片尚未取得有效授权", "cover_license_invalid")
                    license_status = auth["license_status"]
                existing = _read_draft(heritage_id)
                revision = (existing.get("revision", 0) if existing else 0) + 1
                draft = {
                    "heritage_id": int(heritage_id),
                    "base_digest": formal_digest_value,
                    "fields": dict((existing or {}).get("fields") or {}),
                    "cover_file_id": file_id,
                    "revision": revision,
                    "updated_by": admin.user_id,
                    "updated_at": time_utils.format_datetime(),
                }
                draft["content_digest"] = _draft_digest(conn, heritage_id, draft)
                _write_draft(heritage_id, draft)
                _insert_audit(
                    conn, admin.user_id, "heritage.cover.set", heritage_id, reason,
                    "success", {
                        "heritage_id": int(heritage_id),
                        "draft_digest": draft["content_digest"],
                        "file_id": file_id,
                        "license_status": license_status,
                    })
    except HeritageAdminError as exc:
        if previous_bytes is not None:
            try:
                _atomic_write_bytes(path, previous_bytes)
            except OSError:
                pass
        else:
            try:
                if path.exists():
                    path.unlink()
            except OSError:
                pass
        _write_failure_audit(
            admin.user_id, "heritage.cover.set", heritage_id, reason,
            exc.code, exc.failure_code, db_path)
        exc.failure_audited = True
        raise
    return {
        "draft": {
            "cover_file_id": file_id,
            "content_digest": draft["content_digest"],
            "revision": draft["revision"],
        }
    }


def get_image_preview(heritage_id: int, file_id: int, db_path=None) -> dict:
    """管理员受控预览非遗目录图片：不暴露静态 URL、不返回绝对路径、不写审计。"""
    if (isinstance(file_id, bool) or not isinstance(file_id, int) or file_id <= 0):
        raise HeritageAdminError(40001, "file_id 不合法", "invalid_file_id")
    with database.get_connection(_db_path(db_path)) as conn:
        _ensure_heritage_exists(conn, heritage_id)
        row = conn.execute(
            "SELECT id, path, mime_type FROM file_record WHERE id = ?",
            (file_id,)).fetchone()
        if row is None:
            raise HeritageAdminError(40401, "图片不存在", "image_not_found")
        data = _row_dict(row)
        if (data["mime_type"] not in ALLOWED_IMAGE_MIMES
                or not heritage_service._valid_cover_rel_path(data["path"])):
            raise HeritageAdminError(40401, "图片不存在", "image_not_found")
        target = heritage_service.resolve_heritage_image_path(data["path"])
        if target is None:
            raise HeritageAdminError(40401, "图片不存在", "image_not_found")
        return {"path": target, "mime_type": data["mime_type"]}


def ensure_v14_ready(db_path=None) -> dict:
    """检查数据库是否严格就绪的 v14；否则返回 503/50312。"""
    info = heritage_schema.inspect_database(_db_path(db_path))
    if (not info.get("db_exists") or not info.get("runtime_ready")
            or info.get("status") not in (
                heritage_schema.STATUS_V14_READY_RECORDED,
                heritage_schema.STATUS_V14_READY_UNRECORDED,
                heritage_schema.STATUS_V14_READY_V15,
                heritage_schema.STATUS_V14_READY_V16)):
        raise HeritageAdminError(
            50312, "资料管理功能尚未启用，请先完成数据库升级", "schema_not_ready")
    return info


def _effective_digest(conn, heritage_id: int) -> str:
    try:
        draft = _read_draft(heritage_id)
    except HeritageAdminError:
        draft = None
    if draft is None:
        return formal_digest(conn, heritage_id)
    return _draft_digest(conn, heritage_id, draft)


def _validate_source_fields(data: dict, existing=None, partial: bool = False) -> dict:
    allowed = set(SOURCE_FIELDS)
    unknown = set(data.keys()) - allowed
    if unknown:
        raise HeritageAdminError(40001, "来源记录包含不允许的字段", "protected_field")
    merged = dict(existing or {})
    if not partial:
        for required in ("title", "publisher", "source_type", "accessed_at"):
            if required not in data:
                raise HeritageAdminError(
                    40001, "来源记录缺少必填字段 %s" % required, "invalid_input")
    if "title" in data or not partial:
        merged["title"] = _clean_text(
            data.get("title"), "来源题名", min_len=1, max_len=200)
    if "publisher" in data or not partial:
        merged["publisher"] = _clean_text(
            data.get("publisher"), "发布机构", min_len=1, max_len=120)
    if "source_type" in data or not partial:
        source_type = data.get("source_type")
        if not isinstance(source_type, str) or source_type not in SOURCE_TYPES:
            raise HeritageAdminError(40001, "来源类型不合法", "invalid_source_type")
        merged["source_type"] = source_type
    if "accessed_at" in data or not partial:
        merged["accessed_at"] = _validate_accessed_at(data.get("accessed_at"))
    if "url" in data or not partial:
        merged["url"] = _validate_url(data.get("url"))
    if "notes" in data or not partial:
        merged["notes"] = _clean_text(
            data.get("notes"), "来源备注", min_len=1, max_len=1000, allow_none=True)
    if not merged.get("url") and not merged.get("notes"):
        raise HeritageAdminError(
            40001, "无原文链接的纸质资料须在备注注明出处", "paper_source_required")
    if merged.get("source_type") == "other" and not merged.get("notes"):
        raise HeritageAdminError(
            40001, "来源类型为其他时须在备注说明理由", "other_source_note_required")
    return merged


def _source_row(conn, source_id: int) -> dict:
    row = conn.execute(
        "SELECT id, heritage_id, title, publisher, url, source_type, accessed_at, "
        "       notes, created_by, created_at "
        "FROM heritage_source_record WHERE id = ?", (source_id,)).fetchone()
    if row is None:
        raise HeritageAdminError(40401, "来源记录不存在", "source_not_found")
    return _row_dict(row)


def create_source(admin, token, heritage_id: int, data: dict, db_path=None) -> dict:
    _reject_unknown_keys(data, set(SOURCE_FIELDS) | {"reason"})
    reason = _require_reason(data.get("reason"))
    source_data = {k: v for k, v in data.items() if k != "reason"}
    fields = _validate_source_fields(source_data, existing=None, partial=False)
    try:
        with database.transaction(_db_path(db_path), immediate=True) as conn:
            _revalidate_admin(conn, admin, token)
            _ensure_no_publish_pause(conn, heritage_id)
            _ensure_heritage_exists(conn, heritage_id)
            now = time_utils.format_datetime()
            cursor = conn.execute(
                "INSERT INTO heritage_source_record "
                "(heritage_id, title, publisher, url, source_type, accessed_at, "
                " notes, created_by, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (int(heritage_id), fields["title"], fields["publisher"],
                 fields["url"], fields["source_type"], fields["accessed_at"],
                 fields["notes"], admin.user_id, now))
            source_id = cursor.lastrowid
            digest = _effective_digest(conn, heritage_id)
            _insert_audit(
                conn, admin.user_id, "heritage.source.create", heritage_id, reason,
                "success", {
                    "heritage_id": int(heritage_id),
                    "source_id": source_id,
                    "source_type": fields["source_type"],
                })
            source = _source_row(conn, source_id)
    except HeritageAdminError as exc:
        _write_failure_audit(
            admin.user_id, "heritage.source.create", heritage_id, reason,
            exc.code, exc.failure_code, db_path)
        exc.failure_audited = True
        raise
    return {"source": source, "content_digest": digest}


def update_source(admin, token, heritage_id: int, source_id: int,
                  data: dict, db_path=None) -> dict:
    _reject_unknown_keys(data, set(SOURCE_FIELDS) | {"reason"})
    reason = _require_reason(data.get("reason"))
    try:
        with database.transaction(_db_path(db_path), immediate=True) as conn:
            _revalidate_admin(conn, admin, token)
            _ensure_no_publish_pause(conn, heritage_id)
            _ensure_heritage_exists(conn, heritage_id)
            existing_row = conn.execute(
                "SELECT * FROM heritage_source_record WHERE id = ? AND heritage_id = ?",
                (int(source_id), int(heritage_id))).fetchone()
            if existing_row is None:
                raise HeritageAdminError(40401, "来源记录不存在", "source_not_found")
            existing = _row_dict(existing_row)
            source_data = {k: v for k, v in data.items() if k != "reason"}
            fields = _validate_source_fields(
                source_data, existing=existing, partial=True)
            conn.execute(
                "UPDATE heritage_source_record SET title = ?, publisher = ?, url = ?, "
                "source_type = ?, accessed_at = ?, notes = ? WHERE id = ? AND heritage_id = ?",
                (fields["title"], fields["publisher"], fields["url"],
                 fields["source_type"], fields["accessed_at"], fields["notes"],
                 int(source_id), int(heritage_id)))
            digest = _effective_digest(conn, heritage_id)
            _insert_audit(
                conn, admin.user_id, "heritage.source.update", heritage_id, reason,
                "success", {
                    "heritage_id": int(heritage_id),
                    "source_id": int(source_id),
                    "source_type": fields["source_type"],
                })
            source = _source_row(conn, source_id)
    except HeritageAdminError as exc:
        _write_failure_audit(
            admin.user_id, "heritage.source.update", heritage_id, reason,
            exc.code, exc.failure_code, db_path)
        exc.failure_audited = True
        raise
    return {"source": source, "content_digest": digest}


def delete_source(admin, token, heritage_id: int, source_id: int,
                  data: dict, db_path=None) -> dict:
    _reject_unknown_keys(data, {"reason"})
    reason = _require_reason(data.get("reason"))
    try:
        with database.transaction(_db_path(db_path), immediate=True) as conn:
            _revalidate_admin(conn, admin, token)
            _ensure_no_publish_pause(conn, heritage_id)
            _ensure_heritage_exists(conn, heritage_id)
            existing_row = conn.execute(
                "SELECT * FROM heritage_source_record WHERE id = ? AND heritage_id = ?",
                (int(source_id), int(heritage_id))).fetchone()
            if existing_row is None:
                raise HeritageAdminError(40401, "来源记录不存在", "source_not_found")
            existing = _row_dict(existing_row)
            refs = conn.execute(
                "SELECT COUNT(*) AS c FROM heritage_image_license WHERE source_record_id = ?",
                (int(source_id),)).fetchone()["c"]
            if refs > 0:
                raise HeritageAdminError(
                    40902, "来源记录被图片授权记录引用，无法删除", "source_in_use")
            conn.execute(
                "DELETE FROM heritage_source_record WHERE id = ? AND heritage_id = ?",
                (int(source_id), int(heritage_id)))
            digest = _effective_digest(conn, heritage_id)
            _insert_audit(
                conn, admin.user_id, "heritage.source.delete", heritage_id, reason,
                "success", {
                    "heritage_id": int(heritage_id),
                    "source_id": int(source_id),
                    "source_type": existing.get("source_type"),
                })
    except HeritageAdminError as exc:
        _write_failure_audit(
            admin.user_id, "heritage.source.delete", heritage_id, reason,
            exc.code, exc.failure_code, db_path)
        exc.failure_audited = True
        raise
    return {"id": int(source_id), "deleted": True, "content_digest": digest}


def _license_row(conn, license_id: int) -> dict:
    row = conn.execute(
        "SELECT id, heritage_id, file_id, source_record_id, license_status, "
        "       license_name, evidence_note, attribution, reviewed_by, reviewed_at, "
        "       created_at, updated_at "
        "FROM heritage_image_license WHERE id = ?", (license_id,)).fetchone()
    if row is None:
        raise HeritageAdminError(40401, "授权记录不存在", "license_not_found")
    return _row_dict(row)


def update_license(admin, token, heritage_id: int, data: dict, db_path=None) -> dict:
    _reject_unknown_keys(data, set(LICENSE_FIELDS) | {"reason"})
    reason = _require_reason(data.get("reason"))
    license_status = data.get("license_status")
    if not isinstance(license_status, str) or license_status not in LICENSE_STATUSES:
        raise HeritageAdminError(40001, "授权状态不合法", "invalid_license_status")
    file_id = data.get("file_id")
    if file_id is not None and (
            isinstance(file_id, bool) or not isinstance(file_id, int) or file_id <= 0):
        raise HeritageAdminError(40001, "file_id 不合法", "invalid_file_id")
    source_record_id = data.get("source_record_id")
    if source_record_id is not None and (
            isinstance(source_record_id, bool) or not isinstance(source_record_id, int)
            or source_record_id <= 0):
        raise HeritageAdminError(40001, "source_record_id 不合法", "invalid_source_id")
    license_name = _clean_text(
        data.get("license_name"), "许可名称", min_len=1, max_len=200, allow_none=True)
    evidence_note = _clean_text(
        data.get("evidence_note"), "授权证据", min_len=1, max_len=1000, allow_none=True)
    attribution = _clean_text(
        data.get("attribution"), "署名要求", min_len=1, max_len=500, allow_none=True)
    if license_status == "authorized":
        if not license_name or not evidence_note:
            raise HeritageAdminError(
                40001, "授权通过时必须填写许可名称与授权证据", "license_evidence_required")
        if file_id is not None and source_record_id is None:
            raise HeritageAdminError(
                40001, "授权图片必须关联同一项目的来源记录", "license_source_required")
    try:
        with database.transaction(_db_path(db_path), immediate=True) as conn:
            _revalidate_admin(conn, admin, token)
            _ensure_no_publish_pause(conn, heritage_id)
            _ensure_heritage_exists(conn, heritage_id)
            if file_id is not None:
                _validate_file_record(
                    conn, file_id, require_exists=(license_status == "authorized"))
            if source_record_id is not None:
                source_row = conn.execute(
                    "SELECT id FROM heritage_source_record WHERE id = ? AND heritage_id = ?",
                    (int(source_record_id), int(heritage_id))).fetchone()
                if source_row is None:
                    raise HeritageAdminError(
                        40001, "来源记录不存在或不属于当前项目", "invalid_source_id")
            now = time_utils.format_datetime()
            if file_id is not None:
                existing = conn.execute(
                    "SELECT id FROM heritage_image_license "
                    "WHERE heritage_id = ? AND file_id = ?",
                    (int(heritage_id), int(file_id))).fetchone()
            else:
                existing = conn.execute(
                    "SELECT id FROM heritage_image_license "
                    "WHERE heritage_id = ? AND file_id IS NULL ORDER BY id ASC LIMIT 1",
                    (int(heritage_id),)).fetchone()
            if existing is not None:
                license_id = existing["id"]
                conn.execute(
                    "UPDATE heritage_image_license SET source_record_id = ?, "
                    "license_status = ?, license_name = ?, evidence_note = ?, "
                    "attribution = ?, reviewed_by = ?, reviewed_at = ?, updated_at = ? "
                    "WHERE id = ?",
                    (source_record_id, license_status, license_name, evidence_note,
                     attribution, admin.user_id, now, now, license_id))
            else:
                cursor = conn.execute(
                    "INSERT INTO heritage_image_license "
                    "(heritage_id, file_id, source_record_id, license_status, "
                    " license_name, evidence_note, attribution, reviewed_by, "
                    " reviewed_at, created_at, updated_at) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (int(heritage_id), file_id, source_record_id, license_status,
                     license_name, evidence_note, attribution, admin.user_id,
                     now, now, now))
                license_id = cursor.lastrowid
            digest = _effective_digest(conn, heritage_id)
            _insert_audit(
                conn, admin.user_id, "heritage.license.update", heritage_id, reason,
                "success", {
                    "heritage_id": int(heritage_id),
                    "license_id": license_id,
                    "file_id": file_id,
                    "license_status": license_status,
                })
            license_row = _license_row(conn, license_id)
    except HeritageAdminError as exc:
        _write_failure_audit(
            admin.user_id, "heritage.license.update", heritage_id, reason,
            exc.code, exc.failure_code, db_path)
        exc.failure_audited = True
        raise
    return {"license": license_row, "content_digest": digest}


def create_review(admin, token, heritage_id: int, data: dict, db_path=None) -> dict:
    _reject_unknown_keys(
        data, {"review_round", "result", "content_digest",
               "evidence_source_ids", "notes", "reason"})
    review_round = data.get("review_round")
    if isinstance(review_round, bool) or review_round not in REVIEW_ROUNDS:
        raise HeritageAdminError(40001, "审核轮次只能为 1 或 2", "invalid_review_round")
    result = data.get("result")
    if not isinstance(result, str) or result not in REVIEW_RESULTS:
        raise HeritageAdminError(40001, "审核结论不合法", "invalid_review_result")
    content_digest = data.get("content_digest")
    if not _is_digest(content_digest):
        raise HeritageAdminError(40001, "content_digest 不合法", "invalid_input")
    notes = _clean_text(data.get("notes"), "审核说明", min_len=2, max_len=1000)
    if "reason" in data:
        reason = _require_reason(data.get("reason"))
    else:
        reason = "提交审核"
    try:
        with database.transaction(_db_path(db_path), immediate=True) as conn:
            _revalidate_admin(conn, admin, token)
            _ensure_no_publish_pause(conn, heritage_id)
            formal_row = _ensure_heritage_exists(conn, heritage_id)
            draft = _read_draft(heritage_id)
            if draft is None:
                raise HeritageAdminError(40902, "请先保存草稿再提交审核", "draft_missing")
            current_digest = _draft_digest(conn, heritage_id, draft)
            if content_digest != current_digest:
                raise HeritageAdminError(
                    40902, "内容已变化，请重新读取草稿后再提交审核", "digest_mismatch")
            evidence_ids = _parse_evidence_ids(
                data.get("evidence_source_ids"), conn, heritage_id,
                require_non_empty=(result == "passed"))
            if review_round == 2:
                latest = _latest_reviews(conn, heritage_id)
                r1 = latest.get(1)
                if (r1 is None or r1["result"] != "passed"
                        or r1["content_digest"] != current_digest):
                    raise HeritageAdminError(
                        40902, "请先完成当前内容版本的初审通过，再提交复审",
                        "round1_not_passed")
            now = time_utils.format_datetime()
            cursor = conn.execute(
                "INSERT INTO heritage_review_record "
                "(heritage_id, review_round, result, content_digest, "
                " evidence_source_ids, notes, reviewer_admin_id, created_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (int(heritage_id), review_round, result, content_digest,
                 json.dumps(evidence_ids, ensure_ascii=False, separators=(",", ":")),
                 notes, admin.user_id, now))
            review_id = cursor.lastrowid
            _insert_audit(
                conn, admin.user_id, "heritage.review.create", heritage_id, reason,
                "success", {
                    "heritage_id": int(heritage_id),
                    "review_id": review_id,
                    "review_round": review_round,
                    "review_result": result,
                    "content_digest": content_digest,
                })
            review = _row_dict(conn.execute(
                "SELECT * FROM heritage_review_record WHERE id = ?", (review_id,)
            ).fetchone())
            review["evidence_source_ids"] = evidence_ids
            review_status = _review_status(conn, heritage_id, draft, formal_row)
    except HeritageAdminError as exc:
        _write_failure_audit(
            admin.user_id, "heritage.review.create", heritage_id, reason,
            exc.code, exc.failure_code, db_path)
        exc.failure_audited = True
        raise
    return {"review": review, "review_status": review_status}


def check_consistency_admin() -> dict:
    """只读一致性检查：只返回脱敏差异摘要，不自动修复，不含物理路径。"""
    try:
        return _consistency_sanitized()
    except update_heritage.HeritageUpdateError:
        raise HeritageAdminError(
            50001, "一致性检查失败，请检查资料 JSON 与数据库", "consistency_failed")


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _exclusive_write(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "xb") as handle:
        handle.write(data)
        handle.flush()
        os.fsync(handle.fileno())


def _create_backup_bundle(heritage_id: int, db_path=None) -> dict:
    """创建资料专属备份（数据库 + JSON + 可选草稿）并逐项校验哈希与完整性。"""
    source_db = _db_path(db_path)
    json_path = _json_path()
    if not source_db.is_file() or not json_path.is_file():
        raise HeritageAdminError(50001, "备份创建或校验失败", "backup_failed")
    created_files = []
    try:
        backup_path = Path(update_heritage.create_backup(
            source_db, backups_dir=_backups_dir()))
        created_files.append(backup_path)
        if not backup_path.is_file():
            raise RuntimeError("backup_missing")
        with database.get_connection(backup_path) as conn:
            integrity = conn.execute("PRAGMA integrity_check").fetchone()[0]
            ids = {row[0] for row in conn.execute(
                "SELECT id FROM heritage").fetchall()}
        if integrity != "ok" or not set(BASELINE_HERITAGE_IDS).issubset(ids):
            raise RuntimeError("backup_verify_failed")
        backup_sha = _sha256_file(backup_path)
        backup_size = backup_path.stat().st_size

        json_bytes = json_path.read_bytes()
        json_target = _backups_dir() / (backup_path.stem + "_heritage_data.json")
        _exclusive_write(json_target, json_bytes)
        created_files.append(json_target)
        if _sha256_file(json_target) != hashlib.sha256(json_bytes).hexdigest():
            raise RuntimeError("backup_json_verify_failed")

        draft_path = _draft_path(heritage_id)
        includes = ["database", "json"]
        if draft_path.is_file():
            draft_bytes = draft_path.read_bytes()
            draft_target = _backups_dir() / (
                backup_path.stem + "_draft_%d.json" % int(heritage_id))
            _exclusive_write(draft_target, draft_bytes)
            created_files.append(draft_target)
            if _sha256_file(draft_target) != hashlib.sha256(draft_bytes).hexdigest():
                raise RuntimeError("backup_draft_verify_failed")
            includes.append("draft")
        return {
            "name": backup_path.name,
            "size": backup_size,
            "sha256": backup_sha,
            "created_at": time_utils.format_datetime(),
            "includes": includes,
        }
    except HeritageAdminError:
        for path in created_files:
            try:
                path.unlink()
            except OSError:
                pass
        raise
    except Exception:
        for path in created_files:
            try:
                path.unlink()
            except OSError:
                pass
        raise HeritageAdminError(50001, "备份创建或校验失败", "backup_failed")


def create_backup(admin, token, heritage_id: int, data: dict, db_path=None) -> dict:
    _reject_unknown_keys(data, {"reason"})
    reason = _require_reason(data.get("reason"))
    try:
        with database.transaction(_db_path(db_path), immediate=True) as conn:
            _revalidate_admin(conn, admin, token)
            _ensure_no_publish_pause(conn, heritage_id)
            _ensure_heritage_exists(conn, heritage_id)
        info = _create_backup_bundle(heritage_id, db_path)
        with database.transaction(_db_path(db_path), immediate=True) as conn:
            _revalidate_admin(conn, admin, token)
            _ensure_heritage_exists(conn, heritage_id)
            _insert_audit(
                conn, admin.user_id, "heritage.backup.create", heritage_id, reason,
                "success", {
                    "heritage_id": int(heritage_id),
                    "backup_name": info["name"],
                    "backup_sha256": info["sha256"],
                    "backup_size": info["size"],
                })
    except HeritageAdminError as exc:
        _write_failure_audit(
            admin.user_id, "heritage.backup.create", heritage_id, reason,
            exc.code, exc.failure_code, db_path)
        exc.failure_audited = True
        raise
    return {"backup": {
        "name": info["name"],
        "size": info["size"],
        "sha256": info["sha256"],
        "created_at": info["created_at"],
    }}


class HeritagePublishPending(Exception):
    """数据库已提交但 JSON 同步待恢复；接口据此返回 500/50001 + publish_id。"""

    def __init__(self, publish_id: str, heritage_id: int):
        super().__init__("publish_pending_recovery")
        self.publish_id = publish_id
        self.heritage_id = heritage_id


def _compute_target_row(formal_row: dict, draft: dict) -> dict:
    row = dict(formal_row)
    fields = draft.get("fields") or {}
    for field in UPDATABLE_FIELDS:
        if field in fields:
            row[field] = fields[field]
    row["cover_file_id"] = draft.get("cover_file_id", formal_row.get("cover_file_id"))
    return row


def _build_target_json_bytes(current_payload: dict, target_row: dict,
                             date_str: str) -> tuple:
    """按现有 JSON 结构重建目标字节；只更新目标项目的白名单字段与 updated_at。"""
    if not isinstance(current_payload, dict) or not isinstance(
            current_payload.get("items"), list):
        raise RuntimeError("json_payload_invalid")
    payload = json.loads(json.dumps(current_payload, ensure_ascii=False))
    found = False
    for item in payload["items"]:
        if isinstance(item, dict) and item.get("id") == target_row["id"]:
            found = True
            for field in ("name",) + UPDATABLE_FIELDS:
                value = target_row.get(field)
                if value is None:
                    item.pop(field, None)
                else:
                    item[field] = value
            break
    if not found:
        raise RuntimeError("json_item_missing")
    payload["updated_at"] = date_str
    data = (json.dumps(payload, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
    return data, payload


def _json_temp_path(publish_id: str) -> Path:
    return _json_path().parent / (".%s.%s.tmp" % (JSON_FILE_NAME, publish_id))


def _write_temp_bytes(path: Path, data: bytes) -> None:
    if path.exists():
        path.unlink()
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "wb") as handle:
        handle.write(data)
        handle.flush()
        os.fsync(handle.fileno())
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass
    _fsync_dir(path.parent)


def _sync_json_bytes(publish_id: str, data: bytes) -> None:
    """写入临时文件并原子替换 JSON；测试可替换本函数模拟替换失败。"""
    temp_path = _json_temp_path(publish_id)
    _write_temp_bytes(temp_path, data)
    if _sha256_file(temp_path) != hashlib.sha256(data).hexdigest():
        raise RuntimeError("temp_json_verify_failed")
    os.replace(temp_path, _json_path())
    _fsync_dir(_json_path().parent)


def _mark_journal(record_path: Path, journal: dict) -> None:
    journal["updated_at"] = time_utils.format_datetime()
    _atomic_write_json(record_path, journal)


def _sync_audit_exists(conn, heritage_id: int, publish_id: str) -> bool:
    pattern = '%"publish_id":"' + publish_id + '"%'
    row = conn.execute(
        "SELECT 1 FROM admin_audit_log "
        "WHERE action_type = 'heritage.publish.sync' AND result = 'success' "
        "  AND target_type = 'heritage' AND target_id = ? "
        "  AND detail_json LIKE ? LIMIT 1",
        (str(int(heritage_id)), pattern)).fetchone()
    return row is not None


def _delete_draft_if_matches(heritage_id: int, target_digest: str) -> None:
    try:
        draft = _read_draft(heritage_id)
    except HeritageAdminError:
        return
    if draft is not None and draft.get("content_digest") == target_digest:
        try:
            _draft_path(heritage_id).unlink()
        except OSError:
            pass


def _recover_result(publish_id, heritage_id, phase, action, json_synced,
                    recovered, blocked=False, **extra):
    result = {
        "publish_id": publish_id,
        "heritage_id": heritage_id,
        "phase": phase,
        "action": action,
        "json_synced": bool(json_synced),
        "recovered": bool(recovered),
        "blocked": bool(blocked),
    }
    result.update(extra)
    return result


def _mark_needs_attention(path: Path, journal: dict, error_code: str) -> None:
    try:
        journal["phase"] = "needs_attention"
        journal["last_error_code"] = error_code
        journal["attempts"] = int(journal.get("attempts") or 0) + 1
        _mark_journal(path, journal)
    except Exception:
        pass


def _write_recovery_sync_audit(admin, token, heritage_id: int, publish_id: str,
                               to_digest: str, json_synced: bool,
                               reason: str, db_path=None) -> None:
    with database.transaction(_db_path(db_path), immediate=True) as conn:
        _revalidate_admin(conn, admin, token)
        if not _sync_audit_exists(conn, heritage_id, publish_id):
            _insert_audit(
                conn, admin.user_id, "heritage.publish.sync", heritage_id, reason,
                "success", {
                    "heritage_id": int(heritage_id),
                    "publish_id": publish_id,
                    "to_digest": to_digest,
                    "json_synced": bool(json_synced),
                })


def _recover_record(path: Path, record: dict, admin, token, db_path=None,
                    audit_reason: str = "恢复未完成发布") -> dict:
    """按数据库当前正式指纹与记录 base/target 指纹分支，可重入推进单条记录。"""
    if isinstance(record, dict) and record.get("kind") == "submission_publish":
        # S15：新投稿发布使用同一发布锁/目录/备份与恢复流程，按专用记录类型分派恢复。
        from backend.services import heritage_submission_service
        return heritage_submission_service.recover_submission_record(
            path, record, admin, token, db_path=db_path,
            audit_reason=audit_reason)
    publish_id = record.get("publish_id") if isinstance(record, dict) else None
    heritage_id = record.get("heritage_id") if isinstance(record, dict) else None
    phase = record.get("phase") if isinstance(record, dict) else None
    base_digest = record.get("base_digest") if isinstance(record, dict) else None
    target_digest = record.get("target_digest") if isinstance(record, dict) else None
    if (not isinstance(publish_id, str) or not publish_id
            or isinstance(heritage_id, bool) or not isinstance(heritage_id, int)
            or heritage_id <= 0
            or not _is_digest(base_digest) or not _is_digest(target_digest)):
        return _recover_result(
            publish_id or path.stem, heritage_id, phase or "corrupt",
            "manual_required", False, False, blocked=True,
            blockers=["publish_record_corrupt"])

    if phase == "needs_attention":
        return _recover_result(
            publish_id, heritage_id, "needs_attention", "manual_required",
            False, False, blocked=True, blockers=["needs_attention"],
            backup_name=record.get("backup_name"),
            base_digest=base_digest, target_digest=target_digest,
            last_error_code=record.get("last_error_code"))

    try:
        with database.get_connection(_db_path(db_path)) as conn:
            row = conn.execute(
                "SELECT id FROM heritage WHERE id = ?", (int(heritage_id),)).fetchone()
            if row is None:
                raise RuntimeError("heritage_missing")
            current_digest = formal_digest(conn, heritage_id)
    except Exception:
        _mark_needs_attention(path, record, "heritage_missing")
        return _recover_result(
            publish_id, heritage_id, "needs_attention", "manual_required",
            False, False, blocked=True, blockers=["heritage_missing"],
            backup_name=record.get("backup_name"))

    if phase == "done":
        try:
            if path.exists():
                path.unlink()
        except OSError:
            pass
        try:
            temp = _json_temp_path(publish_id)
            if temp.exists():
                temp.unlink()
        except OSError:
            pass
        return _recover_result(
            publish_id, heritage_id, "done", "cleanup_done", True, True)

    if current_digest == target_digest:
        # 数据库已提交：按数据库重建目标 JSON 并原子同步；不整库覆盖备份。
        try:
            with database.get_connection(_db_path(db_path)) as conn:
                db_row = _row_dict(conn.execute(
                    "SELECT * FROM heritage WHERE id = ?",
                    (int(heritage_id),)).fetchone())
            current_payload = json.loads(_json_path().read_text(encoding="utf-8"))
            date_str = (record.get("created_at")
                        or time_utils.today_cn().isoformat())[:10]
            rebuilt_bytes, _ = _build_target_json_bytes(
                current_payload, db_row, date_str)
            if hashlib.sha256(rebuilt_bytes).hexdigest() != record.get(
                    "target_json_sha256"):
                raise RuntimeError("json_target_mismatch")
        except Exception:
            # 目标字节无法复现：属于需要人工核对的歧义状态。
            _mark_needs_attention(path, record, "json_target_mismatch")
            _write_failure_audit(
                admin.user_id, "heritage.publish.sync", heritage_id,
                audit_reason, 50001, "json_target_mismatch", db_path)
            return _recover_result(
                publish_id, heritage_id, "needs_attention", "manual_required",
                False, False, blocked=True, blockers=["json_target_mismatch"],
                backup_name=record.get("backup_name"))
        try:
            _sync_json_bytes(publish_id, rebuilt_bytes)
            consistency = _consistency_raw()
            if not consistency.get("consistent") or consistency.get("duplicate_ids"):
                raise RuntimeError("consistency_failed")
        except RuntimeError as exc:
            if str(exc) == "consistency_failed":
                _mark_needs_attention(path, record, "consistency_failed")
                phase_now, blockers_now = "needs_attention", ["consistency_failed"]
            else:
                # 临时文件/替换失败可重试：保留 json_syncing 记录等待下次恢复。
                try:
                    record["phase"] = "json_syncing"
                    record["last_error_code"] = "json_sync_failed"
                    record["attempts"] = int(record.get("attempts") or 0) + 1
                    _mark_journal(path, record)
                except Exception:
                    pass
                phase_now, blockers_now = "json_syncing", ["json_sync_failed"]
            _write_failure_audit(
                admin.user_id, "heritage.publish.sync", heritage_id,
                audit_reason, 50001, blockers_now[0], db_path)
            return _recover_result(
                publish_id, heritage_id, phase_now, "retry_failed",
                False, False, blocked=True, blockers=blockers_now,
                backup_name=record.get("backup_name"))
        except Exception:
            try:
                record["phase"] = "json_syncing"
                record["last_error_code"] = "json_sync_failed"
                record["attempts"] = int(record.get("attempts") or 0) + 1
                _mark_journal(path, record)
            except Exception:
                pass
            _write_failure_audit(
                admin.user_id, "heritage.publish.sync", heritage_id,
                audit_reason, 50001, "json_sync_failed", db_path)
            return _recover_result(
                publish_id, heritage_id, "json_syncing", "retry_failed",
                False, False, blocked=True, blockers=["json_sync_failed"],
                backup_name=record.get("backup_name"))
        try:
            _write_recovery_sync_audit(
                admin, token, heritage_id, publish_id, target_digest, True,
                audit_reason, db_path)
        except Exception:
            # 同步审计失败可重试：JSON 已同步，记录保留为 json_syncing。
            try:
                record["phase"] = "json_syncing"
                record["last_error_code"] = "sync_audit_failed"
                record["attempts"] = int(record.get("attempts") or 0) + 1
                _mark_journal(path, record)
            except Exception:
                pass
            _write_failure_audit(
                admin.user_id, "heritage.publish.sync", heritage_id,
                audit_reason, 50001, "sync_audit_failed", db_path)
            return _recover_result(
                publish_id, heritage_id, "json_syncing", "retry_failed",
                True, False, blocked=True, blockers=["sync_audit_failed"],
                backup_name=record.get("backup_name"))
        _delete_draft_if_matches(heritage_id, target_digest)
        try:
            record["phase"] = "done"
            record["attempts"] = int(record.get("attempts") or 0) + 1
            record["last_error_code"] = None
            _mark_journal(path, record)
            path.unlink()
        except OSError:
            pass
        try:
            temp = _json_temp_path(publish_id)
            if temp.exists():
                temp.unlink()
        except OSError:
            pass
        return _recover_result(
            publish_id, heritage_id, "done", "sync_completed", True, True)

    if current_digest == base_digest:
        # 数据库未提交：清理临时 JSON 与 prepared 记录，保留草稿。
        try:
            temp = _json_temp_path(publish_id)
            if temp.exists():
                temp.unlink()
            if path.exists():
                path.unlink()
        except OSError:
            pass
        try:
            _write_recovery_sync_audit(
                admin, token, heritage_id, publish_id, target_digest, False,
                audit_reason, db_path)
        except Exception:
            pass
        return _recover_result(
            publish_id, heritage_id, "discarded", "discarded_prepared",
            False, True)

    # 当前指纹既不是 base 也不是 target：存在并发变更，绝不猜测覆盖。
    _mark_needs_attention(path, record, "concurrent_change")
    _write_failure_audit(
        admin.user_id, "heritage.publish.sync", heritage_id, audit_reason,
        40902, "concurrent_change", db_path)
    return _recover_result(
        publish_id, heritage_id, "needs_attention", "manual_required",
        False, False, blocked=True, blockers=["concurrent_change"],
        backup_name=record.get("backup_name"),
        base_digest=base_digest, target_digest=target_digest,
        current_digest=current_digest)


def _recover_all_locked(admin, token, db_path=None,
                        audit_reason: str = "恢复未完成发布") -> list:
    pdir = _publish_dir()
    if not pdir.exists():
        return []
    results = []
    for path in sorted(pdir.glob("*.json")):
        try:
            record = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            results.append(_recover_result(
                path.stem, None, "corrupt", "manual_required",
                False, False, blocked=True, blockers=["publish_record_corrupt"]))
            continue
        if not isinstance(record, dict):
            results.append(_recover_result(
                path.stem, None, "corrupt", "manual_required",
                False, False, blocked=True, blockers=["publish_record_corrupt"]))
            continue
        results.append(_recover_record(
            path, record, admin, token, db_path, audit_reason))
    return results


def recover_publish(admin, token, data: dict, db_path=None) -> dict:
    """手动恢复未完成发布记录；needs_attention 只读返回阻断信息。"""
    _reject_unknown_keys(data, {"reason"})
    reason = _require_reason(data.get("reason"))
    try:
        with _file_lock(_publish_lock_path()):
            results = _recover_all_locked(
                admin, token, db_path, audit_reason=reason)
    except HeritageAdminError as exc:
        _write_failure_audit(
            admin.user_id, "heritage.publish.sync", 0, reason,
            exc.code, exc.failure_code, db_path)
        exc.failure_audited = True
        raise
    if not results:
        return {
            "publish_id": None,
            "heritage_id": None,
            "phase": None,
            "action": "none",
            "json_synced": True,
            "recovered": False,
            "blockers": [],
        }
    primary = next((r for r in results if r.get("blocked")), results[-1])
    response = dict(primary)
    if len(results) > 1:
        response["records"] = results
    return response


def publish_heritage(admin, token, heritage_id: int, data: dict, db_path=None) -> dict:
    """发布草稿：备份 → prepared 记录 → 数据库事务 → JSON 同步 → 清理。"""
    _reject_unknown_keys(
        data, {"draft_digest", "base_digest", "reason", "confirm"})
    draft_digest = data.get("draft_digest")
    base_digest = data.get("base_digest")
    if not _is_digest(draft_digest) or not _is_digest(base_digest):
        raise HeritageAdminError(40001, "发布指纹参数不合法", "invalid_input")
    if data.get("confirm") is not True:
        raise HeritageAdminError(40001, "发布需要二次确认 confirm=true", "confirm_required")
    reason = _require_reason(data.get("reason"))
    publish_id = None
    temp_path = None
    journal_path = None
    journal = None
    try:
        with _file_lock(_publish_lock_path()):
            # 1. 恢复前置检查：先处理所有未完成记录，无法判定则暂停发布。
            recovery_results = _recover_all_locked(
                admin, token, db_path, audit_reason="发布前自动恢复")
            blocked = [r for r in recovery_results if r.get("blocked")]
            if blocked:
                first = blocked[0]
                raise HeritageAdminError(
                    40902, "存在待人工核对的发布记录，已暂停发布", "publish_paused",
                    data={
                        "publish_id": first.get("publish_id"),
                        "blocked_reason": (first.get("blockers") or ["publish_paused"])[0],
                    })

            # 2. 只读预检
            with database.get_connection(_db_path(db_path)) as conn:
                formal_row = _ensure_heritage_exists(conn, heritage_id)
                formal_digest_value = formal_digest(conn, heritage_id)
                if base_digest != formal_digest_value:
                    raise HeritageAdminError(
                        40902, "正式内容已变化，请重新读取后再发布", "base_conflict")
                draft = _read_draft(heritage_id)
                if draft is None:
                    raise HeritageAdminError(40902, "请先保存草稿", "draft_missing")
                if draft.get("base_digest") != formal_digest_value:
                    raise HeritageAdminError(
                        40902, "正式内容、来源或授权已变化，请重新保存草稿",
                        "base_stale")
                effective_digest = _draft_digest(conn, heritage_id, draft)
                if draft.get("content_digest") != effective_digest:
                    raise HeritageAdminError(
                        40902, "草稿指纹已变化，请重新保存草稿", "draft_digest_stale")
                if draft_digest != effective_digest:
                    raise HeritageAdminError(
                        40902, "内容已变化，请重新读取后再发布", "digest_mismatch")
                blockers = _publish_blockers(
                    conn, heritage_id, formal_row, draft, formal_digest_value)
                if blockers:
                    raise HeritageAdminError(
                        40902, blockers[0]["message"], blockers[0]["code"],
                        data={"blockers": blockers})
                target_row = _compute_target_row(formal_row, draft)
                sources = _fetch_sources(conn, heritage_id)
                licenses = _fetch_licenses(conn, heritage_id)
                if _canonical_digest(_digest_payload(
                        target_row, sources, licenses)) != effective_digest:
                    raise HeritageAdminError(
                        40902, "目标内容指纹校验失败", "digest_mismatch")
                existing_ids = {row[0] for row in conn.execute(
                    "SELECT id FROM heritage").fetchall()}
                if not set(BASELINE_HERITAGE_IDS).issubset(existing_ids):
                    raise HeritageAdminError(
                        40902, "既有 13 项非遗资料不完整，已中止发布",
                        "heritage_count_invalid")
                expected_total = len(existing_ids)
                current_payload = json.loads(_json_path().read_text(encoding="utf-8"))

            # 3. 备份 + 目标 JSON 临时文件 + prepared 发布记录（均在数据库事务之前）
            try:
                backup = _create_backup_bundle(heritage_id, db_path)
                now = time_utils.format_datetime()
                publish_id = "pub_%d_%s" % (int(heritage_id), uuid.uuid4().hex[:16])
                date_str = now[:10]
                target_bytes, _ = _build_target_json_bytes(
                    current_payload, target_row, date_str)
                target_json_sha = hashlib.sha256(target_bytes).hexdigest()
                temp_path = _json_temp_path(publish_id)
                _write_temp_bytes(temp_path, target_bytes)
                if _sha256_file(temp_path) != target_json_sha:
                    raise HeritageAdminError(
                        50001, "服务器内部错误", "temp_json_verify_failed")
                journal = {
                    "publish_id": publish_id,
                    "heritage_id": int(heritage_id),
                    "admin_user_id": admin.user_id,
                    "reason": reason,
                    "base_digest": formal_digest_value,
                    "target_digest": effective_digest,
                    "target_json_sha256": target_json_sha,
                    "backup_name": backup["name"],
                    "backup_sha256": backup["sha256"],
                    "audit_id": None,
                    "phase": "prepared",
                    "attempts": 0,
                    "last_error_code": None,
                    "created_at": now,
                    "updated_at": now,
                }
                journal_path = _publish_record_path(heritage_id)
                _atomic_write_json(journal_path, journal)
            except HeritageAdminError:
                for cleanup_path in (temp_path, journal_path):
                    try:
                        if cleanup_path is not None and cleanup_path.exists():
                            cleanup_path.unlink()
                    except OSError:
                        pass
                raise
            except Exception:
                for cleanup_path in (temp_path, journal_path):
                    try:
                        if cleanup_path is not None and cleanup_path.exists():
                            cleanup_path.unlink()
                    except OSError:
                        pass
                raise HeritageAdminError(
                    50001, "服务器内部错误", "prepare_failed")

            # 4. 数据库事务：复核 + 只更新白名单字段/封面 + 审计
            try:
                with database.transaction(_db_path(db_path), immediate=True) as conn:
                    _revalidate_admin(conn, admin, token)
                    current_journal = json.loads(
                        journal_path.read_text(encoding="utf-8"))
                    if (current_journal.get("publish_id") != publish_id
                            or current_journal.get("phase") != "prepared"):
                        raise HeritageAdminError(
                            40902, "发布记录状态已变化，请重新读取", "publish_state_changed")
                    before_row = _ensure_heritage_exists(conn, heritage_id)
                    if formal_digest(conn, heritage_id) != base_digest:
                        raise HeritageAdminError(
                            40902, "正式内容已变化，请重新读取后再发布", "base_conflict")
                    draft_now = _read_draft(heritage_id)
                    if draft_now is None:
                        raise HeritageAdminError(40902, "草稿已不存在", "draft_missing")
                    if _draft_digest(conn, heritage_id, draft_now) != effective_digest:
                        raise HeritageAdminError(
                            40902, "草稿内容已变化，请重新读取后再发布", "digest_mismatch")
                    blockers_now = _publish_blockers(
                        conn, heritage_id, before_row, draft_now, base_digest,
                        check_pause=False)
                    if blockers_now:
                        raise HeritageAdminError(
                            40902, blockers_now[0]["message"],
                            blockers_now[0]["code"], data={"blockers": blockers_now})
                    target_row_now = _compute_target_row(before_row, draft_now)
                    conn.execute(
                        "UPDATE heritage SET category = ?, level = ?, region = ?, "
                        "description = ?, history = ?, craft_process = ?, pattern = ?, "
                        "color = ?, source = ?, cover_file_id = ? WHERE id = ?",
                        (target_row_now.get("category"), target_row_now.get("level"),
                         target_row_now.get("region"), target_row_now.get("description"),
                         target_row_now.get("history"), target_row_now.get("craft_process"),
                         target_row_now.get("pattern"), target_row_now.get("color"),
                         target_row_now.get("source"), target_row_now.get("cover_file_id"),
                         int(heritage_id)))
                    after_row = _ensure_heritage_exists(conn, heritage_id)
                    if (after_row.get("id") != before_row.get("id")
                            or after_row.get("name") != before_row.get("name")
                            or after_row.get("created_at") != before_row.get("created_at")):
                        raise RuntimeError("protected_field_changed")
                    total_rows = conn.execute(
                        "SELECT COUNT(*) FROM heritage").fetchone()[0]
                    id_rows = {row[0] for row in conn.execute(
                        "SELECT id FROM heritage").fetchall()}
                    if (total_rows != expected_total
                            or not set(BASELINE_HERITAGE_IDS).issubset(id_rows)):
                        raise RuntimeError("heritage_count_changed")
                    if formal_digest(conn, heritage_id) != effective_digest:
                        raise RuntimeError("post_update_digest_mismatch")
                    _insert_audit(
                        conn, admin.user_id, "heritage.backup.create", heritage_id,
                        reason, "success", {
                            "heritage_id": int(heritage_id),
                            "backup_name": backup["name"],
                            "backup_sha256": backup["sha256"],
                            "backup_size": backup["size"],
                        })
                    audit_id = _insert_audit(
                        conn, admin.user_id, "heritage.publish", heritage_id,
                        reason, "success", {
                            "heritage_id": int(heritage_id),
                            "publish_id": publish_id,
                            "from_digest": base_digest,
                            "to_digest": effective_digest,
                            "backup_name": backup["name"],
                            "stage": "db_committed",
                            "json_synced": False,
                        })
                    audit_row = conn.execute(
                        "SELECT id FROM admin_audit_log WHERE id = ?",
                        (audit_id,)).fetchone()
                    if audit_row is None:
                        raise RuntimeError("publish_audit_missing")
                    journal["audit_id"] = audit_id
            except Exception as exc:
                # 提交前失败：回滚、清理临时 JSON 与 prepared 记录，保留草稿。
                for cleanup_path in (temp_path, journal_path):
                    try:
                        if cleanup_path is not None and cleanup_path.exists():
                            cleanup_path.unlink()
                    except OSError:
                        pass
                if isinstance(exc, HeritageAdminError):
                    raise
                raise HeritageAdminError(
                    50001, "服务器内部错误", "transaction_failed")

            # 5. 提交后 JSON 同步（失败不恢复整库，保留记录并暂停）
            try:
                journal["phase"] = "db_committed"
                journal["attempts"] = int(journal.get("attempts") or 0) + 1
                _mark_journal(journal_path, journal)
                journal["phase"] = "json_syncing"
                _mark_journal(journal_path, journal)
                with database.get_connection(_db_path(db_path)) as conn:
                    db_row = _ensure_heritage_exists(conn, heritage_id)
                    if formal_digest(conn, heritage_id) != effective_digest:
                        raise RuntimeError("post_commit_digest_mismatch")
                current_payload = json.loads(_json_path().read_text(encoding="utf-8"))
                rebuilt_bytes, _ = _build_target_json_bytes(
                    current_payload, db_row, date_str)
                if hashlib.sha256(rebuilt_bytes).hexdigest() != target_json_sha:
                    raise RuntimeError("target_json_hash_mismatch")
                _sync_json_bytes(publish_id, rebuilt_bytes)
                consistency = _consistency_raw()
                if not consistency.get("consistent") or consistency.get("duplicate_ids"):
                    raise RuntimeError("post_sync_consistency_failed")
                with database.transaction(_db_path(db_path), immediate=True) as conn:
                    _revalidate_admin(conn, admin, token)
                    if not _sync_audit_exists(conn, heritage_id, publish_id):
                        _insert_audit(
                            conn, admin.user_id, "heritage.publish.sync", heritage_id,
                            reason, "success", {
                                "heritage_id": int(heritage_id),
                                "publish_id": publish_id,
                                "to_digest": effective_digest,
                                "json_synced": True,
                            })
                _delete_draft_if_matches(heritage_id, effective_digest)
                journal["phase"] = "done"
                journal["last_error_code"] = None
                _mark_journal(journal_path, journal)
                try:
                    if journal_path.exists():
                        journal_path.unlink()
                except OSError:
                    pass
                try:
                    if temp_path.exists():
                        temp_path.unlink()
                except OSError:
                    pass
            except Exception:
                # JSON 同步失败可重试：保留记录为 json_syncing（不是整库回滚）。
                try:
                    journal["phase"] = "json_syncing"
                    journal["last_error_code"] = "json_sync_failed"
                    journal["attempts"] = int(journal.get("attempts") or 0) + 1
                    _mark_journal(journal_path, journal)
                except Exception:
                    pass
                _write_failure_audit(
                    admin.user_id, "heritage.publish.sync", heritage_id, reason,
                    50001, "json_sync_failed", db_path)
                raise HeritagePublishPending(publish_id, heritage_id)
            return {
                "id": int(heritage_id),
                "publish_id": publish_id,
                "published_digest": effective_digest,
                "backup": {
                    "name": backup["name"],
                    "size": backup["size"],
                    "sha256": backup["sha256"],
                },
                "json_synced": True,
                "audit_id": audit_id,
            }
    except HeritagePublishPending:
        raise
    except HeritageAdminError as exc:
        _write_failure_audit(
            admin.user_id, "heritage.publish", heritage_id, reason,
            exc.code, exc.failure_code, db_path)
        exc.failure_audited = True
        raise
