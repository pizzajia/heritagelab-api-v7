"""S15 v16 非遗项目投稿与来源表：结构定义、只读检查与回滚依赖保护。

本模块只负责：
1. 定义 v16 两张新表与索引的建表 SQL（迁移脚本和全新安装复用）；
2. 只读检查数据库是否处于严格 v15（可升级）或完整 v16 状态；
3. 只读检查回滚 v16 会影响的依赖对象（存在投稿数据时拒绝回滚）。
检查过程绝不创建、修改或修复数据库；所有问题只输出结构信息。
"""
import os
import sqlite3
from pathlib import Path

from backend import config
from backend.db import admin_schema, artwork_schema, heritage_schema, upload_schema

MIGRATION_TABLE = admin_schema.MIGRATION_TABLE
V16_VERSION = heritage_schema.V16_VERSION
V16_NAME = heritage_schema.V16_NAME

SUBMISSION_TABLE = "heritage_submission"
SOURCE_TABLE = "heritage_submission_source"
V16_TABLES = (SUBMISSION_TABLE, SOURCE_TABLE)

SUBMISSION_STATUSES = (
    "pending", "initial_passed", "approved", "rejected",
    "needs_changes", "withdrawn",
)
ACTIVE_STATUSES = ("pending", "initial_passed")
REVIEW_RESULTS = ("passed", "rejected", "needs_changes")
SOURCE_TYPES = heritage_schema.SOURCE_TYPES

EXPECTED_SUBMISSION_COLUMNS = (
    ("id", "INTEGER", 0, 1, None),
    ("submitter_user_id", "INTEGER", 1, 0, None),
    ("name", "TEXT", 1, 0, None),
    ("name_key", "TEXT", 1, 0, None),
    ("category", "TEXT", 1, 0, None),
    ("region", "TEXT", 1, 0, None),
    ("level", "TEXT", 0, 0, None),
    ("description", "TEXT", 1, 0, None),
    ("history", "TEXT", 0, 0, None),
    ("craft_process", "TEXT", 0, 0, None),
    ("pattern", "TEXT", 0, 0, None),
    ("color", "TEXT", 0, 0, None),
    ("status", "TEXT", 1, 0, "'pending'"),
    ("created_at", "TEXT", 1, 0, None),
    ("updated_at", "TEXT", 1, 0, None),
    ("initial_review_result", "TEXT", 0, 0, None),
    ("initial_reviewed_by", "INTEGER", 0, 0, None),
    ("initial_reviewed_at", "TEXT", 0, 0, None),
    ("initial_review_notes", "TEXT", 0, 0, None),
    ("initial_review_evidence_source_ids", "TEXT", 1, 0, "'[]'"),
    ("second_review_result", "TEXT", 0, 0, None),
    ("second_reviewed_by", "INTEGER", 0, 0, None),
    ("second_reviewed_at", "TEXT", 0, 0, None),
    ("second_review_notes", "TEXT", 0, 0, None),
    ("second_review_evidence_source_ids", "TEXT", 1, 0, "'[]'"),
    ("withdrawn_at", "TEXT", 0, 0, None),
    ("published_heritage_id", "INTEGER", 0, 0, None),
)

EXPECTED_SOURCE_COLUMNS = (
    ("id", "INTEGER", 0, 1, None),
    ("submission_id", "INTEGER", 1, 0, None),
    ("title", "TEXT", 1, 0, None),
    ("publisher", "TEXT", 1, 0, None),
    ("url", "TEXT", 1, 0, None),
    ("source_type", "TEXT", 1, 0, None),
    ("accessed_at", "TEXT", 1, 0, None),
    ("notes", "TEXT", 1, 0, None),
    ("created_at", "TEXT", 1, 0, None),
)

EXPECTED_V16_COLUMNS = {
    SUBMISSION_TABLE: EXPECTED_SUBMISSION_COLUMNS,
    SOURCE_TABLE: EXPECTED_SOURCE_COLUMNS,
}

EXPECTED_V16_FOREIGN_KEYS = {
    SUBMISSION_TABLE: {
        "submitter_user_id": ("user", "id"),
        "initial_reviewed_by": ("user", "id"),
        "second_reviewed_by": ("user", "id"),
        "published_heritage_id": ("heritage", "id"),
    },
    SOURCE_TABLE: {
        "submission_id": (SUBMISSION_TABLE, "id"),
    },
}

EXPECTED_V16_INDEXES = {
    "idx_heritage_submission_submitter": {
        "table": SUBMISSION_TABLE,
        "columns": ("submitter_user_id", "id"),
    },
    "idx_heritage_submission_status": {
        "table": SUBMISSION_TABLE,
        "columns": ("status", "id"),
    },
    "idx_heritage_submission_name": {
        "table": SUBMISSION_TABLE,
        "columns": ("name_key",),
    },
    "idx_heritage_submission_active_name": {
        "table": SUBMISSION_TABLE,
        "columns": ("name_key",),
        "unique": True,
        "partial": True,
        "predicate": "status in ('pending', 'initial_passed')",
    },
    "idx_heritage_submission_source_submission": {
        "table": SOURCE_TABLE,
        "columns": ("submission_id", "id"),
    },
}

TABLE_SQL = {
    SUBMISSION_TABLE: """
        CREATE TABLE heritage_submission (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            submitter_user_id INTEGER NOT NULL REFERENCES "user"(id),
            name TEXT NOT NULL,
            name_key TEXT NOT NULL,
            category TEXT NOT NULL,
            region TEXT NOT NULL,
            level TEXT,
            description TEXT NOT NULL,
            history TEXT,
            craft_process TEXT,
            pattern TEXT,
            color TEXT,
            status TEXT NOT NULL DEFAULT 'pending' CHECK (
                status IN ('pending', 'initial_passed', 'approved',
                           'rejected', 'needs_changes', 'withdrawn')
            ),
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            initial_review_result TEXT CHECK (
                initial_review_result IN ('passed', 'rejected', 'needs_changes')
            ),
            initial_reviewed_by INTEGER REFERENCES "user"(id),
            initial_reviewed_at TEXT,
            initial_review_notes TEXT,
            initial_review_evidence_source_ids TEXT NOT NULL DEFAULT '[]',
            second_review_result TEXT CHECK (
                second_review_result IN ('passed', 'rejected', 'needs_changes')
            ),
            second_reviewed_by INTEGER REFERENCES "user"(id),
            second_reviewed_at TEXT,
            second_review_notes TEXT,
            second_review_evidence_source_ids TEXT NOT NULL DEFAULT '[]',
            withdrawn_at TEXT,
            published_heritage_id INTEGER REFERENCES heritage(id)
        )
    """,
    SOURCE_TABLE: """
        CREATE TABLE heritage_submission_source (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            submission_id INTEGER NOT NULL REFERENCES heritage_submission(id),
            title TEXT NOT NULL,
            publisher TEXT NOT NULL,
            url TEXT NOT NULL,
            source_type TEXT NOT NULL CHECK (source_type IN (
                'official_catalog', 'government_document', 'museum',
                'research_institution', 'academic_paper', 'other'
            )),
            accessed_at TEXT NOT NULL,
            notes TEXT NOT NULL,
            created_at TEXT NOT NULL
        )
    """,
}

INDEX_SQL = {
    "idx_heritage_submission_submitter": (
        "CREATE INDEX idx_heritage_submission_submitter "
        "ON heritage_submission(submitter_user_id, id)"
    ),
    "idx_heritage_submission_status": (
        "CREATE INDEX idx_heritage_submission_status "
        "ON heritage_submission(status, id)"
    ),
    "idx_heritage_submission_name": (
        "CREATE INDEX idx_heritage_submission_name "
        "ON heritage_submission(name_key)"
    ),
    "idx_heritage_submission_active_name": (
        "CREATE UNIQUE INDEX idx_heritage_submission_active_name "
        "ON heritage_submission(name_key) "
        "WHERE status IN ('pending', 'initial_passed')"
    ),
    "idx_heritage_submission_source_submission": (
        "CREATE INDEX idx_heritage_submission_source_submission "
        "ON heritage_submission_source(submission_id, id)"
    ),
}

STATUS_ERROR = "error"
STATUS_V15_NOT_READY = "v15_not_ready"
STATUS_V15_READY = "v15_ready"
STATUS_V16_STRUCTURE_INCOMPLETE = "v16_structure_incomplete"
STATUS_V16_CONSTRAINT_MISMATCH = "v16_constraint_mismatch"
STATUS_V16_INDEX_CONFLICT = "v16_index_conflict"
STATUS_V16_READY_RECORDED = "v16_ready_recorded"
STATUS_V16_READY_UNRECORDED = "v16_ready_unrecorded"

STATUS_LABELS = {
    STATUS_ERROR: "数据库读取、完整性或外键检查失败",
    STATUS_V15_NOT_READY: "v15 基础结构未完整就绪，不能升级到 v16",
    STATUS_V15_READY: "严格 v15 已就绪，可升级到 v16",
    STATUS_V16_STRUCTURE_INCOMPLETE: "v16 表、字段、主键或索引不完整/不符合设计",
    STATUS_V16_CONSTRAINT_MISMATCH: "v16 CHECK 约束、外键或数据不符合设计",
    STATUS_V16_INDEX_CONFLICT: "v16 必要索引名称被其他表占用或定义冲突",
    STATUS_V16_READY_RECORDED: "v16 已就绪（有合法 version=16 记录）",
    STATUS_V16_READY_UNRECORDED: "v16 已就绪（无版本记录，例如全新安装）",
}

APPLY_V15_READY_STATUSES = (
    artwork_schema.STATUS_V15_READY_RECORDED,
    artwork_schema.STATUS_V15_READY_UNRECORDED,
)
APPLY_NOOP_STATUSES = (
    STATUS_V16_READY_RECORDED, STATUS_V16_READY_UNRECORDED,
)


def _quote_ident(name):
    return '"' + str(name).replace('"', '""') + '"'


def _table_names(conn):
    return {
        row[0] for row in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' "
            "AND name NOT LIKE 'sqlite_%'")
    }


def _pk_autoincrement_ok(conn, table, rows, expected_columns):
    if len(rows) != len(expected_columns) or not rows:
        return False
    if rows[0][0] != "id" or rows[0][1] != "INTEGER" or rows[0][3] != 1:
        return False
    try:
        sql = admin_schema._table_sql(conn, table)
    except sqlite3.Error:
        return False
    return "autoincrement" in upload_schema.sql_tokens(sql)


def _inspect_v16_objects(conn, tables):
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
    for table in V16_TABLES:
        (info["present"] if table in tables else info["missing"]).append(table)
    owners = admin_schema._index_owners(conn)
    if owners is None:
        info["structure_issues"].append("无法读取索引信息")
        owners = {}
    for name, spec in EXPECTED_V16_INDEXES.items():
        table = spec["table"]
        owner = owners.get(name)
        if owner is None:
            if table in info["present"]:
                info["index_missing"].append(name)
                info["structure_issues"].append("缺少索引 %s" % name)
            continue
        if owner != table:
            info["index_conflicts"].append(
                "索引 %s 被表 %s 占用（索引名称冲突）" % (name, owner))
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
    expected_index_names = set(EXPECTED_V16_INDEXES)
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
        expected_columns = EXPECTED_V16_COLUMNS[table]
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
        if table == SUBMISSION_TABLE:
            if not heritage_schema._has_check_in(
                    sql, "status", SUBMISSION_STATUSES, quoted=True):
                info["constraint_issues"].append(
                    "heritage_submission.status 缺少合法枚举 CHECK 约束")
            for column in ("initial_review_result", "second_review_result"):
                if not heritage_schema._has_check_in(
                        sql, column, REVIEW_RESULTS, quoted=True):
                    info["constraint_issues"].append(
                        "heritage_submission.%s 缺少合法结论 CHECK 约束" % column)
        elif table == SOURCE_TABLE:
            if not heritage_schema._has_check_in(
                    sql, "source_type", SOURCE_TYPES, quoted=True):
                info["constraint_issues"].append(
                    "heritage_submission_source.source_type 缺少合法枚举 CHECK 约束")
        info["constraint_issues"].extend(
            admin_schema._foreign_key_issues_for_table(
                conn, table, EXPECTED_V16_FOREIGN_KEYS.get(table, {})))
        try:
            count = conn.execute(
                "SELECT COUNT(*) FROM %s" % _quote_ident(table)).fetchone()[0]
        except sqlite3.Error:
            info["structure_issues"].append("无法统计表 %s 的记录数" % table)
            count = 0
        info["row_counts"][table] = count
    if SUBMISSION_TABLE in info["present"]:
        placeholders = ", ".join("?" for _ in SUBMISSION_STATUSES)
        try:
            invalid = conn.execute(
                "SELECT COUNT(*) FROM heritage_submission "
                "WHERE status IS NULL OR status NOT IN (%s) "
                "OR (initial_review_result IS NOT NULL AND initial_review_result NOT IN "
                "('passed','rejected','needs_changes')) "
                "OR (second_review_result IS NOT NULL AND second_review_result NOT IN "
                "('passed','rejected','needs_changes'))" % placeholders,
                SUBMISSION_STATUSES).fetchone()[0]
            if invalid:
                info["constraint_issues"].append(
                    "heritage_submission 存在非法状态或审核结论数据")
        except sqlite3.Error:
            info["constraint_issues"].append("无法检查 heritage_submission 数据")
    if SOURCE_TABLE in info["present"]:
        placeholders = ", ".join("?" for _ in SOURCE_TYPES)
        try:
            invalid = conn.execute(
                "SELECT COUNT(*) FROM heritage_submission_source "
                "WHERE source_type IS NULL OR source_type NOT IN (%s)" % placeholders,
                SOURCE_TYPES).fetchone()[0]
            if invalid:
                info["constraint_issues"].append(
                    "heritage_submission_source 存在非法 source_type 数据")
        except sqlite3.Error:
            info["constraint_issues"].append("无法检查 heritage_submission_source 数据")
    return info


def _empty_result(db_path):
    return {
        "db_path": str(db_path),
        "db_exists": True,
        "status": STATUS_ERROR,
        "status_label": "",
        "runtime_ready": False,
        "upgrade_ready": False,
        "base_v15_status": "",
        "base_v15_ready": False,
        "tables": [],
        "version_table": {
            "exists": False, "structure_ok": True, "record_state": "absent",
            "rows": [], "has_future": False, "issues": [],
        },
        "version_rows": [],
        "record_state": "absent",
        "v16_tables_present": [],
        "v16_row_counts": {},
        "structure_issues": [],
        "constraint_issues": [],
        "index_conflicts": [],
        "index_missing": [],
        "index_wrong": [],
        "extra_indexes": [],
        "integrity_ok": False,
        "foreign_key_check_ok": False,
        "issues": [],
    }


def _set_status(result, status, issues=None):
    result["status"] = status
    result["status_label"] = STATUS_LABELS.get(status, status)
    result["issues"] = list(issues) if issues else []
    result["runtime_ready"] = status in (
        STATUS_V15_READY,
        STATUS_V16_READY_RECORDED,
        STATUS_V16_READY_UNRECORDED,
    )
    result["upgrade_ready"] = status == STATUS_V15_READY
    return result


def inspect_connection(conn):
    """只读检查当前连接（可在未提交事务内调用），返回唯一状态。"""
    result = _empty_result("")
    try:
        tables = _table_names(conn)
    except sqlite3.Error:
        return _set_status(result, STATUS_ERROR, ["无法读取数据库结构"])
    result["tables"] = sorted(tables)
    integrity_ok, fk_ok, integrity_issues = admin_schema._integrity_issues(conn)
    result["integrity_ok"] = integrity_ok
    result["foreign_key_check_ok"] = fk_ok
    if not integrity_ok or not fk_ok:
        return _set_status(result, STATUS_ERROR, integrity_issues)

    version_info = heritage_schema._inspect_version_table(conn, tables)
    result["version_table"] = version_info
    result["version_rows"] = version_info["rows"]
    result["record_state"] = version_info["record_state"]
    if not version_info["structure_ok"]:
        return _set_status(
            result, heritage_schema.STATUS_VERSION_TABLE_CORRUPT,
            list(version_info["issues"]) or ["schema_migration 表结构损坏"])
    if version_info["record_state"] == "future":
        return _set_status(
            result, heritage_schema.STATUS_UNSUPPORTED_FUTURE_VERSION,
            list(version_info["issues"]))
    if version_info["record_state"] == "mismatch":
        return _set_status(
            result, heritage_schema.STATUS_RECORD_MISMATCH,
            list(version_info["issues"]) or ["schema_migration 记录与结构不匹配"])

    try:
        base = artwork_schema.inspect_connection(conn)
    except Exception:
        return _set_status(result, STATUS_ERROR, ["无法完成 v15 基础结构检查"])
    result["base_v15_status"] = base.get("status", "")
    result["base_v15_ready"] = bool(
        base.get("runtime_ready")
        and base.get("status") in (
            artwork_schema.STATUS_V15_READY_RECORDED,
            artwork_schema.STATUS_V15_READY_UNRECORDED,
            artwork_schema.STATUS_V15_READY_V16,
        ))
    if base.get("status") in (
            artwork_schema.STATUS_ERROR,
            artwork_schema.STATUS_VERSION_TABLE_CORRUPT,
            artwork_schema.STATUS_UNSUPPORTED_FUTURE_VERSION,
            artwork_schema.STATUS_RECORD_MISMATCH):
        return _set_status(
            result, base["status"],
            list(base.get("issues") or ["v15 基础结构异常"]))
    if not result["base_v15_ready"]:
        issues = list(base.get("issues") or [])
        if not issues:
            issues = ["v15 基础结构未完整就绪（当前状态：%s）" % base.get("status")]
        return _set_status(result, STATUS_V15_NOT_READY, issues)

    v16 = _inspect_v16_objects(conn, tables)
    result["v16_tables_present"] = list(v16["present"])
    result["v16_row_counts"] = dict(v16["row_counts"])
    result["structure_issues"] = list(v16["structure_issues"])
    result["constraint_issues"] = list(v16["constraint_issues"])
    result["index_conflicts"] = list(v16["index_conflicts"])
    result["index_missing"] = list(v16["index_missing"])
    result["index_wrong"] = list(v16["index_wrong"])
    result["extra_indexes"] = list(v16["extra_indexes"])
    if v16["index_conflicts"]:
        return _set_status(result, STATUS_V16_INDEX_CONFLICT, v16["index_conflicts"])

    record_state = version_info["record_state"]
    if not v16["present"]:
        if record_state == "v16":
            return _set_status(
                result, heritage_schema.STATUS_RECORD_MISMATCH,
                ["存在 version=16 版本记录，但缺少 v16 两张投稿表"])
        result["structure_issues"] = []
        result["constraint_issues"] = []
        result["index_missing"] = []
        result["index_wrong"] = []
        return _set_status(result, STATUS_V15_READY)
    if v16["missing"]:
        return _set_status(
            result, STATUS_V16_STRUCTURE_INCOMPLETE,
            ["v16 表不完整，缺少：%s" % "、".join(v16["missing"])]
            + v16["structure_issues"] + v16["constraint_issues"])
    if v16["constraint_issues"]:
        return _set_status(
            result, STATUS_V16_CONSTRAINT_MISMATCH,
            v16["constraint_issues"] + v16["structure_issues"])
    if v16["structure_issues"]:
        return _set_status(
            result, STATUS_V16_STRUCTURE_INCOMPLETE, v16["structure_issues"])
    if record_state == "v16":
        return _set_status(result, STATUS_V16_READY_RECORDED)
    if record_state in ("absent", "empty"):
        return _set_status(result, STATUS_V16_READY_UNRECORDED)
    return _set_status(
        result, heritage_schema.STATUS_RECORD_MISMATCH,
        ["v16 结构已存在，但版本记录为 %s（缺少合法的 version=16 记录）"
         % record_state])


def _readonly_uri(path):
    return Path(path).resolve().as_uri() + "?mode=ro"


def inspect_database(db_path=None):
    """以只读 URI 打开数据库并检查；不会创建或修改数据库文件。"""
    path = Path(db_path) if db_path is not None else Path(config.DB_PATH)
    result = _empty_result(path)
    if not path.is_file():
        result["db_exists"] = False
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


def rollback_protection_issues(conn):
    """v16 回滚保护：存在投稿数据时拒绝回滚。"""
    issues = []
    for table in V16_TABLES:
        try:
            count = conn.execute(
                "SELECT COUNT(*) FROM %s" % _quote_ident(table)).fetchone()[0]
        except sqlite3.Error:
            continue
        if count:
            issues.append("%s 存在 %d 条投稿相关记录" % (table, count))
    return issues


def rollback_dependency_issues(conn):
    """只读检查回滚 v16（DROP 两张新表）会影响的依赖对象。"""
    issues = list(rollback_protection_issues(conn))
    try:
        tables = _table_names(conn)
    except sqlite3.Error:
        return issues + ["无法读取数据库对象列表"]
    expected_index_names = set(EXPECTED_V16_INDEXES)
    for table in V16_TABLES:
        if table not in tables:
            continue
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
    for table in sorted(tables):
        if table in V16_TABLES:
            continue
        try:
            fk_rows = conn.execute(
                "PRAGMA foreign_key_list(%s)" % _quote_ident(table)).fetchall()
        except sqlite3.Error:
            issues.append("无法检查表 %s 的外键" % table)
            continue
        for row in fk_rows:
            if row[2] in V16_TABLES:
                issues.append("表 %s 的外键 %s 引用了 %s" % (table, row[3], row[2]))
    try:
        triggers = conn.execute(
            "SELECT name, tbl_name, sql FROM sqlite_master "
            "WHERE type='trigger' ORDER BY name").fetchall()
    except sqlite3.Error:
        triggers = []
        issues.append("无法读取触发器列表")
    for name, owner, sql in triggers:
        if owner in V16_TABLES:
            issues.append("表 %s 存在触发器 %s" % (owner, name))
            continue
        tokens = set(upload_schema.sql_tokens(sql or ""))
        referenced = [table for table in V16_TABLES if table in tokens]
        if referenced:
            issues.append("触发器 %s 依赖 %s" % (name, "、".join(referenced)))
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
        ok, events = heritage_schema._authorizer_events(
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
            if table_name in V16_TABLES:
                referenced.add(table_name)
        if referenced:
            issues.append("视图 %s 依赖 %s" % (name, "、".join(sorted(referenced))))
    return issues


def format_status(info):
    lines = [
        "=" * 56,
        "S15 v16 用户投稿非遗项目状态（只读）",
        "=" * 56,
        "数据库：%s" % info.get("db_path", ""),
        "数据库文件存在：%s" % ("是" if info.get("db_exists") else "否"),
        "状态：%s（%s）" % (info.get("status"), info.get("status_label") or ""),
        "运行时就绪：%s" % ("是" if info.get("runtime_ready") else "否"),
        "允许升级 v16：%s" % ("是" if info.get("upgrade_ready") else "否"),
        "v15 基础状态：%s（就绪=%s）" % (
            info.get("base_v15_status", ""), info.get("base_v15_ready")),
        "版本表：存在=%s 结构正常=%s 记录状态=%s" % (
            info.get("version_table", {}).get("exists"),
            info.get("version_table", {}).get("structure_ok"),
            info.get("record_state")),
    ]
    rows = info.get("version_rows") or []
    if rows:
        lines.append("版本记录：%s" % "；".join(
            "version=%s name=%s applied_at=%s" % (
                r.get("version"), r.get("name"), r.get("applied_at"))
            for r in rows))
    present = info.get("v16_tables_present") or []
    lines.append("v16 表已存在：%s" % ("、".join(present) if present else "无"))
    counts = info.get("v16_row_counts") or {}
    if counts:
        lines.append("v16 记录数：%s" % "；".join(
            "%s=%s" % (key, value) for key, value in counts.items()))
    issues = info.get("issues") or []
    if issues:
        lines.append("问题：")
        for issue in issues[:10]:
            lines.append("  - %s" % issue)
    return "\n".join(lines)
