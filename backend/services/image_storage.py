"""AI 生成图片的本地存储与安全校验（S11）。

职责：
1. 校验上游返回的图片（格式、尺寸、像素总量、能否解码）；
2. 统一转成 PNG，使用随机文件名写入 uploads/generated/YYYYMM/，绝不覆盖已有文件；
3. 提供“受保护图片”的路径解析（防止路径穿越）；
4. 支持从官方临时 URL 安全下载图片（只允许 https、限制大小、拒绝内网地址）。

为什么生成图片不放在 /static 下？
/static 是无鉴权的静态目录，任何人猜到文件名就能访问。
生成图片属于用户私人内容，必须经过登录与归属校验，因此改由 /api/images/{id} 读取。
"""
import hashlib
import ipaddress
import socket
import urllib.error
import urllib.parse
import urllib.request
import uuid
from io import BytesIO
from pathlib import Path

from PIL import Image, UnidentifiedImageError

from backend import config
from backend.utils import time_utils

# 单张图片允许的最大字节数（上游 base64/下载均适用）
MAX_IMAGE_BYTES = 15 * 1024 * 1024
# 转成 PNG 后的最大字节数
MAX_OUTPUT_BYTES = 20 * 1024 * 1024
# 像素总量上下限：官方出图约 400 万像素，这里留出合理余量
MIN_PIXELS = 256 * 256
MAX_PIXELS = 6000 * 6000
# 宽高最小边长
MIN_SIDE = 64

# 允许的上游图片格式（官方出图为 png / jpeg）
ALLOWED_FORMATS = frozenset({"PNG", "JPEG", "WEBP"})

# 生成图片子目录（相对 uploads/）
GENERATED_DIR = "generated"


class StorageError(Exception):
    """图片校验或保存失败。

    reason 取值：format（格式不支持）、decode（无法解码）、size（尺寸/大小不合规）、
                 io（写文件失败）、path（路径不安全）。
    """

    def __init__(self, message, reason="format"):
        super().__init__(message)
        self.reason = reason


def uploads_root():
    """每次调用时读取 config.UPLOADS_DIR，测试可以指向临时目录。"""
    return Path(config.UPLOADS_DIR)


def generated_root():
    return uploads_root() / GENERATED_DIR


def resolve_generated_path(rel_path):
    """把数据库里的相对路径转成绝对路径，并确认它确实位于 uploads/generated 下。

    rel_path 形如 generated/202612/xxxx.png；任何 ..、绝对路径、反斜杠都会被拒绝。
    """
    text = str(rel_path or "").strip()
    if not text or "\\" in text or ":" in text or "\x00" in text:
        raise StorageError("图片路径不合法", reason="path")
    parts = text.split("/")
    if any(part in ("", ".", "..") for part in parts):
        raise StorageError("图片路径不合法", reason="path")
    if not text.startswith(GENERATED_DIR + "/"):
        raise StorageError("图片不属于生成目录", reason="path")

    root = uploads_root().resolve()
    target = (root / text).resolve()
    if root not in target.parents:
        raise StorageError("图片路径越界", reason="path")
    return target


def _check_image_size(width, height):
    if width < MIN_SIDE or height < MIN_SIDE:
        raise StorageError("图片尺寸过小，无法保存", reason="size")
    if width * height < MIN_PIXELS:
        raise StorageError("图片像素总量过小，无法保存", reason="size")
    if width * height > MAX_PIXELS:
        raise StorageError("图片像素总量过大，无法保存", reason="size")


def normalize_to_png(raw):
    """校验并统一转成 PNG 字节，返回 (png_bytes, width, height)。"""
    if not raw:
        raise StorageError("图片内容为空", reason="decode")
    if len(raw) > MAX_IMAGE_BYTES:
        raise StorageError("图片文件过大", reason="size")

    try:
        probe = Image.open(BytesIO(raw))
    except (UnidentifiedImageError, OSError, ValueError):
        raise StorageError("图片无法解码", reason="decode")
    if (probe.format or "").upper() not in ALLOWED_FORMATS:
        raise StorageError("图片格式不支持", reason="format")

    # 先看文件头里的宽高，避免解压炸弹
    _check_image_size(*probe.size)
    try:
        probe.load()
    except (OSError, ValueError):
        raise StorageError("图片数据不完整", reason="decode")

    image = probe
    if image.mode not in ("RGB", "RGBA"):
        image = image.convert("RGB")

    buffer = BytesIO()
    try:
        image.save(buffer, format="PNG", optimize=True)
    except (OSError, ValueError):
        raise StorageError("图片转存失败", reason="io")
    data = buffer.getvalue()
    if len(data) > MAX_OUTPUT_BYTES:
        raise StorageError("图片转存后仍然过大", reason="size")
    return data, image.size[0], image.size[1]


def save_generated_png(png_bytes, moment=None):
    """把 PNG 字节写入 uploads/generated/YYYYMM/随机名.png。

    使用 "xb"（独占创建）打开文件：同名文件已存在时会失败而不是覆盖，
    失败后换一个随机名重试，最多 5 次。
    """
    base = time_utils.now_cn(moment)
    month = base.strftime("%Y%m")
    folder = generated_root() / month
    try:
        folder.mkdir(parents=True, exist_ok=True)
    except OSError:
        raise StorageError("图片目录创建失败", reason="io")

    for _ in range(5):
        name = uuid.uuid4().hex + ".png"
        target = folder / name
        try:
            with open(target, "xb") as handle:
                handle.write(png_bytes)
            break
        except FileExistsError:
            continue
        except OSError:
            raise StorageError("图片写入失败", reason="io")
    else:
        raise StorageError("图片写入失败", reason="io")

    return {
        "filename": name,
        "stored_name": name,
        "path": "%s/%s/%s" % (GENERATED_DIR, month, name),
        "size": len(png_bytes),
        "mime_type": "image/png",
        "sha256": hashlib.sha256(png_bytes).hexdigest(),
    }


def store_image(raw, moment=None):
    """校验 + 转 PNG + 落盘，返回可直接写入 file_record 的字段。"""
    png_bytes, width, height = normalize_to_png(raw)
    info = save_generated_png(png_bytes, moment=moment)
    info["width"] = width
    info["height"] = height
    return info


# ---------- 从官方临时 URL 下载 ----------

class _SafeRedirectHandler(urllib.request.HTTPRedirectHandler):
    """限制重定向目标：仍然必须是 https 公网地址。"""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        _check_public_url(newurl)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _check_public_url(url):
    parsed = urllib.parse.urlparse(url)
    if parsed.scheme != "https" or not parsed.hostname:
        raise urllib.error.URLError("只允许下载 https 图片")
    host = parsed.hostname
    try:
        addresses = socket.getaddrinfo(host, parsed.port or 443, proto=socket.IPPROTO_TCP)
    except OSError:
        raise urllib.error.URLError("图片域名无法解析")
    for info in addresses:
        try:
            ip = ipaddress.ip_address(info[4][0])
        except ValueError:
            raise urllib.error.URLError("图片地址无法识别，已拒绝下载")
        if (ip.is_private or ip.is_loopback or ip.is_link_local
                or ip.is_reserved or ip.is_multicast or ip.is_unspecified):
            raise urllib.error.URLError("图片地址指向内网，已拒绝下载")


def fetch_image_url(url, timeout=30):
    """安全下载上游临时图片，返回 bytes（最多 MAX_IMAGE_BYTES）。"""
    text = (url or "").strip()
    if not text:
        raise StorageError("上游没有返回图片地址", reason="decode")
    try:
        _check_public_url(text)
    except (ValueError, OSError) as exc:
        raise StorageError("Invalid image URL", reason="io") from exc
    opener = urllib.request.build_opener(_SafeRedirectHandler)
    request = urllib.request.Request(text, method="GET", headers={
        "Accept": "image/png,image/jpeg,image/webp,*/*;q=0.8",
    })
    try:
        with opener.open(request, timeout=timeout) as response:
            data = response.read(MAX_IMAGE_BYTES + 1)
    except (urllib.error.URLError, OSError, ValueError):
        raise StorageError("图片下载失败", reason="io")
    if len(data) > MAX_IMAGE_BYTES:
        raise StorageError("图片文件过大", reason="size")
    if not data:
        raise StorageError("下载到的图片为空", reason="decode")
    return data
