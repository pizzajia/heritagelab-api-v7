"""AI 非遗图片创作接口（S11）。

POST /api/generate-image —— 需要登录，复用认证、额度、限流与错误码。
GET  /api/image/options  —— 页面选项（现代设计方向与比例），不含任何密钥。
GET  /api/images/{id}    —— 受保护的图片读取/下载，只允许图片所属用户。

为什么图片不走 /static？
静态目录没有登录与归属校验，猜到文件名即可访问。生成图片属于私人内容，
统一由本接口按“ai_usage_log.generated_image_id + user_id”验证归属后返回。
"""
from fastapi import APIRouter, Depends, Request
from fastapi.responses import FileResponse, JSONResponse, Response
from pydantic import BaseModel, ConfigDict

from backend import config
from backend.services import contest
from backend.middlewares.auth import get_current_user
from backend.models.schemas import UserOut
from backend.services import image_service, image_storage, quota_service, seedream_client
from backend.utils.rate_limiter import SlidingWindowLimiter
from backend.utils.response import fail, ok

router = APIRouter(prefix="/api", tags=["image"])

# 生图限流：每 IP 每分钟 RATE_LIMIT_IMAGE_PER_MIN 次（计划书 6.6）
image_limiter = SlidingWindowLimiter(
    limit=config.RATE_LIMIT_IMAGE_PER_MIN, window_seconds=60)


class ImageRequest(BaseModel):
    """生图请求：只允许页面实际用到的字段，多余字段直接拒绝。"""

    model_config = ConfigDict(extra="forbid")

    prompt: str = ""
    heritage_id: int | None = None
    category: str = ""
    style: str = ""
    aspect: str = "1:1"
    optimize: bool = True
    final_prompt: str = ""
    request_id: str = ""


@router.get("/image/options")
def image_options(current_user: UserOut = Depends(get_current_user)) -> JSONResponse:
    """页面需要的设计选项与“是否已配置密钥”。"""
    from backend.services import personal
    options = image_service.options()
    if personal.active(current_user.user_id,"ark"):
        options["configured"] = True
    return ok(options)


@router.post("/generate-image")
def generate_image(payload: ImageRequest, request: Request,
                   current_user: UserOut = Depends(get_current_user)) -> JSONResponse:
    client_ip = request.client.host if request.client else "unknown"
    if not image_limiter.allow(client_ip):
        return fail(42901, message="创作请求过于频繁，请稍后再试")

    try:
        data = image_service.generate(
            current_user.user_id,
            payload.prompt,
            heritage_id=payload.heritage_id,
            category=payload.category,
            style=payload.style,
            aspect=payload.aspect,
            optimize=payload.optimize,
            final_prompt=payload.final_prompt,
            request_id=payload.request_id,
        )
    except image_service.ImageInputError as exc:
        return fail(exc.code, message=str(exc))
    except image_service.ImageProjectError as exc:
        return fail(40401, message=str(exc))
    except seedream_client.NotConfigured:
        # 未配置密钥：不扣额度、不伪造结果；只给普通用户友好的不可用提示
        return fail(40302, message=seedream_client.user_unavailable_message())
    except seedream_client.UpstreamError as exc:
        # 到达这里的只可能是“模型未校准 / 尺寸不支持”等配置类错误
        return fail(40302, message=str(exc))
    except image_service.ImagePending as exc:
        return fail(50402, message=str(exc))
    except image_service.ImageUnknown as exc:
        return fail(50402, message=str(exc))
    except image_service.ImageRejected as exc:
        return fail(40003, message=str(exc))
    except image_service.ImageUpstreamFailed as exc:
        details = {"reason": exc.reason} if exc.reason else None
        return fail(50201, message=str(exc), data=details)
    except image_service.ImageSaveError as exc:
        # 50002 是已登记的业务错误码，允许返回我们写好的中文提示
        return fail(50002, message=str(exc))
    except contest.Denied as exc:
        return fail(42902, message=str(exc))
    except quota_service.QuotaExhausted:
        return fail(42902, message="此项体验额度已用完。")
    except quota_service.QuotaLockTimeout:
        return fail(42901, message="当前访问较多，请稍后重试")
    except quota_service.QuotaStateError:
        return fail(40102, message="登录状态异常，请重新登录")
    except Exception:
        # 兜底：不把内部异常细节返回给前端
        return fail(50001)

    return ok(data)


@router.get("/images/{image_id}")
def get_image(image_id: str, download: int = 0,
              current_user: UserOut = Depends(get_current_user)) -> Response:
    """读取自己的生成图片；download=1 时以附件形式下载。"""
    try:
        info = image_service.get_image(current_user.user_id, image_id)
    except image_service.ImageNotFound:
        return fail(40401, message="图片不存在")

    try:
        path = image_storage.resolve_generated_path(info["path"])
    except Exception:
        return fail(40401, message="图片不存在")
    if not path.is_file():
        return fail(40401, message="图片不存在")

    headers = {"Cache-Control": "private, max-age=0, no-store"}
    filename = "generated-%s.png" % info["image_id"]
    if download:
        headers["Content-Disposition"] = 'attachment; filename="%s"' % filename
    return FileResponse(str(path), media_type=info.get("mime_type") or "image/png",
                        headers=headers)


@router.get("/image/result/{request_id}")
def image_result(request_id: str, current_user: UserOut = Depends(get_current_user)):
    uid = current_user.user_id
    if not image_service.REQUEST_ID_RE.fullmatch(request_id):
        return fail(40401)
    row = image_service._existing_usage(uid, request_id)
    if not row:
        return fail(40401)
    result = None
    if row["status"] == "success":
        if not row["generated_image_id"]:
            return fail(40401)
        try:
            result = image_service._image_payload(
                uid, row["generated_image_id"], duplicate=True, request_id=request_id)
        except image_service.ImageNotFound:
            return fail(40401)
    response = ok({"status": row["status"], "result": result})
    response.headers["Cache-Control"] = "private, no-store"
    return response
