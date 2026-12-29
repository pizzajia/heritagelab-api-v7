"""用户输入的纯校验规则（S4）。

本文件只做“检查”，不碰数据库、不做哈希、不建会话：
- 不查询用户名是否已存在（那是注册接口的事）；
- 不生成密码哈希（那是 auth_service 的事）。

为什么规则要集中在这里？
注册接口、登录接口、以后可能的“修改密码”都要用同一套规则。
如果每个地方各写一遍，很容易出现“注册允许 20 位、登录只允许 16 位”这类不一致。

所有提示都是中文，且绝不把用户输入的密码原文写进错误消息。
"""
import re
from typing import Optional

# —— 用户名规则（S4 采用，可在此集中调整）——
USERNAME_MIN_LENGTH = 3
USERNAME_MAX_LENGTH = 20
# 只允许英文字母、数字、下划线；用 ^...$ 配合 fullmatch 保证“整体匹配”，
# 而不是“包含一段合法内容就通过”。
USERNAME_PATTERN = re.compile(r"^[A-Za-z0-9_]+$")

# —— 密码规则（S4 采用，可在此集中调整）——
PASSWORD_MIN_LENGTH = 8
PASSWORD_MAX_LENGTH = 128


class ValidationError(ValueError):
    """输入不合法的异常。

    继承 ValueError 有两个好处：
    1. 单独使用时可以直接 raise；
    2. Pydantic 会把字段校验里抛出的 ValueError 自动转换成校验错误，
       并由 schemas.safe_error_messages() 转成中文提示。
    """


def validate_username(value) -> str:
    """校验用户名，合法时原样返回。

    规则：字符串、非空、3~20 个字符、只能英文字母/数字/下划线、区分大小写、
    不自动去空格、不自动改大小写。
    """
    if not isinstance(value, str):
        raise ValidationError("用户名必须是字符串")
    if value == "":
        raise ValidationError("用户名不能为空")
    if len(value) < USERNAME_MIN_LENGTH:
        raise ValidationError("用户名长度应为3至20个字符")
    if len(value) > USERNAME_MAX_LENGTH:
        raise ValidationError("用户名长度应为3至20个字符")
    if not USERNAME_PATTERN.fullmatch(value):
        # 空格、中文、换行、特殊符号都会走到这里
        raise ValidationError("用户名只能包含英文字母、数字和下划线")
    return value


def validate_password(value) -> str:
    """校验注册密码，合法时原样返回。

    规则：字符串、非空、8~128 个字符、不能全是空白字符；
    支持中文/特殊字符/空格；不裁剪首尾空格、不改大小写、不截断。
    """
    if not isinstance(value, str):
        raise ValidationError("密码必须是字符串")
    if value == "":
        raise ValidationError("密码不能为空")
    if len(value) < PASSWORD_MIN_LENGTH:
        raise ValidationError("密码长度不能少于8个字符")
    if len(value) > PASSWORD_MAX_LENGTH:
        raise ValidationError("密码长度不能超过128个字符")
    if value.strip() == "":
        # 例如 8 个空格：长度够了，但等于空密码
        raise ValidationError("密码不能全部由空白字符组成")
    return value


def validate_login_password(value) -> str:
    """登录时使用的最小校验：只查类型与长度上限。

    为什么不套用注册的复杂度规则？
    以后如果把注册密码长度从 8 位改到 10 位，老用户（8 位密码）还要能登录。
    登录只做“类型/非空/上限”检查，真正的判断交给密码验证逻辑。
    """
    if not isinstance(value, str):
        raise ValidationError("密码必须是字符串")
    if value == "":
        raise ValidationError("密码不能为空")
    if len(value) > PASSWORD_MAX_LENGTH:
        raise ValidationError("密码长度不能超过128个字符")
    return value


def validate_login_username(value) -> str:
    """登录时的用户名最小校验：只查类型、非空与长度上限，不做字符集限制。

    这样即使以后注册规则放宽/收紧，老用户也不会因为字符集变化而登录失败。
    """
    if not isinstance(value, str):
        raise ValidationError("用户名必须是字符串")
    if value == "":
        raise ValidationError("用户名不能为空")
    if len(value) > USERNAME_MAX_LENGTH:
        raise ValidationError("用户名长度应为3至20个字符")
    return value


def validate_password_confirmation(password, confirmation) -> bool:
    """判断两次输入的密码是否完全一致（供 S9 注册页面使用）。

    返回 True/False，不抛异常，也不在提示里包含密码内容。
    注意：确认密码只用于前端/接口层比对，绝不写入数据库。
    """
    if not isinstance(password, str) or not isinstance(confirmation, str):
        return False
    return password == confirmation


def describe_password_rule() -> Optional[str]:
    """返回给前端展示的密码规则说明（以后做注册页时可直接用）。"""
    return "密码长度 %d~%d 个字符，可以使用中文、字母、数字和特殊字符" % (
        PASSWORD_MIN_LENGTH, PASSWORD_MAX_LENGTH)
