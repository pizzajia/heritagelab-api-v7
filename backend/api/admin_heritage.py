"""S12.5 非遗资料后台管理接口（仅管理员，前缀 /api/admin/heritage）。

写操作统一顺序：管理员认证 → CSRF/来源/上下文 → 参数校验 → 服务层事务/文件锁。
只读接口成功时按 5 分钟阈值更新 last_seen_at；所有响应由后台禁缓存中间件处理。
"""
from fastapi import APIRouter, Depends, Request
from fastapi.responses import FileResponse, JSONResponse

from backend.api.admin_auth import read_json_object
from backend.db import heritage_schema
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
from backend.services import heritage_admin_service, session_service
from backend.services.heritage_admin_service import (
    HeritageAdminError,
    HeritagePublishPending,
)
from backend.services.session_service import SessionError
from backend.utils.response import fail, ok

router = APIRouter(prefix="/api/admin/heritage", tags=["admin-heritage"])

SEARCH_MAX_LENGTH = 80
PAGE_SIZE_DEFAULT = 20
PAGE_SIZE_MAX = 50


def require_heritage_admin(
        admin: AdminIdentity = Depends(get_current_admin)) -> AdminIdentity:
    """在管理员认证之后严格检查 v14 就绪；未升级返回 503/50312。"""
    try:
        heritage_admin_service.ensure_v14_ready()
    except HeritageAdminError as exc:
        raise AdminAuthError(exc.code, exc.message)
    return admin


def _bad_params(message: str = "请求参数不合法") -> HeritageAdminError:
    return HeritageAdminError(40001, message, "invalid_input")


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
        raise HeritageAdminError(40401, not_found_message, "not_found")
    value = int(raw)
    if value <= 0:
        raise HeritageAdminError(40401, not_found_message, "not_found")
    return value


def _touch(admin: AdminIdentity) -> None:
    session_service.touch_admin_session(admin.session_id, admin.token_hash)


def _token(request: Request):
    return request.cookies.get(ADMIN_SESSION_COOKIE_NAME)


def _error_response(exc: HeritageAdminError, admin=None, action_type=None,
                    heritage_id=None, data=None) -> JSONResponse:
    if admin is not None and action_type is not None:
        heritage_admin_service.record_failure_audit(
            admin.user_id, action_type, heritage_id or 0, data, exc)
    if exc.code == 50001:
        return fail(50001)
    return fail(exc.code, message=exc.message, data=exc.data)


def _prepare_write(request: Request, admin: AdminIdentity) -> None:
    verify_admin_csrf(request, admin)
    verify_request_origin(request)
    verify_admin_context(request, admin)


@router.get("")
def admin_heritage_list(
        request: Request,
        admin: AdminIdentity = Depends(require_heritage_admin)) -> JSONResponse:
    try:
        params = _parse_query(request, {"q", "category", "level", "page", "page_size"})
        q = params["q"].strip()
        if len(q) > SEARCH_MAX_LENGTH:
            raise _bad_params()
        category = params["category"].strip()
        level = params["level"].strip()
        if len(category) > heritage_schema.CATEGORY_MAX_LENGTH or len(level) > 80:
            raise _bad_params()
        page = _parse_page(params["page"])
        page_size = _parse_page_size(params["page_size"])
        data = heritage_admin_service.list_heritage_admin(
            q=q, category=category, level=level, page=page, page_size=page_size)
    except HeritageAdminError as exc:
        return _error_response(exc)
    _touch(admin)
    return ok(data)


@router.get("/consistency")
def admin_heritage_consistency(
        request: Request,
        admin: AdminIdentity = Depends(require_heritage_admin)) -> JSONResponse:
    try:
        _parse_query(request, set())
        data = heritage_admin_service.check_consistency_admin()
    except HeritageAdminError as exc:
        return _error_response(exc)
    _touch(admin)
    return ok(data)


@router.post("/publish/recover")
async def admin_heritage_publish_recover(
        request: Request,
        admin: AdminIdentity = Depends(require_heritage_admin)) -> JSONResponse:
    _prepare_write(request, admin)
    data, error_message = await read_json_object(request)
    if error_message is not None:
        return fail(40001, message=error_message)
    try:
        result = heritage_admin_service.recover_publish(
            admin, _token(request), data)
    except SessionError as exc:
        raise session_error_to_admin_error(exc)
    except HeritageAdminError as exc:
        return _error_response(exc, admin, "heritage.publish.sync", 0, data)
    return ok(result, message="发布恢复检查已完成")


@router.get("/{heritage_id}")
def admin_heritage_detail(
        heritage_id: str,
        request: Request,
        admin: AdminIdentity = Depends(require_heritage_admin)) -> JSONResponse:
    try:
        _parse_query(request, set())
        target_id = _parse_path_id(heritage_id, "非遗项目不存在")
        data = heritage_admin_service.get_heritage_detail(target_id)
    except HeritageAdminError as exc:
        return _error_response(exc)
    _touch(admin)
    return ok(data)


@router.get("/{heritage_id}/image-preview")
def admin_heritage_image_preview(
        heritage_id: str,
        request: Request,
        admin: AdminIdentity = Depends(require_heritage_admin)) -> JSONResponse:
    try:
        params = _parse_query(request, {"file_id"})
        target_id = _parse_path_id(heritage_id, "非遗项目不存在")
        raw_file_id = params["file_id"]
        if (not raw_file_id.isascii() or not raw_file_id.isdigit()
                or len(raw_file_id) > 12 or int(raw_file_id) <= 0):
            raise _bad_params()
        info = heritage_admin_service.get_image_preview(
            target_id, int(raw_file_id))
    except HeritageAdminError as exc:
        return _error_response(exc)
    _touch(admin)
    headers = {
        "Cache-Control": "private, no-store, max-age=0",
        "Pragma": "no-cache",
        "X-Content-Type-Options": "nosniff",
    }
    return FileResponse(str(info["path"]), media_type=info["mime_type"], headers=headers)


@router.patch("/{heritage_id}")
async def admin_heritage_draft_save(
        heritage_id: str,
        request: Request,
        admin: AdminIdentity = Depends(require_heritage_admin)) -> JSONResponse:
    _prepare_write(request, admin)
    try:
        target_id = _parse_path_id(heritage_id, "非遗项目不存在")
    except HeritageAdminError as exc:
        return _error_response(exc)
    data, error_message = await read_json_object(request)
    if error_message is not None:
        return fail(40001, message=error_message)
    try:
        result = heritage_admin_service.save_draft(
            admin, _token(request), target_id, data)
    except SessionError as exc:
        raise session_error_to_admin_error(exc)
    except HeritageAdminError as exc:
        return _error_response(exc, admin, "heritage.draft.save", target_id, data)
    return ok(result, message="草稿已保存")


@router.delete("/{heritage_id}/draft")
async def admin_heritage_draft_discard(
        heritage_id: str,
        request: Request,
        admin: AdminIdentity = Depends(require_heritage_admin)) -> JSONResponse:
    _prepare_write(request, admin)
    try:
        target_id = _parse_path_id(heritage_id, "非遗项目不存在")
    except HeritageAdminError as exc:
        return _error_response(exc)
    data, error_message = await read_json_object(request)
    if error_message is not None:
        return fail(40001, message=error_message)
    try:
        result = heritage_admin_service.discard_draft(
            admin, _token(request), target_id, data)
    except SessionError as exc:
        raise session_error_to_admin_error(exc)
    except HeritageAdminError as exc:
        return _error_response(
            exc, admin, "heritage.draft.discard", target_id, data)
    return ok(result, message="草稿已放弃")


@router.put("/{heritage_id}/cover")
async def admin_heritage_cover_set(
        heritage_id: str,
        request: Request,
        admin: AdminIdentity = Depends(require_heritage_admin)) -> JSONResponse:
    _prepare_write(request, admin)
    try:
        target_id = _parse_path_id(heritage_id, "非遗项目不存在")
    except HeritageAdminError as exc:
        return _error_response(exc)
    data, error_message = await read_json_object(request)
    if error_message is not None:
        return fail(40001, message=error_message)
    try:
        result = heritage_admin_service.set_cover(
            admin, _token(request), target_id, data)
    except SessionError as exc:
        raise session_error_to_admin_error(exc)
    except HeritageAdminError as exc:
        return _error_response(exc, admin, "heritage.cover.set", target_id, data)
    return ok(result, message="封面草稿已更新")


@router.post("/{heritage_id}/sources")
async def admin_heritage_source_create(
        heritage_id: str,
        request: Request,
        admin: AdminIdentity = Depends(require_heritage_admin)) -> JSONResponse:
    _prepare_write(request, admin)
    try:
        target_id = _parse_path_id(heritage_id, "非遗项目不存在")
    except HeritageAdminError as exc:
        return _error_response(exc)
    data, error_message = await read_json_object(request)
    if error_message is not None:
        return fail(40001, message=error_message)
    try:
        result = heritage_admin_service.create_source(
            admin, _token(request), target_id, data)
    except SessionError as exc:
        raise session_error_to_admin_error(exc)
    except HeritageAdminError as exc:
        return _error_response(
            exc, admin, "heritage.source.create", target_id, data)
    return ok(result, message="来源记录已添加")


@router.patch("/{heritage_id}/sources/{source_id}")
async def admin_heritage_source_update(
        heritage_id: str,
        source_id: str,
        request: Request,
        admin: AdminIdentity = Depends(require_heritage_admin)) -> JSONResponse:
    _prepare_write(request, admin)
    try:
        target_id = _parse_path_id(heritage_id, "非遗项目不存在")
        target_source_id = _parse_path_id(source_id, "来源记录不存在")
    except HeritageAdminError as exc:
        return _error_response(exc)
    data, error_message = await read_json_object(request)
    if error_message is not None:
        return fail(40001, message=error_message)
    try:
        result = heritage_admin_service.update_source(
            admin, _token(request), target_id, target_source_id, data)
    except SessionError as exc:
        raise session_error_to_admin_error(exc)
    except HeritageAdminError as exc:
        return _error_response(
            exc, admin, "heritage.source.update", target_id, data)
    return ok(result, message="来源记录已更新")


@router.delete("/{heritage_id}/sources/{source_id}")
async def admin_heritage_source_delete(
        heritage_id: str,
        source_id: str,
        request: Request,
        admin: AdminIdentity = Depends(require_heritage_admin)) -> JSONResponse:
    _prepare_write(request, admin)
    try:
        target_id = _parse_path_id(heritage_id, "非遗项目不存在")
        target_source_id = _parse_path_id(source_id, "来源记录不存在")
    except HeritageAdminError as exc:
        return _error_response(exc)
    data, error_message = await read_json_object(request)
    if error_message is not None:
        return fail(40001, message=error_message)
    try:
        result = heritage_admin_service.delete_source(
            admin, _token(request), target_id, target_source_id, data)
    except SessionError as exc:
        raise session_error_to_admin_error(exc)
    except HeritageAdminError as exc:
        return _error_response(
            exc, admin, "heritage.source.delete", target_id, data)
    return ok(result, message="来源记录已删除")


@router.put("/{heritage_id}/image-license")
async def admin_heritage_license_update(
        heritage_id: str,
        request: Request,
        admin: AdminIdentity = Depends(require_heritage_admin)) -> JSONResponse:
    _prepare_write(request, admin)
    try:
        target_id = _parse_path_id(heritage_id, "非遗项目不存在")
    except HeritageAdminError as exc:
        return _error_response(exc)
    data, error_message = await read_json_object(request)
    if error_message is not None:
        return fail(40001, message=error_message)
    try:
        result = heritage_admin_service.update_license(
            admin, _token(request), target_id, data)
    except SessionError as exc:
        raise session_error_to_admin_error(exc)
    except HeritageAdminError as exc:
        return _error_response(
            exc, admin, "heritage.license.update", target_id, data)
    return ok(result, message="图片授权记录已保存")


@router.post("/{heritage_id}/reviews")
async def admin_heritage_review_create(
        heritage_id: str,
        request: Request,
        admin: AdminIdentity = Depends(require_heritage_admin)) -> JSONResponse:
    _prepare_write(request, admin)
    try:
        target_id = _parse_path_id(heritage_id, "非遗项目不存在")
    except HeritageAdminError as exc:
        return _error_response(exc)
    data, error_message = await read_json_object(request)
    if error_message is not None:
        return fail(40001, message=error_message)
    try:
        result = heritage_admin_service.create_review(
            admin, _token(request), target_id, data)
    except SessionError as exc:
        raise session_error_to_admin_error(exc)
    except HeritageAdminError as exc:
        return _error_response(
            exc, admin, "heritage.review.create", target_id, data)
    return ok(result, message="审核记录已提交")


@router.post("/{heritage_id}/backup")
async def admin_heritage_backup_create(
        heritage_id: str,
        request: Request,
        admin: AdminIdentity = Depends(require_heritage_admin)) -> JSONResponse:
    _prepare_write(request, admin)
    try:
        target_id = _parse_path_id(heritage_id, "非遗项目不存在")
    except HeritageAdminError as exc:
        return _error_response(exc)
    data, error_message = await read_json_object(request)
    if error_message is not None:
        return fail(40001, message=error_message)
    try:
        result = heritage_admin_service.create_backup(
            admin, _token(request), target_id, data)
    except SessionError as exc:
        raise session_error_to_admin_error(exc)
    except HeritageAdminError as exc:
        return _error_response(
            exc, admin, "heritage.backup.create", target_id, data)
    return ok(result, message="备份已创建并校验")


@router.post("/{heritage_id}/publish")
async def admin_heritage_publish(
        heritage_id: str,
        request: Request,
        admin: AdminIdentity = Depends(require_heritage_admin)) -> JSONResponse:
    _prepare_write(request, admin)
    try:
        target_id = _parse_path_id(heritage_id, "非遗项目不存在")
    except HeritageAdminError as exc:
        return _error_response(exc)
    data, error_message = await read_json_object(request)
    if error_message is not None:
        return fail(40001, message=error_message)
    try:
        result = heritage_admin_service.publish_heritage(
            admin, _token(request), target_id, data)
    except SessionError as exc:
        raise session_error_to_admin_error(exc)
    except HeritagePublishPending as exc:
        # 数据库已提交但 JSON 同步待恢复：返回 500/50001 + 安全恢复标识，不泄露细节。
        return JSONResponse(
            status_code=500,
            content={
                "code": 50001,
                "message": "发布已提交，但 JSON 同步待恢复，请执行恢复流程",
                "data": {
                    "publish_id": exc.publish_id,
                    "heritage_id": exc.heritage_id,
                    "needs_recovery": True,
                },
            },
        )
    except HeritageAdminError as exc:
        return _error_response(exc, admin, "heritage.publish", target_id, data)
    return ok(result, message="资料已发布并同步 JSON")
