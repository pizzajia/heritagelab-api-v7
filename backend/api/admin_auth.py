"""管理员后台认证接口（S12.4 第三阶段）。

三个真实接口：
- POST /api/admin/auth/login   独立后台登录（独立限流 + 来源检查 + JSON 校验）
- GET  /api/admin/auth/me      当前管理员必要身份信息 + session_context（可同会话补发 CSRF）
- POST /api/admin/auth/logout  校验会话/CSRF/来源/操作上下文后服务端撤销当前后台会话

安全约定：
- 登录失败统一 401/40103，不区分不存在/密码错/禁用/非管理员；
- 不返回密码哈希、盐、令牌、摘要、CSRF；令牌只写 HttpOnly Cookie；
- 所有响应由 AdminNoCacheMiddleware 统一禁缓存；
- 应用日志只记录脱敏类别，不写用户名、密码、令牌、CSRF 或路径。
"""
import hashlib
import json

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse
from pydantic import ValidationError

from backend import config
from backend.db import database
from backend.middlewares.admin_auth import (
    ADMIN_CSRF_COOKIE_NAME,
    ADMIN_SESSION_COOKIE_NAME,
    AdminAuthError,
    AdminIdentity,
    clear_admin_csrf_cookie,
    clear_admin_session_cookie,
    ensure_admin_schema_ready,
    get_current_admin,
    set_admin_csrf_cookie,
    set_admin_session_cookie,
    verify_admin_context,
    verify_admin_csrf,
    verify_request_origin,
)
from backend.models.schemas import LoginRequest, safe_error_messages
from backend.services import session_service
from backend.services.auth_service import verify_password
from backend.utils.rate_limiter import SlidingWindowLimiter
from backend.utils.response import fail, ok

router = APIRouter(prefix="/api/admin/auth", tags=["admin-auth"])

# 独立登录限流（与普通用户登录互不影响）：IP 10 次/分 + 用户名摘要 5 次/分
ADMIN_LOGIN_IP_LIMIT_PER_MINUTE = 10
ADMIN_LOGIN_USER_LIMIT_PER_MINUTE = 5
admin_login_ip_limiter = SlidingWindowLimiter(
    limit=ADMIN_LOGIN_IP_LIMIT_PER_MINUTE, window_seconds=60)
admin_login_user_limiter = SlidingWindowLimiter(
    limit=ADMIN_LOGIN_USER_LIMIT_PER_MINUTE, window_seconds=60)

_SELECT_ADMIN_FOR_LOGIN = (
    'SELECT id, username, nickname, status, role, '
    '       password_hash, password_salt, hash_iterations '
    'FROM "user" WHERE username = ?'
)

# 固定 dummy 密码校验参数：用户不存在时也执行一次 PBKDF2，降低时间差枚举风险
_DUMMY_SALT_HEX = "0" * 32
_DUMMY_HASH_HEX = "0" * 64


def _rate_limited() -> JSONResponse:
    print("[后台认证] 登录失败：请求过于频繁")
    return fail(42901, message="尝试过于频繁，请稍后再试")


def _login_failed() -> JSONResponse:
    print("[后台认证] 登录失败：凭据校验未通过")
    return fail(40103)


def is_json_media_type(value: str) -> bool:
    """精确校验 JSON 媒体类型（拒绝 application/jsonp 等伪 JSON 类型）。

    允许：application/json、大小写变体、可选 charset=utf-8（可带引号）。
    拒绝：其他主/子类型、未知参数、非 UTF-8 字符集、格式残缺。
    """
    if not isinstance(value, str) or not value.strip():
        return False
    parts = value.split(";")
    if parts[0].strip().lower() != "application/json":
        return False
    for raw_param in parts[1:]:
        param = raw_param.strip()
        if not param or "=" not in param:
            return False
        key, param_value = param.split("=", 1)
        if key.strip().lower() != "charset":
            return False
        charset = param_value.strip()
        if len(charset) >= 2 and charset[0] == '"' and charset[-1] == '"':
            charset = charset[1:-1]
        if charset.lower().replace("-", "") != "utf8":
            return False
    return True


async def read_json_object(request: Request):
    """要求严格 application/json 且请求体为 JSON 对象；失败返回 (None, 错误提示)。"""
    content_type = request.headers.get("content-type", "")
    if not is_json_media_type(content_type):
        return None, "请求参数不合法"
    try:
        raw = await request.body()
    except Exception:
        return None, "请求参数不合法"
    if not raw:
        return None, "请求参数不合法"
    try:
        data = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        return None, "请求参数不合法"
    if not isinstance(data, dict):
        return None, "请求参数不合法"
    return data, None


# 兼容旧内部名称（测试与历史调用）
_read_json_object = read_json_object


@router.post("/login")
async def admin_login(request: Request) -> JSONResponse:
    """管理员后台登录：独立限流 → 来源检查 → 参数校验 → 密码/角色/状态 → 创建独立会话。"""
    try:
        ensure_admin_schema_ready()
    except AdminAuthError as exc:
        print("[后台认证] 登录失败：后台数据库尚未就绪")
        return fail(exc.code, message=exc.message)

    client_ip = request.client.host if request.client else "unknown"
    if not admin_login_ip_limiter.allow(client_ip):
        return _rate_limited()

    try:
        verify_request_origin(request)
    except AdminAuthError as exc:
        print("[后台认证] 登录失败：来源校验未通过")
        return fail(exc.code, message=exc.message)

    data, error_message = await read_json_object(request)
    if error_message is not None:
        return fail(40001, message=error_message)

    raw_username = data.get("username")
    if isinstance(raw_username, str) and raw_username:
        username_key = hashlib.sha256(raw_username.encode("utf-8")).hexdigest()
        if not admin_login_user_limiter.allow(username_key):
            return _rate_limited()

    try:
        payload = LoginRequest.model_validate(data)
    except ValidationError as exc:
        return fail(40001, message=safe_error_messages(exc)[0])

    username = payload.username
    password = payload.password.get_secret_value()

    with database.get_connection() as conn:
        row = conn.execute(_SELECT_ADMIN_FOR_LOGIN, (username,)).fetchone()

    if row is None:
        # 对不存在的账号也做一次固定成本校验，避免通过响应时间判断账号是否存在
        verify_password(password, _DUMMY_HASH_HEX, _DUMMY_SALT_HEX,
                        config.PASSWORD_HASH_ITERATIONS)
        return _login_failed()

    password_ok = verify_password(
        password, row["password_hash"], row["password_salt"], row["hash_iterations"])
    if not password_ok or row["status"] != "active" or row["role"] != "admin":
        return _login_failed()

    try:
        session = session_service.create_admin_session(row["id"])
    except Exception:
        # 事务失败/服务异常：整体回滚，不下发任何登录 Cookie
        print("[后台认证] 登录失败：管理员会话创建失败")
        return fail(50001)

    csrf_token = session_service.derive_admin_csrf_token(session["token_hash"])
    context = session_service.derive_admin_session_context(session["token_hash"])
    response = ok({
        "user_id": row["id"],
        "username": row["username"],
        "nickname": row["nickname"],
        "role": row["role"],
        "session_context": context,
    }, message="登录成功")
    set_admin_session_cookie(response, session["token"])
    set_admin_csrf_cookie(response, csrf_token)
    return response


@router.get("/me")
def admin_me(request: Request,
             admin: AdminIdentity = Depends(get_current_admin)) -> JSONResponse:
    """返回当前有效管理员的必要身份信息；缺失/错误的 CSRF Cookie 按当前会话幂等补发。"""
    # 成功 GET 才允许按 5 分钟阈值更新 last_seen_at（不延长 expires_at）
    session_service.touch_admin_session(admin.session_id, admin.token_hash)

    response = ok({
        "user_id": admin.user_id,
        "username": admin.username,
        "nickname": admin.nickname,
        "role": admin.role,
        "session_context": admin.session_context,
    })
    cookie_value = request.cookies.get(ADMIN_CSRF_COOKIE_NAME)
    if not cookie_value or cookie_value != admin.csrf_token:
        # 同一会话内幂等补发（值不变，不轮换、不改变服务端会话）
        set_admin_csrf_cookie(response, admin.csrf_token)
    return response


@router.post("/logout")
async def admin_logout(request: Request,
                       admin: AdminIdentity = Depends(get_current_admin)) -> JSONResponse:
    """后台退出：认证 → CSRF/来源 → 操作上下文 → 空请求体 → 事务内复核并撤销当前会话。"""
    verify_admin_csrf(request, admin)
    verify_request_origin(request)
    verify_admin_context(request, admin)

    # 无业务请求体：允许空体或 {}；出现额外字段按 40001 拒绝
    raw = await request.body()
    if raw:
        try:
            body = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            return fail(40001, message="请求参数不合法")
        if not isinstance(body, dict) or body:
            return fail(40001, message="请求参数不合法")

    token = request.cookies.get(ADMIN_SESSION_COOKIE_NAME)
    try:
        with database.transaction(immediate=True) as conn:
            # 事务内按 token_hash 复核会话仍有效、用途 admin、账号 active、角色 admin
            current = session_service.validate_admin_session(
                token, connection=conn, touch=False)
            if (current["session_id"] != admin.session_id
                    or current["token_hash"] != admin.token_hash):
                raise session_service.SessionError(
                    40102, "登录会话已失效，请重新登录")
            session_service.delete_session(token, connection=conn)
    except session_service.SessionError as exc:
        if exc.code == 40303:
            raise AdminAuthError(40303, exc.message,
                                 clear_admin_session=True, clear_admin_csrf=True)
        if exc.code == 40101:
            raise AdminAuthError(40101, exc.message, clear_admin_session=True)
        raise AdminAuthError(40102, exc.message,
                             clear_admin_session=True, clear_admin_csrf=True)
    except Exception:
        # 事务已回滚：会话仍然有效，不清除 Cookie
        print("[后台认证] 退出失败：事务执行异常")
        return fail(50001)

    response = ok({"logged_out": True}, message="已退出登录")
    clear_admin_session_cookie(response)
    clear_admin_csrf_cookie(response)
    return response
