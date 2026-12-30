"""Authenticated, bounded local papercut processing."""
import base64
import threading
import uuid

from fastapi import APIRouter, Depends, File, Form, UploadFile
from fastapi.responses import Response
from starlette.concurrency import run_in_threadpool

from backend.middlewares.auth import get_current_user
from backend.models.schemas import UserOut
from backend.services import papercut_art, papercut_references
from backend.services import personal, papercut_drafts, papercut_local_ai, papercut_segmentation, papercut_vision, quota_service
from backend.utils.rate_limiter import SlidingWindowLimiter
from backend.utils.response import fail, ok
from prototype.papercut import imaging, pipeline, render
from prototype.papercut.errors import PapercutError

router = APIRouter(prefix="/api/papercut", tags=["papercut"])
limiter = SlidingWindowLimiter(limit=6, window_seconds=60)
processing = threading.BoundedSemaphore(2)


def generate(raw, filename, mime, difficulty, method, threshold, vision=None, selection=None,
             complex_background=False, local_ai=False, style="plain", layout="auto", online=True):
    crop = None
    if selection or (vision and vision["bbox"]):
        source = imaging.load_and_normalize(raw, filename, mime)["image"]
        w, h = source.size
        left, top, right, bottom = selection or vision["bbox"]
        crop = (max(0, left - 30) * w / 1000, max(0, top - 30) * h / 1000,
                min(1000, right + 30) * w / 1000, min(1000, bottom + 30) * h / 1000)
    extractor = (papercut_local_ai.saliency_subject if local_ai else
                 papercut_segmentation.grabcut_subject if complex_background else None)
    result = pipeline.analyze_and_design(
        raw, filename=filename, content_type=mime, difficulty=difficulty,
        method=method, threshold_offset=threshold, crop=crop,
        subject_extractor=extractor, include_tutorial=False)
    master = result["master"]
    master["job_id"] = "pc_" + uuid.uuid4().hex
    master["source"]["privacy"] = "参考图片仅用于本次请求处理"
    master["subject"]["extraction"] = result["extracted"]["quality"].get("extraction")
    if master["subject"]["extraction"] == "u2netp_saliency":
        master["subject"]["recognition_mode"] = "local_ai_saliency"
        master["subject"]["ai_vision_used"] = True
        master["subject"]["local_model"] = "u2netp"
    if vision:
        master["subject"]["label"] = vision["subject"]
        master["subject"]["recognition_mode"] = "vision_assisted"
        master["subject"]["ai_vision_used"] = True
        master["subject"]["vision_features"] = vision["features"]
    # 剪裁操作用于内部结构校验，不向工坊发送教学数据。
    for key in ("cut_operations", "tools", "safety_notes"):
        master.pop(key, None)
    if style == "plain":
        preview = render.render_structure_svg(master)
        svg, png = render.render_final_svg(master), render.render_final_png(master)
    else:
        reference = papercut_references.lookup(style, online)
        svg, png, composition = papercut_art.compose(master, reference, layout)
        preview = svg
        master["art"] = {**reference, "composition": composition}
        master["art"]["validation_scope"] = "结构校验仅适用于原图轮廓，风格图用于数字展示"
    return {
        "mode": ("vision_assisted" if vision else "local_ai"
                 if master["subject"]["extraction"] == "u2netp_saliency" else "local"),
        "master": master,
        "preview": preview,
        "final_svg": svg,
        "final_png": base64.b64encode(png).decode("ascii"),
    }


@router.get("/options")
def get_options(user: UserOut = Depends(get_current_user)):
    return ok({"vision_available": papercut_vision.available(personal.active(user.user_id,"ark")), "local_available": True,
               "local_ai_available": papercut_local_ai.available()})


@router.get("/drafts")
def list_drafts(user: UserOut = Depends(get_current_user)):
    response = ok({"owner": user.user_id, "items": papercut_drafts.list_saved(user.user_id)})
    response.headers["Cache-Control"] = "private, no-store"
    return response


@router.post("/drafts")
async def save_draft(file: UploadFile = File(...), expected_owner: int = Form(...),
                     user: UserOut = Depends(get_current_user)):
    try:
        if expected_owner != user.user_id:
            return fail(40101, message="登录账号已变化，请重新生成")
        raw = await file.read(papercut_drafts.MAX_BYTES + 1)
        if len(raw) > papercut_drafts.MAX_BYTES:
            return fail(41301)
        draft = await run_in_threadpool(papercut_drafts.save, user.user_id, raw)
        return ok({"id": draft}, message="已私有保存")
    except ValueError as exc:
        return fail(40001, message=str(exc))
    finally:
        await file.close()


@router.get("/drafts/{draft_id}")
def read_draft(draft_id: str, user: UserOut = Depends(get_current_user)):
    data = papercut_drafts.read(user.user_id, draft_id)
    if data is None:
        return fail(40401)
    return Response(data, media_type="image/png", headers={"Cache-Control": "private, no-store"})


@router.delete("/drafts/{draft_id}")
def delete_draft(draft_id: str, user: UserOut = Depends(get_current_user)):
    if not papercut_drafts.delete(user.user_id, draft_id):
        return fail(40401)
    return ok(message="已删除私有作品")


def analyze_vision(raw, filename, mime, user_id, request_id):
    normalized = imaging.load_and_normalize(raw, filename, mime)
    key = personal.resolve(user_id,"vision")
    reservation = quota_service.reserve_quota(
        user_id, "chat", request_id, provider="personal_ark" if key else "volcengine_ark",
        model=papercut_vision.model_name())
    if not reservation.get("should_call"):
        raise papercut_vision.VisionError("该分析请求已提交，请勿重复请求")
    try:
        vision = papercut_vision.analyze(normalized["image"], api_key=key)
    except papercut_vision.VisionTimeout:
        quota_service.finish_quota(user_id, request_id, "timeout", error_code=50401)
        raise
    except papercut_vision.VisionUnavailable:
        quota_service.finish_quota(user_id, request_id, "failed", error_code=40302)
        raise
    except papercut_vision.VisionError:
        quota_service.finish_quota(user_id, request_id, "failed", error_code=50201)
        raise
    quota_service.finish_quota(user_id, request_id, "success")
    return vision


@router.post("/generate")
async def generate_papercut(
    file: UploadFile = File(...),
    difficulty: str = Form("beginner"),
    method: str = Form("auto"),
    threshold: int = Form(0),
    use_vision: bool = Form(False),
    request_id: str = Form(""),
    selection: str = Form(""),
    expected_owner: int = Form(0),
    user: UserOut = Depends(get_current_user),
    complex_background: bool = Form(False),
    local_ai: bool = Form(False),
    style: str = Form("yangzhou"),
    layout: str = Form("auto"),
):
    # Direct Python callers can omit FastAPI Form parameters.
    style = style if isinstance(style, str) else "yangzhou"
    layout = layout if isinstance(layout, str) else "auto"
    if style not in papercut_references.PROFILES or layout not in ("auto", "wings", "flowers"):
        await file.close()
        return fail(40001, message="请选择有效的剪纸风格和构图")
    if expected_owner and expected_owner != user.user_id:
        await file.close()
        return fail(40101, message="登录账号已变化，请重新操作")
    if difficulty not in {"beginner", "intermediate", "fine"} or method not in {"auto", "fold", "single"}:
        await file.close()
        return fail(40001, message="请选择有效的剪纸难度和方法")
    if not -40 <= threshold <= 40:
        await file.close()
        return fail(40001, message="主体提取调整值超出范围")
    selected = None
    if selection:
        try:
            selected = [int(value) for value in selection.split(",")]
            if len(selected) != 4 or any(not 0 <= value <= 1000 for value in selected):
                raise ValueError()
            if selected[0] >= selected[2] or selected[1] >= selected[3]:
                raise ValueError()
        except ValueError:
            await file.close()
            return fail(40001, message="主体裁剪区域无效")
    if not limiter.allow("user:%d" % user.user_id):
        await file.close()
        return fail(42901)
    if not processing.acquire(blocking=False):
        await file.close()
        return fail(42901, message="剪纸工坊正在处理其他图片，请稍后重试")
    try:
        raw = await file.read(imaging.MAX_UPLOAD_BYTES + 1)
        if len(raw) > imaging.MAX_UPLOAD_BYTES:
            return fail(41301)
        try:
            vision = None
            if use_vision:
                if not papercut_vision.available(personal.active(user.user_id,"ark")):
                    return fail(40302, message="视觉分析尚未配置，请使用本地模式")
                try:
                    request_id = str(uuid.UUID(request_id))
                except ValueError:
                    return fail(40001, message="无效的分析请求编号")
                vision = await run_in_threadpool(
                    analyze_vision, raw, file.filename or "", file.content_type or "",
                    user.user_id, request_id)
            data = await run_in_threadpool(
                generate, raw, file.filename or "", file.content_type or "",
                difficulty, method, threshold, vision, selected,
                complex_background is True or bool(vision and vision["bbox"]), local_ai is True,
                style, layout)
        except PapercutError as exc:
            suffix = "。本次视觉分析已完成并计入问答额度。" if vision else ""
            return fail(40001, message=str(exc) + suffix, data={"reason": exc.reason})
        except quota_service.QuotaExhausted:
            return fail(42902, message="今日 AI 问答额度不足，请使用本地模式")
        except quota_service.QuotaLockTimeout:
            return fail(50310, message="额度服务暂不可用，请稍后重试")
        except quota_service.QuotaStateError:
            return fail(40001, message="额度请求状态异常，请重新操作")
        except papercut_vision.VisionTimeout as exc:
            return fail(50401, message=str(exc))
        except papercut_vision.VisionUnavailable as exc:
            return fail(40302, message=str(exc))
        except papercut_vision.VisionError as exc:
            return fail(50201, message=str(exc))
        response = ok(data)
        response.headers["Cache-Control"] = "private, no-store"
        return response
    finally:
        processing.release()
        await file.close()
