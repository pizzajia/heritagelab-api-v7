"""读取并缓存 JSON 请求体的小中间件（S8.2 连接稳定性修复）。

问题现象（S7.2 遗留，已在本地稳定复现）：
    向 /api/auth/logout 这类“不需要请求体”的接口发送空 JSON（{}）时，
    客户端偶尔收到 WinError 10053 / 10054（连接被中止 / 重置）。
    而无请求体、或向真正读取请求体的接口（如 /api/auth/login）发送 {}，则从不复现。

根本原因：
    认证依赖 get_current_user 在未登录时直接抛出 401，应用不会去读请求体。
    此时内核接收缓冲区里还留着客户端发来的 "{}"，uvicorn 关闭连接时，
    操作系统会改用 RST（重置）而不是正常的 FIN（四次挥手），
    客户端可能还没读完响应就收到 RST，于是报 10053 / 10054。

修复思路（只做一件事，不改任何认证逻辑）：
    在请求进入应用前，把“小型 JSON 请求体”完整读出来并缓存，
    再原样回放给下游应用。这样连接关闭时不存在未读数据，会正常挥手；
    而登录、注册等真正需要请求体的接口拿到的仍是同一份 body，行为完全不变。

边界控制（避免引入新问题）：
    - 处理 POST / PUT / PATCH / DELETE（DELETE 带 JSON 请求体且被 404/405
      直接拒绝时同样会留下未读数据，S12.4 第五阶段审查修复补充）；
    - 只处理 Content-Type 含 application/json 的请求；
    - 只处理带 Content-Length 且长度在 1 ~ 64KB 之间的请求
      （上传文件是 multipart，不会被缓冲，不会占用额外内存）；
    - 其它请求一律原样透传。
"""

# 参与缓冲的最大请求体长度：64KB。业务里的 JSON 都很小（问答 1000 字符），
# 超过该长度说明不是普通业务 JSON，直接透传，避免把大请求读进内存。
MAX_JSON_BODY_BYTES = 64 * 1024

_JSON_METHODS = ("POST", "PUT", "PATCH", "DELETE")


class DrainJSONBodyMiddleware:
    """纯 ASGI 中间件：预先读取小型 JSON 请求体并回放给下游。"""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        # 非 HTTP 请求（例如 WebSocket）直接透传
        if scope.get("type") != "http" or scope.get("method") not in _JSON_METHODS:
            return await self.app(scope, receive, send)

        headers = dict(scope.get("headers") or [])
        content_type = headers.get(b"content-type", b"").decode("latin-1").lower()
        if "application/json" not in content_type:
            return await self.app(scope, receive, send)

        raw_length = headers.get(b"content-length")
        if raw_length is None:
            return await self.app(scope, receive, send)
        try:
            length = int(raw_length)
        except ValueError:
            return await self.app(scope, receive, send)
        if length <= 0 or length > MAX_JSON_BODY_BYTES:
            return await self.app(scope, receive, send)

        # 读完请求体（客户端可能分多段发送，所以要循环直到 more_body 为 False）
        parts = []
        disconnected = False
        while True:
            message = await receive()
            if message["type"] == "http.disconnect":
                disconnected = True
                break
            parts.append(message.get("body", b""))
            if not message.get("more_body", False):
                break
        body = b"".join(parts)

        state = {"sent": False}

        async def replay():
            """把缓存下来的请求体按 ASGI 协议回放给下游，只回放一次。"""
            if disconnected:
                return {"type": "http.disconnect"}
            if not state["sent"]:
                state["sent"] = True
                return {"type": "http.request", "body": body, "more_body": False}
            return {"type": "http.disconnect"}

        await self.app(scope, replay, send)
