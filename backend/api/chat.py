"""AI 非遗问答接口（S10）。

POST /api/chat —— 需要登录。
- 身份只来自服务端会话（get_current_user），不接受前端传入 user_id；
- 额度、限流、上游调用都复用现有服务；
- 上游异常统一翻译成项目错误码：40302 未配置、50201 调用失败、50401 超时。
"""
from typing import Optional

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, field_validator

from backend import config
from backend.db import database
from backend.services import contest
from backend.middlewares.auth import get_current_user
from backend.models.schemas import UserOut
from backend.services import chat_service, deepseek_client, quota_service
from backend.utils.rate_limiter import SlidingWindowLimiter
from backend.utils.response import fail, ok

router = APIRouter(prefix="/api", tags=["chat"])

# 问答限流：每个 IP 每分钟 RATE_LIMIT_CHAT_PER_MIN 次（与计划书 7.5 一致）
chat_limiter = SlidingWindowLimiter(
    limit=config.RATE_LIMIT_CHAT_PER_MIN, window_seconds=60)


class ChatRequest(BaseModel):
    """问答请求：只允许 message、session_id、request_id 与可选 heritage_id。

    extra="forbid"：前端不能借请求体直接传文化资料、user_id 等额外字段；
    heritage_id 只接受正整数或 null（前端只传编号，资料由后端读正式数据库）。
    """

    model_config = ConfigDict(extra="forbid")

    message: str = ""
    session_id: str = ""
    # 前端为“同一次提交”生成的编号；重发时沿用，重复提交只处理一次
    request_id: str = ""
    # S11.2：来自非遗详情页的当前项目编号（可选，自由问答时不传）
    heritage_id: Optional[int] = None

    @field_validator("heritage_id", mode="before")
    @classmethod
    def _check_heritage_id(cls, value):
        if value is None:
            return None
        if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
            raise ValueError("非遗项目编号不合法")
        return value


@router.get("/contest/status")
def contest_status(current_user: UserOut = Depends(get_current_user)):
    with database.get_connection() as db:
        state = contest.snapshot(db, current_user.user_id)
        # Only the current user's last competition generation. No prompts or credentials.
        last = db.execute("""SELECT a.status,a.generated_image_id,a.error_code FROM contest_spend s
            JOIN ai_usage_log a ON a.request_id=s.rid AND a.user_id=s.uid
            WHERE s.uid=? AND s.kind='image' ORDER BY s.rowid DESC LIMIT 1""",
            (current_user.user_id,)).fetchone()
        state["last_image"] = dict(last) if last else None
        result = ok(state)
    result.headers["Cache-Control"] = "no-store"
    return result


@router.post("/chat")
def chat(payload: ChatRequest, request: Request,
         current_user: UserOut = Depends(get_current_user)) -> JSONResponse:
    """提交一次提问，返回回答、会话标识、来源标记与剩余额度。"""
    client_ip = request.client.host if request.client else "unknown"
    if not chat_limiter.allow(client_ip):
        return fail(42901, message="提问过于频繁，请稍后再试")

    try:
        data = chat_service.answer(
            current_user.user_id, payload.message, payload.session_id,
            request_id=payload.request_id, heritage_id=payload.heritage_id)
    except chat_service.ChatInputError as exc:
        # 空内容与超长分开提示，便于前端直接展示
        return fail(40002 if "过长" in str(exc) else 40001, message=str(exc))
    except chat_service.HeritageContextError as exc:
        return fail(40001, message=str(exc))
    except chat_service.RequestIdError as exc:
        return fail(40001, message=str(exc))
    except chat_service.InvalidSession:
        return fail(40001, message="会话不存在或已失效，请新建对话后重试")
    except chat_service.ChatBusyError:
        return fail(42901, message="这次提问正在处理中，请勿重复发送")
    except contest.Denied as exc:
        return fail(42902, message=str(exc))
    except quota_service.QuotaExhausted:
        return fail(42902, message="此项体验额度已用完。")
    except quota_service.QuotaLockTimeout:
        return fail(42901, message="当前访问较多，请稍后重试")
    except quota_service.QuotaStateError:
        return fail(40102, message="登录状态异常，请重新登录")
    except deepseek_client.UpstreamTimeout:
        return fail(50401)
    except deepseek_client.UpstreamError as exc:
        text = str(exc)
        from backend.services import personal
        if personal.active(current_user.user_id,"deepseek"):
            return fail(50201,message="个人 DeepSeek 调用失败，请检查密钥、余额和权限，未扣免费额度。")
        if not deepseek_client.is_configured():
            # 未配置密钥：普通用户只看到友好提示（不暴露变量名/路径），本次没有扣额度
            return fail(40302, message=deepseek_client.user_unavailable_message())
        return fail(50201, message=text if text and len(text) < 60 else "AI 调用失败，请稍后再试")
    except Exception:
        # 兜底：不把内部异常细节返回给前端
        return fail(50001)

    return ok(data)
