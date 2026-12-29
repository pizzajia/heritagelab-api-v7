"""用户上传图片的业务逻辑：归属登记、读取、移除与生命周期（S12.1）。

数据关系：
- file_record   ：文件元信息（大小、MIME、SHA256、存储路径），所有文件共用；
- upload_record ：谁上传的（owner_user_id）、状态（temporary/published/deleted/expired）、
                  何时创建、何时过期；通过 file_id 一对一关联 file_record。

状态只能由后端修改，前端请求不能指定状态或归属用户。
"""
import logging
import sqlite3
from datetime import timedelta

from backend import config
from backend.db import database, upload_schema
from backend.services import upload_storage
from backend.utils import time_utils

logger = logging.getLogger(__name__)

STATUS_TEMPORARY = "temporary"
STATUS_PUBLISHED = "published"
STATUS_DELETED = "deleted"
STATUS_EXPIRED = "expired"
VALID_STATUSES = (STATUS_TEMPORARY, STATUS_PUBLISHED, STATUS_DELETED, STATUS_EXPIRED)


class UploadError(Exception):
    """上传业务错误的基类。"""


class UploadNotReady(UploadError):
    """数据库尚未执行 S12.1 迁移（缺少 upload_record 表）。"""


class UploadNotFound(UploadError):
    """图片不存在、不属于当前用户，或当前不可读取。"""


class UploadExpired(UploadError):
    """临时图片已超过保留时间。"""


class UploadPublished(UploadError):
    """图片已发布为作品，不能通过临时图片接口移除。"""


class UploadReferenced(UploadError):
    """图片仍被作品（artwork.cover_file_id）引用，不能移除或删除磁盘文件。"""


class UploadSaveError(UploadError):
    """数据库写入失败（本次已清理写入的文件）。"""


def image_url(file_id):
    """私有图片的访问地址（必须经登录与归属校验）。"""
    return "/api/uploads/%d" % int(file_id)


def _now_text(moment=None):
    return time_utils.format_datetime(moment)


def _expiry_text(moment=None):
    current = time_utils.now_cn(moment)
    return (current + timedelta(hours=config.UPLOAD_TEMP_TTL_HOURS)).strftime(
        time_utils.DATETIME_FORMAT)


def _has_table(conn):
    """运行时轻量检查：表存在且必要字段定义正确（不扫描全库外键/索引）。"""
    return upload_schema.runtime_ready(conn)


def upload_table_ready(db_path=None):
    """只读检查 upload_record 是否可用于上传（表存在且必要字段完整）。"""
    with database.get_connection(db_path) as conn:
        return _has_table(conn)


def is_file_referenced(conn, file_id):
    """统一的文件引用检查：是否仍有作品（artwork.cover_file_id）引用该文件。

    说明：
    - 普通删除接口（delete_upload）与清理工具（upload_cleanup）都复用本函数，
      避免两处判断不一致；
    - 不区分作品状态（已发布、隐藏等任何状态都保守保护），
      也不依赖 upload_record.status 判断文件能否删除；
    - 调用方必须在自己的写事务（BEGIN IMMEDIATE）里调用，
      保证“检查引用 -> 修改状态/删除文件”之间不会被并发发布插入引用。
    """
    row = conn.execute(
        "SELECT 1 FROM artwork WHERE cover_file_id = ? LIMIT 1", (file_id,)).fetchone()
    return row is not None


def _row_to_info(row):
    """把 upload_record + file_record 的联表行转成对外字典（不含磁盘绝对路径）。"""
    return {
        "file_id": row["file_id"],
        "owner_user_id": row["owner_user_id"],
        "filename": row["filename"],
        "image_url": image_url(row["file_id"]),
        "size": row["size"],
        "mime_type": row["mime_type"],
        "status": row["status"],
        "created_at": row["created_at"],
        "expires_at": row["expires_at"],
        "updated_at": row["updated_at"],
        # 以下字段只在服务内部使用，接口返回前会剔除
        "_path": row["path"],
        "_stored_name": row["stored_name"],
        "_sha256": row["sha256"],
    }


def _public(info):
    return {key: value for key, value in info.items() if not key.startswith("_")}


_SELECT_SQL = (
    "SELECT u.file_id, u.owner_user_id, u.status, u.created_at, u.expires_at, "
    "u.updated_at, f.filename, f.stored_name, f.path, f.size, f.mime_type, f.sha256 "
    "FROM upload_record u JOIN file_record f ON f.id = u.file_id "
)


def create_upload(user_id, raw, filename, content_type, db_path=None, moment=None):
    """校验并保存一张上传图片，写入 file_record 与 upload_record。

    一致性保证：
    - 先校验并重编码，再写临时文件；
    - 文件写入成功后才写数据库（同一个事务里写两张表）；
    - 数据库任何一步失败，都会删除本次写入的文件，不留下“孤儿文件”或失效记录。
    """
    normalized = upload_storage.validate_and_normalize(raw, filename, content_type)
    saved = upload_storage.save_temporary(
        normalized["data"], normalized["ext"], normalized["mime_type"])

    created_at = _now_text(moment)
    expires_at = _expiry_text(moment)
    try:
        with database.transaction(db_path, immediate=True) as conn:
            if not _has_table(conn):
                raise UploadNotReady("图片上传功能尚未启用，请先完成数据库升级")
            cursor = conn.execute(
                "INSERT INTO file_record (filename, stored_name, path, size, mime_type, "
                "sha256, source, created_at) VALUES (?, ?, ?, ?, ?, ?, 'upload', ?)",
                (normalized["display_name"], saved["stored_name"], saved["path"],
                 saved["size"], normalized["mime_type"], saved["sha256"], created_at))
            file_id = cursor.lastrowid
            conn.execute(
                "INSERT INTO upload_record (file_id, owner_user_id, status, created_at, "
                "expires_at, updated_at) VALUES (?, ?, ?, ?, ?, ?)",
                (file_id, user_id, STATUS_TEMPORARY, created_at, expires_at, created_at))
    except UploadNotReady:
        upload_storage.delete_temporary_file(saved["path"])
        raise
    except sqlite3.Error:
        upload_storage.delete_temporary_file(saved["path"])
        logger.warning("上传记录写入数据库失败，已清理本次保存的文件")
        raise UploadSaveError("图片保存失败，请稍后重试")

    return {
        "file_id": file_id,
        "filename": normalized["display_name"],
        "image_url": image_url(file_id),
        "size": normalized["size"],
        "mime_type": normalized["mime_type"],
        "status": STATUS_TEMPORARY,
        "width": normalized["width"],
        "height": normalized["height"],
        "created_at": created_at,
        "expires_at": expires_at,
    }


def _load_row(conn, file_id):
    row = conn.execute(_SELECT_SQL + "WHERE u.file_id = ?", (file_id,)).fetchone()
    return row


def _load_upload_for_user(conn, user_id, file_id, moment=None, for_publish=False):
    """在指定连接上读取并校验上传记录（供读取与发布复用同一连接/事务）。

    for_publish=True 时，已发布图片返回 UploadPublished（供发布去重映射为冲突），
    普通读取仍返回 UploadNotFound（不暴露已发布图片的临时入口）。
    """
    if isinstance(file_id, bool) or not isinstance(file_id, int) or file_id <= 0:
        raise UploadNotFound("图片不存在或无权访问")
    if not _has_table(conn):
        raise UploadNotReady("图片上传功能尚未启用，请先完成数据库升级")
    row = _load_row(conn, file_id)
    if row is None or row["owner_user_id"] != user_id:
        # 不存在与不属于当前用户使用同一提示，避免泄露他人文件是否存在
        raise UploadNotFound("图片不存在或无权访问")
    status = row["status"]
    if status == STATUS_DELETED:
        raise UploadNotFound("图片已移除")
    if status == STATUS_EXPIRED:
        raise UploadExpired("临时图片已过期，请重新上传")
    if status == STATUS_PUBLISHED:
        if for_publish:
            raise UploadPublished("该图片已发布为作品，请勿重复提交")
        raise UploadNotFound("图片已发布，暂不支持在此查看")
    if status != STATUS_TEMPORARY:
        raise UploadNotFound("图片当前不可访问")
    if row["expires_at"] <= _now_text(moment):
        raise UploadExpired("临时图片已过期，请重新上传")
    return _row_to_info(row)


def get_upload(user_id, file_id, db_path=None, moment=None):
    """读取当前用户自己尚未发布的临时图片；其他情况抛出对应业务异常。"""
    with database.get_connection(db_path) as conn:
        return _load_upload_for_user(conn, user_id, file_id, moment=moment)


def verify_file_for_publish(user_id, file_id, db_path=None, moment=None, conn=None):
    """作品发布前的上传归属校验（S12.2）。

    只有“本人上传、状态为 temporary、尚未过期”的文件才允许被用于发布；
    校验通过返回上传信息（含内部字段 _path 等，供服务层使用）。

    参数 conn：
    - 传入调用方已有的数据库连接时，直接复用该连接（不新建连接、不提前关闭），
      让发布服务能在同一个 BEGIN IMMEDIATE 事务中完成最终校验、写入作品与状态更新；
    - 不传 conn 时保持原有调用方式，自动打开短连接并关闭，兼容既有调用与测试。

    与删除/清理的并发约定（S12.1.2 / S12.2）：
    发布服务必须在 BEGIN IMMEDIATE 事务里调用本函数（conn=事务连接），并与写入
    artwork、把 upload_record.status 改为 published 在同一事务提交，确保
    两个并发发布只有一个成功，且删除/过期清理不会中途改变状态。
    """
    if conn is not None:
        return _load_upload_for_user(
            conn, user_id, file_id, moment=moment, for_publish=True)
    with database.get_connection(db_path) as own_conn:
        return _load_upload_for_user(
            own_conn, user_id, file_id, moment=moment, for_publish=True)


def _remove_temp_file(rel_path, file_id):
    """删除临时目录中的上传文件；文件已不存在视为清理完成。

    返回 True 表示磁盘文件已清理（或本来就不存在），False 表示本次删除失败，
    需要保留状态以便后续删除请求或过期清理工具重试。
    """
    try:
        target = upload_storage.resolve_temporary_path(rel_path)
    except upload_storage.UploadStorageError:
        logger.warning("上传文件路径异常，未删除磁盘文件（file_id=%s）", file_id)
        return False
    if not target.exists():
        return True
    return bool(upload_storage.delete_temporary_file(rel_path))


def delete_upload(user_id, file_id, db_path=None, moment=None):
    """移除自己尚未发布的图片（状态改为 deleted，并删除磁盘文件）。

    - 他人图片：UploadNotFound（不泄露存在性）；
    - 已发布图片：UploadPublished；
    - 仍被作品引用的图片（任何上传状态，包括 deleted 残留）：UploadReferenced，
      不修改上传状态、不删除磁盘文件、不修改作品记录（S12.1.2）；
    - 未引用的已删除记录：幂等返回 already_deleted=True，同时再次尝试清理上次失败残留的磁盘文件；
    - 数据库先更新状态，再删除文件；文件删除失败只记录日志，不影响“已移除”状态，
      残留文件会在后续移除请求或清理工具中重试删除（S12.1.1）。
    """
    if isinstance(file_id, bool) or not isinstance(file_id, int) or file_id <= 0:
        raise UploadNotFound("图片不存在或无权访问")
    now_text = _now_text(moment)
    path_to_remove = None
    already_deleted = False
    with database.transaction(db_path, immediate=True) as conn:
        if not _has_table(conn):
            raise UploadNotReady("图片上传功能尚未启用，请先完成数据库升级")
        row = _load_row(conn, file_id)
        if row is None or row["owner_user_id"] != user_id:
            raise UploadNotFound("图片不存在或无权访问")
        status = row["status"]
        if status == STATUS_PUBLISHED:
            raise UploadPublished("该图片已发布为作品，不能移除")
        # S12.1.2：无论首次删除、重复删除、deleted/expired 残留清理，还是状态异常，
        # 都必须检查真实作品引用；引用检查与状态修改在同一个写事务内完成。
        if is_file_referenced(conn, file_id):
            raise UploadReferenced("该图片正被作品引用，暂不能移除")
        if status == STATUS_DELETED:
            already_deleted = True
        else:
            conn.execute(
                "UPDATE upload_record SET status = ?, updated_at = ? WHERE file_id = ?",
                (STATUS_DELETED, now_text, file_id))
        # 无论是首次删除还是重复删除，都尝试清理磁盘文件（重试上次失败残留）
        path_to_remove = row["path"]
    if path_to_remove:
        if not _remove_temp_file(path_to_remove, file_id):
            logger.warning(
                "图片记录已标记移除，但磁盘文件删除失败（file_id=%d），"
                "将在后续移除请求或过期清理时重试", file_id)
    return {
        "file_id": file_id,
        "status": STATUS_DELETED,
        "already_deleted": already_deleted,
    }
