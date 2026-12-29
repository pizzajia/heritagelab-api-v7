"""北京时间工具。

为什么必须统一用北京时间？
1. 业务规则是“每天北京时间 00:00 重置额度”，如果服务器在别的时区（或部署到国外），
   用服务器本地时间就会算错日期，用户可能一天用 10 次或 0 次；
2. 前端传来的时间不可信（用户能改浏览器时间），所以时间只由后端计算；
3. 全项目统一调用本文件，避免各处自己写 datetime.now() 导致口径不一致。

Windows 时区数据说明：
Python 3.9+ 的 ZoneInfo 依赖系统时区数据库（Windows 默认没有），
或者需要额外安装 tzdata 包。本项目不引入第三方依赖，因此：
- 优先使用 ZoneInfo("Asia/Shanghai")；
- 如果系统缺少时区数据（ZoneInfoNotFoundError），退回到“固定 UTC+8”的时区对象。
  固定 UTC+8 只适用于本项目“北京时间自然日”的计算场景，
  不包含历史上的夏令时等复杂规则（中国 1991 年后已不再实行夏令时，对本项目无影响）。
- 绝不会偷偷使用服务器本地时区。
"""
from datetime import date, datetime, time, timedelta, timezone, tzinfo
from typing import Optional, Tuple
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from backend import config

# 时区名称与时间格式，集中定义，避免各处硬编码字符串。
# S3 修正：固定为 Asia/Shanghai，不再读取环境变量。
# 如果允许通过 QUOTA_TIMEZONE 改成 UTC 等时区，额度所属日期会整体偏移，
# 与计划书 3.10“按北京时间每天 00:00 重置”的规则冲突。
TIMEZONE_NAME = "Asia/Shanghai"
TIMEZONE_LABEL = "Asia/Shanghai"        # 对外说明用的时区标识
DATETIME_FORMAT = "%Y-%m-%d %H:%M:%S"   # 数据库里存的时间格式
DATE_FORMAT = "%Y-%m-%d"                # 额度日期格式

# 缺少时区数据库时使用的固定偏移：东八区
FALLBACK_OFFSET = timedelta(hours=8)


def load_beijing_timezone() -> Tuple[tzinfo, bool]:
    """加载北京时区，返回 (时区对象, 是否使用了兼容方案)。

    - 正常情况：返回 ZoneInfo("Asia/Shanghai")，第二个值为 False；
    - 系统缺少时区数据：返回固定 UTC+8，第二个值为 True。

    单独写成函数，方便单元测试模拟“时区数据缺失”的场景。
    """
    try:
        return ZoneInfo(TIMEZONE_NAME), False
    except ZoneInfoNotFoundError:
        # 兼容方案：固定 UTC+8（不读服务器本地时区）
        return timezone(FALLBACK_OFFSET), True


# 模块加载时确定一次时区，后续所有函数共用
BEIJING_TZ, USING_FALLBACK_TZ = load_beijing_timezone()


def now_cn(moment: Optional[datetime] = None) -> datetime:
    """获取北京时间。

    参数 moment：
        - 不传：返回当前北京时间（带时区信息）；
        - 传“带时区”的时间：转换成北京时间（例如测试里传 UTC 时间）；
        - 传“不带时区”的时间：按北京时间理解（方便测试里写 23:59:59 这种固定时刻）。

    注意：这里用参数代替“在默认参数里写 datetime.now()”，
    因为默认参数只在函数定义时计算一次，会导致时间永远不变（常见错误）。
    """
    if moment is None:
        return datetime.now(BEIJING_TZ)
    if moment.tzinfo is None:
        return moment.replace(tzinfo=BEIJING_TZ)
    return moment.astimezone(BEIJING_TZ)


def today_cn(moment: Optional[datetime] = None) -> date:
    """获取北京时间的“今天”（日期对象）。"""
    return now_cn(moment).date()


def format_datetime(moment: Optional[datetime] = None) -> str:
    """把时间格式化成数据库使用的字符串：YYYY-MM-DD HH:MM:SS。"""
    return now_cn(moment).strftime(DATETIME_FORMAT)


def get_quota_date(moment: Optional[datetime] = None) -> str:
    """获取额度所属日期（北京时间自然日）：YYYY-MM-DD。

    额度表 ai_usage_log.quota_date 就存这个值，
    统计时只按它分组，从而天然实现“每天 00:00 重置”。
    """
    return now_cn(moment).strftime(DATE_FORMAT)


def next_reset_at(moment: Optional[datetime] = None) -> datetime:
    """获取下一次额度重置时间：北京时间次日 00:00:00。"""
    current = now_cn(moment)
    tomorrow = current.date() + timedelta(days=1)
    # combine 生成“日期 + 00:00:00”，再补上时区
    return datetime.combine(tomorrow, time.min).replace(tzinfo=BEIJING_TZ)


def get_session_expiry(moment: Optional[datetime] = None) -> datetime:
    """计算登录会话的过期时间：当前时间 + SESSION_TTL_DAYS 天。

    天数来自 backend/config.py 的 SESSION_TTL_DAYS（默认 7 天），
    不在这里写死，方便以后通过环境变量调整。
    """
    return now_cn(moment) + timedelta(days=config.SESSION_TTL_DAYS)
