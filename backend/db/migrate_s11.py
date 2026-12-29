"""S11 数据库迁移方案（可重复执行、可回滚）。

背景（为什么需要这份迁移）：
- 现有 generated_image 表只有 file_id / prompt / optimized_prompt / model / size；
- 图片归属目前可以通过 ai_usage_log.generated_image_id + user_id 安全推导，
  但“请求编号绑定原始参数”“按用户直接查询生成记录”需要更直接的字段；
- 本轮**不修改正式数据库结构**，只提供脚本，并在临时副本上验证。

迁移内容（版本 11）：
1. generated_image 增加 user_id / request_id / status / heritage_id / category /
   style / aspect / quota_date / error_code / params_digest；
2. ai_usage_log 增加 params_digest（用于重启后仍能识别“同号不同参”）；
3. 新增按用户、按请求编号查询的索引。

使用方式（务必先备份，并先在没有用户的临时副本上演练）：
    python -m backend.db.migrate_s11 --db data\\app.db --status
    python -m backend.db.migrate_s11 --db <临时副本.db> --apply
    python -m backend.db.migrate_s11 --db <临时副本.db> --rollback

注意：
- 本脚本不会被网站启动流程自动调用；
- 回滚依赖 SQLite 的 DROP COLUMN（3.35+），执行前会检查版本；
- 迁移只增加字段与索引，不修改、不删除任何已有记录。
"""
import argparse
import sqlite3
import sys

from backend.db import database
from backend.utils import time_utils

MIGRATION_VERSION = 11
MIGRATION_NAME = "s11_image_ownership"

# generated_image 新增字段：只加列，不改已有列
GENERATED_IMAGE_COLUMNS = (
    ("user_id", "INTEGER REFERENCES \"user\"(id)"),
    ("request_id", "TEXT"),
    ("status", "TEXT"),
    ("heritage_id", "INTEGER"),
    ("heritage_name", "TEXT"),
    ("category", "TEXT"),
    ("style", "TEXT"),
    ("aspect", "TEXT"),
    ("quota_date", "TEXT"),
    ("error_code", "TEXT"),
    ("params_digest", "TEXT"),
)

# ai_usage_log 新增字段
USAGE_COLUMNS = (
    ("params_digest", "TEXT"),
)

# 回滚时按相反顺序删除，避免依赖顺序出错
ROLLBACK_GENERATED = tuple(reversed(GENERATED_IMAGE_COLUMNS))
ROLLBACK_USAGE = tuple(reversed(USAGE_COLUMNS))

INDEXES = (
    "CREATE INDEX IF NOT EXISTS idx_generated_image_user "
    "ON generated_image(user_id)",
    "CREATE UNIQUE INDEX IF NOT EXISTS idx_generated_image_request "
    "ON generated_image(request_id) WHERE request_id IS NOT NULL",
    "CREATE INDEX IF NOT EXISTS idx_usage_generated_image "
    "ON ai_usage_log(generated_image_id) WHERE generated_image_id IS NOT NULL",
)

INDEX_NAMES = (
    "idx_generated_image_user",
    "idx_generated_image_request",
    "idx_usage_generated_image",
)


class MigrationError(Exception):
    """迁移无法安全执行（版本过低、表不存在等）。"""


def _columns(conn, table):
    return {row[1] for row in conn.execute("PRAGMA table_info(%s)" % table).fetchall()}


def _ensure_table(conn, table):
    row = conn.execute(
        "SELECT name FROM sqlite_master WHERE type = 'table' AND name = ?",
        (table,)).fetchone()
    if row is None:
        raise MigrationError("缺少数据表：%s" % table)


def status(db_path=None):
    """返回迁移状态，不修改数据库。"""
    with database.get_connection(db_path) as conn:
        _ensure_table(conn, "generated_image")
        _ensure_table(conn, "ai_usage_log")
        existing = _columns(conn, "generated_image")
        usage = _columns(conn, "ai_usage_log")
        try:
            applied = {row[0] for row in conn.execute(
                "SELECT version FROM schema_migration").fetchall()}
        except sqlite3.OperationalError:
            applied = set()
        indexes = {row[0] for row in conn.execute(
            "SELECT name FROM sqlite_master WHERE type = 'index'").fetchall()}
    return {
        "sqlite_version": sqlite3.sqlite_version,
        "applied": MIGRATION_VERSION in applied,
        "missing_columns": [name for name, _ in GENERATED_IMAGE_COLUMNS
                            if name not in existing],
        "missing_usage_columns": [name for name, _ in USAGE_COLUMNS if name not in usage],
        "missing_indexes": [name for name in INDEX_NAMES if name not in indexes],
    }


def apply(db_path=None):
    """执行迁移；可重复执行，已存在的字段/索引会跳过。"""
    with database.transaction(db_path, immediate=True) as conn:
        _ensure_table(conn, "generated_image")
        _ensure_table(conn, "ai_usage_log")
        conn.execute(
            "CREATE TABLE IF NOT EXISTS schema_migration ("
            "version INTEGER PRIMARY KEY, name TEXT NOT NULL, applied_at TEXT NOT NULL)")

        added = []
        existing = _columns(conn, "generated_image")
        for name, ddl in GENERATED_IMAGE_COLUMNS:
            if name in existing:
                continue
            conn.execute('ALTER TABLE generated_image ADD COLUMN "%s" %s' % (name, ddl))
            added.append("generated_image." + name)

        usage = _columns(conn, "ai_usage_log")
        for name, ddl in USAGE_COLUMNS:
            if name in usage:
                continue
            conn.execute('ALTER TABLE ai_usage_log ADD COLUMN "%s" %s' % (name, ddl))
            added.append("ai_usage_log." + name)

        for statement in INDEXES:
            conn.execute(statement)

        conn.execute(
            "INSERT OR IGNORE INTO schema_migration (version, name, applied_at) "
            "VALUES (?, ?, ?)",
            (MIGRATION_VERSION, MIGRATION_NAME,
             time_utils.format_datetime()))

        # 用现有关系回填已有生成图片的归属（只填 NULL，不覆盖任何值）
        conn.execute(
            "UPDATE generated_image SET user_id = ("
            "  SELECT MIN(u.user_id) FROM ai_usage_log u "
            "  WHERE u.generated_image_id = generated_image.id "
            "    AND u.feature_type = 'image') "
            "WHERE user_id IS NULL")
    return added


def rollback(db_path=None):
    """回滚迁移：删除新增索引与字段，并移除版本记录。

    只删除本迁移新增的字段，不触碰任何原有字段与记录。
    """
    if sqlite3.sqlite_version_info < (3, 35, 0):
        raise MigrationError(
            "当前 SQLite 版本 %s 不支持 DROP COLUMN，无法回滚；"
            "请使用 3.35 及以上版本，或先备份后重建表。" % sqlite3.sqlite_version)

    with database.transaction(db_path, immediate=True) as conn:
        _ensure_table(conn, "generated_image")
        _ensure_table(conn, "ai_usage_log")
        for name in INDEX_NAMES:
            conn.execute("DROP INDEX IF EXISTS %s" % name)

        existing = _columns(conn, "generated_image")
        for name, _ddl in ROLLBACK_GENERATED:
            if name in existing:
                conn.execute('ALTER TABLE generated_image DROP COLUMN "%s"' % name)

        usage = _columns(conn, "ai_usage_log")
        for name, _ddl in ROLLBACK_USAGE:
            if name in usage:
                conn.execute('ALTER TABLE ai_usage_log DROP COLUMN "%s"' % name)

        conn.execute(
            "DELETE FROM schema_migration WHERE version = ?", (MIGRATION_VERSION,))
    return True


def main(argv=None):
    parser = argparse.ArgumentParser(description="S11 图片归属迁移（默认只读）")
    parser.add_argument("--db", default=None, help="数据库路径，默认 data/app.db")
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--status", action="store_true", help="查看迁移状态（默认行为）")
    group.add_argument("--apply", action="store_true", help="执行迁移")
    group.add_argument("--rollback", action="store_true", help="回滚迁移")
    args = parser.parse_args(argv)

    try:
        if args.apply:
            added = apply(args.db)
            print("迁移完成，新增字段：%s" % (", ".join(added) if added else "无（已是最新）"))
            return 0
        if args.rollback:
            rollback(args.db)
            print("回滚完成：已删除 S11 新增字段与索引")
            return 0
        info = status(args.db)
        print("SQLite 版本：%s" % info["sqlite_version"])
        print("已应用 S11 迁移：%s" % ("是" if info["applied"] else "否"))
        print("缺失字段：%s" % (", ".join(info["missing_columns"]) or "无"))
        print("缺失用量字段：%s" % (", ".join(info["missing_usage_columns"]) or "无"))
        print("缺失索引：%s" % (", ".join(info["missing_indexes"]) or "无"))
        return 0
    except MigrationError as exc:
        print("迁移失败：%s" % exc)
        return 1


if __name__ == "__main__":
    sys.exit(main())
