"""S12.1 数据库迁移：新增 upload_record 表（可重复执行、可回滚、迁移前自动备份）。

S12.1.2 修复：
- 迁移前（以及进入 BEGIN IMMEDIATE 事务后）检查两个必要索引名称的实际所属表，
  即使 upload_record 还不存在，也会发现“索引名称被其它业务表占用”的冲突并停止迁移；
- 建表、建索引、创建迁移记录表、写入 version=12 记录、完整结构/索引/外键/版本记录校验
  全部放在同一个事务、同一个连接里，提交前完成校验；任何一步失败整体回滚，不残留半成品；
- 回滚不再按索引名称直接 DROP INDEX，而是确认迁移记录与结构后只 DROP upload_record 表，
  由 SQLite 自动删除该表自己的索引，绝不误删其它表的同名索引；
- 没有 version=12 迁移记录的全新安装库拒绝回滚并保留现有数据。

S12.1.1 修复：
- 只读打开数据库改用 Path.as_uri() + "?mode=ro"，正确编码 #、%、空格、中文等路径字符，
  并在打开后核对 PRAGMA database_list 指向真实源库，避免误开/误建其它数据库文件；
- 备份前后在同一个只读快照里核对表清单、必要表结构与关键表记录数量，
  空库、错误库、缺少必要业务表都会阻止备份与迁移；
- 迁移状态使用 backend/db/upload_schema.py 统一完整检查，残缺/约束异常/索引异常
  不会被误判为“迁移完成、上传可用”；
- 已存在同名但结构异常的 upload_record 表时停止迁移并给出维护提示，
  不删除、不重建、不覆盖已有上传记录，也不会错误写入迁移成功记录。

迁移内容（版本 12）：
1. 新增 upload_record 表（file_id 唯一外键 -> file_record.id，owner_user_id 外键 -> user.id）；
2. 新增索引 idx_upload_record_owner_status、idx_upload_record_status_expires；
3. 写入 schema_migration 版本记录（version=12）。

使用方式（项目根目录）：
    .\\.venv\\Scripts\\python.exe -m backend.db.migrate_s12 --db data\\app.db --status
    .\\.venv\\Scripts\\python.exe -m backend.db.migrate_s12 --db <副本.db> --apply
    .\\.venv\\Scripts\\python.exe -m backend.db.migrate_s12 --db <副本.db> --rollback
"""
import argparse
import os
import sqlite3
import sys
from datetime import datetime
from pathlib import Path

from backend import config
from backend.db import database, upload_schema
from backend.db.init_db import S12_INDEX_STATEMENTS, S12_TABLE_STATEMENTS
from backend.utils import time_utils

MIGRATION_VERSION = upload_schema.MIGRATION_VERSION
MIGRATION_NAME = upload_schema.MIGRATION_NAME
TABLE_NAME = upload_schema.TABLE_NAME
INDEX_NAMES = tuple(upload_schema.EXPECTED_INDEXES.keys())
# 迁移依赖的表（存在才允许迁移）
REQUIRED_TABLES = ("user", "file_record", "artwork")
# 备份校验时比对的业务表
BACKUP_CHECK_TABLES = ("user", "file_record", "heritage", "artwork", "generated_image",
                       "ai_usage_log")


class MigrationError(Exception):
    """迁移无法安全执行（缺少表、备份失败、结构异常、回滚会丢数据等）。"""


def _resolve(db_path):
    return Path(db_path) if db_path is not None else Path(config.DB_PATH)


def _ensure_file(path):
    """确认数据库文件真实存在且是普通文件，返回规范化后的绝对路径。"""
    resolved = Path(path).resolve()
    if not resolved.exists():
        raise MigrationError("数据库文件不存在：%s" % path)
    if not resolved.is_file():
        raise MigrationError("数据库路径不是有效文件：%s" % path)
    return resolved


def _same_path(first, second):
    """比较两个路径是否指向同一个文件（Windows 忽略大小写）。"""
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
        import hashlib
        digest = hashlib.sha256()
        with open(path, "rb") as handle:
            for chunk in iter(lambda: handle.read(1024 * 1024), b""):
                digest.update(chunk)
        expected = digest.hexdigest()
    except OSError:
        raise MigrationError("无法读取正式数据库以校验确认信息")
    provided = str(confirm_formal_db or "").strip().lower()
    if provided != expected:
        raise MigrationError(
            "写操作目标是正式数据库：必须额外显式提供 --confirm-formal-db "
            "<当前正式库 SHA256> 确认；已拒绝且未创建备份、未修改数据库")
    return True


def _readonly_uri(source_path):
    """生成正确的 SQLite 只读 URI。

    Path.as_uri() 会把 #、%、空格、中文等字符正确做百分号编码；
    如果直接拼接 "file:路径?mode=ro"，路径里的 # 会被当作 URI 片段分隔符，
    导致 SQLite 打开错误的文件（甚至新建一个空数据库）。
    """
    return source_path.resolve().as_uri() + "?mode=ro"


def _open_readonly(source_path):
    """以只读方式打开源数据库，并核对实际打开的确实是目标文件。"""
    try:
        conn = sqlite3.connect(_readonly_uri(source_path), uri=True)
    except sqlite3.Error:
        raise MigrationError("无法以只读方式打开数据库")
    try:
        rows = conn.execute("PRAGMA database_list").fetchall()
    except sqlite3.Error:
        conn.close()
        raise MigrationError("无法读取数据库信息")
    main_file = ""
    for row in rows:
        if row[1] == "main":
            main_file = row[2] or ""
            break
    if not main_file or not _same_path(main_file, source_path):
        conn.close()
        raise MigrationError("数据库路径校验失败：打开的数据库与目标不一致")
    return conn


def _business_tables(conn):
    return {row[0] for row in conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'")}


def _table_columns(conn, table):
    """读取表结构签名：字段名、类型、非空、主键、默认值。"""
    return [
        (row[1], str(row[2] or "").upper(), int(row[3] or 0), int(row[5] or 0), row[4])
        for row in conn.execute('PRAGMA table_info("%s")' % table).fetchall()
    ]


def _copy_backup(src, dst):
    """使用 SQLite 在线备份 API 复制快照（单独函数便于测试注入失败）。"""
    src.backup(dst)


def _validate_backup(dst, source_tables, source_columns, source_counts):
    """校验备份数据库：完整性、表清单、必要表结构、关键表记录数量。"""
    check = dst.execute("PRAGMA integrity_check").fetchone()[0]
    if check != "ok":
        raise MigrationError("备份校验失败：完整性检查未通过")
    backup_tables = _business_tables(dst)
    if backup_tables != source_tables:
        raise MigrationError("备份校验失败：备份表清单与源数据库不一致")
    for table in REQUIRED_TABLES:
        if _table_columns(dst, table) != source_columns[table]:
            raise MigrationError("备份校验失败：表 %s 结构不一致" % table)
    for table, expected in source_counts.items():
        actual = dst.execute('SELECT COUNT(*) FROM "%s"' % table).fetchone()[0]
        if actual != expected:
            raise MigrationError("备份校验失败：表 %s 记录数量不一致" % table)


def _cleanup_failed_backup(target):
    """只清理本次创建且校验失败的备份文件（不会触碰已有有效备份）。"""
    if target is None:
        return
    try:
        target.unlink()
    except OSError:
        pass


def backup_database(db_path=None, backup_dir=None):
    """为数据库创建独立备份并校验；返回备份文件路径。

    - 源库必须存在且是普通文件，以只读 URI 打开并核对实际文件路径；
    - 在同一个只读快照（BEGIN + 在线备份）里读取结构、行数并复制，避免并发写入误判；
    - 使用“独占创建”（xb）生成唯一文件名，绝不覆盖源库或已有备份；
    - 校验：integrity_check、表清单、必要表结构、关键业务表记录数量；
    - 备份失败或校验失败时删除本次不完整备份并抛出 MigrationError。
    """
    source_path = _require_write_target(db_path)

    src = _open_readonly(source_path)
    try:
        try:
            src.execute("BEGIN")
        except sqlite3.Error:
            raise MigrationError("无法读取源数据库快照")

        # 1) 在同一个快照里检查源库结构与关键表数量（空库/错误库/缺表直接拒绝）
        try:
            source_tables = _business_tables(src)
            missing_required = [name for name in REQUIRED_TABLES if name not in source_tables]
            if missing_required:
                raise MigrationError(
                    "源数据库缺少迁移所需的业务表：%s" % "、".join(missing_required))
            source_columns = {table: _table_columns(src, table) for table in REQUIRED_TABLES}
            source_counts = {}
            for table in BACKUP_CHECK_TABLES:
                if table in source_tables:
                    source_counts[table] = src.execute(
                        'SELECT COUNT(*) FROM "%s"' % table).fetchone()[0]
        except MigrationError:
            raise
        except sqlite3.Error:
            raise MigrationError("无法读取源数据库结构（文件可能不是有效的 SQLite 数据库）")

        # 2) 生成独占备份文件名（绝不覆盖源库或已有备份）
        target_dir = Path(backup_dir) if backup_dir is not None else source_path.parent / "backups"
        try:
            target_dir = target_dir.resolve()
            target_dir.mkdir(parents=True, exist_ok=True)
        except OSError:
            raise MigrationError("无法创建备份目录")
        target = None
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        for attempt in range(50):
            suffix = "%06d" % (datetime.now().microsecond + attempt)
            candidate = target_dir / ("app_%s_%s.db" % (stamp, suffix))
            if _same_path(candidate, source_path):
                continue
            try:
                # 独占创建空文件：如果重名会抛 FileExistsError，绝不覆盖旧备份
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

        # 3) 在线备份并校验；任何失败都只清理本次创建的无效备份
        try:
            dst = sqlite3.connect(str(target))
            try:
                _copy_backup(src, dst)
                _validate_backup(dst, source_tables, source_columns, source_counts)
            finally:
                dst.close()
        except MigrationError:
            _cleanup_failed_backup(target)
            raise
        except sqlite3.Error as exc:
            _cleanup_failed_backup(target)
            raise MigrationError("备份失败：%s" % type(exc).__name__)
        except Exception as exc:
            _cleanup_failed_backup(target)
            raise MigrationError("备份失败：%s" % type(exc).__name__)
    finally:
        try:
            src.execute("COMMIT")
        except sqlite3.Error:
            pass
        src.close()
    return target


def status(db_path=None):
    """只读查看迁移状态，不修改数据库。"""
    path = _resolve(db_path)
    info = {
        "db_path": str(path),
        "db_exists": path.is_file(),
        "applied": False,
        "table_exists": False,
        "columns": [],
        "missing_indexes": list(INDEX_NAMES),
        "wrong_indexes": [],
        "index_issues": [],
        "conflicting_indexes": [],
        "record_count": 0,
        "ready": False,
        "schema_ok": False,
        "status": upload_schema.STATUS_NOT_MIGRATED,
        "issues": [],
        "record_mismatch": False,
    }
    if not path.is_file():
        return info
    with database.get_connection(path) as conn:
        schema = upload_schema.inspect_connection(conn)
        info.update({
            "applied": schema["record_present"],
            "table_exists": schema["table_exists"],
            "columns": schema["columns"],
            "missing_indexes": schema["missing_indexes"],
            "wrong_indexes": schema["wrong_indexes"],
            "index_issues": schema["index_issues"],
            "conflicting_indexes": schema.get("conflicting_indexes") or [],
            "ready": schema["ready"],
            "schema_ok": schema["schema_ok"],
            "status": schema["status"],
            "issues": schema["issues"],
            "record_mismatch": schema["record_mismatch"],
        })
        if schema["table_exists"]:
            try:
                info["record_count"] = conn.execute(
                    "SELECT COUNT(*) FROM upload_record").fetchone()[0]
            except sqlite3.Error:
                info["record_count"] = 0
    return info


def _validate_index_ownership(conn):
    """事务内显式校验必要索引的所属表与字段顺序，返回问题列表。"""
    issues = []
    try:
        owners = {row[0]: row[1] for row in conn.execute(
            "SELECT name, tbl_name FROM sqlite_master WHERE type='index'").fetchall()}
    except sqlite3.Error:
        return ["无法读取索引信息"]
    for name, expected_cols in upload_schema.EXPECTED_INDEXES.items():
        owner = owners.get(name)
        if owner is None:
            issues.append("缺少索引 %s" % name)
            continue
        if owner != TABLE_NAME:
            issues.append("索引 %s 被其他表 %s 占用（索引名称冲突）" % (name, owner))
            continue
        try:
            cols = tuple(row[2] for row in conn.execute(
                "PRAGMA index_info(%s)" % upload_schema._quote_ident(name)).fetchall())
        except sqlite3.Error:
            issues.append("无法读取索引 %s 的字段信息" % name)
            continue
        if cols != tuple(expected_cols):
            issues.append("索引 %s 字段顺序应为 (%s)" % (name, ", ".join(expected_cols)))
    return issues


def _validate_migration_record(conn):
    """事务内校验 version=12 迁移版本记录确实已写入且名称正确。"""
    try:
        tables = _business_tables(conn)
    except sqlite3.Error:
        return ["无法读取数据库结构"]
    if upload_schema.MIGRATION_TABLE not in tables:
        return ["缺少迁移记录表 %s" % upload_schema.MIGRATION_TABLE]
    try:
        row = conn.execute(
            "SELECT version, name FROM %s WHERE version = ?" % upload_schema.MIGRATION_TABLE,
            (MIGRATION_VERSION,)).fetchone()
    except sqlite3.Error:
        return ["无法读取迁移版本记录"]
    if row is None:
        return ["缺少 version=%d 迁移版本记录" % MIGRATION_VERSION]
    if row[1] != MIGRATION_NAME:
        return ["迁移版本记录 version=%d 名称不正确" % MIGRATION_VERSION]
    return []


def _validate_migration_transaction(conn):
    """事务内最终结构校验（必须在 COMMIT 之前、复用同一个数据库连接执行）。

    校验内容：upload_record 完整字段/主键/唯一约束/外键、
    必要索引的所属表与字段顺序、version=12 迁移版本记录。
    任何一项不通过都抛出 MigrationError，由外层事务整体回滚。
    """
    try:
        schema = upload_schema.inspect_connection(conn)
    except Exception as exc:
        raise MigrationError("迁移事务内结构校验失败：%s" % type(exc).__name__)
    problems = []
    if not schema["table_exists"]:
        problems.append("缺少 upload_record 表")
    if schema["missing_columns"] or schema["extra_columns"] or schema["column_issues"]:
        problems.extend(schema["column_issues"] or ["upload_record 字段结构不完整"])
    if not schema["primary_key_ok"]:
        problems.append("upload_record 主键定义不正确")
    if not schema["unique_ok"]:
        problems.append("缺少 file_id 唯一约束")
    if not schema["foreign_keys_ok"]:
        problems.append("外键定义不符合设计")
    if not schema["foreign_key_check_ok"]:
        problems.append("外键数据检查未通过")
    if schema.get("conflicting_indexes"):
        problems.extend(schema.get("index_issues") or ["索引名称冲突"])
    problems.extend(_validate_index_ownership(conn))
    problems.extend(_validate_migration_record(conn))
    if not problems and schema["status"] != upload_schema.STATUS_READY:
        problems.extend(schema["issues"] or ["结构状态不是 ready"])
    if problems:
        # 去重并保持顺序，避免同一问题重复输出
        unique_problems = []
        for item in problems:
            if item not in unique_problems:
                unique_problems.append(item)
        raise MigrationError(
            "迁移事务内结构校验未通过：%s" % "；".join(unique_problems[:6]))
    return schema


def apply(db_path=None, backup_dir=None, confirm_formal_db=None):
    """执行迁移：预检查、备份校验后，在单个事务里建表/建索引/写版本记录并完成最终校验。

    可重复执行：结构已完整可用时不重复备份；结构/索引冲突或异常时停止并提示维护方案。
    """
    path = _require_write_target(db_path)
    _check_formal_write_confirmation(path, confirm_formal_db)

    with database.get_connection(path) as conn:
        tables = _business_tables(conn)
    missing = [name for name in REQUIRED_TABLES if name not in tables]
    if missing:
        raise MigrationError("缺少迁移依赖的数据表：%s" % "、".join(missing))

    current = status(path)
    # 结构已完整可用（含全新安装直接建好表但没有迁移记录的情况）：不做任何修改、不生成备份
    if current["status"] == upload_schema.STATUS_READY:
        return {
            "backup_path": None,
            "created_table": False,
            "indexes": list(INDEX_NAMES),
            "already_applied": True,
        }
    # S12.1.2：必要索引名称被其它业务表占用时，迁移前直接停止，不备份、不改任何结构
    if current.get("conflicting_indexes") or \
            current["status"] == upload_schema.STATUS_INDEX_CONFLICT:
        detail = current["index_issues"] or ["必要索引名称已被其它表占用"]
        raise MigrationError(
            "索引名称冲突：%s；已停止迁移，未创建 upload_record 表或索引，"
            "未写入迁移版本记录，也未修改或删除任何现有业务表和索引；"
            "请先人工核对冲突索引后再执行迁移" % "；".join(detail[:4]))
    if current["status"] == upload_schema.STATUS_RECORD_MISMATCH:
        raise MigrationError(
            "迁移记录与实际结构不一致：已有 version=12 迁移记录但缺少 upload_record 表；"
            "已停止迁移，请先人工核对数据库与备份后再处理")
    if current["status"] in (upload_schema.STATUS_INCOMPLETE_TABLE,
                             upload_schema.STATUS_CONSTRAINT_ERROR):
        raise MigrationError(
            "已存在同名 upload_record 表，但结构异常（%s）；"
            "为保护已有数据，未删除、重建或修改该表，也未写入迁移成功记录；"
            "请先备份并人工核对修复后再执行迁移"
            % "；".join((current["issues"] or ["结构不完整"])[:4]))
    if current["status"] == upload_schema.STATUS_MISSING_INDEXES and current["wrong_indexes"]:
        raise MigrationError(
            "upload_record 表的索引定义与设计不一致（%s）；"
            "为安全起见未自动删除索引；请人工核对后先删除错误索引再执行迁移"
            % "；".join((current["index_issues"] or ["索引异常"])[:4]))

    # 此时只可能是：未迁移，或表结构完整但缺少部分索引（且没有错误索引）
    backup_path = backup_database(path, backup_dir=backup_dir)

    existed = False
    try:
        # 建表、建索引、建迁移记录表、写版本记录与最终结构校验全部在同一事务、同一连接内完成；
        # 校验必须在事务提交前通过，否则整体回滚，不会留下半成品或错误的迁移记录。
        with database.transaction(path, immediate=True) as conn:
            # 事务内再次检查，避免备份期间结构被其他进程改动
            inside = upload_schema.inspect_connection(conn)
            if inside.get("conflicting_indexes") or \
                    inside["status"] == upload_schema.STATUS_INDEX_CONFLICT:
                detail = inside.get("index_issues") or ["必要索引名称已被其它表占用"]
                raise MigrationError(
                    "迁移中止：索引名称冲突（%s），未创建或修改任何结构"
                    % "；".join(detail[:4]))
            if inside["status"] not in (upload_schema.STATUS_NOT_MIGRATED,
                                        upload_schema.STATUS_MISSING_INDEXES):
                raise MigrationError("迁移中止：数据库结构在迁移过程中发生变化，请重新检查状态")
            if inside["status"] == upload_schema.STATUS_MISSING_INDEXES and \
                    inside["wrong_indexes"]:
                raise MigrationError("迁移中止：索引定义异常，请人工核对后再执行")
            existed = inside["table_exists"]
            try:
                for statement in S12_TABLE_STATEMENTS:
                    conn.execute(statement)
                for statement in S12_INDEX_STATEMENTS:
                    conn.execute(statement)
                conn.execute(
                    "CREATE TABLE IF NOT EXISTS schema_migration ("
                    "version INTEGER PRIMARY KEY, name TEXT NOT NULL, applied_at TEXT NOT NULL)")
                conn.execute(
                    "INSERT OR IGNORE INTO schema_migration (version, name, applied_at) "
                    "VALUES (?, ?, ?)",
                    (MIGRATION_VERSION, MIGRATION_NAME, time_utils.format_datetime()))
            except sqlite3.Error as exc:
                raise MigrationError(
                    "迁移失败：执行结构变更时出错（%s），已回滚本次全部改动"
                    % type(exc).__name__)
            # 关键：最终结构校验在事务提交前、使用同一个连接完成
            _validate_migration_transaction(conn)
    except MigrationError:
        raise
    except Exception as exc:
        raise MigrationError(
            "迁移失败：事务执行异常（%s），已回滚本次全部改动" % type(exc).__name__)

    # 提交后允许额外做一次只读复核（不能替代上面的事务内校验）
    after = status(path)
    if after["status"] != upload_schema.STATUS_READY:
        raise MigrationError(
            "迁移已提交，但提交后只读复核未通过：%s"
            % "；".join((after["issues"] or ["未知原因"])[:4]))
    return {
        "backup_path": str(backup_path),
        "created_table": not existed,
        "indexes": list(INDEX_NAMES),
        "already_applied": False,
    }


def _higher_version_rollback_guard(conn, tables):
    """S12.4：旧 migrate_s12 回滚禁止在 v13 或更高版本现场越级删除 upload_record。

    只读检查：存在高于 v12 的版本记录、v13 审计表/role 列/审计索引等结构时拒绝。
    纯 v12 环境（仅有 version=12 记录）不受影响。
    """
    reasons = []
    if "admin_audit_log" in tables:
        reasons.append("存在 admin_audit_log 表")
    if "user" in tables:
        try:
            user_cols = [row[1] for row in conn.execute('PRAGMA table_info("user")')]
            if "role" in user_cols:
                reasons.append("user 表存在 role 列")
        except sqlite3.Error:
            reasons.append("无法读取 user 表结构")
    if upload_schema.MIGRATION_TABLE in tables:
        try:
            rows = conn.execute(
                "SELECT version FROM %s" % upload_schema.MIGRATION_TABLE).fetchall()
            for row in rows:
                version = row[0]
                if not isinstance(version, int) or isinstance(version, bool):
                    reasons.append("存在无法识别的版本记录")
                elif version > 12:
                    reasons.append("存在高于 v12 的版本记录（version=%s）" % version)
                elif version != 12:
                    reasons.append("存在非 v12 的版本记录（version=%s）" % version)
        except sqlite3.Error:
            reasons.append("无法读取 schema_migration 版本记录")
    try:
        owners = {row[0]: row[1] for row in conn.execute(
            "SELECT name, tbl_name FROM sqlite_master WHERE type='index'").fetchall()}
        for index_name in ("idx_admin_audit_created", "idx_admin_audit_admin_created",
                           "idx_admin_audit_target"):
            if index_name in owners:
                reasons.append("存在 v13 审计索引 %s" % index_name)
    except sqlite3.Error:
        reasons.append("无法读取索引信息")
    if reasons:
        raise MigrationError(
            "回滚被拒绝：检测到 v13 或更高版本结构/记录（%s），禁止使用旧 migrate_s12 "
            "越级回滚删除 upload_record；请先使用 backend/db/migrate_v13.py 按 v13 回滚流程处理"
            % "；".join(reasons[:4]))


def rollback(db_path=None, confirm_formal_db=None):
    """回滚迁移：仅在确认迁移记录、结构正常且 upload_record 为空时删除该表。

    S12.1.2 修复：
    - 回滚前核对 version=12 迁移记录、upload_record 实际结构与行数；
    - 不再按索引名称直接 DROP INDEX，而是只 DROP upload_record 表，
      由 SQLite 自动删除属于该表的索引，绝不误删其它表的同名索引；
    - 没有 version=12 迁移记录的全新安装库拒绝回滚，保留现有表、索引与数据；
    - 结构异常或无法确认迁移归属时保留数据并返回明确维护提示；
    - 所有检查与删除在同一个完整事务中完成，失败不会留下部分删除状态。

    S12.4 补充：存在 v13 或更高版本结构/记录时直接拒绝，禁止越级回滚。
    """
    path = _require_write_target(db_path)
    _check_formal_write_confirmation(path, confirm_formal_db)
    try:
        with database.transaction(path, immediate=True) as conn:
            tables = _business_tables(conn)
            _higher_version_rollback_guard(conn, tables)
            record = upload_schema._record_info(conn, tables)
            record_present = record["present"]
            record_valid = record_present and record["name"] == MIGRATION_NAME
            has_table = TABLE_NAME in tables
            if not has_table:
                if record_present:
                    raise MigrationError(
                        "回滚被拒绝：存在 version=12 迁移记录但缺少 upload_record 表，"
                        "数据库结构不一致；已保留现有数据，请先人工核对数据库与备份后再处理")
                # 旧库/从未迁移：没有表也没有迁移记录，安全地视为无需回滚
                return {"dropped_table": False, "dropped_rows": 0}
            if not record_present:
                raise MigrationError(
                    "回滚被拒绝：缺少 version=12 迁移记录，无法确认 upload_record 表由本次迁移创建"
                    "（可能是全新安装数据库）；已保留现有表、索引和数据，未做任何修改，"
                    "请人工核对后再决定是否处理")
            if not record_valid:
                raise MigrationError(
                    "回滚被拒绝：version=12 迁移记录名称异常，无法确认迁移归属；"
                    "已保留现有表、索引和数据，请先人工核对数据库与备份后再处理")
            schema = upload_schema.inspect_connection(conn)
            if schema["status"] in (upload_schema.STATUS_INCOMPLETE_TABLE,
                                    upload_schema.STATUS_CONSTRAINT_ERROR):
                raise MigrationError(
                    "回滚被拒绝：upload_record 表结构异常（%s）；已保留现有数据，"
                    "请先人工核对数据库与备份后再处理"
                    % "；".join((schema["issues"] or ["结构不完整"])[:4]))
            rows = conn.execute("SELECT COUNT(*) FROM %s" % TABLE_NAME).fetchone()[0]
            if rows > 0:
                raise MigrationError(
                    "回滚被拒绝：%s 中已有 %d 条上传记录，删除表会丢失迁移后产生的用户数据；"
                    "请先备份并导出处理后再回滚" % (TABLE_NAME, rows))
            try:
                # 只删除 upload_record 表：SQLite 会自动删除属于该表的索引，
                # 不会触碰其它表上的索引（包括恰好同名的索引）
                conn.execute("DROP TABLE %s" % TABLE_NAME)
                conn.execute(
                    "DELETE FROM schema_migration WHERE version = ?", (MIGRATION_VERSION,))
            except sqlite3.Error as exc:
                raise MigrationError(
                    "回滚失败：数据库操作出错（%s），已撤销本次全部改动" % type(exc).__name__)
    except MigrationError:
        raise
    except sqlite3.Error as exc:
        raise MigrationError(
            "回滚失败：数据库操作出错（%s），已撤销本次全部改动" % type(exc).__name__)
    return {"dropped_table": True, "dropped_rows": 0}


def format_status(info):
    lines = [
        "=" * 52,
        "S12.1 上传记录表迁移状态（只读）",
        "=" * 52,
        "数据库：%s" % info["db_path"],
        "数据库文件存在：%s" % ("是" if info["db_exists"] else "否"),
    ]
    if not info["db_exists"]:
        return "\n".join(lines)
    lines += [
        "迁移已应用（version=12）：%s" % ("是" if info["applied"] else "否"),
        "upload_record 表存在：%s" % ("是" if info["table_exists"] else "否"),
        "结构状态：%s" % upload_schema.STATUS_LABELS.get(
            info.get("status"), info.get("status") or "未知"),
        "字段：%s" % (", ".join(info["columns"]) or "无"),
        "缺失索引：%s" % (", ".join(info["missing_indexes"]) or "无"),
    ]
    conflicts = info.get("conflicting_indexes") or []
    if conflicts:
        lines.append("索引名称冲突：%s" % ", ".join(conflicts))
    lines.append("现有上传记录：%d 条" % info["record_count"])
    issues = info.get("issues") or []
    if issues and not info["ready"]:
        lines.append("结构问题：")
        for issue in issues:
            lines.append("  - %s" % issue)
    lines.append("上传功能可用：%s" % ("是" if info["ready"] else "否（需要执行迁移或修复结构）"))
    return "\n".join(lines)


def main(argv=None):
    parser = argparse.ArgumentParser(description="S12.1 upload_record 迁移（默认只读）")
    parser.add_argument(
        "--db", default=None,
        help="数据库路径；--status 可省略（只读默认 data/app.db），--apply/--rollback 必须显式指定")
    parser.add_argument("--backup-dir", default=None, help="备份目录，默认数据库同目录下 backups")
    parser.add_argument(
        "--confirm-formal-db", default=None,
        help="正式数据库写入的额外显式确认：当前正式库文件 SHA256")
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--status", action="store_true", help="查看迁移状态（默认行为）")
    group.add_argument("--apply", action="store_true", help="备份后执行迁移（可重复执行）")
    group.add_argument("--rollback", action="store_true", help="回滚（仅当 upload_record 为空）")
    args = parser.parse_args(argv)

    try:
        if args.apply:
            result = apply(
                args.db, backup_dir=args.backup_dir,
                confirm_formal_db=args.confirm_formal_db)
            if result.get("already_applied"):
                print("迁移已完成过或结构已完整可用（version=12），本次未做任何修改")
            else:
                print("迁移完成：%s" % ("已新建 upload_record 表" if result["created_table"]
                                     else "upload_record 表已存在，已补齐索引/版本记录"))
                print("已确保索引：%s" % "、".join(result["indexes"]))
                print("迁移前备份：%s" % result["backup_path"])
            return 0
        if args.rollback:
            result = rollback(
                args.db, confirm_formal_db=args.confirm_formal_db)
            if result["dropped_table"]:
                print("回滚完成：已删除 upload_record 表与索引（表内无数据）")
            else:
                print("回滚完成：upload_record 表不存在，无需删除")
            return 0
        print(format_status(status(args.db)))
        return 0
    except MigrationError as exc:
        if args.rollback:
            print("回滚失败：%s" % exc)
        else:
            print("迁移失败：%s" % exc)
        return 1


if __name__ == "__main__":
    sys.exit(main())
