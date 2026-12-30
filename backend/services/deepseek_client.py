"""DeepSeek 上游客户端（S10）。

只做一件事：把“一组 messages”变成“一段回答文本”，失败时抛出明确异常。

设计要点（方便测试与安全）：
1. 真实实现只用标准库 urllib，不新增依赖；
2. 所有参数都能由调用方传入，测试可以完全替换本模块的函数，
   不会发出任何真实网络请求；
3. 异常里绝不包含 API Key、请求体或上游原始响应，避免泄漏到日志与页面；
4. 非流式（stream=False），第一次接入保持简单可靠。
"""
import json
import logging
import socket
import urllib.error
import urllib.request

from backend import config

logger = logging.getLogger(__name__)

# 上游地址与路径（DeepSeek 兼容 OpenAI 的 /chat/completions）
COMPLETIONS_PATH = "/chat/completions"


class UpstreamError(Exception):
    """上游调用失败（网络错误、HTTP 错误、返回格式异常）。"""


class UpstreamTimeout(UpstreamError):
    """上游超时：调用方应记为 timeout，而不是 failed。"""


def is_configured(api_key=None):
    """是否已配置密钥。密钥只在这里判断“有没有”，不参与任何输出。"""
    key = config.DEEPSEEK_API_KEY if api_key is None else api_key
    return bool(key and str(key).strip())


def describe_missing_config():
    """给维护者看的技术配置提示（不含任何密钥内容，仅用于日志/排查）。"""
    return ("尚未配置 DeepSeek 密钥：请在项目根目录的 .env 中填写 "
            "DEEPSEEK_API_KEY，然后重启网站。配置前不会消耗额度。")


def user_unavailable_message():
    """给普通用户看的友好提示：不暴露变量名、路径等开发配置信息。"""
    return "AI 问答服务尚未开放，请稍后再试；本次未消耗问答额度。"


def build_request(messages, model=None, max_tokens=None, temperature=0.7, thinking=None):
    """构造请求体：只包含必要的推理参数。

    思考模式：官方默认开启，本项目默认显式关闭（thinking.type = disabled），
    可通过环境变量 DEEPSEEK_THINKING_MODE 调整。
    """
    body = {
        "model": model or config.DEEPSEEK_MODEL,
        "messages": messages,
        "stream": False,
        "temperature": temperature,
        "max_tokens": max_tokens or config.AI_MAX_OUTPUT_TOKENS,
    }
    mode = (thinking or config.DEEPSEEK_THINKING_MODE or "").strip().lower()
    if mode in ("enabled", "disabled"):
        body["thinking"] = {"type": mode}
    return body


def _finish_reason(payload):
    try:
        return payload["choices"][0].get("finish_reason")
    except (KeyError, IndexError, TypeError, AttributeError):
        return None


def parse_reply(payload):
    """从上游 JSON 中取出回答正文；结构异常时抛 UpstreamError。"""
    try:
        choices = payload["choices"]
        content = choices[0]["message"]["content"]
    except (KeyError, IndexError, TypeError):
        raise UpstreamError("上游返回结构异常")
    if not isinstance(content, str) or not content.strip():
        raise UpstreamError("上游返回内容为空")
    return content.strip()


def chat_completions(messages, api_key=None, base_url=None, model=None,
                     timeout=None, max_tokens=None):
    """调用 DeepSeek 的 /chat/completions，返回回答文本。

    异常：
        UpstreamTimeout —— 连接或读取超时
        UpstreamError   —— 其它失败（HTTP 非 200、返回体不可解析等）
    """
    key = config.DEEPSEEK_API_KEY if api_key is None else api_key
    if not key or not str(key).strip():
        raise UpstreamError("未配置密钥")

    base = (base_url or config.DEEPSEEK_BASE_URL).rstrip("/")
    url = base + COMPLETIONS_PATH
    body = json.dumps(build_request(messages, model=model, max_tokens=max_tokens),
                      ensure_ascii=False).encode("utf-8")
    request = urllib.request.Request(url, data=body, method="POST", headers={
        "Content-Type": "application/json",
        "Accept": "application/json",
        "Authorization": "Bearer " + str(key).strip(),
    })

    seconds = config.AI_TIMEOUT_SECONDS if timeout is None else timeout
    try:
        if api_key is not None:
            from backend.services.personal import secure_open
            opener = secure_open
        else:
            opener = urllib.request.urlopen
        with opener(request, timeout=seconds) as response:
            raw = response.read().decode("utf-8", "replace")
    except (socket.timeout, TimeoutError):
        raise UpstreamTimeout("上游调用超时")
    except urllib.error.HTTPError as exc:
        if api_key is None and exc.code in (401, 402, 403):
            from backend.services import contest
            contest.pause("chat")
        # 只保留状态码，不把上游错误正文写进日志或响应
        raise UpstreamError("上游返回 HTTP %s" % exc.code)
    except urllib.error.URLError as exc:
        if isinstance(getattr(exc, "reason", None), (socket.timeout, TimeoutError)):
            raise UpstreamTimeout("上游调用超时")
        raise UpstreamError("无法连接上游服务")
    except OSError:
        raise UpstreamError("上游连接异常")

    try:
        payload = json.loads(raw)
    except ValueError:
        raise UpstreamError("上游返回的不是合法 JSON")
    reply = parse_reply(payload)
    if _finish_reason(payload) == "length":
        # 只提示“可能不完整”，不展示任何内部推理内容
        logger.warning("上游回答达到 max_tokens 上限，可能被截断")
        reply += "\n\n（回答达到长度上限，内容可能不完整。）"
    return reply
