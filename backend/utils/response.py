"""统一 API 响应工具。

全站接口都返回同一个 JSON 结构（计划书 4.5、6.4、6.5）：

    成功：{"code": 0, "message": "success", "data": {...}}
    失败：{"code": 40101, "message": "请先登录后继续操作。", "data": null}

为什么要统一？
1. 前端 api.js 只需要写一套判断逻辑（看 code 是否为 0）；
2. 不会出现有的接口返回 {status: "error"}、有的返回 {error: "..."} 这种混乱；
3. 错误码集中管理，前端可以按 code 显示中文提示；
4. 避免每个接口重复写 JSONResponse 和状态码。

安全要求：
message 只能是写好的中文提示，禁止把异常原文、堆栈、文件路径、
密码、会话令牌、API Key 放进响应里。
"""
from typing import Any, Optional

from fastapi.responses import JSONResponse

from backend.utils.error_codes import ERROR_CODES, INTERNAL_ERROR_CODE, ErrorInfo, get_error


def ok(data: Any = None, message: str = "success", status_code: int = 200) -> JSONResponse:
    """成功响应。

    参数：
        data        ：业务数据，可以是字典、列表或 None；
        message     ：提示文字，默认 "success"（可改成中文）；
        status_code ：HTTP 状态码，默认 200。
    """
    return JSONResponse(
        status_code=status_code,
        content={"code": 0, "message": message, "data": data},
    )


def fail(error_code: int,
         message: Optional[str] = None,
         data: Any = None) -> JSONResponse:
    """失败响应。

    参数：
        error_code：业务错误码，例如 40101；
        message   ：自定义中文提示（仅对“普通业务错误”生效）；
        data      ：错误时仍需返回的业务数据，例如剩余额度
                    {"remaining_chat": 0, "remaining_image": 3}。

    两条安全规则（S3 修正）：
    1. 传 0（成功码）或未登记的错误码时，不允许“假装成功”，
       一律按 50001 内部错误返回；
    2. 50001 属于内部错误，调用方传入的 message / data 会被忽略，
       防止把异常原文、数据库路径、密码、令牌、调试信息返回给客户端。
    """
    # 规则 1：0 是成功码，未登记的码不可信 —— 都按内部错误处理
    if error_code == 0 or error_code not in ERROR_CODES:
        return _internal_error()

    error: ErrorInfo = ERROR_CODES[error_code]

    # 规则 2：内部错误不采纳调用方的自定义提示与数据
    if error.code == INTERNAL_ERROR_CODE:
        return _internal_error()

    from backend.services.ai_gateway import state, MESSAGES
    issue = state.get()
    if issue:
        data = dict(data or {}, ai_issue=dict(issue))
        label = "DeepSeek" if issue["provider"] == "deepseek" else "火山方舟"
        message = label + " · " + MESSAGES[issue["kind"]] + " 未使用平台免费额度。"
    # 普通业务错误：允许自定义中文提示，也允许携带业务数据
    return JSONResponse(
        status_code=error.http_status,
        content={
            "code": error.code,
            "message": message if message is not None else error.message,
            "data": data,
        },
    )


def _internal_error() -> JSONResponse:
    """内部错误的统一安全响应：固定文案、固定状态码、不带任何数据。"""
    error = get_error(INTERNAL_ERROR_CODE)
    return JSONResponse(
        status_code=error.http_status,
        content={"code": error.code, "message": error.message, "data": None},
    )


def apply_private_cache_headers(response, vary_cookie: bool = False):
    """为可能包含私人数据的响应添加禁止缓存响应头（S12.3.1）。

    - Cache-Control: private, no-store, max-age=0
    - Pragma: no-cache
    - vary_cookie=True 时补充 Vary: Cookie（保留已有 Vary 值，不覆盖其他响应头）
    """
    response.headers["Cache-Control"] = "private, no-store, max-age=0"
    response.headers["Pragma"] = "no-cache"
    if vary_cookie:
        existing = response.headers.get("Vary")
        if existing:
            parts = [part.strip() for part in existing.split(",") if part.strip()]
            if "cookie" not in [part.lower() for part in parts]:
                response.headers["Vary"] = existing + ", Cookie"
        else:
            response.headers["Vary"] = "Cookie"
    return response
