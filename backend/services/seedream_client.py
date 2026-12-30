"""火山引擎豆包 Seedream 图片生成适配器（S11）。

只做一件事：把“提示词 + 尺寸”变成“一张图片的数据或下载地址”，失败时抛出明确异常。

官方文档复核结果（2026-12-16 再次查阅火山方舟官方文档：图片生成 API、图片生成教程、
Seedream 5.0 系列教程，URL 见 docs/S11.2_独立审查问题修复与验收报告.md 第六节）：
- 请求地址：POST https://ark.cn-beijing.volces.com/api/v3/images/generations
- 鉴权：Authorization: Bearer <ARK_API_KEY>，需先在方舟控制台开通对应模型服务。
- model 支持直接填 Model ID（开通后即可用）；Endpoint ID 为可选方式（用于限流/计费等高级能力）。
- 当前教程模型表：Seedream-5.5 doubao-seedream-5-5-261028、5.0-pro
  doubao-seedream-5-0-pro-260628、5.0-flash doubao-seedream-5-0-flash-260915、
  4.0 doubao-seedream-4-0-260415（兼容 doubao-seedream-4-0-20260415）。
  本项目另外兼容的 4-5-251128、4-0-250828 未出现在当前教程表，属于历史校准标识，待核实。
- 5.0 pro/flash 分辨率档位：1K / 1.5K / 2K；也可传“宽x高”，总像素范围
  [1280x720, 2048x2048x1.1025]（约 921600–4624220），宽高比 [1/16, 16]。
  本项目采用的 2048x2048、2368x1776、1776x2368 均在官方约束范围内；
  它们是否为官方“推荐示例值”未在当前文档中查到，按待核实标注。
- 输出格式：5.0 pro/flash 支持 png / jpeg（本项目显式传 png）。
- 返回：response_format 可选 url / b64_json（官方默认 url；本项目显式传 b64_json）。
- 水印：watermark 布尔值；true 时在右下角添加“AI 生成”水印（官方示例传 true）。
- 错误码：400 MissingParameter / InvalidParameter / SensitiveContentDetected，
  401 AuthenticationError，403 OperationDenied.* 等；其余按 HTTP 状态分类。

设计原则：
1. 只用标准库 urllib，不引入官方 SDK，便于初学者理解和离线测试；
2. 所有网络调用都集中在 generate()，测试时整体替换该函数即可，不会发真实请求；
3. 异常信息不含 API Key、请求体或上游完整响应。
"""
import base64
import json
import re
import socket
import urllib.error
import urllib.request

from backend import config

# 官方接口路径（base_url 已包含 /api/v3）
IMAGES_PATH = "/images/generations"

# 上游错误码白名单：只允许常见安全字符与有限长度，防止上游正文/换行进入诊断日志
_SAFE_CODE_RE = re.compile(r"^[A-Za-z0-9_.:-]{1,64}$")

# 允许请求的返回格式（官方文档：url / b64_json）
RESPONSE_FORMATS = ("b64_json", "url")

# 画面比例的中文说明（会同时写进提示词，官方“方式 1”允许用自然语言描述比例）
ASPECT_LABELS = {"1:1": "方形", "4:3": "横版", "3:4": "竖版"}

# 已按官方文档校准的模型参数。
# aspects 中的像素值均来自官方文档的推荐值或推荐区间内的常见值：
# - 5.0 pro/flash：官方推荐 2K 档 2048x2048、2368x1776、1776x2368；
# - 4.5/4.0：官方推荐 2048x2048、2304x1728、1728x2304；
# - 5.5：总像素 [921600, 8294400]，上面 2048 档三个比例都在范围内。
MODEL_SPECS = {
    "doubao-seedream-5-5-261028": {
        "aspects": {"1:1": "2048x2048", "4:3": "2368x1776", "3:4": "1776x2368"},
        "pixel_range": (921600, 8294400),
        "output_formats": ("png", "jpeg"),
    },
    "doubao-seedream-5-0-pro-260628": {
        "aspects": {"1:1": "2048x2048", "4:3": "2368x1776", "3:4": "1776x2368"},
        "pixel_range": (921600, 4624220),
        "output_formats": ("png", "jpeg"),
    },
    "doubao-seedream-5-0-flash-260915": {
        "aspects": {"1:1": "2048x2048", "4:3": "2368x1776", "3:4": "1776x2368"},
        "pixel_range": (921600, 4624220),
        "output_formats": ("png", "jpeg"),
    },
    "doubao-seedream-4-5-251128": {
        "aspects": {"1:1": "2048x2048", "4:3": "2304x1728", "3:4": "1728x2304"},
        "pixel_range": (921600, 16777216),
        "output_formats": ("jpeg",),
    },
    "doubao-seedream-4-0-250828": {
        "aspects": {"1:1": "2048x2048", "4:3": "2304x1728", "3:4": "1728x2304"},
        "pixel_range": (921600, 16777216),
        "output_formats": ("jpeg",),
    },
}

SUPPORTED_MODELS = tuple(MODEL_SPECS.keys())


class UpstreamError(Exception):
    """上游调用失败。

    uncertain=True  表示“无法确认是否已经生成/计费”，调用方必须记为 unknown；
    uncertain=False 表示可以确认请求未成功执行（参数错误、鉴权失败、内容拦截等），记为 failed。
    """

    def __init__(self, message, status=None, code="", uncertain=False, sensitive=False):
        super().__init__(message)
        self.status = status
        self.code = code or ""
        self.uncertain = uncertain
        self.sensitive = sensitive

    def diagnostic(self):
        """返回可安全写入日志的诊断信息（不含密钥、提示词、请求体与上游正文）。"""
        status = self.status if isinstance(self.status, int) else None
        return {
            "http_status": status,
            "upstream_code": safe_error_code(self.code),
            "category": diagnose_failure(status, self.code, self.uncertain, self.sensitive),
            "uncertain": bool(self.uncertain),
            "sensitive": bool(self.sensitive),
        }


class UpstreamTimeout(UpstreamError):
    """超时或连接中断：结果未知，必须占用额度且不能自动重试。"""

    def __init__(self, message="图片生成超时，结果暂未返回"):
        super().__init__(message, uncertain=True)


class NotConfigured(UpstreamError):
    """未配置 API Key：不调用上游、不扣额度。"""


def is_configured(api_key=None):
    key = config.ARK_API_KEY if api_key is None else api_key
    return bool(key and str(key).strip())


def describe_missing_config():
    """给维护者看的技术配置提示（不含任何密钥内容，仅用于日志/排查）。"""
    return ("尚未配置火山引擎图片生成密钥：请在项目根目录的 .env 中填写 "
            "ARK_API_KEY，并按需设置 ARK_IMAGE_MODEL，然后重启网站。"
            "配置前不会消耗额度，也不会生成任何图片。")


def user_unavailable_message():
    """给普通用户看的友好提示：不暴露变量名、路径等开发配置信息。"""
    return "AI 图片创作服务尚未开放，请稍后再试；本次未消耗图片创作额度。"


def model_spec(model=None):
    """取当前模型的校准参数；未校准的模型直接报配置错误，避免发送未核实参数。"""
    name = (model or config.ARK_IMAGE_MODEL or "").strip()
    spec = MODEL_SPECS.get(name)
    if spec is None:
        raise UpstreamError(
            "当前配置的图片模型尚未在本项目中校准（%s）。请使用受支持的模型标识：%s"
            % (name or "空", "、".join(SUPPORTED_MODELS)),
            status=None,
        )
    return name, spec


def size_for(aspect, model=None):
    """把画面比例转换成官方文档中的宽高像素值。"""
    key = (aspect or "").strip()
    _name, spec = model_spec(model)
    size = spec["aspects"].get(key)
    if not size:
        raise UpstreamError("不支持的画面比例：%s" % (key or "空"))
    return size


def check_size(size, model=None):
    """校验“宽x高”是否满足当前模型的官方约束（总像素与宽高比）。"""
    _name, spec = model_spec(model)
    text = (size or "").strip().lower().replace("×", "x")
    try:
        width_text, height_text = text.split("x")
        width, height = int(width_text), int(height_text)
    except (ValueError, AttributeError):
        raise UpstreamError("图片尺寸格式不正确，应为“宽x高”，例如 2048x2048")
    low, high = spec["pixel_range"]
    total = width * height
    if width <= 0 or height <= 0 or not (low <= total <= high):
        raise UpstreamError("图片尺寸超出当前模型允许的总像素范围")
    if width / height < 1 / 16 or width / height > 16:
        raise UpstreamError("图片宽高比超出当前模型允许范围")
    return "%dx%d" % (width, height)


def build_request(prompt, size, model=None, response_format=None, watermark=None):
    """构造官方请求体：只包含已核实存在的字段。"""
    name, spec = model_spec(model)
    fmt = (response_format or config.ARK_IMAGE_RESPONSE_FORMAT or "b64_json").lower()
    if fmt not in RESPONSE_FORMATS:
        fmt = "b64_json"
    body = {
        "model": name,
        "prompt": prompt,
        "size": size,
        "response_format": fmt,
        "watermark": config.ARK_IMAGE_WATERMARK if watermark is None else bool(watermark),
    }
    # Flash 的单图接口即便传 disabled 也拒绝组图参数 (HTTP 400 InvalidParameter)。
    # 不发送组图字段或工具，保持单图默认行为。
    if "png" in spec["output_formats"]:
        body["output_format"] = "jpeg" if fmt == "url" and "jpeg" in spec["output_formats"] else "png"
    return body


def _error_code(payload):
    """从上游错误响应里取 error.code / error.message，取不到就给空值。"""
    if not isinstance(payload, dict):
        return "", ""
    error = payload.get("error")
    if isinstance(error, dict):
        return str(error.get("code") or ""), str(error.get("message") or "")
    if isinstance(error, str):
        return error, ""
    return "", ""


def _is_sensitive(code):
    text = (code or "").lower()
    return "sensitivecontent" in text or "riskdetection" in text


def _classify_http_error(status, code):
    """按官方错误码/HTTP 状态判断“明确失败”还是“结果未知”。"""
    if status in (400, 401, 403, 404, 408, 409, 422, 429):
        # 这些错误在官方文档中表示请求未通过校验/鉴权/限流，可确认未执行生成
        return False
    # 5xx 与其它异常状态：无法确认上游是否已经生成，按未知处理
    return True


def safe_error_code(code):
    """只保留白名单内的上游错误码，其他内容一律丢弃，避免把上游正文写进日志。"""
    text = str(code or "").strip()
    if _SAFE_CODE_RE.match(text):
        return text
    return ""


def diagnose_failure(status, code="", uncertain=False, sensitive=False):
    """把上游失败归类为便于排查的非敏感类别。

    只看 HTTP 状态与错误码，不读取错误正文；分类用于日志定位
    “权限 / 额度限流 / 模型 / 请求参数 / 内容审核 / 网络或服务端”等问题。
    """
    text = str(code or "").lower()
    if text in ("accountoverdueerror", "operationdenied.serviceoverdue"):
        return "account_overdue"
    if sensitive or "sensitivecontent" in text or "riskdetection" in text:
        return "content_sensitive"
    if (status == 429 or "ratelimit" in text or "throttl" in text or "quota" in text
            or "toomanyrequests" in text or "insufficient" in text):
        return "quota_or_rate_limit"
    if ("authentication" in text or "unauthorized" in text
            or "invalidapikey" in text or "accesskey" in text):
        return "auth"
    if "model" in text or "endpoint" in text:
        return "model_or_endpoint"
    if ("missingparameter" in text or "invalidparameter" in text
            or "invalid" in text):
        return "request_parameter"
    if status == 401:
        return "auth"
    if status == 403:
        return "permission_or_access"
    if status == 404:
        return "model_or_endpoint"
    if status in (400, 408, 409, 422):
        return "request_parameter"
    if isinstance(status, int) and status >= 500:
        return "upstream_server"
    if status is None and uncertain:
        return "timeout_or_network"
    if uncertain:
        return "unknown_response"
    return "other"


def _read_limited(response, limit=1024):
    try:
        return response.read(limit).decode("utf-8", "replace")
    except Exception:
        return ""


def parse_response(payload):
    """解析官方非流式响应。

    返回 {"image": {"b64_json"|"url": ...}, "model": ..., "usage": ...}。
    单张图片生成失败时，data[0].error 会被识别为明确失败。
    """
    if not isinstance(payload, dict):
        raise UpstreamError("上游返回结构异常", uncertain=True)
    usage = payload.get("usage") if isinstance(payload.get("usage"), dict) else {}
    data = payload.get("data")
    if not isinstance(data, list) or not data:
        code, message = _error_code(payload)
        raise UpstreamError(
            "上游未返回图片：%s" % (message or code or "未知原因"),
            code=code, uncertain=True, sensitive=_is_sensitive(code))

    item = data[0]
    if not isinstance(item, dict):
        raise UpstreamError("上游图片数据结构异常", uncertain=True)
    if item.get("error"):
        error = item["error"] if isinstance(item["error"], dict) else {}
        code = str(error.get("code") or "")
        message = str(error.get("message") or "图片生成失败")
        # 缺少生成量或已生成图片时，不能假定上游没有计费。
        count = usage.get("generated_images")
        raise UpstreamError(message, code=code, uncertain=not (type(count) is int and count == 0),
                            sensitive=_is_sensitive(code))

    b64_json = item.get("b64_json")
    url = item.get("url")
    if b64_json:
        return {"b64_json": b64_json, "url": None,
                "model": payload.get("model"), "usage": usage,
                "size": item.get("size")}
    if url:
        return {"b64_json": None, "url": url,
                "model": payload.get("model"), "usage": usage,
                "size": item.get("size")}
    raise UpstreamError("上游没有返回图片数据", uncertain=True)


def generate(prompt, size, model=None, timeout=None, api_key=None, base_url=None):
    """调用 Seedream 生成接口，返回解析后的图片信息。

    异常：
        NotConfigured    —— 未配置密钥（不扣额度）
        UpstreamTimeout  —— 超时/连接中断（结果未知）
        UpstreamError    —— 其它失败；uncertain 表示结果是否未知
    """
    key = config.ARK_API_KEY if api_key is None else api_key
    if not key or not str(key).strip():
        raise NotConfigured(describe_missing_config())

    checked_size = check_size(size, model)
    body = json.dumps(build_request(prompt, checked_size, model=model),
                      ensure_ascii=False).encode("utf-8")
    base = (base_url or config.ARK_BASE_URL or "").rstrip("/")
    if not base:
        base = "https://ark.cn-beijing.volces.com/api/v3"
    request = urllib.request.Request(base + IMAGES_PATH, data=body, method="POST", headers={
        "Content-Type": "application/json",
        "Accept": "application/json",
        "Authorization": "Bearer " + str(key).strip(),
    })

    seconds = config.ARK_IMAGE_TIMEOUT_SECONDS if timeout is None else timeout
    try:
        if api_key is not None:
            from backend.services.personal import secure_open
            opener = secure_open
        else:
            opener = urllib.request.urlopen
        with opener(request, timeout=seconds) as response:
            raw = response.read().decode("utf-8", "replace")
    except (socket.timeout, TimeoutError):
        raise UpstreamTimeout()
    except urllib.error.HTTPError as exc:
        raw = _read_limited(exc)
        code = ""
        message = ""
        try:
            code, message = _error_code(json.loads(raw))
        except ValueError:
            message = raw.strip()[:120]
        uncertain = _classify_http_error(exc.code, code)
        raise UpstreamError(
            "上游返回 HTTP %s%s" % (exc.code, ("：" + message) if message else ""),
            status=exc.code, code=code, uncertain=uncertain,
            sensitive=_is_sensitive(code))
    except urllib.error.URLError as exc:
        if isinstance(getattr(exc, "reason", None), (socket.timeout, TimeoutError)):
            raise UpstreamTimeout()
        # 连接被重置/中断时无法确认上游是否已经生成
        raise UpstreamTimeout("无法确认图片生成结果（网络中断）")
    except OSError:
        raise UpstreamTimeout("无法确认图片生成结果（连接异常）")

    try:
        payload = json.loads(raw)
    except ValueError:
        raise UpstreamError("上游返回的不是合法 JSON", uncertain=True)
    if isinstance(payload, dict) and payload.get("error") and not payload.get("data"):
        code, message = _error_code(payload)
        raise UpstreamError(
            message or "上游返回错误", status=200, code=code,
            uncertain=_classify_http_error(200, code), sensitive=_is_sensitive(code))
    return parse_response(payload)


def decode_b64(data):
    """把 b64_json 解码为 bytes；格式非法时抛 UpstreamError（明确失败）。"""
    text = (data or "").strip()
    if text.startswith("data:") and "," in text:
        text = text.split(",", 1)[1]
    try:
        return base64.b64decode(text, validate=True)
    except (ValueError, TypeError):
        raise UpstreamError("上游返回的图片数据无法解码")
