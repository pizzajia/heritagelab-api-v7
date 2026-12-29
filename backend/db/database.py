"""数据库连接工具（只负责“怎么连数据库”，不负责建表）。

分工说明：
- 本文件 database.py：提供连接、查询、事务的工具函数；
- init_db.py：负责建表和建索引（表结构定义在那里）。

S1.1 修正说明（重要）：
Python 自带的 sqlite3 在默认设置（isolation_level=""）下，只有 INSERT / UPDATE / DELETE
这类写数据语句才会自动开启事务；CREATE TABLE、CREATE INDEX 这类建表建索引语句
会立刻自动提交。结果就是：初始化脚本执行到一半出错时，前面已经建好的表和索引
“撤不回来”。

因此这里改为：
1. 连接统一使用 isolation_level=None（关闭 Python 的隐式事务管理）；
2. 由 transaction() 显式执行 BEGIN / BEGIN IMMEDIATE 开启事务；
3. 全部成功才 commit，任一语句失败就 rollback。
这样建表和建索引也能整体回滚，符合计划书“要么全部成功、要么全部撤销”的要求。
"""
import sqlite3
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator, Optional, Union

from backend import config

# 数据库被别人占用（例如另一个写操作还没结束）时，最多等待的秒数。
# 不设置的话，SQLite 默认可能很快报 "database is locked"。
CONNECT_TIMEOUT_SECONDS = 5

# 允许调用方传入 str 或 Path 类型的数据库路径，方便测试时指向临时数据库。
DbPath = Optional[Union[str, Path]]

# SQLite 的 INTEGER 是有符号 64 位整数。
# 页码偏移量或查询 id 超过这个值再传给 SQLite，会抛 OverflowError，
# 所以导入工具与查询服务统一引用这个常量做边界判断。
SQLITE_MAX_INTEGER = 2 ** 63 - 1


def resolve_db_path(db_path: DbPath = None) -> Path:
    """确定这次要用的数据库文件路径。

    默认使用 config.DB_PATH（也就是 data/app.db）。
    测试时可以传入临时目录里的路径，从而完全不碰正式数据库。
    """
    return Path(db_path) if db_path is not None else config.DB_PATH


def connect(db_path: DbPath = None) -> sqlite3.Connection:
    """新建一个数据库连接，并设置好我们需要的规则。

    1. timeout=5：数据库被占用时最多等 5 秒，避免请求一直卡住。
    2. row_factory = sqlite3.Row：查询结果可以按字段名读取，如 row["username"]。
    3. PRAGMA foreign_keys = ON：开启外键约束，防止写入“指向不存在用户”的脏数据。
    4. isolation_level=None：关闭 Python 的“隐式事务”，改由 transaction() 显式控制。
       如果不关掉，我们自己再执行 BEGIN 就可能出现“事务里又开事务”的报错。

    注意：SQLite 的外键约束默认是关闭的，而且“每个连接都要单独打开”，
    所以这里在每次建立连接后都执行一次。
    """
    path = resolve_db_path(db_path)
    # 首次运行时 data 目录可能不存在（例如全新环境），先确保父目录存在。
    path.parent.mkdir(parents=True, exist_ok=True)

    conn = sqlite3.connect(
        str(path),
        timeout=CONNECT_TIMEOUT_SECONDS,
        isolation_level=None,   # 自动提交模式：事务完全由我们自己用 BEGIN 控制
    )
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


@contextmanager
def get_connection(db_path: DbPath = None) -> Iterator[sqlite3.Connection]:
    """只读或普通查询使用：进入 with 拿到连接，离开 with 时一定会关闭连接。

    用法：
        with get_connection() as conn:
            rows = conn.execute("SELECT * FROM heritage").fetchall()
    """
    conn = connect(db_path)
    try:
        yield conn
    finally:
        # 无论 with 内部是否出错，都关闭连接，避免连接泄漏。
        conn.close()


@contextmanager
def transaction(db_path: DbPath = None, immediate: bool = False) -> Iterator[sqlite3.Connection]:
    """写操作使用：显式开启事务，正常结束自动提交，出错自动回滚。

    参数：
        db_path   ：数据库路径，默认 data/app.db；测试时可指向临时库。
        immediate ：是否使用 BEGIN IMMEDIATE。
                    - False（默认）：BEGIN，开销小，适合普通业务写入；
                    - True：BEGIN IMMEDIATE，一开始就申请写锁，
                      适合“先统计再写入”的额度扣减场景，
                      能避免两个请求同时读到“还剩 1 次”而一起通过。

    用法：
        with transaction() as conn:
            conn.execute("INSERT INTO user (...) VALUES (...)")

    为什么需要显式 BEGIN？
    sqlite3 默认只对写数据的语句自动开事务，建表语句不在事务里，
    出错时无法撤销。显式 BEGIN 之后，建表、建索引、写数据统统受同一事务保护：
    成功一起生效，失败一起撤销。
    """
    conn = connect(db_path)
    begin_sql = "BEGIN IMMEDIATE" if immediate else "BEGIN"
    try:
        conn.execute(begin_sql)   # 显式开启事务（BEGIN 之前不会有任何隐式事务）
        yield conn
        conn.commit()             # 全部成功：提交，数据真正写入磁盘
    except Exception:
        # 任一语句失败（包括 BEGIN 本身失败）：撤销本次事务里的全部修改
        conn.rollback()
        raise                     # 再把异常抛出去，让上层决定怎么提示
    finally:
        conn.close()              # 最后一定要关闭连接
