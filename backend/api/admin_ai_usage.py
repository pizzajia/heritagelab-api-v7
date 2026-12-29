"""S12.6 后台 AI 使用只读统计接口（仅管理员，前缀 /api/admin/ai-usage）。

GET /api/admin/ai-usage/summary   按日期、功能、状态汇总与异常计数
GET /api/admin/ai-usage/records   脱敏请求元数据筛选与分页
GET /api/admin/ai-usage/config    两项每日额度与北京时间重置配置（只读）

本模块不提供调额、unknown 重试、修改状态或删除接口。
"""
from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse

from backend.middlewares.admin_auth import (
    AdminAuthError,
    AdminIdentity,
    get_current_admin,
)
from backend.services import ai_usage_admin_service, session_service
from backend.services.ai_usage_admin_service import AiUsageAdminError
from backend.utils.response import fail, ok

router = APIRouter(prefix="/api/admin/ai-usage", tags=["admin-ai-usage"])

PAGE_SIZE_DEFAULT = 20
PAGE_SIZE_MAX = 50


def require_ai_usage_admin(
        admin: AdminIdentity = Depends(get_current_admin)) -> AdminIdentity:
    """管理员认证之后严格检查 v15 就绪；未升级返回 503/50312。"""
    try:
        ai_usage_admin_service.ensure_v15_ready()
    except AiUsageAdminError as exc:
        raise AdminAuthError(exc.code, exc.message)
    return admin


def _bad_params(message: str = "请求参数不合法") -> AiUsageAdminError:
    return AiUsageAdminError(40001, message)


def _parse_query(request: Request, allowed: set) -> dict:
    keys = set(request.query_params.keys())
    if not keys.issubset(allowed):
        raise _bad_params()
    result = {}
    for key in allowed:
        values = request.query_params.getlist(key)
        if len(values) > 1:
            raise _bad_params()
        result[key] = values[0] if values else ""
    return result


def _parse_page(value: str, default: int = 1) -> int:
    if value == "":
        return default
    if not value.isascii() or not value.isdigit() or len(value) > 18:
        raise _bad_params()
    page = int(value)
    if page < 1:
        raise _bad_params()
    return page


def _parse_page_size(value: str) -> int:
    if value == "":
        return PAGE_SIZE_DEFAULT
    if not value.isascii() or not value.isdigit() or len(value) > 3:
        raise _bad_params()
    size = int(value)
    if size < 1 or size > PAGE_SIZE_MAX:
        raise _bad_params()
    return size


def _parse_flag(value: str) -> bool:
    if value == "":
        return False
    if value in ("0", "false"):
        return False
    if value in ("1", "true"):
        return True
    raise _bad_params()


def _touch(admin: AdminIdentity) -> None:
    session_service.touch_admin_session(admin.session_id, admin.token_hash)


def _error_response(exc: AiUsageAdminError) -> JSONResponse:
    if exc.code == 50001:
        return fail(50001)
    return fail(exc.code, message=exc.message)


@router.get("/summary")
def admin_ai_usage_summary(
        request: Request,
        admin: AdminIdentity = Depends(require_ai_usage_admin)) -> JSONResponse:
    try:
        params = _parse_query(request, {"start_date", "end_date"})
        data = ai_usage_admin_service.get_summary(
            start_date=params["start_date"], end_date=params["end_date"])
    except AiUsageAdminError as exc:
        return _error_response(exc)
    _touch(admin)
    return ok(data)


@router.get("/records")
def admin_ai_usage_records(
        request: Request,
        admin: AdminIdentity = Depends(require_ai_usage_admin)) -> JSONResponse:
    try:
        params = _parse_query(request, {
            "feature_type", "status", "start_date", "end_date",
            "anomaly_only", "page", "page_size",
        })
        data = ai_usage_admin_service.list_records(
            feature_type=params["feature_type"],
            status=params["status"],
            start_date=params["start_date"],
            end_date=params["end_date"],
            anomaly_only=_parse_flag(params["anomaly_only"]),
            page=_parse_page(params["page"]),
            page_size=_parse_page_size(params["page_size"]),
        )
    except AiUsageAdminError as exc:
        return _error_response(exc)
    _touch(admin)
    return ok(data)


@router.get("/config")
def admin_ai_usage_config(
        request: Request,
        admin: AdminIdentity = Depends(require_ai_usage_admin)) -> JSONResponse:
    try:
        _parse_query(request, set())
        data = ai_usage_admin_service.get_config()
    except AiUsageAdminError as exc:
        return _error_response(exc)
    _touch(admin)
    return ok(data)
