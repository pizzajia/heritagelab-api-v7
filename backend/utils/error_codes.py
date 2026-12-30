"""统一错误码管理。

一个错误由三部分组成（对应计划书 6.5）：
- 业务错误码 code        ：给前端判断用的“内部编号”，例如 40101；
- HTTP 状态码 http_status ：给浏览器 / 网络层看的，例如 401；
- 默认中文提示 message    ：出错时给用户看的话。

为什么两者要分开？
HTTP 状态码只有几十个，表达不了“用户名已存在”和“用户名或密码错误”的区别；
业务错误码可以精确到具体场景，前端根据 code 显示对应文案。
注意：不能所有错误都返回 HTTP 200，否则浏览器、缓存、监控都无法识别出错。
"""
from typing import Dict, NamedTuple, Optional

# 今日 AI 额度已用完时，问答与生图要给出不同提示（计划书 6.5 要求）
QUOTA_CHAT = "chat"
QUOTA_IMAGE = "image"


class ErrorInfo(NamedTuple):
    """一条错误码的完整定义。"""

    code: int          # 业务错误码
    http_status: int   # 对应的 HTTP 状态码
    message: str       # 默认中文提示


# 内部错误码：单独定义，响应工具据此判断“是否为内部错误”
INTERNAL_ERROR_CODE = 50001

# 业务错误码表：新增错误码只需要在这里加一行
ERROR_CODES: Dict[int, ErrorInfo] = {
    0: ErrorInfo(0, 200, "success"),
    40001: ErrorInfo(40001, 400, "请求参数错误"),
    40002: ErrorInfo(40002, 400, "输入内容超长"),
    40003: ErrorInfo(40003, 400, "内容不合规"),
    # S12.4 后台安全：CSRF 缺失/无效或来源校验失败（HTTP 403）
    40004: ErrorInfo(40004, 403, "安全校验失败，请刷新页面后重试"),
    40101: ErrorInfo(40101, 401, "请先登录后继续操作。"),
    40102: ErrorInfo(40102, 401, "登录会话已失效，请重新登录"),
    40103: ErrorInfo(40103, 401, "用户名或密码错误"),
    40104: ErrorInfo(40104, 400, "注册参数不合法"),
    40301: ErrorInfo(40301, 403, "无权操作该作品"),
    40302: ErrorInfo(40302, 403, "AI 权限不足或服务未开通"),
    # S12.4 管理员权限：管理员用途会话有效但数据库角色不是 admin（HTTP 403）
    40303: ErrorInfo(40303, 403, "管理员权限不足"),
    40401: ErrorInfo(40401, 404, "资源不存在"),
    40901: ErrorInfo(40901, 409, "用户名已存在"),
    # S12.2 作品发布：同一张图片/同一件作品重复提交（稳定冲突，不暴露他人数据）
    40902: ErrorInfo(40902, 409, "该作品已发布，请勿重复提交"),
    41301: ErrorInfo(41301, 413, "上传文件过大"),
    41501: ErrorInfo(41501, 415, "文件类型不支持"),
    42901: ErrorInfo(42901, 429, "请求过于频繁，请稍后再试"),
    42902: ErrorInfo(42902, 429, "今日 AI 额度已用完，请明天再来"),
    50001: ErrorInfo(INTERNAL_ERROR_CODE, 500, "服务器内部错误"),
    # 图片已在上游生成成功，但本地保存/入库失败：额度已按成功计入，需要明确告知用户
    50002: ErrorInfo(50002, 500, "图片已生成，但本地保存失败，本次额度已计入"),
    # S12.1 图片上传：数据库尚未迁移（缺少 upload_record 表）时上传/读取暂不可用
    50310: ErrorInfo(50310, 503, "上传服务暂不可用，请稍后重试"),
    # S12.1 图片上传：本次上传的文件保存/登记失败（已清理残留文件，不扣任何额度）
    50311: ErrorInfo(50311, 500, "图片保存失败，请稍后重试"),
    # S12.4 后台功能：数据库尚未升级到 v13 结构时安全拒绝（HTTP 503）
    50312: ErrorInfo(50312, 503, "后台功能尚未启用，请先完成数据库升级"),
    50201: ErrorInfo(50201, 502, "AI 调用失败，请稍后再试"),
    50401: ErrorInfo(50401, 504, "AI 调用超时，请稍后再试"),
    # 图片生成“结果未知”：已占用额度，不能让用户直接重复生成（可能重复计费）
    50402: ErrorInfo(50402, 504, "图片生成结果暂未返回，本次已占用额度，请勿重复提交"),
}

# 未知错误码的兜底：绝不把内部细节暴露给用户
DEFAULT_ERROR = ErrorInfo(INTERNAL_ERROR_CODE, 500, "服务器内部错误")


def get_error(code: int) -> ErrorInfo:
    """根据业务错误码取出定义；不认识的码统一按 50001 处理。"""
    return ERROR_CODES.get(code, DEFAULT_ERROR)


def quota_exhausted_message(feature_type: str,
                            used: Optional[int] = None,
                            limit: Optional[int] = None) -> str:
    """生成 42902 的中文提示，区分“问答”和“生图”。

    参数：
        feature_type：QUOTA_CHAT（问答）或 QUOTA_IMAGE（生图）
        used / limit：可选，传了就在提示里显示（5/5）这样的用量
    """
    name = "AI 问答" if feature_type == QUOTA_CHAT else "AI 图片生成"
    if used is not None and limit is not None:
        return "今日 %s 次数已用完（%d/%d），请明天再来" % (name, used, limit)
    return "今日 %s 次数已用完，请明天再来" % name
