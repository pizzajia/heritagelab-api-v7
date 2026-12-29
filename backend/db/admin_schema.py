"""S12.4 v13 管理员角色与审计表结构检查（只读）。

本模块只读取 SQLite 元数据与必要的聚合检查结果，不创建、不修改数据库：
- 按 S12.4 第二次设计修订稿第七章 P0—P11 优先级判定；
- 区分“运行时就绪”（只看严格 v13 核心结构 + 版本表结构）与“迁移工具状态”；
- 每个输入组合只返回一个明确状态，不自动修复、不删除/改写版本记录。
"""
import hashlib
import os
import sqlite3
from pathlib import Path

from backend import config
from backend.db import upload_schema

MIGRATION_TABLE = "schema_migration"
V13_VERSION = 13
V13_NAME = "s13_admin_role_audit"
V12_VERSION = 12
V12_NAME = "s12_upload_record"
AUDIT_TABLE = "admin_audit_log"
USER_TABLE = "user"

REQUIRED_V12_TABLES = (
    "user", "user_session", "file_record", "upload_record", "artwork",
    "generated_image", "ai_usage_log", "chat_session", "chat_message", "heritage",
)

# PRAGMA table_info 返回：(cid, name, type, notnull, dflt_value, pk)
EXPECTED_USER_COLUMNS_V12 = (
    ("id", "INTEGER", 0, 1, None),
    ("username", "TEXT", 1, 0, None),
    ("password_hash", "TEXT", 1, 0, None),
    ("password_salt", "TEXT", 1, 0, None),
    ("hash_iterations", "INTEGER", 1, 0, None),
    ("nickname", "TEXT", 0, 0, None),
    ("status", "TEXT", 1, 0, "'active'"),
    ("created_at", "TEXT", 1, 0, None),
)
EXPECTED_USER_COLUMNS_V13 = EXPECTED_USER_COLUMNS_V12 + (
    ("role", "TEXT", 1, 0, "'user'"),
)

EXPECTED_AUDIT_COLUMNS = (
    ("id", "INTEGER", 0, 1, None),
    ("admin_user_id", "INTEGER", 1, 0, None),
    ("action_type", "TEXT", 1, 0, None),
    ("target_type", "TEXT", 1, 0, None),
    ("target_id", "TEXT", 0, 0, None),
    ("reason", "TEXT", 0, 0, None),
    ("result", "TEXT", 1, 0, None),
    ("request_id", "TEXT", 0, 0, None),
    ("detail_json", "TEXT", 0, 0, None),
    ("created_at", "TEXT", 1, 0, None),
)
EXPECTED_AUDIT_FK = {"admin_user_id": ("user", "id")}
EXPECTED_AUDIT_INDEXES = {
    "idx_admin_audit_created": ("created_at",),
    "idx_admin_audit_admin_created": ("admin_user_id", "created_at"),
    "idx_admin_audit_target": ("target_type", "target_id", "created_at"),
}
EXPECTED_VERSION_COLUMNS = (
    ("version", "INTEGER", 0, 1, None),
    ("name", "TEXT", 1, 0, None),
    ("applied_at", "TEXT", 1, 0, None),
)

# 除 user / upload_record 外，其余 v12 必需业务表的必要结构。
# 列定义与 backend/db/init_db.py 的 TABLE_STATEMENTS 保持一致；
# 使用 PRAGMA 元数据判定，不依赖建表 SQL 的空格或换行格式。
EXPECTED_BUSINESS_COLUMNS = {
    "user_session": (
        ("id", "INTEGER", 0, 1, None),
        ("user_id", "INTEGER", 1, 0, None),
        ("token_hash", "TEXT", 1, 0, None),
        ("created_at", "TEXT", 1, 0, None),
        ("expires_at", "TEXT", 1, 0, None),
        ("last_seen_at", "TEXT", 0, 0, None),
    ),
    "file_record": (
        ("id", "INTEGER", 0, 1, None),
        ("filename", "TEXT", 1, 0, None),
        ("stored_name", "TEXT", 1, 0, None),
        ("path", "TEXT", 1, 0, None),
        ("size", "INTEGER", 1, 0, None),
        ("mime_type", "TEXT", 1, 0, None),
        ("sha256", "TEXT", 1, 0, None),
        ("source", "TEXT", 1, 0, None),
        ("created_at", "TEXT", 1, 0, None),
    ),
    "artwork": (
        ("id", "INTEGER", 0, 1, None),
        ("title", "TEXT", 1, 0, None),
        ("description", "TEXT", 0, 0, None),
        ("author", "TEXT", 0, 0, None),
        ("cover_file_id", "INTEGER", 0, 0, None),
        ("source", "TEXT", 1, 0, None),
        ("generated_image_id", "INTEGER", 0, 0, None),
        ("owner_user_id", "INTEGER", 1, 0, None),
        ("status", "TEXT", 1, 0, "'published'"),
        ("created_at", "TEXT", 1, 0, None),
    ),
    "generated_image": (
        ("id", "INTEGER", 0, 1, None),
        ("file_id", "INTEGER", 1, 0, None),
        ("prompt", "TEXT", 1, 0, None),
        ("optimized_prompt", "TEXT", 0, 0, None),
        ("model", "TEXT", 0, 0, None),
        ("size", "TEXT", 0, 0, None),
        ("created_at", "TEXT", 1, 0, None),
    ),
    "ai_usage_log": (
        ("id", "INTEGER", 0, 1, None),
        ("user_id", "INTEGER", 1, 0, None),
        ("feature_type", "TEXT", 1, 0, None),
        ("quota_date", "TEXT", 1, 0, None),
        ("status", "TEXT", 1, 0, None),
        ("provider", "TEXT", 0, 0, None),
        ("model", "TEXT", 0, 0, None),
        ("request_id", "TEXT", 0, 0, None),
        ("provider_task_id", "TEXT", 0, 0, None),
        ("session_id", "TEXT", 0, 0, None),
        ("generated_image_id", "INTEGER", 0, 0, None),
        ("error_code", "TEXT", 0, 0, None),
        ("tokens_in", "INTEGER", 0, 0, None),
        ("tokens_out", "INTEGER", 0, 0, None),
        ("images", "INTEGER", 0, 0, None),
        ("estimated_cost", "REAL", 0, 0, None),
        ("created_at", "TEXT", 1, 0, None),
        ("finished_at", "TEXT", 0, 0, None),
    ),
    "chat_session": (
        ("id", "INTEGER", 0, 1, None),
        ("session_id", "TEXT", 1, 0, None),
        ("user_id", "INTEGER", 0, 0, None),
        ("title", "TEXT", 0, 0, None),
        ("created_at", "TEXT", 1, 0, None),
        ("updated_at", "TEXT", 1, 0, None),
    ),
    "chat_message": (
        ("id", "INTEGER", 0, 1, None),
        ("session_id", "TEXT", 1, 0, None),
        ("role", "TEXT", 1, 0, None),
        ("content", "TEXT", 1, 0, None),
        ("source_flag", "TEXT", 0, 0, None),
        ("created_at", "TEXT", 1, 0, None),
    ),
    "heritage": (
        ("id", "INTEGER", 0, 1, None),
        ("name", "TEXT", 1, 0, None),
        ("category", "TEXT", 1, 0, None),
        ("level", "TEXT", 0, 0, None),
        ("region", "TEXT", 0, 0, None),
        ("description", "TEXT", 0, 0, None),
        ("history", "TEXT", 0, 0, None),
        ("craft_process", "TEXT", 0, 0, None),
        ("pattern", "TEXT", 0, 0, None),
        ("color", "TEXT", 0, 0, None),
        ("cover_file_id", "INTEGER", 0, 0, None),
        ("source", "TEXT", 0, 0, None),
        ("created_at", "TEXT", 1, 0, None),
    ),
}

# 必要外键：{表名: {本表字段: (目标表, 目标字段)}}
EXPECTED_BUSINESS_FOREIGN_KEYS = {
    "user_session": {"user_id": ("user", "id")},
    "file_record": {},
    "artwork": {
        "cover_file_id": ("file_record", "id"),
        "generated_image_id": ("generated_image", "id"),
        "owner_user_id": ("user", "id"),
    },
    "generated_image": {"file_id": ("file_record", "id")},
    "ai_usage_log": {"user_id": ("user", "id")},
    "chat_session": {"user_id": ("user", "id")},
    "chat_message": {"session_id": ("chat_session", "session_id")},
    "heritage": {"cover_file_id": ("file_record", "id")},
}

# S12.6 v15 在 artwork 末尾追加 4 个审核字段；v13 运行时检查需要同时接受
# v12/v14 的 10 列结构与 v15 的 14 列结构，否则后台登录会在 v15 库上误判结构损坏。
EXPECTED_ARTWORK_COLUMNS_V15 = EXPECTED_BUSINESS_COLUMNS["artwork"] + (
    ("review_reason", "TEXT", 0, 0, None),
    ("reviewed_by", "INTEGER", 0, 0, None),
    ("reviewed_at", "TEXT", 0, 0, None),
    ("status_changed_at", "TEXT", 0, 0, None),
)
EXPECTED_ARTWORK_FOREIGN_KEYS_V15 = dict(
    EXPECTED_BUSINESS_FOREIGN_KEYS["artwork"],
    reviewed_by=("user", "id"),
)

# 必须存在的唯一约束（字段顺序需一致，不接受部分唯一索引/表达式/降序）。
EXPECTED_UNIQUE_CONSTRAINTS = {
    "user": (("username",),),
    "user_session": (("token_hash",),),
    "upload_record": (("file_id",),),
    "chat_session": (("session_id",),),
}

# 必须存在的普通完整索引（显式 CREATE INDEX，非 UNIQUE、非部分索引）。
EXPECTED_BUSINESS_INDEXES = {
    "heritage": {
        "idx_heritage_category": {"columns": ("category",)},
    },
    "chat_message": {
        "idx_chat_message_session": {"columns": ("session_id",)},
    },
    "ai_usage_log": {
        "idx_usage_quota": {
            "columns": ("user_id", "feature_type", "quota_date", "status"),
        },
        "idx_usage_pending": {
            "columns": ("request_id",),
            "unique": True,
            "partial": True,
            "predicate": "request_id is not null",
        },
    },
    "upload_record": {
        "idx_upload_record_owner_status": {"columns": ("owner_user_id", "status")},
        "idx_upload_record_status_expires": {"columns": ("status", "expires_at")},
    },
}

STATUS_ERROR = "error"
STATUS_UNSUPPORTED = "unsupported"
STATUS_UNSUPPORTED_LEGACY = "unsupported_legacy"
STATUS_VERSION_TABLE_CORRUPT = "version_table_corrupt"
STATUS_STRUCTURE_INCOMPLETE = "structure_incomplete"
STATUS_CONSTRAINT_MISMATCH = "constraint_mismatch"
STATUS_INDEX_CONFLICT = "index_conflict"
STATUS_UNSUPPORTED_FUTURE_VERSION = "unsupported_future_version"
STATUS_RECORD_MISMATCH = "record_mismatch"
STATUS_NOT_MIGRATED_UNRECORDED = "not_migrated_unrecorded"
STATUS_NOT_MIGRATED_RECORDED = "not_migrated_recorded"
STATUS_MISSING_INDEXES = "missing_indexes"
STATUS_READY_UNRECORDED = "ready_unrecorded"
STATUS_READY_RECORDED = "ready_recorded"

STATUS_LABELS = {
    STATUS_ERROR: "数据库读取/完整性检查失败",
    STATUS_UNSUPPORTED: "当前 SQLite 或结构不支持",
    STATUS_UNSUPPORTED_LEGACY: "更旧或缺少 v12 必需业务表",
    STATUS_VERSION_TABLE_CORRUPT: "schema_migration 表结构损坏",
    STATUS_STRUCTURE_INCOMPLETE: "v13 结构不完整",
    STATUS_CONSTRAINT_MISMATCH: "字段约束、外键或角色数据不符合设计",
    STATUS_INDEX_CONFLICT: "审计索引名称冲突或定义错误",
    STATUS_UNSUPPORTED_FUTURE_VERSION: "存在未知更高版本记录",
    STATUS_RECORD_MISMATCH: "版本记录与当前结构不匹配",
    STATUS_NOT_MIGRATED_UNRECORDED: "未迁移 v12（无版本记录/空表）",
    STATUS_NOT_MIGRATED_RECORDED: "未迁移 v12（有合法 v12 记录）",
    STATUS_MISSING_INDEXES: "v13 核心结构完整但缺少审计索引",
    STATUS_READY_UNRECORDED: "v13 已就绪（无版本记录）",
    STATUS_READY_RECORDED: "v13 已就绪（有合法 v13 记录）",
}

# 允许写入的状态（apply 分派）
APPLY_V12_STATUSES = (STATUS_NOT_MIGRATED_UNRECORDED, STATUS_NOT_MIGRATED_RECORDED)
APPLY_INDEX_REPAIR_STATUSES = (STATUS_MISSING_INDEXES,)
APPLY_NOOP_STATUSES = (STATUS_READY_UNRECORDED, STATUS_READY_RECORDED)


def _quote_ident(name):
    return '"' + str(name).replace('"', '""') + '"'


def _normalize_default(value):
    """规范化默认值 SQL：关键字/标识符大小写归一，字符串字面量保留原样。"""
    return upload_schema.normalize_default(value)


def _normalize_sql(sql):
    """规范化 SQL：关键字/标识符大小写归一，字符串字面量保留原样。"""
    return upload_schema.normalize_sql(sql)


def _table_names(conn):
    return {row[0] for row in conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'")}


def _table_sql(conn, table):
    row = conn.execute(
        "SELECT sql FROM sqlite_master WHERE type='table' AND name=?", (table,)).fetchone()
    return _normalize_sql(row[0]) if row and row[0] else ""


def _column_rows(conn, table):
    return [
        (row[1], str(row[2] or "").upper(), int(row[3] or 0), int(row[5] or 0), row[4])
        for row in conn.execute("PRAGMA table_info(%s)" % _quote_ident(table)).fetchall()
    ]


def _column_issues(actual, expected, prefix):
    issues = []
    actual_names = [item[0] for item in actual]
    expected_names = [item[0] for item in expected]
    if actual_names != expected_names:
        missing = [n for n in expected_names if n not in actual_names]
        extra = [n for n in actual_names if n not in expected_names]
        if missing:
            issues.append("%s缺少字段：%s" % (prefix, "、".join(missing)))
        if extra:
            issues.append("%s存在非预期字段：%s" % (prefix, "、".join(extra)))
        if not missing and not extra:
            issues.append("%s字段顺序与设计不一致" % prefix)
    actual_map = {item[0]: item for item in actual}
    for name, ctype, notnull, pk, default in expected:
        row = actual_map.get(name)
        if row is None:
            continue
        if row[1] != ctype:
            issues.append("%s字段 %s 类型应为 %s" % (prefix, name, ctype))
        if row[2] != notnull:
            issues.append("%s字段 %s 的 NOT NULL 约束不正确" % (prefix, name))
        if row[3] != pk:
            issues.append("%s字段 %s 的主键定义不正确" % (prefix, name))
        if _normalize_default(row[4]) != _normalize_default(default):
            issues.append("%s字段 %s 的默认值不符合设计" % (prefix, name))
    return issues


def _has_check(sql, column, values):
    """按 token 匹配 CHECK (column IN ('v1', 'v2'))，字符串值大小写严格匹配。"""
    if not sql:
        return False
    tokens = upload_schema.sql_tokens(sql)
    column_tokens = upload_schema.sql_tokens(column)
    if len(column_tokens) != 1:
        return False
    needle = ["check", "(", column_tokens[0], "in", "("]
    for index, value in enumerate(values):
        if index:
            needle.append(",")
        escaped = str(value).replace("'", "''")
        needle.append("'%s'" % escaped)
    needle.extend([")", ")"])
    if len(needle) > len(tokens):
        return False
    for start in range(len(tokens) - len(needle) + 1):
        if tokens[start:start + len(needle)] == needle:
            return True
    return False


def _index_owners(conn):
    try:
        return {row[0]: row[1] for row in conn.execute(
            "SELECT name, tbl_name FROM sqlite_master WHERE type='index'").fetchall()}
    except sqlite3.Error:
        return None


def _index_columns(conn, index_name):
    try:
        return tuple(row[2] for row in conn.execute(
            "PRAGMA index_info(%s)" % _quote_ident(index_name)).fetchall())
    except sqlite3.Error:
        return None


def _index_list_entries(conn, table):
    """读取表的索引列表：name -> unique/partial/origin 等属性。"""
    entries = {}
    rows = conn.execute("PRAGMA index_list(%s)" % _quote_ident(table)).fetchall()
    for row in rows:
        entries[row[1]] = {
            "name": row[1],
            "unique": int(row[2] or 0),
            "origin": str(row[3] or ""),
            "partial": int(row[4] or 0) if len(row) > 4 else 0,
        }
    return entries


def _index_xinfo_details(conn, index_name):
    """读取索引键列详细信息（列名、表达式、排序方向、排序规则）。"""
    entries = []
    rows = conn.execute(
        "PRAGMA index_xinfo(%s)" % _quote_ident(index_name)).fetchall()
    for row in rows:
        seqno, cid, name, desc, coll, key = row[:6]
        if int(key or 0) != 1:
            continue
        entries.append({
            "cid": int(cid) if cid is not None else -1,
            "name": name,
            "desc": int(desc or 0),
            "coll": str(coll or "").upper(),
        })
    return entries


def _index_sql(conn, index_name):
    row = conn.execute(
        "SELECT sql FROM sqlite_master WHERE type='index' AND name=?",
        (index_name,)).fetchone()
    return row[0] if row and row[0] else ""


def _check_named_index(conn, name, table, expected_cols, expected_unique=False,
                       expected_partial=False, allowed_origins=("c",),
                       predicate=None, owners=None):
    """严格检查一个具名索引的全部关键属性，返回 (detail, issues)。

    detail 中的属性均来自 SQLite 只读元数据（PRAGMA index_list / index_xinfo）。
    """
    detail = {
        "name": name,
        "owner": None,
        "table": table,
        "expected_columns": tuple(expected_cols),
        "expected_unique": bool(expected_unique),
        "expected_partial": bool(expected_partial),
        "unique": None,
        "partial": None,
        "origin": None,
        "columns": [],
        "expression": False,
        "descending": False,
        "collations": [],
        "sql_present": False,
        "ok": False,
        "issues": [],
    }
    issues = []
    if owners is None:
        owners = _index_owners(conn)
    if owners is None:
        detail["issues"] = ["无法读取索引信息"]
        return detail, list(detail["issues"])
    owner = owners.get(name)
    detail["owner"] = owner
    if owner is None:
        issues.append("缺少索引 %s" % name)
    elif owner != table:
        issues.append("索引 %s 被表 %s 占用（索引名称冲突）" % (name, owner))
    else:
        try:
            entries = _index_list_entries(conn, table)
            xinfo = _index_xinfo_details(conn, name)
            sql = _index_sql(conn, name)
        except sqlite3.Error:
            issues.append("无法读取索引 %s 的属性" % name)
            entries = None
            xinfo = []
            sql = ""
        if entries is not None:
            entry = entries.get(name)
            if entry is None:
                issues.append("索引 %s 不在表 %s 的索引列表中" % (name, table))
            else:
                detail["unique"] = entry["unique"]
                detail["partial"] = entry["partial"]
                detail["origin"] = entry["origin"]
                detail["sql_present"] = bool(str(sql or "").strip())
                if expected_unique and entry["unique"] != 1:
                    issues.append("索引 %s 应为 UNIQUE 索引" % name)
                if not expected_unique and entry["unique"] != 0:
                    issues.append("索引 %s 不应为 UNIQUE 索引" % name)
                if expected_partial and entry["partial"] != 1:
                    issues.append("索引 %s 应为部分索引" % name)
                if not expected_partial and entry["partial"] != 0:
                    issues.append("索引 %s 不应为部分索引" % name)
                if entry["origin"] not in allowed_origins:
                    issues.append(
                        "索引 %s 来源为 %s，不符合预期（%s）" % (
                            name, entry["origin"] or "未知",
                            "/".join(allowed_origins)))
                if entry["origin"] == "c" and not detail["sql_present"]:
                    issues.append("索引 %s 缺少显式索引定义 SQL" % name)
            detail["columns"] = [item["name"] for item in xinfo]
            detail["expression"] = any(
                item["cid"] < 0 or item["name"] is None for item in xinfo)
            detail["descending"] = any(item["desc"] != 0 for item in xinfo)
            detail["collations"] = [item["coll"] for item in xinfo]
            if detail["expression"]:
                issues.append("索引 %s 包含表达式列或非普通列" % name)
            if detail["descending"]:
                issues.append("索引 %s 包含降序排序" % name)
            if any(coll != "BINARY" for coll in detail["collations"]):
                issues.append("索引 %s 排序规则不是默认 BINARY" % name)
            if tuple(detail["columns"]) != tuple(expected_cols):
                issues.append(
                    "索引 %s 列/顺序应为 (%s)" % (
                        name, ", ".join(expected_cols)))
            if expected_partial and predicate:
                sql_tokens = upload_schema.sql_tokens(sql)
                actual_predicate = None
                for index, token in enumerate(sql_tokens):
                    if token == "where":
                        actual_predicate = sql_tokens[index + 1:]
                        break
                expected_predicate = upload_schema.sql_tokens(predicate)
                if actual_predicate != expected_predicate:
                    issues.append(
                        "索引 %s 的部分索引 WHERE 条件与设计不一致" % name)
    detail["ok"] = not issues
    detail["issues"] = issues
    return detail, issues


def _unique_constraint_ok(conn, table, expected_cols):
    """检查是否存在覆盖指定字段的普通（非部分）唯一约束或唯一索引。"""
    try:
        entries = _index_list_entries(conn, table)
    except sqlite3.Error:
        return False
    for name, entry in entries.items():
        if entry["unique"] != 1 or entry["partial"] != 0:
            continue
        if entry["origin"] not in ("u", "c"):
            continue
        try:
            xinfo = _index_xinfo_details(conn, name)
        except sqlite3.Error:
            continue
        if not xinfo:
            continue
        if any(item["cid"] < 0 or item["name"] is None for item in xinfo):
            continue
        if any(item["desc"] != 0 for item in xinfo):
            continue
        if any(item["coll"] != "BINARY" for item in xinfo):
            continue
        if tuple(item["name"] for item in xinfo) == tuple(expected_cols):
            return True
    return False


def _foreign_key_issues_for_table(conn, table, expected):
    """按 PRAGMA foreign_key_list 检查指定表的外键定义是否与预期一致。"""
    issues = []
    try:
        rows = conn.execute(
            "PRAGMA foreign_key_list(%s)" % _quote_ident(table)).fetchall()
    except sqlite3.Error:
        return ["无法读取表 %s 的外键信息" % table]
    actual = {}
    for row in rows:
        # id, seq, table, from, to, on_update, on_delete, match
        actual[row[3]] = {
            "table": row[2], "to": row[4],
            "on_update": str(row[5] or "").upper(),
            "on_delete": str(row[6] or "").upper(),
        }
    for column, (to_table, to_col) in expected.items():
        row = actual.get(column)
        if row is None:
            issues.append("%s 缺少外键 %s -> %s(%s)" % (
                table, column, to_table, to_col))
            continue
        if (row["table"], row["to"]) != (to_table, to_col):
            issues.append("%s 外键 %s 指向 %s(%s)，应为 %s(%s)" % (
                table, column, row["table"], row["to"], to_table, to_col))
        if row["on_update"] != "NO ACTION" or row["on_delete"] != "NO ACTION":
            issues.append("%s 外键 %s 的更新/删除动作不符合设计" % (table, column))
    for column in actual:
        if column not in expected:
            issues.append("%s 存在非预期外键字段 %s" % (table, column))
    return issues


def _inspect_base_business_tables(conn, tables):
    """检查 v12 旧库基础业务表结构、约束、外键和必要索引（只读）。

    upload_record 复用 upload_schema 的完整结构检查能力；
    user 由调用方按 v12/v13 列结构单独检查并补充唯一约束检查。
    """
    result = {
        "structure_issues": [],
        "constraint_issues": [],
        "index_conflicts": [],
        "upload_status": None,
    }
    owners = _index_owners(conn)
    if owners is None:
        result["structure_issues"].append("无法读取数据库索引信息")
        return result

    # 1. upload_record：复用 upload_schema 的字段/约束/索引检查
    if "upload_record" in tables:
        try:
            upload_info = upload_schema.inspect_connection(conn)
        except sqlite3.Error:
            upload_info = None
            result["structure_issues"].append("无法检查 upload_record 结构")
        if upload_info is not None:
            result["upload_status"] = upload_info.get("status")
            for issue in upload_info.get("column_issues") or []:
                result["structure_issues"].append("upload_record " + issue)
            if not upload_info.get("primary_key_ok"):
                result["structure_issues"].append("upload_record 主键应为 id")
            if not upload_info.get("unique_ok") or not _unique_constraint_ok(
                    conn, "upload_record", ("file_id",)):
                result["constraint_issues"].append(
                    "upload_record 缺少 file_id 普通唯一约束")
            if not upload_info.get("foreign_keys_ok"):
                result["constraint_issues"].append(
                    "upload_record 外键定义不符合设计")
            if not upload_info.get("foreign_key_check_ok"):
                result["constraint_issues"].append(
                    "upload_record 存在违反外键约束的记录")
            conflict_names = set(upload_info.get("conflicting_indexes") or [])
            for name in conflict_names:
                result["index_conflicts"].append(name)
            for name in upload_info.get("missing_indexes") or []:
                if name not in conflict_names:
                    result["structure_issues"].append(
                        "upload_record 缺少必要索引 %s" % name)
            for name in upload_info.get("wrong_indexes") or []:
                if name not in conflict_names:
                    result["structure_issues"].append(
                        "upload_record 索引 %s 定义不符合设计" % name)
            # 进一步检查 upload_record 具名索引的 UNIQUE/partial/排序等属性
            for name, spec in EXPECTED_BUSINESS_INDEXES["upload_record"].items():
                if owners.get(name) == "upload_record":
                    _detail, issues = _check_named_index(
                        conn, name, "upload_record", spec["columns"],
                        owners=owners)
                    for issue in issues:
                        if issue not in result["structure_issues"]:
                            result["structure_issues"].append(issue)

    # 2. 其余必需业务表：字段/类型/非空/主键/默认值/外键/唯一约束/必要索引
    for table, expected_cols in EXPECTED_BUSINESS_COLUMNS.items():
        if table not in tables:
            continue
        try:
            actual = _column_rows(conn, table)
        except sqlite3.Error:
            result["structure_issues"].append("无法读取表 %s 的结构" % table)
            continue
        expected_fk = EXPECTED_BUSINESS_FOREIGN_KEYS.get(table, {})
        if table == "artwork":
            actual_names = [item[0] for item in actual]
            if actual_names == [item[0] for item in EXPECTED_ARTWORK_COLUMNS_V15]:
                expected_cols = EXPECTED_ARTWORK_COLUMNS_V15
                expected_fk = EXPECTED_ARTWORK_FOREIGN_KEYS_V15
        result["structure_issues"].extend(
            _column_issues(actual, expected_cols, "%s " % table))
        result["constraint_issues"].extend(
            _foreign_key_issues_for_table(conn, table, expected_fk))
        for expected_unique in EXPECTED_UNIQUE_CONSTRAINTS.get(table, ()):
            if not _unique_constraint_ok(conn, table, expected_unique):
                result["constraint_issues"].append(
                    "%s 缺少 (%s) 普通唯一约束" % (
                        table, ", ".join(expected_unique)))
        for name, spec in EXPECTED_BUSINESS_INDEXES.get(table, {}).items():
            detail, issues = _check_named_index(
                conn, name, table, spec["columns"],
                expected_unique=bool(spec.get("unique", False)),
                expected_partial=bool(spec.get("partial", False)),
                predicate=spec.get("predicate"), owners=owners)
            if detail["owner"] is not None and detail["owner"] != table:
                result["structure_issues"].append(
                    "索引 %s 被表 %s 占用（索引名称冲突）" % (name, detail["owner"]))
            elif detail["owner"] == table and not detail["ok"]:
                result["structure_issues"].extend(issues)
            elif detail["owner"] is None:
                result["structure_issues"].append("缺少索引 %s" % name)
    return result


def _inspect_audit_indexes(conn):
    owners = _index_owners(conn)
    result = {
        "missing": [],
        "wrong": [],
        "conflicts": [],
        "issues": [],
        "details": {},
    }
    if owners is None:
        result["issues"].append("无法读取索引信息")
        result["conflicts"] = list(EXPECTED_AUDIT_INDEXES.keys())
        return result
    for name, expected_cols in EXPECTED_AUDIT_INDEXES.items():
        owner = owners.get(name)
        if owner is None:
            result["missing"].append(name)
            result["issues"].append("缺少索引 %s" % name)
            result["details"][name] = {
                "name": name, "owner": None, "ok": False,
                "issues": ["缺少索引 %s" % name],
            }
            continue
        if owner != AUDIT_TABLE:
            result["wrong"].append(name)
            result["conflicts"].append(name)
            issue = "索引 %s 被表 %s 占用（索引名称冲突）" % (name, owner)
            result["issues"].append(issue)
            result["details"][name] = {
                "name": name, "owner": owner, "ok": False, "issues": [issue],
            }
            continue
        detail, issues = _check_named_index(
            conn, name, AUDIT_TABLE, expected_cols,
            expected_unique=False, expected_partial=False,
            allowed_origins=("c",), owners=owners)
        result["details"][name] = detail
        if not detail["ok"]:
            result["wrong"].append(name)
            result["conflicts"].append(name)
            result["issues"].extend(issues)
    return result


def _inspect_audit_table(conn):
    info = {
        "exists": AUDIT_TABLE in _table_names(conn),
        "columns_ok": False,
        "pk_autoincrement_ok": False,
        "result_check_ok": False,
        "foreign_keys_ok": False,
        "issues": [],
        "structure_issues": [],
        "constraint_issues": [],
    }
    if not info["exists"]:
        info["issues"].append("缺少 admin_audit_log 表")
        info["structure_issues"].append("缺少 admin_audit_log 表")
        return info
    try:
        rows = _column_rows(conn, AUDIT_TABLE)
    except sqlite3.Error:
        info["issues"].append("无法读取 admin_audit_log 结构")
        info["structure_issues"].append("无法读取 admin_audit_log 结构")
        return info
    col_issues = _column_issues(rows, EXPECTED_AUDIT_COLUMNS, "admin_audit_log ")
    info["structure_issues"].extend(col_issues)
    info["columns_ok"] = not col_issues
    sql = _table_sql(conn, AUDIT_TABLE)
    pk_ok = (
        len(rows) == len(EXPECTED_AUDIT_COLUMNS)
        and rows[0][0] == "id"
        and rows[0][1] == "INTEGER"
        and rows[0][3] == 1
        and "autoincrement" in upload_schema.sql_tokens(sql)
    )
    info["pk_autoincrement_ok"] = pk_ok
    if not pk_ok:
        info["structure_issues"].append("admin_audit_log 主键应为 INTEGER PRIMARY KEY AUTOINCREMENT")
    check_ok = _has_check(sql, "result", ("success", "failed"))
    info["result_check_ok"] = check_ok
    if not check_ok:
        info["constraint_issues"].append("admin_audit_log.result 缺少 CHECK (success/failed) 约束")
    try:
        fk_rows = conn.execute("PRAGMA foreign_key_list(%s)" % AUDIT_TABLE).fetchall()
        actual = {row[3]: (row[2], row[4]) for row in fk_rows}
        fk_ok = actual == EXPECTED_AUDIT_FK
        if not fk_ok:
            info["constraint_issues"].append(
                "admin_audit_log 外键应为 admin_user_id -> user(id)，且无非预期外键")
    except sqlite3.Error:
        fk_ok = False
        info["constraint_issues"].append("无法读取 admin_audit_log 外键定义")
    info["foreign_keys_ok"] = fk_ok
    info["issues"] = info["structure_issues"] + info["constraint_issues"]
    return info


def _inspect_version_table(conn, tables):
    info = {
        "exists": MIGRATION_TABLE in tables,
        "structure_ok": False,
        "rows": [],
        "record_state": "absent",
        "has_future": False,
        "issues": [],
    }
    if not info["exists"]:
        info["structure_ok"] = True
        return info
    try:
        rows = _column_rows(conn, MIGRATION_TABLE)
    except sqlite3.Error:
        info["issues"].append("无法读取 schema_migration 表结构")
        return info
    col_issues = _column_issues(rows, EXPECTED_VERSION_COLUMNS, "schema_migration ")
    if col_issues:
        info["issues"].extend(col_issues)
        return info
    info["structure_ok"] = True
    try:
        data = conn.execute(
            "SELECT version, name, applied_at FROM schema_migration ORDER BY version").fetchall()
    except sqlite3.Error:
        info["structure_ok"] = False
        info["issues"].append("无法读取 schema_migration 记录")
        return info
    parsed = []
    invalid = False
    has_future = False
    for row in data:
        version, name, applied_at = row[0], row[1], row[2]
        if not isinstance(version, int) or isinstance(version, bool):
            invalid = True
            parsed.append((version, name, applied_at))
            continue
        if version > V13_VERSION:
            has_future = True
        parsed.append((version, name, applied_at))
    info["rows"] = [
        {"version": r[0], "name": r[1], "applied_at": r[2]} for r in parsed
    ]
    info["has_future"] = has_future
    if len(parsed) == 0:
        info["record_state"] = "empty"
        return info
    if has_future:
        info["record_state"] = "future"
        info["issues"].append("schema_migration 存在高于 v13 的未知版本记录")
        return info
    if invalid:
        info["record_state"] = "mismatch"
        info["issues"].append("schema_migration 版本号不是合法整数")
        return info
    v13_rows = [r for r in parsed if r[0] == V13_VERSION]
    v12_rows = [r for r in parsed if r[0] == V12_VERSION]
    other_rows = [r for r in parsed if r[0] not in (V12_VERSION, V13_VERSION)]
    v13_valid = len(v13_rows) == 1 and v13_rows[0][1] == V13_NAME
    v12_valid = len(v12_rows) == 1 and v12_rows[0][1] == V12_NAME
    if other_rows:
        info["issues"].append("schema_migration 存在未知版本记录")
        info["record_state"] = "mismatch"
    elif len(v13_rows) > 1 or len(v12_rows) > 1:
        info["issues"].append("schema_migration 存在重复版本记录")
        info["record_state"] = "mismatch"
    elif v13_rows and not v13_valid:
        info["issues"].append("version=13 记录名称不正确")
        info["record_state"] = "mismatch"
    elif v12_rows and not v12_valid:
        info["issues"].append("version=12 记录名称不正确")
        info["record_state"] = "mismatch"
    elif len(v13_rows) == 1 and v13_valid and (len(v12_rows) == 0 or v12_valid):
        info["record_state"] = "recorded"
    elif len(v13_rows) == 0 and len(v12_rows) == 1 and v12_valid:
        info["record_state"] = "v12_only"
    else:
        info["record_state"] = "mismatch"
        info["issues"].append("schema_migration 记录与当前结构不匹配")
    return info


def _role_data_issues(conn, user_columns):
    names = [item[0] for item in user_columns]
    if "role" not in names:
        return []
    try:
        invalid = conn.execute(
            'SELECT COUNT(*) FROM "user" WHERE role IS NULL OR role NOT IN (\'user\', \'admin\')'
        ).fetchone()[0]
    except sqlite3.Error:
        return ["无法检查 user.role 数据"]
    return ["存在非法 user.role 数据"] if invalid else []


def _integrity_issues(conn):
    issues = []
    integrity_ok = False
    fk_ok = False
    try:
        check = conn.execute("PRAGMA integrity_check").fetchone()[0]
        integrity_ok = check == "ok"
        if not integrity_ok:
            issues.append("数据库完整性检查未通过")
    except sqlite3.Error:
        issues.append("无法完成数据库完整性检查")
    try:
        violations = conn.execute("PRAGMA foreign_key_check").fetchall()
        fk_ok = len(violations) == 0
        if not fk_ok:
            issues.append("数据库存在外键约束异常")
    except sqlite3.Error:
        issues.append("无法完成数据库外键检查")
    return integrity_ok, fk_ok, issues


def inspect_connection(conn):
    """只读检查当前连接（可在未提交事务内调用），返回唯一状态。"""
    result = {
        "db_exists": True,
        "status": STATUS_ERROR,
        "runtime_ready": False,
        "base_structure": "unknown",
        "tables": [],
        "user_columns": [],
        "audit_table_exists": False,
        "audit_columns_ok": False,
        "audit_pk_autoincrement_ok": False,
        "audit_result_check_ok": False,
        "audit_foreign_keys_ok": False,
        "index_missing": [],
        "index_wrong": [],
        "index_conflicts": [],
        "index_details": {},
        "base_structure_issues": [],
        "base_constraint_issues": [],
        "version_table": {
            "exists": False, "structure_ok": True, "record_state": "absent",
            "rows": [], "has_future": False, "issues": [],
        },
        "version_rows": [],
        "record_state": "absent",
        "integrity_ok": False,
        "foreign_key_check_ok": False,
        "issues": [],
        "status_label": "",
    }
    try:
        tables = _table_names(conn)
    except sqlite3.Error:
        result["issues"] = ["无法读取数据库结构"]
        result["status_label"] = STATUS_LABELS[STATUS_ERROR]
        return result
    result["tables"] = sorted(tables)
    result["audit_table_exists"] = AUDIT_TABLE in tables

    # P0：完整性、外键与读取错误
    integrity_ok, fk_ok, integrity_issues = _integrity_issues(conn)
    result["integrity_ok"] = integrity_ok
    result["foreign_key_check_ok"] = fk_ok
    if not integrity_ok or not fk_ok:
        result["status"] = STATUS_ERROR
        result["issues"] = integrity_issues
        result["status_label"] = STATUS_LABELS[result["status"]]
        return result

    # P1：更旧/缺少 v12 必需业务表
    missing_base = [name for name in REQUIRED_V12_TABLES if name not in tables]
    if missing_base:
        result["status"] = STATUS_UNSUPPORTED_LEGACY
        result["issues"] = ["缺少 v12 必需业务表：%s" % "、".join(missing_base)]
        result["status_label"] = STATUS_LABELS[result["status"]]
        return result

    # 版本表与用户表基础检查
    version_info = _inspect_version_table(conn, tables)
    result["version_table"] = version_info
    result["version_rows"] = version_info["rows"]
    result["record_state"] = version_info["record_state"]
    try:
        user_cols = _column_rows(conn, USER_TABLE)
    except sqlite3.Error:
        result["status"] = STATUS_STRUCTURE_INCOMPLETE
        result["issues"] = ["无法读取 user 表结构"]
        result["status_label"] = STATUS_LABELS[result["status"]]
        return result
    result["user_columns"] = [item[0] for item in user_cols]

    # P2：版本表存在但结构损坏（运行时 50312、CLI 停止）
    if not version_info["structure_ok"]:
        result["status"] = STATUS_VERSION_TABLE_CORRUPT
        result["issues"] = list(version_info["issues"]) or ["schema_migration 表结构损坏"]
        result["status_label"] = STATUS_LABELS[result["status"]]
        return result

    # 旧库基础业务表检查（在版本表结构检查之后、v13 结构判断之前执行）
    base_info = _inspect_base_business_tables(conn, tables)
    result["base_structure_issues"] = list(base_info["structure_issues"])
    result["base_constraint_issues"] = list(base_info["constraint_issues"])

    # P3：判断 v12 基础 / 严格 v13 核心 / 部分或异常结构
    user_v12_ok = user_cols == list(EXPECTED_USER_COLUMNS_V12)
    user_v13_shape = user_cols == list(EXPECTED_USER_COLUMNS_V13)
    user_sql = _table_sql(conn, USER_TABLE)
    role_check_ok = _has_check(user_sql, "role", ("user", "admin"))
    structure_issues = list(base_info["structure_issues"])
    constraint_issues = list(base_info["constraint_issues"])
    if user_v12_ok or user_v13_shape:
        if not _unique_constraint_ok(conn, USER_TABLE, ("username",)):
            constraint_issues.append("user 缺少 username 普通唯一约束")
        constraint_issues.extend(
            _foreign_key_issues_for_table(conn, USER_TABLE, {}))
    if user_v13_shape and role_check_ok:
        user_v13_ok = True
        user_v12_ok = False
    else:
        user_v13_ok = False
        if user_v13_shape and not role_check_ok:
            constraint_issues.append("user.role 缺少 CHECK (user/admin) 约束")
        elif not user_v12_ok:
            structure_issues.extend(
                _column_issues(user_cols, EXPECTED_USER_COLUMNS_V13, "user "))

    audit_info = _inspect_audit_table(conn)
    result["audit_columns_ok"] = audit_info["columns_ok"]
    result["audit_pk_autoincrement_ok"] = audit_info["pk_autoincrement_ok"]
    result["audit_result_check_ok"] = audit_info["result_check_ok"]
    result["audit_foreign_keys_ok"] = audit_info["foreign_keys_ok"]

    index_info = _inspect_audit_indexes(conn)
    result["index_missing"] = list(index_info["missing"])
    result["index_wrong"] = list(index_info["wrong"])
    result["index_conflicts"] = list(index_info["conflicts"])
    result["index_details"] = dict(index_info.get("details") or {})

    # 混合/部分结构：v12 用户结构却存在审计表/审计索引，或 v13 用户结构但审计表异常
    if user_v13_ok:
        if not audit_info["exists"]:
            structure_issues.append("缺少 admin_audit_log 表")
        else:
            structure_issues.extend(audit_info["structure_issues"])
            constraint_issues.extend(audit_info["constraint_issues"])
        role_issues = _role_data_issues(conn, user_cols)
        if role_issues:
            constraint_issues.extend(role_issues)
    elif user_v12_ok:
        if audit_info["exists"]:
            structure_issues.append("user 仍为 v12 结构（无 role），但已存在 admin_audit_log 表")
        # v12 结构上若只有审计索引名被占用，留给 P4 index_conflict 处理
    else:
        # 列结构异常已在上面记录；若同时存在部分 v13 对象，补充说明。
        # user 已具备完整 v13 列形状、仅 CHECK 约束不符时归入约束异常，
        # 不重复标记为“部分 v13 对象”。
        if not user_v13_shape:
            if audit_info["exists"]:
                structure_issues.append("存在部分 v13 对象：admin_audit_log 表")
            if any(name in ("role",) for name in result["user_columns"]):
                structure_issues.append("存在部分 v13 对象：user.role 列")

    if structure_issues or constraint_issues:
        result["status"] = (STATUS_CONSTRAINT_MISMATCH
                            if constraint_issues and not structure_issues
                            else STATUS_STRUCTURE_INCOMPLETE)
        result["issues"] = structure_issues + constraint_issues
        result["status_label"] = STATUS_LABELS[result["status"]]
        return result

    # P4：同名索引冲突或归属审计表但属性错误
    if index_info["conflicts"] or base_info["index_conflicts"]:
        issues = list(index_info["issues"])
        for name in base_info["index_conflicts"]:
            if not any(name in issue for issue in issues):
                issues.append("旧库必要索引 %s 名称冲突" % name)
        result["status"] = STATUS_INDEX_CONFLICT
        result["issues"] = issues
        result["status_label"] = STATUS_LABELS[result["status"]]
        return result

    # P5/P6：版本记录内容判定（在结构确定后）
    record_state = version_info["record_state"]
    if record_state == "future":
        result["status"] = STATUS_UNSUPPORTED_FUTURE_VERSION
        result["issues"] = list(version_info["issues"])
        # 核心严格 v13 且索引完整时运行时就绪；版本记录异常不阻断运行时
        result["runtime_ready"] = bool(
            user_v13_ok and not index_info["missing"] and not index_info["wrong"])
        result["base_structure"] = "v13" if user_v13_ok else "v12"
        result["status_label"] = STATUS_LABELS[result["status"]]
        return result
    if record_state == "mismatch" or (user_v13_ok and record_state == "v12_only") or \
            (user_v12_ok and record_state == "recorded"):
        result["status"] = STATUS_RECORD_MISMATCH
        result["issues"] = list(version_info["issues"]) or ["版本记录与当前结构不匹配"]
        result["runtime_ready"] = bool(
            user_v13_ok and not index_info["missing"] and not index_info["wrong"])
        result["base_structure"] = "v13" if user_v13_ok else "v12"
        result["status_label"] = STATUS_LABELS[result["status"]]
        return result

    # P7/P8：纯 v12 结构
    if user_v12_ok:
        result["base_structure"] = "v12"
        if record_state in ("absent", "empty"):
            result["status"] = STATUS_NOT_MIGRATED_UNRECORDED
        elif record_state == "v12_only":
            result["status"] = STATUS_NOT_MIGRATED_RECORDED
        else:
            result["status"] = STATUS_RECORD_MISMATCH
            result["issues"] = ["版本记录与 v12 结构不匹配"]
        result["status_label"] = STATUS_LABELS[result["status"]]
        return result

    # P9/P10/P11：严格 v13 核心
    result["base_structure"] = "v13"
    if index_info["missing"]:
        result["status"] = STATUS_MISSING_INDEXES
        result["issues"] = list(index_info["issues"])
        result["runtime_ready"] = False
        result["status_label"] = STATUS_LABELS[result["status"]]
        return result
    # 核心严格且索引完整
    result["runtime_ready"] = True
    if record_state in ("absent", "empty"):
        result["status"] = STATUS_READY_UNRECORDED
    elif record_state == "recorded":
        result["status"] = STATUS_READY_RECORDED
    else:
        result["status"] = STATUS_RECORD_MISMATCH
        result["issues"] = ["版本记录与 v13 结构不匹配"]
    result["status_label"] = STATUS_LABELS[result["status"]]
    return result


def _readonly_uri(path):
    return Path(path).resolve().as_uri() + "?mode=ro"


def inspect_database(db_path=None):
    """以只读 URI 打开数据库并检查；不会创建或修改数据库文件。"""
    path = Path(db_path) if db_path is not None else Path(config.DB_PATH)
    result = {
        "db_path": str(path),
        "db_exists": path.is_file(),
        "status": STATUS_ERROR,
        "runtime_ready": False,
        "base_structure": "unknown",
        "tables": [],
        "user_columns": [],
        "audit_table_exists": False,
        "audit_columns_ok": False,
        "audit_pk_autoincrement_ok": False,
        "audit_result_check_ok": False,
        "audit_foreign_keys_ok": False,
        "index_missing": [],
        "index_wrong": [],
        "index_conflicts": [],
        "index_details": {},
        "base_structure_issues": [],
        "base_constraint_issues": [],
        "version_table": {
            "exists": False, "structure_ok": True, "record_state": "absent",
            "rows": [], "has_future": False, "issues": [],
        },
        "version_rows": [],
        "record_state": "absent",
        "integrity_ok": False,
        "foreign_key_check_ok": False,
        "issues": [],
        "status_label": "",
    }
    if not result["db_exists"]:
        result["issues"] = ["数据库文件不存在"]
        result["status_label"] = STATUS_LABELS[STATUS_ERROR]
        return result
    try:
        resolved = path.resolve()
        conn = sqlite3.connect(_readonly_uri(resolved), uri=True)
    except (sqlite3.Error, OSError):
        result["issues"] = ["无法以只读方式打开数据库"]
        result["status_label"] = STATUS_LABELS[STATUS_ERROR]
        return result
    try:
        try:
            rows = conn.execute("PRAGMA database_list").fetchall()
            main_file = ""
            for row in rows:
                if row[1] == "main":
                    main_file = row[2] or ""
                    break
            if not main_file or os.path.normcase(str(Path(main_file).resolve())) != \
                    os.path.normcase(str(resolved)):
                result["issues"] = ["数据库路径校验失败：打开的数据库与目标不一致"]
                result["status_label"] = STATUS_LABELS[STATUS_ERROR]
                return result
        except sqlite3.Error:
            result["issues"] = ["无法读取数据库信息"]
            result["status_label"] = STATUS_LABELS[STATUS_ERROR]
            return result
        inspected = inspect_connection(conn)
        result.update(inspected)
        result["db_path"] = str(path)
        result["db_exists"] = True
        return result
    finally:
        conn.close()


def runtime_ready(conn):
    """运行时就绪判定：传入连接，返回 bool。"""
    try:
        return bool(inspect_connection(conn)["runtime_ready"])
    except Exception:
        return False


def file_sha256(path):
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def format_status(info):
    lines = [
        "=" * 56,
        "S12.4 v13 管理员角色与审计表状态（只读）",
        "=" * 56,
        "数据库：%s" % info.get("db_path", ""),
        "数据库文件存在：%s" % ("是" if info.get("db_exists") else "否"),
        "状态：%s（%s）" % (info.get("status"), info.get("status_label") or ""),
        "运行时就绪：%s" % ("是" if info.get("runtime_ready") else "否"),
        "基础结构：%s" % info.get("base_structure", "unknown"),
        "版本表：存在=%s 结构正常=%s 记录状态=%s" % (
            info.get("version_table", {}).get("exists"),
            info.get("version_table", {}).get("structure_ok"),
            info.get("record_state"),
        ),
    ]
    rows = info.get("version_rows") or []
    if rows:
        lines.append("版本记录：%s" % "；".join(
            "version=%s name=%s applied_at=%s" % (
                r.get("version"), r.get("name"), r.get("applied_at")) for r in rows))
    missing = info.get("index_missing") or []
    if missing:
        lines.append("缺失索引：%s" % "、".join(missing))
    conflicts = info.get("index_conflicts") or []
    if conflicts:
        lines.append("索引冲突/错误：%s" % "、".join(conflicts))
    issues = info.get("issues") or []
    if issues:
        lines.append("问题：")
        for issue in issues[:10]:
            lines.append("  - %s" % issue)
    return "\n".join(lines)
