"""健康检查接口。"""
from fastapi import APIRouter
from fastapi.responses import JSONResponse

from backend.db.setup_site import evaluate_readiness
from backend.utils.response import ok

router = APIRouter()


@router.get("/api/health", tags=["health"])
def health_check() -> JSONResponse:
    """返回统一 JSON 结构，用于确认后端运行状态。

    S2 起复用 backend/utils/response.py 的 ok()，
    返回结构与之前完全一致：{"code": 0, "message": "服务运行正常", "data": {"status": "ok"}}。
    """
    return ok({"status": "ok"}, message="服务运行正常")


@router.get("/api/ready", tags=["health"])
def readiness_check() -> JSONResponse:
    """/api/ready：非遗数据就绪检查（只读，不写入数据库）。

    - ready（200）      ：数据完整一致；
    - degraded（200）   ：已有可用非遗资料，但存在同步差异/资料源不可用；
    - unavailable（503）：没有可用非遗资料（空库初始化失败、资料源缺失或数据库读取异常）。
    只返回安全摘要（状态、数量、固定中文提示与原因代码），不暴露文件路径、
    数据库结构、密钥或异常堆栈。服务存活检查仍使用 /api/health。
    """
    data = evaluate_readiness()
    if not data["ready"]:
        return JSONResponse(
            status_code=503,
            content={"code": 50301, "message": data["message"], "data": data},
        )
    return ok(data, message=data["message"])
