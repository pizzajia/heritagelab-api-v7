"""S12.4 第四阶段：管理员后台业务接口。

只读接口（GET，无需 CSRF，成功时按 5 分钟阈值更新 last_seen_at）：
- GET /api/admin/overview
- GET /api/admin/users
- GET /api/admin/users/{id}
- GET /api/admin/audit-logs
- GET /api/admin/audit-logs/{id}

写接口：
- PATCH /api/admin/users/{id}/status
  顺序：管理员认证预检 → CSRF + 来源 → X-Admin-Context → 参数校验
        → BEGIN IMMEDIATE 事务内复核 → 状态更新/撤销会话/成功审计 → 提交。

所有接口响应由 AdminNoCacheMiddleware 统一禁缓存并加 nosniff；
审计日志只提供 GET，不注册任何修改/删除接口。
"""
import secrets
from datetime import date
from typing import Literal

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, StrictBool, ValidationError

from backend.api.admin_auth import read_json_object
from backend.middlewares.admin_auth import (
    ADMIN_SESSION_COOKIE_NAME,
    AdminIdentity,
    get_current_admin,
    session_error_to_admin_error,
    verify_admin_context,
    verify_admin_csrf,
    verify_request_origin,
)
from backend.services import admin_service, session_service
from backend.services.session_service import SessionError
from backend.utils.response import fail, ok

router = APIRouter(prefix="/api/admin", tags=["admin"])

PAGE_SIZE_DEFAULT = 20
PAGE_SIZE_MAX = 50
SEARCH_MAX_LENGTH = 80


class UserStatusPayload(BaseModel):
    model_config = ConfigDict(extra="forbid")

    status: Literal["disabled", "active"]
    reason: str
    confirm: StrictBool


def _bad_params(message="请求参数不合法"):
    return admin_service.AdminServiceError(40001, message)


def _parse_query(request: Request, allowed: set) -> dict:
    """读取查询参数：拒绝未知参数与重复参数，空值按未设置处理。"""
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


def _parse_path_id(raw: str, not_found_message: str) -> int:
    """路径 ID 仅接受 1–12 位 ASCII 数字正整数；非法/越界统一 40401。"""
    if (not isinstance(raw, str) or not raw.isascii() or not raw.isdigit()
            or len(raw) > 12):
        raise admin_service.AdminServiceError(40401, not_found_message)
    value = int(raw)
    if value <= 0:
        raise admin_service.AdminServiceError(40401, not_found_message)
    return value


def _parse_date(value: str) -> str:
    if len(value) != 10 or value[4] != "-" or value[7] != "-":
        raise _bad_params()
    if not (value[:4] + value[5:7] + value[8:]).isdigit():
        raise _bad_params()
    try:
        parsed = date.fromisoformat(value)
    except ValueError:
        raise _bad_params()
    if parsed.isoformat() != value:
        raise _bad_params()
    return value


def _touch(admin: AdminIdentity) -> None:
    session_service.touch_admin_session(admin.session_id, admin.token_hash)


@router.get("/overview")
def admin_overview(request: Request,
                   admin: AdminIdentity = Depends(get_current_admin)) -> JSONResponse:
    try:
        _parse_query(request, set())
        data = admin_service.get_overview()
    except admin_service.AdminServiceError as exc:
        return fail(exc.code, message=exc.message)
    _touch(admin)
    return ok(data)


@router.get("/users")
def admin_users(request: Request,
                admin: AdminIdentity = Depends(get_current_admin)) -> JSONResponse:
    try:
        params = _parse_query(request, {"q", "status", "role", "page", "page_size"})
        q = params["q"].strip()
        if len(q) > SEARCH_MAX_LENGTH:
            raise _bad_params()
        status = params["status"]
        if status not in ("", "active", "disabled"):
            raise _bad_params()
        role = params["role"]
        if role not in ("", "user", "admin"):
            raise _bad_params()
        page = _parse_page(params["page"])
        page_size = _parse_page_size(params["page_size"])
        data = admin_service.list_users(
            q=q, status=status, role=role, page=page, page_size=page_size)
    except admin_service.AdminServiceError as exc:
        return fail(exc.code, message=exc.message)
    _touch(admin)
    return ok(data)


@router.get("/users/{user_id}")
def admin_user_detail(user_id: str, request: Request,
                      admin: AdminIdentity = Depends(get_current_admin)) -> JSONResponse:
    try:
        target_id = _parse_path_id(user_id, "用户不存在")
        data = admin_service.get_user_detail(target_id, admin.user_id)
    except admin_service.AdminServiceError as exc:
        return fail(exc.code, message=exc.message)
    _touch(admin)
    return ok(data)


@router.patch("/users/{user_id}/status")
async def admin_user_status(user_id: str, request: Request,
                            admin: AdminIdentity = Depends(get_current_admin)) -> JSONResponse:
    # 写操作顺序：CSRF + 来源 → 操作上下文 → 参数校验 → 事务
    verify_admin_csrf(request, admin)
    verify_request_origin(request)
    verify_admin_context(request, admin)

    try:
        target_id = _parse_path_id(user_id, "用户不存在")
    except admin_service.AdminServiceError as exc:
        return fail(exc.code, message=exc.message)

    data, error_message = await read_json_object(request)
    if error_message is not None:
        return fail(40001, message=error_message)
    try:
        payload = UserStatusPayload.model_validate(data)
    except ValidationError:
        return fail(40001, message="请求参数不合法")
    if payload.confirm is not True:
        return fail(40001, message="请确认该操作")

    reason = payload.reason.strip()
    if len(reason) < 2:
        return fail(40001, message="操作原因长度应为2至200个字符")
    if len(reason) > 200:
        return fail(40002, message="操作原因不能超过200个字符")

    request_id = "req_" + secrets.token_urlsafe(8)
    token = request.cookies.get(ADMIN_SESSION_COOKIE_NAME)
    try:
        result = admin_service.update_user_status(
            admin, token, target_id, payload.status, reason, request_id)
    except SessionError as exc:
        raise session_error_to_admin_error(exc)
    except admin_service.AdminServiceError as exc:
        return fail(exc.code, message=exc.message)
    return ok(result, message="用户状态已更新")


@router.get("/audit-logs")
def admin_audit_logs(request: Request,
                     admin: AdminIdentity = Depends(get_current_admin)) -> JSONResponse:
    try:
        params = _parse_query(request, {
            "action_type", "result", "admin_user_id", "target_type",
            "target_id", "start_date", "end_date", "page", "page_size"})
        action_type = params["action_type"].strip()
        if action_type:
            if (len(action_type) > 40
                    or not all(ch.isalnum() or ch in "_.-" for ch in action_type)):
                raise _bad_params()
        result_filter = params["result"]
        if result_filter not in ("", "success", "failed"):
            raise _bad_params()
        admin_user_id = None
        if params["admin_user_id"]:
            raw_admin_id = params["admin_user_id"]
            if (not raw_admin_id.isascii() or not raw_admin_id.isdigit()
                    or len(raw_admin_id) > 12 or int(raw_admin_id) <= 0):
                raise _bad_params()
            admin_user_id = int(raw_admin_id)
        target_type = params["target_type"].strip()
        if len(target_type) > 30:
            raise _bad_params()
        target_id = params["target_id"].strip()
        if len(target_id) > 64:
            raise _bad_params()
        start_date = _parse_date(params["start_date"]) if params["start_date"] else ""
        end_date = _parse_date(params["end_date"]) if params["end_date"] else ""
        if start_date and end_date and start_date > end_date:
            raise _bad_params()
        page = _parse_page(params["page"])
        page_size = _parse_page_size(params["page_size"])
        data = admin_service.list_audit_logs(
            action_type=action_type, result=result_filter,
            admin_user_id=admin_user_id, target_type=target_type,
            target_id=target_id, start_date=start_date, end_date=end_date,
            page=page, page_size=page_size)
    except admin_service.AdminServiceError as exc:
        return fail(exc.code, message=exc.message)
    _touch(admin)
    return ok(data)


@router.get("/audit-logs/{audit_id}")
def admin_audit_log_detail(audit_id: str, request: Request,
                           admin: AdminIdentity = Depends(get_current_admin)) -> JSONResponse:
    try:
        record_id = _parse_path_id(audit_id, "审计记录不存在")
        data = admin_service.get_audit_log(record_id)
    except admin_service.AdminServiceError as exc:
        return fail(exc.code, message=exc.message)
    _touch(admin)
    return ok(data)
