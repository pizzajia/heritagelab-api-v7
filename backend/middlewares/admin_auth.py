"""管理员后台认证依赖与安全基础设施（S12.4 第三阶段）。

职责：
1. 管理员独立 Cookie（admin_session / admin_csrf）读写与清除；
2. get_current_admin：逐请求校验后台会话、用途、有效期、账号状态与 admin 角色；
3. 来源校验（Origin / Referer / Sec-Fetch-Site）、会话绑定 CSRF 校验、操作上下文校验；
4. 后台接口统一禁缓存响应头中间件；
5. 数据库未升级到 v13 时安全返回 50312。

安全约定：
- 身份只来自服务端有效 admin_session 会话，不信任前端传入的角色或用户 ID；
- 预检使用 touch=False，任何失败请求都不更新 last_seen_at；
- 不记录/不返回密码、令牌、摘要、CSRF、密钥或服务器路径。
"""
import hmac
from dataclasses import dataclass
from typing import Optional
from urllib.parse import urlsplit

from fastapi import Request

from backend import config
from backend.db import admin_schema, database
from backend.services import session_service
from backend.services.session_service import SessionError
from backend.utils.error_codes import get_error

# Cookie 与请求头名称（前后端约定）
ADMIN_SESSION_COOKIE_NAME = "admin_session"
ADMIN_CSRF_COOKIE_NAME = "admin_csrf"
ADMIN_SESSION_PATH = "/api/admin"
ADMIN_CSRF_PATH = "/"
CSRF_HEADER_NAME = "X-CSRF-Token"
ADMIN_CONTEXT_HEADER_NAME = "X-Admin-Context"

# 固定安全提示（不泄露期望值、Cookie、请求头或内部细节）
CSRF_FAILED_MESSAGE = "安全校验失败，请刷新页面后重试"
CONTEXT_CHANGED_MESSAGE = "操作上下文已变化，请重新核对身份与目标"


class AdminAuthError(Exception):
    """管理员认证/权限/安全校验失败。

    由 main.py 的异常处理器统一转成 fail(code) 响应，并按标记清除后台 Cookie。
    """

    def __init__(self, code: int, message: Optional[str] = None,
                 clear_admin_session: bool = False,
                 clear_admin_csrf: bool = False):
        if message is None:
            message = get_error(code).message
        super().__init__(message)
        self.code = code
        self.message = message
        self.clear_admin_session = clear_admin_session
        self.clear_admin_csrf = clear_admin_csrf


@dataclass(frozen=True)
class AdminIdentity:
    """当前有效管理员的内部身份（token_hash 等敏感值绝不返回给前端）。"""

    user_id: int
    username: str
    nickname: Optional[str]
    role: str
    session_id: int
    token_hash: str
    csrf_token: str
    session_context: str


def _admin_session_cookie_options() -> dict:
    return {
        "key": ADMIN_SESSION_COOKIE_NAME,
        "path": ADMIN_SESSION_PATH,
        "httponly": True,
        "samesite": "lax",
        "secure": config.COOKIE_SECURE,
        "max_age": config.ADMIN_SESSION_TTL_HOURS * 60 * 60,
    }


def _admin_csrf_cookie_options() -> dict:
    return {
        "key": ADMIN_CSRF_COOKIE_NAME,
        "path": ADMIN_CSRF_PATH,
        "httponly": False,   # 需要后台 JS 读取后放入 X-CSRF-Token 请求头
        "samesite": "lax",
        "secure": config.COOKIE_SECURE,
        "max_age": config.ADMIN_SESSION_TTL_HOURS * 60 * 60,
    }


def set_admin_session_cookie(response, token: str) -> None:
    response.set_cookie(value=token, **_admin_session_cookie_options())


def clear_admin_session_cookie(response) -> None:
    options = _admin_session_cookie_options()
    options.pop("max_age", None)
    response.delete_cookie(**options)


def set_admin_csrf_cookie(response, value: str) -> None:
    response.set_cookie(value=value, **_admin_csrf_cookie_options())


def clear_admin_csrf_cookie(response) -> None:
    options = _admin_csrf_cookie_options()
    options.pop("max_age", None)
    response.delete_cookie(**options)


def ensure_admin_schema_ready(db_path=None) -> None:
    """v13 结构未就绪时安全拒绝（50312），不查询不存在的列导致 500。"""
    with database.get_connection(db_path) as conn:
        ready = admin_schema.runtime_ready(conn)
    if not ready:
        raise AdminAuthError(50312)


def _safe_compare(left, right) -> bool:
    """常数时间比较，输入含非 ASCII 或类型异常时安全返回 False。"""
    if not isinstance(left, str) or not isinstance(right, str):
        return False
    try:
        return hmac.compare_digest(left.encode("utf-8"), right.encode("utf-8"))
    except (TypeError, UnicodeEncodeError):
        return False


def session_error_to_admin_error(exc: SessionError) -> AdminAuthError:
    """把会话错误映射为管理员错误，并决定清除哪些后台 Cookie。"""
    if exc.code == 40101:
        return AdminAuthError(40101, exc.message, clear_admin_session=True)
    if exc.code == 40303:
        return AdminAuthError(40303, exc.message,
                              clear_admin_session=True, clear_admin_csrf=True)
    return AdminAuthError(40102, exc.message,
                          clear_admin_session=True, clear_admin_csrf=True)


async def get_current_admin(request: Request) -> AdminIdentity:
    """FastAPI 依赖：返回当前有效管理员身份。

    顺序：v13 就绪 → 无 Cookie(40101) → 用途/格式/会话/过期/禁用(40102)
          → 角色不是 admin(40303)。预检使用 touch=False，不写 last_seen_at。
    """
    ensure_admin_schema_ready()
    token = request.cookies.get(ADMIN_SESSION_COOKIE_NAME)
    try:
        data = session_service.validate_admin_session(token, touch=False)
    except SessionError as exc:
        raise session_error_to_admin_error(exc)
    token_hash = data["token_hash"]
    return AdminIdentity(
        user_id=data["user_id"],
        username=data["username"],
        nickname=data["nickname"],
        role=data["role"],
        session_id=data["session_id"],
        token_hash=token_hash,
        csrf_token=session_service.derive_admin_csrf_token(token_hash),
        session_context=session_service.derive_admin_session_context(token_hash),
    )


def verify_admin_csrf(request: Request, admin: AdminIdentity) -> None:
    """写请求 CSRF 校验：Cookie 与请求头都必须等于当前会话派生的 E(session)。"""
    cookie_value = request.cookies.get(ADMIN_CSRF_COOKIE_NAME)
    header_value = request.headers.get(CSRF_HEADER_NAME)
    if not cookie_value or not header_value:
        raise AdminAuthError(40004, CSRF_FAILED_MESSAGE)
    if not _safe_compare(cookie_value, admin.csrf_token):
        raise AdminAuthError(40004, CSRF_FAILED_MESSAGE)
    if not _safe_compare(header_value, admin.csrf_token):
        raise AdminAuthError(40004, CSRF_FAILED_MESSAGE)


def verify_request_origin(request: Request) -> None:
    """来源校验：Origin（缺失回退 Referer）必须同源，Sec-Fetch-Site 仅允许 same-origin。"""
    request_scheme = request.url.scheme.lower()
    request_host = (request.headers.get("host") or request.url.netloc).lower()

    def _same_origin(value: str) -> bool:
        try:
            parts = urlsplit(value)
        except ValueError:
            return False
        if parts.scheme.lower() not in ("http", "https"):
            return False
        return (parts.scheme.lower() == request_scheme
                and parts.netloc.lower() == request_host)

    origin = request.headers.get("origin")
    if origin is not None and origin != "":
        if not _same_origin(origin):
            raise AdminAuthError(40004, CSRF_FAILED_MESSAGE)
    else:
        referer = request.headers.get("referer")
        if referer is not None and referer != "":
            if not _same_origin(referer):
                raise AdminAuthError(40004, CSRF_FAILED_MESSAGE)

    fetch_site = request.headers.get("sec-fetch-site")
    if fetch_site is not None and fetch_site.strip().lower() != "same-origin":
        raise AdminAuthError(40004, CSRF_FAILED_MESSAGE)


def verify_admin_context(request: Request, admin: AdminIdentity) -> None:
    """操作上下文校验：X-Admin-Context 必须等于当前会话派生的 C(session)。"""
    value = request.headers.get(ADMIN_CONTEXT_HEADER_NAME)
    if not value or not _safe_compare(value, admin.session_context):
        raise AdminAuthError(40902, CONTEXT_CHANGED_MESSAGE)


def _merge_vary(existing: str, required: str = "Cookie") -> str:
    """合并 Vary，避免覆盖已有必要值（例如 Accept-Encoding）。"""
    parts = [item.strip() for item in (existing or "").split(",") if item.strip()]
    if not any(item.lower() == required.lower() for item in parts):
        parts.append(required)
    return ", ".join(parts)


def apply_admin_response_headers(response) -> None:
    """给管理员响应设置禁缓存、nosniff 并合并保留已有 Vary 值。

    用于会被 ServerErrorMiddleware 在最外层处理的兜底 500 响应：
    该层位于 AdminNoCacheMiddleware 之外，必须显式补上保护头。
    """
    response.headers["Cache-Control"] = "private, no-store, max-age=0"
    response.headers["Pragma"] = "no-cache"
    response.headers["Vary"] = _merge_vary(response.headers.get("Vary", ""))
    response.headers["X-Content-Type-Options"] = "nosniff"


class AdminNoCacheMiddleware:
    """纯 ASGI 中间件：所有 /api/admin 响应（成功与失败）统一禁缓存并加 nosniff。"""

    _REPLACE_HEADERS = {
        b"cache-control", b"pragma", b"vary", b"x-content-type-options",
    }

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope.get("type") != "http" or not str(
                scope.get("path", "")).startswith("/api/admin"):
            return await self.app(scope, receive, send)

        async def send_wrapper(message):
            if message["type"] == "http.response.start":
                raw_headers = list(message.get("headers") or [])
                existing_vary = ""
                filtered = []
                for key, value in raw_headers:
                    lower_key = key.lower()
                    if lower_key == b"vary":
                        decoded = value.decode("latin-1")
                        existing_vary = (existing_vary + ", " + decoded).strip(", ")
                    elif lower_key not in self._REPLACE_HEADERS:
                        filtered.append((key, value))
                filtered.extend([
                    (b"cache-control", b"private, no-store, max-age=0"),
                    (b"pragma", b"no-cache"),
                    (b"vary", _merge_vary(existing_vary).encode("latin-1")),
                    (b"x-content-type-options", b"nosniff"),
                ])
                message["headers"] = filtered
            await send(message)

        await self.app(scope, receive, send_wrapper)
