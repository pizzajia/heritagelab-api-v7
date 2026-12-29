"""S12.4 v13 数据库迁移：user.role、admin_audit_log、3 个索引与版本记录。

安全设计：
- --status 只读；
- 迁移/补索引/回滚前先创建并校验独立备份，绝不覆盖已有备份；
- 写操作使用单连接 BEGIN IMMEDIATE 显式事务，事务内重新检查状态与版本记录，
  提交前完成结构/数据/版本记录校验，失败整体回滚；
- 不在程序启动时自动执行；默认数据库路径只用于状态检查，写操作必须显式传 --db。

命令行：
    .\\.venv\\Scripts\\python.exe -B -m backend.db.migrate_v13 --db <副本.db> --status
    .\\.venv\\Scripts\\python.exe -B -m backend.db.migrate_v13 --db <副本.db> --apply
    .\\.venv\\Scripts\\python.exe -B -m backend.db.migrate_v13 --db <副本.db> --rollback
"""
import argparse
import base64
import hashlib
import json
import os
import sqlite3
import sys
from datetime import datetime
from pathlib import Path

from backend import config
from backend.db import admin_schema, database, migrate_s12, upload_schema
from backend.utils import time_utils

VERSION = admin_schema.V13_VERSION
NAME = admin_schema.V13_NAME
AUDIT_TABLE = admin_schema.AUDIT_TABLE
USER_TABLE = admin_schema.USER_TABLE
INDEX_NAMES = tuple(admin_schema.EXPECTED_AUDIT_INDEXES.keys())

ALTER_ROLE_SQL = (
    'ALTER TABLE "user" ADD COLUMN role TEXT NOT NULL DEFAULT \'user\' '
    "CHECK (role IN ('user', 'admin'))"
)
CREATE_AUDIT_TABLE_SQL = """
    CREATE TABLE admin_audit_log (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        admin_user_id INTEGER NOT NULL REFERENCES "user"(id),
        action_type TEXT NOT NULL,
        target_type TEXT NOT NULL,
        target_id TEXT,
        reason TEXT,
        result TEXT NOT NULL CHECK (result IN ('success', 'failed')),
        request_id TEXT,
        detail_json TEXT,
        created_at TEXT NOT NULL
    )
    """
CREATE_VERSION_TABLE_SQL = (
    "CREATE TABLE schema_migration ("
    "version INTEGER PRIMARY KEY, name TEXT NOT NULL, applied_at TEXT NOT NULL)"
)
INSERT_VERSION_SQL = (
    "INSERT INTO schema_migration (version, name, applied_at) VALUES (?, ?, ?)"
)
INDEX_SQL = {
    name: "CREATE INDEX %s ON admin_audit_log(%s)" % (
        name, ", ".join(cols))
    for name, cols in admin_schema.EXPECTED_AUDIT_INDEXES.items()
}
BACKUP_PREFIXES = {
    "pre_migration": "app_v13_pre_",
    "index_repair": "app_v13_index_repair_",
    "pre_rollback": "app_v13_pre_rollback_",
}
OLD_BUSINESS_TABLES = (
    "user", "user_session", "file_record", "upload_record", "artwork",
    "generated_image", "ai_usage_log", "chat_session", "chat_message", "heritage",
)
USER_V12_COLUMNS = (
    "id", "username", "password_hash", "password_salt", "hash_iterations",
    "nickname", "status", "created_at",
)


class MigrationError(Exception):
    """v13 迁移无法安全执行（状态不允许、备份失败、校验失败等）。"""


def _resolve(db_path):
    return Path(db_path) if db_path is not None else Path(config.DB_PATH)


def _ensure_file(path):
    resolved = Path(path).resolve()
    if not resolved.exists():
        raise MigrationError("数据库文件不存在：%s" % path)
    if not resolved.is_file():
        raise MigrationError("数据库路径不是有效文件：%s" % path)
    return resolved


def _same_path(first, second):
    try:
        return os.path.normcase(str(Path(first).resolve())) == \
            os.path.normcase(str(Path(second).resolve()))
    except OSError:
        return False


def _require_write_target(db_path):
    """写操作必须显式指定数据库路径，禁止默认回退到正式数据库。"""
    if db_path is None or not str(db_path).strip():
        raise MigrationError(
            "写操作必须显式指定数据库路径（--db）；未指定时拒绝执行，"
            "不创建备份、不打开写连接、不执行 DDL")
    return _ensure_file(Path(db_path))


def _is_formal_target(path):
    """判断目标是否为正式数据库（真实路径、大小写、符号链接、硬链接别名）。"""
    formal = Path(config.DB_PATH)
    try:
        if os.path.normcase(str(Path(path).resolve())) == \
                os.path.normcase(str(formal.resolve())):
            return True
    except OSError:
        pass
    try:
        if Path(path).exists() and formal.exists():
            if os.path.samefile(str(path), str(formal)):
                return True
            first = os.stat(str(path))
            second = os.stat(str(formal))
            if first.st_dev == second.st_dev and first.st_ino != 0 and \
                    first.st_ino == second.st_ino:
                return True
    except OSError:
        pass
    return False


def _check_formal_write_confirmation(path, confirm_formal_db):
    """正式数据库写入必须提供当前文件 SHA256 作为额外显式确认。"""
    if not _is_formal_target(path):
        return False
    try:
        expected = _file_sha256(path)
    except OSError:
        raise MigrationError("无法读取正式数据库以校验确认信息")
    provided = str(confirm_formal_db or "").strip().lower()
    if provided != expected:
        raise MigrationError(
            "写操作目标是正式数据库：必须额外显式提供 --confirm-formal-db "
            "<当前正式库 SHA256> 确认；已拒绝且未创建备份、未修改数据库")
    return True


def _open_readonly(source_path):
    try:
        return migrate_s12._open_readonly(Path(source_path).resolve())
    except migrate_s12.MigrationError as exc:
        raise MigrationError(str(exc))


def _quote_ident(name):
    return '"' + str(name).replace('"', '""') + '"'


def _user_tables(conn):
    return sorted(row[0] for row in conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"))


def _canonical_value(value):
    if isinstance(value, bytes):
        return {"__bytes__": base64.b64encode(value).decode("ascii")}
    return value


def _rows_digest(conn, table, columns=None):
    digest = hashlib.sha256()
    if columns is None:
        columns = [row[1] for row in conn.execute(
            "PRAGMA table_info(%s)" % _quote_ident(table)).fetchall()]
    digest.update(json.dumps(list(columns), ensure_ascii=False).encode("utf-8"))
    try:
        rows = conn.execute("SELECT * FROM %s" % _quote_ident(table)).fetchall()
    except sqlite3.Error:
        raise MigrationError("无法读取表 %s 的数据" % table)
    normalized = []
    for row in rows:
        if columns is not None and len(row) != len(columns):
            # 指定列时单独查询，避免依赖 SELECT * 的列数
            continue
        normalized.append(tuple(_canonical_value(v) for v in row))
    if columns is not None and len(columns) != len(
            [row[1] for row in conn.execute(
                "PRAGMA table_info(%s)" % _quote_ident(table)).fetchall()]):
        col_sql = ", ".join(_quote_ident(c) for c in columns)
        rows = conn.execute(
            "SELECT %s FROM %s" % (col_sql, _quote_ident(table))).fetchall()
        normalized = [tuple(_canonical_value(v) for v in row) for row in rows]
    normalized.sort(key=lambda item: repr(item))
    digest.update(json.dumps(normalized, ensure_ascii=False, sort_keys=True,
                             default=str).encode("utf-8"))
    return digest.hexdigest()


def _schema_digest(conn):
    rows = conn.execute(
        "SELECT type, name, tbl_name, sql FROM sqlite_master "
        "WHERE name NOT LIKE 'sqlite_%' ORDER BY type, name").fetchall()
    normalized = []
    for row in rows:
        sql = " ".join(str(row[3] or "").lower().split())
        normalized.append([row[0], row[1], row[2], sql])
    return hashlib.sha256(json.dumps(
        normalized, ensure_ascii=False, sort_keys=True).encode("utf-8")).hexdigest()


def _snapshot_info(conn):
    tables = _user_tables(conn)
    counts = {}
    data_digest = hashlib.sha256()
    for table in tables:
        counts[table] = conn.execute(
            "SELECT COUNT(*) FROM %s" % _quote_ident(table)).fetchone()[0]
        data_digest.update(table.encode("utf-8"))
        data_digest.update(_rows_digest(conn, table).encode("ascii"))
    schema_digest = _schema_digest(conn)
    old_digest = hashlib.sha256()
    for table in OLD_BUSINESS_TABLES:
        if table not in tables:
            continue
        if table == "user":
            old_digest.update(_rows_digest(conn, "user", USER_V12_COLUMNS).encode("ascii"))
        else:
            old_digest.update(_rows_digest(conn, table).encode("ascii"))
    return {
        "tables": tables,
        "counts": counts,
        "schema_digest": schema_digest,
        "data_digest": data_digest.hexdigest(),
        "old_business_digest": old_digest.hexdigest(),
        "full_digest": hashlib.sha256(
            (schema_digest + ":" + data_digest.hexdigest()).encode("ascii")).hexdigest(),
    }


def _old_business_digest(conn):
    digest = hashlib.sha256()
    tables = set(_user_tables(conn))
    for table in OLD_BUSINESS_TABLES:
        if table not in tables:
            raise MigrationError("缺少旧业务表 %s" % table)
        if table == "user":
            digest.update(_rows_digest(conn, "user", USER_V12_COLUMNS).encode("ascii"))
        else:
            digest.update(_rows_digest(conn, table).encode("ascii"))
    return digest.hexdigest()


def _file_sha256(path):
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _copy_backup(src, dst):
    migrate_s12._copy_backup(src, dst)


def _cleanup_failed_backup(target):
    if target is None:
        return
    try:
        target.unlink()
    except OSError:
        pass


def _validate_backup_database(dst, source_snapshot, expected_status, kind):
    check = dst.execute("PRAGMA integrity_check").fetchone()[0]
    if check != "ok":
        raise MigrationError("备份校验失败：完整性检查未通过")
    if dst.execute("PRAGMA foreign_key_check").fetchall():
        raise MigrationError("备份校验失败：外键检查未通过")
    backup_snapshot = _snapshot_info(dst)
    if backup_snapshot["full_digest"] != source_snapshot["full_digest"]:
        raise MigrationError("备份校验失败：备份与源库结构或数据不一致")
    if backup_snapshot["counts"] != source_snapshot["counts"]:
        raise MigrationError("备份校验失败：备份记录数量与源库不一致")
    backup_state = admin_schema.inspect_connection(dst)
    if backup_state["status"] != expected_status:
        raise MigrationError("备份校验失败：备份结构状态与源库不一致")
    if kind == "pre_migration":
        if backup_state["base_structure"] != "v12":
            raise MigrationError("备份校验失败：v12 迁移备份不是 v12 结构")
        if backup_state["audit_table_exists"]:
            raise MigrationError("备份校验失败：v12 迁移备份不应包含 admin_audit_log")
    elif kind == "index_repair":
        if backup_state["base_structure"] != "v13":
            raise MigrationError("备份校验失败：缺索引修复备份不是 v13 结构")
    elif kind == "pre_rollback":
        if backup_state["status"] != admin_schema.STATUS_READY_RECORDED:
            raise MigrationError("备份校验失败：回滚备份不是合法 ready_recorded")
        if _count_admins(dst) != 0 or _count_audit_rows(dst) != 0:
            raise MigrationError("备份校验失败：回滚前存在管理员或审计记录")
    return backup_snapshot


def backup_database(db_path=None, backup_dir=None, kind="pre_migration"):
    """按操作来源创建并校验独立备份；源库只读，绝不覆盖已有文件。"""
    if kind not in BACKUP_PREFIXES:
        raise MigrationError("未知备份类型")
    source_path = _require_write_target(db_path)
    src = _open_readonly(source_path)
    try:
        try:
            src.execute("BEGIN")
        except sqlite3.Error:
            raise MigrationError("无法读取源数据库快照")
        try:
            source_state = admin_schema.inspect_connection(src)
            allowed = {
                "pre_migration": admin_schema.APPLY_V12_STATUSES,
                "index_repair": admin_schema.APPLY_INDEX_REPAIR_STATUSES,
                "pre_rollback": (admin_schema.STATUS_READY_RECORDED,),
            }[kind]
            if source_state["status"] not in allowed:
                raise MigrationError(
                    "当前状态 %s 不允许创建该类型备份" % source_state["status"])
            if kind == "pre_rollback":
                if _count_admins(src) != 0 or _count_audit_rows(src) != 0:
                    raise MigrationError("回滚被拒绝：已存在管理员或审计记录")
                dependency_issues = _rollback_dependency_issues(src)
                if dependency_issues:
                    raise MigrationError(
                        "回滚被拒绝：存在依赖或额外对象（%s），未创建备份"
                        % "；".join(dependency_issues[:5]))
            source_snapshot = _snapshot_info(src)
        except sqlite3.Error:
            raise MigrationError("无法读取源数据库结构或数据")

        target_dir = (Path(backup_dir) if backup_dir is not None
                      else source_path.parent / "backups")
        try:
            target_dir = target_dir.resolve()
            target_dir.mkdir(parents=True, exist_ok=True)
        except OSError:
            raise MigrationError("无法创建备份目录")
        target = None
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        for attempt in range(50):
            suffix = "%06d" % (datetime.now().microsecond + attempt)
            candidate = target_dir / (
                "%s%s_%s.db" % (BACKUP_PREFIXES[kind], stamp, suffix))
            if _same_path(candidate, source_path):
                continue
            try:
                with open(candidate, "xb"):
                    pass
                target = candidate
                break
            except FileExistsError:
                continue
            except OSError:
                raise MigrationError("无法创建备份文件（备份目录不可写）")
        if target is None:
            raise MigrationError("无法生成唯一的备份文件名")

        try:
            dst = sqlite3.connect(str(target))
            try:
                _copy_backup(src, dst)
                _validate_backup_database(dst, source_snapshot, source_state["status"], kind)
            finally:
                dst.close()
        except MigrationError:
            _cleanup_failed_backup(target)
            raise
        except Exception as exc:
            _cleanup_failed_backup(target)
            raise MigrationError("备份失败：%s" % type(exc).__name__)
    finally:
        try:
            src.execute("COMMIT")
        except sqlite3.Error:
            pass
        src.close()
    return {
        "backup_path": str(target),
        "size": target.stat().st_size,
        "sha256": _file_sha256(target),
        "kind": kind,
        "source_status": source_state["status"],
        "snapshot": source_snapshot,
    }


def _count_admins(conn):
    try:
        cols = [row[1] for row in conn.execute('PRAGMA table_info("user")').fetchall()]
        if "role" not in cols:
            return 0
        return conn.execute(
            'SELECT COUNT(*) FROM "user" WHERE role = \'admin\'').fetchone()[0]
    except sqlite3.Error:
        raise MigrationError("无法检查管理员数量")


def _count_audit_rows(conn):
    tables = set(_user_tables(conn))
    if AUDIT_TABLE not in tables:
        return 0
    try:
        return conn.execute("SELECT COUNT(*) FROM admin_audit_log").fetchone()[0]
    except sqlite3.Error:
        raise MigrationError("无法检查审计记录数量")


def _authorizer_events(conn, sql):
    """在只读连接上用 EXPLAIN + authorizer 编译 SQL，收集真实元数据读写事件。

    不执行 SQL；仅让 SQLite 展开视图/触发器程序，避免按文本关键词猜测依赖。
    返回 (是否编译成功, [(action, arg1, arg2, source), ...])。
    """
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


def _event_dependencies(events):
    """从 authorizer 事件中提取对 admin_audit_log / user.role 的真实依赖。

    只检查 source 非空的事件（视图或触发器内部），忽略顶层 EXPLAIN 探针本身的读写。
    """
    dependencies = set()
    for action, arg1, arg2, source in events:
        if source is None:
            continue
        if action not in (
                sqlite3.SQLITE_READ, sqlite3.SQLITE_INSERT,
                sqlite3.SQLITE_UPDATE, sqlite3.SQLITE_DELETE):
            continue
        table = str(arg1 or "").lower()
        column = str(arg2 or "").lower()
        if table == AUDIT_TABLE:
            dependencies.add("admin_audit_log")
        elif table == USER_TABLE and column == "role":
            dependencies.add("user.role")
    return dependencies


def _object_columns(conn, name):
    try:
        return [row[1] for row in conn.execute(
            "PRAGMA table_info(%s)" % _quote_ident(name)).fetchall()]
    except sqlite3.Error:
        return []


def _trigger_probe_statements(conn, owner):
    """生成只编译不执行的 EXPLAIN 探针，覆盖 INSERT/UPDATE/DELETE 触发器。"""
    quoted = _quote_ident(owner)
    probes = [
        ("insert", "INSERT INTO %s DEFAULT VALUES" % quoted),
        ("delete", "DELETE FROM %s WHERE 0" % quoted),
    ]
    for column in _object_columns(conn, owner):
        quoted_col = _quote_ident(column)
        probes.append((
            "update:%s" % str(column).lower(),
            "UPDATE %s SET %s = %s WHERE 0" % (quoted, quoted_col, quoted_col)))
    return probes


def _parse_trigger_declaration(sql):
    """按 SQLite CREATE TRIGGER 语法解析声明结构。

    返回 (info, ok)：info 包含触发器名称、UPDATE OF 字段列表、ON 目标表和
    是否存在 WHEN 条件；ok=False 表示声明无法可靠解析，调用方应保守拒绝。
    只解析声明部分，不扫描触发器执行正文；引用标识符（如 "begin"、[BEGIN]）
    不会被当作 SQL 关键字。
    """
    tokens = upload_schema.sql_token_details(sql)
    if not tokens:
        return None, False
    n = len(tokens)

    def is_keyword(index, keyword):
        return (index < n and tokens[index][1] == "word"
                and tokens[index][0] == keyword)

    def is_symbol(index, symbol):
        return (index < n and tokens[index][1] == "symbol"
                and tokens[index][0] == symbol)

    def parse_identifier(index):
        if index >= n:
            return None
        value, kind = tokens[index]
        if kind in ("word", "quoted_identifier") and value:
            return value
        return None

    pos = 0
    if not is_keyword(pos, "create"):
        return None, False
    pos += 1
    if is_keyword(pos, "temp") or is_keyword(pos, "temporary"):
        pos += 1
    if not is_keyword(pos, "trigger"):
        return None, False
    pos += 1
    if is_keyword(pos, "if"):
        if not (is_keyword(pos + 1, "not") and is_keyword(pos + 2, "exists")):
            return None, False
        pos += 3

    # 触发器名称，支持可选的 schema 前缀，如 main."begin"。
    trigger_name = parse_identifier(pos)
    if trigger_name is None:
        return None, False
    pos += 1
    if is_symbol(pos, "."):
        pos += 1
        trigger_name = parse_identifier(pos)
        if trigger_name is None:
            return None, False
        pos += 1

    # 触发时机：BEFORE / AFTER / INSTEAD OF。
    if is_keyword(pos, "before") or is_keyword(pos, "after"):
        pos += 1
    elif is_keyword(pos, "instead"):
        if not is_keyword(pos + 1, "of"):
            return None, False
        pos += 2

    # 触发事件：DELETE / INSERT / UPDATE [OF col, col ...]。
    columns = []
    if is_keyword(pos, "delete") or is_keyword(pos, "insert"):
        pos += 1
    elif is_keyword(pos, "update"):
        pos += 1
        if is_keyword(pos, "of"):
            pos += 1
            if pos >= n or is_keyword(pos, "on"):
                return None, False
            while pos < n:
                if is_keyword(pos, "on"):
                    break
                value, kind = tokens[pos]
                if kind not in ("word", "quoted_identifier") or not value:
                    return None, False
                columns.append(value)
                pos += 1
                if pos >= n:
                    return None, False
                if is_symbol(pos, ","):
                    pos += 1
                    if pos >= n or is_keyword(pos, "on") or is_symbol(pos, ","):
                        return None, False
                    continue
                if is_keyword(pos, "on"):
                    break
                return None, False
            if not columns:
                return None, False
    else:
        return None, False

    # ON 目标表，支持可选 schema 前缀。
    if not is_keyword(pos, "on"):
        return None, False
    pos += 1
    target_table = parse_identifier(pos)
    if target_table is None:
        return None, False
    pos += 1
    if is_symbol(pos, "."):
        pos += 1
        target_table = parse_identifier(pos)
        if target_table is None:
            return None, False
        pos += 1

    # 可选的 FOR EACH ROW。
    if is_keyword(pos, "for"):
        if not (is_keyword(pos + 1, "each") and is_keyword(pos + 2, "row")):
            return None, False
        pos += 3

    # 可选 WHEN 条件：扫描到深度 0 的未引用 BEGIN 关键字作为正文起点。
    has_when = False
    if is_keyword(pos, "when"):
        has_when = True
        pos += 1
        depth = 0
        while pos < n:
            if tokens[pos][1] == "symbol":
                if tokens[pos][0] == "(":
                    depth += 1
                elif tokens[pos][0] == ")":
                    depth -= 1
                    if depth < 0:
                        return None, False
            if depth == 0 and is_keyword(pos, "begin"):
                break
            pos += 1
        if pos >= n:
            return None, False

    if not is_keyword(pos, "begin"):
        return None, False
    return {
        "name": trigger_name,
        "columns": columns,
        "table": target_table,
        "has_when": has_when,
        "body_index": pos,
    }, True


def _trigger_update_of_columns(sql):
    """解析 CREATE TRIGGER 声明部分的 UPDATE OF 字段列表。

    返回 (columns, ok)：columns 为规范化列名列表；ok=False 表示声明无法
    可靠解析（调用方应保守拒绝）。
    """
    info, ok = _parse_trigger_declaration(sql)
    if not ok:
        return [], False
    return list(info["columns"]), True


def _inspect_trigger_dependencies(conn, tables):
    """检查触发器直接或间接依赖审计表 / user.role，并验证所有触发器可编译。"""
    issues = []
    try:
        triggers = conn.execute(
            "SELECT name, tbl_name, sql FROM sqlite_master "
            "WHERE type='trigger' ORDER BY name").fetchall()
    except sqlite3.Error:
        return ["无法读取触发器列表"]
    by_owner = {}
    for name, owner, sql in triggers:
        if owner == AUDIT_TABLE:
            issues.append("admin_audit_log 存在额外触发器 %s" % name)
            continue
        by_owner.setdefault(owner, []).append((name, sql))
    for owner, trigger_entries in sorted(by_owner.items()):
        trigger_names = [name for name, _sql in trigger_entries]
        lower_map = {name.lower(): name for name in trigger_names}
        seen = set()
        reported = set()
        for trigger_name, trigger_sql in trigger_entries:
            info, parse_ok = _parse_trigger_declaration(trigger_sql)
            if not parse_ok:
                issues.append(
                    "无法解析触发器 %s 的声明结构，无法确认回滚影响" % trigger_name)
            elif str(info["table"]).lower() != str(owner).lower():
                issues.append(
                    "触发器 %s 的 ON 目标表与元数据不一致，无法确认回滚影响" % trigger_name)
            elif owner == USER_TABLE and "role" in info["columns"]:
                key = (trigger_name, ("user.role",))
                reported.add(key)
                issues.append(
                    "触发器 %s 依赖 user.role（UPDATE OF 声明）" % trigger_name)
        for _label, probe in _trigger_probe_statements(conn, owner):
            ok, events = _authorizer_events(conn, probe)
            if not ok:
                continue
            sources = {str(event[3]).lower() for event in events if event[3]}
            matched_sources = {name for name in sources if name in lower_map}
            seen.update(matched_sources)
            dependencies = _event_dependencies(events)
            if not dependencies:
                continue
            matched = sorted(lower_map[name] for name in matched_sources)
            targets = matched or sorted(trigger_names)
            for trigger_name in targets:
                key = (trigger_name, tuple(sorted(dependencies)))
                if key in reported:
                    continue
                reported.add(key)
                issues.append(
                    "触发器 %s 依赖 %s" % (
                        trigger_name, "、".join(sorted(dependencies))))
        for name in trigger_names:
            if name.lower() not in seen:
                issues.append("无法确认触发器 %s 的回滚影响" % name)
    return issues


def _inspect_view_dependencies(conn):
    """用 SQLite 视图展开（EXPLAIN SELECT *）检查直接、通配符和传递依赖。"""
    issues = []
    try:
        views = conn.execute(
            "SELECT name, sql FROM sqlite_master WHERE type='view' ORDER BY name").fetchall()
    except sqlite3.Error:
        return ["无法读取视图列表"]
    for name, sql in views:
        if not sql:
            issues.append("视图 %s 缺少可解析定义，无法确认依赖" % name)
            continue
        ok, events = _authorizer_events(
            conn, "SELECT * FROM %s" % _quote_ident(name))
        if not ok:
            issues.append("视图 %s 无法解析，无法确认回滚影响" % name)
            continue
        dependencies = _event_dependencies(events)
        if "admin_audit_log" in dependencies:
            issues.append("视图 %s 依赖 admin_audit_log" % name)
        if "user.role" in dependencies:
            issues.append("视图 %s 依赖 user.role" % name)
    return issues


def _rollback_dependency_issues(conn):
    """只读检查会受 DROP TABLE admin_audit_log / DROP COLUMN user.role 影响的对象。

    返回问题描述列表；非空表示无法证明安全回滚，必须保守拒绝且不删除任何对象。
    """
    issues = []
    try:
        tables = set(_user_tables(conn))
    except sqlite3.Error:
        return ["无法读取数据库对象列表"]

    # 1. admin_audit_log 上额外的自定义索引
    if AUDIT_TABLE in tables:
        try:
            for row in conn.execute(
                    "PRAGMA index_list(%s)" % _quote_ident(AUDIT_TABLE)).fetchall():
                index_name = row[1]
                if index_name not in INDEX_NAMES:
                    issues.append("admin_audit_log 存在额外自定义索引 %s" % index_name)
        except sqlite3.Error:
            issues.append("无法检查 admin_audit_log 的索引列表")

    # 2. 视图：通过 SQLite 真实展开检查直接/通配符/多层间接依赖
    issues.extend(_inspect_view_dependencies(conn))

    # 3. 触发器：通过 EXPLAIN 编译探针检查直接/间接依赖并确保全部可验证
    issues.extend(_inspect_trigger_dependencies(conn, tables))

    # 4. 其他表引用 admin_audit_log 或 user.role 的外键
    for table in sorted(tables):
        try:
            fk_rows = conn.execute(
                "PRAGMA foreign_key_list(%s)" % _quote_ident(table)).fetchall()
        except sqlite3.Error:
            issues.append("无法检查表 %s 的外键" % table)
            continue
        for row in fk_rows:
            to_table, from_col, to_col = row[2], row[3], row[4]
            if to_table == AUDIT_TABLE:
                issues.append("表 %s 的外键 %s 引用了 admin_audit_log" % (
                    table, from_col))
            elif to_table == USER_TABLE and str(to_col or "").lower() == "role":
                issues.append("表 %s 的外键 %s 依赖 user.role" % (
                    table, from_col))

    # 5. 依赖 user.role 的索引（普通索引、唯一索引或表达式索引）
    if USER_TABLE in tables:
        try:
            for row in conn.execute(
                    'PRAGMA index_list("user")').fetchall():
                index_name = row[1]
                xinfo = conn.execute(
                    "PRAGMA index_xinfo(%s)" % _quote_ident(index_name)).fetchall()
                key_names = [item[2] for item in xinfo if int(item[5] or 0) == 1]
                if any(str(col or "").lower() == "role" for col in key_names):
                    issues.append("存在依赖 user.role 的索引 %s" % index_name)
                    continue
                has_expression = any(
                    int(item[1] if item[1] is not None else -1) < 0 or item[2] is None
                    for item in xinfo if int(item[5] or 0) == 1)
                index_sql = conn.execute(
                    "SELECT sql FROM sqlite_master WHERE type='index' AND name=?",
                    (index_name,)).fetchone()
                if has_expression and index_sql and index_sql[0]:
                    tokens = upload_schema.sql_tokens(index_sql[0])
                    if "role" in tokens:
                        issues.append("索引 %s 的表达式依赖 user.role" % index_name)
        except sqlite3.Error:
            issues.append("无法检查 user 表的索引")
    return issues


def _after_step(step_name):
    """内部步骤后钩子（默认空操作；测试可注入失败以验证事务回滚）。"""
    return None


def _step_alter_user_role(conn):
    conn.execute(ALTER_ROLE_SQL)
    _after_step("alter_user_role")


def _step_create_audit_table(conn):
    conn.execute(CREATE_AUDIT_TABLE_SQL)
    _after_step("create_audit_table")


def _step_create_audit_index(conn, index_name):
    conn.execute(INDEX_SQL[index_name])
    _after_step("create_index:%s" % index_name)


def _step_create_version_table(conn):
    conn.execute(CREATE_VERSION_TABLE_SQL)
    _after_step("create_version_table")


def _step_insert_version(conn):
    conn.execute(INSERT_VERSION_SQL, (VERSION, NAME, time_utils.format_datetime()))
    _after_step("insert_version")


def _step_drop_audit_table(conn):
    conn.execute("DROP TABLE admin_audit_log")
    _after_step("drop_audit_table")


def _step_drop_user_role(conn):
    conn.execute('ALTER TABLE "user" DROP COLUMN role')
    _after_step("drop_user_role")


def _step_delete_version(conn):
    cursor = conn.execute(
        "DELETE FROM schema_migration WHERE version = ? AND name = ?", (VERSION, NAME))
    if cursor.rowcount != 1:
        raise MigrationError("回滚失败：version=13 版本记录不是恰好 1 行")
    _after_step("delete_version")


def _apply_migration_steps(conn, before_state):
    _step_alter_user_role(conn)
    _step_create_audit_table(conn)
    for index_name in INDEX_NAMES:
        _step_create_audit_index(conn, index_name)
    if not before_state["version_table"]["exists"]:
        _step_create_version_table(conn)
    _step_insert_version(conn)


def _validate_after_migration(conn, before_state, backup_snapshot):
    state = admin_schema.inspect_connection(conn)
    problems = []
    if state["status"] != admin_schema.STATUS_READY_RECORDED:
        problems.append("迁移后状态应为 ready_recorded，实际为 %s" % state["status"])
    if not state["runtime_ready"]:
        problems.append("迁移后运行时未就绪")
    if not state["integrity_ok"] or not state["foreign_key_check_ok"]:
        problems.append("迁移后完整性或外键检查未通过")
    expected_versions = [VERSION] if before_state["record_state"] in ("absent", "empty") \
        else [12, VERSION]
    actual_versions = [row["version"] for row in state["version_rows"]]
    if actual_versions != expected_versions:
        problems.append("版本记录应为 %s，实际为 %s" % (expected_versions, actual_versions))
    if _count_admins(conn) != 0:
        problems.append("迁移不应创建管理员")
    invalid_roles = conn.execute(
        'SELECT COUNT(*) FROM "user" WHERE role IS NULL OR role NOT IN (\'user\', \'admin\')'
    ).fetchone()[0]
    if invalid_roles:
        problems.append("存在非法 role 数据")
    if _old_business_digest(conn) != backup_snapshot["old_business_digest"]:
        problems.append("旧业务表既有字段或行数据发生变化")
    if problems:
        raise MigrationError(
            "迁移事务内提交前校验失败：%s" % "；".join(problems[:6]))


def _validate_after_index_repair(conn, before_state, backup_snapshot):
    state = admin_schema.inspect_connection(conn)
    problems = []
    expected_status = (
        admin_schema.STATUS_READY_UNRECORDED
        if before_state["record_state"] in ("absent", "empty")
        else admin_schema.STATUS_READY_RECORDED)
    if state["status"] != expected_status:
        problems.append("补索引后状态应为 %s，实际为 %s" % (expected_status, state["status"]))
    if not state["runtime_ready"]:
        problems.append("补索引后运行时未就绪")
    if not state["integrity_ok"] or not state["foreign_key_check_ok"]:
        problems.append("补索引后完整性或外键检查未通过")
    if state["version_rows"] != before_state["version_rows"]:
        problems.append("补索引不应改变版本记录")
    current_snapshot = _snapshot_info(conn)
    if current_snapshot["data_digest"] != backup_snapshot["data_digest"]:
        problems.append("补索引不应改变业务数据、管理员或审计记录")
    if problems:
        raise MigrationError(
            "补索引事务内提交前校验失败：%s" % "；".join(problems[:6]))


def _validate_rollback_preconditions(state, conn):
    if state["status"] != admin_schema.STATUS_READY_RECORDED:
        raise MigrationError(
            "回滚被拒绝：当前状态为 %s，仅严格 v13 且版本记录合法（ready_recorded）允许回滚"
            % state["status"])
    if not state["runtime_ready"]:
        raise MigrationError("回滚被拒绝：v13 运行时结构/索引未就绪")
    versions = [row["version"] for row in state["version_rows"]]
    if versions not in ([VERSION], [12, VERSION]):
        raise MigrationError("回滚被拒绝：版本记录异常（%s）" % versions)
    if _count_admins(conn) != 0:
        raise MigrationError("回滚被拒绝：已存在管理员账户，禁止破坏性回滚")
    if _count_audit_rows(conn) != 0:
        raise MigrationError("回滚被拒绝：已存在管理员审计记录，禁止破坏性回滚")
    invalid = conn.execute(
        'SELECT COUNT(*) FROM "user" WHERE role IS NULL OR role NOT IN (\'user\', \'admin\')'
    ).fetchone()[0]
    if invalid:
        raise MigrationError("回滚被拒绝：存在非法 role 数据")
    if sqlite3.sqlite_version_info < (3, 35, 0):
        raise MigrationError("回滚被拒绝：当前 SQLite 不支持 DROP COLUMN")
    dependency_issues = _rollback_dependency_issues(conn)
    if dependency_issues:
        raise MigrationError(
            "回滚被拒绝：存在依赖或额外对象（%s）"
            % "；".join(dependency_issues[:5]))


def _validate_after_rollback(conn, before_state, backup_snapshot):
    state = admin_schema.inspect_connection(conn)
    problems = []
    expected_versions = [12] if [r["version"] for r in before_state["version_rows"]] == [12, VERSION] else []
    actual_versions = [row["version"] for row in state["version_rows"]]
    if actual_versions != expected_versions:
        problems.append("回滚后版本记录应为 %s，实际为 %s" % (expected_versions, actual_versions))
    expected_status = (admin_schema.STATUS_NOT_MIGRATED_RECORDED
                       if expected_versions == [12]
                       else admin_schema.STATUS_NOT_MIGRATED_UNRECORDED)
    if state["status"] != expected_status:
        problems.append("回滚后状态应为 %s，实际为 %s" % (expected_status, state["status"]))
    if state["user_columns"] != list(USER_V12_COLUMNS):
        problems.append("回滚后 user 应恢复 8 列")
    if state["audit_table_exists"]:
        problems.append("回滚后不应存在 admin_audit_log")
    if state["index_conflicts"]:
        problems.append("回滚后不应存在审计索引冲突")
    if not state["integrity_ok"] or not state["foreign_key_check_ok"]:
        problems.append("回滚后完整性或外键检查未通过")
    if _old_business_digest(conn) != backup_snapshot["old_business_digest"]:
        problems.append("回滚后旧业务表数据与回滚前不一致")
    if problems:
        raise MigrationError(
            "回滚事务内提交前校验失败：%s" % "；".join(problems[:6]))


def status(db_path=None):
    """只读状态检查；不创建/修改数据库。"""
    path = _resolve(db_path)
    info = admin_schema.inspect_database(path)
    info["db_path"] = str(path)
    return info


def apply(db_path=None, backup_dir=None, confirm_formal_db=None):
    """执行 v12→v13 迁移或 v13 缺索引修复；幂等、只读状态、先备份后单事务。"""
    path = _require_write_target(db_path)
    _check_formal_write_confirmation(path, confirm_formal_db)
    before = admin_schema.inspect_database(path)
    if before["status"] in admin_schema.APPLY_NOOP_STATUSES:
        return {
            "already_applied": True,
            "action": "none",
            "status": before["status"],
            "backup_path": None,
            "version_rows_before": before["version_rows"],
            "version_rows_after": before["version_rows"],
            "created_table": False,
            "created_indexes": [],
        }
    if before["status"] in admin_schema.APPLY_V12_STATUSES:
        action = "migrate"
        kind = "pre_migration"
        expected_status = admin_schema.STATUS_READY_RECORDED
    elif before["status"] == admin_schema.STATUS_MISSING_INDEXES:
        action = "repair_indexes"
        kind = "index_repair"
        expected_status = (
            admin_schema.STATUS_READY_UNRECORDED
            if before["record_state"] in ("absent", "empty")
            else admin_schema.STATUS_READY_RECORDED)
    else:
        raise MigrationError(
            "迁移被拒绝：当前状态为 %s（%s）；未备份、未修改数据库"
            % (before["status"], before["status_label"]))

    backup = backup_database(path, backup_dir=backup_dir, kind=kind)
    created_indexes = []
    try:
        with database.transaction(path, immediate=True) as conn:
            inside = admin_schema.inspect_connection(conn)
            if action == "migrate":
                if inside["status"] not in admin_schema.APPLY_V12_STATUSES:
                    raise MigrationError("迁移中止：备份后数据库状态发生变化")
            else:
                if inside["status"] != admin_schema.STATUS_MISSING_INDEXES:
                    raise MigrationError("迁移中止：备份后数据库状态发生变化")
            current_snapshot = _snapshot_info(conn)
            if current_snapshot["full_digest"] != backup["snapshot"]["full_digest"]:
                raise MigrationError(
                    "迁移中止：备份完成后数据库内容发生变化，备份不能代表当前操作前状态")
            if action == "migrate":
                _apply_migration_steps(conn, inside)
                _validate_after_migration(conn, inside, backup["snapshot"])
            else:
                for index_name in INDEX_NAMES:
                    if index_name in inside["index_missing"]:
                        _step_create_audit_index(conn, index_name)
                        created_indexes.append(index_name)
                _validate_after_index_repair(conn, inside, backup["snapshot"])
    except MigrationError:
        raise
    except Exception as exc:
        raise MigrationError(
            "迁移失败：事务执行异常（%s），已回滚本次全部改动" % type(exc).__name__)

    after = admin_schema.inspect_database(path)
    if after["status"] != expected_status:
        raise MigrationError(
            "迁移已提交，但提交后只读复核未通过：期望 %s，实际 %s（%s）"
            % (expected_status, after["status"],
               "；".join((after.get("issues") or [])[:4])))
    return {
        "already_applied": False,
        "action": action,
        "status": after["status"],
        "backup_path": backup["backup_path"],
        "backup_sha256": backup["sha256"],
        "version_rows_before": before["version_rows"],
        "version_rows_after": after["version_rows"],
        "created_table": action == "migrate",
        "created_indexes": created_indexes,
    }


def rollback(db_path=None, backup_dir=None, confirm_formal_db=None):
    """在全部前提满足时安全回滚 v13→v12；任何失败整体回滚。"""
    path = _require_write_target(db_path)
    _check_formal_write_confirmation(path, confirm_formal_db)
    before = admin_schema.inspect_database(path)
    with database.get_connection(path) as conn:
        _validate_rollback_preconditions(before, conn)
    backup = backup_database(path, backup_dir=backup_dir, kind="pre_rollback")
    try:
        with database.transaction(path, immediate=True) as conn:
            inside = admin_schema.inspect_connection(conn)
            _validate_rollback_preconditions(inside, conn)
            current_snapshot = _snapshot_info(conn)
            if current_snapshot["full_digest"] != backup["snapshot"]["full_digest"]:
                raise MigrationError(
                    "回滚中止：备份完成后数据库内容发生变化，备份不能代表当前操作前状态")
            _step_drop_audit_table(conn)
            _step_drop_user_role(conn)
            _step_delete_version(conn)
            _validate_after_rollback(conn, inside, backup["snapshot"])
    except MigrationError:
        raise
    except Exception as exc:
        raise MigrationError(
            "回滚失败：事务执行异常（%s），已回滚本次全部改动" % type(exc).__name__)

    after = admin_schema.inspect_database(path)
    expected = (admin_schema.STATUS_NOT_MIGRATED_RECORDED
                if [r["version"] for r in before["version_rows"]] == [12, VERSION]
                else admin_schema.STATUS_NOT_MIGRATED_UNRECORDED)
    if after["status"] != expected:
        raise MigrationError(
            "回滚已提交，但提交后只读复核未通过：期望 %s，实际 %s"
            % (expected, after["status"]))
    return {
        "dropped_table": True,
        "status": after["status"],
        "backup_path": backup["backup_path"],
        "backup_sha256": backup["sha256"],
        "version_rows_before": before["version_rows"],
        "version_rows_after": after["version_rows"],
    }


def format_status(info):
    return admin_schema.format_status(info)


def main(argv=None):
    parser = argparse.ArgumentParser(description="S12.4 v13 数据库迁移（默认只读）")
    parser.add_argument(
        "--db", default=None,
        help="数据库路径；--status 可省略（只读默认 data/app.db），--apply/--rollback 必须显式指定")
    parser.add_argument("--backup-dir", default=None, help="备份目录，默认数据库同目录下 backups")
    parser.add_argument(
        "--confirm-formal-db", default=None,
        help="正式数据库写入的额外显式确认：当前正式库文件 SHA256")
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--status", action="store_true", help="查看状态（只读，默认行为）")
    group.add_argument("--apply", action="store_true", help="备份后迁移或补索引（幂等）")
    group.add_argument("--rollback", action="store_true", help="在全部前提满足时回滚 v13")
    args = parser.parse_args(argv)
    try:
        if args.apply:
            result = apply(
                args.db, backup_dir=args.backup_dir,
                confirm_formal_db=args.confirm_formal_db)
            if result["already_applied"]:
                print("已就绪（%s），本次未做任何修改" % result["status"])
            elif result["action"] == "repair_indexes":
                print("缺索引修复完成：新增索引 %s" % "、".join(result["created_indexes"]))
                print("操作前备份：%s" % result["backup_path"])
            else:
                print("迁移完成：已创建 user.role、admin_audit_log、3 个索引与版本记录")
                print("操作前备份：%s" % result["backup_path"])
            return 0
        if args.rollback:
            result = rollback(
                args.db, backup_dir=args.backup_dir,
                confirm_formal_db=args.confirm_formal_db)
            print("回滚完成：已恢复 v12 结构，版本记录 %s"
                  % "、".join(str(r["version"]) for r in result["version_rows_after"]))
            print("回滚前备份：%s" % result["backup_path"])
            return 0
        print(format_status(status(args.db)))
        return 0
    except MigrationError as exc:
        print(("回滚失败：" if args.rollback else "迁移失败：") + str(exc))
        return 1


if __name__ == "__main__":
    sys.exit(main())
