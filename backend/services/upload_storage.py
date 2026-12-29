"""用户上传图片的校验、重编码与私有临时目录存储（S12.1）。

职责：
1. 校验上传内容：大小上限（5MB）、扩展名、MIME、Pillow 真实解码、像素上限、单帧；
2. 按 EXIF 方向摆正图片，重新编码保存（同时去除 EXIF/位置等元数据）；
3. 使用随机文件名写入 uploads/temporary/（独占创建，绝不覆盖已有文件）；
4. 解析临时文件路径时防止路径穿越；
5. 对原始文件名做安全清洗，只作为展示信息使用。

为什么放在 uploads/temporary/ 而不是 uploads/works/？
- uploads/works/ 公开挂载在 /static 下，未发布的图片必须保持私有；
- uploads/temporary/ 不挂载到 /static，只能经 /api/uploads/{file_id} 校验登录与归属后读取。
"""
import hashlib
import re
import uuid
from io import BytesIO
from pathlib import Path

from PIL import Image, ImageOps, UnidentifiedImageError

from backend import config

# 单张图片上限：5 × 1024 × 1024 字节
MAX_UPLOAD_BYTES = 5 * 1024 * 1024
# 像素上限：避免超大像素图片解码时耗尽服务器内存（约 2500 万像素）
MAX_UPLOAD_PIXELS = 25_000_000
# 最小边长（像素）
MIN_UPLOAD_SIDE = 16

# 临时图片子目录（相对 uploads/），不公开挂载
TEMPORARY_DIR = "temporary"

# 扩展名 -> Pillow 格式
EXTENSION_FORMATS = {
    ".jpg": "JPEG",
    ".jpeg": "JPEG",
    ".png": "PNG",
    ".webp": "WEBP",
}
# Pillow 格式 -> (规范扩展名, MIME)
FORMAT_INFO = {
    "JPEG": (".jpg", "image/jpeg"),
    "PNG": (".png", "image/png"),
    "WEBP": (".webp", "image/webp"),
}
# 允许的 MIME（与真实格式一一对应）
MIME_FORMATS = {
    "image/jpeg": "JPEG",
    "image/png": "PNG",
    "image/webp": "WEBP",
}
# 重新编码质量
JPEG_QUALITY = 90
WEBP_QUALITY = 90


class UploadStorageError(Exception):
    """上传图片校验或落盘失败。

    reason 取值：
      size    —— 文件过大 / 像素过多 / 尺寸过小
      format  —— 扩展名、MIME 或真实格式不支持 / 不一致
      decode  —— 文件为空、损坏、无法解码、多帧图片
      io      —— 保存或删除文件失败
      path    —— 数据库中的路径不安全
    """

    def __init__(self, message, reason="format"):
        super().__init__(message)
        self.reason = reason


def uploads_root():
    """每次调用时读取 config.UPLOADS_DIR，测试可指向临时目录。"""
    return Path(config.UPLOADS_DIR)


def temporary_root():
    return uploads_root() / TEMPORARY_DIR


def resolve_temporary_path(rel_path):
    """把数据库里的相对路径解析成绝对路径，并确认它位于 uploads/temporary 下。"""
    text = str(rel_path or "").strip()
    if not text or "\\" in text or ":" in text or "\x00" in text:
        raise UploadStorageError("图片路径不合法", reason="path")
    parts = text.split("/")
    if any(part in ("", ".", "..") for part in parts):
        raise UploadStorageError("图片路径不合法", reason="path")
    if not text.startswith(TEMPORARY_DIR + "/"):
        raise UploadStorageError("图片不在临时上传目录中", reason="path")
    root = uploads_root().resolve()
    target = (root / text).resolve()
    if root not in target.parents:
        raise UploadStorageError("图片路径越界", reason="path")
    return target


_SAFE_NAME_RE = re.compile(r"[^\w\u4e00-\u9fff.\-]+", re.UNICODE)


def sanitize_display_name(filename, fallback_ext=".png"):
    """清洗原始文件名，仅用于展示。

    - 去掉目录部分（兼容 / 和 \\）；
    - 去掉控制字符与特殊符号，只保留中英文、数字、下划线、点、短横线；
    - 限制长度；空文件名回退为 image<ext>。
    """
    raw = str(filename or "").replace("\\", "/").split("/")[-1]
    raw = "".join(ch for ch in raw if ch.isprintable() and ch not in "\x00\r\n\t")
    raw = _SAFE_NAME_RE.sub("_", raw).strip()
    if raw in ("", ".", ".."):
        raw = "image" + fallback_ext
    elif raw.startswith("."):
        # 例如 ".png" 这种只有扩展名的隐藏文件名：补成 image.png
        rest = raw.lstrip(".")
        if ("." + rest.lower()) in EXTENSION_FORMATS and "/" not in rest:
            raw = "image." + rest
        else:
            raw = "image" + fallback_ext
    elif "." not in raw:
        raw = raw + fallback_ext
    if len(raw) > 80:
        stem, dot, ext = raw.rpartition(".")
        if dot and len(ext) <= 8:
            raw = stem[:80 - len(ext) - 1] + "." + ext
        else:
            raw = raw[:80]
    return raw


def _open_and_check(raw, filename, content_type):
    """校验扩展名、MIME 与真实格式一致，并检查帧数/像素；返回 (format, image)。"""
    if not raw:
        raise UploadStorageError("图片文件为空", reason="decode")

    display_name = str(filename or "")
    ext = ("." + display_name.rsplit(".", 1)[1].lower()) if "." in display_name else ""
    expected_format = EXTENSION_FORMATS.get(ext)
    if expected_format is None:
        raise UploadStorageError("只支持 JPG、JPEG、PNG、WebP 格式的图片", reason="format")

    declared = (content_type or "").split(";")[0].strip().lower()
    declared_format = MIME_FORMATS.get(declared)
    if declared_format is None or declared_format != expected_format:
        raise UploadStorageError("文件类型与扩展名不一致，或不是受支持的图片类型", reason="format")

    try:
        probe = Image.open(BytesIO(raw))
    except (UnidentifiedImageError, OSError, ValueError):
        raise UploadStorageError("图片已损坏或无法识别", reason="decode")
    except Image.DecompressionBombError:
        raise UploadStorageError("图片像素过多，请压缩后再上传", reason="size")

    real_format = (probe.format or "").upper()
    if real_format not in FORMAT_INFO:
        raise UploadStorageError("只支持 JPG、PNG、WebP 静态图片", reason="format")
    if real_format != expected_format:
        raise UploadStorageError("图片真实格式与扩展名或文件类型不一致", reason="format")

    # 多帧 / 动画图片（如动态 WebP）：一期只接收静态图片
    if getattr(probe, "is_animated", False) or int(getattr(probe, "n_frames", 1) or 1) > 1:
        raise UploadStorageError("暂不支持多帧或动画图片，请上传静态图片", reason="decode")

    width, height = probe.size
    if width < MIN_UPLOAD_SIDE or height < MIN_UPLOAD_SIDE:
        raise UploadStorageError("图片尺寸过小（至少 %d×%d 像素）" % (MIN_UPLOAD_SIDE, MIN_UPLOAD_SIDE),
                                 reason="size")
    if width * height > MAX_UPLOAD_PIXELS:
        raise UploadStorageError("图片像素过多，请压缩后再上传", reason="size")
    return real_format, probe


def validate_and_normalize(raw, filename, content_type):
    """校验并重新编码图片，返回规范化后的结果字典。

    返回：{data, ext, mime_type, format, width, height, display_name, size, sha256}
    - 手机照片按 EXIF Orientation 摆正；
    - 重新编码为新图片对象，不携带原 EXIF/GPS 等元数据。
    """
    if not raw:
        raise UploadStorageError("图片文件为空", reason="decode")
    if len(raw) > MAX_UPLOAD_BYTES:
        raise UploadStorageError("图片超过 5MB 大小限制", reason="size")

    real_format, probe = _open_and_check(raw, filename, content_type)
    try:
        # 按 EXIF 方向旋转/翻转（去掉方向标记后再重新编码）
        image = ImageOps.exif_transpose(probe)
        if image is None:
            image = probe
        image.load()
    except Image.DecompressionBombError:
        raise UploadStorageError("图片像素过多，请压缩后再上传", reason="size")
    except (OSError, ValueError):
        raise UploadStorageError("图片已损坏或不完整", reason="decode")

    ext, mime_type = FORMAT_INFO[real_format]
    if real_format == "JPEG":
        if image.mode not in ("RGB", "L"):
            image = image.convert("RGB")
    elif real_format == "PNG":
        if image.mode not in ("RGB", "RGBA", "L", "LA"):
            image = image.convert("RGBA")
    elif real_format == "WEBP":
        if image.mode not in ("RGB", "RGBA"):
            image = image.convert("RGBA" if "A" in image.getbands() else "RGB")

    # 新建空白图片再粘贴：保证不携带任何 EXIF / ICC / 注释等元数据
    clean = Image.new(image.mode, image.size)
    clean.paste(image)

    buffer = BytesIO()
    try:
        if real_format == "JPEG":
            clean.save(buffer, format="JPEG", quality=JPEG_QUALITY, optimize=True)
        elif real_format == "PNG":
            clean.save(buffer, format="PNG", optimize=True)
        else:
            clean.save(buffer, format="WEBP", quality=WEBP_QUALITY)
    except (OSError, ValueError):
        raise UploadStorageError("图片处理失败，请更换图片后重试", reason="io")

    data = buffer.getvalue()
    if len(data) > MAX_UPLOAD_BYTES:
        raise UploadStorageError("图片处理后的文件仍超过 5MB，请压缩后再上传", reason="size")

    width, height = clean.size
    return {
        "data": data,
        "ext": ext,
        "mime_type": mime_type,
        "format": real_format,
        "width": width,
        "height": height,
        "display_name": sanitize_display_name(filename, fallback_ext=ext),
        "size": len(data),
        "sha256": hashlib.sha256(data).hexdigest(),
    }


def save_temporary(data, ext, mime_type=None):
    """把规范化后的图片字节写入 uploads/temporary/ 下的随机文件名。

    使用 "xb" 独占创建，重名自动换名重试；返回可直接写入 file_record 的字段。
    """
    folder = temporary_root()
    try:
        folder.mkdir(parents=True, exist_ok=True)
    except OSError:
        raise UploadStorageError("上传目录创建失败", reason="io")

    for _ in range(5):
        name = uuid.uuid4().hex + ext
        target = folder / name
        try:
            with open(target, "xb") as handle:
                handle.write(data)
            break
        except FileExistsError:
            continue
        except OSError:
            raise UploadStorageError("图片保存失败，请稍后重试", reason="io")
    else:
        raise UploadStorageError("图片保存失败，请稍后重试", reason="io")

    return {
        "filename": name,
        "stored_name": name,
        "path": "%s/%s" % (TEMPORARY_DIR, name),
        "size": len(data),
        "mime_type": mime_type or FORMAT_INFO[EXTENSION_FORMATS.get(ext, "PNG")][1],
        "sha256": hashlib.sha256(data).hexdigest(),
    }


def delete_temporary_file(rel_path):
    """删除临时目录中的文件；路径不合法或文件不存在时返回 False（不抛异常）。"""
    try:
        target = resolve_temporary_path(rel_path)
    except UploadStorageError:
        return False
    try:
        target.unlink()
        return True
    except FileNotFoundError:
        return False
    except OSError:
        return False
