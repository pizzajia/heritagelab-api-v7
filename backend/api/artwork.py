"""作品发布、作品广场、详情、我的作品与图片权限接口（S12.2 / S12.3）。

POST   /api/artworks              发布本人上传图片或本人 AI 生成图片为公开作品（需登录）
GET    /api/artworks              公开作品列表（published；标题搜索/来源筛选/稳定分页）
GET    /api/artworks/mine         我的作品（需登录，仅查询本人全部状态作品）
GET    /api/artworks/{id}         作品详情（published 公开；非公开仅本人）
DELETE /api/artworks/{id}         本人删除作品（仅删 artwork 行，保留物理文件与记录）
GET    /api/artworks/{id}/image   读取作品展示副本（published 公开；非公开仅本人）

安全要点：
- 登录身份只来自服务端会话（get_current_user），请求体禁止携带 owner_user_id/source/status 等字段；
- 错误响应不包含服务器路径、数据库内部字段、私人提示词、模型、密钥或会话令牌；
- 作品图片统一经本接口按状态与归属校验，不再提供 /static/works 直接挂载；
- 公开作品图片的下载文件名固定为 artwork-{id}.{ext}（扩展名由已校验 MIME 决定），
  不使用用户上传时的原始文件名，避免泄露姓名、学号、联系方式等隐私；
- 响应带 Cache-Control: private, no-store，避免作品隐藏/删除后旧缓存继续可读。
"""
from typing import Any, Optional

from fastapi import APIRouter, Depends, Query
from fastapi.responses import FileResponse, JSONResponse
from pydantic import BaseModel, ConfigDict

from backend.middlewares.auth import get_current_user, get_optional_user
from backend.models.schemas import UserOut
from backend.services import artwork_service, upload_service
from backend.utils.response import apply_private_cache_headers, fail, ok

router = APIRouter(prefix="/api", tags=["artwork"])


class ArtworkCreateRequest(BaseModel):
    """作品发布请求。

    标题、简介与图片 ID 的类型/边界由服务层统一校验（拒绝布尔、字符串 ID 等）；
    extra="forbid" 拒绝客户端伪造 owner_user_id、source、status、is_ai_generated 等字段。
    """

    model_config = ConfigDict(extra="forbid")

    title: Any = None
    description: Any = ""
    file_id: Any = None
    generated_image_id: Any = None


def _parse_artwork_id(raw):
    """只接受 1–12 位 ASCII 数字组成的正整数；特殊 Unicode 数字（如 ²）一律视为无效。"""
    text = str(raw or "").strip()
    if not text or len(text) > 12 or not text.isascii() or not text.isdigit():
        return None
    try:
        value = int(text)
    except ValueError:
        return None
    return value if value > 0 else None


@router.post("/artworks")
def create_artwork(payload: ArtworkCreateRequest,
                   current_user: UserOut = Depends(get_current_user)) -> JSONResponse:
    """发布作品：只接受本人上传临时图或本人成功的 AI 生成图。"""
    try:
        data = artwork_service.publish_artwork(
            current_user.user_id,
            payload.title,
            payload.description,
            file_id=payload.file_id,
            generated_image_id=payload.generated_image_id,
        )
    except artwork_service.ArtworkInputError as exc:
        return fail(exc.code, message=str(exc))
    except artwork_service.ArtworkNotFound as exc:
        return fail(40401, message=str(exc))
    except artwork_service.ArtworkConflict as exc:
        return fail(40902, message=str(exc))
    except upload_service.UploadNotReady:
        return fail(50310, message="图片上传功能尚未启用，请联系管理员完成数据库升级")
    except artwork_service.ArtworkPublishError:
        return fail(50311, message="作品发布失败，请稍后重试")
    return ok(data, message="作品发布成功")


@router.get("/artworks")
def list_artworks(
        q: str = Query("", max_length=80),
        source: str = Query("", max_length=20),
        page: int = Query(1, ge=1),
        page_size: int = Query(12, ge=1, le=50)) -> JSONResponse:
    """公开作品广场：只列出 published 作品，支持标题搜索、来源筛选与分页。"""
    try:
        data = artwork_service.list_public_artworks(
            q=q, source=source, page=page, page_size=page_size)
    except artwork_service.ArtworkInputError as exc:
        return fail(exc.code, message=str(exc))
    return ok(data)


@router.get("/artworks/mine")
def list_my_artworks(
        page: int = Query(1, ge=1),
        page_size: int = Query(12, ge=1, le=50),
        current_user: UserOut = Depends(get_current_user)) -> JSONResponse:
    """我的作品：必须登录，只按服务端会话用户查询本人作品，客户端不能指定归属。"""
    try:
        data = artwork_service.list_my_artworks(
            current_user.user_id, page=page, page_size=page_size)
    except artwork_service.ArtworkInputError as exc:
        return apply_private_cache_headers(fail(exc.code, message=str(exc)), vary_cookie=True)
    return apply_private_cache_headers(ok(data), vary_cookie=True)


@router.get("/artworks/{artwork_id}")
def read_artwork(artwork_id: str,
                 viewer: Optional[UserOut] = Depends(get_optional_user)) -> JSONResponse:
    """作品详情：公开作品所有人可读；非公开作品仅本人可读，否则统一 404。"""
    parsed = _parse_artwork_id(artwork_id)
    if parsed is None:
        return apply_private_cache_headers(fail(40401, message="作品不存在或未公开"), vary_cookie=True)
    viewer_id = viewer.user_id if viewer is not None else None
    try:
        data = artwork_service.get_artwork_detail(
            parsed, viewer_user_id=viewer_id)
    except artwork_service.ArtworkNotFound as exc:
        return apply_private_cache_headers(fail(40401, message=str(exc)), vary_cookie=True)
    return apply_private_cache_headers(ok(data), vary_cookie=True)


@router.delete("/artworks/{artwork_id}")
def remove_artwork(artwork_id: str,
                   current_user: UserOut = Depends(get_current_user)) -> JSONResponse:
    """本人删除作品：只删 artwork 行，保留展示副本物理文件、file_record 与 AI 原图。"""
    parsed = _parse_artwork_id(artwork_id)
    if parsed is None:
        return fail(40401, message="作品不存在或已删除")
    try:
        data = artwork_service.delete_artwork(current_user.user_id, parsed)
    except artwork_service.ArtworkInputError as exc:
        return fail(exc.code, message=str(exc))
    except artwork_service.ArtworkNotFound as exc:
        return fail(40401, message=str(exc))
    except artwork_service.ArtworkForbidden as exc:
        return fail(40301, message=str(exc))
    except artwork_service.ArtworkDeleteError:
        return fail(50001)
    return ok(data, message="作品删除成功")


@router.get("/artworks/{artwork_id}/image")
def read_artwork_image(artwork_id: str,
                       viewer: Optional[UserOut] = Depends(get_optional_user)):
    """读取作品展示副本：已发布作品允许游客读取；非公开作品仅本人可读。"""
    parsed = _parse_artwork_id(artwork_id)
    if parsed is None:
        return fail(40401, message="作品图片不存在")
    viewer_id = viewer.user_id if viewer is not None else None
    try:
        info = artwork_service.get_artwork_image(parsed, viewer_user_id=viewer_id)
    except artwork_service.ArtworkNotFound:
        return fail(40401, message="作品图片不存在")

    # 安全展示文件名只含作品 ID 与按 MIME 确定的扩展名，不含任何用户输入
    safe_name = info["display_filename"]
    headers = {
        "Cache-Control": "private, no-store, max-age=0",
        "Pragma": "no-cache",
        "X-Content-Type-Options": "nosniff",
        "Content-Disposition": 'inline; filename="%s"; filename*=UTF-8\'\'%s' % (
            safe_name, safe_name),
    }
    return FileResponse(str(info["path"]), media_type=info["mime_type"], headers=headers)
