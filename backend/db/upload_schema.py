"""upload_record 表结构统一检查（S12.1.1 / S12.1.2）。

为什么需要这个模块：
- 旧实现只看“表名存在 + 索引名存在”，导致只有 3 个字段的残缺表也会被误判为
  “迁移已完成、上传可用”；
- 迁移脚本需要“完整检查”（字段、类型、非空、主键、唯一约束、外键、索引、版本记录）；
- 上传接口运行时只需要“轻量检查”（表存在 + 字段定义正确），避免每次上传都扫描全库。

S12.1.2 补充：
- 即使 upload_record 表还不存在，也会扫描 sqlite_master，检查两个必要索引名称
  是否已经被其它业务表占用（SQLite 中索引名称在同一个库内必须唯一）；
- 发现“索引名称属于其他表”时明确报告冲突，不再把它当作“缺少索引”静默跳过。

本模块只读取 SQLite 元数据（PRAGMA / sqlite_master），不读取业务数据内容，
返回的问题描述只包含表名、字段名、索引名等结构信息，不包含用户数据或文件路径。
"""
import re
import sqlite3

TABLE_NAME = "upload_record"
MIGRATION_TABLE = "schema_migration"
MIGRATION_VERSION = 12
MIGRATION_NAME = "s12_upload_record"

# 期望字段：(字段名, 类型, NOT NULL, 主键序号, 默认值)
# 与 backend/db/init_db.py 中 S12_TABLE_STATEMENTS 的真实建表定义保持一致。
EXPECTED_COLUMNS = (
    ("id", "INTEGER", 0, 1, None),
    ("file_id", "INTEGER", 1, 0, None),
    ("owner_user_id", "INTEGER", 1, 0, None),
    ("status", "TEXT", 1, 0, "'temporary'"),
    ("created_at", "TEXT", 1, 0, None),
    ("expires_at", "TEXT", 1, 0, None),
    ("updated_at", "TEXT", 1, 0, None),
)
EXPECTED_COLUMN_NAMES = tuple(item[0] for item in EXPECTED_COLUMNS)
EXPECTED_FOREIGN_KEYS = {
    "file_id": ("file_record", "id"),
    "owner_user_id": ("user", "id"),
}
EXPECTED_UNIQUE_COLUMNS = ("file_id",)
EXPECTED_INDEXES = {
    "idx_upload_record_owner_status": ("owner_user_id", "status"),
    "idx_upload_record_status_expires": ("status", "expires_at"),
}

STATUS_NOT_MIGRATED = "not_migrated"
STATUS_READY = "ready"
STATUS_MISSING_INDEXES = "missing_indexes"
STATUS_INCOMPLETE_TABLE = "incomplete_table"
STATUS_CONSTRAINT_ERROR = "constraint_error"
STATUS_RECORD_MISMATCH = "record_mismatch"
# S12.1.2 新增：必要索引名称已被其它表占用（索引名称在同一个 SQLite 库内必须唯一）
STATUS_INDEX_CONFLICT = "index_conflict"

STATUS_LABELS = {
    STATUS_NOT_MIGRATED: "未迁移（缺少 upload_record 表）",
    STATUS_READY: "结构完整且可用",
    STATUS_MISSING_INDEXES: "缺少必要索引或索引定义不一致",
    STATUS_INCOMPLETE_TABLE: "表结构不完整（字段/类型/非空/主键/默认值不符合设计）",
    STATUS_CONSTRAINT_ERROR: "外键或唯一约束异常",
    STATUS_RECORD_MISMATCH: "迁移记录与实际结构不一致",
    STATUS_INDEX_CONFLICT: "必要索引名称已被其它表占用（索引名称冲突）",
}


def sql_token_details(sql):
    """把 SQL 拆成 (规范化 token, 类型) 列表。

    类型区分 word（未引用关键字/标识符）、quoted_identifier（双引号/反引号/
    方括号引用标识符）、string（单引号字符串字面量）、number 与 symbol。
    token 文本规则与 sql_tokens 保持一致：关键字/标识符小写，字符串字面量
    保留大小写、内部空格与转义单引号，注释与空白跳过。
    """
    text = str(sql or "")
    tokens = []
    i = 0
    n = len(text)
    while i < n:
        ch = text[i]
        if ch.isspace():
            i += 1
            continue
        if ch == "-" and i + 1 < n and text[i + 1] == "-":
            i += 2
            while i < n and text[i] not in "\r\n":
                i += 1
            continue
        if ch == "/" and i + 1 < n and text[i + 1] == "*":
            i += 2
            while i + 1 < n and not (text[i] == "*" and text[i + 1] == "/"):
                i += 1
            i = min(n, i + 2)
            continue
        if ch == "'":
            start = i
            i += 1
            while i < n:
                if text[i] == "'":
                    if i + 1 < n and text[i + 1] == "'":
                        i += 2
                        continue
                    i += 1
                    break
                i += 1
            tokens.append((text[start:i], "string"))
            continue
        if ch in ('"', "`", "["):
            close = "]" if ch == "[" else ch
            i += 1
            content = []
            while i < n:
                if text[i] == close:
                    if close != "]" and i + 1 < n and text[i + 1] == close:
                        content.append(close)
                        i += 2
                        continue
                    i += 1
                    break
                content.append(text[i])
                i += 1
            value = "".join(content)
            if re.match(r"^[A-Za-z_][A-Za-z0-9_]*$", value):
                tokens.append((value.lower(), "quoted_identifier"))
            else:
                tokens.append(('"' + value.replace('"', '""') + '"', "quoted_identifier"))
            continue
        if ch.isdigit():
            start = i
            i += 1
            while i < n and (text[i].isalnum() or text[i] == "."):
                i += 1
            tokens.append((text[start:i].lower(), "number"))
            continue
        if ch.isalpha() or ch in ("_", "$"):
            start = i
            i += 1
            while i < n and (text[i].isalnum() or text[i] in ("_", "$")):
                i += 1
            tokens.append((text[start:i].lower(), "word"))
            continue
        tokens.append((ch, "symbol"))
        i += 1
    return tokens


def sql_tokens(sql):
    """把 SQL 拆成规范化 token 列表：关键字/标识符小写，字符串字面量原样保留。

    跳过空白与注释；保留单引号字符串内部大小写、空格与转义单引号；
    双引号/反引号/方括号标识符去掉引用并按 SQLite 规则小写，便于兼容合法引用写法。
    """
    return [token for token, _kind in sql_token_details(sql)]


def normalize_sql(sql):
    return " ".join(sql_tokens(sql))


def _strip_outer_parens(text):
    """去掉默认值最外层成对括号，保留字符串字面量内部内容。"""
    while len(text) >= 2 and text[0] == "(" and text[-1] == ")":
        depth = 0
        in_string = False
        i = 0
        closes_early = False
        while i < len(text):
            ch = text[i]
            if in_string:
                if ch == "'":
                    if i + 1 < len(text) and text[i + 1] == "'":
                        i += 2
                        continue
                    in_string = False
                i += 1
                continue
            if ch == "'":
                in_string = True
            elif ch == "(":
                depth += 1
            elif ch == ")":
                depth -= 1
                if depth == 0 and i != len(text) - 1:
                    closes_early = True
                    break
            i += 1
        if closes_early or depth != 0:
            break
        text = text[1:-1].strip()
    return text


def normalize_default(value):
    text = normalize_sql(value)
    if not text:
        return ""
    return _strip_outer_parens(text)


def _normalize_default(value):
    return normalize_default(value)


def _table_names(conn):
    return {row[0] for row in conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'")}


def table_exists(conn):
    """upload_record 表是否存在。"""
    row = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",
        (TABLE_NAME,)).fetchone()
    return row is not None


def _column_rows(conn):
    return conn.execute("PRAGMA table_info(%s)" % TABLE_NAME).fetchall()


def _record_info(conn, tables=None):
    """读取 version=12 迁移记录（是否存在、记录名称是否正确）。"""
    tables = _table_names(conn) if tables is None else tables
    if MIGRATION_TABLE not in tables:
        return {"present": False, "name": None}
    try:
        row = conn.execute(
            "SELECT version, name FROM %s WHERE version = ?" % MIGRATION_TABLE,
            (MIGRATION_VERSION,)).fetchone()
    except sqlite3.Error:
        return {"present": False, "name": None}
    if row is None:
        return {"present": False, "name": None}
    return {"present": True, "name": row[1]}


def _record_present(conn, tables=None):
    return _record_info(conn, tables)["present"]


def runtime_ready(conn):
    """运行时轻量检查：表存在，且必要字段的名称/类型/非空/主键/默认值正确。

    只做一次 PRAGMA table_info，不检查外键、唯一约束和索引（这些由迁移完整检查负责）。
    每次上传前调用，避免残缺表导致写入 500 或错误数据。
    """
    try:
        if not table_exists(conn):
            return False
        rows = _column_rows(conn)
    except sqlite3.Error:
        return False
    by_name = {row[1]: row for row in rows}
    for name, ctype, notnull, pk, default in EXPECTED_COLUMNS:
        row = by_name.get(name)
        if row is None:
            return False
        if str(row[2] or "").upper() != ctype:
            return False
        if int(row[3] or 0) != notnull:
            return False
        if int(row[5] or 0) != pk:
            return False
        if _normalize_default(row[4]) != _normalize_default(default):
            return False
    return True


def _column_issues(rows):
    """检查字段、类型、非空、主键与默认值，返回 (issues, missing, extra, pk_ok)。"""
    issues = []
    missing = []
    extra = []
    by_name = {row[1]: row for row in rows}
    expected_names = set(EXPECTED_COLUMN_NAMES)
    for name in EXPECTED_COLUMN_NAMES:
        if name not in by_name:
            missing.append(name)
            issues.append("缺少字段 %s" % name)
    for name in by_name:
        if name not in expected_names:
            extra.append(name)
    for name, ctype, notnull, pk, default in EXPECTED_COLUMNS:
        row = by_name.get(name)
        if row is None:
            continue
        if str(row[2] or "").upper() != ctype:
            issues.append("字段 %s 类型应为 %s" % (name, ctype))
        if int(row[3] or 0) != notnull:
            issues.append("字段 %s 的 NOT NULL 约束不正确" % name)
        if int(row[5] or 0) != pk:
            issues.append("字段 %s 的主键定义不正确" % name)
        if _normalize_default(row[4]) != _normalize_default(default):
            issues.append("字段 %s 的默认值不符合设计" % name)
    pk_columns = [row[1] for row in rows if int(row[5] or 0) > 0]
    pk_ok = pk_columns == ["id"]
    if not pk_ok and "id" in by_name:
        issues.append("主键应为 id")
    return issues, missing, extra, pk_ok


def _foreign_key_issues(conn):
    """检查外键定义与现有数据是否违反外键约束。"""
    issues = []
    try:
        rows = conn.execute("PRAGMA foreign_key_list(%s)" % TABLE_NAME).fetchall()
    except sqlite3.Error:
        return False, False, ["无法读取外键信息"]
    actual = {}
    for row in rows:
        # PRAGMA foreign_key_list 列：id, seq, table, from, to, on_update, on_delete, match
        actual[row[3]] = (row[2], row[4])
    for column, expected in EXPECTED_FOREIGN_KEYS.items():
        if column not in actual:
            issues.append("缺少外键 %s -> %s(%s)" % (column, expected[0], expected[1]))
        elif actual[column] != expected:
            issues.append("外键 %s 指向 %s(%s)，应为 %s(%s)" % (
                column, actual[column][0], actual[column][1], expected[0], expected[1]))
    for column in actual:
        if column not in EXPECTED_FOREIGN_KEYS:
            issues.append("存在非预期外键字段 %s" % column)
    fks_ok = not issues
    check_ok = True
    try:
        violations = conn.execute("PRAGMA foreign_key_check(%s)" % TABLE_NAME).fetchall()
        if violations:
            check_ok = False
            issues.append("存在违反外键约束的记录")
    except sqlite3.Error:
        check_ok = False
        issues.append("无法完成外键数据检查")
    return fks_ok, check_ok, issues


def _unique_ok(conn):
    """file_id 是否有唯一约束（UNIQUE 约束自动索引或唯一索引均可）。"""
    try:
        indexes = conn.execute("PRAGMA index_list(%s)" % TABLE_NAME).fetchall()
    except sqlite3.Error:
        return False
    for row in indexes:
        # PRAGMA index_list 列：seq, name, unique, origin, partial
        name = row[1]
        if int(row[2] or 0) != 1:
            continue
        if len(row) > 4 and int(row[4] or 0) != 0:
            continue
        try:
            cols = tuple(info[2] for info in conn.execute(
                "PRAGMA index_info(%s)" % _quote_ident(name)).fetchall())
        except sqlite3.Error:
            continue
        if cols == EXPECTED_UNIQUE_COLUMNS:
            return True
    return False


def _quote_ident(name):
    return '"' + str(name).replace('"', '""') + '"'


def _all_index_owners(conn):
    """读取全库索引名称 -> 所属表名；读取失败返回 None。"""
    try:
        return {row[0]: row[1] for row in conn.execute(
            "SELECT name, tbl_name FROM sqlite_master WHERE type='index'").fetchall()}
    except sqlite3.Error:
        return None


def _conflicting_indexes(ownership):
    """返回被其它表占用的必要索引：[(索引名, 实际所属表名), ...]。"""
    if not ownership:
        return []
    conflicts = []
    for name in EXPECTED_INDEXES:
        owner = ownership.get(name)
        if owner is not None and owner != TABLE_NAME:
            conflicts.append((name, owner))
    return conflicts


def _index_issues(conn, ownership=None):
    """检查两个必要索引是否存在、所属表正确、字段与顺序正确。

    返回 (missing, wrong, issues, conflicts)；
    conflicts 是“索引名称被其它表占用”的索引名列表。
    """
    issues = []
    missing = []
    wrong = []
    conflicts = []
    if ownership is None:
        ownership = _all_index_owners(conn)
    if ownership is None:
        return list(EXPECTED_INDEXES.keys()), list(EXPECTED_INDEXES.keys()), ["无法读取索引信息"], []
    for name, expected_cols in EXPECTED_INDEXES.items():
        if name not in ownership:
            missing.append(name)
            issues.append("缺少索引 %s" % name)
            continue
        if ownership[name] != TABLE_NAME:
            missing.append(name)
            wrong.append(name)
            conflicts.append(name)
            issues.append("索引 %s 已被表 %s 占用（索引名称冲突）" % (name, ownership[name]))
            continue
        try:
            cols = tuple(info[2] for info in conn.execute(
                "PRAGMA index_info(%s)" % _quote_ident(name)).fetchall())
        except sqlite3.Error:
            cols = ()
        if cols != expected_cols:
            wrong.append(name)
            issues.append("索引 %s 字段顺序应为 (%s)" % (name, ", ".join(expected_cols)))
    return missing, wrong, issues, conflicts


def inspect_connection(conn):
    """完整结构检查（迁移/状态/就绪检查使用），只读取结构元数据。

    注意：本函数只使用传入的 conn，不新建连接；
    因此在事务中调用时，可以看到同一连接尚未提交的建表/建索引结果。
    """
    result = {
        "table_exists": False,
        "columns": [],
        "missing_columns": [],
        "extra_columns": [],
        "column_issues": [],
        "primary_key_ok": False,
        "unique_ok": False,
        "foreign_keys_ok": False,
        "foreign_key_check_ok": False,
        "missing_indexes": list(EXPECTED_INDEXES.keys()),
        "wrong_indexes": [],
        "index_issues": [],
        "conflicting_indexes": [],
        "record_present": False,
        "record_name_ok": False,
        "record_mismatch": False,
        "schema_ok": False,
        "ready": False,
        "status": STATUS_NOT_MIGRATED,
        "issues": [],
    }
    try:
        tables = _table_names(conn)
    except sqlite3.Error:
        result["issues"] = ["无法读取数据库结构"]
        return result
    record = _record_info(conn, tables)
    result["record_present"] = record["present"]
    result["record_name_ok"] = bool(record["present"] and record["name"] == MIGRATION_NAME)
    result["table_exists"] = TABLE_NAME in tables
    # S12.1.2：无论 upload_record 是否存在，都先检查必要索引名称是否被其它表占用
    ownership = _all_index_owners(conn)
    conflicts = _conflicting_indexes(ownership)
    conflict_issues = [
        "索引 %s 已被表 %s 占用（索引名称冲突）" % (name, owner)
        for name, owner in conflicts
    ]

    if not result["table_exists"]:
        issues = ["缺少 upload_record 表"] + conflict_issues
        result["conflicting_indexes"] = [name for name, _owner in conflicts]
        if conflicts:
            result["wrong_indexes"] = [name for name, _owner in conflicts]
            result["index_issues"] = list(conflict_issues)
        if result["record_present"]:
            result["status"] = STATUS_RECORD_MISMATCH
            result["record_mismatch"] = True
            issues.append("存在迁移版本记录 version=12，但缺少 upload_record 表")
        elif conflicts:
            # 索引名称已被其他表占用：必须明确报告冲突并阻止迁移
            result["status"] = STATUS_INDEX_CONFLICT
        else:
            result["status"] = STATUS_NOT_MIGRATED
        if result["record_present"] and not result["record_name_ok"]:
            issues.append("迁移版本记录 version=12 的名称不符合设计")
        result["issues"] = issues
        return result

    try:
        rows = _column_rows(conn)
    except sqlite3.Error:
        result["status"] = STATUS_INCOMPLETE_TABLE
        result["issues"] = ["无法读取 upload_record 表结构"]
        return result
    result["columns"] = [row[1] for row in rows]
    col_issues, missing_cols, extra_cols, pk_ok = _column_issues(rows)
    result["missing_columns"] = missing_cols
    result["extra_columns"] = extra_cols
    result["column_issues"] = col_issues
    result["primary_key_ok"] = pk_ok
    result["unique_ok"] = _unique_ok(conn)
    fks_ok, fk_check_ok, fk_issues = _foreign_key_issues(conn)
    result["foreign_keys_ok"] = fks_ok
    result["foreign_key_check_ok"] = fk_check_ok
    missing_idx, wrong_idx, idx_issues, idx_conflicts = _index_issues(conn, ownership)
    result["missing_indexes"] = missing_idx
    result["wrong_indexes"] = wrong_idx
    result["index_issues"] = idx_issues
    result["conflicting_indexes"] = idx_conflicts

    constraint_issues = list(fk_issues)
    if not result["unique_ok"]:
        constraint_issues.append("缺少 file_id 唯一约束")
    issues = list(col_issues)
    if not pk_ok and "主键应为 id" not in issues:
        issues.append("主键应为 id")
    issues.extend(constraint_issues)
    issues.extend(idx_issues)

    if col_issues or not pk_ok:
        status = STATUS_INCOMPLETE_TABLE
    elif not result["unique_ok"] or not fks_ok or not fk_check_ok:
        status = STATUS_CONSTRAINT_ERROR
    elif idx_issues:
        status = STATUS_MISSING_INDEXES
    else:
        status = STATUS_READY
    if result["record_present"] and not result["record_name_ok"]:
        issues.append("迁移版本记录 version=12 的名称不符合设计")
        result["record_mismatch"] = True
        if status == STATUS_READY:
            status = STATUS_RECORD_MISMATCH
    result["status"] = status
    result["schema_ok"] = status == STATUS_READY
    result["ready"] = result["schema_ok"]
    if result["record_present"] and not result["schema_ok"]:
        result["record_mismatch"] = True
        if "迁移版本记录已存在，但实际结构未达到 version=12 要求" not in issues:
            issues.append("迁移版本记录已存在，但实际结构未达到 version=12 要求")
    result["issues"] = issues
    return result
