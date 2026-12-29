"""登录态认证依赖（S6）。

统一处理“这个请求是谁”：
1. 从 Cookie 读取会话令牌（Cookie 名固定为 session）；
2. 交给 session_service.validate_session() 校验；
3. 成功返回公开用户信息 UserOut；失败抛出 AuthError（带业务错误码）。

为什么把令牌放在 HttpOnly Cookie 里？
前端 JS 读不到，能显著降低 XSS 偷走登录态的风险；
浏览器会自动携带，前端不需要（也不能）手动拼 Authorization。

注意：本模块不接收前端传来的 user_id 作为身份依据，
身份只来自“服务端数据库里有效的会话”。
"""
from typing import Optional

from fastapi import Request

from backend import config
from backend.models.schemas import UserOut
from backend.services import session_service
from backend.services.session_service import SessionError

# Cookie 名称（前后端约定，前端 JS 不需要读它）
SESSION_COOKIE_NAME = "session"


class AuthError(Exception):
    """认证失败。由 main.py 的异常处理器统一转成 fail(code) 响应并清除 Cookie。"""

    def __init__(self, code: int, message: str, clear_cookie: bool = True):
        super().__init__(message)
        self.code = code
        self.message = message
        self.clear_cookie = clear_cookie


def _cookie_options() -> dict:
    """Cookie 公共属性。

    - httponly：JS 无法读取，防 XSS 窃取；
    - samesite=lax：跨站请求默认不带 Cookie，降低 CSRF 风险；
    - path=/：整个站点共享；
    - secure 由配置决定（本地 http 为 False，上线 https 时应设为 True）；
    - max_age 与数据库会话有效期（SESSION_TTL_DAYS）保持一致，不做滑动续期。
    """
    return {
        "key": SESSION_COOKIE_NAME,
        "path": "/",
        "httponly": True,
        "samesite": "lax",
        "secure": config.COOKIE_SECURE,
        "max_age": config.SESSION_TTL_DAYS * 24 * 60 * 60,
    }


def set_session_cookie(response, token: str) -> None:
    """把登录令牌写入“即将返回给浏览器的那个 Response”。

    必须传入真正的响应对象，否则 Cookie 会设置在另一个未被返回的对象上，浏览器收不到。
    """
    response.set_cookie(value=token, **_cookie_options())


def clear_session_cookie(response) -> None:
    """清除浏览器里的会话 Cookie（值置空且立即过期）。"""
    options = _cookie_options()
    options.pop("max_age", None)   # 删除时不设置有效时长
    response.delete_cookie(**options)


async def get_current_user(request: Request) -> UserOut:
    """FastAPI 依赖：返回当前登录用户。

    用法：
        @router.get("/some")
        def handler(current_user: UserOut = Depends(get_current_user)):
            ...

    - 未携带 Cookie → AuthError(40101)
    - 会话过期/被撤销/无效/账号被禁用 → AuthError(40102)
    - 数据库异常不会在这里被吞掉，交给全局处理器返回 50001
    """
    token = request.cookies.get(SESSION_COOKIE_NAME)
    try:
        data = session_service.validate_session(token)
    except SessionError as exc:
        # 会话失效的同时要让浏览器清掉这个已无效的 Cookie
        raise AuthError(exc.code, exc.message)
    return data["user"]


async def get_optional_user(request: Request) -> Optional[UserOut]:
    """FastAPI 可选身份依赖（S12.2 作品图片读取使用）。

    - 没有 Cookie 或会话已失效时返回 None，按游客处理；
    - 公开（published）作品图片允许游客读取；非公开作品仅所有者可读，
      因此这里返回 None 不会扩大权限，也不会因为过期 Cookie 阻断公开图片显示。
    """
    token = request.cookies.get(SESSION_COOKIE_NAME)
    if not token:
        return None
    try:
        data = session_service.validate_session(token)
    except SessionError:
        return None
    return data["user"]
