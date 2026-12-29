"""S15 管理员投稿审核与发布接口（独立后台会话 + CSRF + 来源 + 上下文校验）。"""
from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse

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
from backend.services import heritage_submission_service as service
from backend.services.heritage_submission_service import (
    SubmissionError,
    SubmissionPublishPending,
)
from backend.services.session_service import SessionError
from backend.utils.response import fail, ok

router = APIRouter(prefix="/api/admin/submissions", tags=["admin-submissions"])

SEARCH_MAX_LENGTH = 80
PAGE_SIZE_DEFAULT = 20
PAGE_SIZE_MAX = 50


def require_submission_admin(
        admin: AdminIdentity = Depends(get_current_admin)) -> AdminIdentity:
    """在管理员认证之后严格检查 v16 就绪；未升级返回 503/50312。"""
    try:
        service.ensure_v16_ready()
    except SubmissionError as exc:
        raise AdminAuthError(exc.code, exc.message)
    return admin


def _bad_params(message="请求参数不合法"):
    return SubmissionError(40001, message, "invalid_input")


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


def _parse_path_id(raw: str) -> int:
    if (not isinstance(raw, str) or not raw.isascii() or not raw.isdigit()
            or len(raw) > 12):
        raise SubmissionError(40401, "投稿不存在", "not_found")
    value = int(raw)
    if value <= 0:
        raise SubmissionError(40401, "投稿不存在", "not_found")
    return value


def _token(request: Request):
    return request.cookies.get(ADMIN_SESSION_COOKIE_NAME)


def _touch(admin: AdminIdentity) -> None:
    from backend.services import session_service
    session_service.touch_admin_session(admin.session_id, admin.token_hash)


def _prepare_write(request: Request, admin: AdminIdentity) -> None:
    verify_admin_csrf(request, admin)
    verify_request_origin(request)
    verify_admin_context(request, admin)


def _error_response(exc: SubmissionError, admin=None, action_type=None,
                    submission_id=None, data=None) -> JSONResponse:
    if admin is not None and action_type is not None:
        service.record_failure_audit(
            admin.user_id, action_type, submission_id or 0, data, exc)
    if exc.code == 50001:
        return fail(50001)
    detail = dict(exc.data) if isinstance(exc.data, dict) else {}
    if exc.failure_code:
        detail.setdefault("failure_code", exc.failure_code)
    return fail(exc.code, message=exc.message, data=detail or None)


@router.get("")
def admin_submission_list(
        request: Request,
        admin: AdminIdentity = Depends(require_submission_admin)) -> JSONResponse:
    try:
        params = _parse_query(request, {"q", "status", "page", "page_size"})
        q = params["q"].strip()
        if len(q) > SEARCH_MAX_LENGTH:
            raise _bad_params()
        status = params["status"].strip()
        if status and status not in service.SUBMISSION_STATUSES:
            raise _bad_params()
        page = _parse_page(params["page"])
        page_size = _parse_page_size(params["page_size"])
        data = service.list_admin_submissions(
            q=q, status=status, page=page, page_size=page_size)
    except SubmissionError as exc:
        return _error_response(exc)
    _touch(admin)
    return ok(data)


@router.get("/{submission_id}")
def admin_submission_detail(
        submission_id: str,
        request: Request,
        admin: AdminIdentity = Depends(require_submission_admin)) -> JSONResponse:
    try:
        _parse_query(request, set())
        target_id = _parse_path_id(submission_id)
        data = service.get_admin_submission(target_id)
    except SubmissionError as exc:
        return _error_response(exc)
    _touch(admin)
    return ok(data)


@router.post("/{submission_id}/initial-review")
async def admin_submission_initial_review(
        submission_id: str,
        request: Request,
        admin: AdminIdentity = Depends(require_submission_admin)) -> JSONResponse:
    _prepare_write(request, admin)
    try:
        target_id = _parse_path_id(submission_id)
    except SubmissionError as exc:
        return _error_response(exc)
    data, error_message = await read_json_object(request)
    if error_message is not None:
        return fail(40001, message=error_message)
    try:
        result = service.initial_review(admin, _token(request), target_id, data)
    except SessionError as exc:
        raise session_error_to_admin_error(exc)
    except SubmissionError as exc:
        return _error_response(
            exc, admin, "submission.initial_review", target_id, data)
    return ok(result, message="初审通过，等待复审")


@router.post("/{submission_id}/approve")
async def admin_submission_approve(
        submission_id: str,
        request: Request,
        admin: AdminIdentity = Depends(require_submission_admin)) -> JSONResponse:
    _prepare_write(request, admin)
    try:
        target_id = _parse_path_id(submission_id)
    except SubmissionError as exc:
        return _error_response(exc)
    data, error_message = await read_json_object(request)
    if error_message is not None:
        return fail(40001, message=error_message)
    try:
        result = service.approve_submission(admin, _token(request), target_id, data)
    except SessionError as exc:
        raise session_error_to_admin_error(exc)
    except SubmissionPublishPending as exc:
        return JSONResponse(
            status_code=500,
            content={
                "code": 50001,
                "message": "发布已提交，但 JSON 同步待恢复，请执行恢复流程",
                "data": {
                    "publish_id": exc.publish_id,
                    "heritage_id": exc.heritage_id,
                    "submission_id": exc.submission_id,
                    "needs_recovery": True,
                },
            },
        )
    except SubmissionError as exc:
        return _error_response(exc, admin, "submission.approve", target_id, data)
    return ok(result, message="复审通过，项目已发布并同步 JSON")


@router.post("/{submission_id}/reject")
async def admin_submission_reject(
        submission_id: str,
        request: Request,
        admin: AdminIdentity = Depends(require_submission_admin)) -> JSONResponse:
    _prepare_write(request, admin)
    try:
        target_id = _parse_path_id(submission_id)
    except SubmissionError as exc:
        return _error_response(exc)
    data, error_message = await read_json_object(request)
    if error_message is not None:
        return fail(40001, message=error_message)
    try:
        result = service.reject_submission(admin, _token(request), target_id, data)
    except SessionError as exc:
        raise session_error_to_admin_error(exc)
    except SubmissionError as exc:
        return _error_response(exc, admin, "submission.reject", target_id, data)
    return ok(result, message="投稿已驳回")


@router.post("/{submission_id}/needs-changes")
async def admin_submission_needs_changes(
        submission_id: str,
        request: Request,
        admin: AdminIdentity = Depends(require_submission_admin)) -> JSONResponse:
    _prepare_write(request, admin)
    try:
        target_id = _parse_path_id(submission_id)
    except SubmissionError as exc:
        return _error_response(exc)
    data, error_message = await read_json_object(request)
    if error_message is not None:
        return fail(40001, message=error_message)
    try:
        result = service.needs_changes_submission(
            admin, _token(request), target_id, data)
    except SessionError as exc:
        raise session_error_to_admin_error(exc)
    except SubmissionError as exc:
        return _error_response(
            exc, admin, "submission.needs_changes", target_id, data)
    return ok(result, message="已要求投稿人补充资料")
