"""注册 / 登录 / 登出 / 当前用户 四个认证接口（S6）。

复用关系（不重复造轮子）：
- 参数校验：models/schemas.py 的 RegisterRequest、LoginRequest
- 密码：services/auth_service.py 的 hash_password、verify_password
- 会话：services/session_service.py 的 create_session、validate_session、delete_session
- 响应与错误码：utils/response.py、utils/error_codes.py
- 限流：utils/rate_limiter.py

安全约定：
- 密码只在请求体中出现，不落日志、不进响应；
- 明文令牌只写进 HttpOnly Cookie，JSON 里不返回；
- 登录失败统一提示“用户名或密码错误”，不区分“用户不存在 / 密码错 / 被禁用”。
"""
import sqlite3

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse

from backend.db import database
from backend.middlewares.auth import (
    SESSION_COOKIE_NAME,
    clear_session_cookie,
    get_current_user,
    set_session_cookie,
)
from backend.models.schemas import LoginRequest, RegisterRequest, UserOut
from backend.services import session_service
from backend.services.auth_service import hash_password, verify_password
from backend.utils.rate_limiter import SlidingWindowLimiter
from backend.utils.response import fail, ok
from backend.utils.time_utils import format_datetime

router = APIRouter(prefix="/api/auth", tags=["auth"])

# 登录限流：每个 IP 每 60 秒最多 10 次（计划书 6.6.2）
LOGIN_LIMIT_PER_MINUTE = 10
login_limiter = SlidingWindowLimiter(limit=LOGIN_LIMIT_PER_MINUTE, window_seconds=60)

# 用户 SQL（参数化，避免注入）
_SELECT_USER_FOR_LOGIN = (
    'SELECT id, username, nickname, status, password_hash, password_salt, hash_iterations '
    """FROM "user" WHERE username = ? AND role = 'user'"""
)
_INSERT_USER = (
    'INSERT INTO "user" '
    "(username, password_hash, password_salt, hash_iterations, nickname, status, created_at) "
    "VALUES (?, ?, ?, ?, ?, ?, ?)"
)


class _UsernameTaken(Exception):
    """内部信号：用户名已被占用（由唯一约束触发）。"""


@router.post("/register")
def register(payload: RegisterRequest) -> JSONResponse:
    """注册并自动登录。

    流程：
        1. 先在事务外计算密码哈希（PBKDF2 很慢，尽量不要占着数据库写锁）；
        2. 同一个事务里“插入用户 + 创建会话”，任一步失败整体回滚；
        3. 事务提交成功后，才把令牌写进 Cookie。
    """
    username = payload.username
    # 事务外完成 600000 次迭代的哈希计算
    password_record = hash_password(payload.password.get_secret_value())

    try:
        with database.transaction(immediate=True) as conn:
            try:
                cursor = conn.execute(_INSERT_USER, (
                    username,
                    password_record["password_hash"],
                    password_record["password_salt"],
                    password_record["hash_iterations"],
                    username,                      # 昵称默认等于用户名
                    "active",                      # 新用户默认可用
                    format_datetime(),
                ))
            except sqlite3.IntegrityError:
                # 唯一约束拦下并发重复注册
                raise _UsernameTaken()

            user_id = cursor.lastrowid
            # 复用外部连接：会话与用户在同一个事务里，失败一起回滚
            session = session_service.create_session(user_id, connection=conn)
    except _UsernameTaken:
        return fail(40901)
    except session_service.SessionError:
        # 会话创建失败属于服务端内部问题：事务已整体回滚，用户不会被创建
        print("[注册] 会话创建失败，注册事务已回滚")
        return fail(50001)

    user = UserOut(user_id=user_id, username=username, nickname=username)
    response = ok(user.model_dump(), message="注册成功")
    # 事务已提交，此时才下发 Cookie
    set_session_cookie(response, session["token"])
    return response


@router.post("/login")
def login(payload: LoginRequest, request: Request) -> JSONResponse:
    """登录：校验密码 → 创建新会话 → 下发 Cookie。

    多设备：每次登录都会新建一条会话记录，互不影响。
    """
    client_ip = request.client.host if request.client else "unknown"
    if not login_limiter.allow(client_ip):
        return fail(42901)

    username = payload.username
    with database.get_connection() as conn:
        row = conn.execute(_SELECT_USER_FOR_LOGIN, (username,)).fetchone()

    if row is None:
        return fail(40103)

    # 即使账号被禁用也先做一次密码校验，避免通过“响应快慢”判断账号是否存在
    password_ok = verify_password(
        payload.password.get_secret_value(),
        row["password_hash"], row["password_salt"], row["hash_iterations"],
    )
    if not password_ok or row["status"] != "active":
        # 用户不存在、密码错误、账号禁用：统一提示，不泄露具体原因
        return fail(40103)

    session = session_service.create_session(row["id"])
    response = ok(UserOut.from_user_row(row).model_dump(), message="登录成功")
    set_session_cookie(response, session["token"])
    return response


@router.post("/logout")
def logout(request: Request, current_user: UserOut = Depends(get_current_user)) -> JSONResponse:
    """退出登录：删除当前会话并清除 Cookie。

    按计划书 6.3，本接口需要登录：
    - 没有携带 Cookie → 401 / 40101（由 get_current_user 抛出）
    - 会话过期、已撤销、无效、账号被禁用 → 401 / 40102，并清除失效 Cookie
    只有当前设备的会话会被删除，其它设备不受影响；重复退出不会产生 500。
    """
    token = request.cookies.get(SESSION_COOKIE_NAME)
    if token:
        session_service.delete_session(token)

    response = ok(None, message="已退出登录")
    clear_session_cookie(response)
    return response


@router.get("/me")
def me(current_user: UserOut = Depends(get_current_user)) -> JSONResponse:
    """返回当前登录用户的公开信息（只含 user_id / username / nickname）。"""
    return ok(current_user.model_dump())
