"""AI 非遗问答的业务编排（S10）。

职责边界：
- 校验输入与会话归属；
- 从本站 SQLite 检索 1–3 条相关非遗资料，拼进本轮上下文；
- 复用 quota_service 做额度预留与结算（一次性预留，内部重试不重复扣）；
- 调用可替换的上游客户端（默认 backend.services.deepseek_client）；
- 保存问答记录与来源标记。

不在这里做的事：HTTP 状态码、Cookie、静态资源。
"""
import hashlib
import logging
import re
import uuid

from backend.db import database
from backend.services import contest, deepseek_client, heritage_service, quota_service
from backend.utils import time_utils

logger = logging.getLogger(__name__)

MAX_MESSAGE_LENGTH = 1000          # 单条提问上限
MAX_HISTORY_ROUNDS = 6             # 最多带入最近 6 轮
MAX_HISTORY_CHARS = 2000           # 每条历史最多 2000 字
MATCH_LIMIT = 3                    # 最多匹配 3 条站内资料
EMPTY_REPLY = "（本次没有获得有效回答，请稍后重试。）"

# 简称 / 关键词映射（S12.1 修复）：键是正式库 heritage.id，不再写死完整名称。
# 原因：数据库里的正式名称是“龙泉青瓷传统烧制技艺”“南京云锦木机妆花手工织造技艺”等，
# 旧写法把简称映射到“龙泉青瓷”“南京云锦”，与完整名称对不上，导致跨项目切换失败。
# 现在只按稳定 ID 匹配，项目名称每次从数据库读取，不依赖名称完全相等。
KEYWORDS_BY_ID = {
    1: ("景德镇", "制瓷", "景德镇手工制瓷"),
    2: ("苏绣",),
    3: ("昆曲",),
    4: ("剪纸", "中国剪纸"),
    5: ("龙泉", "龙泉青瓷", "青瓷"),
    6: ("京剧",),
    7: ("云锦", "南京云锦", "妆花"),
    8: ("节气", "二十四节气"),
    9: ("青花", "青花瓷"),
    10: ("皮影", "皮影戏"),
    11: ("榫卯",),
    12: ("竹编",),
    13: ("年画", "木版年画"),
}

# 用户明确要求“换项目”的说法（用于区分“切换项目”和“对比两个项目”）
SWITCH_MARKERS = (
    "换成", "换为", "换到", "换个", "换一个", "改为", "改聊", "改问", "改讲", "改看",
    "改一下", "切换", "切到", "先不聊", "不聊", "别聊", "不要聊", "不想聊", "不再聊",
)

SYSTEM_PROMPT = (
    "你是“非遗文化工坊”的中文问答助手，只回答中国非物质文化遗产相关的知识、"
    "工艺说明与创作建议。要求：\n"
    "1. 只依据【站内资料】与你确知的通识作答，不得编造名录批次、入选年份、级别、"
    "申报地区、传承人或参考网址。\n"
    "2. 只输出有可靠依据的内容。名录批次、级别、地区、年代、传承谱系和人名仅可引用资料明示的事实。\n"
    "3. 直接省略没有依据的说法、相关标题和核验说明。创作建议与史实分开。\n"
    "4. 若没有可回答的事实，只建议用户换一个具体问题，不要推测或补写资料空白。\n"
    "5. 回答使用简体中文，条理清晰，控制在 600 字以内，不使用 Markdown 表格。"
)

UNCERTAIN_MARKERS = (
    "不确定", "无法确定", "无法确认", "无法核实", "不能确定", "尚不能确定",
    "资料不足", "资料未覆盖", "未覆盖", "缺乏可靠", "缺乏可靠依据", "暂无权威依据",
    "没有可靠", "不能编造", "无法编造", "我只能回答", "抱歉",
)

def public_reply(text):
    """Omit uncertain sections, including unmarked lines under a flagged heading."""
    sections = re.split(r"(?m)(?=^[ \t]*(?:#{1,6}\s+|(?:\*\*)?(?:[一二三四五六七八九十]+、|\d+[.、]\s*)))", text or "")
    out = []
    for section in sections:
        section = section.strip()
        if not section:
            continue
        lines = section.splitlines()
        if heritage_service._PENDING.search(lines[0]) or is_unsure(lines[0]):
            continue
        if re.search(r"^(?:[一二三四五六七八九十]+、|\d+[.、])\s*(说明|核验说明|补充说明)\s*[:：]?$", lines[0]):
            continue
        kept = []
        for line in lines:
            if heritage_service._PENDING.search(line) or is_unsure(line):
                break
            kept.append(line)
        if len(lines)>1 and len([v for v in kept if v.strip()])==1 and len(kept[0])<24:
            continue
        if kept:
            out.append("\n".join(kept).strip())
    return "\n\n".join(out) or "请换个角度提问，例如询问这项技艺的材料或制作步骤。"


# 命中资料后按这些字段组织参考资料（顺序即提示词里的顺序）
FIELD_LABELS = (
    ("history", "历史沿革"),
    ("craft_process", "制作工艺"),
    ("pattern", "纹样特点"),
    ("color", "色彩特点"),
    ("source", "资料来源"),
)
FIELD_LIMIT = 400          # 单个字段最多 400 字，避免上下文过长


class ChatInputError(Exception):
    """提问内容不合法（空、超长）。"""


class InvalidSession(Exception):
    """会话不存在，或不属于当前用户。"""


class ChatBusyError(Exception):
    """同一次请求重复提交（上一次还在处理中）。"""


class RequestIdError(Exception):
    """请求编号不合法、已被他人占用，或同一编号用于不同问题/项目。"""


class HeritageContextError(Exception):
    """指定的非遗项目不存在或暂时无法读取。"""


# 请求编号：8–64 位字母/数字/下划线/连字符（前端用 UUID 生成）
REQUEST_ID_RE = re.compile(r"^[A-Za-z0-9_-]{8,64}$")

# 进程内幂等缓存：request_id -> 已完成的结果。
# 只保存“已经返回给前端的那份结果”，最多 500 条，避免内存无限增长。
_DONE = {}
_DONE_MAX = 500


def _question_hash(text):
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:32]


def _remember(request_id, user_id, question_digest, payload, heritage_id=None):
    if len(_DONE) >= _DONE_MAX:
        _DONE.pop(next(iter(_DONE)), None)
    _DONE[request_id] = {
        "user_id": user_id,
        "digest": question_digest,
        "heritage_id": heritage_id,
        "payload": payload,
    }


# ---------- 站内资料检索 ----------

def _all_items(db_path=None):
    return heritage_service.list_heritage(page=1, page_size=100, db_path=db_path)["items"]


def item_keywords(item):
    """返回某个项目用于匹配的简称/关键词（按稳定 ID 取，名称来自数据库）。"""
    return KEYWORDS_BY_ID.get(item.get("id"), ())


def match_heritage(message, db_path=None, limit=MATCH_LIMIT):
    """按简称（ID 映射）、完整名称、分类、地区匹配站内资料；没有就返回空列表。"""
    text = (message or "").strip()
    if not text:
        return []
    try:
        items = _all_items(db_path)
    except Exception:
        logger.warning("检索非遗资料失败，本轮不带站内资料")
        return []

    by_id = {item["id"]: item for item in items}
    picked = []

    # 1) 先用“ID -> 常用简称”匹配：简称与数据库完整名称解耦
    for item_id, keywords in KEYWORDS_BY_ID.items():
        item = by_id.get(item_id)
        if item is None or item in picked:
            continue
        if any(keyword and keyword in text for keyword in keywords):
            picked.append(item)

    # 2) 完整名称命中（兼容不在固定映射里的资料）
    for item in items:
        if len(picked) >= limit:
            break
        if item in picked:
            continue
        name = item.get("name") or ""
        if name and name in text:
            picked.append(item)

    # 3) 分类 / 地区兜底（仅在用户没有明确点名项目时补充，避免对比时混入无关项目）
    explicit = bool(picked)
    if not explicit:
        for item in items:
            if len(picked) >= limit:
                break
            if item in picked:
                continue
            category = item.get("category") or ""
            region = (item.get("region") or "").split("（")[0]
            if category and category in text and len(category) >= 4:
                picked.append(item)
            elif region and len(region) >= 2 and region in text:
                picked.append(item)
    return picked[:limit]


def load_heritage_context(heritage_id, db_path=None):
    """严格校验前端传来的项目编号，并从正式数据库读取真实项目资料。

    - 只接受正整数（拒绝 bool / 字符串 / 0 / 负数）；
    - 不存在返回 HeritageContextError；数据库读取失败同样不伪装成“没有资料”；
    - 前端只传编号，不接收任何前端提供的文化资料字段（schema 也是 extra=forbid）。
    """
    if heritage_id is None:
        return None
    if isinstance(heritage_id, bool) or not isinstance(heritage_id, int) or heritage_id <= 0:
        raise ChatInputError("非遗项目编号不合法")
    try:
        detail = heritage_service.get_heritage(heritage_id, db_path=db_path)
    except Exception:
        logger.warning("读取指定非遗项目失败")
        raise HeritageContextError("指定的非遗项目暂时无法读取，请稍后再试")
    if not detail or not (detail.get("name") or "").strip():
        raise HeritageContextError("指定的非遗项目不存在")
    return detail


def _mentions_item(item, text):
    """用户的话里是否明确提到了某个项目的完整名称或常用简称（按 ID 取简称）。"""
    if not item:
        return False
    name = item.get("name") or ""
    if name and name in text:
        return True
    return any(keyword and keyword in text for keyword in item_keywords(item))


def _wants_switch(text):
    """用户是否明确表示“换一个项目聊”。"""
    return any(marker in text for marker in SWITCH_MARKERS)


def select_context_items(question, heritage_id=None, current=None, db_path=None):
    """决定本轮问答带入哪些站内资料。

    返回 (items, focus, switched)：
    - 未指定 heritage_id：保持原来的自由问答关键词检索；
    - 指定了 heritage_id：默认带入当前项目（因此“它有哪些针法？”等代词提问也能命中）；
    - 用户明确提到其它项目且没有提当前项目：切换到明确提到的项目；
    - 同时提到当前项目和其它项目：
        · 出现“换成 / 改聊 / 先不聊…换成”等切换说法 → 切换到新项目；
        · 否则视为对比（如“苏绣和京剧有什么区别”）→ 两个项目资料都带入，焦点仍为当前项目。
    """
    matched = match_heritage(question, db_path)
    if heritage_id is None:
        return matched, None, False

    text = (question or "").strip()
    current_mentioned = _mentions_item(current, text)
    explicit_others = [
        item for item in matched
        if item.get("id") != heritage_id and _mentions_item(item, text)
    ]
    if explicit_others and (not current_mentioned or _wants_switch(text)):
        chosen = explicit_others[:MATCH_LIMIT]
        return chosen, chosen[0], True

    chosen = [current]
    for item in matched:
        if len(chosen) >= MATCH_LIMIT:
            break
        if item.get("id") != heritage_id:
            chosen.append(item)
    return chosen, current, False


def build_context(items, db_path=None, focus=None):
    """把命中资料拼成提示词片段：命中后读取正式库详情，只保留公开字段。"""
    if not items:
        return "", False

    lines = ["【站内资料】"]
    if focus:
        lines.append(
            "【当前对话项目】%s（用户使用“它”“这个项目”等代词时默认指该项目；"
            "若用户明确询问其他项目，则以用户新指定的项目为准）"
            % (focus.get("name") or ""))
    for item in items:
        detail = {k: heritage_service.public_text(v) for k,v in _item_detail(item, db_path).items()}
        parts = ["项目名称：%s" % (detail.get("name") or "")]
        for key, label in (("category", "类别"), ("region", "地区")):
            value = (detail.get(key) or "").strip()
            if value:
                parts.append("%s：%s" % (label, value))
        level = (detail.get("level") or "").strip()
        if level:
            parts.append("级别：%s" % level)
        if detail.get("description"):
            parts.append("简介：%s" % detail["description"])
        for key, label in FIELD_LABELS:
            value = (detail.get(key) or "").strip()
            if value:
                parts.append("%s：%s" % (label, value[:FIELD_LIMIT]))
        lines.append("；".join(parts))

    return "\n".join(lines), False


def _item_detail(item, db_path=None):
    """按 id 读取正式库详情；读取失败时退回列表里的简要字段。"""
    try:
        detail = heritage_service.get_heritage(item["id"], db_path=db_path)
    except Exception:
        logger.warning("读取非遗详情失败，退回列表字段")
        detail = None
    return detail or item


def is_unsure(reply):
    """模型是否在回答里明确表达了“不确定 / 资料不足”。"""
    return any(marker in (reply or "") for marker in UNCERTAIN_MARKERS)


def source_flag_for(items, reply):
    """来源标记由后端判定：先判不确定，再判站内资料，最后才是模型通识。"""
    if is_unsure(reply):
        return "uncertain"
    if items:
        return "heritage_data"
    return "model_knowledge"


# ---------- 会话与历史 ----------

def resolve_session(user_id, session_id, db_path=None):
    """校验已存在的会话归属；session_id 为空时返回 None（不建会话）。"""
    value = (session_id or "").strip()
    if not value:
        return None
    with database.get_connection(db_path) as conn:
        row = conn.execute(
            "SELECT session_id, user_id FROM chat_session WHERE session_id = ?",
            (value,)).fetchone()
    if row is None or row["user_id"] != user_id:
        # 不区分“不存在”和“别人的会话”，避免探测他人会话
        raise InvalidSession("会话不存在或不属于当前用户")
    return value


def _create_session(user_id, db_path=None):
    new_id = uuid.uuid4().hex
    now = time_utils.format_datetime()
    with database.transaction(db_path, immediate=True) as conn:
        conn.execute(
            "INSERT INTO chat_session (session_id, user_id, title, created_at, updated_at) "
            "VALUES (?, ?, ?, ?, ?)",
            (new_id, user_id, "新的对话", now, now))
    return new_id


def recent_history(session_id, db_path=None):
    """取最近 6 轮（最多 12 条）消息，每条截断到 2000 字；数据库里的历史不删除。"""
    limit = MAX_HISTORY_ROUNDS * 2
    with database.get_connection(db_path) as conn:
        rows = conn.execute(
            "SELECT role, content FROM chat_message WHERE session_id = ? "
            "ORDER BY id DESC LIMIT ?", (session_id, limit)).fetchall()
    history = []
    for row in reversed(rows):
        role = row["role"]
        if role not in ("user", "assistant"):
            continue
        content = (row["content"] or "")[:MAX_HISTORY_CHARS]
        if role == "assistant":
            content = public_reply(content)
        history.append({"role": role, "content": content})
    return history


def save_turn(session_id, question, reply, source_flag, db_path=None):
    """保存本轮问答（同一事务），并更新会话时间。"""
    now = time_utils.format_datetime()
    with database.transaction(db_path, immediate=True) as conn:
        conn.execute(
            "INSERT INTO chat_message (session_id, role, content, source_flag, created_at) "
            "VALUES (?, 'user', ?, NULL, ?)", (session_id, question, now))
        conn.execute(
            "INSERT INTO chat_message (session_id, role, content, source_flag, created_at) "
            "VALUES (?, 'assistant', ?, ?, ?)", (session_id, reply, source_flag, now))
        conn.execute(
            "UPDATE chat_session SET updated_at = ? WHERE session_id = ?", (now, session_id))


# ---------- 主流程 ----------

def build_messages(history, context, question):
    messages = [{"role": "system", "content": SYSTEM_PROMPT}]
    if context:
        messages.append({"role": "system", "content": context})
    messages.extend(history)
    messages.append({"role": "user", "content": question})
    return messages


def answer(user_id, message, session_id="", db_path=None, client=None,
           request_id=None, moment=None, heritage_id=None):
    """完成一次问答。调用方负责把异常翻译成统一的错误响应。

    heritage_id 可选：来自非遗详情进入问答页时的当前项目编号。
    只信任编号并从正式库读取资料；未指定时保持原来的自由问答行为。
    """
    question = (message or "").strip()
    if not question:
        raise ChatInputError("请输入问题内容")
    if len(question) > MAX_MESSAGE_LENGTH:
        raise ChatInputError("问题过长，请控制在 %d 字以内" % MAX_MESSAGE_LENGTH)

    rid = (request_id or "").strip()
    if rid and not REQUEST_ID_RE.match(rid):
        raise RequestIdError("请求编号格式不正确")
    if not rid:
        rid = uuid.uuid4().hex

    # 项目编号校验必须发生在幂等回放与额度预留之前：
    # 非法/不存在的项目不会触发上游调用，也不会扣减额度。
    current = load_heritage_context(heritage_id, db_path)

    # 幂等：同一用户、同一编号、同一问题与同一项目 → 回放上次回答
    digest = _question_hash(
        question + "\x1f" + (str(heritage_id) if heritage_id is not None else ""))
    cached = _DONE.get(rid)
    if cached:
        if cached["user_id"] != user_id:
            raise RequestIdError("请求编号已被占用，请重新提交")
        if cached.get("heritage_id") != heritage_id:
            raise RequestIdError("该请求编号已用于其它非遗项目，请重新提交")
        if cached["digest"] != digest:
            raise RequestIdError("该请求编号已用于其它问题，请重新提交")
        asked_session = (session_id or "").strip()
        cached_session = (cached["payload"].get("session_id") or "")
        if asked_session and cached_session and asked_session != cached_session:
            raise RequestIdError("该请求编号已用于其它会话，请新建对话后重试")
        # 只回放回答，额度必须用“当前”快照，避免把旧额度当成最新值
        fresh = quota_service.get_quota_snapshot(user_id, db_path=db_path, moment=moment)
        replay = dict(cached["payload"])
        replay["quota"] = {
            "remaining_chat": fresh["chat"]["remaining"],
            "remaining_image": fresh["image"]["remaining"],
        }
        return replay

    from backend.services import personal
    key = personal.load(user_id, "deepseek", db_path)
    if not key and not deepseek_client.is_configured():
        # 未配置密钥：不建会话、不扣额度、不调用上游
        raise deepseek_client.UpstreamError(deepseek_client.describe_missing_config())

    # 先校验已有会话；首轮（空 session_id）此时还不建会话，等上游成功后再建
    session = resolve_session(user_id, session_id, db_path)
    items, focus, switched = select_context_items(
        question, heritage_id, current=current, db_path=db_path)
    history = recent_history(session, db_path) if session else []
    context, pending = build_context(items, db_path, focus=focus)

    messages = contest.compact(build_messages(history, context, question))
    reservation = quota_service.reserve_quota(
        user_id, "chat", rid, db_path=db_path, moment=moment,
        provider="personal_deepseek" if key else "deepseek", model=config_model())
    if not reservation.get("should_call", False):
        # 同一个 request_id 已经预留过：不重复调用、不重复扣减
        raise ChatBusyError("这次提问已提交，请勿重复发送")

    # 名额已预留，调用上游；会话改为“上游成功后再建”，避免失败/超时留下空会话
    from functools import partial
    caller = client or deepseek_client.chat_completions
    if key:
        caller = partial(caller, api_key=key, base_url="https://api.deepseek.com")
    try:
        reply = caller(messages)
    except deepseek_client.UpstreamTimeout:
        quota_service.finish_quota(user_id, rid, "timeout", db_path=db_path,
                                   moment=moment, error_code=50401)
        raise
    except deepseek_client.UpstreamError:
        quota_service.finish_quota(user_id, rid, "failed", db_path=db_path,
                                   moment=moment, error_code=50201)
        raise
    except Exception:
        # 客户端里的未知异常同样要释放成 failed，避免永久 pending
        quota_service.finish_quota(user_id, rid, "failed", db_path=db_path,
                                   moment=moment, error_code=50201)
        raise deepseek_client.UpstreamError("AI 调用失败，请稍后再试")

    quota_service.finish_quota(user_id, rid, "success", db_path=db_path, moment=moment)
    reply = public_reply(reply)
    flag = source_flag_for(items, reply)

    # 只有真正拿到回答后才创建会话：502/504 等失败不会留下没有任何消息的空会话
    if not session:
        session = _create_session(user_id, db_path)

    persisted = True
    try:
        save_turn(session, question, reply, flag, db_path)
    except Exception:
        # 上游已成功、额度已结算：这里失败只影响“历史记录”，
        # 仍然把回答返回给用户，并标记 persisted=False，避免用户白等一次。
        persisted = False
        logger.warning("本轮问答保存失败（回答已返回，额度已结算）")

    snapshot = quota_service.get_quota_snapshot(user_id, db_path=db_path, moment=moment)
    result = {
        "reply": reply,
        "session_id": session,
        "source_flag": flag,
        "uncertain": pending,
        "sources": [{"id": item["id"], "name": item["name"]} for item in items],
        "heritage_context": (
            {"id": focus["id"], "name": focus["name"], "switched": bool(switched)}
            if focus else None
        ),
        "persisted": persisted,
        "quota": {
            "remaining_chat": snapshot["chat"]["remaining"],
            "remaining_image": snapshot["image"]["remaining"],
        },
    }
    # 记住这次结果：前端网络重发同一个 request_id 时原样返回，不再调用上游
    _remember(rid, user_id, digest, result, heritage_id=heritage_id)
    return result


def config_model():
    from backend import config
    return config.DEEPSEEK_MODEL
