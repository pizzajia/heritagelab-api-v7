"""S15 用户投稿非遗项目接口。

POST /api/heritage-submissions               创建投稿（登录、同源校验、限流）
GET  /api/heritage-submissions/mine          本人投稿分页列表（登录）
GET  /api/heritage-submissions/mine/{id}     本人投稿详情（登录 + 归属校验）
POST /api/heritage-submissions/{id}/withdraw 撤回本人投稿（仅 pending/needs_changes）
"""
import json

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse

from backend.middlewares.admin_auth import AdminAuthError, verify_request_origin
from backend.middlewares.auth import SESSION_COOKIE_NAME, get_current_user
from backend.models.schemas import UserOut
from backend.services import heritage_submission_service as service
from backend.services.heritage_submission_service import SubmissionError
from backend.utils.response import apply_private_cache_headers, fail, ok

router = APIRouter(prefix="/api/heritage-submissions", tags=["heritage-submission"])

PAGE_SIZE_DEFAULT = 10
PAGE_SIZE_MAX = 50


def _parse_query(request: Request, allowed: set) -> dict:
    keys = set(request.query_params.keys())
    if not keys.issubset(allowed):
        raise SubmissionError(40001, "请求参数不合法", "invalid_input")
    result = {}
    for key in allowed:
        values = request.query_params.getlist(key)
        if len(values) > 1:
            raise SubmissionError(40001, "请求参数不合法", "invalid_input")
        result[key] = values[0] if values else ""
    return result


def _parse_page(raw: str) -> int:
    if raw == "":
        return 1
    if not raw.isascii() or not raw.isdigit() or len(raw) > 18:
        raise SubmissionError(40001, "分页参数不合法", "invalid_input")
    value = int(raw)
    if value < 1:
        raise SubmissionError(40001, "分页参数不合法", "invalid_input")
    return value


def _parse_page_size(raw: str) -> int:
    if raw == "":
        return PAGE_SIZE_DEFAULT
    if not raw.isascii() or not raw.isdigit() or len(raw) > 3:
        raise SubmissionError(40001, "分页参数不合法", "invalid_input")
    value = int(raw)
    if value < 1 or value > PAGE_SIZE_MAX:
        raise SubmissionError(40001, "分页参数不合法", "invalid_input")
    return value


def _parse_id(raw: str) -> int:
    if (not isinstance(raw, str) or not raw.isascii() or not raw.isdigit()
            or len(raw) > 12):
        raise SubmissionError(40401, "投稿不存在", "not_found")
    value = int(raw)
    if value <= 0:
        raise SubmissionError(40401, "投稿不存在", "not_found")
    return value


def _verify_origin(request: Request) -> None:
    try:
        verify_request_origin(request)
    except AdminAuthError as exc:
        raise SubmissionError(exc.code, exc.message, "origin_failed")


async def _read_limited_json(request: Request) -> dict:
    """限制请求体 32KB 并解析 JSON 对象，避免大请求占用内存/触发上游大包。"""
    content_type = (request.headers.get("content-type") or "").split(";")[0].strip().lower()
    if not (content_type == "application/json"
            or (content_type.startswith("application/")
                and content_type.endswith("+json"))):
        raise SubmissionError(40001, "请求格式不合法", "invalid_content_type")
    chunks = []
    total = 0
    try:
        async for chunk in request.stream():
            total += len(chunk)
            if total > service.MAX_REQUEST_BYTES:
                raise SubmissionError(40002, "请求内容过大", "payload_too_large")
            chunks.append(chunk)
    except SubmissionError:
        raise
    except Exception:
        raise SubmissionError(40001, "请求内容读取失败", "invalid_body")
    raw = b"".join(chunks)
    if not raw:
        raise SubmissionError(40001, "请求内容不能为空", "invalid_body")
    try:
        data = json.loads(raw.decode("utf-8-sig"))
    except (UnicodeDecodeError, ValueError):
        raise SubmissionError(40001, "JSON 格式不正确", "invalid_body")
    if not isinstance(data, dict):
        raise SubmissionError(40001, "请求参数不合法", "invalid_input")
    return data


def _fail(exc: SubmissionError) -> JSONResponse:
    # 安全失败码供前端区分校验原因，不包含异常原文、路径或敏感信息
    detail = dict(exc.data) if isinstance(exc.data, dict) else {}
    if exc.failure_code:
        detail.setdefault("failure_code", exc.failure_code)
    response = fail(exc.code, message=exc.message, data=detail or None)
    return apply_private_cache_headers(response, vary_cookie=True)


@router.post("")
async def create_submission(
        request: Request,
        current_user: UserOut = Depends(get_current_user)) -> JSONResponse:
    try:
        _verify_origin(request)
        data = await _read_limited_json(request)
        token = request.cookies.get(SESSION_COOKIE_NAME)
        result = service.create_submission(current_user.user_id, token, data)
    except SubmissionError as exc:
        return _fail(exc)
    response = ok(result, message="投稿已提交，等待初审")
    return apply_private_cache_headers(response, vary_cookie=True)


@router.get("/mine")
def list_my_submissions(
        request: Request,
        current_user: UserOut = Depends(get_current_user)) -> JSONResponse:
    try:
        params = _parse_query(request, {"page", "page_size"})
        page = _parse_page(params["page"])
        page_size = _parse_page_size(params["page_size"])
        result = service.list_my_submissions(
            current_user.user_id, page=page, page_size=page_size)
    except SubmissionError as exc:
        return _fail(exc)
    response = ok(result)
    return apply_private_cache_headers(response, vary_cookie=True)


@router.get("/mine/{submission_id}")
def get_my_submission(
        submission_id: str,
        request: Request,
        current_user: UserOut = Depends(get_current_user)) -> JSONResponse:
    try:
        _parse_query(request, set())
        target_id = _parse_id(submission_id)
        result = service.get_my_submission(current_user.user_id, target_id)
    except SubmissionError as exc:
        return _fail(exc)
    response = ok(result)
    return apply_private_cache_headers(response, vary_cookie=True)


@router.post("/{submission_id}/withdraw")
async def withdraw_submission(
        submission_id: str,
        request: Request,
        current_user: UserOut = Depends(get_current_user)) -> JSONResponse:
    try:
        _verify_origin(request)
        target_id = _parse_id(submission_id)
        token = request.cookies.get(SESSION_COOKIE_NAME)
        result = service.withdraw_submission(
            current_user.user_id, token, target_id)
    except SubmissionError as exc:
        return _fail(exc)
    response = ok(result, message="投稿已撤回")
    return apply_private_cache_headers(response, vary_cookie=True)
