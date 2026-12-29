"""注册 / 登录的请求与响应数据模型（S4，Pydantic 2.x）。

数据模型（schemas）负责三件事：
1. 明确“接口允许接收哪些字段”——多余字段直接拒绝，客户端无法偷偷传 user_id、status；
2. 明确“返回给前端哪些字段”——用字段白名单，避免把 password_hash 之类的内部信息泄露出去；
3. 复用 validators.py 的中文校验规则，保证注册/登录口径一致。

本文件不做数据库查询、不做密码哈希、不做会话，全部留给后续接口阶段。
"""
from typing import List, Optional

from pydantic import BaseModel, ConfigDict, SecretStr, ValidationError, field_validator

from backend.utils import validators

# 字段名 → 中文标签，用于把 Pydantic 的英文报错翻译成中文提示
FIELD_LABELS = {"username": "用户名", "password": "密码"}

# 常见错误类型 → 中文提示（避免把英文原文直接抛给用户）
TYPE_MESSAGES = {
    "missing": "不能为空",
    "extra_forbidden": "不允许提交额外字段",
    "string_type": "必须是字符串",
}

# 未知额外字段的固定提示：绝不回显客户端提交的字段名
EXTRA_FIELD_MESSAGE = "请求中包含不允许提交的额外字段"
# 允许携带“业务中文文案”的错误类型（S6 修正）。
# unknown_error 等未识别类型即使文案恰好合法，也一律兜底，
# 避免通过伪造错误类型把任意文案带出去。
ALLOWED_MESSAGE_TYPES = frozenset({"value_error"})

# 完全无法识别时的兜底提示
FALLBACK_MESSAGE = "请求参数不合法"

# 允许透传给用户的中文提示白名单（S5.1 收尾：按字段分组）。
# 只认“该字段自己的固定文案”：用户名不能配密码的提示，反之亦然。
# 这些文案来自 backend/utils/validators.py；以后新增规则时要把新文案加到对应字段下。
FIELD_MESSAGES = {
    "username": frozenset({
        "用户名必须是字符串",
        "用户名不能为空",
        "用户名长度应为3至20个字符",
        "用户名只能包含英文字母、数字和下划线",
    }),
    "password": frozenset({
        "密码必须是字符串",
        "密码不能为空",
        "密码长度不能少于8个字符",
        "密码长度不能超过128个字符",
        "密码不能全部由空白字符组成",
    }),
}


def _iter_errors(exc) -> List[dict]:
    """从异常中取出错误列表，并保证不携带原始输入。

    两类异常要区别对待（S5 修正）：
    - Pydantic 的 ValidationError：errors() 支持 include_input 等参数，直接关闭；
    - FastAPI 的 RequestValidationError：它的 errors() 不接受这些参数，
      传进去会抛 TypeError，因此只能手动只保留 type / loc / msg 三个字段，
      把 input、ctx、url 全部丢掉（这些可能包含密码原文或调试信息）。
    """
    if isinstance(exc, ValidationError):
        return exc.errors(include_input=False, include_url=False, include_context=False)

    raw_errors = exc.errors() if hasattr(exc, "errors") else []
    cleaned = []
    for err in raw_errors:
        if not isinstance(err, dict):
            continue
        cleaned.append({
            "type": err.get("type"),
            "loc": tuple(err.get("loc", ()) or ()),
            "msg": str(err.get("msg", "")),
        })
    return cleaned


def safe_error_messages(exc) -> List[str]:
    """把 Pydantic / FastAPI 校验异常转换成“安全的中文提示列表”。

    安全体现在三处：
    1. 只取 type / loc / msg，不取 input（否则密码原文可能出现在报错里）；
    2. 字段名走白名单：只有 username、password 有中文名，
       其它字段（含客户端乱传的字段名）一律用固定提示，不回显；
    3. 无法识别的错误内容统一用固定中文兜底，不透传英文原文。

    供 S6 注册/登录接口复用：
        except (ValidationError, RequestValidationError) as exc:
            return fail(40104, message=safe_error_messages(exc)[0])
    """
    messages = []
    for err in _iter_errors(exc):
        err_type = err.get("type")
        parts = [str(p) for p in err.get("loc", ()) if p != "body"]
        field = parts[-1] if parts else ""

        # 额外字段：不回显客户端提交的字段名
        if err_type == "extra_forbidden":
            messages.append(EXTRA_FIELD_MESSAGE)
            continue

        # 字段名必须在白名单里，未知字段一律兜底（不回显字段名）
        label = FIELD_LABELS.get(field)
        if label is None:
            messages.append(FALLBACK_MESSAGE)
            continue

        if err_type in TYPE_MESSAGES:
            msg = TYPE_MESSAGES[err_type]
        elif err_type in ALLOWED_MESSAGE_TYPES:
            msg = str(err.get("msg", "")).strip()
            # Pydantic 会把 ValueError 包装成 "Value error, 我们的中文提示"
            if msg.startswith("Value error, "):
                msg = msg[len("Value error, "):]
            # 提示文案必须属于“本字段”的白名单，否则说明类型/字段/文案对不上
            if msg not in FIELD_MESSAGES[field]:
                messages.append(FALLBACK_MESSAGE)
                continue
        else:
            # 只有 value_error 才可能携带业务文案，其他类型一律兜底
            messages.append(FALLBACK_MESSAGE)
            continue

        messages.append("%s：%s" % (label, msg))

    if not messages:
        messages.append(FALLBACK_MESSAGE)
    return messages


class RegisterRequest(BaseModel):
    """注册请求：只允许 username + password（与计划书 6.4 示例一致）。

    - extra="forbid"：传 user_id / status / password_hash / 额度等字段会被拒绝；
    - hide_input_in_errors=True：校验报错时不回显原始输入（含密码）；
    - password 使用 SecretStr：打印模型、序列化时都不会出现明文。
    """

    model_config = ConfigDict(
        extra="forbid",              # 拒绝未定义字段
        hide_input_in_errors=True,   # 报错信息里不带原始输入
        str_strip_whitespace=False,  # 不自动去空格（用户名/密码都要原样检查）
    )

    username: str
    password: SecretStr

    @field_validator("username", mode="before")
    @classmethod
    def _check_username(cls, value):
        # 类型判断放在 before 阶段，才能给出中文提示（而不是 Pydantic 的英文报错）
        return validators.validate_username(value)

    @field_validator("password", mode="before")
    @classmethod
    def _check_password(cls, value):
        if isinstance(value, SecretStr):
            value = value.get_secret_value()
        if not isinstance(value, str):
            raise validators.ValidationError("密码必须是字符串")
        validators.validate_password(value)
        return value


class LoginRequest(BaseModel):
    """登录请求：只允许 username + password。

    登录不套用注册的复杂度规则（见 validators.validate_login_password 的说明），
    只做类型、非空和长度上限检查，保证以后注册规则调整不影响老用户登录。
    """

    model_config = ConfigDict(
        extra="forbid",
        hide_input_in_errors=True,
        str_strip_whitespace=False,
    )

    username: str
    password: SecretStr

    @field_validator("username", mode="before")
    @classmethod
    def _check_username(cls, value):
        return validators.validate_login_username(value)

    @field_validator("password", mode="before")
    @classmethod
    def _check_password(cls, value):
        if isinstance(value, SecretStr):
            value = value.get_secret_value()
        if not isinstance(value, str):
            raise validators.ValidationError("密码必须是字符串")
        validators.validate_login_password(value)
        return value


class UserOut(BaseModel):
    """返回给前端的用户公开信息（字段白名单）。

    数据库里的字段叫 id，接口对外统一叫 user_id；
    password_hash / password_salt / hash_iterations / token 等一律不出现。
    """

    model_config = ConfigDict(extra="forbid")

    user_id: int
    username: str
    nickname: Optional[str] = None

    @classmethod
    def from_user_row(cls, row) -> "UserOut":
        """把数据库查询结果（sqlite3.Row 或 dict）转成公开信息。

        这里显式列出字段，等于一张“白名单”：
        以后 user 表新增了敏感列，也不会被自动带出去。
        """
        return cls(
            user_id=row["id"],
            username=row["username"],
            nickname=row["nickname"],
        )
