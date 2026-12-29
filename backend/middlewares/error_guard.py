"""最外层用户中间件：捕获未处理异常，避免异常正文进入 Uvicorn 错误日志。

Starlette 的 ServerErrorMiddleware 位于所有用户中间件之外；如果异常一直向上冒泡，
Uvicorn 会打印完整 traceback（可能包含 SQL、路径或业务文本）。本中间件在 HTTP 请求
边界内把未处理异常转换为统一 500/50001 安全响应，只记录脱敏后的异常类型，
不关闭服务器其他错误日志，也不影响普通接口的既有响应结构。
"""
from backend.middlewares.admin_auth import apply_admin_response_headers
from backend.utils.response import fail


class SanitizedExceptionMiddleware:
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope.get("type") != "http":
            return await self.app(scope, receive, send)

        response_started = False

        async def send_wrapper(message):
            nonlocal response_started
            if message["type"] == "http.response.start":
                response_started = True
            await send(message)

        try:
            await self.app(scope, receive, send_wrapper)
        except Exception as exc:
            # 只输出异常类型，绝不输出异常消息、堆栈、SQL、路径或业务内容
            print("[服务器] 未处理异常：" + type(exc).__name__)
            if response_started:
                raise
            response = fail(50001)
            if str(scope.get("path", "")).startswith("/api/admin"):
                apply_admin_response_headers(response)
            await response(scope, receive, send)
