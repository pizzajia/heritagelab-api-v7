"""S12.6 作品审核后台接口（仅管理员，前缀 /api/admin/artworks）。

GET   /api/admin/artworks                 作品搜索、分页、状态与来源筛选
GET   /api/admin/artworks/{id}            作品详情、审核历史与可执行操作
GET   /api/admin/artworks/{id}/image      受控读取作品展示副本（uploads/works）
PATCH /api/admin/artworks/{id}/status     单件驳回、下架或恢复（必须填写原因）

写操作顺序：管理员认证 → v15 就绪 → CSRF/来源/上下文 → 参数校验
→ 服务层 BEGIN IMMEDIATE 事务内复核 → 状态/审核日志/成功审计同事务提交。
"""
import secrets
from typing import Literal

from fastapi import APIRouter, Depends, Request
from fastapi.responses import FileResponse, JSONResponse
from pydantic import BaseModel, ConfigDict, ValidationError

from backend.api.admin_auth import read_json_object
from backend.middlewares.admin_auth import (
    ADMIN_SESSION_COOKIE_NAME,
    AdminAuthError,
    AdminIdentity,
    get_current_admin,
    session_error_to_admin_error,
    verify_admin_context,
    verify_admin_csrf,
    verify_request_origin,
)
from backend.services import artwork_review_service, session_service
from backend.services.artwork_review_service import ArtworkReviewError
from backend.services.session_service import SessionError
from backend.utils.response import fail, ok

router = APIRouter(prefix="/api/admin/artworks", tags=["admin-artworks"])

SEARCH_MAX_LENGTH = 80
PAGE_SIZE_DEFAULT = 20
PAGE_SIZE_MAX = 50


class ArtworkStatusPayload(BaseModel):
    """单件作品状态操作请求体；extra=forbid 拒绝伪造管理员、作品归属等字段。"""

    model_config = ConfigDict(extra="forbid")

    target_status: Literal["published", "rejected", "hidden"]
    reason: str


def require_review_admin(
        admin: AdminIdentity = Depends(get_current_admin)) -> AdminIdentity:
    """管理员认证之后严格检查 v15 就绪；未升级返回 503/50312。"""
    try:
        artwork_review_service.ensure_v15_ready()
    except ArtworkReviewError as exc:
        raise AdminAuthError(exc.code, exc.message)
    return admin


def _bad_params(message: str = "请求参数不合法") -> ArtworkReviewError:
    return ArtworkReviewError(40001, message, "invalid_input")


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


def _parse_path_id(raw: str, not_found_message: str) -> int:
    if (not isinstance(raw, str) or not raw.isascii() or not raw.isdigit()
            or len(raw) > 12):
        raise ArtworkReviewError(40401, not_found_message, "not_found")
    value = int(raw)
    if value <= 0:
        raise ArtworkReviewError(40401, not_found_message, "not_found")
    return value


def _touch(admin: AdminIdentity) -> None:
    session_service.touch_admin_session(admin.session_id, admin.token_hash)


def _token(request: Request):
    return request.cookies.get(ADMIN_SESSION_COOKIE_NAME)


def _error_response(exc: ArtworkReviewError, admin=None, action_type=None,
                    artwork_id=None, data=None, request_id=None) -> JSONResponse:
    if (admin is not None and action_type is not None
            and not getattr(exc, "failure_audited", False)):
        artwork_review_service.record_failure_audit(
            admin.user_id, action_type, artwork_id or 0, data, exc,
            request_id or "", None)
    if exc.code == 50001:
        return fail(50001)
    return fail(exc.code, message=exc.message, data=exc.data)


def _prepare_write(request: Request, admin: AdminIdentity) -> None:
    verify_admin_csrf(request, admin)
    verify_request_origin(request)
    verify_admin_context(request, admin)


@router.get("")
def admin_artwork_list(
        request: Request,
        admin: AdminIdentity = Depends(require_review_admin)) -> JSONResponse:
    try:
        params = _parse_query(request, {"q", "status", "source", "page", "page_size"})
        q = params["q"].strip()
        if len(q) > SEARCH_MAX_LENGTH:
            raise _bad_params()
        status = params["status"].strip()
        source = params["source"].strip()
        page = _parse_page(params["page"])
        page_size = _parse_page_size(params["page_size"])
        data = artwork_review_service.list_artworks_admin(
            q=q, status=status, source=source, page=page, page_size=page_size)
    except ArtworkReviewError as exc:
        return _error_response(exc)
    _touch(admin)
    return ok(data)


@router.get("/{artwork_id}")
def admin_artwork_detail(
        artwork_id: str,
        request: Request,
        admin: AdminIdentity = Depends(require_review_admin)) -> JSONResponse:
    try:
        _parse_query(request, set())
        target_id = _parse_path_id(artwork_id, "作品不存在或已删除")
        data = artwork_review_service.get_artwork_detail_admin(target_id)
    except ArtworkReviewError as exc:
        return _error_response(exc)
    _touch(admin)
    return ok(data)


@router.get("/{artwork_id}/image")
def admin_artwork_image(
        artwork_id: str,
        request: Request,
        admin: AdminIdentity = Depends(require_review_admin)):
    try:
        _parse_query(request, set())
        target_id = _parse_path_id(artwork_id, "作品图片不存在")
        info = artwork_review_service.get_artwork_image_admin(target_id)
    except ArtworkReviewError as exc:
        return _error_response(exc)
    _touch(admin)
    safe_name = info["display_filename"]
    headers = {
        "Cache-Control": "private, no-store, max-age=0",
        "Pragma": "no-cache",
        "X-Content-Type-Options": "nosniff",
        "Content-Disposition": 'inline; filename="%s"; filename*=UTF-8\'\'%s' % (
            safe_name, safe_name),
    }
    return FileResponse(str(info["path"]), media_type=info["mime_type"], headers=headers)


@router.patch("/{artwork_id}/status")
async def admin_artwork_status(
        artwork_id: str,
        request: Request,
        admin: AdminIdentity = Depends(require_review_admin)) -> JSONResponse:
    _prepare_write(request, admin)
    try:
        target_id = _parse_path_id(artwork_id, "作品不存在或已删除")
    except ArtworkReviewError as exc:
        return _error_response(exc)

    data, error_message = await read_json_object(request)
    if error_message is not None:
        return fail(40001, message=error_message)
    try:
        payload = ArtworkStatusPayload.model_validate(data)
    except ValidationError:
        return fail(40001, message="请求参数不合法")

    action_type = artwork_review_service.TARGET_AUDIT_ACTIONS.get(
        payload.target_status)
    request_id = "req_" + secrets.token_urlsafe(8)
    try:
        result = artwork_review_service.update_artwork_status(
            admin, _token(request), target_id, payload.target_status,
            payload.reason, request_id)
    except SessionError as exc:
        raise session_error_to_admin_error(exc)
    except ArtworkReviewError as exc:
        return _error_response(
            exc, admin, action_type, target_id, data, request_id)
    return ok(result, message="作品状态已更新")
