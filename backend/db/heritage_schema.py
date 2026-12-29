"""S12.5 v14 非遗资料来源、图片授权与两轮审核表：结构定义与只读检查。

本模块只负责两件事：
1. 定义 v14 三张新表、索引的建表 SQL（供迁移脚本和全新安装复用）；
2. 只读检查数据库当前处于 v12 / v13 / v14 的哪种状态，供迁移、回滚和测试判断。

安全原则：
- 检查过程绝不创建、修改或修复数据库；
- v14 只允许从严格 v13 结构升级，不直接支持 v12 跳级；
- 不读取或改写 heritage 业务数据，不自动生成来源、授权或审核记录；
- 所有问题描述只包含表名、字段名、索引名等结构信息，不包含用户数据或物理路径。
"""
import os
import sqlite3
from pathlib import Path

from backend import config
from backend.db import admin_schema, upload_schema

MIGRATION_TABLE = admin_schema.MIGRATION_TABLE
V12_VERSION = admin_schema.V12_VERSION
V12_NAME = admin_schema.V12_NAME
V13_VERSION = admin_schema.V13_VERSION
V13_NAME = admin_schema.V13_NAME
V14_VERSION = 14
V14_NAME = "s14_heritage_sources_licenses_reviews"
# S12.6 v15：作品审核字段与审核记录表。这里只登记版本名称，v15 结构检查由 artwork_schema 负责。
V15_VERSION = 15
V15_NAME = "s15_artwork_review_ai_usage"
# S15 v16：用户投稿非遗项目与来源表。这里登记版本名称，v16 结构检查由 submission_schema 负责。
V16_VERSION = 16
V16_NAME = "s16_heritage_submissions"

# S15.1：分类字段统一长度上限（与公开图录接口既有 40 字符契约一致，投稿、后台资料编辑/筛选、正式发布共用）
CATEGORY_MAX_LENGTH = 40

SOURCE_TABLE = "heritage_source_record"
LICENSE_TABLE = "heritage_image_license"
REVIEW_TABLE = "heritage_review_record"
V14_TABLES = (SOURCE_TABLE, LICENSE_TABLE, REVIEW_TABLE)

SOURCE_TYPES = (
    "official_catalog",
    "government_document",
    "museum",
    "research_institution",
    "academic_paper",
    "other",
)
LICENSE_STATUSES = ("unverified", "authorized", "rejected")
REVIEW_ROUNDS = (1, 2)
REVIEW_RESULTS = ("passed", "changes_required")

# PRAGMA table_info 返回：(cid, name, type, notnull, dflt_value, pk)
# 下面的元组按 admin_schema 的约定写成 (name, type, notnull, pk, default)
EXPECTED_SOURCE_COLUMNS = (
    ("id", "INTEGER", 0, 1, None),
    ("heritage_id", "INTEGER", 1, 0, None),
    ("title", "TEXT", 1, 0, None),
    ("publisher", "TEXT", 1, 0, None),
    ("url", "TEXT", 0, 0, None),
    ("source_type", "TEXT", 1, 0, None),
    ("accessed_at", "TEXT", 1, 0, None),
    ("notes", "TEXT", 0, 0, None),
    ("created_by", "INTEGER", 1, 0, None),
    ("created_at", "TEXT", 1, 0, None),
)

EXPECTED_LICENSE_COLUMNS = (
    ("id", "INTEGER", 0, 1, None),
    ("heritage_id", "INTEGER", 1, 0, None),
    ("file_id", "INTEGER", 0, 0, None),
    ("source_record_id", "INTEGER", 0, 0, None),
    ("license_status", "TEXT", 1, 0, "'unverified'"),
    ("license_name", "TEXT", 0, 0, None),
    ("evidence_note", "TEXT", 0, 0, None),
    ("attribution", "TEXT", 0, 0, None),
    ("reviewed_by", "INTEGER", 0, 0, None),
    ("reviewed_at", "TEXT", 0, 0, None),
    ("created_at", "TEXT", 1, 0, None),
    ("updated_at", "TEXT", 1, 0, None),
)

EXPECTED_REVIEW_COLUMNS = (
    ("id", "INTEGER", 0, 1, None),
    ("heritage_id", "INTEGER", 1, 0, None),
    ("review_round", "INTEGER", 1, 0, None),
    ("result", "TEXT", 1, 0, None),
    ("content_digest", "TEXT", 1, 0, None),
    ("evidence_source_ids", "TEXT", 1, 0, "'[]'"),
    ("notes", "TEXT", 1, 0, None),
    ("reviewer_admin_id", "INTEGER", 1, 0, None),
    ("created_at", "TEXT", 1, 0, None),
)

EXPECTED_V14_COLUMNS = {
    SOURCE_TABLE: EXPECTED_SOURCE_COLUMNS,
    LICENSE_TABLE: EXPECTED_LICENSE_COLUMNS,
    REVIEW_TABLE: EXPECTED_REVIEW_COLUMNS,
}

# 必要外键：{表名: {本表字段: (目标表, 目标字段)}}
EXPECTED_V14_FOREIGN_KEYS = {
    SOURCE_TABLE: {
        "heritage_id": ("heritage", "id"),
        "created_by": ("user", "id"),
    },
    LICENSE_TABLE: {
        "heritage_id": ("heritage", "id"),
        "file_id": ("file_record", "id"),
        "source_record_id": (SOURCE_TABLE, "id"),
        "reviewed_by": ("user", "id"),
    },
    REVIEW_TABLE: {
        "heritage_id": ("heritage", "id"),
        "reviewer_admin_id": ("user", "id"),
    },
}

EXPECTED_V14_INDEXES = {
    "idx_heritage_source_project": {
        "table": SOURCE_TABLE,
        "columns": ("heritage_id", "id"),
    },
    "idx_heritage_license_project": {
        "table": LICENSE_TABLE,
        "columns": ("heritage_id", "id"),
    },
    "idx_heritage_license_file": {
        "table": LICENSE_TABLE,
        "columns": ("file_id",),
    },
    "idx_heritage_license_source": {
        "table": LICENSE_TABLE,
        "columns": ("source_record_id",),
    },
    "idx_heritage_license_project_file": {
        "table": LICENSE_TABLE,
        "columns": ("heritage_id", "file_id"),
        "unique": True,
        "partial": True,
        "predicate": "file_id is not null",
    },
    "idx_heritage_review_project_round": {
        "table": REVIEW_TABLE,
        "columns": ("heritage_id", "review_round", "created_at"),
    },
}

# 建表 SQL：迁移脚本与 init_db(include_v14=True) 共用，保证结构只有一份定义。
TABLE_SQL = {
    SOURCE_TABLE: """
        CREATE TABLE heritage_source_record (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            heritage_id INTEGER NOT NULL REFERENCES heritage(id),
            title TEXT NOT NULL,
            publisher TEXT NOT NULL,
            url TEXT,
            source_type TEXT NOT NULL CHECK (source_type IN (
                'official_catalog', 'government_document', 'museum',
                'research_institution', 'academic_paper', 'other'
            )),
            accessed_at TEXT NOT NULL,
            notes TEXT,
            created_by INTEGER NOT NULL REFERENCES "user"(id),
            created_at TEXT NOT NULL
        )
    """,
    LICENSE_TABLE: """
        CREATE TABLE heritage_image_license (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            heritage_id INTEGER NOT NULL REFERENCES heritage(id),
            file_id INTEGER REFERENCES file_record(id),
            source_record_id INTEGER REFERENCES heritage_source_record(id),
            license_status TEXT NOT NULL DEFAULT 'unverified'
                CHECK (license_status IN ('unverified', 'authorized', 'rejected')),
            license_name TEXT,
            evidence_note TEXT,
            attribution TEXT,
            reviewed_by INTEGER REFERENCES "user"(id),
            reviewed_at TEXT,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        )
    """,
    REVIEW_TABLE: """
        CREATE TABLE heritage_review_record (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            heritage_id INTEGER NOT NULL REFERENCES heritage(id),
            review_round INTEGER NOT NULL CHECK (review_round IN (1, 2)),
            result TEXT NOT NULL CHECK (result IN ('passed', 'changes_required')),
            content_digest TEXT NOT NULL CHECK (
                length(content_digest) = 64
                AND content_digest NOT GLOB '*[^0-9a-f]*'
            ),
            evidence_source_ids TEXT NOT NULL DEFAULT '[]',
            notes TEXT NOT NULL,
            reviewer_admin_id INTEGER NOT NULL REFERENCES "user"(id),
            created_at TEXT NOT NULL
        )
    """,
}

INDEX_SQL = {
    "idx_heritage_source_project": (
        "CREATE INDEX idx_heritage_source_project "
        "ON heritage_source_record(heritage_id, id)"
    ),
    "idx_heritage_license_project": (
        "CREATE INDEX idx_heritage_license_project "
        "ON heritage_image_license(heritage_id, id)"
    ),
    "idx_heritage_license_file": (
        "CREATE INDEX idx_heritage_license_file "
        "ON heritage_image_license(file_id)"
    ),
    "idx_heritage_license_source": (
        "CREATE INDEX idx_heritage_license_source "
        "ON heritage_image_license(source_record_id)"
    ),
    "idx_heritage_license_project_file": (
        "CREATE UNIQUE INDEX idx_heritage_license_project_file "
        "ON heritage_image_license(heritage_id, file_id) "
        "WHERE file_id IS NOT NULL"
    ),
    "idx_heritage_review_project_round": (
        "CREATE INDEX idx_heritage_review_project_round "
        "ON heritage_review_record(heritage_id, review_round, created_at)"
    ),
}

# 状态常量：每种状态只表达一个明确结论，不自动修复任何问题。
STATUS_ERROR = "error"
STATUS_UNSUPPORTED_LEGACY = "unsupported_legacy"
STATUS_VERSION_TABLE_CORRUPT = "version_table_corrupt"
STATUS_UNSUPPORTED_FUTURE_VERSION = "unsupported_future_version"
STATUS_RECORD_MISMATCH = "record_mismatch"
STATUS_V12_REJECTED = "v12_rejected"
STATUS_V13_NOT_READY = "v13_not_ready"
STATUS_V13_READY = "v13_ready"
STATUS_V14_STRUCTURE_INCOMPLETE = "v14_structure_incomplete"
STATUS_V14_CONSTRAINT_MISMATCH = "v14_constraint_mismatch"
STATUS_V14_INDEX_CONFLICT = "v14_index_conflict"
STATUS_V14_READY_RECORDED = "v14_ready_recorded"
STATUS_V14_READY_UNRECORDED = "v14_ready_unrecorded"
# 数据库已经升级到 v15 时，v14 三张表仍然完整可用；旧 v14 工具不得据此执行跨级回滚。
STATUS_V14_READY_V15 = "v14_ready_v15"
# 数据库已经升级到 v16 时，v14 三张表仍然完整可用；旧 v14 工具不得据此执行跨级回滚。
STATUS_V14_READY_V16 = "v14_ready_v16"

STATUS_LABELS = {
    STATUS_ERROR: "数据库读取、完整性或外键检查失败",
    STATUS_UNSUPPORTED_LEGACY: "缺少 v12/v13 必需业务表，不支持升级",
    STATUS_VERSION_TABLE_CORRUPT: "schema_migration 表结构损坏",
    STATUS_UNSUPPORTED_FUTURE_VERSION: "存在高于 v14 的未知版本记录",
    STATUS_RECORD_MISMATCH: "版本记录与当前结构不匹配",
    STATUS_V12_REJECTED: "当前为 v12 或更旧结构，禁止直接升级到 v14",
    STATUS_V13_NOT_READY: "v13 结构未完整就绪或存在对象冲突，不能升级到 v14",
    STATUS_V13_READY: "严格 v13 已就绪，可升级到 v14",
    STATUS_V14_STRUCTURE_INCOMPLETE: "v14 表、字段、主键或索引不完整/不符合设计",
    STATUS_V14_CONSTRAINT_MISMATCH: "v14 CHECK 约束、外键或数据不符合设计",
    STATUS_V14_INDEX_CONFLICT: "v14 必要索引名称被其他表占用或定义冲突",
    STATUS_V14_READY_RECORDED: "v14 已就绪（有合法 version=14 记录）",
    STATUS_V14_READY_UNRECORDED: "v14 已就绪（无版本记录，例如全新安装）",
    STATUS_V14_READY_V15: "v14 结构已就绪（数据库已升级到 v15，禁止旧工具跨级回滚）",
    STATUS_V14_READY_V16: "v14 结构已就绪（数据库已升级到 v16，禁止旧工具跨级回滚）",
}

# 允许迁移写入的状态（只有严格 v13 就绪才允许升级）
APPLY_V13_READY_STATUSES = (STATUS_V13_READY,)
# 允许视为“已经升级完成”的幂等状态（v15 已存在时旧 v14 迁移保持无操作，不重复改库）
APPLY_NOOP_STATUSES = (
    STATUS_V14_READY_RECORDED, STATUS_V14_READY_UNRECORDED,
    STATUS_V14_READY_V15, STATUS_V14_READY_V16,
)


def _quote_ident(name):
    return '"' + str(name).replace('"', '""') + '"'


def _table_names(conn):
    return {
        row[0] for row in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' "
            "AND name NOT LIKE 'sqlite_%'")
    }


def _has_check_in(sql, column, values, quoted=True):
    """检查建表 SQL 中是否存在 CHECK (column IN (...)) 约束。

    与 admin_schema._has_check 类似，但额外支持整数枚举（如 review_round IN (1, 2)）。
    """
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
        if quoted:
            escaped = str(value).replace("'", "''")
            needle.append("'%s'" % escaped)
        else:
            needle.append(str(value))
    needle.extend([")", ")"])
    if len(needle) > len(tokens):
        return False
    for start in range(len(tokens) - len(needle) + 1):
        if tokens[start:start + len(needle)] == needle:
            return True
    return False


def _contains_token_sequence(tokens, sequence):
    if len(sequence) > len(tokens):
        return False
    for start in range(len(tokens) - len(sequence) + 1):
        if tokens[start:start + len(sequence)] == sequence:
            return True
    return False


def _has_digest_check(sql):
    """检查 content_digest 是否同时约束 64 位长度和小写十六进制字符。"""
    if not sql:
        return False
    tokens = upload_schema.sql_tokens(sql)
    length_ok = _contains_token_sequence(
        tokens, ["length", "(", "content_digest", ")", "=", "64"])
    hex_ok = _contains_token_sequence(
        tokens, ["content_digest", "not", "glob", "'*[^0-9a-f]*'"])
    return length_ok and hex_ok


def _expected_version_name(version):
    return {
        V12_VERSION: V12_NAME,
        V13_VERSION: V13_NAME,
        V14_VERSION: V14_NAME,
        V15_VERSION: V15_NAME,
        V16_VERSION: V16_NAME,
    }.get(version)


def _inspect_version_table(conn, tables):
    """只读解析 schema_migration，区分 absent/empty/v12/v13/v14/future/mismatch。"""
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
        columns = admin_schema._column_rows(conn, MIGRATION_TABLE)
    except sqlite3.Error:
        info["issues"].append("无法读取 schema_migration 表结构")
        return info
    column_issues = admin_schema._column_issues(
        columns, admin_schema.EXPECTED_VERSION_COLUMNS, "schema_migration ")
    if column_issues:
        info["issues"].extend(column_issues)
        return info
    info["structure_ok"] = True
    try:
        data = conn.execute(
            "SELECT version, name, applied_at FROM schema_migration ORDER BY version"
        ).fetchall()
    except sqlite3.Error:
        info["structure_ok"] = False
        info["issues"].append("无法读取 schema_migration 记录")
        return info
    parsed = []
    mismatch = False
    future = False
    seen = set()
    for row in data:
        version, name, applied_at = row[0], row[1], row[2]
        parsed.append({"version": version, "name": name, "applied_at": applied_at})
        if not isinstance(version, int) or isinstance(version, bool):
            mismatch = True
            continue
        if version > V16_VERSION:
            future = True
            continue
        expected_name = _expected_version_name(version)
        if expected_name is None:
            mismatch = True
            info["issues"].append("schema_migration 存在未知版本记录：%s" % version)
            continue
        if version in seen:
            mismatch = True
            info["issues"].append("schema_migration 存在重复版本记录：%s" % version)
            continue
        seen.add(version)
        if name != expected_name:
            mismatch = True
            info["issues"].append("version=%s 记录名称不正确" % version)
    info["rows"] = parsed
    info["has_future"] = future
    if not data:
        info["record_state"] = "empty"
        return info
    if future:
        info["record_state"] = "future"
        info["issues"].append("schema_migration 存在高于 v16 的未知版本记录")
        return info
    if mismatch:
        info["record_state"] = "mismatch"
        return info
    if 16 in seen:
        # 允许 [16]、[15,16]、[14,15,16]、[13,14,15,16]、[12,13,14,15,16]；
        # 不允许跳过中间版本（例如 [14,16] 或 [12,15,16]）。
        if 12 in seen and 13 not in seen:
            info["record_state"] = "mismatch"
            info["issues"].append("version=16 缺少 version=13 记录")
            return info
        if 13 in seen and 14 not in seen:
            info["record_state"] = "mismatch"
            info["issues"].append("version=16 缺少 version=14 记录")
            return info
        if 14 in seen and 15 not in seen:
            info["record_state"] = "mismatch"
            info["issues"].append("version=16 缺少 version=15 记录")
            return info
        info["record_state"] = "v16"
        return info
    if 15 in seen:
        # 允许 [15]、[14,15]、[13,14,15]、[12,13,14,15]；
        # 不允许跳过 13/14 直接出现 [12,15] 或 [13,15]。
        if 12 in seen and 13 not in seen:
            info["record_state"] = "mismatch"
            info["issues"].append("version=15 缺少 version=13 记录")
            return info
        if 14 not in seen and (12 in seen or 13 in seen):
            info["record_state"] = "mismatch"
            info["issues"].append("version=15 缺少 version=14 记录")
            return info
        info["record_state"] = "v15"
        return info
    if 14 in seen:
        # 允许 [14]、[13,14]、[12,13,14]；不允许跳过 13 直接出现 [12,14]。
        if 12 in seen and 13 not in seen:
            info["record_state"] = "mismatch"
            info["issues"].append("version=14 缺少 version=13 记录")
            return info
        info["record_state"] = "v14"
        return info
    if 13 in seen:
        info["record_state"] = "v13"
        return info
    if 12 in seen:
        info["record_state"] = "v12"
        return info
    info["record_state"] = "mismatch"
    return info


def _pk_autoincrement_ok(conn, table, rows, expected_columns):
    """确认 id 是 INTEGER PRIMARY KEY AUTOINCREMENT。"""
    if len(rows) != len(expected_columns) or not rows:
        return False
    if rows[0][0] != "id" or rows[0][1] != "INTEGER" or rows[0][3] != 1:
        return False
    try:
        sql = admin_schema._table_sql(conn, table)
    except sqlite3.Error:
        return False
    return "autoincrement" in upload_schema.sql_tokens(sql)


def _inspect_v14_objects(conn, tables):
    """只读检查 v14 三张表、索引、CHECK、外键与数据约束。"""
    info = {
        "present": [],
        "missing": [],
        "structure_issues": [],
        "constraint_issues": [],
        "index_conflicts": [],
        "index_missing": [],
        "index_wrong": [],
        "extra_indexes": [],
        "row_counts": {},
    }
    for table in V14_TABLES:
        if table in tables:
            info["present"].append(table)
        else:
            info["missing"].append(table)

    owners = admin_schema._index_owners(conn)
    if owners is None:
        info["structure_issues"].append("无法读取索引信息")
        owners = {}

    # 索引检查：即使三张表还没创建，也要检查索引名称是否被其他表占用。
    for name, spec in EXPECTED_V14_INDEXES.items():
        table = spec["table"]
        owner = owners.get(name)
        if owner is None:
            if table in info["present"]:
                info["index_missing"].append(name)
                info["structure_issues"].append("缺少索引 %s" % name)
            continue
        if owner != table:
            issue = "索引 %s 被表 %s 占用（索引名称冲突）" % (name, owner)
            info["index_conflicts"].append(issue)
            continue
        _detail, issues = admin_schema._check_named_index(
            conn, name, table, spec["columns"],
            expected_unique=bool(spec.get("unique")),
            expected_partial=bool(spec.get("partial")),
            allowed_origins=("c",),
            predicate=spec.get("predicate"),
            owners=owners,
        )
        if issues:
            info["index_wrong"].append(name)
            for issue in issues:
                if issue not in info["structure_issues"]:
                    info["structure_issues"].append(issue)

    expected_index_names = set(EXPECTED_V14_INDEXES)
    for table in info["present"]:
        try:
            entries = admin_schema._index_list_entries(conn, table)
        except sqlite3.Error:
            info["structure_issues"].append("无法读取表 %s 的索引列表" % table)
            entries = {}
        for index_name, entry in entries.items():
            if entry.get("origin") == "pk" or index_name.startswith("sqlite_autoindex"):
                continue
            if index_name not in expected_index_names:
                info["extra_indexes"].append({"table": table, "name": index_name})

    for table in info["present"]:
        expected_columns = EXPECTED_V14_COLUMNS[table]
        try:
            rows = admin_schema._column_rows(conn, table)
        except sqlite3.Error:
            info["structure_issues"].append("无法读取表 %s 的结构" % table)
            continue
        info["structure_issues"].extend(
            admin_schema._column_issues(rows, expected_columns, table + " "))
        if not _pk_autoincrement_ok(conn, table, rows, expected_columns):
            info["structure_issues"].append(
                "%s 主键应为 id INTEGER PRIMARY KEY AUTOINCREMENT" % table)
        try:
            sql = admin_schema._table_sql(conn, table)
        except sqlite3.Error:
            sql = ""
        if table == SOURCE_TABLE:
            if not _has_check_in(sql, "source_type", SOURCE_TYPES, quoted=True):
                info["constraint_issues"].append(
                    "heritage_source_record.source_type 缺少合法枚举 CHECK 约束")
        elif table == LICENSE_TABLE:
            if not _has_check_in(sql, "license_status", LICENSE_STATUSES, quoted=True):
                info["constraint_issues"].append(
                    "heritage_image_license.license_status 缺少合法枚举 CHECK 约束")
        elif table == REVIEW_TABLE:
            if not _has_check_in(sql, "review_round", REVIEW_ROUNDS, quoted=False):
                info["constraint_issues"].append(
                    "heritage_review_record.review_round 缺少 CHECK (1/2) 约束")
            if not _has_check_in(sql, "result", REVIEW_RESULTS, quoted=True):
                info["constraint_issues"].append(
                    "heritage_review_record.result 缺少 CHECK (passed/changes_required) 约束")
            if not _has_digest_check(sql):
                info["constraint_issues"].append(
                    "heritage_review_record.content_digest 缺少 64 位小写十六进制 CHECK 约束")
        info["constraint_issues"].extend(
            admin_schema._foreign_key_issues_for_table(
                conn, table, EXPECTED_V14_FOREIGN_KEYS.get(table, {})))
        try:
            count = conn.execute(
                "SELECT COUNT(*) FROM %s" % _quote_ident(table)).fetchone()[0]
        except sqlite3.Error:
            info["structure_issues"].append("无法统计表 %s 的记录数" % table)
            count = 0
        info["row_counts"][table] = count

    # 数据层兜底校验：即使有人绕过建表约束写入非法枚举/摘要，也要识别为约束异常。
    if SOURCE_TABLE in info["present"]:
        placeholders = ", ".join("?" for _ in SOURCE_TYPES)
        try:
            invalid = conn.execute(
                "SELECT COUNT(*) FROM heritage_source_record "
                "WHERE source_type IS NULL OR source_type NOT IN (%s)" % placeholders,
                SOURCE_TYPES,
            ).fetchone()[0]
            if invalid:
                info["constraint_issues"].append(
                    "heritage_source_record 存在非法 source_type 数据")
        except sqlite3.Error:
            info["constraint_issues"].append("无法检查 heritage_source_record 数据")
    if LICENSE_TABLE in info["present"]:
        placeholders = ", ".join("?" for _ in LICENSE_STATUSES)
        try:
            invalid = conn.execute(
                "SELECT COUNT(*) FROM heritage_image_license "
                "WHERE license_status IS NULL OR license_status NOT IN (%s)" % placeholders,
                LICENSE_STATUSES,
            ).fetchone()[0]
            if invalid:
                info["constraint_issues"].append(
                    "heritage_image_license 存在非法 license_status 数据")
        except sqlite3.Error:
            info["constraint_issues"].append("无法检查 heritage_image_license 数据")
    if REVIEW_TABLE in info["present"]:
        try:
            invalid = conn.execute(
                "SELECT COUNT(*) FROM heritage_review_record "
                "WHERE review_round NOT IN (1, 2) "
                "OR result IS NULL OR result NOT IN ('passed', 'changes_required') "
                "OR content_digest IS NULL OR length(content_digest) <> 64 "
                "OR content_digest GLOB '*[^0-9a-f]*'"
            ).fetchone()[0]
            if invalid:
                info["constraint_issues"].append(
                    "heritage_review_record 存在非法审核轮次、结论或 content_digest 数据")
        except sqlite3.Error:
            info["constraint_issues"].append("无法检查 heritage_review_record 数据")
    return info


def _empty_result(db_path):
    return {
        "db_path": str(db_path),
        "db_exists": True,
        "status": STATUS_ERROR,
        "status_label": "",
        "runtime_ready": False,
        "upgrade_ready": False,
        "base_structure": "unknown",
        "tables": [],
        "version_table": {
            "exists": False, "structure_ok": True, "record_state": "absent",
            "rows": [], "has_future": False, "issues": [],
        },
        "version_rows": [],
        "record_state": "absent",
        "v13_runtime_ready": False,
        "v13_issues": [],
        "v14_tables_present": [],
        "v14_tables_missing": list(V14_TABLES),
        "v14_table_issues": {
            "structure": [],
            "constraint": [],
            "index_conflicts": [],
            "index_missing": [],
            "index_wrong": [],
            "extra_indexes": [],
        },
        "structure_issues": [],
        "constraint_issues": [],
        "index_conflicts": [],
        "extra_indexes": [],
        "v14_row_counts": {},
        "heritage_count": 0,
        "integrity_ok": False,
        "foreign_key_check_ok": False,
        "issues": [],
    }


def _set_status(result, status, issues=None):
    result["status"] = status
    result["status_label"] = STATUS_LABELS.get(status, status)
    if issues:
        result["issues"] = list(issues)
    else:
        result["issues"] = []
    result["runtime_ready"] = status in (
        STATUS_V13_READY,
        STATUS_V14_READY_RECORDED,
        STATUS_V14_READY_UNRECORDED,
        STATUS_V14_READY_V15,
        STATUS_V14_READY_V16,
    )
    result["upgrade_ready"] = status == STATUS_V13_READY
    return result


def inspect_connection(conn):
    """只读检查当前连接（可在未提交事务内调用），返回唯一状态。"""
    result = _empty_result("")
    try:
        tables = _table_names(conn)
    except sqlite3.Error:
        return _set_status(result, STATUS_ERROR, ["无法读取数据库结构"])
    result["tables"] = sorted(tables)

    # P0：完整性 / 外键异常优先拒绝，避免在损坏数据库上判断结构
    integrity_ok, fk_ok, integrity_issues = admin_schema._integrity_issues(conn)
    result["integrity_ok"] = integrity_ok
    result["foreign_key_check_ok"] = fk_ok
    if not integrity_ok or not fk_ok:
        return _set_status(result, STATUS_ERROR, integrity_issues)

    # 版本表结构损坏时停止，避免误判为 v13/v14
    version_info = _inspect_version_table(conn, tables)
    result["version_table"] = version_info
    result["version_rows"] = version_info["rows"]
    result["record_state"] = version_info["record_state"]
    if not version_info["structure_ok"]:
        return _set_status(
            result, STATUS_VERSION_TABLE_CORRUPT,
            list(version_info["issues"]) or ["schema_migration 表结构损坏"])

    v14 = _inspect_v14_objects(conn, tables)
    result["v14_tables_present"] = list(v14["present"])
    result["v14_tables_missing"] = list(v14["missing"])
    result["v14_row_counts"] = dict(v14["row_counts"])
    result["v14_table_issues"] = {
        "structure": list(v14["structure_issues"]),
        "constraint": list(v14["constraint_issues"]),
        "index_conflicts": list(v14["index_conflicts"]),
        "index_missing": list(v14["index_missing"]),
        "index_wrong": list(v14["index_wrong"]),
        "extra_indexes": list(v14["extra_indexes"]),
    }
    result["structure_issues"] = list(v14["structure_issues"])
    result["constraint_issues"] = list(v14["constraint_issues"])
    result["index_conflicts"] = list(v14["index_conflicts"])
    result["extra_indexes"] = list(v14["extra_indexes"])

    try:
        admin_state = admin_schema.inspect_connection(conn)
    except Exception:
        return _set_status(result, STATUS_ERROR, ["无法完成 v13 基础结构检查"])
    result["base_structure"] = admin_state.get("base_structure", "unknown")
    result["v13_runtime_ready"] = bool(
        admin_state.get("base_structure") == "v13"
        and admin_state.get("runtime_ready"))
    result["v13_issues"] = list(admin_state.get("issues") or [])
    if "heritage" in tables:
        try:
            result["heritage_count"] = conn.execute(
                "SELECT COUNT(*) FROM heritage").fetchone()[0]
        except sqlite3.Error:
            result["heritage_count"] = 0

    record_state = version_info["record_state"]
    if record_state == "future":
        return _set_status(
            result, STATUS_UNSUPPORTED_FUTURE_VERSION,
            list(version_info["issues"]))
    if record_state == "mismatch":
        return _set_status(
            result, STATUS_RECORD_MISMATCH,
            list(version_info["issues"]) or ["schema_migration 记录与结构不匹配"])

    # 明确拒绝 v12 / 更旧库：v14 只允许从严格 v13 升级，不跳级。
    if (admin_state.get("base_structure") == "v12"
            or admin_state.get("status") in admin_schema.APPLY_V12_STATUSES):
        return _set_status(
            result, STATUS_V12_REJECTED,
            ["当前为 v12 或更旧结构；v14 仅允许从 v13 升级，禁止直接跳级"])

    if admin_state.get("status") == admin_schema.STATUS_UNSUPPORTED_LEGACY:
        return _set_status(
            result, STATUS_UNSUPPORTED_LEGACY,
            list(admin_state.get("issues") or ["缺少 v12/v13 必需业务表"]))

    # v13 核心未就绪（缺索引、审计表异常等）：v14 部分表存在也不能升级或回滚。
    if not result["v13_runtime_ready"]:
        issues = list(result["v13_issues"])
        if v14["present"] or v14["index_conflicts"]:
            issues.extend(v14["index_conflicts"])
            issues.extend(v14["structure_issues"])
            issues.extend(v14["constraint_issues"])
        if not issues:
            issues = ["v13 核心结构未完整就绪"]
        return _set_status(result, STATUS_V13_NOT_READY, issues)

    # 索引名称冲突即使在三张表尚未创建时也要阻止升级。
    if v14["index_conflicts"]:
        return _set_status(result, STATUS_V14_INDEX_CONFLICT, v14["index_conflicts"])

    if v14["present"] and v14["missing"]:
        issues = ["v14 表不完整，缺少：%s" % "、".join(v14["missing"])]
        issues.extend(v14["structure_issues"])
        issues.extend(v14["constraint_issues"])
        return _set_status(result, STATUS_V14_STRUCTURE_INCOMPLETE, issues)

    if v14["present"]:
        # 三张表都存在：先看约束/外键/CHECK，再看字段、主键和索引。
        if v14["constraint_issues"]:
            issues = v14["constraint_issues"] + v14["structure_issues"]
            return _set_status(result, STATUS_V14_CONSTRAINT_MISMATCH, issues)
        if v14["structure_issues"]:
            return _set_status(
                result, STATUS_V14_STRUCTURE_INCOMPLETE, v14["structure_issues"])
        if record_state == "v16":
            return _set_status(result, STATUS_V14_READY_V16)
        if record_state == "v15":
            return _set_status(result, STATUS_V14_READY_V15)
        if record_state == "v14":
            return _set_status(result, STATUS_V14_READY_RECORDED)
        if record_state in ("absent", "empty"):
            return _set_status(result, STATUS_V14_READY_UNRECORDED)
        # v14 表已完整存在，但版本记录仍是 v12/v13：结构已变而记录未升级，拒绝猜测。
        return _set_status(
            result, STATUS_RECORD_MISMATCH,
            ["v14 三张表已存在，但版本记录为 %s（缺少合法的 version=14 记录）"
             % record_state])

    # 三张表都不存在
    if record_state == "v14":
        return _set_status(
            result, STATUS_RECORD_MISMATCH,
            ["存在 version=14 版本记录，但缺少 v14 三张表"])
    if record_state in ("v15", "v16"):
        return _set_status(
            result, STATUS_RECORD_MISMATCH,
            ["存在 version=%s 版本记录，但缺少 v14 三张表"
             % (15 if record_state == "v15" else 16)])
    if record_state == "v12":
        return _set_status(
            result, STATUS_RECORD_MISMATCH,
            ["当前结构为 v13，但版本记录仅有 v12"])
    # 严格 v13 且版本记录为 v13 或未记录（全新 v13）→ 允许升级
    return _set_status(result, STATUS_V13_READY)


def _readonly_uri(path):
    return Path(path).resolve().as_uri() + "?mode=ro"


def inspect_database(db_path=None):
    """以只读 URI 打开数据库并检查；不会创建或修改数据库文件。"""
    path = Path(db_path) if db_path is not None else Path(config.DB_PATH)
    result = _empty_result(path)
    if not path.is_file():
        result["db_exists"] = False
        result["v14_tables_missing"] = list(V14_TABLES)
        return _set_status(result, STATUS_ERROR, ["数据库文件不存在"])
    try:
        resolved = path.resolve()
        conn = sqlite3.connect(_readonly_uri(resolved), uri=True)
    except (sqlite3.Error, OSError):
        return _set_status(result, STATUS_ERROR, ["无法以只读方式打开数据库"])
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
                return _set_status(
                    result, STATUS_ERROR,
                    ["数据库路径校验失败：打开的数据库与目标不一致"])
        except sqlite3.Error:
            return _set_status(result, STATUS_ERROR, ["无法读取数据库信息"])
        inspected = inspect_connection(conn)
        result.update(inspected)
        result["db_path"] = str(path)
        result["db_exists"] = True
        return result
    finally:
        conn.close()


def rollback_dependency_issues(conn):
    """只读检查回滚 v14（DROP 三张新表）会影响的依赖对象。

    返回问题描述列表；非空表示无法证明安全回滚，必须拒绝且不删除任何对象。
    """
    issues = []
    try:
        tables = _table_names(conn)
    except sqlite3.Error:
        return ["无法读取数据库对象列表"]

    expected_index_names = set(EXPECTED_V14_INDEXES)
    for table in V14_TABLES:
        if table not in tables:
            continue
        # 1. v14 表上额外的自定义索引
        try:
            entries = admin_schema._index_list_entries(conn, table)
        except sqlite3.Error:
            issues.append("无法检查表 %s 的索引列表" % table)
            entries = {}
        for index_name, entry in entries.items():
            if entry.get("origin") == "pk" or index_name.startswith("sqlite_autoindex"):
                continue
            if index_name not in expected_index_names:
                issues.append("表 %s 存在额外自定义索引 %s" % (table, index_name))

    # 2. 其他表引用 v14 表的外键
    for table in sorted(tables):
        if table in V14_TABLES:
            continue
        try:
            fk_rows = conn.execute(
                "PRAGMA foreign_key_list(%s)" % _quote_ident(table)).fetchall()
        except sqlite3.Error:
            issues.append("无法检查表 %s 的外键" % table)
            continue
        for row in fk_rows:
            target = row[2]
            if target in V14_TABLES:
                issues.append("表 %s 的外键 %s 引用了 %s" % (
                    table, row[3], target))

    # 3. 触发器：v14 表自身触发器或引用 v14 表的触发器都保守拒绝
    try:
        triggers = conn.execute(
            "SELECT name, tbl_name, sql FROM sqlite_master "
            "WHERE type='trigger' ORDER BY name").fetchall()
    except sqlite3.Error:
        triggers = []
        issues.append("无法读取触发器列表")
    for name, owner, sql in triggers:
        if owner in V14_TABLES:
            issues.append("表 %s 存在触发器 %s" % (owner, name))
            continue
        tokens = set(upload_schema.sql_tokens(sql or ""))
        referenced = [table for table in V14_TABLES if table in tokens]
        if referenced:
            issues.append("触发器 %s 依赖 %s" % (name, "、".join(referenced)))

    # 4. 视图：用 SQLite 真实展开（EXPLAIN + authorizer）检查直接/间接依赖
    try:
        views = conn.execute(
            "SELECT name, sql FROM sqlite_master WHERE type='view' ORDER BY name"
        ).fetchall()
    except sqlite3.Error:
        views = []
        issues.append("无法读取视图列表")
    for name, sql in views:
        if not sql:
            issues.append("视图 %s 缺少可解析定义，无法确认依赖" % name)
            continue
        ok, events = _authorizer_events(
            conn, "SELECT * FROM %s" % _quote_ident(name))
        if not ok:
            issues.append("视图 %s 无法解析，无法确认回滚影响" % name)
            continue
        referenced = set()
        for action, arg1, _arg2, source in events:
            if source is None:
                continue
            if action not in (
                    sqlite3.SQLITE_READ, sqlite3.SQLITE_INSERT,
                    sqlite3.SQLITE_UPDATE, sqlite3.SQLITE_DELETE):
                continue
            table_name = str(arg1 or "").lower()
            if table_name in V14_TABLES:
                referenced.add(table_name)
        if referenced:
            issues.append("视图 %s 依赖 %s" % (
                name, "、".join(sorted(referenced))))
    return issues


def _authorizer_events(conn, sql):
    """用 authorizer + EXPLAIN 编译 SQL（不执行），收集真实元数据读写事件。"""
    events = []

    def callback(action, arg1, arg2, dbname, source):
        events.append((action, arg1, arg2, source))
        return sqlite3.SQLITE_OK

    conn.set_authorizer(callback)
    try:
        conn.execute("EXPLAIN " + sql).fetchall()
        return True, events
    except sqlite3.Error:
        return False, events
    finally:
        conn.set_authorizer(None)


def format_status(info):
    lines = [
        "=" * 56,
        "S12.5 v14 非遗资料来源/图片授权/两轮审核表状态（只读）",
        "=" * 56,
        "数据库：%s" % info.get("db_path", ""),
        "数据库文件存在：%s" % ("是" if info.get("db_exists") else "否"),
        "状态：%s（%s）" % (info.get("status"), info.get("status_label") or ""),
        "运行时就绪：%s" % ("是" if info.get("runtime_ready") else "否"),
        "允许升级 v14：%s" % ("是" if info.get("upgrade_ready") else "否"),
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
    present = info.get("v14_tables_present") or []
    missing = info.get("v14_tables_missing") or []
    lines.append("v14 表已存在：%s" % ("、".join(present) if present else "无"))
    if missing:
        lines.append("v14 表缺失：%s" % "、".join(missing))
    counts = info.get("v14_row_counts") or {}
    if counts:
        lines.append("v14 记录数：%s" % "；".join(
            "%s=%s" % (table, counts.get(table, 0)) for table in V14_TABLES))
    issues = info.get("issues") or []
    if issues:
        lines.append("问题：")
        for issue in issues[:10]:
            lines.append("  - %s" % issue)
    return "\n".join(lines)
