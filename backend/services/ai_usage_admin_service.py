"""S12.6 后台 AI 使用只读统计服务。

只做聚合与脱敏元数据读取：
- 按日期、功能（chat/image）、状态（pending/success/failed/unknown/timeout/rejected）统计；
- 提供异常筛选（unknown/timeout/failed/pending）；
- 展示两项每日额度与北京时间 00:00 重置配置（只读）；
- 不返回问答正文、回答内容、私人提示词、AI 原图、会话 ID、图片 ID、令牌、密钥或完整异常；
- 不提供任何调额、重试、改状态或删除接口。
"""
import sqlite3
from datetime import datetime, timedelta

from backend import config
from backend.db import artwork_schema, database
from backend.utils import time_utils

FEATURE_TYPES = ("chat", "image")
USAGE_STATUSES = ("pending", "success", "failed", "unknown", "timeout", "rejected")
ANOMALY_STATUSES = ("unknown", "timeout", "failed", "pending")
COUNTED_STATUSES = ("success", "pending", "unknown")
NOT_COUNTED_STATUSES = ("failed", "timeout", "rejected")

DEFAULT_PAGE_SIZE = 20
MAX_PAGE_SIZE = 50
DEFAULT_SUMMARY_DAYS = 7
MAX_DATE_RANGE_DAYS = 366
MAX_ERROR_CODE_LENGTH = 80


class AiUsageAdminError(Exception):
    """AI 使用统计业务错误。"""

    def __init__(self, code: int, message: str, failure_code: str = "invalid_input"):
        super().__init__(message)
        self.code = code
        self.message = message
        self.failure_code = failure_code


def ensure_v15_ready(db_path=None) -> dict:
    """后台 AI 统计随 S12.6 启用；数据库未达到 v15 时返回 50312。"""
    info = artwork_schema.inspect_database(db_path)
    if (not info.get("db_exists") or not info.get("runtime_ready")
            or info.get("status") not in (
                artwork_schema.STATUS_V15_READY_RECORDED,
                artwork_schema.STATUS_V15_READY_UNRECORDED,
                artwork_schema.STATUS_V15_READY_V16)):
        raise AiUsageAdminError(
            50312, "AI 使用统计功能尚未启用，请先完成数据库升级", "schema_not_ready")
    return info


def _parse_date(value: str, label: str):
    if not isinstance(value, str) or len(value) != 10:
        raise AiUsageAdminError(40001, "%s格式不正确" % label)
    if value[4] != "-" or value[7] != "-":
        raise AiUsageAdminError(40001, "%s格式不正确" % label)
    digits = value[:4] + value[5:7] + value[8:10]
    if not digits.isascii() or not digits.isdigit():
        raise AiUsageAdminError(40001, "%s格式不正确" % label)
    try:
        return datetime.strptime(value, "%Y-%m-%d").date()
    except ValueError:
        raise AiUsageAdminError(40001, "%s格式不正确" % label)


def _resolve_summary_range(start_date: str, end_date: str):
    start_text = (start_date or "").strip() if isinstance(start_date, str) else ""
    end_text = (end_date or "").strip() if isinstance(end_date, str) else ""
    today = time_utils.today_cn()
    if not start_text and not end_text:
        end = today
        start = end - timedelta(days=DEFAULT_SUMMARY_DAYS - 1)
    else:
        end = _parse_date(end_text, "结束日期") if end_text else today
        if start_text:
            start = _parse_date(start_text, "开始日期")
        else:
            start = end - timedelta(days=DEFAULT_SUMMARY_DAYS - 1)
    if start > end:
        raise AiUsageAdminError(40001, "开始日期不能晚于结束日期")
    if (end - start).days + 1 > MAX_DATE_RANGE_DAYS:
        raise AiUsageAdminError(40001, "日期范围不能超过 366 天")
    return start.strftime("%Y-%m-%d"), end.strftime("%Y-%m-%d")


def _resolve_records_range(start_date: str, end_date: str):
    start_text = (start_date or "").strip() if isinstance(start_date, str) else ""
    end_text = (end_date or "").strip() if isinstance(end_date, str) else ""
    start = _parse_date(start_text, "开始日期") if start_text else None
    end = _parse_date(end_text, "结束日期") if end_text else None
    if start is not None and end is not None:
        if start > end:
            raise AiUsageAdminError(40001, "开始日期不能晚于结束日期")
        if (end - start).days + 1 > MAX_DATE_RANGE_DAYS:
            raise AiUsageAdminError(40001, "日期范围不能超过 366 天")
    return (start.strftime("%Y-%m-%d") if start else ""), (
        end.strftime("%Y-%m-%d") if end else "")


def _empty_status_map():
    return {status: 0 for status in USAGE_STATUSES}


def get_summary(start_date: str = "", end_date: str = "", db_path=None) -> dict:
    """按日期、功能、状态汇总 AI 使用记录；只读取聚合计数。"""
    start, end = _resolve_summary_range(start_date, end_date)
    with database.get_connection(db_path) as conn:
        rows = conn.execute(
            "SELECT quota_date, feature_type, status, COUNT(*) AS c "
            "FROM ai_usage_log "
            "WHERE quota_date >= ? AND quota_date <= ? "
            "GROUP BY quota_date, feature_type, status "
            "ORDER BY quota_date ASC, feature_type ASC, status ASC",
            (start, end)).fetchall()

    totals_by_status = _empty_status_map()
    totals_by_feature = {feature: 0 for feature in FEATURE_TYPES}
    feature_status = {
        feature: {"total": 0, "by_status": _empty_status_map()}
        for feature in FEATURE_TYPES
    }
    by_date = {}
    total = 0
    unknown_image = 0
    for row in rows:
        quota_date = row["quota_date"]
        feature = row["feature_type"]
        status = row["status"]
        count = int(row["c"] or 0)
        total += count
        if quota_date not in by_date:
            by_date[quota_date] = {
                "date": quota_date,
                "total": 0,
                "chat": 0,
                "image": 0,
                "by_status": _empty_status_map(),
            }
        day = by_date[quota_date]
        day["total"] += count
        day["by_status"][status] = day["by_status"].get(status, 0) + count
        if feature in FEATURE_TYPES:
            day[feature] += count
            totals_by_feature[feature] += count
            feature_status[feature]["total"] += count
            feature_status[feature]["by_status"][status] = (
                feature_status[feature]["by_status"].get(status, 0) + count)
        totals_by_status[status] = totals_by_status.get(status, 0) + count
        if feature == "image" and status == "unknown":
            unknown_image += count

    counted = sum(totals_by_status.get(item, 0) for item in COUNTED_STATUSES)
    not_counted = sum(totals_by_status.get(item, 0) for item in NOT_COUNTED_STATUSES)
    anomaly_counts = {
        status: totals_by_status.get(status, 0) for status in ANOMALY_STATUSES
    }
    anomaly_counts["total"] = sum(anomaly_counts.values())
    anomaly_counts["unknown_image"] = unknown_image

    return {
        "timezone": time_utils.TIMEZONE_NAME,
        "reset_time": "00:00",
        "generated_at": time_utils.format_datetime(),
        "date_range": {"start_date": start, "end_date": end},
        "totals": {
            "total": total,
            "by_feature": totals_by_feature,
            "by_status": totals_by_status,
            "counted": counted,
            "not_counted": not_counted,
        },
        "by_feature": feature_status,
        "by_date": [by_date[key] for key in sorted(by_date.keys())],
        "anomalies": anomaly_counts,
    }


def _sanitize_error_code(value):
    """错误码摘要只保留可打印字符并截断，避免透传完整服务端异常或控制字符。"""
    if not isinstance(value, str):
        return None
    cleaned = "".join(
        ch for ch in value.strip() if ch.isprintable() and ord(ch) >= 32)
    cleaned = cleaned[:MAX_ERROR_CODE_LENGTH]
    return cleaned or None


def _record_item(row) -> dict:
    status = row["status"]
    return {
        "id": row["id"],
        "feature_type": row["feature_type"],
        "quota_date": row["quota_date"],
        "status": status,
        "provider": row["provider"],
        "model": row["model"],
        "error_code": _sanitize_error_code(row["error_code"]),
        "tokens_in": row["tokens_in"],
        "tokens_out": row["tokens_out"],
        "images": row["images"],
        "estimated_cost": row["estimated_cost"],
        "created_at": row["created_at"],
        "finished_at": row["finished_at"],
        "is_anomaly": status in ANOMALY_STATUSES,
    }


def list_records(feature_type: str = "", status: str = "",
                 start_date: str = "", end_date: str = "",
                 anomaly_only: bool = False, page: int = 1,
                 page_size: int = DEFAULT_PAGE_SIZE, db_path=None) -> dict:
    """脱敏请求元数据列表：不返回正文、回答、原图、会话/图片/请求 ID 或用户信息。"""
    feature = (feature_type or "").strip() if isinstance(feature_type, str) else ""
    status_text = (status or "").strip() if isinstance(status, str) else ""
    if feature and feature not in FEATURE_TYPES:
        raise AiUsageAdminError(40001, "功能类型筛选参数不正确")
    if status_text and status_text not in USAGE_STATUSES:
        raise AiUsageAdminError(40001, "状态筛选参数不正确")
    start, end = _resolve_records_range(start_date, end_date)
    if not isinstance(page, int) or isinstance(page, bool) or page < 1:
        raise AiUsageAdminError(40001, "页码参数不正确")
    if (not isinstance(page_size, int) or isinstance(page_size, bool)
            or page_size < 1 or page_size > MAX_PAGE_SIZE):
        raise AiUsageAdminError(40001, "每页数量参数不正确")

    where = []
    params = []
    if feature:
        where.append("feature_type = ?")
        params.append(feature)
    if status_text:
        where.append("status = ?")
        params.append(status_text)
    if anomaly_only:
        placeholders = ", ".join("?" for _ in ANOMALY_STATUSES)
        where.append("status IN (%s)" % placeholders)
        params.extend(ANOMALY_STATUSES)
    if start:
        where.append("quota_date >= ?")
        params.append(start)
    if end:
        where.append("quota_date <= ?")
        params.append(end)
    where_sql = (" WHERE " + " AND ".join(where)) if where else ""

    with database.get_connection(db_path) as conn:
        total = conn.execute(
            "SELECT COUNT(*) AS c FROM ai_usage_log" + where_sql,
            params).fetchone()["c"]
        offset = (page - 1) * page_size
        rows = []
        if offset <= database.SQLITE_MAX_INTEGER:
            rows = conn.execute(
                "SELECT id, feature_type, quota_date, status, provider, model, "
                "       error_code, tokens_in, tokens_out, images, estimated_cost, "
                "       created_at, finished_at "
                "FROM ai_usage_log" + where_sql +
                " ORDER BY created_at DESC, id DESC LIMIT ? OFFSET ?",
                params + [page_size, offset]).fetchall()
    items = [_record_item(row) for row in rows]
    total_pages = (total + page_size - 1) // page_size if total > 0 else 0
    return {
        "items": items,
        "total": total,
        "page": page,
        "page_size": page_size,
        "total_pages": total_pages,
    }


def get_config() -> dict:
    """只读展示两项每日额度与重置时区；不读取或返回任何密钥。"""
    chat_limit = int(config.AI_QUOTA_CHAT_PER_DAY)
    image_limit = int(config.AI_QUOTA_IMAGE_PER_DAY)
    return {
        "timezone": time_utils.TIMEZONE_NAME,
        "reset_time": "00:00",
        "daily_limits": {"chat": chat_limit, "image": image_limit},
        "features": [
            {"feature_type": "chat", "label": "AI 问答", "daily_limit": chat_limit},
            {"feature_type": "image", "label": "AI 图片生成", "daily_limit": image_limit},
        ],
        "counted_statuses": list(COUNTED_STATUSES),
        "not_counted_statuses": list(NOT_COUNTED_STATUSES),
        "read_only": True,
        "generated_at": time_utils.format_datetime(),
    }
