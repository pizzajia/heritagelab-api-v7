"""AI 非遗图片创作业务编排（S11）。

流程（与计划书 3.4、5.4、6.8 一致）：
1. 校验登录用户、输入、非遗项目、创作类型、风格与尺寸；
2. 未配置密钥：直接提示配置缺失，不预留额度；
3. 事务内预留 1 次生图额度（pending），同一 request_id 不会重复调用；
4. 本地规则拼装提示词（不调用 DeepSeek，不额外消耗问答额度）；
5. 调用 Seedream 适配器（可整体替换，测试不会访问真实网络）；
6. 成功：Pillow 校验 → 转 PNG → 随机文件名落盘 → 写 file_record 与 generated_image
   → 同一事务把额度置 success 并回填 generated_image_id；
7. 明确失败：failed（释放额度）；超时/无法确认：unknown（继续占用，禁止自动重试）。

不在这里做的事：HTTP 状态码、Cookie、静态页面。
"""
import hashlib
import logging
import re
import uuid

from backend import config
from backend.db import database
from backend.services import heritage_service, image_storage, quota_service, seedream_client
from backend.utils import time_utils

logger = logging.getLogger(__name__)

# 诊断日志只记录非敏感字段：请求编号、模型、HTTP 状态、上游错误码与归类；
# 不写 API Key、提示词、请求体或上游错误正文。
def _log_upstream_failure(request_id, exc, stage="generate", category=""):
    diag = exc.diagnostic()
    logger.warning(
        "Seedream 诊断 stage=%s request_id=%s model=%s http_status=%s upstream_code=%s "
        "category=%s uncertain=%s sensitive=%s",
        stage, request_id, config.ARK_IMAGE_MODEL,
        diag["http_status"] if diag["http_status"] is not None else "-",
        diag["upstream_code"] or "-",
        category or diag["category"], diag["uncertain"], diag["sensitive"])


def _log_image_data_failure(request_id, stage, reason):
    logger.warning(
        "Seedream 诊断 stage=%s request_id=%s model=%s http_status=- upstream_code=- "
        "category=image_data reason=%s",
        stage, request_id, config.ARK_IMAGE_MODEL, reason or "-")


MAX_PROMPT_LENGTH = 500          # 创作描述上限（计划书 3.4）
MAX_FINAL_PROMPT_LENGTH = 700    # 允许用户手动编辑后的提示词上限
MAX_REFERENCE_CHARS = 120        # 纹样/色彩参考截断长度，避免提示词过长

# 创作类型：现代设计方向，不属于官方非遗分类
CREATION_TYPES = {
    "illustration": {"label": "国风插画", "phrase": "以国风插画的形式呈现"},
    "poster": {"label": "文化海报", "phrase": "设计成一张文化主题海报，保留标题留白区域"},
    "tote": {"label": "文创帆布包", "phrase": "设计帆布包正面图案，考虑印染效果与边缘留白"},
    "phone_case": {"label": "手机壳", "phrase": "设计手机壳背面图案，注意摄像头开孔位置"},
    "bookmark": {"label": "书签", "phrase": "设计竖长条书签，构图简洁、适合小尺寸印刷"},
    "packaging": {"label": "包装设计", "phrase": "设计产品包装主视觉，留出品牌与说明文字区域"},
    "decor": {"label": "装饰画", "phrase": "设计适合悬挂的装饰画，画面完整、可独立欣赏"},
    "free": {"label": "自由创作", "phrase": "自由创作，突出非遗元素与现代审美的结合"},
}

STYLES = {
    "traditional": {"label": "传统国风", "phrase": "传统国风，典雅含蓄"},
    "new_chinese": {"label": "新中式", "phrase": "新中式，传统元素与现代构成结合"},
    "ink": {"label": "水墨写意", "phrase": "水墨写意，墨色浓淡相宜，留白充分"},
    "gongbi": {"label": "工笔重彩", "phrase": "工笔重彩，线条细致，色彩层次丰富"},
    "minimal": {"label": "现代极简", "phrase": "现代极简，图形概括，色彩克制"},
    "oriental": {"label": "东方美学", "phrase": "东方美学，讲究对称、节奏与意境"},
}

# 请求编号：8–64 位字母/数字/下划线/连字符（与问答一致）
REQUEST_ID_RE = re.compile(r"^[A-Za-z0-9_-]{8,64}$")

# 进程内的“请求编号 → 参数指纹”，用于重启前尽早发现同号不同参；
# 服务重启后由 ai_usage_log 的唯一索引继续保证“不重复调用、不重复扣减”。
_BOUND = {}
_BOUND_MAX = 500


class ImageInputError(Exception):
    """输入不合法（空、超长、比例/类型不支持等）。"""

    def __init__(self, message, code=40001):
        super().__init__(message)
        self.code = code


class ImageProjectError(Exception):
    """非遗项目不存在。"""


class ImagePending(Exception):
    """同一请求仍在处理中或结果暂未返回：不能重复调用上游。"""


class ImageUnknown(Exception):
    """超时/结果未知：额度继续占用。"""


class ImageRejected(Exception):
    """上游内容审核拒绝。"""


class ImageUpstreamFailed(Exception):
    """上游明确失败（已释放额度）。"""

    def __init__(self, message, reason=None):
        super().__init__(message)
        self.reason = reason


class ImageSaveError(Exception):
    """上游已成功但本地保存/入库失败。"""

    def __init__(self, message, occupied=True):
        super().__init__(message)
        self.occupied = occupied


class ImageNotFound(Exception):
    """图片不存在，或不属于当前用户。"""


def _digest(payload):
    raw = "|".join("%s=%s" % (key, payload.get(key)) for key in sorted(payload))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _remember(request_id, user_id, digest):
    if len(_BOUND) >= _BOUND_MAX:
        _BOUND.pop(next(iter(_BOUND)), None)
    _BOUND[request_id] = {"user_id": user_id, "digest": digest}


def _check_bound(request_id, user_id, digest):
    bound = _BOUND.get(request_id)
    if not bound:
        return
    if bound["user_id"] != user_id:
        raise ImageInputError("请求编号已被占用，请重新提交")
    if bound["digest"] != digest:
        raise ImageInputError("该请求编号已用于其它创作参数，请重新提交")


def category_label(key):
    return CREATION_TYPES.get(key, CREATION_TYPES["free"])["label"]


def style_label(key):
    return STYLES.get(key, STYLES["traditional"])["label"]


def build_prompt(user_prompt, heritage=None, category="free", style="traditional",
                 optimize=True):
    """本地规则拼装提示词：不调用任何 AI 接口。

    明确区分“传统文化事实”与“现代设计建议”：纹样、色彩只作为参考，
    并提示不要把生成图当作文物复刻。
    """
    text = (user_prompt or "").strip()
    if not optimize:
        return text

    kind = CREATION_TYPES.get(category, CREATION_TYPES["free"])
    mood = STYLES.get(style, STYLES["traditional"])
    parts = ["创作主题：%s" % text]

    if heritage:
        name = (heritage.get("name") or "").strip()
        group = (heritage.get("category") or "").strip()
        if name:
            parts.append("非遗参考项目：%s%s" % (name, "（%s）" % group if group else ""))
        pattern = (heritage.get("pattern") or "").strip()
        if pattern:
            parts.append("传统纹样参考：%s" % pattern[:MAX_REFERENCE_CHARS])
        color = (heritage.get("color") or "").strip()
        if color:
            parts.append("传统色彩参考：%s" % color[:MAX_REFERENCE_CHARS])

    parts.append("创作类型：%s（%s）" % (kind["label"], kind["phrase"]))
    parts.append("视觉风格：%s（%s）" % (mood["label"], mood["phrase"]))
    parts.append("画面要求：构图完整、层次清晰、留白得当，适合现代设计使用；"
                 "传统元素作为设计参考，不追求文物复刻。")
    return "\n".join(parts)


def _normalize_input(user_id, prompt, heritage_id, category, style, aspect,
                     optimize, final_prompt, request_id):
    text = (prompt or "").strip()
    if not text:
        raise ImageInputError("请先填写创作描述")
    if len(text) > MAX_PROMPT_LENGTH:
        raise ImageInputError("创作描述过长，请控制在 %d 字以内" % MAX_PROMPT_LENGTH,
                              code=40002)

    if category and category not in CREATION_TYPES:
        raise ImageInputError("不支持的创作类型")
    if style and style not in STYLES:
        raise ImageInputError("不支持的风格")

    key = (aspect or "1:1").strip()
    if key not in seedream_client.ASPECT_LABELS:
        raise ImageInputError("不支持的图片比例，请选择方形、横版或竖版")

    edited = (final_prompt or "").strip()
    if len(edited) > MAX_FINAL_PROMPT_LENGTH:
        raise ImageInputError("最终提示词过长，请控制在 %d 字以内" % MAX_FINAL_PROMPT_LENGTH,
                              code=40002)

    rid = (request_id or "").strip()
    if rid and not REQUEST_ID_RE.match(rid):
        raise ImageInputError("请求编号格式不正确")
    if not rid:
        rid = uuid.uuid4().hex

    project = None
    pid = heritage_id
    if pid in (None, "", 0, "0"):
        pid = 0
    else:
        try:
            pid = int(pid)
        except (TypeError, ValueError):
            raise ImageInputError("非遗项目编号不正确")
        if pid <= 0:
            raise ImageProjectError("非遗项目不存在")
        project = heritage_service.get_heritage(pid)
        if project is None:
            raise ImageProjectError("非遗项目不存在")

    return {
        "prompt": text,
        "heritage_id": pid,
        "project": project,
        "category": category or "free",
        "style": style or "traditional",
        "aspect": key,
        "optimize": bool(optimize),
        "final_prompt": edited,
        "request_id": rid,
    }


def _image_payload(user_id, image_id, db_path=None, moment=None, duplicate=False,
                   request_id=""):
    """按图片 id 组装返回体；只能读出所属用户自己的图片。"""
    with database.get_connection(db_path) as conn:
        row = conn.execute(
            "SELECT g.id, g.file_id, g.prompt, g.optimized_prompt, g.model, g.size, "
            "       g.created_at, f.filename, f.mime_type "
            "FROM generated_image g JOIN file_record f ON f.id = g.file_id "
            "WHERE g.id = ?", (int(image_id),)).fetchone()
        if row is None:
            raise ImageNotFound("图片不存在")
        owners = conn.execute(
            "SELECT DISTINCT user_id FROM ai_usage_log "
            "WHERE generated_image_id = ? AND feature_type = 'image'",
            (int(image_id),)).fetchall()
    owner_ids = {item["user_id"] for item in owners}
    if not owner_ids or owner_ids != {user_id}:
        # 不区分“不存在”和“别人的图片”，避免探测
        raise ImageNotFound("图片不存在")

    snapshot = quota_service.get_quota_snapshot(user_id, db_path=db_path, moment=moment)
    return {
        "image_id": row["id"],
        "file_id": row["file_id"],
        "image_url": "/api/images/%d" % row["id"],
        "prompt": row["prompt"],
        "optimized_prompt": row["optimized_prompt"],
        "model": row["model"],
        "size": row["size"],
        "created_at": row["created_at"],
        "request_id": request_id,
        "duplicate": duplicate,
        "quota": {
            "remaining_chat": snapshot["chat"]["remaining"],
            "remaining_image": snapshot["image"]["remaining"],
        },
    }


def _existing_usage(user_id, request_id, db_path=None):
    with database.get_connection(db_path) as conn:
        return conn.execute(
            "SELECT status, generated_image_id FROM ai_usage_log "
            "WHERE request_id = ? AND user_id = ? AND feature_type = 'image'",
            (request_id, user_id)).fetchone()


def generate(user_id, prompt, heritage_id=None, category="", style="", aspect="1:1",
             optimize=True, final_prompt="", request_id="", db_path=None,
             moment=None, client=None):
    """完成一次图片创作。调用方负责把异常翻译成统一错误响应。"""
    data = _normalize_input(user_id, prompt, heritage_id, category, style, aspect,
                            optimize, final_prompt, request_id)
    rid = data["request_id"]
    digest = _digest({
        "prompt": data["prompt"],
        "heritage_id": data["heritage_id"],
        "category": data["category"],
        "style": data["style"],
        "aspect": data["aspect"],
        "optimize": data["optimize"],
        "final_prompt": data["final_prompt"],
    })
    _check_bound(rid, user_id, digest)

    # 未配置密钥：不预留额度、不调用上游、不生成占位图
    from backend.services import personal
    key = personal.resolve(user_id, "image", db_path)
    if not key and not seedream_client.is_configured():
        raise seedream_client.NotConfigured(seedream_client.describe_missing_config())

    model = config.ARK_IMAGE_MODEL
    size = seedream_client.size_for(data["aspect"], model)
    if data["final_prompt"]:
        final_text = data["final_prompt"]
    else:
        final_text = build_prompt(data["prompt"], data["project"], data["category"],
                                  data["style"], data["optimize"])
    # 即使前端传了编辑后的提示词，也要把比例写清楚，确保出图方向可控
    if seedream_client.ASPECT_LABELS[data["aspect"]] not in final_text:
        final_text = "%s\n画面比例：%s（%s）" % (
            final_text, data["aspect"], seedream_client.ASPECT_LABELS[data["aspect"]])
    if len(final_text) > MAX_FINAL_PROMPT_LENGTH:
        raise ImageInputError("最终提示词过长，请控制在 %d 字以内" % MAX_FINAL_PROMPT_LENGTH,
                              code=40002)

    reservation = quota_service.reserve_quota(
        user_id, "image", rid, db_path=db_path, moment=moment,
        provider="personal_ark" if key else "volcengine_ark", model=model)
    if not reservation.get("should_call", False):
        row = _existing_usage(user_id, rid, db_path)
        status = row["status"] if row is not None else reservation.get("status")
        if status == "success" and row and row["generated_image_id"]:
            # 同一请求已经成功：回放已有图片，不重复调用、不重复扣减
            _remember(rid, user_id, digest)
            return _image_payload(user_id, row["generated_image_id"], db_path,
                                  moment, duplicate=True, request_id=rid)
        if status in ("pending", "unknown"):
            raise ImagePending("该请求仍在处理或结果暂未返回，请勿重复提交")
        raise ImageUpstreamFailed("上一次生成已明确失败，请使用新的请求编号重新创作")

    _remember(rid, user_id, digest)

    from functools import partial
    caller = client or seedream_client.generate
    if key:
        caller = partial(caller, api_key=key, base_url="https://ark.cn-beijing.volces.com/api/v3")
    try:
        result = caller(final_text, size)
    except seedream_client.NotConfigured:
        # 预留后才发现未配置（例如运行中清空了密钥）：释放这次预留
        quota_service.finish_quota(user_id, rid, "failed", db_path=db_path,
                                   moment=moment, error_code=40302)
        raise
    except seedream_client.UpstreamTimeout as exc:
        _log_upstream_failure(rid, exc, stage="generate_timeout")
        quota_service.finish_quota(user_id, rid, "unknown", db_path=db_path, moment=moment)
        raise ImageUnknown("图片生成结果暂未返回，本次已占用额度，请勿重复提交")
    except seedream_client.UpstreamError as exc:
        _log_upstream_failure(rid, exc, stage="generate")
        if exc.uncertain:
            # 5xx / 网络中断 / 响应不完整：无法确认是否已生成，保留 unknown
            quota_service.finish_quota(user_id, rid, "unknown", db_path=db_path,
                                       moment=moment)
            raise ImageUnknown("图片生成结果暂未返回，本次已占用额度，请勿重复提交")
        quota_service.finish_quota(user_id, rid, "failed", db_path=db_path,
                                   moment=moment, error_code=40003 if exc.sensitive else 50201)
        if exc.sensitive:
            raise ImageRejected("创作描述或生成结果未通过内容审核，本次未消耗额度")
        category = exc.diagnostic()["category"]
        if key and category in ("auth","account_overdue","permission_or_access"):
            raise ImageUpstreamFailed("请检查个人火山方舟密钥、余额及模型权限，未扣免费额度。")
        if category in ("auth", "account_overdue", "permission_or_access"):
            from backend.services import contest
            contest.pause("image")
        if category == "account_overdue":
            raise ImageUpstreamFailed(
                "图片生成失败，生图服务账号欠费。请联系站点管理员处理，本次未扣站内额度。",
                reason="account_overdue")
        # 返回本地分类，绝不传出上游正文、凭据或请求参数。
        notice = {"auth": "生图鉴权失败，已暂停服务。",
                  "permission_or_access": "模型访问受限，已暂停服务。",
                  "quota_or_rate_limit": "模型限流或服务额度不足。",
                  "model_or_endpoint": "模型或接入点当前不可用。",
                  "request_parameter": "模型未接受生图参数，请联系管理员。"}
        raise ImageUpstreamFailed(notice.get(category, "图片生成失败，请联系管理员核查"), reason=category)
    except Exception as exc:
        logger.warning("Image response error rid=%s type=%s", rid, type(exc).__name__)
        # 未知异常同样无法确认上游是否已生成，按 unknown 保守处理
        quota_service.finish_quota(user_id, rid, "unknown", db_path=db_path, moment=moment)
        raise ImageUnknown("图片生成结果暂未返回，本次已占用额度，请勿重复提交")

    # 取得图片数据：优先 base64，其次安全下载临时链接
    try:
        if result.get("b64_json"):
            raw = seedream_client.decode_b64(result["b64_json"])
        else:
            raw = image_storage.fetch_image_url(result.get("url"))
    except seedream_client.UpstreamError as exc:
        stage = "decode_b64" if result.get("b64_json") else "fetch_image"
        _log_upstream_failure(rid, exc, stage=stage, category="image_data")
        quota_service.finish_quota(user_id, rid, "failed", db_path=db_path,
                                   moment=moment, error_code=50201)
        raise ImageUpstreamFailed("上游返回的图片数据无法使用", reason="image_data")
    except image_storage.StorageError as exc:
        # 已拿到响应但图片不可用：按计划书属于明确失败，不落盘
        _log_image_data_failure(rid, "fetch_image", exc.reason)
        quota_service.finish_quota(user_id, rid, "failed", db_path=db_path,
                                   moment=moment, error_code=50201)
        raise ImageUpstreamFailed("上游返回的图片无法下载或格式不受支持", reason="image_data")

    try:
        stored = image_storage.store_image(raw, moment=moment)
    except image_storage.StorageError as exc:
        if exc.reason == "io":
            # 上游已成功（可能已计费），本地写盘失败：额度按 success 计入，避免白送一次
            _log_image_data_failure(rid, "store_image", exc.reason)
            quota_service.finish_quota(user_id, rid, "success", db_path=db_path,
                                       moment=moment)
            raise ImageSaveError("图片已生成，但本地保存失败；本次额度已按成功计入，"
                                 "请稍后重试或联系维护者")
        _log_image_data_failure(rid, "store_image", exc.reason)
        quota_service.finish_quota(user_id, rid, "failed", db_path=db_path,
                                   moment=moment, error_code=50201)
        raise ImageUpstreamFailed("上游返回的图片格式或尺寸不符合要求", reason="image_data")

    now_text = time_utils.format_datetime(time_utils.now_cn(moment))
    try:
        with database.transaction(db_path, immediate=True) as conn:
            cursor = conn.execute(
                "INSERT INTO file_record (filename, stored_name, path, size, mime_type, "
                "sha256, source, created_at) VALUES (?, ?, ?, ?, ?, ?, 'generated', ?)",
                (stored["filename"], stored["stored_name"], stored["path"],
                 stored["size"], stored["mime_type"], stored["sha256"], now_text))
            file_id = cursor.lastrowid
            cursor = conn.execute(
                "INSERT INTO generated_image (file_id, prompt, optimized_prompt, model, "
                "size, created_at) VALUES (?, ?, ?, ?, ?, ?)",
                (file_id, data["prompt"], final_text, result.get("model") or model,
                 result.get("size") or size, now_text))
            image_id = cursor.lastrowid
            # 额度结算与图片入库在同一事务：要么都成功，要么都回滚
            quota_service.finish_quota(user_id, rid, "success", db_path=db_path,
                                       moment=moment, generated_image_id=image_id,
                                       conn=conn)
    except Exception:
        logger.warning("图片已生成但入库失败（额度按成功计入）")
        try:
            quota_service.finish_quota(user_id, rid, "success", db_path=db_path,
                                       moment=moment)
        except Exception:
            logger.warning("图片入库失败后，额度结算也失败，请人工核对")
        # 物理文件没有数据库记录，删除以免留下孤立文件
        try:
            image_storage.resolve_generated_path(stored["path"]).unlink()
        except Exception:
            pass
        raise ImageSaveError("图片已生成，但保存记录失败；本次额度已按成功计入，"
                             "请稍后重试或联系维护者")

    return _image_payload(user_id, image_id, db_path, moment, request_id=rid)


def get_image(user_id, image_id, db_path=None):
    """读取自己的生成图片（不存在或不属于自己时抛 ImageNotFound）。"""
    try:
        value = int(image_id)
    except (TypeError, ValueError):
        raise ImageNotFound("图片不存在")
    payload = _image_payload(user_id, value, db_path)
    with database.get_connection(db_path) as conn:
        row = conn.execute(
            "SELECT path, filename, mime_type FROM generated_image g "
            "JOIN file_record f ON f.id = g.file_id WHERE g.id = ?",
            (value,)).fetchone()
    if row is None:
        raise ImageNotFound("图片不存在")
    payload.update({
        "path": row["path"],
        "filename": row["filename"],
        "mime_type": row["mime_type"],
    })
    return payload


def options():
    """返回页面需要的现代设计选项与当前服务配置状态（不含任何密钥）。"""
    return {
        "configured": seedream_client.is_configured(),
        "model": config.ARK_IMAGE_MODEL,
        "aspects": [
            {"value": key, "label": seedream_client.ASPECT_LABELS[key]}
            for key in ("1:1", "4:3", "3:4")
        ],
        "categories": [{"value": key, "label": item["label"]}
                       for key, item in CREATION_TYPES.items()],
        "styles": [{"value": key, "label": item["label"]}
                   for key, item in STYLES.items()],
        "prompt_limit": MAX_PROMPT_LENGTH,
    }
