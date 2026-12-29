"""S12.6 v15 作品审核字段与审核记录表：结构定义与只读检查。

职责：
1. 定义 v15 对 artwork 表的 4 个新增字段、artwork_review_log 表与 5 个索引的 SQL；
2. 只读检查数据库是否处于严格 v14（可升级）、部分 v15（损坏）或完整 v15 状态；
3. 只读检查回滚 v15 会影响的依赖对象。

安全原则：
- 检查过程绝不创建、修改或修复数据库；
- v15 只允许从严格 v14 升级，不直接支持 v12/v13 跳级；
- 历史 artwork 行只回填 status_changed_at = created_at，不伪造审核人或驳回原因；
- 所有问题描述只包含表名、字段名、索引名等结构信息，不包含用户数据或物理路径。
"""
import os
import sqlite3
from pathlib import Path

from backend import config
from backend.db import admin_schema, heritage_schema, upload_schema

MIGRATION_TABLE = admin_schema.MIGRATION_TABLE
V15_VERSION = heritage_schema.V15_VERSION
V15_NAME = heritage_schema.V15_NAME

ARTWORK_TABLE = "artwork"
REVIEW_LOG_TABLE = "artwork_review_log"
V15_TABLES = (REVIEW_LOG_TABLE,)

# 作品状态集合：第一期实际使用 published/rejected/hidden；pending_review 仅预留。
ARTWORK_STATUSES = ("published", "pending_review", "rejected", "hidden")
REVIEW_ACTIONS = ("approve", "reject", "hide", "restore")
REVIEW_FROM_STATUSES = ARTWORK_STATUSES
REVIEW_TO_STATUSES = ARTWORK_STATUSES

# artwork 在 v15 中的 14 列（10 个既有列 + 4 个新增列）。
EXPECTED_ARTWORK_COLUMNS_V15 = admin_schema.EXPECTED_ARTWORK_COLUMNS_V15
EXPECTED_ARTWORK_FOREIGN_KEYS_V15 = admin_schema.EXPECTED_ARTWORK_FOREIGN_KEYS_V15

# artwork 在 v12/v14 中的 10 列，回滚时用于核对旧结构。
EXPECTED_ARTWORK_COLUMNS_V14 = admin_schema.EXPECTED_BUSINESS_COLUMNS["artwork"]
EXPECTED_ARTWORK_FOREIGN_KEYS_V14 = admin_schema.EXPECTED_BUSINESS_FOREIGN_KEYS["artwork"]

EXPECTED_REVIEW_LOG_COLUMNS = (
    ("id", "INTEGER", 0, 1, None),
    ("artwork_id", "INTEGER", 1, 0, None),
    ("admin_user_id", "INTEGER", 1, 0, None),
    ("action", "TEXT", 1, 0, None),
    ("from_status", "TEXT", 1, 0, None),
    ("to_status", "TEXT", 1, 0, None),
    ("reason", "TEXT", 0, 0, None),
    ("detail_json", "TEXT", 0, 0, None),
    ("created_at", "TEXT", 1, 0, None),
)

# artwork_review_log 只声明 admin_user_id -> user(id)；
# artwork_id 故意不声明外键，作品删除后仍保留审核目标 ID。
EXPECTED_REVIEW_LOG_FOREIGN_KEYS = {
    "admin_user_id": ("user", "id"),
}

EXPECTED_V15_INDEXES = {
    "idx_artwork_status_created": {
        "table": ARTWORK_TABLE,
        "columns": ("status", "created_at"),
    },
    "idx_artwork_owner_status": {
        "table": ARTWORK_TABLE,
        "columns": ("owner_user_id", "status"),
    },
    "idx_artwork_source_status": {
        "table": ARTWORK_TABLE,
        "columns": ("source", "status"),
    },
    "idx_artwork_review_artwork": {
        "table": REVIEW_LOG_TABLE,
        "columns": ("artwork_id", "created_at"),
    },
    "idx_artwork_review_admin": {
        "table": REVIEW_LOG_TABLE,
        "columns": ("admin_user_id", "created_at"),
    },
}

ARTWORK_TABLE_SQL_V14 = """
    CREATE TABLE IF NOT EXISTS artwork (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        title TEXT NOT NULL,
        description TEXT,
        author TEXT,
        cover_file_id INTEGER REFERENCES file_record(id),
        source TEXT NOT NULL,
        generated_image_id INTEGER REFERENCES generated_image(id),
        owner_user_id INTEGER NOT NULL REFERENCES "user"(id),
        status TEXT NOT NULL DEFAULT 'published',
        created_at TEXT NOT NULL
    )
"""

ARTWORK_TABLE_SQL_V15 = """
    CREATE TABLE IF NOT EXISTS artwork (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        title TEXT NOT NULL,
        description TEXT,
        author TEXT,
        cover_file_id INTEGER REFERENCES file_record(id),
        source TEXT NOT NULL,
        generated_image_id INTEGER REFERENCES generated_image(id),
        owner_user_id INTEGER NOT NULL REFERENCES "user"(id),
        status TEXT NOT NULL DEFAULT 'published',
        created_at TEXT NOT NULL,
        review_reason TEXT,
        reviewed_by INTEGER REFERENCES "user"(id),
        reviewed_at TEXT,
        status_changed_at TEXT
    )
"""

REVIEW_LOG_TABLE_SQL = """
    CREATE TABLE IF NOT EXISTS artwork_review_log (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        artwork_id INTEGER NOT NULL,
        admin_user_id INTEGER NOT NULL REFERENCES "user"(id),
        action TEXT NOT NULL CHECK (action IN ('approve', 'reject', 'hide', 'restore')),
        from_status TEXT NOT NULL,
        to_status TEXT NOT NULL,
        reason TEXT,
        detail_json TEXT,
        created_at TEXT NOT NULL
    )
"""

INDEX_SQL = {
    "idx_artwork_status_created": (
        "CREATE INDEX idx_artwork_status_created ON artwork(status, created_at)"
    ),
    "idx_artwork_owner_status": (
        "CREATE INDEX idx_artwork_owner_status ON artwork(owner_user_id, status)"
    ),
    "idx_artwork_source_status": (
        "CREATE INDEX idx_artwork_source_status ON artwork(source, status)"
    ),
    "idx_artwork_review_artwork": (
        "CREATE INDEX idx_artwork_review_artwork "
        "ON artwork_review_log(artwork_id, created_at)"
    ),
    "idx_artwork_review_admin": (
        "CREATE INDEX idx_artwork_review_admin "
        "ON artwork_review_log(admin_user_id, created_at)"
    ),
}

# 迁移时对 artwork 追加的列（顺序与 EXPECTED_ARTWORK_COLUMNS_V15 一致）
ARTWORK_ADD_COLUMN_SQL = (
    "ALTER TABLE artwork ADD COLUMN review_reason TEXT",
    'ALTER TABLE artwork ADD COLUMN reviewed_by INTEGER REFERENCES "user"(id)',
    "ALTER TABLE artwork ADD COLUMN reviewed_at TEXT",
    "ALTER TABLE artwork ADD COLUMN status_changed_at TEXT",
)

# 状态常量：每种状态只表达一个明确结论，不自动修复任何问题。
STATUS_ERROR = "error"
STATUS_UNSUPPORTED_LEGACY = "unsupported_legacy"
STATUS_VERSION_TABLE_CORRUPT = "version_table_corrupt"
STATUS_UNSUPPORTED_FUTURE_VERSION = "unsupported_future_version"
STATUS_RECORD_MISMATCH = "record_mismatch"
STATUS_V14_NOT_READY = "v14_not_ready"
STATUS_V14_READY = "v14_ready"
STATUS_V15_STRUCTURE_INCOMPLETE = "v15_structure_incomplete"
STATUS_V15_CONSTRAINT_MISMATCH = "v15_constraint_mismatch"
STATUS_V15_INDEX_CONFLICT = "v15_index_conflict"
STATUS_V15_READY_RECORDED = "v15_ready_recorded"
STATUS_V15_READY_UNRECORDED = "v15_ready_unrecorded"
# 数据库已升级到 v16 时，v15 作品审核结构仍完整可用；旧 v15 工具不得据此执行跨级回滚。
STATUS_V15_READY_V16 = "v15_ready_v16"

STATUS_LABELS = {
    STATUS_ERROR: "数据库读取、完整性或外键检查失败",
    STATUS_UNSUPPORTED_LEGACY: "缺少 v12/v13 必需业务表，不支持升级",
    STATUS_VERSION_TABLE_CORRUPT: "schema_migration 表结构损坏",
    STATUS_UNSUPPORTED_FUTURE_VERSION: "存在高于 v16 的未知版本记录",
    STATUS_RECORD_MISMATCH: "版本记录与当前结构不匹配",
    STATUS_V14_NOT_READY: "v14 基础结构未完整就绪，不能升级到 v15",
    STATUS_V14_READY: "严格 v14 已就绪，可升级到 v15",
    STATUS_V15_STRUCTURE_INCOMPLETE: "v15 字段、记录表、主键或索引不完整/不符合设计",
    STATUS_V15_CONSTRAINT_MISMATCH: "v15 CHECK 约束、外键或数据不符合设计",
    STATUS_V15_INDEX_CONFLICT: "v15 必要索引名称被其他表占用或定义冲突",
    STATUS_V15_READY_RECORDED: "v15 已就绪（有合法 version=15 记录）",
    STATUS_V15_READY_UNRECORDED: "v15 已就绪（无版本记录，例如全新安装）",
    STATUS_V15_READY_V16: "v15 作品审核结构已就绪（数据库已升级到 v16，禁止旧工具跨级回滚）",
}

# 允许 v15 迁移写入的状态（只有严格 v14 就绪才允许升级）
APPLY_V14_READY_STATUSES = (
    heritage_schema.STATUS_V14_READY_RECORDED,
    heritage_schema.STATUS_V14_READY_UNRECORDED,
)
# 允许视为“已经升级完成”的幂等状态
APPLY_NOOP_STATUSES = (
    STATUS_V15_READY_RECORDED, STATUS_V15_READY_UNRECORDED,
    STATUS_V15_READY_V16,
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


def _inspect_v15_objects(conn, tables):
    """只读检查 artwork 新字段、artwork_review_log、索引、约束与数据。"""
    info = {
        "artwork_columns": [],
        "artwork_present": ARTWORK_TABLE in tables,
        "review_log_present": REVIEW_LOG_TABLE in tables,
        "structure_issues": [],
        "constraint_issues": [],
        "index_conflicts": [],
        "index_missing": [],
        "index_wrong": [],
        "extra_indexes": [],
        "row_counts": {},
        "has_v15_objects": False,
    }
    owners = admin_schema._index_owners(conn)
    if owners is None:
        info["structure_issues"].append("无法读取索引信息")
        owners = {}

    expected_index_names = set(EXPECTED_V15_INDEXES)
    has_new_columns = False
    if info["artwork_present"]:
        try:
            rows = admin_schema._column_rows(conn, ARTWORK_TABLE)
        except sqlite3.Error:
            rows = []
            info["structure_issues"].append("无法读取表 artwork 的结构")
        info["artwork_columns"] = [item[0] for item in rows]
        new_names = {col[0] for col in EXPECTED_ARTWORK_COLUMNS_V15} - {
            col[0] for col in EXPECTED_ARTWORK_COLUMNS_V14}
        has_new_columns = any(name in new_names for name in info["artwork_columns"])
        info["has_v15_objects"] = bool(
            has_new_columns or info["review_log_present"])
    else:
        info["structure_issues"].append("缺少 artwork 表")

    # 索引名称冲突即使表还没建完也要检查
    for name, spec in EXPECTED_V15_INDEXES.items():
        table = spec["table"]
        owner = owners.get(name)
        if owner is None:
            if table in tables:
                info["index_missing"].append(name)
                info["structure_issues"].append("缺少索引 %s" % name)
            continue
        if owner != table:
            issue = "索引 %s 被表 %s 占用（索引名称冲突）" % (name, owner)
            info["index_conflicts"].append(issue)
            info["has_v15_objects"] = True
            continue
        _detail, issues = admin_schema._check_named_index(
            conn, name, table, spec["columns"],
            expected_unique=False, expected_partial=False,
            allowed_origins=("c",), owners=owners)
        if issues:
            info["index_wrong"].append(name)
            for issue in issues:
                if issue not in info["structure_issues"]:
                    info["structure_issues"].append(issue)

    for table in (ARTWORK_TABLE, REVIEW_LOG_TABLE):
        if table not in tables:
            continue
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
                info["has_v15_objects"] = True

    if info["artwork_present"]:
        try:
            rows = admin_schema._column_rows(conn, ARTWORK_TABLE)
        except sqlite3.Error:
            rows = []
        if rows:
            info["structure_issues"].extend(
                admin_schema._column_issues(
                    rows, EXPECTED_ARTWORK_COLUMNS_V15, "artwork "))
            if not _pk_autoincrement_ok(
                    conn, ARTWORK_TABLE, rows, EXPECTED_ARTWORK_COLUMNS_V15):
                info["structure_issues"].append(
                    "artwork 主键应为 id INTEGER PRIMARY KEY AUTOINCREMENT")
        info["constraint_issues"].extend(
            admin_schema._foreign_key_issues_for_table(
                conn, ARTWORK_TABLE, EXPECTED_ARTWORK_FOREIGN_KEYS_V15))
        try:
            count = conn.execute(
                "SELECT COUNT(*) FROM artwork").fetchone()[0]
        except sqlite3.Error:
            info["structure_issues"].append("无法统计表 artwork 的记录数")
            count = 0
        info["row_counts"][ARTWORK_TABLE] = count
        placeholders = ", ".join("?" for _ in ARTWORK_STATUSES)
        try:
            invalid = conn.execute(
                "SELECT COUNT(*) FROM artwork WHERE status IS NULL OR status NOT IN (%s)"
                % placeholders, ARTWORK_STATUSES).fetchone()[0]
            if invalid:
                info["constraint_issues"].append(
                    "artwork 存在非法 status 数据（仅允许 published/pending_review/rejected/hidden）")
        except sqlite3.Error:
            info["constraint_issues"].append("无法检查 artwork 状态数据")

    if info["review_log_present"]:
        try:
            rows = admin_schema._column_rows(conn, REVIEW_LOG_TABLE)
        except sqlite3.Error:
            rows = []
            info["structure_issues"].append("无法读取表 artwork_review_log 的结构")
        if rows:
            info["structure_issues"].extend(
                admin_schema._column_issues(
                    rows, EXPECTED_REVIEW_LOG_COLUMNS, "artwork_review_log "))
            if not _pk_autoincrement_ok(
                    conn, REVIEW_LOG_TABLE, rows, EXPECTED_REVIEW_LOG_COLUMNS):
                info["structure_issues"].append(
                    "artwork_review_log 主键应为 id INTEGER PRIMARY KEY AUTOINCREMENT")
        try:
            sql = admin_schema._table_sql(conn, REVIEW_LOG_TABLE)
        except sqlite3.Error:
            sql = ""
        if not admin_schema._has_check(sql, "action", REVIEW_ACTIONS):
            info["constraint_issues"].append(
                "artwork_review_log.action 缺少合法枚举 CHECK 约束")
        info["constraint_issues"].extend(
            admin_schema._foreign_key_issues_for_table(
                conn, REVIEW_LOG_TABLE, EXPECTED_REVIEW_LOG_FOREIGN_KEYS))
        try:
            count = conn.execute(
                "SELECT COUNT(*) FROM artwork_review_log").fetchone()[0]
        except sqlite3.Error:
            info["structure_issues"].append("无法统计表 artwork_review_log 的记录数")
            count = 0
        info["row_counts"][REVIEW_LOG_TABLE] = count
        action_placeholders = ", ".join("?" for _ in REVIEW_ACTIONS)
        status_placeholders = ", ".join("?" for _ in ARTWORK_STATUSES)
        try:
            invalid = conn.execute(
                "SELECT COUNT(*) FROM artwork_review_log "
                "WHERE action IS NULL OR action NOT IN (%s) "
                "OR from_status IS NULL OR from_status NOT IN (%s) "
                "OR to_status IS NULL OR to_status NOT IN (%s)"
                % (action_placeholders, status_placeholders, status_placeholders),
                REVIEW_ACTIONS + ARTWORK_STATUSES + ARTWORK_STATUSES).fetchone()[0]
            if invalid:
                info["constraint_issues"].append(
                    "artwork_review_log 存在非法动作或状态数据")
        except sqlite3.Error:
            info["constraint_issues"].append("无法检查 artwork_review_log 数据")
    elif has_new_columns:
        info["structure_issues"].append("缺少 artwork_review_log 表")
    return info


def _empty_result(db_path):
    return {
        "db_path": str(db_path),
        "db_exists": True,
        "status": STATUS_ERROR,
        "status_label": "",
        "runtime_ready": False,
        "upgrade_ready": False,
        "base_v14_status": "",
        "base_v14_ready": False,
        "tables": [],
        "version_table": {
            "exists": False, "structure_ok": True, "record_state": "absent",
            "rows": [], "has_future": False, "issues": [],
        },
        "version_rows": [],
        "record_state": "absent",
        "artwork_columns": [],
        "v15_tables_present": [],
        "v15_row_counts": {},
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
        STATUS_V14_READY,
        STATUS_V15_READY_RECORDED,
        STATUS_V15_READY_UNRECORDED,
        STATUS_V15_READY_V16,
    )
    result["upgrade_ready"] = status == STATUS_V14_READY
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
            result, STATUS_VERSION_TABLE_CORRUPT,
            list(version_info["issues"]) or ["schema_migration 表结构损坏"])
    if version_info["record_state"] == "future":
        return _set_status(
            result, STATUS_UNSUPPORTED_FUTURE_VERSION, list(version_info["issues"]))
    if version_info["record_state"] == "mismatch":
        return _set_status(
            result, STATUS_RECORD_MISMATCH,
            list(version_info["issues"]) or ["schema_migration 记录与结构不匹配"])

    try:
        base = heritage_schema.inspect_connection(conn)
    except Exception:
        return _set_status(result, STATUS_ERROR, ["无法完成 v14 基础结构检查"])
    result["base_v14_status"] = base.get("status", "")
    result["base_v14_ready"] = bool(
        base.get("runtime_ready")
        and base.get("status") in (
            heritage_schema.STATUS_V14_READY_RECORDED,
            heritage_schema.STATUS_V14_READY_UNRECORDED,
            heritage_schema.STATUS_V14_READY_V15,
            heritage_schema.STATUS_V14_READY_V16,
        ))
    if base.get("status") in (
            heritage_schema.STATUS_ERROR,
            heritage_schema.STATUS_VERSION_TABLE_CORRUPT,
            heritage_schema.STATUS_UNSUPPORTED_FUTURE_VERSION,
            heritage_schema.STATUS_RECORD_MISMATCH):
        return _set_status(
            result, base["status"],
            list(base.get("issues") or ["v14 基础结构异常"]))
    if not result["base_v14_ready"]:
        issues = list(base.get("issues") or [])
        if not issues:
            issues = ["v14 基础结构未完整就绪（当前状态：%s）" % base.get("status")]
        return _set_status(result, STATUS_V14_NOT_READY, issues)

    v15 = _inspect_v15_objects(conn, tables)
    result["artwork_columns"] = list(v15["artwork_columns"])
    present = []
    if v15["review_log_present"]:
        present.append(REVIEW_LOG_TABLE)
    result["v15_tables_present"] = present
    result["v15_row_counts"] = dict(v15["row_counts"])
    result["structure_issues"] = list(v15["structure_issues"])
    result["constraint_issues"] = list(v15["constraint_issues"])
    result["index_conflicts"] = list(v15["index_conflicts"])
    result["index_missing"] = list(v15["index_missing"])
    result["index_wrong"] = list(v15["index_wrong"])
    result["extra_indexes"] = list(v15["extra_indexes"])

    if v15["index_conflicts"]:
        return _set_status(
            result, STATUS_V15_INDEX_CONFLICT, v15["index_conflicts"])

    record_state = version_info["record_state"]
    if not v15["has_v15_objects"]:
        if record_state in ("v15", "v16"):
            return _set_status(
                result, STATUS_RECORD_MISMATCH,
                ["存在 version=%s 版本记录，但缺少 v15 字段与 artwork_review_log 表"
                 % (15 if record_state == "v15" else 16)])
        # 严格 v14：尚未出现任何 v15 对象，清空“尚缺 v15 字段/索引”的提示。
        result["structure_issues"] = []
        result["constraint_issues"] = []
        result["index_missing"] = []
        result["index_wrong"] = []
        return _set_status(result, STATUS_V14_READY)

    # 已经出现任意 v15 对象：必须完整、约束正确且版本记录匹配。
    if v15["constraint_issues"]:
        issues = v15["constraint_issues"] + v15["structure_issues"]
        return _set_status(result, STATUS_V15_CONSTRAINT_MISMATCH, issues)
    if v15["structure_issues"]:
        return _set_status(
            result, STATUS_V15_STRUCTURE_INCOMPLETE, v15["structure_issues"])
    if record_state == "v16":
        return _set_status(result, STATUS_V15_READY_V16)
    if record_state == "v15":
        return _set_status(result, STATUS_V15_READY_RECORDED)
    if record_state in ("absent", "empty"):
        return _set_status(result, STATUS_V15_READY_UNRECORDED)
    return _set_status(
        result, STATUS_RECORD_MISMATCH,
        ["v15 结构已存在，但版本记录为 %s（缺少合法的 version=15 记录）"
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


def rollback_dependency_issues(conn):
    """只读检查回滚 v15（删除 4 个字段与审核记录表）会影响的依赖对象。

    返回问题描述列表；非空表示无法证明安全回滚，必须拒绝且不删除任何对象。
    """
    issues = []
    try:
        tables = _table_names(conn)
    except sqlite3.Error:
        return ["无法读取数据库对象列表"]

    targets = (ARTWORK_TABLE, REVIEW_LOG_TABLE)
    expected_index_names = set(EXPECTED_V15_INDEXES)

    # 1. artwork / artwork_review_log 上额外的自定义索引
    for table in targets:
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

    # 2. 其他表引用 artwork / artwork_review_log 的外键
    for table in sorted(tables):
        if table in targets:
            continue
        try:
            fk_rows = conn.execute(
                "PRAGMA foreign_key_list(%s)" % _quote_ident(table)).fetchall()
        except sqlite3.Error:
            issues.append("无法检查表 %s 的外键" % table)
            continue
        for row in fk_rows:
            target = row[2]
            if target in targets:
                issues.append("表 %s 的外键 %s 引用了 %s" % (
                    table, row[3], target))

    # 3. 触发器：目标表自身触发器或引用目标表的触发器都保守拒绝
    try:
        triggers = conn.execute(
            "SELECT name, tbl_name, sql FROM sqlite_master "
            "WHERE type='trigger' ORDER BY name").fetchall()
    except sqlite3.Error:
        triggers = []
        issues.append("无法读取触发器列表")
    for name, owner, sql in triggers:
        if owner in targets:
            issues.append("表 %s 存在触发器 %s" % (owner, name))
            continue
        tokens = set(upload_schema.sql_tokens(sql or ""))
        referenced = [table for table in targets if table in tokens]
        if referenced:
            issues.append("触发器 %s 依赖 %s" % (name, "、".join(referenced)))

    # 4. 视图：用 SQLite 真实展开（EXPLAIN + authorizer）检查依赖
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
            if table_name in targets:
                referenced.add(table_name)
        if referenced:
            issues.append("视图 %s 依赖 %s" % (
                name, "、".join(sorted(referenced))))
    return issues


def format_status(info):
    lines = [
        "=" * 56,
        "S12.6 v15 作品审核字段与审核记录表状态（只读）",
        "=" * 56,
        "数据库：%s" % info.get("db_path", ""),
        "数据库文件存在：%s" % ("是" if info.get("db_exists") else "否"),
        "状态：%s（%s）" % (info.get("status"), info.get("status_label") or ""),
        "运行时就绪：%s" % ("是" if info.get("runtime_ready") else "否"),
        "允许升级 v15：%s" % ("是" if info.get("upgrade_ready") else "否"),
        "v14 基础状态：%s（就绪=%s）" % (
            info.get("base_v14_status", ""), info.get("base_v14_ready")),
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
    columns = info.get("artwork_columns") or []
    lines.append("artwork 字段数：%s" % len(columns))
    present = info.get("v15_tables_present") or []
    lines.append("v15 表已存在：%s" % ("、".join(present) if present else "无"))
    counts = info.get("v15_row_counts") or {}
    if counts:
        lines.append("v15 记录数：%s" % "；".join(
            "%s=%s" % (key, value) for key, value in counts.items()))
    issues = info.get("issues") or []
    if issues:
        lines.append("问题：")
        for issue in issues[:10]:
            lines.append("  - %s" % issue)
    return "\n".join(lines)
