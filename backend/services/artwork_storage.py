"""作品展示副本的文件存储、校验与只读检查（S12.2）。

职责：
- 校验来源图片的字节内容与 file_record 记录一致（大小、SHA-256、真实图片格式）；
- 把来源图片复制为 uploads/works/ 下服务端随机命名的独立展示副本（绝不覆盖已有文件）；
- 解析并限制展示副本路径只能位于 uploads/works/ 内，防止路径跳转；
- 发布失败补偿时只删除“本次请求新建且确认是展示副本路径”的文件；
- 提供只读的孤立展示副本 / 已发布上传原临时文件残留识别（只检查，不删除）。

边界：
- 计划书 v1.4.7 规定第一期孤立文件只能只读识别与预览，禁止直接删除孤立文件；
  因此本模块不提供批量删除、按时间自动删除或启动清理功能。
- 原临时文件的正常删除由作品发布成功后的业务逻辑调用 upload_storage 处理；
  原 AI 生成图片始终保持私有，不在此删除。
"""
import hashlib
import io
import logging
import sqlite3
import uuid
from datetime import datetime
from pathlib import Path

from PIL import Image, UnidentifiedImageError

from backend import config
from backend.db import database

logger = logging.getLogger(__name__)

WORKS_DIR_NAME = "works"
MAX_DISPLAY_BYTES = 25 * 1024 * 1024  # 展示副本读取上限，防止异常超大文件

# 仅允许上传/生成阶段已验证的图片 MIME
MIME_TO_EXT = {
    "image/jpeg": ".jpg",
    "image/png": ".png",
    "image/webp": ".webp",
}
MIME_TO_PIL_FORMAT = {
    "image/jpeg": "JPEG",
    "image/png": "PNG",
    "image/webp": "WEBP",
}


class ArtworkStorageError(Exception):
    """作品展示副本存储或校验失败。reason 用于区分来源校验与写入失败。"""

    def __init__(self, message, reason="io"):
        super().__init__(message)
        self.reason = reason


def works_root():
    """返回展示副本根目录 uploads/works（运行时读取 config，便于测试隔离）。"""
    return Path(config.UPLOADS_DIR) / WORKS_DIR_NAME


def resolve_work_path(rel_path):
    """把数据库中保存的相对路径解析为展示副本绝对路径，严格限制在 uploads/works 内。

    只接受 "works/<单层文件名>" 形式，拒绝绝对路径、反斜杠、..、冒号与多级目录。
    """
    if not isinstance(rel_path, str) or not rel_path:
        raise ArtworkStorageError("作品图片路径不正确", reason="path")
    if "\\" in rel_path or ":" in rel_path or "\x00" in rel_path:
        raise ArtworkStorageError("作品图片路径不正确", reason="path")
    parts = rel_path.split("/")
    if len(parts) != 2 or parts[0] != WORKS_DIR_NAME or not parts[1] or parts[1] in (".", ".."):
        raise ArtworkStorageError("作品图片路径不正确", reason="path")
    root = Path(config.UPLOADS_DIR).resolve()
    works_dir = (root / WORKS_DIR_NAME).resolve()
    target = (root / rel_path).resolve()
    if works_dir not in target.parents or target.parent != works_dir:
        raise ArtworkStorageError("作品图片路径不正确", reason="path")
    return target


def validate_source_bytes(data, mime_type, expected_size, expected_sha256):
    """校验来源图片字节与登记记录一致，且是真实可解码图片。

    返回规范化扩展名（由 MIME 决定）。任何不一致都抛出 ArtworkStorageError。
    """
    if not isinstance(data, (bytes, bytearray)) or not data:
        raise ArtworkStorageError("来源图片文件为空或不可读取", reason="source")
    if len(data) > MAX_DISPLAY_BYTES:
        raise ArtworkStorageError("来源图片文件过大，无法发布", reason="source")
    if mime_type not in MIME_TO_EXT:
        raise ArtworkStorageError("来源图片格式不受支持", reason="source")
    if expected_size is not None and len(data) != expected_size:
        raise ArtworkStorageError("图片文件与登记记录不一致", reason="source")
    actual_sha = hashlib.sha256(data).hexdigest()
    if not expected_sha256 or actual_sha != str(expected_sha256).lower():
        raise ArtworkStorageError("图片文件与登记记录不一致", reason="source")
    # 真实解码校验：防止伪装扩展名/损坏文件被发布为公开展示图
    try:
        with Image.open(io.BytesIO(data)) as img:
            img_format = (img.format or "").upper()
            img.verify()
    except (UnidentifiedImageError, OSError, ValueError):
        raise ArtworkStorageError("图片文件已损坏或格式不正确", reason="source")
    if img_format != MIME_TO_PIL_FORMAT[mime_type]:
        raise ArtworkStorageError("图片格式与登记记录不一致", reason="source")
    return MIME_TO_EXT[mime_type]


def save_works_copy(data, mime_type):
    """把来源图片复制为 uploads/works/ 下新的随机命名展示副本。

    - 使用独占创建模式（xb），绝不覆盖已有文件；
    - 写入失败时只清理本次刚创建的目标文件（当前请求失败补偿）。
    """
    ext = MIME_TO_EXT.get(mime_type)
    if not ext:
        raise ArtworkStorageError("来源图片格式不受支持", reason="source")
    if not data:
        raise ArtworkStorageError("来源图片文件为空或不可读取", reason="source")
    folder = works_root()
    try:
        folder.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        logger.warning("作品展示目录准备失败：%s", exc.__class__.__name__)
        raise ArtworkStorageError("作品展示图片保存失败，请稍后重试", reason="io")
    target = None
    for _ in range(5):
        stored_name = "%s%s" % (uuid.uuid4().hex, ext)
        target = folder / stored_name
        try:
            handle = open(target, "xb")
        except FileExistsError:
            continue
        except OSError as exc:
            logger.warning("作品展示图片创建失败：%s", exc.__class__.__name__)
            raise ArtworkStorageError("作品展示图片保存失败，请稍后重试", reason="io")
        try:
            with handle:
                handle.write(data)
        except OSError as exc:
            # 仅清理本次请求刚创建且未写完的文件
            try:
                target.unlink()
            except OSError:
                pass
            logger.warning("作品展示图片写入失败：%s", exc.__class__.__name__)
            raise ArtworkStorageError("作品展示图片保存失败，请稍后重试", reason="io")
        break
    else:
        raise ArtworkStorageError("作品展示图片保存失败，请稍后重试", reason="io")
    return {
        "stored_name": stored_name,
        "path": "%s/%s" % (WORKS_DIR_NAME, stored_name),
        "size": len(data),
        "mime_type": mime_type,
        "sha256": hashlib.sha256(data).hexdigest(),
    }


def delete_work_file(rel_path):
    """失败补偿专用：只删除本次请求创建的展示副本文件。

    仅接受 uploads/works/<文件> 路径；路径不合法或删除失败返回 False。
    禁止用于通用删除、目录遍历或孤立文件批量清理。
    """
    try:
        target = resolve_work_path(rel_path)
    except ArtworkStorageError:
        return False
    try:
        if not target.exists():
            return True
        if not target.is_file():
            return False
        target.unlink()
        return True
    except OSError as exc:
        logger.warning("本次作品展示副本清理失败（%s）：%s", rel_path, exc.__class__.__name__)
        return False


def find_unreferenced_work_files(db_path=None):
    """只读识别 uploads/works/ 中未被任何 file_record 登记的展示副本。

    仅返回脱敏清单（相对路径、大小、修改时间），不包含绝对路径、不修改/删除任何文件。
    计划书规定第一期孤立文件只读预览，后续处置由管理员流程人工复核。
    """
    folder = works_root()
    result = {"checked": True, "total": 0, "items": []}
    if not folder.exists():
        return result
    with database.get_connection(db_path) as conn:
        rows = conn.execute(
            "SELECT path FROM file_record WHERE path LIKE 'works/%'").fetchall()
        referenced = {row["path"] for row in rows}
        try:
            artwork_rows = conn.execute(
                "SELECT f.path FROM artwork a JOIN file_record f ON f.id = a.cover_file_id"
            ).fetchall()
            referenced.update(row["path"] for row in artwork_rows)
        except sqlite3.Error:
            pass
    items = []
    for path in sorted(folder.iterdir(), key=lambda p: p.name):
        if not path.is_file() or path.name == ".gitkeep":
            continue
        rel_path = "%s/%s" % (WORKS_DIR_NAME, path.name)
        if rel_path in referenced:
            continue
        try:
            stat = path.stat()
        except OSError:
            continue
        items.append({
            "path": rel_path,
            "size": stat.st_size,
            "modified_at": datetime.fromtimestamp(stat.st_mtime).strftime(
                "%Y-%m-%d %H:%M:%S"),
        })
    result["total"] = len(items)
    result["items"] = items
    return result


def find_published_upload_residuals(db_path=None):
    """只读识别“已发布但原临时文件仍存在”的残留（例如提交成功后删除原文件失败）。

    只读取并返回脱敏清单（file_id、状态、相对路径），不修改状态、不删除文件。
    """
    from backend.services import upload_storage

    result = {"checked": True, "total": 0, "items": []}
    with database.get_connection(db_path) as conn:
        try:
            rows = conn.execute(
                "SELECT u.file_id, u.status, f.path FROM upload_record u "
                "JOIN file_record f ON f.id = u.file_id "
                "WHERE u.status = 'published' ORDER BY u.file_id").fetchall()
        except sqlite3.Error:
            result["checked"] = False
            return result
    items = []
    for row in rows:
        rel_path = row["path"]
        try:
            target = upload_storage.resolve_temporary_path(rel_path)
        except upload_storage.UploadStorageError:
            continue
        if target.is_file():
            items.append({
                "file_id": row["file_id"],
                "status": row["status"],
                "path": rel_path,
            })
    result["total"] = len(items)
    result["items"] = items
    return result
