"""每日 AI 额度查询接口（S7.1）。

GET /api/ai/quota —— 需要登录。
- 用户身份只来自 get_current_user（服务端会话），不接收前端传入的 user_id；
- 日期只由后端按北京时间计算，不接收前端传入的日期；
- 本接口只读，不写 ai_usage_log，因此重复查询不会消耗额度；
- 额度用尽时依然返回 200（remaining = 0），42902 留给真正消耗额度的 AI 接口。
"""
from fastapi import APIRouter, Depends
from fastapi.responses import JSONResponse

from backend import config
from backend.middlewares.auth import get_current_user
from backend.models.schemas import UserOut
from backend.services import quota_service
from backend.utils.response import ok

router = APIRouter(prefix="/api/ai", tags=["quota"])


@router.get("/quota/limits")
def get_quota_limits() -> JSONResponse:
    """每日额度上限（公开只读，不含任何密钥），供登录/注册页展示与后端保持一致。"""
    return ok({
        "chat": config.AI_QUOTA_CHAT_PER_DAY,
        "image": config.AI_QUOTA_IMAGE_PER_DAY,
        "timezone": config.QUOTA_TIMEZONE,
    })


@router.get("/quota")
def get_quota(current_user: UserOut = Depends(get_current_user)) -> JSONResponse:
    """返回当前登录用户当天的问答与生图额度。"""
    data = quota_service.get_quota_snapshot(current_user.user_id)
    from backend.services import personal
    for kind, provider in (("chat","deepseek"),("image","ark")):
        data[kind]["personal"] = personal.active(current_user.user_id, provider)
    return ok(data)
