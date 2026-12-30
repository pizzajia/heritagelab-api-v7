"""每日 AI 额度服务（S7.1 查询 + S7.2 预留与状态管理）。

三件事：
1. get_quota_snapshot()：查询当天额度（只读）；
2. reserve_quota()：在写事务里“统计 + 预留一条 pending”，防并发超发、防重复请求；
3. finish_quota() / get_request_status()：更新/查询某次请求的状态。

统计口径（计划书 6.8）：
- 计入已使用：success、pending、unknown
- 不计入：failed、timeout、rejected

每日重置：不清空历史记录，只按 ai_usage_log.quota_date（北京日期）筛选。

关于历史异常数据：
如果库里存在“问答 + unknown”这类不合规组合（旧版本遗留），查询时仍按状态计数，
即继续占用额度——宁可少给一次，也不错误释放可能已经产生费用的额度。
写入口（reserve / finish）会严格拒绝这些组合，但不会修改或删除既有记录。
"""
import sqlite3

from backend import config
from backend.db import database
from backend.services import contest
from backend.utils import error_codes, time_utils

FEATURE_CHAT = "chat"      # AI 问答
FEATURE_IMAGE = "image"    # AI 图片生成

# 每种功能允许出现的状态（写入时必须通过校验）
FEATURE_STATUSES = {
    FEATURE_CHAT: frozenset({"pending", "success", "failed", "timeout", "rejected"}),
    FEATURE_IMAGE: frozenset({"pending", "success", "failed", "unknown", "rejected"}),
}

# 可以“结束”一次请求的目标状态（rejected 属于预留前就拒绝，不通过 finish 写入）
FINAL_STATUSES = {
    FEATURE_CHAT: frozenset({"success", "failed", "timeout"}),
    FEATURE_IMAGE: frozenset({"success", "failed", "unknown"}),
}

# 允许的状态转换：目标状态 -> 允许的当前状态集合
# 注意：unknown → success / failed 不是普通完成流程，
# 必须走 resolve_unknown_quota() 的“可信核实”通道（计划书 6.8.6）。
ALLOWED_TRANSITIONS = {
    FEATURE_CHAT: {
        "success": frozenset({"pending"}),
        "failed": frozenset({"pending"}),
        "timeout": frozenset({"pending"}),
    },
    FEATURE_IMAGE: {
        "success": frozenset({"pending"}),
        "failed": frozenset({"pending"}),
        "unknown": frozenset({"pending"}),
    },
}

# 终态：只有这些状态才写 finished_at（pending / unknown 期间必须为 NULL）
TERMINAL_STATUSES = frozenset({"success", "failed", "timeout"})

# 图片 unknown 的人工/可信核实结论（只允许后端内部或维护流程使用，不对外暴露接口）
RESOLVE_SUCCESS = "confirmed_success"                 # 核实成功，继续占用额度
RESOLVE_FAILED_UNBILLED = "confirmed_failed_unbilled"  # 确认失败、无结果且未计费，才允许释放
_RESOLVE_TO_STATUS = {
    RESOLVE_SUCCESS: "success",
    RESOLVE_FAILED_UNBILLED: "failed",
}

# 计入“已使用”的状态
COUNTED_STATUSES = ("success", "pending", "unknown")

_MAX_REQUEST_ID_LENGTH = 128

# 请求标识只允许 ASCII 字母、数字与 . _ -（避免中文、空格、控制字符进入唯一索引）
_ALLOWED_REQUEST_ID_CHARS = frozenset(
    "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789._-")

# 额度用完的业务错误码（与 error_codes.py 中 42902 一致）
ERROR_QUOTA_EXHAUSTED = 42902

# 参数化查询：按用户 + 当日日期分组统计
_USAGE_QUERY = (
    "SELECT feature_type, COUNT(*) AS used "
    "FROM ai_usage_log "
    "WHERE user_id = ? "
    "  AND quota_date = ? "
    "  AND COALESCE(provider,'') NOT IN ('personal_deepseek','personal_ark') "
    "  AND status IN ('success', 'pending', 'unknown') "
    "GROUP BY feature_type"
)

_SELECT_BY_REQUEST = (
    "SELECT id, user_id, feature_type, quota_date, status, provider_task_id, "
    "       error_code, created_at, finished_at "
    "FROM ai_usage_log WHERE request_id = ?"
)

_INSERT_PENDING = (
    "INSERT INTO ai_usage_log "
    "(user_id, feature_type, quota_date, status, provider, model, request_id, created_at) "
    "VALUES (?, ?, ?, 'pending', ?, ?, ?, ?)"
)


class QuotaError(Exception):
    """额度相关的业务异常，由接口层转换成统一错误响应。"""

    def __init__(self, code: int, message: str, remaining=None):
        super().__init__(message)
        self.code = code
        self.message = message
        self.remaining = remaining


class QuotaExhausted(QuotaError):
    """当日额度已用完（对应业务错误码 42902）。"""

    def __init__(self, feature_type: str, used: int, limit: int):
        super().__init__(
            ERROR_QUOTA_EXHAUSTED,
            error_codes.quota_exhausted_message(feature_type, used, limit),
            remaining=0,
        )
        self.feature_type = feature_type
        self.used = used
        self.limit = limit


class QuotaStateError(QuotaError):
    """非法状态、非法状态转换、请求标识冲突等参数类问题。"""

    def __init__(self, message: str):
        super().__init__(40001, message)


class QuotaLockTimeout(QuotaError):
    """数据库锁等待超时（计划书 6.8.3：应提示稍后重试，不能当成额度用尽）。

    这里用独立的异常类型表示，接口层可据此返回 503，而不是 42902 或 50001。
    """

    def __init__(self):
        super().__init__(50001, "数据库繁忙，请稍后重试")


def _limit_for(feature: str) -> int:
    """额度上限统一从 config 读取，业务代码里不写死数字。"""
    if feature == FEATURE_CHAT:
        return int(config.AI_QUOTA_CHAT_PER_DAY)
    return int(config.AI_QUOTA_IMAGE_PER_DAY)


def _build_item(feature: str, used: int) -> dict:
    """单个功能的额度信息；剩余次数不允许出现负数。"""
    limit = _limit_for(feature)
    return {
        "limit": limit,
        "used": used,
        "remaining": max(0, limit - used),
    }


def _used_map(conn, user_id: int, quota_date: str) -> dict:
    """在给定连接上统计当天两类功能的已用量。

    注意：这里只按状态过滤，不按 feature_type 修正异常组合，
    因此历史上的“问答 + unknown”仍会占用问答额度（保守处理，不错误释放）。
    """
    used = {FEATURE_CHAT: 0, FEATURE_IMAGE: 0}
    rows = conn.execute(_USAGE_QUERY, (user_id, quota_date)).fetchall()
    for row in rows:
        feature = row["feature_type"]
        if feature in used:
            used[feature] = int(row["used"])
    return used


def _check_user_id(user_id) -> None:
    if isinstance(user_id, bool) or not isinstance(user_id, int) or user_id <= 0:
        raise ValueError("user_id 必须是正整数")


def _check_feature(feature_type) -> None:
    if feature_type not in FEATURE_STATUSES:
        raise QuotaStateError("不支持的 AI 功能类型")


def _check_request_id(request_id) -> None:
    """请求标识：非空字符串，只允许常见安全字符，长度不超过 128。"""
    if not isinstance(request_id, str) or not request_id:
        raise QuotaStateError("请求标识不能为空")
    if len(request_id) > _MAX_REQUEST_ID_LENGTH:
        raise QuotaStateError("请求标识过长")
    for char in request_id:
        if char not in _ALLOWED_REQUEST_ID_CHARS:
            raise QuotaStateError("请求标识只能包含英文字母、数字、下划线、点或横线")


def _remaining_for_date(conn, user_id: int, feature: str, quota_date: str) -> int:
    """某一天某功能的剩余额度（用于按“记录原始归属日期”返回数据）。"""
    used = _used_map(conn, user_id, quota_date)[feature]
    return max(0, _limit_for(feature) - used)


def _duplicate_result(conn, user_id: int, feature_type: str, request_id: str,
                      existing, moment) -> dict:
    """重复请求的统一返回体。

    关键点：remaining 必须和 quota_date 属于同一天，
    否则“12 月 31 日预留、1 月 1 日重放”会出现日期与剩余额度口径不一致。
    今天的额度用 today_* 字段单独给出。
    """
    original_date = existing["quota_date"]
    today_date = time_utils.get_quota_date(time_utils.now_cn(moment))
    return {
        "reserved": False,
        "duplicate": True,
        "should_call": False,          # 已有请求，绝不再调用上游
        "request_id": request_id,
        "usage_id": existing["id"],
        "status": existing["status"],
        "feature_type": feature_type,
        "quota_date": original_date,
        "remaining": _remaining_for_date(conn, user_id, feature_type, original_date),
        "today_quota_date": today_date,
        "today_remaining": _remaining_for_date(conn, user_id, feature_type, today_date),
    }


def _lock_timeout_error(exc: sqlite3.OperationalError) -> bool:
    text = str(exc).lower()
    return "locked" in text or "busy" in text


def get_quota_snapshot(user_id: int, db_path=None, moment=None) -> dict:
    """查询某个用户“当天”的问答与生图额度（只读，不消耗额度）。"""
    _check_user_id(user_id)

    # 只取一次“现在”，日期与重置时间都由它推导，避免跨午夜不一致
    base = time_utils.now_cn(moment)
    quota_date = time_utils.get_quota_date(base)
    reset_at = time_utils.format_datetime(time_utils.next_reset_at(base))

    # 数据库异常不吞掉：让上层返回 50001，而不是伪装成“额度为 0/为满”
    with database.get_connection(db_path) as conn:
        used = _used_map(conn, user_id, quota_date)
        activity = contest.snapshot(conn, user_id, used)
        items = {key: _build_item(key, count) for key, count in used.items()}
        for key, item in items.items():
            item["available"] = activity[key]
            item["service_message"] = activity["service_messages"][key]

    return {
        **items,
        "quota_date": quota_date,
        "reset_at": reset_at,
        "timezone": time_utils.TIMEZONE_NAME,
    }


def _reserve_with_connection(conn, user_id: int, feature_type: str, request_id: str,
                             moment=None, provider=None, model=None) -> dict:
    """在给定连接（已处于写事务中）完成预留逻辑。"""
    user = conn.execute('SELECT id, status FROM "user" WHERE id = ?', (user_id,)).fetchone()
    if user is None or user["status"] != "active":
        raise QuotaError(40102, "账号不存在或不可用")

    base = time_utils.now_cn(moment)
    quota_date = time_utils.get_quota_date(base)
    now_text = time_utils.format_datetime(base)

    # 1) 先看这个 request_id 是不是已经用过了
    existing = conn.execute(_SELECT_BY_REQUEST, (request_id,)).fetchone()
    if existing is not None:
        if existing["user_id"] != user_id or existing["feature_type"] != feature_type:
            # 不允许用同一个 request_id 改变身份或功能
            raise QuotaStateError("请求标识已被占用，请更换后重试")
        return _duplicate_result(conn, user_id, feature_type, request_id, existing, moment)

    # 2) 统计 + 判断额度（同一连接、同一事务）
    daily = _used_map(conn, user_id, quota_date)
    used = daily[feature_type]
    limit = _limit_for(feature_type)
    personal_call = provider in ("personal_deepseek", "personal_ark")
    if not personal_call and used >= limit:
        raise QuotaExhausted(feature_type, used, limit)

    if not personal_call:
        contest.reserve(conn, user_id, feature_type, request_id, daily)
    # 3) 插入 pending（先占额度，再允许调用上游）
    try:
        cursor = conn.execute(_INSERT_PENDING, (
            user_id, feature_type, quota_date, provider, model, request_id, now_text))
    except sqlite3.IntegrityError:
        # 极端情况下同一 request_id 已被并发写入：按重复请求处理
        existing = conn.execute(_SELECT_BY_REQUEST, (request_id,)).fetchone()
        if existing is None:
            raise
        return _duplicate_result(conn, user_id, feature_type, request_id, existing, moment)

    return {
        "reserved": True,
        "duplicate": False,
        "should_call": True,               # 只有首次预留成功才允许调用第三方接口
        "request_id": request_id,
        "usage_id": cursor.lastrowid,
        "status": "pending",
        "feature_type": feature_type,
        "quota_date": quota_date,
        "remaining": max(0, limit - used - int(not personal_call)),
    }


def reserve_quota(user_id: int, feature_type: str, request_id: str, db_path=None,
                  moment=None, provider=None, model=None) -> dict:
    """预留一次额度。

    整个“查用户 → 查重复 → 统计 → 插入 pending”都在
    database.transaction(immediate=True) 同一个写事务里完成：
    BEGIN IMMEDIATE 先拿写锁，后来者排队等待，避免两个请求同时读到“还剩 1 次”。

    返回字典：
        reserved   ：本次是否真的新建了预留
        duplicate  ：是否为重复提交
        should_call：是否允许调用上游（只有 True 才能调 AI）
        usage_id / status / feature_type / quota_date / remaining

    异常：
        QuotaExhausted   ：额度用完（42902）
        QuotaStateError  ：非法功能、非法 request_id、request_id 被他人占用
        QuotaError(40102)：用户不存在或被禁用
        QuotaLockTimeout ：数据库锁等待超时（应提示稍后重试，不是额度问题）
    """
    _check_user_id(user_id)
    _check_feature(feature_type)
    _check_request_id(request_id)

    try:
        with database.transaction(db_path, immediate=True) as conn:
            return _reserve_with_connection(
                conn, user_id, feature_type, request_id, moment, provider, model)
    except sqlite3.OperationalError as exc:
        if _lock_timeout_error(exc):
            raise QuotaLockTimeout()
        raise


def _check_task_id(existing_task_id, new_task_id) -> None:
    """第三方任务 ID 只允许“从空补写”，不允许覆盖成另一个值。"""
    if not new_task_id:
        return
    if existing_task_id is not None and existing_task_id != new_task_id:
        raise QuotaStateError("第三方任务标识已存在，不允许覆盖")


def _fill_task_id(conn, row, provider_task_id) -> bool:
    """补写尚未填写的 provider_task_id；已有值且相同则视为无需更新。"""
    if not provider_task_id:
        return False
    _check_task_id(row["provider_task_id"], provider_task_id)
    if row["provider_task_id"] == provider_task_id:
        return False
    cursor = conn.execute(
        "UPDATE ai_usage_log SET provider_task_id = ? "
        "WHERE id = ? AND provider_task_id IS NULL",
        (provider_task_id, row["id"]),
    )
    return cursor.rowcount > 0


def _finish_with_connection(conn, user_id: int, request_id: str, status: str,
                            moment=None, error_code=None, provider_task_id=None,
                            generated_image_id=None) -> dict:
    """在给定连接上更新请求状态（含归属校验、状态机校验、完成时间规则）。"""
    row = conn.execute(
        "SELECT id, user_id, feature_type, quota_date, status, provider_task_id, "
        "       generated_image_id "
        "FROM ai_usage_log WHERE request_id = ? AND user_id = ?",
        (request_id, user_id),
    ).fetchone()
    if row is None:
        # 别人的请求一律当作“不存在”，避免越权读取
        raise QuotaError(40401, "请求记录不存在")

    feature = row["feature_type"]
    if status not in FINAL_STATUSES.get(feature, frozenset()):
        raise QuotaStateError("当前功能不允许该状态")

    current = row["status"]
    if current == status:
        # 幂等：绝不覆盖首次完成时间；只允许补写尚未填写的第三方任务 ID / 图片 ID
        filled = _fill_task_id(conn, row, provider_task_id)
        if generated_image_id and not row["generated_image_id"]:
            cursor = conn.execute(
                "UPDATE ai_usage_log SET generated_image_id = ? "
                "WHERE id = ? AND generated_image_id IS NULL",
                (generated_image_id, row["id"]),
            )
            filled = filled or cursor.rowcount > 0
        return {
            "changed": filled,
            "idempotent": True,
            "previous": current,
            "status": status,
            "usage_id": row["id"],
        }

    allowed_from = ALLOWED_TRANSITIONS[feature].get(status, frozenset())
    if current not in allowed_from:
        # 例如 unknown → failed 不能走普通完成接口，必须走 resolve_unknown_quota()
        raise QuotaStateError("当前状态不允许转换为目标状态")

    _check_task_id(row["provider_task_id"], provider_task_id)

    # 只有终态才写 finished_at；unknown 期间必须保持 NULL
    finished_at = time_utils.format_datetime(moment) if status in TERMINAL_STATUSES else None

    cursor = conn.execute(
        "UPDATE ai_usage_log SET status = ?, finished_at = ?, "
        "       error_code = CASE WHEN ? = 'success' THEN NULL "
        "                         ELSE COALESCE(?, error_code) END, "
        "       provider_task_id = COALESCE(provider_task_id, ?), "
        "       generated_image_id = COALESCE(generated_image_id, ?) "
        "WHERE id = ? AND status = ?",
        (status, finished_at, status, error_code, provider_task_id,
         generated_image_id, row["id"], current),
    )
    if cursor.rowcount == 0:
        # 条件更新失败：说明另一个线程刚改过状态
        raise QuotaStateError("请求状态已被其他操作修改，请重新查询")

    contest.record(conn, feature, request_id, status)
    return {
        "changed": True,
        "idempotent": False,
        "previous": current,
        "status": status,
        "usage_id": row["id"],
    }


def finish_quota(user_id: int, request_id: str, status: str, db_path=None,
                 moment=None, error_code=None, provider_task_id=None,
                 generated_image_id=None, conn=None) -> dict:
    """结束一次已预留的请求。

    合法转换见 ALLOWED_TRANSITIONS：
        问答：pending → success / failed / timeout
        生图：pending → success / failed / unknown；unknown → success / failed
    重复提交相同的完成状态是幂等的；冲突的终态更新会被拒绝（QuotaStateError）。

    quota_date 保持原始值：即使跨日才完成，也不会把昨天的请求算到今天的额度里。

    conn 不为 None 时，复用调用方已经开启的事务（用于“写图片记录 + 结算额度”
    必须原子完成的场景），此时不会自行开启新事务。
    """
    _check_user_id(user_id)
    _check_request_id(request_id)

    if conn is not None:
        return _finish_with_connection(
            conn, user_id, request_id, status, moment, error_code,
            provider_task_id, generated_image_id)

    try:
        with database.transaction(db_path, immediate=True) as new_conn:
            return _finish_with_connection(
                new_conn, user_id, request_id, status, moment, error_code,
                provider_task_id, generated_image_id)
    except sqlite3.OperationalError as exc:
        if _lock_timeout_error(exc):
            raise QuotaLockTimeout()
        raise


def resolve_unknown_quota(user_id: int, request_id: str, verdict: str, db_path=None,
                          moment=None, error_code=None, provider_task_id=None) -> dict:
    """核实一条“生图结果未知”的请求（内部/维护通道，不提供公开 HTTP 接口）。

    为什么单独一个函数？
    unknown 表示“第三方结果未确认”。如果普通完成接口能直接把 unknown 改成 failed，
    就等于“没核实也释放额度”，可能造成实际已计费却白送一次。
    因此这里要求调用方给出**明确的核实结论**：

        RESOLVE_SUCCESS          → success（继续占用额度）
        RESOLVE_FAILED_UNBILLED  → failed（确认失败、无结果且未计费，才释放）

    其它任何取值（包括普通 "failed"）都会被拒绝；无法核实时应保持 unknown 不动。
    重复核实同一结论是幂等的；与已完成终态冲突时拒绝。
    """
    _check_user_id(user_id)
    _check_request_id(request_id)
    if verdict not in _RESOLVE_TO_STATUS:
        raise QuotaStateError("核实结论必须明确（成功或失败且确认未计费）")
    target = _RESOLVE_TO_STATUS[verdict]

    try:
        with database.transaction(db_path, immediate=True) as conn:
            row = conn.execute(
                "SELECT id, feature_type, quota_date, status, provider_task_id "
                "FROM ai_usage_log WHERE request_id = ? AND user_id = ?",
                (request_id, user_id),
            ).fetchone()
            if row is None:
                raise QuotaError(40401, "请求记录不存在")
            if row["feature_type"] != FEATURE_IMAGE:
                raise QuotaStateError("只有图片生成请求需要核实")

            current = row["status"]
            if current in TERMINAL_STATUSES:
                if current == target:
                    # 重复核实：幂等，不重复释放、不覆盖完成时间
                    return {
                        "changed": False,
                        "idempotent": True,
                        "status": current,
                        "verdict": verdict,
                        "usage_id": row["id"],
                    }
                raise QuotaStateError("核实结论与已完成的最终状态冲突")
            if current != "unknown":
                raise QuotaStateError("只有 unknown 状态才需要核实")

            _check_task_id(row["provider_task_id"], provider_task_id)
            cursor = conn.execute(
                "UPDATE ai_usage_log SET status = ?, finished_at = ?, "
                "       error_code = CASE WHEN ? = 'success' THEN NULL "
                "                         ELSE COALESCE(?, error_code) END, "
                "       provider_task_id = COALESCE(provider_task_id, ?) "
                "WHERE id = ? AND status = 'unknown'",
                (target, time_utils.format_datetime(moment), target,
                 error_code, provider_task_id, row["id"]),
            )
            if cursor.rowcount == 0:
                raise QuotaStateError("请求状态已被其他操作修改，请重新查询")

            return {
                "changed": True,
                "idempotent": False,
                "previous": current,
                "status": target,
                "verdict": verdict,
                "usage_id": row["id"],
                "quota_date": row["quota_date"],
            }
    except sqlite3.OperationalError as exc:
        if _lock_timeout_error(exc):
            raise QuotaLockTimeout()
        raise


def get_request_status(user_id: int, request_id: str, db_path=None):
    """查询自己某个请求的当前状态；不存在或不属于自己时返回 None。"""
    _check_user_id(user_id)
    if not isinstance(request_id, str) or not request_id:
        return None

    with database.get_connection(db_path) as conn:
        row = conn.execute(
            "SELECT request_id, user_id, feature_type, quota_date, status, "
            "       provider_task_id, error_code, created_at, finished_at "
            "FROM ai_usage_log WHERE request_id = ? AND user_id = ?",
            (request_id, user_id),
        ).fetchone()

    if row is None:
        return None
    return {
        "request_id": row["request_id"],
        "user_id": row["user_id"],
        "feature_type": row["feature_type"],
        "quota_date": row["quota_date"],
        "status": row["status"],
        "provider_task_id": row["provider_task_id"],
        "error_code": row["error_code"],
        "created_at": row["created_at"],
        "finished_at": row["finished_at"],
    }
