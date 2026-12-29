"""用户图片上传接口（S12.1）。

POST   /api/upload            上传单张图片（multipart/form-data，字段名 file）
GET    /api/uploads/{file_id} 读取自己尚未发布的临时图片（私有，不公开挂载）
DELETE /api/uploads/{file_id} 移除自己尚未发布的临时图片

安全要点：
- 登录身份只来自服务端会话（get_current_user），不接受前端传 owner_user_id；
- 文件大小限制在“读取过程中”执行（不只依赖 Content-Length）；
- 上传不消耗任何 AI 额度；
- 私有图片只经本接口读取，响应带 Cache-Control: private, no-store；
- 错误响应不包含磁盘路径、异常原文或堆栈。
"""
import urllib.parse

from fastapi import APIRouter, Depends, File, Request, UploadFile
from fastapi.responses import FileResponse, JSONResponse
from starlette.concurrency import run_in_threadpool

from backend import config
from backend.middlewares.auth import get_current_user
from backend.models.schemas import UserOut
from backend.services import upload_service, upload_storage
from backend.utils.rate_limiter import SlidingWindowLimiter
from backend.utils.response import fail, ok

router = APIRouter(prefix="/api", tags=["upload"])

# 上传限流：每个登录用户每分钟 RATE_LIMIT_UPLOAD_PER_MIN 次（默认 10 次）
upload_limiter = SlidingWindowLimiter(
    limit=config.RATE_LIMIT_UPLOAD_PER_MIN, window_seconds=60)

# 读取上传内容时每次读取的块大小
_CHUNK_SIZE = 64 * 1024


def _parse_file_id(raw):
    """解析路径里的 file_id：只接受正整数字符串，其余一律视为不存在。"""
    text = str(raw or "").strip()
    if not text or not text.isdigit() or len(text) > 12:
        return None
    value = int(text)
    return value if value > 0 else None


@router.post("/upload")
async def upload_image(request: Request,
                       file: UploadFile = File(...),
                       current_user: UserOut = Depends(get_current_user)) -> JSONResponse:
    """上传单张图片（仅登录用户，支持 JPG/JPEG/PNG/WebP，最大 5MB，静态图）。"""
    user_id = current_user.user_id
    if not upload_limiter.allow("user:%d" % user_id):
        return fail(42901, message="上传过于频繁，请稍后再试")

    # 提前粗筛：明显超出上限的请求直接拒绝（只是优化，真正的限制在下面读取时执行）
    content_length = request.headers.get("content-length")
    if content_length and content_length.isdigit():
        if int(content_length) > config.UPLOAD_MAX_BYTES + 1024 * 1024:
            return fail(41301, message="图片超过 5MB 大小限制")

    raw = bytearray()
    try:
        while True:
            chunk = await file.read(_CHUNK_SIZE)
            if not chunk:
                break
            raw.extend(chunk)
            if len(raw) > config.UPLOAD_MAX_BYTES:
                return fail(41301, message="图片超过 5MB 大小限制")
    except Exception:
        return fail(40001, message="图片读取失败，请重新选择图片")
    finally:
        await file.close()

    filename = file.filename or ""
    content_type = file.content_type or ""

    try:
        data = await run_in_threadpool(
            upload_service.create_upload, user_id, bytes(raw), filename, content_type)
    except upload_storage.UploadStorageError as exc:
        if exc.reason == "size":
            return fail(41301, message=str(exc))
        if exc.reason == "io":
            return fail(50311, message="图片保存失败，请稍后重试")
        return fail(41501, message=str(exc))
    except upload_service.UploadNotReady:
        return fail(50310, message="图片上传功能尚未启用，请联系管理员完成数据库升级")
    except upload_service.UploadSaveError:
        return fail(50311, message="图片保存失败，请稍后重试")
    return ok(data, message="图片上传成功")


@router.get("/uploads/{file_id}")
def read_upload(file_id: str,
                current_user: UserOut = Depends(get_current_user)):
    """读取当前用户自己的未发布图片；他人、已删除、已过期、未登录均不可读取。"""
    parsed = _parse_file_id(file_id)
    if parsed is None:
        return fail(40401, message="图片不存在或无权访问")
    try:
        info = upload_service.get_upload(current_user.user_id, parsed)
    except upload_service.UploadNotFound as exc:
        return fail(40401, message=str(exc))
    except upload_service.UploadExpired as exc:
        return fail(40401, message=str(exc))
    except upload_service.UploadNotReady:
        return fail(50310, message="图片上传功能尚未启用，请联系管理员完成数据库升级")

    try:
        target = upload_storage.resolve_temporary_path(info["_path"])
    except upload_storage.UploadStorageError:
        return fail(40401, message="图片不存在或无权访问")
    if not target.is_file():
        return fail(40401, message="图片不存在或无权访问")

    quoted = urllib.parse.quote(info["filename"])
    headers = {
        "Cache-Control": "private, no-store, max-age=0",
        "Pragma": "no-cache",
        "X-Content-Type-Options": "nosniff",
        "Content-Disposition": "inline; filename*=UTF-8''%s" % quoted,
    }
    return FileResponse(str(target), media_type=info["mime_type"], headers=headers)


@router.delete("/uploads/{file_id}")
def remove_upload(file_id: str,
                  current_user: UserOut = Depends(get_current_user)) -> JSONResponse:
    """移除自己尚未发布的图片；已发布、他人图片、重复移除都有明确处理。"""
    parsed = _parse_file_id(file_id)
    if parsed is None:
        return fail(40401, message="图片不存在或无权访问")
    try:
        data = upload_service.delete_upload(current_user.user_id, parsed)
    except upload_service.UploadNotFound as exc:
        return fail(40401, message=str(exc))
    except (upload_service.UploadPublished, upload_service.UploadReferenced) as exc:
        return fail(40301, message=str(exc))
    except upload_service.UploadNotReady:
        return fail(50310, message="图片上传功能尚未启用，请联系管理员完成数据库升级")
    return ok(data, message="图片已移除")
