"""登录会话服务（S5 / S5.1 并发与校验修正）。

只负责“会话”这一件事：
- 生成随机令牌、计算令牌哈希；
- 创建会话（支持复用调用方的数据库事务）；
- 校验会话并返回当前用户；
- 撤销会话、清理过期会话。

不负责：
- 不写 HTTP 接口、不设置 Cookie（S6 做）；
- 不校验密码（S3 的 auth_service 做）；
- 不扣减 AI 额度（额度由 quota_service 统一管理）。

S5.1 并发修正（重要）：
问题：用普通 BEGIN（DEFERRED）时，事务开始并不加写锁，先 SELECT（拿共享锁），
再 UPDATE（要升级成写锁）。如果此时另一个连接正在写，SQLite 无法安全升级，
会立刻返回 "database is locked"，等超时也没用（这不是普通排队，而是升级冲突）。
解决：
1. 只读校验走 get_connection()，不加任何写锁；
2. 确实需要更新 last_seen_at 时，单独开一个 transaction(immediate=True) 的短事务，
   BEGIN IMMEDIATE 一开始就申请写锁，后来者按 timeout 排队，不会升级失败；
3. 写入使用 Conditional UPDATE（带 WHERE 条件），并发重复写也不会出错，
   而且如果会话刚好过期/被禁用/被删除，UPDATE 影响 0 行，不会写脏数据。
"""
import base64
import hashlib
import hmac
import secrets
from datetime import datetime, timedelta
from typing import Optional

from backend import config
from backend.db import database
from backend.models.schemas import UserOut
from backend.utils import time_utils

# 令牌相关常量
TOKEN_BYTES = 32              # secrets.token_urlsafe(32)，约 43 个字符
MIN_TOKEN_LENGTH = 20         # 明显短于正常长度的输入直接视为无效，不用查库
MAX_TOKEN_LENGTH = 200        # 防止超长字符串拖慢查询

# S12.4 管理员会话：令牌带服务端签发用途前缀 adm~（~ 不在 token_urlsafe 字符集中，
# 历史/普通令牌不可能以它开头），数据库仍只存完整令牌的 SHA-256，不新增字段。
ADMIN_TOKEN_PREFIX = "adm~"
SESSION_PURPOSE_USER = "user"
SESSION_PURPOSE_ADMIN = "admin"

# CSRF 与操作上下文派生使用的固定域分离消息（不存数据库、不写日志）
ADMIN_CSRF_MESSAGE = "heritage-admin-csrf:v1"
ADMIN_CONTEXT_MESSAGE = "heritage-admin-context:v1"

# 最近访问时间的更新间隔（秒）：5 分钟内重复访问不写库，减少无意义的写操作。
# 注意：只更新 last_seen_at，不延长 expires_at（本期不做滑动续期）。
LAST_SEEN_UPDATE_INTERVAL_SECONDS = 300

# 业务错误码（与 error_codes.py 保持一致，这里只引用数字，不改其含义）
ERROR_MISSING_CREDENTIAL = 40101   # 缺少登录凭证
ERROR_SESSION_INVALID = 40102      # 会话过期 / 已撤销 / 无效 / 账号被禁用
ERROR_ADMIN_FORBIDDEN = 40303      # 管理员用途会话有效但数据库角色不是 admin

# 查询会话时顺带取出用户信息（参数化 SQL，避免 SQL 注入）
# 注意：用户端查询故意不读取 user.role，保证 v12 数据库（无 role 列）仍可正常使用。
_SESSION_QUERY = (
    "SELECT s.id AS session_id, s.user_id, s.expires_at, s.last_seen_at, "
    "       u.id AS id, u.username, u.nickname, u.status "
    "FROM user_session s JOIN \"user\" u ON u.id = s.user_id "
    "WHERE s.token_hash = ?"
)

# 管理员会话查询：仅在 v13 就绪后调用，额外读取 role 与 token_hash（不返回给前端）
_ADMIN_SESSION_QUERY = (
    "SELECT s.id AS session_id, s.user_id, s.expires_at, s.last_seen_at, s.token_hash, "
    "       u.id AS id, u.username, u.nickname, u.status, u.role "
    "FROM user_session s JOIN \"user\" u ON u.id = s.user_id "
    "WHERE s.token_hash = ?"
)

# 条件更新：只有“未过期 + 所属用户仍是 active + 距上次访问已超过间隔”才写入。
# 这样并发时后到的一方影响 0 行，既不报错也不写脏数据。
# 最后一个 OR 分支用 GLOB 检查 last_seen_at 是否严格符合
# "YYYY-MM-DD HH:MM:SS"：格式不合规（历史脏数据）时也允许被改写成规范时间。
_TOUCH_SQL = (
    "UPDATE user_session SET last_seen_at = ? "
    "WHERE id = ? "
    "  AND expires_at > ? "
    "  AND (last_seen_at IS NULL "
    "       OR last_seen_at NOT GLOB "
    "'[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9] [0-9][0-9]:[0-9][0-9]:[0-9][0-9]' "
    "       OR last_seen_at <= ?) "
    "  AND EXISTS (SELECT 1 FROM \"user\" u "
    "              WHERE u.id = user_session.user_id AND u.status = 'active')"
)

# 管理员成功访问时才更新 last_seen_at：除未过期与账号 active 外，还要求角色仍为 admin，
# 并限定当前 token_hash，避免误改其他会话。
_ADMIN_TOUCH_SQL = (
    "UPDATE user_session SET last_seen_at = ? "
    "WHERE id = ? AND token_hash = ? "
    "  AND expires_at > ? "
    "  AND (last_seen_at IS NULL "
    "       OR last_seen_at NOT GLOB "
    "'[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9] [0-9][0-9]:[0-9][0-9]:[0-9][0-9]' "
    "       OR last_seen_at <= ?) "
    "  AND EXISTS (SELECT 1 FROM \"user\" u "
    "              WHERE u.id = user_session.user_id "
    "                AND u.status = 'active' AND u.role = 'admin')"
)


class SessionError(Exception):
    """会话相关的业务异常。

    服务层不直接生成 HTTP 响应，而是抛出带错误码的异常，
    由 S6 的接口层统一转换成 fail(code, ...) 响应。
    """

    def __init__(self, code: int, message: str):
        super().__init__(message)
        self.code = code
        self.message = message


def _missing_credential_error() -> SessionError:
    """没有携带任何登录凭证。"""
    return SessionError(ERROR_MISSING_CREDENTIAL, "请先登录后继续操作。")


def _invalid_session_error() -> SessionError:
    """凭证存在但无效：过期、已撤销、被篡改、账号被禁用等。"""
    return SessionError(ERROR_SESSION_INVALID, "登录会话已失效，请重新登录")


def generate_session_token() -> str:
    """生成一个新的随机登录令牌。

    用 secrets 而不是 random：random 是可预测的伪随机，令牌可以被猜出来。
    令牌里不拼接用户名、用户 ID 或时间戳——这些都能被猜到或推断。
    """
    return secrets.token_urlsafe(TOKEN_BYTES)


def generate_admin_session_token() -> str:
    """生成管理员后台会话令牌：adm~ 前缀 + 32 字节随机值（用途由服务端格式判定）。"""
    return ADMIN_TOKEN_PREFIX + secrets.token_urlsafe(TOKEN_BYTES)


def detect_session_purpose(token) -> str:
    """根据服务端签发的令牌格式判定用途。

    - None / 空字符串 → 40101（未携带凭证）；
    - 类型/长度异常，或 adm~ 前缀后剩余长度不足 → 40102（无效）；
    - 以 adm~ 开头且剩余部分长度合法 → admin；
    - 其他合法格式（历史无前缀与普通新会话）→ user。
    """
    if token is None or token == "":
        raise _missing_credential_error()
    if not isinstance(token, str) or not (
            MIN_TOKEN_LENGTH <= len(token) <= MAX_TOKEN_LENGTH):
        raise _invalid_session_error()
    if token.startswith(ADMIN_TOKEN_PREFIX):
        remainder = token[len(ADMIN_TOKEN_PREFIX):]
        if len(remainder) < MIN_TOKEN_LENGTH:
            raise _invalid_session_error()
        return SESSION_PURPOSE_ADMIN
    return SESSION_PURPOSE_USER


def _derive_admin_value(token_hash: str, message: str) -> str:
    """用会话 token_hash 作为 HMAC 密钥派生后台 CSRF / 操作上下文标识。

    返回值是不可反推摘要/令牌的非敏感标识（base64url 去填充）。
    """
    key = bytes.fromhex(token_hash)
    digest = hmac.new(key, message.encode("utf-8"), hashlib.sha256).digest()
    return base64.urlsafe_b64encode(digest).decode("ascii").rstrip("=")


def derive_admin_csrf_token(token_hash: str) -> str:
    """派生绑定当前后台会话的 CSRF 令牌 E(session)。"""
    return _derive_admin_value(token_hash, ADMIN_CSRF_MESSAGE)


def derive_admin_session_context(token_hash: str) -> str:
    """派生绑定当前后台会话的操作上下文标识 C(session)。"""
    return _derive_admin_value(token_hash, ADMIN_CONTEXT_MESSAGE)


def hash_session_token(token: str) -> str:
    """计算令牌的 SHA-256 哈希（64 位十六进制字符串）。

    为什么令牌用 SHA-256，而密码用 PBKDF2？
    - 令牌本身是 32 字节的高强度随机值，攻击者不可能“猜”出来，
      重点只是“数据库泄露后不能用哈希反推出令牌”，SHA-256 足够；
    - 用户密码是人选的、熵很低，必须用 PBKDF2 这样故意“算得慢”的算法拖慢暴力破解。
    两者用途不同，算法也就不同，不能混用。
    """
    if not isinstance(token, str):
        raise ValueError("令牌必须是字符串")
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def _normalize_token(token) -> str:
    """校验令牌的基本形态，并返回它的哈希。

    - None / 空字符串：完全没带凭证 → 40101（引导用户去登录）
    - 类型不对、长度异常：属于伪造或篡改 → 40102
    """
    if token is None or token == "":
        raise _missing_credential_error()
    if not isinstance(token, str) or not (
            MIN_TOKEN_LENGTH <= len(token) <= MAX_TOKEN_LENGTH):
        raise _invalid_session_error()
    return hash_session_token(token)


def _parse_stored_time(text) -> Optional[datetime]:
    """把数据库里的时间字符串解析成带时区的北京时间；格式不合规返回 None。

    S5.1 收尾修正：datetime.strptime 对宽度很“宽容”，像
    "2026-12-19 3:4:5"（缺前导零）、"2026-12-19  03:04:05"（多一个空格）
    都能解析成功，导致脏时间被当成合法会话继续使用。
    因此这里加一道严格校验：解析后按同一格式重新格式化，
    必须与原始字符串完全一致，否则一律视为格式异常。
    """
    if not isinstance(text, str):
        return None
    try:
        parsed = datetime.strptime(text, time_utils.DATETIME_FORMAT).replace(
            tzinfo=time_utils.BEIJING_TZ)
    except ValueError:
        return None
    if parsed.strftime(time_utils.DATETIME_FORMAT) != text:
        return None
    return parsed


def _needs_touch(last_seen_at, moment) -> bool:
    """判断是否到了更新 last_seen_at 的时间（间隔 5 分钟）。"""
    previous = _parse_stored_time(last_seen_at)
    if previous is None:
        return True
    now = time_utils.now_cn(moment)
    return (now - previous).total_seconds() >= LAST_SEEN_UPDATE_INTERVAL_SECONDS


def _touch_if_needed(conn, session_id: int, moment=None) -> int:
    """按间隔策略做条件更新，返回实际更新行数（0 表示不需要写或条件不满足）。"""
    now = time_utils.now_cn(moment)
    threshold = time_utils.format_datetime(
        now - timedelta(seconds=LAST_SEEN_UPDATE_INTERVAL_SECONDS))
    cursor = conn.execute(
        _TOUCH_SQL,
        (time_utils.format_datetime(now), session_id,
         time_utils.format_datetime(now), threshold),
    )
    return cursor.rowcount


def _touch_admin_if_needed(conn, session_id: int, token_hash: str, moment=None) -> int:
    """管理员会话的条件更新：仅成功访问且满足间隔、未过期、账号 active、角色 admin 时写入。"""
    now = time_utils.now_cn(moment)
    threshold = time_utils.format_datetime(
        now - timedelta(seconds=LAST_SEEN_UPDATE_INTERVAL_SECONDS))
    cursor = conn.execute(
        _ADMIN_TOUCH_SQL,
        (time_utils.format_datetime(now), session_id, token_hash,
         time_utils.format_datetime(now), threshold),
    )
    return cursor.rowcount


def _create_session_with_connection(conn, user_id: int, moment=None) -> dict:
    """在给定连接上创建会话（不提交、不关闭，由调用方决定）。"""
    row = conn.execute(
        'SELECT id, username, nickname, status FROM "user" WHERE id = ?', (user_id,)
    ).fetchone()

    if row is None:
        # 服务端内部错误：调用方传入的用户根本不存在
        raise SessionError(ERROR_SESSION_INVALID, "账号不存在或不可用")
    if row["status"] != "active":
        raise SessionError(ERROR_SESSION_INVALID, "账号已被禁用，无法登录")

    token = generate_session_token()
    token_hash = hash_session_token(token)

    created_at = time_utils.format_datetime(moment)
    expires_at = time_utils.format_datetime(time_utils.get_session_expiry(moment))

    cursor = conn.execute(
        "INSERT INTO user_session (user_id, token_hash, created_at, expires_at, last_seen_at) "
        "VALUES (?, ?, ?, ?, ?)",
        (row["id"], token_hash, created_at, expires_at, created_at),
    )

    return {
        "token": token,                    # 只在创建成功时交给接口层写入 Cookie
        "session_id": cursor.lastrowid,
        "user_id": row["id"],
        "created_at": created_at,
        "expires_at": expires_at,
        "user": UserOut.from_user_row(row),
    }


def create_session(user_id: int, db_path=None, connection=None, moment=None) -> dict:
    """创建登录会话。

    参数：
        user_id    ：后端已经确认过的用户 ID（绝不来自前端）；
        connection ：可选。S6 注册接口需要“建用户 + 建会话”在同一个事务里完成，
                     此时把事务里的连接传进来，本函数就只在这个连接上执行 SQL，
                     不会自己提交、回滚或关闭，避免嵌套事务和锁冲突；
                     注意：调用方要自己先用 database.transaction() 或 BEGIN 开启事务，
                     否则自动提交模式下这条 INSERT 会立即落盘，回滚就无效了；
        db_path    ：不传 connection 时使用；测试可指向临时数据库；
        moment     ：可选固定时间，便于单元测试。

    并发处理：
        自己开事务时使用 immediate=True。BEGIN IMMEDIATE 在事务开始就申请写锁，
        两个请求同时登录时，后到的会按 timeout（5 秒）排队等待，
        而不是“先读到数据再抢写锁”导致 database is locked。
    """
    if isinstance(user_id, bool) or not isinstance(user_id, int) or user_id <= 0:
        raise SessionError(ERROR_SESSION_INVALID, "账号不存在或不可用")

    if connection is not None:
        # 复用调用方的事务：这里绝不 commit / rollback / close
        return _create_session_with_connection(connection, user_id, moment)

    with database.transaction(db_path, immediate=True) as conn:
        return _create_session_with_connection(conn, user_id, moment)


def _create_admin_session_with_connection(conn, user_id: int, moment=None) -> dict:
    """在给定连接上创建管理员会话（不提交、不关闭，由调用方决定）。"""
    row = conn.execute(
        'SELECT id, username, nickname, status, role FROM "user" WHERE id = ?',
        (user_id,),
    ).fetchone()
    if row is None:
        raise SessionError(ERROR_SESSION_INVALID, "账号不存在或不可用")
    if row["status"] != "active":
        raise SessionError(ERROR_SESSION_INVALID, "账号已被禁用，无法登录")
    if row["role"] != "admin":
        raise SessionError(ERROR_ADMIN_FORBIDDEN, "管理员权限不足")

    token = generate_admin_session_token()
    token_hash = hash_session_token(token)
    now = time_utils.now_cn(moment)
    created_at = time_utils.format_datetime(now)
    expires_at = time_utils.format_datetime(
        now + timedelta(hours=config.ADMIN_SESSION_TTL_HOURS))

    cursor = conn.execute(
        "INSERT INTO user_session (user_id, token_hash, created_at, expires_at, last_seen_at) "
        "VALUES (?, ?, ?, ?, ?)",
        (row["id"], token_hash, created_at, expires_at, created_at),
    )
    return {
        "token": token,                    # 只在创建成功时交给接口层写入 Cookie
        "token_hash": token_hash,          # 仅服务端派生 CSRF/上下文使用，不返回前端
        "session_id": cursor.lastrowid,
        "user_id": row["id"],
        "username": row["username"],
        "nickname": row["nickname"],
        "role": row["role"],
        "created_at": created_at,
        "expires_at": expires_at,
    }


def create_admin_session(user_id: int, db_path=None, connection=None, moment=None) -> dict:
    """创建管理员后台独立会话（adm~ 令牌，默认 8 小时，与普通用户会话隔离）。"""
    if isinstance(user_id, bool) or not isinstance(user_id, int) or user_id <= 0:
        raise SessionError(ERROR_SESSION_INVALID, "账号不存在或不可用")

    if connection is not None:
        return _create_admin_session_with_connection(connection, user_id, moment)

    with database.transaction(db_path, immediate=True) as conn:
        return _create_admin_session_with_connection(conn, user_id, moment)


def _validate_with_connection(conn, token_hash: str, moment=None,
                              touch: bool = True):
    """在给定连接上完成“查询 + 校验”，可选顺带更新 last_seen_at。

    返回 (结果字典, 是否需要更新 last_seen_at)，把“判断”与“写入”分开，
    公共函数据此决定要不要另开短事务写库。
    """
    row = conn.execute(_SESSION_QUERY, (token_hash,)).fetchone()

    if row is None:
        # 不存在、已删除、或令牌被篡改
        raise _invalid_session_error()

    if row["status"] != "active":
        # 账号被禁用：即使会话还没过期，也不允许继续使用
        raise _invalid_session_error()

    expires_at = _parse_stored_time(row["expires_at"])
    if expires_at is None:
        # 数据库时间格式异常：宁可判定失效，也绝不错误放行
        raise _invalid_session_error()

    now = time_utils.now_cn(moment)
    if now >= expires_at:
        # 到期时间“小于等于当前时间”都算过期（边界相等即失效）
        raise _invalid_session_error()

    need_touch = _needs_touch(row["last_seen_at"], moment)
    if touch and need_touch:
        _touch_if_needed(conn, row["session_id"], moment)

    result = {
        "session_id": row["session_id"],
        "expires_at": row["expires_at"],
        "user": UserOut.from_user_row(row),
    }
    return result, need_touch


def validate_session(token, db_path=None, connection=None, moment=None,
                     expected_purpose: str = SESSION_PURPOSE_USER,
                     touch: bool = True) -> dict:
    """校验登录令牌，成功返回当前用户信息，失败抛出 SessionError。

    错误码区分：
    - 40101：完全没有携带令牌（未登录）；
    - 40102：令牌无效、用途不符、过期、已撤销、账号被禁用、数据异常。
    数据库连接层面的异常不会被 swallowed（不会伪装成“未登录”），
    而是原样抛给上层，由 S6 记录日志并返回 50001。

    S12.4：默认仍按普通用户用途（user）校验；把 adm~ 管理员令牌放进
    session Cookie 会因用途不符返回 40102。touch=False 时绝不写 last_seen_at。
    """
    token_hash = _normalize_token(token)
    if detect_session_purpose(token) != expected_purpose:
        raise _invalid_session_error()

    if connection is not None:
        # 复用调用方连接：查询与更新都在这个连接上完成，由调用方提交
        result, _ = _validate_with_connection(
            connection, token_hash, moment, touch=touch)
        return result

    # 第一步：只读校验（autocommit，不加写锁）
    with database.get_connection(db_path) as conn:
        result, need_touch = _validate_with_connection(
            conn, token_hash, moment, touch=False)

    # 第二步：确实需要时才写（短事务 + 条件更新）
    if touch and need_touch:
        with database.transaction(db_path, immediate=True) as conn:
            _touch_if_needed(conn, result["session_id"], moment)

    return result


def _validate_admin_with_connection(conn, token_hash: str, moment=None,
                                    touch: bool = False):
    """在给定连接上校验管理员会话：会话有效 → 账号 active → 未过期 → 角色 admin。"""
    row = conn.execute(_ADMIN_SESSION_QUERY, (token_hash,)).fetchone()
    if row is None:
        raise _invalid_session_error()
    if row["status"] != "active":
        raise _invalid_session_error()

    expires_at = _parse_stored_time(row["expires_at"])
    if expires_at is None:
        raise _invalid_session_error()

    now = time_utils.now_cn(moment)
    if now >= expires_at:
        raise _invalid_session_error()

    # 会话有效且账号 active，但数据库角色已不是 admin：40303（角色不足）
    if row["role"] != "admin":
        raise SessionError(ERROR_ADMIN_FORBIDDEN, "管理员权限不足")

    need_touch = _needs_touch(row["last_seen_at"], moment)
    if touch and need_touch:
        _touch_admin_if_needed(conn, row["session_id"], token_hash, moment)

    result = {
        "session_id": row["session_id"],
        "user_id": row["user_id"],
        "username": row["username"],
        "nickname": row["nickname"],
        "role": row["role"],
        "token_hash": token_hash,
        "expires_at": row["expires_at"],
        "last_seen_at": row["last_seen_at"],
        "purpose": SESSION_PURPOSE_ADMIN,
    }
    return result, need_touch


def validate_admin_session(token, db_path=None, connection=None, moment=None,
                           touch: bool = False) -> dict:
    """校验管理员后台会话（默认无写入 touch=False）。

    - 缺失/空 → 40101；
    - 非 adm~ 用途、格式异常、会话不存在、过期、账号禁用 → 40102；
    - 会话有效且账号 active 但角色不是 admin → 40303。
    只有 touch=True 且成功时才按 5 分钟阈值条件更新 last_seen_at。
    """
    if detect_session_purpose(token) != SESSION_PURPOSE_ADMIN:
        raise _invalid_session_error()
    token_hash = hash_session_token(token)

    if connection is not None:
        result, _ = _validate_admin_with_connection(
            connection, token_hash, moment, touch=touch)
        return result

    with database.get_connection(db_path) as conn:
        result, need_touch = _validate_admin_with_connection(
            conn, token_hash, moment, touch=False)

    if touch and need_touch:
        with database.transaction(db_path, immediate=True) as conn:
            _touch_admin_if_needed(conn, result["session_id"], token_hash, moment)

    return result


def touch_admin_session(session_id: int, token_hash: str, db_path=None,
                        moment=None) -> int:
    """成功 GET 后按间隔条件更新管理员会话的 last_seen_at（不延长 expires_at）。"""
    if isinstance(session_id, bool) or not isinstance(session_id, int) or session_id <= 0:
        return 0
    if not isinstance(token_hash, str) or len(token_hash) != 64:
        return 0
    # 先只读判断是否到了 5 分钟间隔，避免每次成功请求都申请写锁
    with database.get_connection(db_path) as conn:
        row = conn.execute(
            "SELECT last_seen_at FROM user_session WHERE id = ? AND token_hash = ?",
            (session_id, token_hash),
        ).fetchone()
    if row is None or not _needs_touch(row["last_seen_at"], moment):
        return 0
    with database.transaction(db_path, immediate=True) as conn:
        return _touch_admin_if_needed(conn, session_id, token_hash, moment)


def touch_admin_session_in_transaction(connection, session_id: int, token_hash: str,
                                       moment=None) -> int:
    """在调用方已开启的事务连接内按间隔条件更新管理员 last_seen_at（仅成功路径调用）。"""
    if isinstance(session_id, bool) or not isinstance(session_id, int) or session_id <= 0:
        return 0
    if not isinstance(token_hash, str) or len(token_hash) != 64:
        return 0
    return _touch_admin_if_needed(connection, session_id, token_hash, moment)


def revoke_user_sessions(user_id: int, db_path=None, connection=None) -> int:
    """删除某用户的全部会话行（用户端 + 后台、所有设备），返回删除数量。

    供后续禁用事务复用；本阶段不提供在线禁用接口。
    """
    if isinstance(user_id, bool) or not isinstance(user_id, int) or user_id <= 0:
        return 0
    if connection is not None:
        cursor = connection.execute(
            "DELETE FROM user_session WHERE user_id = ?", (user_id,))
        return cursor.rowcount
    with database.transaction(db_path, immediate=True) as conn:
        cursor = conn.execute(
            "DELETE FROM user_session WHERE user_id = ?", (user_id,))
        return cursor.rowcount


def delete_session(token, db_path=None, connection=None) -> int:
    """撤销（删除）指定令牌对应的会话，返回删除条数。

    重复删除返回 0，不抛异常（登出接口可以放心调用）。
    只删除 user_session 里的一行，绝不动用户、作品、聊天和额度记录。
    """
    if not isinstance(token, str) or token == "":
        return 0

    token_hash = hash_session_token(token)

    if connection is not None:
        cursor = connection.execute(
            "DELETE FROM user_session WHERE token_hash = ?", (token_hash,))
        return cursor.rowcount

    with database.transaction(db_path, immediate=True) as conn:
        cursor = conn.execute("DELETE FROM user_session WHERE token_hash = ?", (token_hash,))
        return cursor.rowcount


def _update_last_seen_with_connection(conn, session_id: int, moment=None) -> int:
    """在给定连接上更新 last_seen_at，但必须先确认会话仍然有效。"""
    row = conn.execute(
        "SELECT s.expires_at, s.last_seen_at, u.status "
        "FROM user_session s JOIN \"user\" u ON u.id = s.user_id WHERE s.id = ?",
        (session_id,),
    ).fetchone()

    if row is None:
        # 会话不存在（已删除/从未存在）
        return 0
    if row["status"] != "active":
        # 所属账号被禁用
        return 0

    expires_at = _parse_stored_time(row["expires_at"])
    if expires_at is None:
        # 时间格式异常，宁可不写
        return 0

    now = time_utils.now_cn(moment)
    if now >= expires_at:
        # 已过期
        return 0

    cursor = conn.execute(
        "UPDATE user_session SET last_seen_at = ? WHERE id = ?",
        (time_utils.format_datetime(now), session_id),
    )
    return cursor.rowcount


def update_last_seen(session_id: int, db_path=None, connection=None,
                     moment=None) -> int:
    """单独更新某会话的 last_seen_at（不修改 created_at / expires_at）。

    S5.1 修正：不能只凭 session_id 就更新。
    只有“会话存在 + 未过期 + 时间格式正常 + 所属用户 active”才写入，
    否则返回 0 且不改动任何记录；这与 validate_session() 的有效性判断保持一致。

    说明：validate_session() 内部会按 5 分钟间隔自动更新；
    这个函数用于需要“立即写入”或测试的场景。
    """
    if isinstance(session_id, bool) or not isinstance(session_id, int) or session_id <= 0:
        return 0

    if connection is not None:
        return _update_last_seen_with_connection(connection, session_id, moment)

    with database.transaction(db_path, immediate=True) as conn:
        return _update_last_seen_with_connection(conn, session_id, moment)


def cleanup_expired_sessions(db_path=None, connection=None, moment=None) -> int:
    """删除所有已过期的会话，返回清理数量。

    只实现清理函数，不启动定时任务；正式数据库不会自动执行。
    时间格式是固定的 "YYYY-MM-DD HH:MM:SS"，可以直接用字符串比较大小。
    """
    now_text = time_utils.format_datetime(moment)

    if connection is not None:
        cursor = connection.execute(
            "DELETE FROM user_session WHERE expires_at <= ?", (now_text,))
        return cursor.rowcount

    with database.transaction(db_path, immediate=True) as conn:
        cursor = conn.execute("DELETE FROM user_session WHERE expires_at <= ?", (now_text,))
        return cursor.rowcount
