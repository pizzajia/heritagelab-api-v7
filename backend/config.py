"""后端配置：从环境变量读取，未配置时使用安全默认值。

说明：AI 问答（DeepSeek）与 AI 图片创作（豆包 Seedream）均已在 S10 / S11 接入；
未配置对应密钥不会影响网站启动，相关接口会返回友好的不可用提示且不扣额度。
"""
import os
from pathlib import Path

from dotenv import load_dotenv

# 项目根目录（backend/ 的上一级）
BASE_DIR = Path(__file__).resolve().parent.parent

# 在读取任何环境变量之前，先加载项目根目录下的 .env 文件。
# .env 不存在时 load_dotenv 会静默跳过，不会报错，所以没有 .env 也能启动。
load_dotenv(BASE_DIR / ".env")

# —— 目录 ——
FRONTEND_DIR = BASE_DIR / "frontend"  # 前端页面目录，挂载为网站根路径
STATE_ROOT = Path(os.environ["HL_STATE"])
UPLOADS_DIR = STATE_ROOT / "uploads"    # 图片目录，挂载为 /static
DATA_DIR = STATE_ROOT / "data"          # 数据目录
DB_PATH = DATA_DIR / "app.db"         # SQLite 数据库文件（不要提交到 Git）

# —— 非遗数据源（S8.2；S11.1 起默认 sqlite）——
# json  ：读取 data/heritage_data.json；
# sqlite：查询 SQLite 的 heritage 表。
# 网站启动时会自动补齐缺失的已审核非遗资料（只插入缺失 id，不覆盖已有记录），
# 因此全新安装后图录、AI 问答、AI 图片创作都能读到同样的 13 项资料。
HERITAGE_DATA_SOURCE = os.getenv("HERITAGE_DATA_SOURCE", "sqlite").strip().lower()

APP_NAME = os.getenv("APP_NAME", "AI非遗文化创作工坊")
APP_VERSION = "0.1.0"

# —— AI 服务商 ——
AI_PROVIDER = os.getenv("AI_PROVIDER", "")

DEEPSEEK_API_KEY = os.getenv("DEEPSEEK_API_KEY", "")
DEEPSEEK_BASE_URL = os.getenv("DEEPSEEK_BASE_URL", "https://api.deepseek.com")
# 项目要求使用 DeepSeek V4.1 Flash，官方模型标识为 deepseek-flash。
# 如果 .env 里显式写了 DEEPSEEK_MODEL，则以 .env 为准。
DEEPSEEK_MODEL = os.getenv("DEEPSEEK_MODEL", "deepseek-flash")

# 思考模式：本项目是普通非遗知识问答，默认显式关闭，避免无关推理开销。
# 取值 enabled / disabled，对应请求体里的 thinking.type。
DEEPSEEK_THINKING_MODE = os.getenv("DEEPSEEK_THINKING_MODE", "disabled")

# 火山引擎方舟（豆包 Seedream）图片生成，S11 接入。
# 官方接口地址：https://ark.cn-beijing.volces.com/api/v3/images/generations
# 未配置 API Key 时不会发起任何请求，页面会明确提示“尚未配置”。
ARK_API_KEY = os.getenv("ARK_API_KEY", "")
# 允许 .env 里留空：留空时使用官方地址与默认模型，不会因为空字符串失效。
ARK_BASE_URL = (os.getenv("ARK_BASE_URL", "").strip()
                or "https://ark.cn-beijing.volces.com/api/v3")
# 默认模型为官方当前在售的 Seedream 5.0 pro（模型 ID 已在官方文档核实）。
ARK_IMAGE_MODEL = (os.getenv("ARK_IMAGE_MODEL", "").strip()
                   or "doubao-seedream-5-0-pro-260628")
# 图片生成耗时通常长于文本，单独给一个更宽松的超时（秒），在下面 _read_int_env 定义后读取。
# 是否要求上游在图片右下角添加“AI 生成”水印；官方默认 true。
ARK_IMAGE_WATERMARK = os.getenv("ARK_IMAGE_WATERMARK", "true").strip().lower() == "true"
# 返回格式：b64_json（默认，直接解码，避免临时链接失效）或 url（后端立即下载转存）。
ARK_IMAGE_RESPONSE_FORMAT = os.getenv("ARK_IMAGE_RESPONSE_FORMAT", "b64_json").strip().lower()

AI_TIMEOUT_SECONDS = int(os.getenv("AI_TIMEOUT_SECONDS", "30"))
AI_MAX_OUTPUT_TOKENS = int(os.getenv("AI_MAX_OUTPUT_TOKENS", "1024"))

# —— 每日 AI 额度 ——
AI_QUOTA_CHAT_PER_DAY = int(os.getenv("AI_QUOTA_CHAT_PER_DAY", "5"))
AI_QUOTA_IMAGE_PER_DAY = int(os.getenv("AI_QUOTA_IMAGE_PER_DAY", "5"))
# 业务时间固定为北京时间：不再从环境变量读取。
# 原因：额度按“北京时间自然日”重置，如果允许改成 UTC 等其他时区，
# 额度日期就会整体偏移，与计划书 3.10 的规则冲突。
QUOTA_TIMEZONE = "Asia/Shanghai"


def _read_int_env(name: str, default: int, minimum: int, maximum: int) -> int:
    """读取整数型环境变量，并做明确的合法性校验。

    为什么不直接 int(os.getenv(...))？
    - 配置写错（如 600000a）时直接抛 ValueError，启动阶段就暴露问题，
      而不是等到用户注册时才莫名失败；
    - 限制上下限，避免配置过小导致密码哈希太弱，或过大导致登录卡死。
    """
    raw = os.getenv(name, "").strip()
    if raw == "":
        return default
    try:
        value = int(raw)
    except ValueError:
        raise ValueError("%s 必须是整数，当前配置值：%r" % (name, raw))
    if value < minimum or value > maximum:
        raise ValueError(
            "%s 超出允许范围（%d ~ %d），当前配置值：%d" % (name, minimum, maximum, value)
        )
    return value


# —— 密码哈希（S3 / S4 统一管理）——
# PBKDF2-HMAC-SHA256 迭代次数。OWASP 建议不低于 600000 次。
# 下面三个常量集中管理上下限，避免 config、auth_service、测试各处硬编码不同数字。
PASSWORD_ITERATIONS_MIN = 600000        # 新生成密码允许的最低迭代次数
PASSWORD_ITERATIONS_MAX = 2000000       # 新生成密码允许的最高迭代次数
PASSWORD_ITERATIONS_VERIFY_MIN = 1      # 验证旧记录时允许的最低值（兼容历史数据）
PASSWORD_ITERATIONS_VERIFY_MAX = 2000000  # 验证时允许的最高值，防止被异常值拖慢

PASSWORD_HASH_ITERATIONS = _read_int_env(
    "PASSWORD_HASH_ITERATIONS",
    600000,
    PASSWORD_ITERATIONS_MIN,
    PASSWORD_ITERATIONS_MAX,
)

# 图片生成超时（秒）：官方生图通常需要数十秒，默认 90 秒。
ARK_IMAGE_TIMEOUT_SECONDS = _read_int_env("ARK_IMAGE_TIMEOUT_SECONDS", 90, 10, 600)

# —— 图片上传（S12.1）——
# 单张上传图片上限：固定 5 × 1024 × 1024 字节（5MB），不通过环境变量放宽
UPLOAD_MAX_BYTES = 5 * 1024 * 1024
# 未发布上传图片的保留小时数（默认 24 小时），过期后不可读取、不可用于发布
UPLOAD_TEMP_TTL_HOURS = _read_int_env("UPLOAD_TEMP_TTL_HOURS", 24, 1, 720)

# —— 限流 ——
RATE_LIMIT_CHAT_PER_MIN = int(os.getenv("RATE_LIMIT_CHAT_PER_MIN", "20"))
RATE_LIMIT_IMAGE_PER_MIN = int(os.getenv("RATE_LIMIT_IMAGE_PER_MIN", "5"))
RATE_LIMIT_UPLOAD_PER_MIN = int(os.getenv("RATE_LIMIT_UPLOAD_PER_MIN", "10"))

# —— 登录会话 ——
SESSION_TTL_DAYS = int(os.getenv("SESSION_TTL_DAYS", "7"))
COOKIE_SECURE = os.getenv("COOKIE_SECURE", "false").lower() == "true"
# S12.4 管理员后台独立会话有效期（小时）：默认 8 小时，允许配置 1~72 小时。
# 与普通用户 7 天会话相互独立，不延长（不做滑动续期）。
ADMIN_SESSION_TTL_HOURS = _read_int_env("ADMIN_SESSION_TTL_HOURS", 8, 1, 72)

# —— 跨域 ——
CORS_ALLOW_ORIGINS = os.getenv("CORS_ALLOW_ORIGINS", "http://localhost:8000")
