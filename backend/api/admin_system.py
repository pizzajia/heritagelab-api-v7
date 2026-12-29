"""S12.7 文件与系统管理后台接口（仅管理员）。

GET  /api/admin/files/cleanup/preview   临时文件清理只读预览（签发一次性预览凭证）
POST /api/admin/files/cleanup           携带最新预览凭证与二次确认执行清理
GET  /api/admin/files/orphans           孤立文件只读预览（不返回绝对路径）
GET  /api/admin/system/backups          备份列表、大小、时间与只读校验结果
POST /api/admin/system/backups          手动创建并校验备份（不提供在线恢复）

写操作顺序：管理员认证 → v15 就绪 → CSRF/来源/上下文 → 参数校验
→ 服务层重新复核预览/会话 → 执行 → 事务内成功审计。
"""
import secrets

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, StrictBool, ValidationError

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
from backend.services import session_service, system_admin_service
from backend.services.session_service import SessionError
from backend.services.system_admin_service import SystemAdminError
from backend.utils.response import fail, ok

router = APIRouter(prefix="/api/admin", tags=["admin-system"])


class CleanupPayload(BaseModel):
    model_config = ConfigDict(extra="forbid")

    preview_token: str
    confirm: StrictBool


class BackupPayload(BaseModel):
    model_config = ConfigDict(extra="forbid")

    confirm: StrictBool


def require_system_admin(
        admin: AdminIdentity = Depends(get_current_admin)) -> AdminIdentity:
    """管理员认证之后严格检查 v15 就绪；未升级返回 503/50312。"""
    try:
        system_admin_service.ensure_v15_ready()
    except SystemAdminError as exc:
        raise AdminAuthError(exc.code, exc.message)
    return admin


def _bad_params(message: str = "请求参数不合法") -> SystemAdminError:
    return SystemAdminError(40001, message, "invalid_input")


def _parse_empty_query(request: Request) -> None:
    if set(request.query_params.keys()):
        raise _bad_params()


def _touch(admin: AdminIdentity) -> None:
    session_service.touch_admin_session(admin.session_id, admin.token_hash)


def _token(request: Request):
    return request.cookies.get(ADMIN_SESSION_COOKIE_NAME)


def _prepare_write(request: Request, admin: AdminIdentity) -> None:
    verify_admin_csrf(request, admin)
    verify_request_origin(request)
    verify_admin_context(request, admin)


def _error_response(exc: SystemAdminError) -> JSONResponse:
    if exc.code == 50001:
        return fail(50001, message=exc.message)
    return fail(exc.code, message=exc.message, data=exc.data)


@router.get("/files/cleanup/preview")
def admin_cleanup_preview(
        request: Request,
        admin: AdminIdentity = Depends(require_system_admin)) -> JSONResponse:
    try:
        _parse_empty_query(request)
        data = system_admin_service.get_cleanup_preview(admin.user_id)
    except SystemAdminError as exc:
        return _error_response(exc)
    _touch(admin)
    return ok(data)


@router.post("/files/cleanup")
async def admin_cleanup_execute(
        request: Request,
        admin: AdminIdentity = Depends(require_system_admin)) -> JSONResponse:
    _prepare_write(request, admin)
    request_id = "req_" + secrets.token_urlsafe(8)
    try:
        _parse_empty_query(request)
    except SystemAdminError as exc:
        system_admin_service.record_failure_audit(
            admin.user_id, system_admin_service.CLEANUP_ACTION,
            system_admin_service.CLEANUP_TARGET_TYPE,
            system_admin_service.CLEANUP_TARGET_ID, exc, request_id)
        return _error_response(exc)

    data, error_message = await read_json_object(request)
    if error_message is not None:
        exc = _bad_params(error_message)
        system_admin_service.record_failure_audit(
            admin.user_id, system_admin_service.CLEANUP_ACTION,
            system_admin_service.CLEANUP_TARGET_TYPE,
            system_admin_service.CLEANUP_TARGET_ID, exc, request_id)
        return _error_response(exc)
    try:
        payload = CleanupPayload.model_validate(data)
    except ValidationError:
        exc = _bad_params()
        system_admin_service.record_failure_audit(
            admin.user_id, system_admin_service.CLEANUP_ACTION,
            system_admin_service.CLEANUP_TARGET_TYPE,
            system_admin_service.CLEANUP_TARGET_ID, exc, request_id)
        return _error_response(exc)
    if payload.confirm is not True:
        exc = _bad_params("请确认执行清理")
        system_admin_service.record_failure_audit(
            admin.user_id, system_admin_service.CLEANUP_ACTION,
            system_admin_service.CLEANUP_TARGET_TYPE,
            system_admin_service.CLEANUP_TARGET_ID, exc, request_id)
        return _error_response(exc)

    try:
        result = system_admin_service.execute_cleanup(
            admin, _token(request), payload.preview_token, request_id)
    except SessionError as exc:
        raise session_error_to_admin_error(exc)
    except SystemAdminError as exc:
        return _error_response(exc)
    return ok(result, message="过期临时文件清理已完成")


@router.get("/files/orphans")
def admin_files_orphans(
        request: Request,
        admin: AdminIdentity = Depends(require_system_admin)) -> JSONResponse:
    try:
        _parse_empty_query(request)
        data = system_admin_service.get_orphans()
    except SystemAdminError as exc:
        return _error_response(exc)
    _touch(admin)
    return ok(data)


@router.get("/system/backups")
def admin_backup_list(
        request: Request,
        admin: AdminIdentity = Depends(require_system_admin)) -> JSONResponse:
    try:
        _parse_empty_query(request)
        data = system_admin_service.list_backups()
    except SystemAdminError as exc:
        return _error_response(exc)
    _touch(admin)
    return ok(data)


@router.post("/system/backups")
async def admin_backup_create(
        request: Request,
        admin: AdminIdentity = Depends(require_system_admin)) -> JSONResponse:
    _prepare_write(request, admin)
    request_id = "req_" + secrets.token_urlsafe(8)
    try:
        _parse_empty_query(request)
    except SystemAdminError as exc:
        system_admin_service.record_failure_audit(
            admin.user_id, system_admin_service.BACKUP_ACTION,
            system_admin_service.BACKUP_TARGET_TYPE,
            system_admin_service.BACKUP_TARGET_ID, exc, request_id)
        return _error_response(exc)

    data, error_message = await read_json_object(request)
    if error_message is not None:
        exc = _bad_params(error_message)
        system_admin_service.record_failure_audit(
            admin.user_id, system_admin_service.BACKUP_ACTION,
            system_admin_service.BACKUP_TARGET_TYPE,
            system_admin_service.BACKUP_TARGET_ID, exc, request_id)
        return _error_response(exc)
    try:
        payload = BackupPayload.model_validate(data)
    except ValidationError:
        exc = _bad_params()
        system_admin_service.record_failure_audit(
            admin.user_id, system_admin_service.BACKUP_ACTION,
            system_admin_service.BACKUP_TARGET_TYPE,
            system_admin_service.BACKUP_TARGET_ID, exc, request_id)
        return _error_response(exc)
    if payload.confirm is not True:
        exc = _bad_params("请确认创建备份")
        system_admin_service.record_failure_audit(
            admin.user_id, system_admin_service.BACKUP_ACTION,
            system_admin_service.BACKUP_TARGET_TYPE,
            system_admin_service.BACKUP_TARGET_ID, exc, request_id)
        return _error_response(exc)

    try:
        result = system_admin_service.create_backup(
            admin, _token(request), request_id)
    except SessionError as exc:
        raise session_error_to_admin_error(exc)
    except SystemAdminError as exc:
        return _error_response(exc)
    return ok(result, message="数据库备份已创建并通过校验")
