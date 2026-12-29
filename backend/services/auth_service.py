"""用户密码的加盐哈希与验证（S3）。

本文件只做两件事：
1. hash_password()  ：把明文密码变成可安全存入数据库的三项信息；
2. verify_password()：用数据库里存的三项信息校验用户输入的密码是否正确。

只负责密码哈希与用户校验；注册/登录接口见 backend/api/auth.py，
Cookie 会话见 session_service.py。

为什么不能直接保存明文密码？
数据库一旦泄露（备份被拷走、服务器被入侵），明文密码会立刻暴露；
而且很多人多个网站用同一个密码，会连带影响用户的其它账号。
所以数据库里只保存“不可逆”的哈希值。

什么是密码哈希？
把密码交给一个单向算法，得到一串固定长度的乱码；这串乱码无法反推出原密码。
PBKDF2-HMAC-SHA256 就是这样一种算法。

什么是随机盐值？
每次设置密码时随机生成的一小段数据，和密码一起参与哈希计算。
它的作用：
- 同一个密码，因为盐不同，算出来的哈希也不同，攻击者无法用“彩虹表”批量比对；
- 两个用户即使密码一样，数据库里存的哈希也完全不同。

为什么迭代次数很重要？
PBKDF2 会把哈希运算重复很多次（本项目默认 600000 次）。
正常用户登录只算一次，感觉不到卡顿；攻击者想暴力猜测，每次尝试都要付出同样代价，
猜测成本因此成倍上升。
"""
import hashlib
import hmac
import secrets
from typing import Dict, Union

from backend import config

# 参数常量（与 user 表字段长度对应）
SALT_BYTES = 16                 # 16 字节随机盐（secrets 生成，密码学安全）
HASH_BYTES = 32                 # 32 字节哈希结果
SALT_HEX_LENGTH = SALT_BYTES * 2   # 转成十六进制后是 32 个字符
HASH_HEX_LENGTH = HASH_BYTES * 2   # 转成十六进制后是 64 个字符

# 迭代次数的上下限统一放在 config.py：
# - 新生成密码：config.PASSWORD_ITERATIONS_MIN ~ MAX（600000 ~ 2000000）
# - 验证历史记录：config.PASSWORD_ITERATIONS_VERIFY_MIN ~ VERIFY_MAX
# 这样业务代码没有“传入极低迭代次数”的入口，测试加速请使用本模块的 _pbkdf2 内部函数。

# 返回给调用方的键名与 user 表字段名保持一致，方便直接写库
PasswordRecord = Dict[str, Union[str, int]]


def generate_salt() -> bytes:
    """生成 16 字节随机盐。

    必须用 secrets 而不是 random：
    random 是伪随机，可被预测；secrets 使用操作系统提供的密码学安全随机源。
    """
    return secrets.token_bytes(SALT_BYTES)


def _pbkdf2(password: str, salt: bytes, iterations: int) -> bytes:
    """统一的 PBKDF2-HMAC-SHA256 计算入口（内部使用）。"""
    return hashlib.pbkdf2_hmac(
        "sha256",
        password.encode("utf-8"),   # 明确用 UTF-8，中文密码才不会乱码
        salt,
        iterations,
        dklen=HASH_BYTES,
    )


def hash_password(password: str) -> PasswordRecord:
    """生成密码存储信息。

    参数：
        password：用户输入的原始密码。这里不做去空格、改大小写等任何处理，
                 保证用户输入的密码与登录时验证的完全一致。

    为什么不再提供 iterations 参数？
    如果允许调用方传迭代次数，就可能有人传入 1 次，把密码保护降到几乎为零。
    现在迭代次数只能来自 config.PASSWORD_HASH_ITERATIONS（600000 ~ 2000000），
    单元测试要加速时改用本模块内部的 _pbkdf2()，不对外保留降低安全参数的入口。

    返回（字段名与 user 表一致）：
        {
            "password_hash": "64 个十六进制字符",
            "password_salt": "32 个十六进制字符",
            "hash_iterations": 600000
        }

    注意：返回结果中不含明文密码，也不要把它写进日志。
    """
    if not isinstance(password, str):
        raise ValueError("密码必须是字符串")

    iterations = config.PASSWORD_HASH_ITERATIONS
    # 防御性检查：即使有人直接改 config 里的值，也不允许低于安全下限
    if (not isinstance(iterations, int) or isinstance(iterations, bool)
            or iterations < config.PASSWORD_ITERATIONS_MIN
            or iterations > config.PASSWORD_ITERATIONS_MAX):
        raise ValueError("密码哈希迭代次数配置不合法，应为 %d ~ %d 的整数"
                         % (config.PASSWORD_ITERATIONS_MIN, config.PASSWORD_ITERATIONS_MAX))

    salt = generate_salt()
    digest = _pbkdf2(password, salt, iterations)

    return {
        "password_hash": digest.hex(),   # bytes → 十六进制字符串，便于存入 SQLite
        "password_salt": salt.hex(),
        "hash_iterations": iterations,
    }


def verify_password(password: str,
                    password_hash: str,
                    password_salt: str,
                    hash_iterations: Union[int, str]) -> bool:
    """校验密码是否正确。

    步骤：
        1. 检查输入类型与长度（格式不对直接失败，不放行）；
        2. 把十六进制盐值转回字节；
        3. 用“数据库里保存的迭代次数”重新算一次哈希；
        4. 用 hmac.compare_digest 做常数时间比较。

    为什么用保存在记录里的迭代次数？
    以后即使把默认值从 600000 调到 800000，老用户记录仍是 600000，
    用记录里的值计算才能继续验证通过，不会导致老用户无法登录。

    为什么用 hmac.compare_digest 而不是 == ？
    == 会在第一个不同字符处立刻返回，攻击者可以靠“响应快慢”逐位猜出正确哈希。
    compare_digest 无论是否相同都花差不多的时间，避免这种“计时攻击”。

    任何异常输入（盐不是十六进制、哈希长度不对、迭代次数离谱）都返回 False，
    绝不抛异常给上层、也绝不误判为通过。
    """
    try:
        # 1. 基本类型检查
        if not isinstance(password, str):
            return False
        if not isinstance(password_hash, str) or not isinstance(password_salt, str):
            return False

        # 2. 长度检查（避免后续转换抛异常，也能尽早拒绝脏数据）
        if len(password_salt) != SALT_HEX_LENGTH or len(password_hash) != HASH_HEX_LENGTH:
            return False

        # 3. 迭代次数检查：只接受真正的整数
        #    - bool 是 int 的子类，必须单独排除（True 会被当成 1）；
        #    - 不调用 int()，避免把 1.9 这类浮点数静默截断成 1；
        #    - 超出范围（负数、无穷大、异常大）一律判失败，防止被拖慢。
        if isinstance(hash_iterations, bool) or not isinstance(hash_iterations, int):
            return False
        iterations = hash_iterations
        if (iterations < config.PASSWORD_ITERATIONS_VERIFY_MIN
                or iterations > config.PASSWORD_ITERATIONS_VERIFY_MAX):
            return False

        # 4. 十六进制转字节（格式不对会抛 ValueError，下面统一捕获）
        salt = bytes.fromhex(password_salt)
        expected = bytes.fromhex(password_hash)
        if len(salt) != SALT_BYTES or len(expected) != HASH_BYTES:
            return False

        # 5. 用同样的盐和迭代次数重算，再做常数时间比较
        actual = _pbkdf2(password, salt, iterations)
        return hmac.compare_digest(actual, expected)
    except (ValueError, TypeError):
        # 存储数据损坏时验证失败即可，不要抛出异常，更不要放行
        return False
