"""作品发布与作品图片权限服务（S12.2）。

职责：
- 校验并发布“本人上传的临时图片”或“本人 AI 生成成功的图片”为公开作品；
- 在同一个 BEGIN IMMEDIATE 数据库事务内完成最终归属校验、去重检查、
  file_record/artwork 写入与 upload_record 状态更新；
- 作品发布时复制独立展示副本到 uploads/works/，原 AI 原图保持私有；
- 发布提交成功后安全删除对应的原临时上传文件（失败只记录，不误报发布失败）；
- 提供 GET /api/artworks/{id}/image 所需的权限查询（published 公开、非公开仅本人）。

数据复用（不新增表/字段/索引）：
- artwork.cover_file_id -> 展示副本的 file_record.id；
- artwork.generated_image_id -> generated_image.id（AI 来源时）；
- artwork.source：upload / generated；artwork.status：published，并兼容未来的
  hidden / rejected / pending_review（权限判断统一保护）。
"""
import logging
import sqlite3

from backend.db import database
from backend.services import (artwork_storage, image_storage, upload_service,
                              upload_storage)
from backend.utils import time_utils

logger = logging.getLogger(__name__)

STATUS_PUBLISHED = "published"
SOURCE_UPLOAD = "upload"
SOURCE_GENERATED = "generated"

DEFAULT_AUTHOR = "非遗创作者"
MAX_TITLE_LENGTH = 50
MAX_DESCRIPTION_LENGTH = 300
MAX_SQLITE_INT = 9223372036854775807
ARTWORK_DEFAULT_PAGE_SIZE = 12
ARTWORK_MAX_PAGE_SIZE = 50
MAX_SEARCH_LENGTH = 80
VALID_SOURCES = (SOURCE_UPLOAD, SOURCE_GENERATED)

FILE_RECORD_SOURCE_ARTWORK = "artwork"

# 公开作品图片响应的安全展示文件名：扩展名只由已校验的 MIME 类型决定，
# 不使用用户原始文件名、登录名或服务器存储名（避免泄露姓名、学号等隐私）。
SAFE_DISPLAY_EXTENSIONS = {
    "image/jpeg": "jpg",
    "image/png": "png",
    "image/webp": "webp",
}


class ArtworkError(Exception):
    """作品业务错误基类。"""


class ArtworkInputError(ArtworkError):
    """请求参数或输入内容不合法。"""

    def __init__(self, message, code=40001):
        super().__init__(message)
        self.code = code


class ArtworkNotFound(ArtworkError):
    """图片/作品不存在、无权访问或当前状态不可用（统一不泄露存在性）。"""


class ArtworkConflict(ArtworkError):
    """重复发布或图片状态冲突（返回明确且稳定的提示）。"""


class ArtworkPublishError(ArtworkError):
    """展示副本保存或数据库写入失败（已执行本次请求的失败补偿）。"""


class ArtworkForbidden(ArtworkError):
    """当前登录用户无权操作该作品（仅用于删除等写操作）。"""


class ArtworkDeleteError(ArtworkError):
    """作品删除数据库事务失败（已回滚，不输出内部异常）。"""


def _now_text(moment=None):
    return time_utils.format_datetime(moment)


def _is_valid_id(value):
    """只接受正整型 ID（拒绝布尔、字符串、小数、0、负数与超出 SQLite 范围的数）。"""
    return (
        isinstance(value, int)
        and not isinstance(value, bool)
        and 1 <= value <= MAX_SQLITE_INT
    )


def _display_author(nickname, username):
    """生成公开展示用的作者名，不直接暴露登录用户名。"""
    nick = (nickname or "").strip() if isinstance(nickname, str) else ""
    login_name = (username or "").strip() if isinstance(username, str) else ""
    if not nick or nick == login_name:
        return DEFAULT_AUTHOR
    return nick[:50]


def _normalize_text_inputs(title, description):
    """校验标题与简介：去除首尾空白、按字符数限制长度。"""
    if not isinstance(title, str):
        raise ArtworkInputError("请填写作品标题")
    clean_title = title.strip()
    if not clean_title:
        raise ArtworkInputError("请填写作品标题")
    if len(clean_title) > MAX_TITLE_LENGTH:
        raise ArtworkInputError("作品标题不能超过 %d 个字符" % MAX_TITLE_LENGTH, code=40002)
    if description is None:
        clean_description = ""
    elif isinstance(description, str):
        clean_description = description.strip()
    else:
        raise ArtworkInputError("作品简介格式不正确")
    if len(clean_description) > MAX_DESCRIPTION_LENGTH:
        raise ArtworkInputError(
            "作品简介不能超过 %d 个字符" % MAX_DESCRIPTION_LENGTH, code=40002)
    return clean_title, clean_description


def _normalize_ids(file_id, generated_image_id):
    """校验图片来源：二者必须且只能提供一个，并严格检查 ID 类型。"""
    has_file = file_id is not None
    has_gen = generated_image_id is not None
    if has_file and has_gen:
        raise ArtworkInputError("只能选择一种作品图片来源")
    if not has_file and not has_gen:
        raise ArtworkInputError("请先上传图片或生成图片后再发布")
    if has_file:
        if not _is_valid_id(file_id):
            raise ArtworkInputError("图片编号不正确")
        return SOURCE_UPLOAD, file_id, None
    if not _is_valid_id(generated_image_id):
        raise ArtworkInputError("生成图片编号不正确")
    return SOURCE_GENERATED, None, generated_image_id


def _read_source_file(target, expected_size, expected_sha256, mime_type):
    """读取来源文件并校验记录一致性；返回字节内容。"""
    try:
        if not target.is_file():
            raise ArtworkNotFound("来源图片不存在，无法发布")
        data = target.read_bytes()
    except ArtworkNotFound:
        raise
    except OSError as exc:
        logger.warning("读取来源图片失败：%s", exc.__class__.__name__)
        raise ArtworkNotFound("来源图片不存在，无法发布")
    try:
        artwork_storage.validate_source_bytes(data, mime_type, expected_size, expected_sha256)
    except artwork_storage.ArtworkStorageError as exc:
        logger.warning("来源图片校验未通过：%s", exc.reason)
        raise ArtworkNotFound(str(exc))
    return data


def _resolve_upload_source(conn, user_id, file_id, moment=None):
    """在事务连接上校验上传图片归属/状态/过期/文件一致性。"""
    try:
        info = upload_service.verify_file_for_publish(
            user_id, file_id, moment=moment, conn=conn)
    except upload_service.UploadNotReady:
        raise
    except upload_service.UploadPublished as exc:
        raise ArtworkConflict(str(exc))
    except (upload_service.UploadExpired, upload_service.UploadNotFound) as exc:
        raise ArtworkNotFound(str(exc))
    except upload_service.UploadError as exc:
        raise ArtworkNotFound(str(exc))
    # 旧数据若已有作品引用该原临时文件，保守拒绝，避免产生重复/冲突引用
    if upload_service.is_file_referenced(conn, file_id):
        raise ArtworkConflict("该图片已被作品引用，请勿重复发布")
    try:
        target = upload_storage.resolve_temporary_path(info["_path"])
    except upload_storage.UploadStorageError:
        raise ArtworkNotFound("图片路径异常，无法发布")
    data = _read_source_file(target, info["size"], info["_sha256"], info["mime_type"])
    return {
        "source": SOURCE_UPLOAD,
        "file_id": file_id,
        "generated_image_id": None,
        "original_file_id": file_id,
        "filename": info["filename"],
        "mime_type": info["mime_type"],
        "data": data,
        "temp_rel_path": info["_path"],
    }


def _resolve_generated_source(conn, user_id, generated_image_id):
    """在事务连接上校验 AI 生成图片的归属、成功状态、去重与文件一致性。"""
    row = conn.execute(
        "SELECT g.id, g.file_id, f.filename, f.path, f.size, f.mime_type, f.sha256 "
        "FROM generated_image g JOIN file_record f ON f.id = g.file_id "
        "WHERE g.id = ?", (generated_image_id,)).fetchone()
    if row is None:
        raise ArtworkNotFound("图片不存在或不可用于发布")
    owners = conn.execute(
        "SELECT DISTINCT user_id FROM ai_usage_log "
        "WHERE generated_image_id = ? AND feature_type = 'image'",
        (generated_image_id,)).fetchall()
    owner_ids = {item["user_id"] for item in owners}
    if not owner_ids or owner_ids != {user_id}:
        # 不存在、他人生成或归属记录冲突都使用同一提示，避免探测
        raise ArtworkNotFound("图片不存在或不可用于发布")
    success = conn.execute(
        "SELECT 1 FROM ai_usage_log "
        "WHERE generated_image_id = ? AND user_id = ? AND feature_type = 'image' "
        "AND status = 'success' LIMIT 1", (generated_image_id, user_id)).fetchone()
    if success is None:
        raise ArtworkNotFound("图片尚未生成成功，不能发布")
    # 一张 AI 生成图片最多对应一件现存作品（包含 hidden/rejected/pending_review 等状态）
    existing = conn.execute(
        "SELECT id FROM artwork WHERE generated_image_id = ? LIMIT 1",
        (generated_image_id,)).fetchone()
    if existing is not None:
        raise ArtworkConflict("该作品已发布，请勿重复提交")
    if upload_service.is_file_referenced(conn, row["file_id"]):
        raise ArtworkConflict("该图片已被作品引用，请勿重复发布")
    try:
        target = image_storage.resolve_generated_path(row["path"])
    except image_storage.StorageError:
        raise ArtworkNotFound("图片路径异常，无法发布")
    data = _read_source_file(target, row["size"], row["sha256"], row["mime_type"])
    return {
        "source": SOURCE_GENERATED,
        "file_id": None,
        "generated_image_id": generated_image_id,
        "original_file_id": row["file_id"],
        "filename": row["filename"],
        "mime_type": row["mime_type"],
        "data": data,
        "temp_rel_path": None,
        "original_path": row["path"],
    }


def _load_author(conn, owner_user_id):
    row = conn.execute(
        'SELECT nickname, username FROM "user" WHERE id = ?', (owner_user_id,)).fetchone()
    if row is None:
        raise ArtworkNotFound("用户不存在，无法发布作品")
    return _display_author(row["nickname"], row["username"])


def _write_artwork_records(conn, *, title, description, author, source,
                           generated_image_id, owner_user_id, saved, filename,
                           created_at):
    """在同一事务内写入展示副本 file_record 与 artwork，返回 (artwork_id, cover_file_id)。"""
    cursor = conn.execute(
        "INSERT INTO file_record "
        "(filename, stored_name, path, size, mime_type, sha256, source, created_at) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        (filename, saved["stored_name"], saved["path"], saved["size"],
         saved["mime_type"], saved["sha256"], FILE_RECORD_SOURCE_ARTWORK, created_at))
    cover_file_id = cursor.lastrowid
    cursor = conn.execute(
        "INSERT INTO artwork "
        "(title, description, author, cover_file_id, source, generated_image_id, "
        " owner_user_id, status, created_at) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (title, description, author, cover_file_id, source, generated_image_id,
         owner_user_id, STATUS_PUBLISHED, created_at))
    return cursor.lastrowid, cover_file_id


def _artwork_payload(artwork_id, title, description, author, source, created_at):
    """只输出现有响应契约中的脱敏字段，不包含内部路径/ID/提示词等。"""
    return {
        "id": artwork_id,
        "title": title,
        "description": description,
        "author": author,
        "image_url": "/api/artworks/%d/image" % artwork_id,
        "source": source,
        "is_ai_generated": source == SOURCE_GENERATED,
        "status": STATUS_PUBLISHED,
        "created_at": created_at,
    }


def _cleanup_created_copy(saved):
    """本次请求失败补偿：只删除本次新建的展示副本。"""
    if not saved:
        return
    rel_path = saved.get("path")
    if not rel_path:
        return
    ok = artwork_storage.delete_work_file(rel_path)
    if not ok:
        logger.warning("发布失败补偿：本次展示副本清理失败（%s）", rel_path)


def publish_artwork(user_id, title, description="", file_id=None, generated_image_id=None,
                    db_path=None, moment=None):
    """发布作品。返回脱敏作品信息字典；失败抛出 Artwork* 异常。

    事务与失败补偿顺序：
    1. 参数校验（事务外）；
    2. BEGIN IMMEDIATE，使用同一连接完成来源归属/状态/过期/去重/文件一致性校验；
    3. 写入展示副本文件（独占创建，不覆盖）；
    4. 同一事务写入 file_record、artwork，并更新 upload_record.status='published'；
    5. 提交成功后才删除原临时上传文件；提交前的任何失败都会回滚数据库，并清理本次新建副本。
    """
    if not _is_valid_id(user_id):
        raise ArtworkInputError("请先登录后继续操作")
    clean_title, clean_description = _normalize_text_inputs(title, description)
    source, clean_file_id, clean_generated_id = _normalize_ids(file_id, generated_image_id)
    created_at = _now_text(moment)

    saved_copy = None
    temp_rel_to_remove = None
    artwork_id = None
    author = None
    try:
        with database.transaction(db_path, immediate=True) as conn:
            if source == SOURCE_UPLOAD:
                source_info = _resolve_upload_source(conn, user_id, clean_file_id, moment=moment)
            else:
                source_info = _resolve_generated_source(conn, user_id, clean_generated_id)
            author = _load_author(conn, user_id)
            saved_copy = artwork_storage.save_works_copy(
                source_info["data"], source_info["mime_type"])
            artwork_id, _cover_file_id = _write_artwork_records(
                conn,
                title=clean_title,
                description=clean_description,
                author=author,
                source=source,
                generated_image_id=clean_generated_id,
                owner_user_id=user_id,
                saved=saved_copy,
                filename=source_info["filename"],
                created_at=created_at,
            )
            if source == SOURCE_UPLOAD:
                cursor = conn.execute(
                    "UPDATE upload_record SET status = ?, updated_at = ? "
                    "WHERE file_id = ? AND owner_user_id = ? AND status = 'temporary'",
                    (upload_service.STATUS_PUBLISHED, created_at, clean_file_id, user_id))
                if cursor.rowcount != 1:
                    raise ArtworkConflict("该图片已发布为作品，请勿重复提交")
                temp_rel_to_remove = source_info["temp_rel_path"]
    except (ArtworkError, upload_service.UploadNotReady):
        _cleanup_created_copy(saved_copy)
        raise
    except artwork_storage.ArtworkStorageError as exc:
        _cleanup_created_copy(saved_copy)
        if exc.reason == "source":
            raise ArtworkNotFound(str(exc))
        raise ArtworkPublishError("作品发布失败，请稍后重试")
    except sqlite3.Error as exc:
        _cleanup_created_copy(saved_copy)
        logger.warning("作品发布数据库写入失败，已回滚并补偿：%s", exc.__class__.__name__)
        raise ArtworkPublishError("作品发布失败，请稍后重试")
    except Exception as exc:
        _cleanup_created_copy(saved_copy)
        logger.warning("作品发布发生未预期错误，已补偿：%s", exc.__class__.__name__)
        raise ArtworkPublishError("作品发布失败，请稍后重试")

    # 数据库已成功提交：以下仅处理原临时上传文件的安全移除，失败不得误报发布失败
    if temp_rel_to_remove:
        removed = upload_storage.delete_temporary_file(temp_rel_to_remove)
        if not removed:
            still_exists = False
            try:
                still_exists = upload_storage.resolve_temporary_path(
                    temp_rel_to_remove).is_file()
            except upload_storage.UploadStorageError:
                still_exists = False
            if still_exists:
                logger.warning(
                    "作品已发布（artwork_id=%s），但原临时文件删除失败，"
                    "已保留为可追溯残留（file_id=%s, path=%s）",
                    artwork_id, clean_file_id, temp_rel_to_remove)

    return _artwork_payload(
        artwork_id, clean_title, clean_description, author, source, created_at)


def _public_author_name(author):
    """作者名只使用发布时保存的公开昵称，缺失时回退默认名；不查询登录用户名。"""
    text = author.strip() if isinstance(author, str) else ""
    return text[:50] if text else DEFAULT_AUTHOR


def _has_review_reason_column(conn):
    """兼容 v14 及更早数据库：只有 v15 才存在 artwork.review_reason 字段。"""
    try:
        columns = [row[1] for row in conn.execute(
            "PRAGMA table_info(artwork)").fetchall()]
    except sqlite3.Error:
        return False
    return "review_reason" in columns


def _review_reason_select(conn):
    """返回安全的选择表达式：旧库用 NULL 占位，避免查询不存在的列。"""
    return "review_reason" if _has_review_reason_column(conn) else "NULL AS review_reason"


def _query_payload(row):
    """列表/详情/我的作品统一脱敏输出字段（不含 owner_user_id、文件名、路径、提示词等）。

    review_reason 仅在非公开状态（rejected/hidden 等）且存在原因时追加返回，
    供所有者了解状态原因；published 状态或旧库无该字段时不增加这个键，
    保持 S12.2/S12.3 既有响应契约与字段白名单不变。
    """
    source = row["source"]
    status = row["status"]
    try:
        raw_reason = row["review_reason"]
    except (IndexError, KeyError):
        raw_reason = None
    payload = {
        "id": row["id"],
        "title": row["title"] or "",
        "description": row["description"] or "",
        "author": _public_author_name(row["author"]),
        "image_url": "/api/artworks/%d/image" % row["id"],
        "source": source,
        "is_ai_generated": source == SOURCE_GENERATED,
        "status": status,
        "created_at": row["created_at"],
    }
    if status != STATUS_PUBLISHED and raw_reason is not None:
        payload["review_reason"] = raw_reason
    return payload


def _normalize_pagination(page, page_size):
    """校验分页参数并返回 offset；offset 超出 SQLite 范围时返回 None（空页）。"""
    if not isinstance(page, int) or isinstance(page, bool) or page < 1:
        raise ArtworkInputError("页码参数不正确")
    if (not isinstance(page_size, int) or isinstance(page_size, bool)
            or page_size < 1 or page_size > ARTWORK_MAX_PAGE_SIZE):
        raise ArtworkInputError("每页数量参数不正确")
    offset = (page - 1) * page_size
    if offset > MAX_SQLITE_INT:
        return page, page_size, None
    return page, page_size, offset


def _page_result(items, total, page, page_size):
    total_pages = (total + page_size - 1) // page_size if total > 0 else 0
    return {
        "items": items,
        "total": total,
        "page": page,
        "page_size": page_size,
        "total_pages": total_pages,
    }


def list_public_artworks(q="", source="", page=1,
                         page_size=ARTWORK_DEFAULT_PAGE_SIZE, db_path=None):
    """公开作品广场：只返回 published 作品，支持标题搜索、来源筛选与稳定分页。"""
    if q is None:
        q = ""
    if not isinstance(q, str):
        raise ArtworkInputError("搜索关键词格式不正确")
    keyword = q.strip()
    if len(keyword) > MAX_SEARCH_LENGTH:
        raise ArtworkInputError(
            "搜索关键词不能超过 %d 个字符" % MAX_SEARCH_LENGTH, code=40002)
    if source is None:
        source = ""
    if not isinstance(source, str):
        raise ArtworkInputError("作品来源筛选参数不正确")
    clean_source = source.strip()
    if clean_source and clean_source not in VALID_SOURCES:
        raise ArtworkInputError("作品来源筛选参数不正确")
    page, page_size, offset = _normalize_pagination(page, page_size)

    where = ["status = ?"]
    params = [STATUS_PUBLISHED]
    if clean_source:
        where.append("source = ?")
        params.append(clean_source)
    if keyword:
        # 只在作品标题中搜索；instr 按字面匹配，% 和 _ 不当作通配符
        where.append("instr(lower(COALESCE(title, '')), ?) > 0")
        params.append(keyword.lower())
    where_sql = " AND ".join(where)
    with database.get_connection(db_path) as conn:
        total = conn.execute(
            "SELECT COUNT(*) AS cnt FROM artwork WHERE " + where_sql,
            params).fetchone()["cnt"]
        items = []
        if offset is not None:
            rows = conn.execute(
                "SELECT id, title, description, author, source, status, created_at, "
                + _review_reason_select(conn) +
                " FROM artwork WHERE " + where_sql +
                " ORDER BY created_at DESC, id DESC LIMIT ? OFFSET ?",
                params + [page_size, offset]).fetchall()
            items = [_query_payload(row) for row in rows]
    return _page_result(items, total, page, page_size)


def list_my_artworks(user_id, page=1, page_size=ARTWORK_DEFAULT_PAGE_SIZE,
                     db_path=None):
    """我的作品：只按服务端会话用户查询本人全部状态的现存作品。"""
    if not _is_valid_id(user_id):
        raise ArtworkInputError("请先登录后继续操作。", code=40101)
    page, page_size, offset = _normalize_pagination(page, page_size)
    where_sql = "owner_user_id = ?"
    params = [user_id]
    with database.get_connection(db_path) as conn:
        total = conn.execute(
            "SELECT COUNT(*) AS cnt FROM artwork WHERE " + where_sql,
            params).fetchone()["cnt"]
        items = []
        if offset is not None:
            rows = conn.execute(
                "SELECT id, title, description, author, source, status, created_at, "
                + _review_reason_select(conn) +
                " FROM artwork WHERE " + where_sql +
                " ORDER BY created_at DESC, id DESC LIMIT ? OFFSET ?",
                params + [page_size, offset]).fetchall()
            items = [_query_payload(row) for row in rows]
    return _page_result(items, total, page, page_size)


def get_artwork_detail(artwork_id, viewer_user_id=None, db_path=None):
    """作品详情：公开作品所有人可读；非公开作品仅本人可读，否则统一视为不存在。"""
    if not _is_valid_id(artwork_id):
        raise ArtworkNotFound("作品不存在或未公开")
    with database.get_connection(db_path) as conn:
        row = conn.execute(
            "SELECT id, title, description, author, source, status, owner_user_id, "
            "created_at, " + _review_reason_select(conn) +
            " FROM artwork WHERE id = ?", (artwork_id,)).fetchone()
    if row is None:
        raise ArtworkNotFound("作品不存在或未公开")
    if row["status"] != STATUS_PUBLISHED:
        if viewer_user_id is None or row["owner_user_id"] != viewer_user_id:
            raise ArtworkNotFound("作品不存在或未公开")
    return _query_payload(row)


def _delete_artwork_row(conn, artwork_id, user_id):
    """删除作品行（仅 artwork 表；物理文件、file_record、生成记录均保留）。"""
    cursor = conn.execute(
        "DELETE FROM artwork WHERE id = ? AND owner_user_id = ?",
        (artwork_id, user_id))
    return cursor.rowcount


def delete_artwork(user_id, artwork_id, db_path=None):
    """本人删除作品：事务内复核归属后只删除 artwork 行。

    - 物理展示副本、file_record、AI 原图、generated_image、upload_record 均保留；
    - 不提供批量删除、自动清理或孤立文件删除能力；
    - 删除后同一来源的再发布规则见发布服务（AI 生成图可再发布，上传图保持 published）。
    """
    if not _is_valid_id(user_id):
        raise ArtworkInputError("请先登录后继续操作。", code=40101)
    if not _is_valid_id(artwork_id):
        raise ArtworkNotFound("作品不存在或已删除")
    try:
        with database.transaction(db_path, immediate=True) as conn:
            row = conn.execute(
                "SELECT id, owner_user_id FROM artwork WHERE id = ?",
                (artwork_id,)).fetchone()
            if row is None:
                raise ArtworkNotFound("作品不存在或已删除")
            if row["owner_user_id"] != user_id:
                raise ArtworkForbidden("无权操作该作品：归属校验失败")
            deleted = _delete_artwork_row(conn, artwork_id, user_id)
            if deleted != 1:
                raise ArtworkNotFound("作品不存在或已删除")
    except ArtworkError:
        raise
    except sqlite3.Error as exc:
        logger.warning("删除作品数据库操作失败，事务已回滚：%s", exc.__class__.__name__)
        raise ArtworkDeleteError("作品删除失败，请稍后重试")
    except Exception as exc:
        logger.warning("删除作品发生未预期错误，事务已回滚：%s", exc.__class__.__name__)
        raise ArtworkDeleteError("作品删除失败，请稍后重试")
    return {"id": artwork_id, "deleted": True}


def _safe_display_filename(artwork_id, mime_type):
    """生成公开响应使用的展示文件名 artwork-{id}.{ext}，并返回规范化后的 MIME。"""
    media_type = mime_type.strip().lower() if isinstance(mime_type, str) else ""
    ext = SAFE_DISPLAY_EXTENSIONS.get(media_type)
    if not ext:
        raise ArtworkNotFound("作品图片不存在")
    return media_type, "artwork-%d.%s" % (artwork_id, ext)


def get_artwork_image(artwork_id, viewer_user_id=None, db_path=None):
    """按权限返回作品展示副本信息（绝对路径仅用于服务端 FileResponse，不对外输出）。

    权限：
    - published：游客、本人、其他登录用户均可读取；
    - hidden / rejected / pending_review 及其他非公开状态：仅作品本人可读取；
    - 作品记录不存在、封面缺失、来源文件缺失、MIME 异常或路径异常：统一视为不存在。
    返回的 display_filename 固定为 artwork-{id}.{ext}，不包含用户原始文件名。
    """
    if not _is_valid_id(artwork_id):
        raise ArtworkNotFound("作品图片不存在")
    with database.get_connection(db_path) as conn:
        row = conn.execute(
            "SELECT a.id, a.owner_user_id, a.status, f.path, f.mime_type "
            "FROM artwork a JOIN file_record f ON f.id = a.cover_file_id "
            "WHERE a.id = ?", (artwork_id,)).fetchone()
    if row is None:
        raise ArtworkNotFound("作品图片不存在")
    if row["status"] != STATUS_PUBLISHED:
        if viewer_user_id is None or row["owner_user_id"] != viewer_user_id:
            raise ArtworkNotFound("作品图片不存在")
    try:
        target = artwork_storage.resolve_work_path(row["path"])
    except artwork_storage.ArtworkStorageError:
        raise ArtworkNotFound("作品图片不存在")
    if not target.is_file():
        raise ArtworkNotFound("作品图片不存在")
    media_type, display_filename = _safe_display_filename(row["id"], row["mime_type"])
    return {
        "id": row["id"],
        "path": target,
        "mime_type": media_type,
        "display_filename": display_filename,
    }
