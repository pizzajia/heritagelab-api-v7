"""Personal provider routes. Never forward provider response bodies or follow redirects."""
from contextvars import ContextVar
import json
import re
from urllib.error import HTTPError, URLError
from urllib.request import Request, HTTPRedirectHandler, build_opener
from urllib.parse import urlsplit
from backend import config

ROUTES = {"chat": "deepseek", "image": "ark", "vision": "ark"}
HOSTS = {"deepseek": "api.deepseek.com", "ark": "ark.cn-beijing.volces.com"}
MESSAGES = {
    "balance": "账户余额不足，请到服务商官网充值。",
    "auth": "密钥无效或已失效，请更换密钥。",
    "permission": "服务或模型未开通，或当前密钥无权访问。",
    "rate": "请求频率超限，请稍后再试。",
    "service": "服务暂时不可用，请稍后再试。",
    "request": "请求未通过，请检查模型及输入内容。",
}
state = ContextVar("personal_provider_result", default=None)


class Scope:
    """One mutable result per ASGI request, shared with its worker threads."""
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        token = state.set({})
        try:
            await self.app(scope, receive, send)
        finally:
            state.reset(token)


def models():
    from backend.services import papercut_vision
    return {"chat": config.DEEPSEEK_MODEL, "image": config.ARK_IMAGE_MODEL,
            "vision": papercut_vision.model_name()}


def classify(provider, status, code):
    if (provider == "deepseek" and status == 402 or
            provider == "ark" and status == 403 and code == "OperationDenied.ServiceOverdue"):
        return "balance"
    return {401:"auth", 403:"permission", 404:"permission", 429:"rate",
            400:"request", 422:"request"}.get(status, "service")


def report(provider, kind):
    result = state.get()
    if result is not None:
        result.update(provider=provider, kind=kind)


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def secure_open(request, timeout):
    url = urlsplit(request.full_url)
    provider = next((p for p, host in HOSTS.items() if host == url.netloc), None)
    if url.scheme != "https" or not provider:
        raise URLError("Invalid provider")
    try:
        return build_opener(NoRedirect).open(request, timeout=timeout)
    except HTTPError as exc:
        try:
            code = json.loads(exc.read(65536)).get("error", {}).get("code")
        except (ValueError, AttributeError, OSError):
            code = None
        finally:
            exc.close()
        report(provider, classify(provider, exc.code, code))
        # Preserve only the error identifier used by existing quota settlement.
        from io import BytesIO
        if not isinstance(code, str) or code in request.get_header("Authorization", "") or not re.fullmatch(r"[a-zA-Z0-9_.-]{1,100}", code):
            code = ""
        raw = json.dumps({"error": {"code": code}}).encode()
        raise HTTPError(request.full_url, exc.code, "Provider error", {}, BytesIO(raw)) from None
    except OSError:
        report(provider, "service")
        raise


def probe(provider, key):
    path = "/user/balance" if provider == "deepseek" else "/api/v3/models"
    req = Request("https://" + HOSTS[provider] + path, headers={"Authorization":"Bearer " + key})
    with secure_open(req, 7) as response:
        data = json.loads(response.read(1048576))
    if provider == "ark":
        if not isinstance(data.get("data"), list):
            raise ValueError()
        return {"message": "模型列表可访问，余额及具体模型权限请在火山引擎确认。"}
    if data.get("is_available") is False:
        report(provider, "balance")
        raise ValueError()
    if data.get("is_available") is not True:
        raise ValueError()
    amounts = []
    for entry in data.get("balance_infos", []):
        value = str(entry.get("total_balance"))
        if entry.get("currency") in ("CNY","USD") and re.fullmatch(r"\d{1,16}(\.\d{1,12})?", value):
            amounts.append(value + " " + entry["currency"])
    return {"message": "余额可用 " + " / ".join(amounts)}
